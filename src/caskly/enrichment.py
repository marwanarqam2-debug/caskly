"""Enrichment (chaptalisation): sugar added under a legal ceiling.

In a cool vintage the grapes arrive with flavour but not sugar.
Enrichment -- sucrose, concentrated must or rectified
concentrated must (RCM) added before or during fermentation --
raises potential alcohol, and every wine region caps how far:
the cooler the zone, the more help the law allows. This module
keeps that arithmetic and that ceiling on the record:

* A plan names a lot (must or fermenting only -- enrichment
  after fermentation is sweetening, a different act), its zone
  and method, the measured potential alcohol and the target.
  The lift (target minus current) may not pass the zone cap,
  and neither may the cumulative lift already added to the
  same lot: two legal additions can still make an illegal wine.
* Sugar is exact scaled-integer arithmetic at 17 g/L per
  percent of alcohol by volume. Sucrose adds no volume worth
  naming; concentrated musts do, so their sugar concentration
  is stated, the added volume derived, and the lot's vessel
  must still hold the result.
* Plans move planned -> approved -> added -> verified, with a
  cancelled exit. Approval re-checks the cap against what has
  actually been added since planning. Adding records the real
  grams (or litres of must), derives the achieved lift, and
  refuses an addition that would breach the cap in fact.
  Verification records the measured potential alcohol after
  mixing and judges it against the target within tolerance.
* The report totals sugar and lift by zone and method, and
  flags lots whose cumulative lift sits at the cap -- no more
  help is lawful for them this vintage.
"""

from __future__ import annotations

import argparse
import sqlite3
from datetime import date
from typing import Any

from caskly.cellar import get_lot
from caskly.common import entity_auditor, insert_row, resolve_ref
from caskly.errors import TransitionError, ValidationError, conflict_or_validation
from caskly.store import Store, row_dict
from caskly.values import (
    format_scaled,
    now_iso,
    optional_text,
    parse_date,
    parse_scaled,
    percent,
    require_choice,
    require_code,
)

# Zone caps on enrichment lift, in deci-percent alcohol by volume,
# following the EU wine-zone pattern: coolest zones may add most.
ZONES = {
    "cool": 30,
    "temperate": 20,
    "warm": 15,
    "hot": 0,
}
METHODS = ("sucrose", "concentrated-must", "rectified-concentrated-must")
STATUSES = ("planned", "approved", "added", "verified", "cancelled")
# Grams of sugar per litre per 1% vol of potential alcohol.
SUGAR_G_PER_L_PER_PCT = 17
# Verification tolerance in deci-percent.
VERIFY_TOLERANCE_DECI = 2

_audit = entity_auditor("enrichment")


def _check(condition: bool, message: str) -> None:
    if not condition:
        raise ValidationError(message)


def sugar_grams(volume_ml: int, lift_deci: int) -> int:
    """Exact sugar for a lift: 17 g/L per %vol, half-up to grams."""
    numerator = volume_ml * lift_deci * SUGAR_G_PER_L_PER_PCT
    return (2 * numerator + 10000) // 20000


def lift_deci_for(volume_ml: int, grams: int) -> int:
    """Lift in deci-%vol a sugar addition actually delivers."""
    if volume_ml <= 0:
        return 0
    numerator = grams * 10000
    denominator = volume_ml * SUGAR_G_PER_L_PER_PCT
    return (2 * numerator + denominator) // (2 * denominator)


def get_plan(store: Store, ref: str) -> sqlite3.Row:
    return resolve_ref(
        store,
        (
            "SELECT e.*, l.code AS lot_code, l.status AS lot_status,"
            " l.volume_ml AS lot_volume_ml, l.vessel_id AS lot_vessel_id"
            " FROM enrichment_plans e JOIN wine_lots l ON l.id = e.lot_id"
        ),
        ref,
        "enrichment plan",
        key="e.code",
    )


def _cumulative_lift(store: Store, lot_id: int, exclude_id: int = -1) -> int:
    row = store.one(
        "SELECT COALESCE(SUM(achieved_lift_deci), 0) AS total"
        " FROM enrichment_plans WHERE lot_id = ?"
        " AND status IN ('added', 'verified') AND id != ?",
        (lot_id, exclude_id),
    )
    return int(row["total"]) if row else 0


def _check_cap(
    store: Store, lot_id: int, zone: str, lift: int, exclude_id: int = -1
) -> None:
    cap = ZONES[zone]
    _check(cap > 0, f"enrichment is not permitted in the {zone} zone")
    already = _cumulative_lift(store, lot_id, exclude_id)
    if already + lift > cap:
        raise TransitionError(
            f"lift of {format_scaled(lift, 10)}% vol on top of"
            f" {format_scaled(already, 10)}% vol already added passes"
            f" the {zone} zone cap of {format_scaled(cap, 10)}% vol"
        )


def plan_view(store: Store, row: sqlite3.Row) -> dict[str, Any]:
    data = row_dict(row) or {}
    for field in ("current_deci", "target_deci", "achieved_lift_deci", "measured_deci"):
        value = data.pop(field)
        data[field.removesuffix("_deci") + "_pct"] = (
            None if value is None else format_scaled(int(value), 10)
        )
    data["lift_pct"] = format_scaled(
        int(row["target_deci"]) - int(row["current_deci"]), 10
    )
    data["cap_pct"] = format_scaled(ZONES[str(row["zone"])], 10)
    grams = data.pop("planned_grams")
    data["planned_sugar_kg"] = format_scaled(int(grams), 1000)
    actual = data.pop("actual_grams")
    data["actual_sugar_kg"] = (
        None if actual is None else format_scaled(int(actual), 1000)
    )
    added_ml = data.pop("added_volume_ml")
    data["added_volume_l"] = (
        None if added_ml is None else format_scaled(int(added_ml), 1000)
    )
    concentration = data.pop("concentration_g_l")
    data["concentration_g_l"] = concentration
    cumulative = _cumulative_lift(store, int(row["lot_id"]))
    data["cumulative_lift_pct"] = format_scaled(cumulative, 10)
    flags: list[str] = []
    if cumulative >= ZONES[str(row["zone"])] and cumulative > 0:
        flags.append("at-cap")
    if row["status"] == "verified" and row["measured_deci"] is not None:
        if abs(int(row["measured_deci"]) - int(row["target_deci"])) > (
            VERIFY_TOLERANCE_DECI
        ):
            flags.append("off-target")
    data["flags"] = flags
    return data


def add_plan(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    code = require_code(args.code)
    lot = get_lot(store, args.lot)
    zone = require_choice(args.zone, "zone", tuple(ZONES))
    method = require_choice(args.method, "method", METHODS)
    current = parse_scaled(args.current_pct, "current-pct", 10, minimum=0, maximum=200)
    target = parse_scaled(args.target_pct, "target-pct", 10, minimum=1, maximum=200)
    _check(target > current, "target potential alcohol must exceed current")
    if lot["status"] not in ("must", "fermenting"):
        raise TransitionError(
            f"lot {lot['code']} is {lot['status']}; enrichment belongs"
            " before or during fermentation"
        )
    volume_ml = int(lot["volume_ml"])
    _check(volume_ml > 0, f"lot {lot['code']} has no volume to enrich")
    lift = target - current
    _check_cap(store, int(lot["id"]), zone, lift)
    concentration: int | None = None
    added_ml: int | None = None
    grams = sugar_grams(volume_ml, lift)
    if method == "sucrose":
        _check(
            args.concentration_g_l is None,
            "sucrose is weighed, not concentrated; drop --concentration-g-l",
        )
    else:
        _check(
            args.concentration_g_l is not None,
            f"{method} needs --concentration-g-l",
        )
        concentration = parse_scaled(
            args.concentration_g_l,
            "concentration-g-l",
            1,
            minimum=100,
            maximum=1000,
        )
        added_ml = (2 * grams * 1000 + concentration) // (2 * concentration)
        if lot["vessel_capacity_ml"] is not None:
            _check(
                volume_ml + added_ml <= int(lot["vessel_capacity_ml"]),
                "concentrated must would overflow the lot's vessel",
            )
    with store.write(args.actor):
        try:
            plan_id = insert_row(
                store,
                "enrichment_plans",
                code=code,
                lot_id=int(lot["id"]),
                zone=zone,
                method=method,
                current_deci=current,
                target_deci=target,
                volume_ml=volume_ml,
                planned_grams=grams,
                concentration_g_l=concentration,
                added_volume_ml=added_ml,
                status="planned",
                notes=optional_text(args.notes),
                created_at=now_iso(),
            )
        except sqlite3.IntegrityError as exc:
            raise conflict_or_validation(
                exc, f"enrichment plan {code} already exists"
            ) from exc
        _audit(
            store,
            args.actor,
            "plan_add",
            "enrichment_plans",
            plan_id,
            code=code,
            lot=lot["code"],
            zone=zone,
            method=method,
        )
    return {"plan": plan_view(store, get_plan(store, code))}


def approve_plan(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    row = get_plan(store, args.code)
    if row["status"] != "planned":
        raise TransitionError(
            f"plan {row['code']} is {row['status']}; only a planned"
            " enrichment can be approved"
        )
    lift = int(row["target_deci"]) - int(row["current_deci"])
    _check_cap(store, int(row["lot_id"]), str(row["zone"]), lift, int(row["id"]))
    with store.write(args.actor):
        store.conn.execute(
            "UPDATE enrichment_plans SET status = 'approved' WHERE id = ?",
            (int(row["id"]),),
        )
        _audit(
            store,
            args.actor,
            "approve",
            "enrichment_plans",
            int(row["id"]),
            code=row["code"],
        )
    return {"plan": plan_view(store, get_plan(store, args.code))}


def add_sugar(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    row = get_plan(store, args.code)
    if row["status"] != "approved":
        raise TransitionError(
            f"plan {row['code']} is {row['status']}; approve it before"
            " anything goes into the must"
        )
    if row["lot_status"] not in ("must", "fermenting"):
        raise TransitionError(
            f"lot {row['lot_code']} is now {row['lot_status']}; the"
            " enrichment window has closed"
        )
    if row["method"] == "sucrose":
        _check(args.actual_kg is not None, "sucrose needs --actual-kg")
        _check(args.actual_l is None, "sucrose is weighed; drop --actual-l")
        actual_grams = parse_scaled(args.actual_kg, "actual-kg", 1000, minimum=1)
        added_ml = None
    else:
        _check(args.actual_l is not None, f"{row['method']} needs --actual-l")
        _check(args.actual_kg is None, "must is measured; drop --actual-kg")
        added_ml = parse_scaled(args.actual_l, "actual-l", 1000, minimum=1)
        concentration = int(row["concentration_g_l"])
        actual_grams = (2 * added_ml * concentration + 1000) // 2000
        lot = get_lot(store, str(row["lot_code"]))
        if lot["vessel_capacity_ml"] is not None:
            _check(
                int(lot["volume_ml"]) + added_ml <= int(lot["vessel_capacity_ml"]),
                "concentrated must would overflow the lot's vessel",
            )
    achieved = lift_deci_for(int(row["volume_ml"]), actual_grams)
    _check_cap(store, int(row["lot_id"]), str(row["zone"]), achieved, int(row["id"]))
    added_on = parse_date(args.on, "on") if args.on else date.today()
    with store.write(args.actor):
        store.conn.execute(
            "UPDATE enrichment_plans SET status = 'added',"
            " actual_grams = ?, added_volume_ml = ?,"
            " achieved_lift_deci = ?, added_on = ? WHERE id = ?",
            (actual_grams, added_ml, achieved, added_on.isoformat(), int(row["id"])),
        )
        if added_ml:
            store.conn.execute(
                "UPDATE wine_lots SET volume_ml = volume_ml + ? WHERE id = ?",
                (added_ml, int(row["lot_id"])),
            )
        _audit(
            store,
            args.actor,
            "add",
            "enrichment_plans",
            int(row["id"]),
            code=row["code"],
            actual_grams=actual_grams,
            achieved_lift_pct=format_scaled(achieved, 10),
        )
    return {"plan": plan_view(store, get_plan(store, args.code))}


def verify_plan(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    row = get_plan(store, args.code)
    if row["status"] != "added":
        raise TransitionError(
            f"plan {row['code']} is {row['status']}; only an added"
            " enrichment can be verified"
        )
    measured = parse_scaled(
        args.measured_pct, "measured-pct", 10, minimum=0, maximum=200
    )
    with store.write(args.actor):
        store.conn.execute(
            "UPDATE enrichment_plans SET status = 'verified',"
            " measured_deci = ? WHERE id = ?",
            (measured, int(row["id"])),
        )
        _audit(
            store,
            args.actor,
            "verify",
            "enrichment_plans",
            int(row["id"]),
            code=row["code"],
            measured_pct=format_scaled(measured, 10),
        )
    return {"plan": plan_view(store, get_plan(store, args.code))}


def cancel_plan(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    row = get_plan(store, args.code)
    if row["status"] not in ("planned", "approved"):
        raise TransitionError(
            f"plan {row['code']} is {row['status']}; sugar already in"
            " the must cannot be cancelled"
        )
    with store.write(args.actor):
        store.conn.execute(
            "UPDATE enrichment_plans SET status = 'cancelled' WHERE id = ?",
            (int(row["id"]),),
        )
        _audit(
            store,
            args.actor,
            "cancel",
            "enrichment_plans",
            int(row["id"]),
            code=row["code"],
        )
    return {"plan": plan_view(store, get_plan(store, args.code))}


def list_plans(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    sql = (
        "SELECT e.*, l.code AS lot_code, l.status AS lot_status,"
        " l.volume_ml AS lot_volume_ml, l.vessel_id AS lot_vessel_id"
        " FROM enrichment_plans e JOIN wine_lots l ON l.id = e.lot_id"
        " WHERE 1 = 1"
    )
    params: list[Any] = []
    if args.status:
        sql += " AND e.status = ?"
        params.append(require_choice(args.status, "status", STATUSES))
    if args.zone:
        sql += " AND e.zone = ?"
        params.append(require_choice(args.zone, "zone", tuple(ZONES)))
    rows = store.all(sql + " ORDER BY e.code", tuple(params))
    return {"plans": [plan_view(store, row) for row in rows]}


def show_plan(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    return {"plan": plan_view(store, get_plan(store, args.code))}


def kinds(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    return {
        "zones": {z: format_scaled(cap, 10) for z, cap in ZONES.items()},
        "methods": list(METHODS),
        "statuses": list(STATUSES),
        "sugar_g_per_l_per_pct": SUGAR_G_PER_L_PER_PCT,
    }


def report(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    rows = store.all(
        "SELECT e.*, l.code AS lot_code, l.status AS lot_status,"
        " l.volume_ml AS lot_volume_ml, l.vessel_id AS lot_vessel_id"
        " FROM enrichment_plans e JOIN wine_lots l ON l.id = e.lot_id"
        " ORDER BY e.code"
    )
    views = [plan_view(store, row) for row in rows]
    added = [r for r in rows if r["status"] in ("added", "verified")]
    by_zone: dict[str, dict[str, Any]] = {}
    for zone in ZONES:
        zone_rows = [r for r in added if r["zone"] == zone]
        if zone_rows:
            by_zone[zone] = {
                "additions": len(zone_rows),
                "sugar_kg": format_scaled(
                    sum(int(r["actual_grams"] or 0) for r in zone_rows), 1000
                ),
            }
    return {
        "plans": len(views),
        **{s: sum(1 for v in views if v["status"] == s) for s in STATUSES},
        "added_sugar_kg": format_scaled(
            sum(int(r["actual_grams"] or 0) for r in added), 1000
        ),
        "verified_pct": percent(
            sum(1 for v in views if v["status"] == "verified"), len(added)
        ),
        "by_zone": by_zone,
        "at_cap": [v["code"] for v in views if "at-cap" in v["flags"]],
        "off_target": [v["code"] for v in views if "off-target" in v["flags"]],
        "flagged": [v for v in views if v["flags"]],
    }


def register(sub: argparse._SubParsersAction[Any]) -> None:
    top = sub.add_parser(
        "enrichment", help="chaptalisation plans under zone caps"
    ).add_subparsers(dest="enrichment_command", required=True)
    p = top.add_parser("plan", help="plan an enrichment for a lot")
    p.add_argument("code")
    p.add_argument("--lot", required=True)
    p.add_argument("--zone", required=True, choices=tuple(ZONES))
    p.add_argument("--method", required=True, choices=METHODS)
    p.add_argument("--current-pct", required=True)
    p.add_argument("--target-pct", required=True)
    p.add_argument("--concentration-g-l")
    p.add_argument("--notes")
    p.set_defaults(handler=add_plan)
    p = top.add_parser("approve", help="approve a planned enrichment")
    p.add_argument("code")
    p.set_defaults(handler=approve_plan)
    p = top.add_parser("add", help="record the sugar actually added")
    p.add_argument("code")
    p.add_argument("--actual-kg")
    p.add_argument("--actual-l")
    p.add_argument("--on")
    p.set_defaults(handler=add_sugar)
    p = top.add_parser("verify", help="verify measured potential alcohol")
    p.add_argument("code")
    p.add_argument("--measured-pct", required=True)
    p.set_defaults(handler=verify_plan)
    p = top.add_parser("cancel", help="cancel before anything is added")
    p.add_argument("code")
    p.set_defaults(handler=cancel_plan)
    p = top.add_parser("list", help="list enrichment plans")
    p.add_argument("--status", choices=STATUSES)
    p.add_argument("--zone", choices=tuple(ZONES))
    p.set_defaults(handler=list_plans)
    p = top.add_parser("show", help="one enrichment plan")
    p.add_argument("code")
    p.set_defaults(handler=show_plan)
    p = top.add_parser("kinds", help="zones, caps and methods")
    p.set_defaults(handler=kinds)
    p = top.add_parser("report", help="sugar, caps and verification")
    p.set_defaults(handler=report)
