"""Must settling (debourbage): clarification before fermentation.

Fresh-pressed white must is a soup of pulp, skin fragments and
field dust. Fermenting it as-is gives coarse, bitter wine, so
the must is clarified first: left cold and still to settle,
floated with fine gas bubbles that lift solids into a cap, or
spun through a centrifuge. This module records that step and
judges it:

* A run names a lot still in must -- settling after
  fermentation has started is a different act -- and a method.
  Each method has a working temperature band: static settling
  needs cold must or wild yeast starts before the solids fall,
  flotation needs it warm enough for bubbles to lift, and a
  centrifuge is the forgiving one. Pectolytic enzyme, which
  breaks the pectin holding solids in suspension, is dosed in
  grams per hectolitre under a cap; a centrifuge run takes
  none, because the machine does the work.
* One active run per lot: a must cannot be settling twice.
  Runs move settling -> racked, with a cancelled exit.
* Racking off the gross lees records the hours it took (static
  settling hurried past twelve hours has not settled),
  the final turbidity and the lees volume. Final turbidity
  must improve on the initial reading; the clear must left
  behind is judged against the working band -- under 50 NTU
  is too clean and strips yeast nutrients, over 250 NTU is
  still dirty. Lees past a quarter of the must volume says
  the press gave pulp, not juice. The lot's volume becomes
  the clear volume: the lees are gone, and the record says so.
* The report compares methods on turbidity reduction and lees
  share, and flags too-clean, too-dirty and high-lees runs.
"""

from __future__ import annotations

import argparse
import sqlite3
from datetime import date
from typing import Any

from caskly.cellar import get_lot
from caskly.common import check, entity_auditor, insert_row, resolve_ref
from caskly.errors import TransitionError, conflict_or_validation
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

METHODS = ("static", "flotation", "centrifuge")
STATUSES = ("settling", "racked", "cancelled")
# Working temperature band per method, in deci-degrees C.
TEMP_BAND_DECI = {
    "static": (40, 150),
    "flotation": (100, 200),
    "centrifuge": (50, 250),
}
# Minimum hours before racking, in deci-hours.
MIN_HOURS_DECI = {"static": 120, "flotation": 20, "centrifuge": 0}
# Pectolytic enzyme cap, in deci-grams per hectolitre.
ENZYME_CAP_DECI_G_HL = 50
# Clear-must turbidity working band, in NTU.
NTU_TOO_CLEAN = 50
NTU_TOO_DIRTY = 250
# Lees past this share of must volume flags the run.
LEES_SHARE_FLAG_PCT = 25

_audit = entity_auditor("settling")


def ntu_reduction_pct(initial_ntu: int, final_ntu: int) -> float:
    """Turbidity removed, as a half-up percent of the initial."""
    if initial_ntu <= 0:
        return 0.0
    return percent(initial_ntu - final_ntu, initial_ntu)


def enzyme_grams(volume_ml: int, dose_deci_g_hl: int) -> str:
    """Total enzyme for a must volume at a deci-g/hL dose, in grams."""
    # grams = volume_ml / 100_000 (hL) * dose_deci / 10, so
    # centi-grams = volume_ml * dose_deci / 10_000.
    numerator = volume_ml * dose_deci_g_hl
    centi = (2 * numerator + 10_000) // 20_000
    return format_scaled(centi, 100)


def get_run(store: Store, ref: str) -> sqlite3.Row:
    return resolve_ref(
        store,
        "SELECT s.*, l.code AS lot_code, l.status AS lot_status,"
        " l.volume_ml AS lot_volume_ml FROM settling_runs s"
        " JOIN wine_lots l ON l.id = s.lot_id",
        ref,
        "settling run",
        key="s.code",
    )


def run_view(row: sqlite3.Row) -> dict[str, Any]:
    data = row_dict(row) or {}
    volume_ml = int(data.pop("volume_ml"))
    data["volume_l"] = format_scaled(volume_ml, 1000)
    data.pop("lot_volume_ml", None)
    temp = int(data.pop("temp_deci_c"))
    data["temp_c"] = format_scaled(temp, 10)
    dose = data.pop("enzyme_deci_g_hl")
    data["enzyme_g_per_hl"] = None if dose is None else format_scaled(int(dose), 10)
    data["enzyme_total_g"] = (
        None if dose is None else enzyme_grams(volume_ml, int(dose))
    )
    lees = data.pop("lees_ml")
    data["lees_l"] = None if lees is None else format_scaled(int(lees), 1000)
    data["clear_l"] = (
        None if lees is None else format_scaled(volume_ml - int(lees), 1000)
    )
    data["lees_share_pct"] = None if lees is None else percent(int(lees), volume_ml)
    hours = data.pop("hours_deci")
    data["hours"] = None if hours is None else format_scaled(int(hours), 10)
    initial = int(row["initial_ntu"])
    final = row["final_ntu"]
    data["ntu_reduction_pct"] = (
        None if final is None else ntu_reduction_pct(initial, int(final))
    )
    flags: list[str] = []
    if final is not None:
        if int(final) < NTU_TOO_CLEAN:
            flags.append("too-clean")
        if int(final) > NTU_TOO_DIRTY:
            flags.append("too-dirty")
    if lees is not None and percent(int(lees), volume_ml) > LEES_SHARE_FLAG_PCT:
        flags.append("high-lees")
    data["flags"] = flags
    return data


def add_run(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    code = require_code(args.code)
    lot = get_lot(store, args.lot)
    method = require_choice(args.method, "method", METHODS)
    if lot["status"] != "must":
        raise TransitionError(
            f"lot {lot['code']} is {lot['status']}; settling belongs"
            " to must before fermentation"
        )
    volume_ml = int(lot["volume_ml"])
    check(volume_ml > 0, f"lot {lot['code']} has no must to settle")
    active = store.one(
        "SELECT code FROM settling_runs WHERE lot_id = ?" " AND status = 'settling'",
        (int(lot["id"]),),
    )
    check(
        active is None,
        f"lot {lot['code']} is already settling as"
        f" {active['code'] if active else ''}",
    )
    temp = parse_scaled(args.temp_c, "temp-c", 10, minimum=-100, maximum=400)
    low, high = TEMP_BAND_DECI[method]
    check(
        low <= temp <= high,
        f"{method} settling works at {format_scaled(low, 10)}-"
        f"{format_scaled(high, 10)} C; {format_scaled(temp, 10)} C"
        " is outside the band",
    )
    dose: int | None = None
    if method == "centrifuge":
        check(
            args.enzyme_g_per_hl is None,
            "a centrifuge needs no enzyme; drop --enzyme-g-per-hl",
        )
    elif args.enzyme_g_per_hl is not None:
        dose = parse_scaled(
            args.enzyme_g_per_hl,
            "enzyme-g-per-hl",
            10,
            minimum=1,
            maximum=ENZYME_CAP_DECI_G_HL,
        )
    initial_ntu = parse_scaled(
        args.initial_ntu, "initial-ntu", 1, minimum=1, maximum=4000
    )
    started_on = parse_date(args.on, "on") if args.on else date.today()
    with store.write(args.actor):
        # Re-check under the write lock: the lot may have started
        # fermenting, or another run may have opened, since the
        # checks above read it.
        fresh = get_lot(store, args.lot)
        if fresh["status"] != "must":
            raise TransitionError(
                f"lot {fresh['code']} is {fresh['status']}; settling"
                " belongs to must before fermentation"
            )
        volume_ml = int(fresh["volume_ml"])
        check(volume_ml > 0, f"lot {fresh['code']} has no must to settle")
        active_now = store.one(
            "SELECT code FROM settling_runs WHERE lot_id = ?"
            " AND status = 'settling'",
            (int(fresh["id"]),),
        )
        check(
            active_now is None,
            f"lot {fresh['code']} is already settling as"
            f" {active_now['code'] if active_now else ''}",
        )
        try:
            run_id = insert_row(
                store,
                "settling_runs",
                code=code,
                lot_id=int(lot["id"]),
                method=method,
                volume_ml=volume_ml,
                temp_deci_c=temp,
                enzyme_deci_g_hl=dose,
                initial_ntu=initial_ntu,
                started_on=started_on.isoformat(),
                status="settling",
                notes=optional_text(args.notes),
                created_at=now_iso(),
            )
        except sqlite3.IntegrityError as exc:
            raise conflict_or_validation(
                exc, f"settling run {code} already exists"
            ) from exc
        _audit(
            store,
            args.actor,
            "run_add",
            "settling_runs",
            run_id,
            code=code,
            lot=lot["code"],
            method=method,
        )
    return {"run": run_view(get_run(store, code))}


def rack_run(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    row = get_run(store, args.code)
    if row["status"] != "settling":
        raise TransitionError(
            f"run {row['code']} is {row['status']}; only a settling"
            " must can be racked off its lees"
        )
    if row["lot_status"] != "must":
        raise TransitionError(
            f"lot {row['lot_code']} is now {row['lot_status']};"
            " the settling window has closed"
        )
    hours = parse_scaled(args.hours, "hours", 10, minimum=0, maximum=7200)
    minimum = MIN_HOURS_DECI[str(row["method"])]
    check(
        hours >= minimum,
        f"{row['method']} settling needs at least"
        f" {format_scaled(minimum, 10)} hours before racking;"
        f" {format_scaled(hours, 10)} has not settled",
    )
    final_ntu = parse_scaled(args.final_ntu, "final-ntu", 1, minimum=0, maximum=4000)
    check(
        final_ntu < int(row["initial_ntu"]),
        f"final turbidity {final_ntu} NTU does not improve on the"
        f" initial {row['initial_ntu']} NTU; nothing settled",
    )
    lees_ml = parse_scaled(args.lees_l, "lees-l", 1000, minimum=0)
    volume_ml = int(row["volume_ml"])
    check(
        lees_ml < volume_ml,
        "lees cannot take the whole must; no clear juice would remain",
    )
    with store.write(args.actor):
        store.conn.execute(
            "UPDATE settling_runs SET status = 'racked', hours_deci = ?,"
            " final_ntu = ?, lees_ml = ? WHERE id = ?",
            (hours, final_ntu, lees_ml, int(row["id"])),
        )
        store.conn.execute(
            "UPDATE wine_lots SET volume_ml = ? WHERE id = ?",
            (volume_ml - lees_ml, int(row["lot_id"])),
        )
        _audit(
            store,
            args.actor,
            "rack",
            "settling_runs",
            int(row["id"]),
            code=row["code"],
            final_ntu=final_ntu,
            lees_l=format_scaled(lees_ml, 1000),
        )
    return {"run": run_view(get_run(store, args.code))}


def cancel_run(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    row = get_run(store, args.code)
    if row["status"] != "settling":
        raise TransitionError(
            f"run {row['code']} is {row['status']}; racked must" " cannot be un-settled"
        )
    with store.write(args.actor):
        store.conn.execute(
            "UPDATE settling_runs SET status = 'cancelled' WHERE id = ?",
            (int(row["id"]),),
        )
        _audit(
            store,
            args.actor,
            "cancel",
            "settling_runs",
            int(row["id"]),
            code=row["code"],
        )
    return {"run": run_view(get_run(store, args.code))}


def list_runs(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    sql = (
        "SELECT s.*, l.code AS lot_code, l.status AS lot_status,"
        " l.volume_ml AS lot_volume_ml FROM settling_runs s"
        " JOIN wine_lots l ON l.id = s.lot_id WHERE 1 = 1"
    )
    params: list[Any] = []
    if args.status:
        sql += " AND s.status = ?"
        params.append(require_choice(args.status, "status", STATUSES))
    if args.method:
        sql += " AND s.method = ?"
        params.append(require_choice(args.method, "method", METHODS))
    rows = store.all(sql + " ORDER BY s.code", tuple(params))
    return {"runs": [run_view(row) for row in rows]}


def show_run(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    return {"run": run_view(get_run(store, args.code))}


def kinds(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    return {
        "methods": list(METHODS),
        "temp_band_c": {
            method: [format_scaled(low, 10), format_scaled(high, 10)]
            for method, (low, high) in TEMP_BAND_DECI.items()
        },
        "min_hours": {
            method: format_scaled(hours, 10) for method, hours in MIN_HOURS_DECI.items()
        },
        "enzyme_cap_g_per_hl": format_scaled(ENZYME_CAP_DECI_G_HL, 10),
        "clear_ntu_band": [NTU_TOO_CLEAN, NTU_TOO_DIRTY],
    }


def report(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    rows = store.all(
        "SELECT s.*, l.code AS lot_code, l.status AS lot_status,"
        " l.volume_ml AS lot_volume_ml FROM settling_runs s"
        " JOIN wine_lots l ON l.id = s.lot_id ORDER BY s.code"
    )
    views = [run_view(row) for row in rows]
    racked = [r for r in rows if r["status"] == "racked"]
    by_method: dict[str, dict[str, Any]] = {}
    for method in METHODS:
        method_rows = [r for r in racked if r["method"] == method]
        if not method_rows:
            continue
        initial = sum(int(r["initial_ntu"]) for r in method_rows)
        final = sum(int(r["final_ntu"] or 0) for r in method_rows)
        volume = sum(int(r["volume_ml"]) for r in method_rows)
        lees = sum(int(r["lees_ml"] or 0) for r in method_rows)
        by_method[method] = {
            "runs": len(method_rows),
            "ntu_reduction_pct": ntu_reduction_pct(initial, final),
            "lees_share_pct": percent(lees, volume),
            "clear_l": format_scaled(volume - lees, 1000),
        }
    return {
        "runs": len(views),
        **{s: sum(1 for v in views if v["status"] == s) for s in STATUSES},
        "by_method": by_method,
        "too_clean": [v["code"] for v in views if "too-clean" in v["flags"]],
        "too_dirty": [v["code"] for v in views if "too-dirty" in v["flags"]],
        "high_lees": [v["code"] for v in views if "high-lees" in v["flags"]],
        "flagged": [v for v in views if v["flags"]],
    }


def register(sub: argparse._SubParsersAction[Any]) -> None:
    top = sub.add_parser(
        "settling", help="must settling before fermentation"
    ).add_subparsers(dest="settling_command", required=True)
    p = top.add_parser("run", help="start settling a must lot")
    p.add_argument("code")
    p.add_argument("--lot", required=True)
    p.add_argument("--method", required=True, choices=METHODS)
    p.add_argument("--temp-c", required=True)
    p.add_argument("--enzyme-g-per-hl")
    p.add_argument("--initial-ntu", required=True)
    p.add_argument("--on")
    p.add_argument("--notes")
    p.set_defaults(handler=add_run)
    p = top.add_parser("rack", help="rack clear must off the gross lees")
    p.add_argument("code")
    p.add_argument("--hours", required=True)
    p.add_argument("--final-ntu", required=True)
    p.add_argument("--lees-l", required=True)
    p.set_defaults(handler=rack_run)
    p = top.add_parser("cancel", help="cancel a settling run")
    p.add_argument("code")
    p.set_defaults(handler=cancel_run)
    p = top.add_parser("list", help="list settling runs")
    p.add_argument("--status", choices=STATUSES)
    p.add_argument("--method", choices=METHODS)
    p.set_defaults(handler=list_runs)
    p = top.add_parser("show", help="one settling run")
    p.add_argument("code")
    p.set_defaults(handler=show_run)
    p = top.add_parser("kinds", help="methods, bands and caps")
    p.set_defaults(handler=kinds)
    p = top.add_parser("report", help="methods compared, flagged runs")
    p.set_defaults(handler=report)
