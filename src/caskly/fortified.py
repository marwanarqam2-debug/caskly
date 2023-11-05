"""Fortified wine production: port- and sherry-style lots.

Styles carry the rules a lot is judged against -- target alcohol
and residual-sugar ranges, a minimum ageing term, the ageing
vessel allowed (barrel, bottle or both), whether a flor veil must
be maintained, and whether an average-age indication (10/20/30/40
years, tawny style) may be claimed. Grape-spirit lots are stock
drawn down by fortification runs and never overdrawn. A run
computes the spirit addition that hits the target alcohol by
mass balance (the Pearson-square relation
``spirit = base * (target - base_alcohol) / (spirit_strength -
target)``); the operator may record the actual addition, and a
variance beyond tolerance is flagged, never silently accepted.
The sugar at fortification (the arrest point) is recorded, the
resulting alcohol and diluted sugar are derived, and a result
outside the style sugar range needs an override reason.

Ageing assignments respect the style vessel rule. Periodic
gauging derives the angel's share: the loss since the previous
reading, annualised, and gauged volume can only fall. Fino-style
lots take flor checks and feedings of younger wine of the same
style, with volume, alcohol, sugar and average age re-weighted.
Blending several lots of one style derives volume-weighted
alcohol, sugar and average age; an age indication may be claimed
only when the average age meets it. Release (bottling clearance)
is gated on minimum age, a recent passing lab check with alcohol
and sugar inside the style ranges, an ageing assignment, and --
for flor styles -- a recent healthy flor check; unmet gates are
listed. A lot's remaining volume is always derived from its
ledger (initial + feedings in - feedings out - blend draws -
releases - gauged evaporation), never stored.
"""

from __future__ import annotations

import argparse
import sqlite3
from collections.abc import Callable
from datetime import date
from typing import Any

from caskly.common import entity_auditor, litres, on_date, parse_litres
from caskly.errors import (
    InsufficientError,
    NotFoundError,
    TransitionError,
    ValidationError,
    conflict_or_validation,
)
from caskly.store import Store
from caskly.values import (
    format_money,
    format_scaled,
    now_iso,
    optional_text,
    parse_money,
    parse_scaled,
    require_choice,
    require_code,
    require_int,
    require_text,
)

FAMILIES = ("port", "sherry", "muscat", "madeira", "other")
AGEING_VESSELS = ("barrel", "bottle", "both")
VESSEL_KINDS = ("barrel", "bottle")
STYLE_STATUSES = ("active", "retired")
SPIRIT_STATUSES = ("active", "retired")
LOT_STATUSES = ("ageing", "released", "blended", "depleted")
FLOR_STATUSES = ("healthy", "thin", "broken", "absent")
RELEASE_DESTINATIONS = ("bottling", "bulk", "sample", "other")
INDICATION_YEARS = (10, 20, 30, 40)
# Actual spirit within max(1% of computed, 0.5 L) is in tolerance.
VARIANCE_TOLERANCE_PCT = 1
VARIANCE_TOLERANCE_MIN_ML = 500
LAB_FRESH_DAYS = 180
FLOR_FRESH_DAYS = 90
APPROACHING_AGE_MONTHS = 6
# Mean month length x100, for age-month derivations from days.
MONTH_DAYS_X100 = 3044

_audit = entity_auditor("fortified")

_LOT_SELECT = (
    "SELECT l.*, s.code AS style_code, s.name AS style_name,"
    " s.family AS family, s.alcohol_min_x100 AS alcohol_min_x100,"
    " s.alcohol_max_x100 AS alcohol_max_x100,"
    " s.sugar_min_x10 AS sugar_min_x10,"
    " s.sugar_max_x10 AS sugar_max_x10,"
    " s.min_age_months AS min_age_months,"
    " s.ageing_vessel AS ageing_vessel,"
    " s.flor_required AS flor_required,"
    " s.age_indication AS age_indication"
    " FROM fortified_lots l JOIN fortified_styles s"
    " ON s.id = l.style_id"
)
_RUN_SELECT = (
    "SELECT r.*, l.code AS lot_code, s.code AS style_code,"
    " sp.code AS spirit_code FROM fortified_runs r"
    " JOIN fortified_lots l ON l.id = r.lot_id"
    " JOIN fortified_styles s ON s.id = r.style_id"
    " JOIN fortified_spirit_lots sp ON sp.id = r.spirit_lot_id"
)


def _int_scalar(store: Store, sql: str, params: tuple[Any, ...] = ()) -> int:
    return int(store.scalar(sql, params) or 0)


def _pct(x100: int) -> str:
    return format_scaled(x100, 100)


def _sugar(x10: int) -> str:
    return format_scaled(x10, 10)


def _parse_pct(value: str, field: str) -> int:
    return parse_scaled(value, field, 100, minimum=0, maximum=10000)


def _parse_sugar(value: str, field: str) -> int:
    return parse_scaled(value, field, 10, minimum=0, maximum=4000)


def _by_code(store: Store, table: str, ref: str, label: str) -> sqlite3.Row:
    row = store.one(
        f"SELECT * FROM {table}"  # noqa: S608 - table is a literal below
        " WHERE code = ? COLLATE NOCASE OR id = ?",
        (ref, int(ref) if ref.isdigit() else -1),
    )
    if row is None:
        raise NotFoundError(f"no {label} {ref!r}")
    return row


def get_style(store: Store, ref: str) -> sqlite3.Row:
    return _by_code(store, "fortified_styles", ref, "fortified style")


def get_spirit(store: Store, ref: str) -> sqlite3.Row:
    return _by_code(store, "fortified_spirit_lots", ref, "spirit lot")


def get_lot(store: Store, ref: str) -> sqlite3.Row:
    row = store.one(
        _LOT_SELECT + " WHERE l.code = ? COLLATE NOCASE OR l.id = ?",
        (ref, int(ref) if ref.isdigit() else -1),
    )
    if row is None:
        raise NotFoundError(f"no fortified lot {ref!r}")
    return row


def _insert(store: Store, table: str, **columns: Any) -> int:
    """Insert one row; table/columns are module literals, values bound."""
    names = ", ".join(columns)
    marks = ", ".join("?" for _ in columns)
    cursor = store.conn.execute(
        f"INSERT INTO {table} ({names}) VALUES ({marks})",  # noqa: S608
        tuple(columns.values()),
    )
    return int(cursor.lastrowid or 0)


def _spirit_used_ml(store: Store, spirit_id: int) -> int:
    return _int_scalar(
        store,
        "SELECT COALESCE(SUM(actual_spirit_ml), 0) FROM fortified_runs"
        " WHERE spirit_lot_id = ?",
        (spirit_id,),
    )


def _lot_ledger(store: Store, lot_id: int) -> dict[str, int]:
    row = store.one(
        "SELECT"
        " (SELECT COALESCE(SUM(volume_ml), 0) FROM fortified_feedings"
        "  WHERE dest_lot_id = ?) AS fed_in,"
        " (SELECT COALESCE(SUM(volume_ml), 0) FROM fortified_feedings"
        "  WHERE source_lot_id = ?) AS fed_out,"
        " (SELECT COALESCE(SUM(volume_ml), 0)"
        "  FROM fortified_blend_components"
        "  WHERE source_lot_id = ?) AS blended_out,"
        " (SELECT COALESCE(SUM(volume_ml), 0) FROM fortified_releases"
        "  WHERE lot_id = ?) AS released,"
        " (SELECT COALESCE(SUM(loss_ml), 0) FROM fortified_gaugings"
        "  WHERE lot_id = ?) AS evaporated",
        (lot_id,) * 5,
    )
    if row is None:  # aggregate always returns one row
        raise ValidationError("lot ledger unavailable")
    return {key: int(row[key]) for key in row.keys()}


def _remaining_ml(store: Store, lot: sqlite3.Row) -> int:
    ledger = _lot_ledger(store, int(lot["id"]))
    return (
        int(lot["initial_volume_ml"])
        + ledger["fed_in"]
        - ledger["fed_out"]
        - ledger["blended_out"]
        - ledger["released"]
        - ledger["evaporated"]
    )


def _age_days_x10(lot: sqlite3.Row, on: date) -> int:
    created = date.fromisoformat(str(lot["created_on"]))
    return int(lot["age_credit_days_x10"]) + (on - created).days * 10


def _age_months_x10(lot: sqlite3.Row, on: date) -> int:
    # days x10 -> months x10 via the mean month length.
    return _age_days_x10(lot, on) * 100 // MONTH_DAYS_X100


def _indication_years(age_days_x10: int) -> int | None:
    years = age_days_x10 // 3653  # 365.3 days per year, x10
    met = [y for y in INDICATION_YEARS if years >= y]
    return met[-1] if met else None


def _sync_lot_status(store: Store, lot_id: int) -> str:
    """Re-derive the stored lifecycle status from the ledger."""
    lot = get_lot(store, str(lot_id))
    if _remaining_ml(store, lot) > 0:
        status = "ageing"
    else:
        ledger = _lot_ledger(store, lot_id)
        if ledger["released"] > 0:
            status = "released"
        elif ledger["blended_out"] > 0:
            status = "blended"
        else:
            status = "depleted"
    if status != lot["status"]:
        store.conn.execute(
            "UPDATE fortified_lots SET status = ? WHERE id = ?",
            (status, lot_id),
        )
    return status


def _require_ageing_lot(lot: sqlite3.Row, action: str) -> None:
    if lot["status"] != "ageing":
        raise TransitionError(f"lot {lot['code']} is {lot['status']}; cannot {action}")


def _require_on_or_after(on: date, floor: str, what: str) -> None:
    if on.isoformat() < floor:
        raise ValidationError(f"{what} dated {on.isoformat()} is before {floor}")


def style_view(style: sqlite3.Row) -> dict[str, Any]:
    return {
        "id": int(style["id"]),
        "code": style["code"],
        "name": style["name"],
        "family": style["family"],
        "alcohol_min_pct": _pct(int(style["alcohol_min_x100"])),
        "alcohol_max_pct": _pct(int(style["alcohol_max_x100"])),
        "sugar_min_g_l": _sugar(int(style["sugar_min_x10"])),
        "sugar_max_g_l": _sugar(int(style["sugar_max_x10"])),
        "min_age_months": int(style["min_age_months"]),
        "ageing_vessel": style["ageing_vessel"],
        "flor_required": bool(style["flor_required"]),
        "age_indication": bool(style["age_indication"]),
        "status": style["status"],
        "notes": style["notes"],
    }


def spirit_view(store: Store, spirit: sqlite3.Row) -> dict[str, Any]:
    used = _spirit_used_ml(store, int(spirit["id"]))
    remaining = int(spirit["volume_ml"]) - used
    cost_per_litre = int(spirit["cost_cents_per_litre"])
    return {
        "id": int(spirit["id"]),
        "code": spirit["code"],
        "supplier": spirit["supplier"],
        "strength_pct": _pct(int(spirit["strength_x100"])),
        "received_l": litres(int(spirit["volume_ml"])),
        "used_l": litres(used),
        "remaining_l": litres(remaining),
        "cost_per_litre": format_money(cost_per_litre),
        "remaining_value": format_money(remaining * cost_per_litre // 1000),
        "received_on": spirit["received_on"],
        "status": spirit["status"],
        "notes": spirit["notes"],
    }


def _latest_lab(store: Store, lot_id: int) -> sqlite3.Row | None:
    return store.one(
        "SELECT * FROM fortified_lab_checks WHERE lot_id = ?"
        " ORDER BY checked_on DESC, id DESC LIMIT 1",
        (lot_id,),
    )


def _latest_flor(store: Store, lot_id: int) -> sqlite3.Row | None:
    return store.one(
        "SELECT * FROM fortified_flor_checks WHERE lot_id = ?"
        " ORDER BY checked_on DESC, id DESC LIMIT 1",
        (lot_id,),
    )


def clearance_gates(store: Store, lot: sqlite3.Row, on: date) -> list[dict[str, Any]]:
    """Every release gate for a lot, met or not, with its detail."""
    gates: list[dict[str, Any]] = []
    age_months_x10 = _age_months_x10(lot, on)
    min_months = int(lot["min_age_months"])
    gates.append(
        {
            "gate": "minimum_age",
            "met": age_months_x10 >= min_months * 10,
            "detail": (
                f"age {format_scaled(age_months_x10, 10)} months"
                f" of {min_months} required"
            ),
        }
    )
    ageing = _int_scalar(
        store,
        "SELECT COUNT(*) FROM fortified_ageing WHERE lot_id = ?",
        (lot["id"],),
    )
    gates.append(
        {
            "gate": "ageing_assignment",
            "met": ageing > 0,
            "detail": f"{ageing} ageing assignment(s) recorded",
        }
    )
    lab = _latest_lab(store, int(lot["id"]))
    if lab is None:
        gates.append({"gate": "lab_check", "met": False, "detail": "no lab check"})
        gates.append(
            {
                "gate": "alcohol_in_range",
                "met": False,
                "detail": "no lab alcohol to judge",
            }
        )
        gates.append(
            {
                "gate": "sugar_in_range",
                "met": False,
                "detail": "no lab sugar to judge",
            }
        )
    else:
        lab_age_days = (on - date.fromisoformat(str(lab["checked_on"]))).days
        gates.append(
            {
                "gate": "lab_check",
                "met": bool(lab["passed"]) and 0 <= lab_age_days <= LAB_FRESH_DAYS,
                "detail": (
                    f"latest lab {lab['checked_on']}"
                    f" {'passed' if lab['passed'] else 'failed'},"
                    f" {lab_age_days} days old"
                    f" (fresh within {LAB_FRESH_DAYS})"
                ),
            }
        )
        alcohol = int(lab["alcohol_x100"])
        gates.append(
            {
                "gate": "alcohol_in_range",
                "met": int(lot["alcohol_min_x100"])
                <= alcohol
                <= int(lot["alcohol_max_x100"]),
                "detail": (
                    f"lab alcohol {_pct(alcohol)}% vs style"
                    f" {_pct(int(lot['alcohol_min_x100']))}"
                    f"-{_pct(int(lot['alcohol_max_x100']))}%"
                ),
            }
        )
        sugar = int(lab["sugar_x10"])
        gates.append(
            {
                "gate": "sugar_in_range",
                "met": int(lot["sugar_min_x10"]) <= sugar <= int(lot["sugar_max_x10"]),
                "detail": (
                    f"lab sugar {_sugar(sugar)} g/L vs style"
                    f" {_sugar(int(lot['sugar_min_x10']))}"
                    f"-{_sugar(int(lot['sugar_max_x10']))} g/L"
                ),
            }
        )
    if lot["flor_required"]:
        flor = _latest_flor(store, int(lot["id"]))
        if flor is None:
            gates.append({"gate": "flor", "met": False, "detail": "no flor check"})
        else:
            flor_age = (on - date.fromisoformat(str(flor["checked_on"]))).days
            gates.append(
                {
                    "gate": "flor",
                    "met": flor["flor_status"] in ("healthy", "thin")
                    and 0 <= flor_age <= FLOR_FRESH_DAYS,
                    "detail": (
                        f"flor {flor['flor_status']} on"
                        f" {flor['checked_on']}, {flor_age} days old"
                        f" (fresh within {FLOR_FRESH_DAYS})"
                    ),
                }
            )
    return gates


def lot_view(store: Store, lot: sqlite3.Row, on: date) -> dict[str, Any]:
    ledger = _lot_ledger(store, int(lot["id"]))
    remaining = _remaining_ml(store, lot)
    age_days_x10 = _age_days_x10(lot, on)
    gates = clearance_gates(store, lot, on)
    indication = _indication_years(age_days_x10) if lot["age_indication"] else None
    return {
        "id": int(lot["id"]),
        "code": lot["code"],
        "style": lot["style_code"],
        "family": lot["family"],
        "source_kind": lot["source_kind"],
        "base_ref": lot["base_ref"],
        "vintage_year": lot["vintage_year"],
        "created_on": lot["created_on"],
        "status": lot["status"],
        "initial_l": litres(int(lot["initial_volume_ml"])),
        "remaining_l": litres(remaining),
        "fed_in_l": litres(ledger["fed_in"]),
        "fed_out_l": litres(ledger["fed_out"]),
        "blended_out_l": litres(ledger["blended_out"]),
        "released_l": litres(ledger["released"]),
        "evaporated_l": litres(ledger["evaporated"]),
        "alcohol_pct": _pct(int(lot["alcohol_x100"])),
        "sugar_g_l": _sugar(int(lot["sugar_x10"])),
        "age_months": format_scaled(_age_months_x10(lot, on), 10),
        "age_years": format_scaled(age_days_x10 * 10 // 3653, 10),
        "min_age_months": int(lot["min_age_months"]),
        "age_indication_years": indication,
        "clearance_eligible": remaining > 0 and all(g["met"] for g in gates),
        "unmet_gates": [g["gate"] for g in gates if not g["met"]],
        "notes": lot["notes"],
    }


def run_view(run: sqlite3.Row) -> dict[str, Any]:
    return {
        "id": int(run["id"]),
        "lot": run["lot_code"],
        "style": run["style_code"],
        "spirit": run["spirit_code"],
        "base_ref": run["base_ref"],
        "base_volume_l": litres(int(run["base_volume_ml"])),
        "base_alcohol_pct": _pct(int(run["base_alcohol_x100"])),
        "sugar_at_fortification_g_l": _sugar(int(run["sugar_at_fortification_x10"])),
        "target_alcohol_pct": _pct(int(run["target_alcohol_x100"])),
        "computed_spirit_l": litres(int(run["computed_spirit_ml"])),
        "actual_spirit_l": litres(int(run["actual_spirit_ml"])),
        "variance_l": litres(int(run["variance_ml"])),
        "variance_flag": bool(run["variance_flag"]),
        "result_volume_l": litres(int(run["result_volume_ml"])),
        "result_alcohol_pct": _pct(int(run["result_alcohol_x100"])),
        "result_sugar_g_l": _sugar(int(run["result_sugar_x10"])),
        "spirit_cost": format_money(int(run["spirit_cost_cents"])),
        "override_reason": run["override_reason"],
        "operator": run["operator"],
        "run_on": run["run_on"],
        "notes": run["notes"],
    }


def style_add(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    code = require_code(args.code)
    family = require_choice(args.family, "family", FAMILIES)
    vessel = require_choice(args.ageing_vessel, "ageing-vessel", AGEING_VESSELS)
    alcohol_min = _parse_pct(args.alcohol_min, "alcohol-min")
    alcohol_max = _parse_pct(args.alcohol_max, "alcohol-max")
    sugar_min = _parse_sugar(args.sugar_min, "sugar-min")
    sugar_max = _parse_sugar(args.sugar_max, "sugar-max")
    if alcohol_min <= 0 or alcohol_max < alcohol_min:
        raise ValidationError("alcohol range must be positive and ordered")
    if sugar_max < sugar_min:
        raise ValidationError("sugar range must be ordered")
    min_age = require_int(args.min_age_months, "min-age-months", minimum=0, maximum=600)
    with store.write(args.actor):
        try:
            style_id = _insert(
                store,
                "fortified_styles",
                code=code,
                name=require_text(args.name, "name"),
                family=family,
                alcohol_min_x100=alcohol_min,
                alcohol_max_x100=alcohol_max,
                sugar_min_x10=sugar_min,
                sugar_max_x10=sugar_max,
                min_age_months=min_age,
                ageing_vessel=vessel,
                flor_required=1 if args.flor_required else 0,
                age_indication=1 if args.age_indication else 0,
                status="active",
                notes=optional_text(args.notes),
                actor=args.actor,
                created_at=now_iso(),
            )
        except sqlite3.IntegrityError as exc:
            raise conflict_or_validation(
                exc, f"fortified style {code!r} already exists"
            ) from exc
        _audit(
            store,
            args.actor,
            "style_add",
            "fortified_styles",
            style_id,
            code=code,
            family=family,
        )
    return {"style": style_view(get_style(store, code))}


def style_list(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    rows = store.all("SELECT * FROM fortified_styles ORDER BY code")
    if args.family:
        family = require_choice(args.family, "family", FAMILIES)
        rows = [r for r in rows if r["family"] == family]
    if args.status:
        status = require_choice(args.status, "status", STYLE_STATUSES)
        rows = [r for r in rows if r["status"] == status]
    return {"styles": [style_view(r) for r in rows], "count": len(rows)}


def spirit_add(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    code = require_code(args.code)
    strength = _parse_pct(args.strength, "strength")
    if strength < 1000:
        raise ValidationError("strength must be at least 10% for fortifying")
    volume_ml = parse_litres(args.volume_l, "volume-l")
    if volume_ml <= 0:
        raise ValidationError("volume-l must be positive")
    cost = (
        parse_money(args.cost_per_litre, "cost-per-litre") if args.cost_per_litre else 0
    )
    if cost < 0:
        raise ValidationError("cost-per-litre cannot be negative")
    on = on_date(args)
    with store.write(args.actor):
        try:
            spirit_id = _insert(
                store,
                "fortified_spirit_lots",
                code=code,
                supplier=optional_text(args.supplier),
                strength_x100=strength,
                volume_ml=volume_ml,
                cost_cents_per_litre=cost,
                received_on=on.isoformat(),
                status="active",
                notes=optional_text(args.notes),
                actor=args.actor,
                created_at=now_iso(),
            )
        except sqlite3.IntegrityError as exc:
            raise conflict_or_validation(
                exc, f"spirit lot {code!r} already exists"
            ) from exc
        _audit(
            store,
            args.actor,
            "spirit_add",
            "fortified_spirit_lots",
            spirit_id,
            code=code,
            volume_l=litres(volume_ml),
        )
    return {"spirit": spirit_view(store, get_spirit(store, code))}


def spirit_status(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    status = require_choice(args.status, "status", SPIRIT_STATUSES)
    with store.write(args.actor):
        spirit = get_spirit(store, args.spirit)
        if spirit["status"] == status:
            raise TransitionError(f"spirit lot {spirit['code']} is already {status}")
        store.conn.execute(
            "UPDATE fortified_spirit_lots SET status = ? WHERE id = ?",
            (status, spirit["id"]),
        )
        _audit(
            store,
            args.actor,
            "spirit_status",
            "fortified_spirit_lots",
            int(spirit["id"]),
            code=spirit["code"],
            status=status,
        )
    return {"spirit": spirit_view(store, get_spirit(store, args.spirit))}


def spirit_list(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    rows = store.all("SELECT * FROM fortified_spirit_lots ORDER BY received_on, id")
    if args.status:
        status = require_choice(args.status, "status", SPIRIT_STATUSES)
        rows = [r for r in rows if r["status"] == status]
    views = [spirit_view(store, r) for r in rows]
    return {"spirit_lots": views, "count": len(views)}


def _computed_spirit_ml(
    base_ml: int, base_alcohol: int, target: int, strength: int
) -> int:
    """Pearson-square addition: base*(target-base)/(strength-target)."""
    if target <= base_alcohol:
        raise ValidationError(
            f"target alcohol {_pct(target)}% must exceed the base"
            f" alcohol {_pct(base_alcohol)}%"
        )
    if strength <= target:
        raise ValidationError(
            f"spirit strength {_pct(strength)}% must exceed the target"
            f" alcohol {_pct(target)}%"
        )
    numerator = base_ml * (target - base_alcohol)
    denominator = strength - target
    return (numerator + denominator // 2) // denominator


def fortify_plan(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    """Read-only: spirit needed to hit a target, before committing."""
    base_ml = parse_litres(args.base_volume_l, "base-volume-l")
    if base_ml <= 0:
        raise ValidationError("base-volume-l must be positive")
    base_alcohol = _parse_pct(args.base_alcohol, "base-alcohol")
    target = _parse_pct(args.target_alcohol, "target-alcohol")
    base_sugar = _parse_sugar(args.base_sugar, "base-sugar") if args.base_sugar else 0
    spirit = get_spirit(store, args.spirit)
    strength = int(spirit["strength_x100"])
    computed = _computed_spirit_ml(base_ml, base_alcohol, target, strength)
    result_ml = base_ml + computed
    remaining = int(spirit["volume_ml"]) - _spirit_used_ml(store, int(spirit["id"]))
    return {
        "spirit": spirit["code"],
        "spirit_strength_pct": _pct(strength),
        "base_volume_l": litres(base_ml),
        "base_alcohol_pct": _pct(base_alcohol),
        "target_alcohol_pct": _pct(target),
        "computed_spirit_l": litres(computed),
        "result_volume_l": litres(result_ml),
        "result_sugar_g_l": _sugar(base_sugar * base_ml // result_ml),
        "spirit_remaining_l": litres(remaining),
        "spirit_sufficient": remaining >= computed,
        "spirit_cost": format_money(
            computed * int(spirit["cost_cents_per_litre"]) // 1000
        ),
    }


def run_add(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    code = require_code(args.code)
    base_ref = require_text(args.base_ref, "base-ref")
    base_ml = parse_litres(args.base_volume_l, "base-volume-l")
    if base_ml <= 0:
        raise ValidationError("base-volume-l must be positive")
    base_alcohol = _parse_pct(args.base_alcohol, "base-alcohol")
    base_sugar = _parse_sugar(args.base_sugar, "base-sugar")
    target = _parse_pct(args.target_alcohol, "target-alcohol")
    actual_ml = (
        parse_litres(args.actual_spirit_l, "actual-spirit-l")
        if args.actual_spirit_l
        else None
    )
    if actual_ml is not None and actual_ml <= 0:
        raise ValidationError("actual-spirit-l must be positive")
    vintage = (
        require_int(args.vintage_year, "vintage-year", minimum=1900, maximum=2100)
        if args.vintage_year
        else None
    )
    override = optional_text(args.override_reason)
    on = on_date(args)
    with store.write(args.actor):
        style = get_style(store, args.style)
        if style["status"] != "active":
            raise TransitionError(
                f"style {style['code']} is {style['status']}; no new runs"
            )
        if (
            not int(style["alcohol_min_x100"])
            <= target
            <= int(style["alcohol_max_x100"])
        ):
            raise ValidationError(
                f"target alcohol {_pct(target)}% is outside style"
                f" {style['code']} range"
                f" {_pct(int(style['alcohol_min_x100']))}"
                f"-{_pct(int(style['alcohol_max_x100']))}%"
            )
        spirit = get_spirit(store, args.spirit)
        if spirit["status"] != "active":
            raise TransitionError(f"spirit lot {spirit['code']} is {spirit['status']}")
        _require_on_or_after(on, str(spirit["received_on"]), "fortification run")
        strength = int(spirit["strength_x100"])
        computed = _computed_spirit_ml(base_ml, base_alcohol, target, strength)
        actual = actual_ml if actual_ml is not None else computed
        remaining = int(spirit["volume_ml"]) - _spirit_used_ml(store, int(spirit["id"]))
        if actual > remaining:
            raise InsufficientError(
                f"spirit lot {spirit['code']} holds {litres(remaining)} L;"
                f" the run needs {litres(actual)} L"
            )
        result_ml = base_ml + actual
        result_alcohol = (base_ml * base_alcohol + actual * strength) // result_ml
        result_sugar = base_sugar * base_ml // result_ml
        if (
            not int(style["sugar_min_x10"])
            <= result_sugar
            <= int(style["sugar_max_x10"])
            and not override
        ):
            raise TransitionError(
                f"result sugar {_sugar(result_sugar)} g/L (arrested at"
                f" {_sugar(base_sugar)} g/L) is outside style"
                f" {style['code']} range"
                f" {_sugar(int(style['sugar_min_x10']))}"
                f"-{_sugar(int(style['sugar_max_x10']))} g/L;"
                " record an override reason to proceed"
            )
        variance = actual - computed
        tolerance = max(
            computed * VARIANCE_TOLERANCE_PCT // 100,
            VARIANCE_TOLERANCE_MIN_ML,
        )
        variance_flag = 1 if abs(variance) > tolerance else 0
        cost = actual * int(spirit["cost_cents_per_litre"]) // 1000
        try:
            lot_id = _insert(
                store,
                "fortified_lots",
                code=code,
                style_id=style["id"],
                source_kind="fortified",
                base_ref=base_ref,
                vintage_year=vintage,
                initial_volume_ml=result_ml,
                alcohol_x100=result_alcohol,
                sugar_x10=result_sugar,
                age_credit_days_x10=0,
                created_on=on.isoformat(),
                status="ageing",
                notes=optional_text(args.notes),
                actor=args.actor,
                created_at=now_iso(),
            )
        except sqlite3.IntegrityError as exc:
            raise conflict_or_validation(
                exc, f"fortified lot {code!r} already exists"
            ) from exc
        run_id = _insert(
            store,
            "fortified_runs",
            lot_id=lot_id,
            style_id=style["id"],
            spirit_lot_id=spirit["id"],
            base_ref=base_ref,
            base_volume_ml=base_ml,
            base_alcohol_x100=base_alcohol,
            sugar_at_fortification_x10=base_sugar,
            target_alcohol_x100=target,
            computed_spirit_ml=computed,
            actual_spirit_ml=actual,
            variance_ml=variance,
            variance_flag=variance_flag,
            result_volume_ml=result_ml,
            result_alcohol_x100=result_alcohol,
            result_sugar_x10=result_sugar,
            spirit_cost_cents=cost,
            override_reason=override,
            operator=require_text(args.operator, "operator"),
            run_on=on.isoformat(),
            notes=optional_text(args.notes),
            actor=args.actor,
            created_at=now_iso(),
        )
        _audit(
            store,
            args.actor,
            "run_add",
            "fortified_lots",
            lot_id,
            code=code,
            style=style["code"],
            run_id=run_id,
            computed_spirit_l=litres(computed),
            actual_spirit_l=litres(actual),
            variance_flag=bool(variance_flag),
        )
    run = store.one(_RUN_SELECT + " WHERE r.id = ?", (run_id,))
    if run is None:  # just inserted
        raise ValidationError("fortification run unavailable")
    return {
        "run": run_view(run),
        "lot": lot_view(store, get_lot(store, code), on),
        "spirit": spirit_view(store, get_spirit(store, args.spirit)),
    }


def run_list(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    clauses: list[str] = []
    params: list[Any] = []
    if args.style:
        clauses.append("r.style_id = ?")
        params.append(int(get_style(store, args.style)["id"]))
    if args.spirit:
        clauses.append("r.spirit_lot_id = ?")
        params.append(int(get_spirit(store, args.spirit)["id"]))
    if args.variance_flagged:
        clauses.append("r.variance_flag = 1")
    query = _RUN_SELECT + (" WHERE " + " AND ".join(clauses) if clauses else "")
    rows = store.all(query + " ORDER BY r.run_on, r.id", tuple(params))
    return {"runs": [run_view(r) for r in rows], "count": len(rows)}


def lot_list(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    on = on_date(args)
    rows = store.all(_LOT_SELECT + " ORDER BY l.created_on, l.id")
    if args.style:
        style_id = int(get_style(store, args.style)["id"])
        rows = [r for r in rows if int(r["style_id"]) == style_id]
    views = [lot_view(store, r, on) for r in rows]
    if args.status:
        status = require_choice(args.status, "status", LOT_STATUSES)
        views = [v for v in views if v["status"] == status]
    if args.eligible:
        views = [v for v in views if v["clearance_eligible"]]
    return {"lots": views, "count": len(views), "as_of": on.isoformat()}


def ageing_view(row: sqlite3.Row) -> dict[str, Any]:
    return {
        "id": int(row["id"]),
        "vessel_kind": row["vessel_kind"],
        "vessel_ref": row["vessel_ref"],
        "started_on": row["started_on"],
        "ended_on": row["ended_on"],
        "status": row["status"],
        "notes": row["notes"],
    }


def gauging_view(row: sqlite3.Row) -> dict[str, Any]:
    return {
        "id": int(row["id"]),
        "gauged_on": row["gauged_on"],
        "previous_l": litres(int(row["previous_volume_ml"])),
        "measured_l": litres(int(row["measured_volume_ml"])),
        "loss_l": litres(int(row["loss_ml"])),
        "days_since_previous": int(row["days_since_previous"]),
        "annual_evaporation_pct": _pct(int(row["annual_evaporation_pct_x100"])),
        "notes": row["notes"],
    }


def lab_view(row: sqlite3.Row) -> dict[str, Any]:
    return {
        "id": int(row["id"]),
        "checked_on": row["checked_on"],
        "alcohol_pct": _pct(int(row["alcohol_x100"])),
        "sugar_g_l": _sugar(int(row["sugar_x10"])),
        "volatile_acidity_g_l": format_scaled(int(row["volatile_acidity_x100"]), 100),
        "free_so2_mg_l": int(row["free_so2_mg_l"]),
        "passed": bool(row["passed"]),
        "analyst": row["analyst"],
        "notes": row["notes"],
    }


def ageing_add(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    kind = require_choice(args.vessel_kind, "vessel-kind", VESSEL_KINDS)
    on = on_date(args)
    with store.write(args.actor):
        lot = get_lot(store, args.lot)
        _require_ageing_lot(lot, "assign ageing")
        _require_on_or_after(on, str(lot["created_on"]), "ageing assignment")
        allowed = str(lot["ageing_vessel"])
        if allowed != "both" and allowed != kind:
            raise TransitionError(
                f"style {lot['style_code']} ages in {allowed} only;"
                f" a {kind} assignment is not allowed"
            )
        ageing_id = _insert(
            store,
            "fortified_ageing",
            lot_id=lot["id"],
            vessel_kind=kind,
            vessel_ref=require_text(args.vessel_ref, "vessel-ref"),
            started_on=on.isoformat(),
            ended_on=None,
            status="active",
            notes=optional_text(args.notes),
            actor=args.actor,
            created_at=now_iso(),
        )
        _audit(
            store,
            args.actor,
            "ageing_add",
            "fortified_lots",
            int(lot["id"]),
            code=lot["code"],
            ageing_id=ageing_id,
            vessel_kind=kind,
        )
    row = store.one("SELECT * FROM fortified_ageing WHERE id = ?", (ageing_id,))
    if row is None:
        raise ValidationError("ageing assignment unavailable")
    return {
        "ageing": ageing_view(row),
        "lot": lot_view(store, get_lot(store, args.lot), on),
    }


def gauge_add(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    measured_ml = parse_litres(args.measured_l, "measured-l")
    on = on_date(args)
    with store.write(args.actor):
        lot = get_lot(store, args.lot)
        _require_ageing_lot(lot, "gauge")
        _require_on_or_after(on, str(lot["created_on"]), "gauging")
        previous_ml = _remaining_ml(store, lot)
        if previous_ml <= 0:
            raise TransitionError(f"lot {lot['code']} holds no wine to gauge")
        if measured_ml > previous_ml:
            raise ValidationError(
                f"measured {litres(measured_ml)} L exceeds the"
                f" {litres(previous_ml)} L on record; record a feeding"
                " first if wine was added"
            )
        last = store.one(
            "SELECT gauged_on FROM fortified_gaugings WHERE lot_id = ?"
            " ORDER BY gauged_on DESC, id DESC LIMIT 1",
            (lot["id"],),
        )
        if last is not None:
            reference = date.fromisoformat(str(last["gauged_on"]))
        else:
            ageing = store.one(
                "SELECT MIN(started_on) AS first_on FROM fortified_ageing"
                " WHERE lot_id = ?",
                (lot["id"],),
            )
            reference = date.fromisoformat(
                str(ageing["first_on"])
                if ageing is not None and ageing["first_on"]
                else str(lot["created_on"])
            )
        days = (on - reference).days
        if days <= 0:
            raise ValidationError(
                f"gauging must be after {reference.isoformat()} to"
                " derive an evaporation rate"
            )
        loss_ml = previous_ml - measured_ml
        annual_x100 = loss_ml * 365 * 10000 // (previous_ml * days)
        gauging_id = _insert(
            store,
            "fortified_gaugings",
            lot_id=lot["id"],
            gauged_on=on.isoformat(),
            previous_volume_ml=previous_ml,
            measured_volume_ml=measured_ml,
            loss_ml=loss_ml,
            days_since_previous=days,
            annual_evaporation_pct_x100=annual_x100,
            notes=optional_text(args.notes),
            actor=args.actor,
            created_at=now_iso(),
        )
        status = _sync_lot_status(store, int(lot["id"]))
        _audit(
            store,
            args.actor,
            "gauge_add",
            "fortified_lots",
            int(lot["id"]),
            code=lot["code"],
            gauging_id=gauging_id,
            loss_l=litres(loss_ml),
            lot_status=status,
        )
    row = store.one("SELECT * FROM fortified_gaugings WHERE id = ?", (gauging_id,))
    if row is None:
        raise ValidationError("gauging unavailable")
    return {
        "gauging": gauging_view(row),
        "lot": lot_view(store, get_lot(store, args.lot), on),
    }


def flor_check(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    status = require_choice(args.flor_status, "flor-status", FLOR_STATUSES)
    coverage = _parse_pct(args.coverage_pct, "coverage-pct") if args.coverage_pct else 0
    on = on_date(args)
    with store.write(args.actor):
        lot = get_lot(store, args.lot)
        _require_ageing_lot(lot, "check flor on")
        if not lot["flor_required"]:
            raise TransitionError(
                f"style {lot['style_code']} is not flor-aged;"
                " flor checks do not apply"
            )
        _require_on_or_after(on, str(lot["created_on"]), "flor check")
        check_id = _insert(
            store,
            "fortified_flor_checks",
            lot_id=lot["id"],
            checked_on=on.isoformat(),
            flor_status=status,
            coverage_pct_x100=coverage,
            action=optional_text(args.action),
            notes=optional_text(args.notes),
            actor=args.actor,
            created_at=now_iso(),
        )
        _audit(
            store,
            args.actor,
            "flor_check",
            "fortified_lots",
            int(lot["id"]),
            code=lot["code"],
            check_id=check_id,
            flor_status=status,
        )
    return {
        "flor_check": {
            "id": check_id,
            "lot": lot["code"],
            "checked_on": on.isoformat(),
            "flor_status": status,
            "coverage_pct": _pct(coverage),
            "action": optional_text(args.action),
        },
        "lot": lot_view(store, get_lot(store, args.lot), on),
    }


def flor_feed(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    volume_ml = parse_litres(args.volume_l, "volume-l")
    if volume_ml <= 0:
        raise ValidationError("volume-l must be positive")
    on = on_date(args)
    with store.write(args.actor):
        dest = get_lot(store, args.lot)
        source = get_lot(store, args.source)
        if int(source["id"]) == int(dest["id"]):
            raise ValidationError("a lot cannot feed itself")
        _require_ageing_lot(dest, "feed")
        _require_ageing_lot(source, "draw feeding wine from")
        if not dest["flor_required"]:
            raise TransitionError(
                f"style {dest['style_code']} is not flor-aged;" " feedings do not apply"
            )
        if int(source["style_id"]) != int(dest["style_id"]):
            raise ValidationError(
                f"feeding wine must be the same style:"
                f" {source['code']} is {source['style_code']},"
                f" {dest['code']} is {dest['style_code']}"
            )
        _require_on_or_after(on, str(dest["created_on"]), "feeding")
        _require_on_or_after(on, str(source["created_on"]), "feeding")
        if _age_days_x10(source, on) >= _age_days_x10(dest, on):
            raise TransitionError(
                f"flor feedings use younger wine: {source['code']} is"
                f" not younger than {dest['code']}"
            )
        source_remaining = _remaining_ml(store, source)
        if volume_ml > source_remaining:
            raise InsufficientError(
                f"lot {source['code']} holds {litres(source_remaining)} L;"
                f" the feeding needs {litres(volume_ml)} L"
            )
        dest_remaining = _remaining_ml(store, dest)
        total_ml = dest_remaining + volume_ml
        # Re-weight alcohol, sugar and average age over the new volume.
        alcohol = (
            dest_remaining * int(dest["alcohol_x100"])
            + volume_ml * int(source["alcohol_x100"])
        ) // total_ml
        sugar = (
            dest_remaining * int(dest["sugar_x10"])
            + volume_ml * int(source["sugar_x10"])
        ) // total_ml
        weighted_age_x10 = (
            dest_remaining * _age_days_x10(dest, on)
            + volume_ml * _age_days_x10(source, on)
        ) // total_ml
        elapsed_x10 = (on - date.fromisoformat(str(dest["created_on"]))).days * 10
        age_credit = max(0, weighted_age_x10 - elapsed_x10)
        feeding_id = _insert(
            store,
            "fortified_feedings",
            source_lot_id=source["id"],
            dest_lot_id=dest["id"],
            volume_ml=volume_ml,
            fed_on=on.isoformat(),
            notes=optional_text(args.notes),
            actor=args.actor,
            created_at=now_iso(),
        )
        store.conn.execute(
            "UPDATE fortified_lots SET alcohol_x100 = ?, sugar_x10 = ?,"
            " age_credit_days_x10 = ? WHERE id = ?",
            (alcohol, sugar, age_credit, dest["id"]),
        )
        _sync_lot_status(store, int(source["id"]))
        _audit(
            store,
            args.actor,
            "flor_feed",
            "fortified_lots",
            int(dest["id"]),
            code=dest["code"],
            feeding_id=feeding_id,
            source=source["code"],
            volume_l=litres(volume_ml),
        )
    return {
        "feeding": {
            "id": feeding_id,
            "source": source["code"],
            "dest": dest["code"],
            "volume_l": litres(volume_ml),
            "fed_on": on.isoformat(),
        },
        "lot": lot_view(store, get_lot(store, args.lot), on),
        "source_lot": lot_view(store, get_lot(store, args.source), on),
    }


def _parse_components(
    raw: list[str] | None,
) -> list[tuple[str, int]]:
    if not raw or len(raw) < 2:
        raise ValidationError(
            "a blend needs at least two --component LOT:VOLUME_L entries"
        )
    parsed: list[tuple[str, int]] = []
    seen: set[str] = set()
    for entry in raw:
        ref, sep, volume = entry.rpartition(":")
        if not sep or not ref.strip():
            raise ValidationError(f"component {entry!r} must look like LOT:VOLUME_L")
        ref = ref.strip()
        if ref.casefold() in seen:
            raise ValidationError(f"component {ref!r} is listed twice")
        seen.add(ref.casefold())
        volume_ml = parse_litres(volume.strip(), "component volume")
        if volume_ml <= 0:
            raise ValidationError(f"component {ref!r} volume must be positive")
        parsed.append((ref, volume_ml))
    return parsed


def blend_add(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    code = require_code(args.code)
    components = _parse_components(args.component)
    claimed = (
        require_int(args.claim_indication, "claim-indication")
        if args.claim_indication
        else None
    )
    if claimed is not None and claimed not in INDICATION_YEARS:
        raise ValidationError("claim-indication must be one of: 10, 20, 30, 40")
    on = on_date(args)
    with store.write(args.actor):
        style = get_style(store, args.style)
        if style["status"] != "active":
            raise TransitionError(
                f"style {style['code']} is {style['status']}; no new blends"
            )
        if claimed is not None and not style["age_indication"]:
            raise ValidationError(
                f"style {style['code']} carries no average-age indication"
            )
        sources: list[tuple[sqlite3.Row, int]] = []
        for ref, volume_ml in components:
            source = get_lot(store, ref)
            _require_ageing_lot(source, "blend from")
            if int(source["style_id"]) != int(style["id"]):
                raise ValidationError(
                    f"component {source['code']} is"
                    f" {source['style_code']}, not {style['code']}"
                )
            _require_on_or_after(on, str(source["created_on"]), "blend")
            remaining = _remaining_ml(store, source)
            if volume_ml > remaining:
                raise InsufficientError(
                    f"lot {source['code']} holds {litres(remaining)} L;"
                    f" the blend needs {litres(volume_ml)} L"
                )
            sources.append((source, volume_ml))
        total_ml = sum(v for _, v in sources)
        alcohol = sum(v * int(s["alcohol_x100"]) for s, v in sources) // total_ml
        sugar = sum(v * int(s["sugar_x10"]) for s, v in sources) // total_ml
        average_age_x10 = sum(v * _age_days_x10(s, on) for s, v in sources) // total_ml
        indication = (
            _indication_years(average_age_x10) if style["age_indication"] else None
        )
        if claimed is not None and (indication is None or claimed > indication):
            raise TransitionError(
                f"average age {format_scaled(average_age_x10 * 10 // 3653, 10)}"
                f" years does not meet a {claimed}-year indication"
            )
        try:
            lot_id = _insert(
                store,
                "fortified_lots",
                code=code,
                style_id=style["id"],
                source_kind="blend",
                base_ref=", ".join(str(s["code"]) for s, _ in sources),
                vintage_year=None,
                initial_volume_ml=total_ml,
                alcohol_x100=alcohol,
                sugar_x10=sugar,
                age_credit_days_x10=average_age_x10,
                created_on=on.isoformat(),
                status="ageing",
                notes=optional_text(args.notes),
                actor=args.actor,
                created_at=now_iso(),
            )
        except sqlite3.IntegrityError as exc:
            raise conflict_or_validation(
                exc, f"fortified lot {code!r} already exists"
            ) from exc
        blend_id = _insert(
            store,
            "fortified_blends",
            lot_id=lot_id,
            style_id=style["id"],
            total_volume_ml=total_ml,
            weighted_alcohol_x100=alcohol,
            weighted_sugar_x10=sugar,
            average_age_days_x10=average_age_x10,
            indication_years=indication,
            claimed_indication_years=claimed,
            blended_on=on.isoformat(),
            notes=optional_text(args.notes),
            actor=args.actor,
            created_at=now_iso(),
        )
        for source, volume_ml in sources:
            _insert(
                store,
                "fortified_blend_components",
                blend_id=blend_id,
                source_lot_id=source["id"],
                volume_ml=volume_ml,
                age_days_x10=_age_days_x10(source, on),
                alcohol_x100=int(source["alcohol_x100"]),
                sugar_x10=int(source["sugar_x10"]),
                actor=args.actor,
                created_at=now_iso(),
            )
            _sync_lot_status(store, int(source["id"]))
        _audit(
            store,
            args.actor,
            "blend_add",
            "fortified_lots",
            lot_id,
            code=code,
            style=style["code"],
            blend_id=blend_id,
            components=len(sources),
            indication_years=indication,
        )
    return {
        "blend": {
            "id": blend_id,
            "lot": code,
            "style": style["code"],
            "total_volume_l": litres(total_ml),
            "weighted_alcohol_pct": _pct(alcohol),
            "weighted_sugar_g_l": _sugar(sugar),
            "average_age_years": format_scaled(average_age_x10 * 10 // 3653, 10),
            "indication_years": indication,
            "claimed_indication_years": claimed,
            "components": [
                {"lot": s["code"], "volume_l": litres(v)} for s, v in sources
            ],
            "blended_on": on.isoformat(),
        },
        "lot": lot_view(store, get_lot(store, code), on),
    }


def lab_add(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    alcohol = _parse_pct(args.alcohol, "alcohol")
    sugar = _parse_sugar(args.sugar, "sugar")
    volatile = parse_scaled(
        args.volatile_acidity or "0", "volatile-acidity", 100, minimum=0, maximum=1000
    )
    so2 = (
        require_int(args.free_so2, "free-so2", minimum=0, maximum=500)
        if args.free_so2 is not None
        else 0
    )
    on = on_date(args)
    with store.write(args.actor):
        lot = get_lot(store, args.lot)
        _require_ageing_lot(lot, "lab-check")
        _require_on_or_after(on, str(lot["created_on"]), "lab check")
        passed = int(lot["alcohol_min_x100"]) <= alcohol <= int(
            lot["alcohol_max_x100"]
        ) and int(lot["sugar_min_x10"]) <= sugar <= int(lot["sugar_max_x10"])
        lab_id = _insert(
            store,
            "fortified_lab_checks",
            lot_id=lot["id"],
            checked_on=on.isoformat(),
            alcohol_x100=alcohol,
            sugar_x10=sugar,
            volatile_acidity_x100=volatile,
            free_so2_mg_l=so2,
            passed=1 if passed else 0,
            analyst=optional_text(args.analyst),
            notes=optional_text(args.notes),
            actor=args.actor,
            created_at=now_iso(),
        )
        _audit(
            store,
            args.actor,
            "lab_add",
            "fortified_lots",
            int(lot["id"]),
            code=lot["code"],
            lab_id=lab_id,
            passed=passed,
        )
    row = store.one("SELECT * FROM fortified_lab_checks WHERE id = ?", (lab_id,))
    if row is None:
        raise ValidationError("lab check unavailable")
    return {
        "lab_check": lab_view(row),
        "lot": lot_view(store, get_lot(store, args.lot), on),
    }


def clearance(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    on = on_date(args)
    lot = get_lot(store, args.lot)
    gates = clearance_gates(store, lot, on)
    return {
        "lot": lot["code"],
        "style": lot["style_code"],
        "as_of": on.isoformat(),
        "eligible": _remaining_ml(store, lot) > 0 and all(g["met"] for g in gates),
        "gates": gates,
        "unmet_gates": [g["gate"] for g in gates if not g["met"]],
    }


def release_add(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    volume_ml = parse_litres(args.volume_l, "volume-l")
    if volume_ml <= 0:
        raise ValidationError("volume-l must be positive")
    destination = require_choice(args.destination, "destination", RELEASE_DESTINATIONS)
    on = on_date(args)
    with store.write(args.actor):
        lot = get_lot(store, args.lot)
        _require_ageing_lot(lot, "release")
        _require_on_or_after(on, str(lot["created_on"]), "release")
        gates = clearance_gates(store, lot, on)
        unmet = [g for g in gates if not g["met"]]
        if unmet:
            raise TransitionError(
                f"lot {lot['code']} is not cleared for release; unmet"
                " gates: " + "; ".join(f"{g['gate']} ({g['detail']})" for g in unmet)
            )
        remaining = _remaining_ml(store, lot)
        if volume_ml > remaining:
            raise InsufficientError(
                f"lot {lot['code']} holds {litres(remaining)} L;"
                f" the release needs {litres(volume_ml)} L"
            )
        indication = (
            _indication_years(_age_days_x10(lot, on)) if lot["age_indication"] else None
        )
        release_id = _insert(
            store,
            "fortified_releases",
            lot_id=lot["id"],
            volume_ml=volume_ml,
            destination=destination,
            reference=optional_text(args.reference),
            indication_years=indication,
            released_on=on.isoformat(),
            notes=optional_text(args.notes),
            actor=args.actor,
            created_at=now_iso(),
        )
        status = _sync_lot_status(store, int(lot["id"]))
        _audit(
            store,
            args.actor,
            "release_add",
            "fortified_lots",
            int(lot["id"]),
            code=lot["code"],
            release_id=release_id,
            volume_l=litres(volume_ml),
            destination=destination,
            lot_status=status,
        )
    return {
        "release": {
            "id": release_id,
            "lot": lot["code"],
            "volume_l": litres(volume_ml),
            "destination": destination,
            "reference": optional_text(args.reference),
            "indication_years": indication,
            "released_on": on.isoformat(),
        },
        "lot": lot_view(store, get_lot(store, args.lot), on),
    }


def release_list(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    clauses: list[str] = []
    params: list[Any] = []
    if args.lot:
        clauses.append("r.lot_id = ?")
        params.append(int(get_lot(store, args.lot)["id"]))
    query = (
        "SELECT r.*, l.code AS lot_code FROM fortified_releases r"  # noqa: S608
        " JOIN fortified_lots l ON l.id = r.lot_id"
        + (" WHERE " + " AND ".join(clauses) if clauses else "")
        + " ORDER BY r.released_on, r.id"
    )
    rows = store.all(query, tuple(params))
    return {
        "releases": [
            {
                "id": int(r["id"]),
                "lot": r["lot_code"],
                "volume_l": litres(int(r["volume_ml"])),
                "destination": r["destination"],
                "reference": r["reference"],
                "indication_years": r["indication_years"],
                "released_on": r["released_on"],
            }
            for r in rows
        ],
        "count": len(rows),
        "total_l": litres(sum(int(r["volume_ml"]) for r in rows)),
    }


def _age_band(age_days_x10: int) -> str:
    years_x10 = age_days_x10 * 10 // 3653
    if years_x10 < 20:
        return "under_2y"
    if years_x10 < 50:
        return "2_to_5y"
    if years_x10 < 100:
        return "5_to_10y"
    if years_x10 < 200:
        return "10_to_20y"
    return "20y_plus"


def report(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    on = on_date(args)
    styles = store.all("SELECT * FROM fortified_styles ORDER BY code")
    lots = store.all(_LOT_SELECT + " ORDER BY l.created_on, l.id")
    bands = ("under_2y", "2_to_5y", "5_to_10y", "10_to_20y", "20y_plus")
    stock_by_style: list[dict[str, Any]] = []
    approaching: list[dict[str, Any]] = []
    indications: list[dict[str, Any]] = []
    for style in styles:
        style_lots = [lot for lot in lots if int(lot["style_id"]) == int(style["id"])]
        band_ml = dict.fromkeys(bands, 0)
        remaining_ml = 0
        for lot in style_lots:
            left = _remaining_ml(store, lot)
            if left <= 0:
                continue
            remaining_ml += left
            band_ml[_age_band(_age_days_x10(lot, on))] += left
            months_left_x10 = int(style["min_age_months"]) * 10 - _age_months_x10(
                lot, on
            )
            if 0 < months_left_x10 <= APPROACHING_AGE_MONTHS * 10:
                approaching.append(
                    {
                        "lot": lot["code"],
                        "style": style["code"],
                        "remaining_l": litres(left),
                        "months_to_minimum_age": format_scaled(months_left_x10, 10),
                    }
                )
            if style["age_indication"]:
                indication = _indication_years(_age_days_x10(lot, on))
                if indication is not None:
                    indications.append(
                        {
                            "lot": lot["code"],
                            "style": style["code"],
                            "remaining_l": litres(left),
                            "indication_years": indication,
                        }
                    )
        stock_by_style.append(
            {
                "style": style["code"],
                "family": style["family"],
                "lots": len(style_lots),
                "remaining_l": litres(remaining_ml),
                "age_bands_l": {b: litres(band_ml[b]) for b in bands},
            }
        )
    spirits = store.all("SELECT * FROM fortified_spirit_lots ORDER BY received_on, id")
    spirit_views = [spirit_view(store, s) for s in spirits]
    evaporated_ml = _int_scalar(
        store, "SELECT COALESCE(SUM(loss_ml), 0) FROM fortified_gaugings"
    )
    gaugings = store.all("SELECT * FROM fortified_gaugings")
    released_ml = _int_scalar(
        store, "SELECT COALESCE(SUM(volume_ml), 0) FROM fortified_releases"
    )
    eligible = [
        lot_view(store, lot, on)
        for lot in lots
        if _remaining_ml(store, lot) > 0
        and all(g["met"] for g in clearance_gates(store, lot, on))
    ]
    return {
        "as_of": on.isoformat(),
        "stock_by_style": stock_by_style,
        "total_remaining_l": litres(
            sum(
                _remaining_ml(store, lot)
                for lot in lots
                if _remaining_ml(store, lot) > 0
            )
        ),
        "spirit_lots": spirit_views,
        "spirit_used_l": litres(
            sum(_spirit_used_ml(store, int(s["id"])) for s in spirits)
        ),
        "spirit_remaining_l": litres(
            sum(
                int(s["volume_ml"]) - _spirit_used_ml(store, int(s["id"]))
                for s in spirits
            )
        ),
        "evaporation_loss_l": litres(evaporated_ml),
        "gaugings": len(gaugings),
        "avg_annual_evaporation_pct": _pct(
            sum(int(g["annual_evaporation_pct_x100"]) for g in gaugings)
            // len(gaugings)
        )
        if gaugings
        else None,
        "released_l": litres(released_ml),
        "approaching_minimum_age": approaching,
        "age_indications_available": indications,
        "clearance_eligible": [v["code"] for v in eligible],
    }


def register(sub: argparse._SubParsersAction[Any]) -> None:
    fortified = sub.add_parser(
        "fortified", help="fortified wine production"
    ).add_subparsers(dest="fortified_command", required=True)

    def add(
        name: str, help_text: str, handler: Callable[..., dict[str, Any]]
    ) -> argparse.ArgumentParser:
        parser: argparse.ArgumentParser = fortified.add_parser(name, help=help_text)
        parser.set_defaults(handler=handler)
        return parser

    p = add("style-add", "define a fortified style", style_add)
    p.add_argument("code")
    p.add_argument("--name", required=True)
    p.add_argument("--family", required=True, choices=FAMILIES)
    p.add_argument("--alcohol-min", required=True)
    p.add_argument("--alcohol-max", required=True)
    p.add_argument("--sugar-min", required=True)
    p.add_argument("--sugar-max", required=True)
    p.add_argument("--min-age-months", type=int, required=True)
    p.add_argument("--ageing-vessel", required=True, choices=AGEING_VESSELS)
    p.add_argument("--flor-required", action="store_true")
    p.add_argument("--age-indication", action="store_true")
    p.add_argument("--notes")
    p = add("style-list", "fortified styles and their rules", style_list)
    p.add_argument("--family", choices=FAMILIES)
    p.add_argument("--status", choices=STYLE_STATUSES)
    p = add("spirit-add", "receive a grape-spirit lot", spirit_add)
    p.add_argument("code")
    p.add_argument("--supplier")
    p.add_argument("--strength", required=True)
    p.add_argument("--volume-l", required=True)
    p.add_argument("--cost-per-litre")
    p.add_argument("--on")
    p.add_argument("--notes")
    p = add("spirit-status", "retire or reactivate a spirit lot", spirit_status)
    p.add_argument("spirit")
    p.add_argument("status", choices=SPIRIT_STATUSES)
    p = add("spirit-list", "spirit stock and drawdown", spirit_list)
    p.add_argument("--status", choices=SPIRIT_STATUSES)
    p = add("plan", "compute the spirit addition for a target", fortify_plan)
    p.add_argument("--spirit", required=True)
    p.add_argument("--base-volume-l", required=True)
    p.add_argument("--base-alcohol", required=True)
    p.add_argument("--base-sugar")
    p.add_argument("--target-alcohol", required=True)
    p = add("run-add", "fortify a base wine into a new lot", run_add)
    p.add_argument("code")
    p.add_argument("--style", required=True)
    p.add_argument("--spirit", required=True)
    p.add_argument("--base-ref", required=True)
    p.add_argument("--base-volume-l", required=True)
    p.add_argument("--base-alcohol", required=True)
    p.add_argument("--base-sugar", required=True)
    p.add_argument("--target-alcohol", required=True)
    p.add_argument("--actual-spirit-l")
    p.add_argument("--vintage-year", type=int)
    p.add_argument("--override-reason")
    p.add_argument("--operator", required=True)
    p.add_argument("--on")
    p.add_argument("--notes")
    p = add("run-list", "fortification runs", run_list)
    p.add_argument("--style")
    p.add_argument("--spirit")
    p.add_argument("--variance-flagged", action="store_true")
    p = add("lot-list", "fortified lots with age and clearance", lot_list)
    p.add_argument("--style")
    p.add_argument("--status", choices=LOT_STATUSES)
    p.add_argument("--eligible", action="store_true")
    p.add_argument("--on")
    p = add("ageing-add", "assign a lot to a cask or bottle", ageing_add)
    p.add_argument("lot")
    p.add_argument("--vessel-kind", required=True, choices=VESSEL_KINDS)
    p.add_argument("--vessel-ref", required=True)
    p.add_argument("--on")
    p.add_argument("--notes")
    p = add("gauge-add", "gauge a lot; derives evaporation", gauge_add)
    p.add_argument("lot")
    p.add_argument("--measured-l", required=True)
    p.add_argument("--on")
    p.add_argument("--notes")
    p = add("flor-check", "record a flor veil check", flor_check)
    p.add_argument("lot")
    p.add_argument("--flor-status", required=True, choices=FLOR_STATUSES)
    p.add_argument("--coverage-pct")
    p.add_argument("--action")
    p.add_argument("--on")
    p.add_argument("--notes")
    p = add("flor-feed", "feed a flor lot with younger wine", flor_feed)
    p.add_argument("lot")
    p.add_argument("--source", required=True)
    p.add_argument("--volume-l", required=True)
    p.add_argument("--on")
    p.add_argument("--notes")
    p = add("blend-add", "blend lots of one style", blend_add)
    p.add_argument("code")
    p.add_argument("--style", required=True)
    p.add_argument(
        "--component", action="append", help="LOT:VOLUME_L, repeat per component"
    )
    p.add_argument("--claim-indication", type=int, choices=INDICATION_YEARS)
    p.add_argument("--on")
    p.add_argument("--notes")
    p = add("lab-add", "record a lab check against the style", lab_add)
    p.add_argument("lot")
    p.add_argument("--alcohol", required=True)
    p.add_argument("--sugar", required=True)
    p.add_argument("--volatile-acidity")
    p.add_argument("--free-so2", type=int)
    p.add_argument("--analyst")
    p.add_argument("--on")
    p.add_argument("--notes")
    p = add("clearance", "release gates for a lot", clearance)
    p.add_argument("lot")
    p.add_argument("--on")
    p = add("release-add", "release cleared wine to bottling", release_add)
    p.add_argument("lot")
    p.add_argument("--volume-l", required=True)
    p.add_argument("--destination", required=True, choices=RELEASE_DESTINATIONS)
    p.add_argument("--reference")
    p.add_argument("--on")
    p.add_argument("--notes")
    p = add("release-list", "releases to bottling or bulk", release_list)
    p.add_argument("--lot")
    p = add("report", "stock, spirit, evaporation, indications", report)
    p.add_argument("--on")
