"""Sparkling programme: tirage, lees ageing, riddling and disgorging.

A sparkling batch starts at tirage: a base wine lot that is ageing
or ready is bottled with yeast and sugar (the liqueur de tirage),
and the lot volume is deducted immediately -- the wine is in bottle
from that moment and never returns to the lot, so cancelling a
batch writes its remaining bottles off as a loss instead of
restoring volume. The base lot need not carry the ``sparkling``
style (a white base wine is normal), but a non-sparkling style is
flagged as a warning so a red lot bottled by mistake is visible.

Lifecycle: tirage -> ageing_on_lees -> riddling -> disgorged ->
finished, with cancellation possible any time before the first
disgorgement. Riddling and disgorging are gated on the batch's
minimum lees age in completed months; the gate is hard, and the
only way past it early is an explicit ``--override-reason`` that is
stored on the batch and written to the audit log. Disgorging may
happen in several tranches (each with its own dosage, from which
the sweetness category is derived, and closure); finishing requires
no bottles left on lees. Breakage and other losses are recorded
per stage with a reason, so remaining bottles on lees are always
filled minus losses minus disgorged. Pressure readings warn when a
traditional-method batch sits outside 4.0-6.5 bar or drifts more
than a bar from its target.
"""

from __future__ import annotations

import argparse
import sqlite3
from datetime import date
from typing import Any

from caskly.cellar import get_lot
from caskly.errors import (
    InsufficientError,
    NotFoundError,
    TransitionError,
    ValidationError,
    conflict_or_validation,
)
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
    require_int,
    require_text,
)

METHODS = ("traditional", "transfer", "ancestral")
STATUSES = (
    "tirage",
    "ageing_on_lees",
    "riddling",
    "disgorged",
    "finished",
    "cancelled",
)
ON_LEES = ("tirage", "ageing_on_lees", "riddling")
RIDDLE_METHODS = ("hand", "gyropalette")
CLOSURES = ("cork", "crown", "screwcap", "glass_stopper")
LOSS_KINDS = ("breakage", "leakage", "oxidised", "sample", "cancelled", "other")
# Traditional-method bottle pressure that reads as healthy, bar x10.
PRESSURE_LOW_X10 = 40
PRESSURE_HIGH_X10 = 65
DEFAULT_MIN_LEES_MONTHS = 9


def sweetness_category(dosage_x100: int) -> str:
    """EU sweetness category from dosage in g/L x100.

    Boundaries follow the usual labelling bands: brut nature under
    3 g/L, extra brut under 6, brut under 12, extra dry 12-17, dry
    17-32, demi-sec 32-50 and doux above 50. A value exactly on a
    boundary belongs to the sweeter band above it except at the
    top of the extra-dry/dry/demi-sec ranges, which are inclusive.
    """
    if dosage_x100 < 300:
        return "brut_nature"
    if dosage_x100 < 600:
        return "extra_brut"
    if dosage_x100 < 1200:
        return "brut"
    if dosage_x100 <= 1700:
        return "extra_dry"
    if dosage_x100 <= 3200:
        return "dry"
    if dosage_x100 <= 5000:
        return "demi_sec"
    return "doux"


def completed_months(start: date, end: date) -> int:
    """Whole calendar months between two dates (never negative)."""
    months = (end.year - start.year) * 12 + (end.month - start.month)
    if end.day < start.day:
        months -= 1
    return max(0, months)


def get_batch(store: Store, ref: str) -> sqlite3.Row:
    """Resolve a sparkling batch by code (case-insensitive) or id."""
    row = store.one(
        "SELECT b.*, l.code AS lot_code, l.name AS lot_name,"
        " l.vintage AS lot_vintage, l.style AS lot_style,"
        " l.status AS lot_status FROM sparkling_batches b"
        " JOIN wine_lots l ON l.id = b.lot_id"
        " WHERE b.code = ? COLLATE NOCASE OR b.id = ?",
        (ref, int(ref) if ref.isdigit() else -1),
    )
    if row is None:
        raise NotFoundError(f"no sparkling batch {ref!r}")
    return row


def _losses(store: Store, batch_id: int) -> list[sqlite3.Row]:
    return store.all(
        "SELECT * FROM sparkling_losses WHERE batch_id = ? ORDER BY id",
        (batch_id,),
    )


def _loss_total(store: Store, batch_id: int) -> int:
    return int(
        store.scalar(
            "SELECT COALESCE(SUM(bottles), 0) FROM sparkling_losses"
            " WHERE batch_id = ?",
            (batch_id,),
        )
        or 0
    )


def _remaining(store: Store, batch: sqlite3.Row) -> int:
    """Bottles still on lees: filled - losses - disgorged."""
    return (
        int(batch["bottles_filled"])
        - _loss_total(store, int(batch["id"]))
        - int(batch["disgorged_bottles"])
    )


def _riddling(store: Store, batch_id: int) -> list[sqlite3.Row]:
    return store.all(
        "SELECT * FROM sparkling_riddling WHERE batch_id = ? ORDER BY id",
        (batch_id,),
    )


def _pressure(store: Store, batch_id: int) -> list[sqlite3.Row]:
    return store.all(
        "SELECT * FROM sparkling_pressure WHERE batch_id = ?" " ORDER BY read_on, id",
        (batch_id,),
    )


def _disgorgements(store: Store, batch_id: int) -> list[sqlite3.Row]:
    return store.all(
        "SELECT * FROM sparkling_disgorgements WHERE batch_id = ? ORDER BY id",
        (batch_id,),
    )


def _pressure_warnings(batch: sqlite3.Row, pressure_x10: int) -> list[str]:
    warnings: list[str] = []
    if str(batch["method"]) == "traditional" and not (
        PRESSURE_LOW_X10 <= pressure_x10 <= PRESSURE_HIGH_X10
    ):
        warnings.append(
            f"pressure {format_scaled(pressure_x10, 10)} bar is outside"
            " the 4-6.5 bar traditional-method range"
        )
    target = int(batch["target_pressure_bar_x10"])
    if abs(pressure_x10 - target) > 10:
        warnings.append(
            f"pressure {format_scaled(pressure_x10, 10)} bar is more"
            f" than 1 bar from the {format_scaled(target, 10)} bar target"
        )
    return warnings


def batch_view(
    store: Store, batch: sqlite3.Row, *, as_of: date | None = None
) -> dict[str, Any]:
    view = row_dict(batch) or {}
    as_of = as_of or date.today()
    tirage_on = parse_date(str(batch["tirage_on"]))
    losses = [row_dict(row) or {} for row in _losses(store, int(batch["id"]))]
    loss_total = sum(int(loss["bottles"]) for loss in losses)
    disgorged = int(batch["disgorged_bottles"])
    filled = int(batch["bottles_filled"])
    remaining = filled - loss_total - disgorged
    riddling = [row_dict(row) or {} for row in _riddling(store, int(batch["id"]))]
    pressure = []
    latest_pressure_x10: int | None = None
    for row in _pressure(store, int(batch["id"])):
        entry = row_dict(row) or {}
        latest_pressure_x10 = int(entry.pop("pressure_bar_x10"))
        entry["pressure_bar"] = format_scaled(latest_pressure_x10, 10)
        pressure.append(entry)
    disgorgements = []
    for row in _disgorgements(store, int(batch["id"])):
        entry = row_dict(row) or {}
        entry["dosage_g_per_l"] = format_scaled(
            int(entry.pop("dosage_g_per_l_x100")), 100
        )
        disgorgements.append(entry)
    # Lees age runs to disgorging/finishing/cancellation, else today.
    end_text = batch["finished_on"] or batch["cancelled_on"] or batch["disgorged_on"]
    lees_end = parse_date(str(end_text)) if end_text else as_of
    if str(batch["status"]) in ON_LEES:
        lees_end = as_of
    lees_months = completed_months(tirage_on, lees_end)
    view["yeast_g_per_l"] = format_scaled(int(view.pop("yeast_g_per_l_x100")), 100)
    view["sugar_g_per_l"] = format_scaled(int(view.pop("sugar_g_per_l_x100")), 100)
    view["target_pressure_bar"] = format_scaled(
        int(view.pop("target_pressure_bar_x10")), 10
    )
    dosage = view.pop("dosage_g_per_l_x100")
    view["dosage_g_per_l"] = (
        format_scaled(int(dosage), 100) if dosage is not None else None
    )
    view["volume_ml"] = filled * int(batch["bottle_ml"])
    view["volume_l"] = format_scaled(filled * int(batch["bottle_ml"]), 1000)
    view["losses"] = losses
    view["loss_bottles"] = loss_total
    view["remaining_on_lees"] = remaining
    view["riddling"] = riddling
    view["riddling_records"] = len(riddling)
    view["bottles_turned_total"] = sum(
        int(entry["bottles_turned"]) for entry in riddling
    )
    view["pressure_readings"] = pressure
    view["latest_pressure_bar"] = pressure[-1]["pressure_bar"] if pressure else None
    view["disgorgements"] = disgorgements
    view["lees_age_days"] = max(0, (lees_end - tirage_on).days)
    view["lees_age_months"] = lees_months
    view["lees_gate_met"] = lees_months >= int(batch["min_lees_months"])
    view["disgorge_yield_pct"] = percent(disgorged, filled) if disgorged else None
    view["loss_pct"] = percent(loss_total, filled)
    warnings: list[str] = []
    if str(batch["lot_style"]) != "sparkling":
        warnings.append(
            f"base lot style is {batch['lot_style']}, not sparkling;"
            " check this is the intended base wine"
        )
    if str(batch["status"]) in ON_LEES and not view["lees_gate_met"]:
        warnings.append(
            f"lees age {lees_months} months is under the"
            f" {batch['min_lees_months']}-month minimum"
        )
    if view["lees_override_reason"]:
        warnings.append(
            "lees minimum was overridden: " + str(view["lees_override_reason"])
        )
    if latest_pressure_x10 is not None:
        warnings.extend(_pressure_warnings(batch, latest_pressure_x10))
    if loss_total and percent(loss_total, filled) > 5:
        warnings.append(f"losses are {percent(loss_total, filled)}% of bottles filled")
    view["warnings"] = warnings
    return view


def _summary(view: dict[str, Any]) -> dict[str, Any]:
    return {
        "code": view["code"],
        "lot_code": view["lot_code"],
        "lot_vintage": view["lot_vintage"],
        "method": view["method"],
        "status": view["status"],
        "bottles_filled": view["bottles_filled"],
        "bottle_ml": view["bottle_ml"],
        "tirage_on": view["tirage_on"],
        "lees_age_months": view["lees_age_months"],
        "min_lees_months": view["min_lees_months"],
        "remaining_on_lees": view["remaining_on_lees"],
        "disgorged_bottles": view["disgorged_bottles"],
        "loss_bottles": view["loss_bottles"],
        "sweetness": view["sweetness"],
        "latest_pressure_bar": view["latest_pressure_bar"],
        "warnings": view["warnings"],
    }


def _audit(
    store: Store, actor: str, action: str, batch: sqlite3.Row, **details: Any
) -> None:
    store.audit(
        actor,
        f"sparkling.{action}",
        "sparkling_batches",
        int(batch["id"]),
        {"code": batch["code"], **details},
    )


def _require_status(batch: sqlite3.Row, allowed: tuple[str, ...], what: str) -> None:
    if batch["status"] not in allowed:
        raise TransitionError(
            f"sparkling batch {batch['code']} is {batch['status']}; {what}"
        )


def _check_lees_gate(
    store: Store,
    batch: sqlite3.Row,
    on: date,
    override_reason: str | None,
    action: str,
) -> str | None:
    """Enforce the minimum lees age; return an override to record."""
    months = completed_months(parse_date(str(batch["tirage_on"])), on)
    minimum = int(batch["min_lees_months"])
    if months >= minimum:
        return None
    if batch["lees_override_reason"]:
        return None  # an earlier recorded override covers the batch
    reason = optional_text(override_reason, max_len=500)
    if not reason:
        raise TransitionError(
            f"sparkling batch {batch['code']} has {months} months on"
            f" lees, under its {minimum}-month minimum; {action} is"
            " blocked (pass --override-reason to proceed anyway,"
            " recorded in the audit log)"
        )
    return reason


def _record_override(store: Store, batch: sqlite3.Row, reason: str | None) -> None:
    if reason:
        store.conn.execute(
            "UPDATE sparkling_batches SET lees_override_reason = ? WHERE id = ?",
            (reason, batch["id"]),
        )


def add_batch(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    code = require_code(args.code)
    lot = get_lot(store, args.lot)
    if lot["status"] not in ("ageing", "ready"):
        raise TransitionError(
            f"lot {lot['code']} is {lot['status']}; tirage needs an"
            " ageing or ready base wine (not must, fermenting,"
            " bottled or archived)"
        )
    method = require_choice(args.method, "method", METHODS)
    bottles = require_int(args.bottles, "bottles", minimum=1)
    bottle_ml = require_int(args.bottle_ml, "bottle-ml", minimum=100, maximum=15000)
    tirage_on = parse_date(args.on, "on") if args.on else date.today()
    yeast_x100 = parse_scaled(args.yeast_g_l, "yeast-g-l", 100, minimum=0, maximum=500)
    sugar_x100 = parse_scaled(args.sugar_g_l, "sugar-g-l", 100, minimum=0, maximum=5000)
    if method in ("traditional", "transfer") and sugar_x100 == 0:
        raise ValidationError(
            f"{method} tirage needs sugar for the second fermentation;"
            " pass --sugar-g-l above 0"
        )
    target_x10 = parse_scaled(
        args.target_pressure_bar, "target-pressure-bar", 10, minimum=10, maximum=100
    )
    min_lees = require_int(
        args.min_lees_months, "min-lees-months", minimum=0, maximum=240
    )
    needed_ml = bottles * bottle_ml
    with store.write(args.actor):
        fresh_lot = get_lot(store, args.lot)
        if fresh_lot["status"] not in ("ageing", "ready"):
            raise TransitionError(
                f"lot {fresh_lot['code']} is {fresh_lot['status']};"
                " tirage needs an ageing or ready base wine"
            )
        available_ml = int(fresh_lot["volume_ml"])
        if needed_ml > available_ml:
            raise InsufficientError(
                f"tirage of {bottles} x {bottle_ml} ml needs"
                f" {format_scaled(needed_ml, 1000)} L but lot"
                f" {fresh_lot['code']} holds"
                f" {format_scaled(available_ml, 1000)} L"
            )
        try:
            cur = store.conn.execute(
                "INSERT INTO sparkling_batches (code, lot_id, method,"
                " bottles_filled, bottle_ml, tirage_on,"
                " yeast_g_per_l_x100, sugar_g_per_l_x100,"
                " target_pressure_bar_x10, min_lees_months, notes,"
                " created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    code,
                    fresh_lot["id"],
                    method,
                    bottles,
                    bottle_ml,
                    tirage_on.isoformat(),
                    yeast_x100,
                    sugar_x100,
                    target_x10,
                    min_lees,
                    optional_text(args.notes),
                    now_iso(),
                ),
            )
        except sqlite3.IntegrityError as exc:
            raise conflict_or_validation(
                exc, f"sparkling batch {code!r} already exists"
            ) from exc
        _ = cur.lastrowid
        # The wine is in bottle from tirage: deduct it from the lot
        # in the same transaction so it cannot be promised twice.
        store.conn.execute(
            "UPDATE wine_lots SET volume_ml = volume_ml - ? WHERE id = ?",
            (needed_ml, fresh_lot["id"]),
        )
        _audit(
            store,
            args.actor,
            "tirage",
            get_batch(store, code),
            lot=fresh_lot["code"],
            bottles=bottles,
            bottle_ml=bottle_ml,
            method=method,
        )
    return {"batch": batch_view(store, get_batch(store, code))}


def list_batches(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    sql = (
        "SELECT b.*, l.code AS lot_code, l.name AS lot_name,"
        " l.vintage AS lot_vintage, l.style AS lot_style,"
        " l.status AS lot_status FROM sparkling_batches b"
        " JOIN wine_lots l ON l.id = b.lot_id WHERE 1 = 1"
    )
    params: list[Any] = []
    if args.status:
        sql += " AND b.status = ?"
        params.append(require_choice(args.status, "status", STATUSES))
    if args.method:
        sql += " AND b.method = ?"
        params.append(require_choice(args.method, "method", METHODS))
    if args.lot:
        sql += " AND b.lot_id = ?"
        params.append(get_lot(store, args.lot)["id"])
    rows = store.all(sql + " ORDER BY b.tirage_on, b.id", tuple(params))
    views = [_summary(batch_view(store, row)) for row in rows]
    return {
        "batches": views,
        "bottles_on_lees": sum(int(view["remaining_on_lees"]) for view in views),
        "bottles_disgorged": sum(int(view["disgorged_bottles"]) for view in views),
    }


def show_batch(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    as_of = parse_date(args.as_of, "as-of") if args.as_of else None
    return {"batch": batch_view(store, get_batch(store, args.code), as_of=as_of)}


def age_batch(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    batch = get_batch(store, args.code)
    _require_status(batch, ("tirage",), "only a fresh tirage moves to lees ageing")
    with store.write(args.actor):
        fresh = get_batch(store, args.code)
        _require_status(fresh, ("tirage",), "only a fresh tirage moves to lees ageing")
        store.conn.execute(
            "UPDATE sparkling_batches SET status = 'ageing_on_lees' WHERE id = ?",
            (fresh["id"],),
        )
        _audit(store, args.actor, "age", fresh)
    return {"batch": batch_view(store, get_batch(store, args.code))}


def riddle(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    batch = get_batch(store, args.code)
    _require_status(
        batch,
        ("ageing_on_lees", "riddling"),
        "riddling needs a batch ageing on lees or already riddling",
    )
    method = require_choice(args.method, "method", RIDDLE_METHODS)
    turned = require_int(args.bottles_turned, "bottles-turned", minimum=1)
    on = parse_date(args.on, "on") if args.on else date.today()
    if on < parse_date(str(batch["tirage_on"])):
        raise ValidationError("riddling date is before the tirage date")
    with store.write(args.actor):
        fresh = get_batch(store, args.code)
        _require_status(
            fresh,
            ("ageing_on_lees", "riddling"),
            "riddling needs a batch ageing on lees or already riddling",
        )
        override = _check_lees_gate(store, fresh, on, args.override_reason, "riddling")
        remaining = _remaining(store, fresh)
        if turned > remaining:
            raise InsufficientError(
                f"cannot turn {turned} bottles; only {remaining} remain"
                f" on lees in batch {fresh['code']}"
            )
        store.conn.execute(
            "INSERT INTO sparkling_riddling (batch_id, riddled_on, method,"
            " bottles_turned, notes, created_at) VALUES (?, ?, ?, ?, ?, ?)",
            (
                fresh["id"],
                on.isoformat(),
                method,
                turned,
                optional_text(args.notes),
                now_iso(),
            ),
        )
        if fresh["status"] == "ageing_on_lees":
            store.conn.execute(
                "UPDATE sparkling_batches SET status = 'riddling' WHERE id = ?",
                (fresh["id"],),
            )
        _record_override(store, fresh, override)
        _audit(
            store,
            args.actor,
            "riddle",
            fresh,
            method=method,
            bottles_turned=turned,
            override_reason=override,
        )
    return {"batch": batch_view(store, get_batch(store, args.code))}


def pressure_reading(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    batch = get_batch(store, args.code)
    _require_status(
        batch,
        ("tirage", "ageing_on_lees", "riddling", "disgorged"),
        "pressure is read before finishing or cancellation",
    )
    pressure_x10 = parse_scaled(args.bar, "bar", 10, minimum=0, maximum=150)
    on = parse_date(args.on, "on") if args.on else date.today()
    if on < parse_date(str(batch["tirage_on"])):
        raise ValidationError("pressure reading date is before the tirage date")
    sample = require_int(args.sample_bottles, "sample-bottles", minimum=1)
    with store.write(args.actor):
        fresh = get_batch(store, args.code)
        _require_status(
            fresh,
            ("tirage", "ageing_on_lees", "riddling", "disgorged"),
            "pressure is read before finishing or cancellation",
        )
        store.conn.execute(
            "INSERT INTO sparkling_pressure (batch_id, read_on,"
            " pressure_bar_x10, sample_bottles, notes, created_at)"
            " VALUES (?, ?, ?, ?, ?, ?)",
            (
                fresh["id"],
                on.isoformat(),
                pressure_x10,
                sample,
                optional_text(args.notes),
                now_iso(),
            ),
        )
        _audit(
            store,
            args.actor,
            "pressure",
            fresh,
            pressure_bar=format_scaled(pressure_x10, 10),
            warnings=_pressure_warnings(fresh, pressure_x10),
        )
    return {"batch": batch_view(store, get_batch(store, args.code))}


def record_loss(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    batch = get_batch(store, args.code)
    _require_status(batch, ON_LEES, "losses are recorded while bottles are on lees")
    kind = require_choice(args.kind, "kind", LOSS_KINDS)
    bottles = require_int(args.bottles, "bottles", minimum=1)
    reason = require_text(args.reason, "reason", max_len=500)
    on = parse_date(args.on, "on") if args.on else date.today()
    if on < parse_date(str(batch["tirage_on"])):
        raise ValidationError("loss date is before the tirage date")
    stage = str(batch["status"])
    with store.write(args.actor):
        fresh = get_batch(store, args.code)
        _require_status(fresh, ON_LEES, "losses are recorded while bottles are on lees")
        remaining = _remaining(store, fresh)
        if bottles > remaining:
            raise InsufficientError(
                f"cannot lose {bottles} bottles; only {remaining} remain"
                f" on lees in batch {fresh['code']}"
            )
        store.conn.execute(
            "INSERT INTO sparkling_losses (batch_id, stage, kind, bottles,"
            " reason, recorded_on, created_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
            (fresh["id"], stage, kind, bottles, reason, on.isoformat(), now_iso()),
        )
        _audit(
            store, args.actor, "loss", fresh, stage=stage, kind=kind, bottles=bottles
        )
    return {"batch": batch_view(store, get_batch(store, args.code))}


def disgorge(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    batch = get_batch(store, args.code)
    _require_status(
        batch,
        ("riddling", "disgorged"),
        "disgorging needs a riddled batch (riddle first)",
    )
    bottles = require_int(args.bottles, "bottles", minimum=1)
    dosage_x100 = parse_scaled(
        args.dosage_g_l, "dosage-g-l", 100, minimum=0, maximum=20000
    )
    closure = require_choice(args.closure, "closure", CLOSURES)
    loss_bottles = require_int(args.loss_bottles, "loss-bottles", minimum=0)
    on = parse_date(args.on, "on") if args.on else date.today()
    if on < parse_date(str(batch["tirage_on"])):
        raise ValidationError("disgorging date is before the tirage date")
    sweetness = sweetness_category(dosage_x100)
    with store.write(args.actor):
        fresh = get_batch(store, args.code)
        _require_status(
            fresh,
            ("riddling", "disgorged"),
            "disgorging needs a riddled batch (riddle first)",
        )
        override = _check_lees_gate(
            store, fresh, on, args.override_reason, "disgorging"
        )
        remaining = _remaining(store, fresh)
        if bottles + loss_bottles > remaining:
            raise InsufficientError(
                f"disgorging {bottles} plus {loss_bottles} lost exceeds"
                f" the {remaining} bottles remaining on lees in batch"
                f" {fresh['code']} (filled minus breakage minus"
                " already disgorged)"
            )
        if loss_bottles:
            store.conn.execute(
                "INSERT INTO sparkling_losses (batch_id, stage, kind,"
                " bottles, reason, recorded_on, created_at)"
                " VALUES (?, 'disgorging', 'breakage', ?, ?, ?, ?)",
                (
                    fresh["id"],
                    loss_bottles,
                    optional_text(args.loss_reason) or "disgorging breakage",
                    on.isoformat(),
                    now_iso(),
                ),
            )
        store.conn.execute(
            "INSERT INTO sparkling_disgorgements (batch_id, disgorged_on,"
            " bottles, dosage_g_per_l_x100, sweetness, closure, notes,"
            " created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (
                fresh["id"],
                on.isoformat(),
                bottles,
                dosage_x100,
                sweetness,
                closure,
                optional_text(args.notes),
                now_iso(),
            ),
        )
        store.conn.execute(
            "UPDATE sparkling_batches SET status = 'disgorged',"
            " disgorged_bottles = disgorged_bottles + ?,"
            " disgorged_on = COALESCE(disgorged_on, ?),"
            " dosage_g_per_l_x100 = ?, sweetness = ?, closure = ?"
            " WHERE id = ?",
            (bottles, on.isoformat(), dosage_x100, sweetness, closure, fresh["id"]),
        )
        _record_override(store, fresh, override)
        _audit(
            store,
            args.actor,
            "disgorge",
            fresh,
            bottles=bottles,
            loss_bottles=loss_bottles,
            dosage_g_per_l=format_scaled(dosage_x100, 100),
            sweetness=sweetness,
            closure=closure,
            override_reason=override,
        )
    return {"batch": batch_view(store, get_batch(store, args.code))}


def finish(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    batch = get_batch(store, args.code)
    _require_status(batch, ("disgorged",), "only a disgorged batch can finish")
    on = parse_date(args.on, "on") if args.on else date.today()
    with store.write(args.actor):
        fresh = get_batch(store, args.code)
        _require_status(fresh, ("disgorged",), "only a disgorged batch can finish")
        remaining = _remaining(store, fresh)
        if remaining > 0:
            raise TransitionError(
                f"batch {fresh['code']} still has {remaining} bottles"
                " on lees; disgorge or record them as lost before"
                " finishing"
            )
        if fresh["disgorged_on"] and on < parse_date(str(fresh["disgorged_on"])):
            raise ValidationError("finish date is before the disgorging date")
        store.conn.execute(
            "UPDATE sparkling_batches SET status = 'finished',"
            " finished_on = ? WHERE id = ?",
            (on.isoformat(), fresh["id"]),
        )
        _audit(store, args.actor, "finish", fresh, finished_on=on.isoformat())
    return {"batch": batch_view(store, get_batch(store, args.code))}


def cancel(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    batch = get_batch(store, args.code)
    _require_status(
        batch,
        ON_LEES,
        "only a batch not yet disgorged can be cancelled",
    )
    reason = require_text(args.reason, "reason", max_len=500)
    on = parse_date(args.on, "on") if args.on else date.today()
    with store.write(args.actor):
        fresh = get_batch(store, args.code)
        _require_status(
            fresh, ON_LEES, "only a batch not yet disgorged can be cancelled"
        )
        remaining = _remaining(store, fresh)
        if remaining > 0:
            # Bottled wine never returns to the base lot: the
            # remaining bottles are written off, not restored.
            store.conn.execute(
                "INSERT INTO sparkling_losses (batch_id, stage, kind,"
                " bottles, reason, recorded_on, created_at)"
                " VALUES (?, ?, 'cancelled', ?, ?, ?, ?)",
                (
                    fresh["id"],
                    str(fresh["status"]),
                    remaining,
                    reason,
                    on.isoformat(),
                    now_iso(),
                ),
            )
        store.conn.execute(
            "UPDATE sparkling_batches SET status = 'cancelled',"
            " cancelled_on = ?, cancel_reason = ? WHERE id = ?",
            (on.isoformat(), reason, fresh["id"]),
        )
        _audit(
            store,
            args.actor,
            "cancel",
            fresh,
            reason=reason,
            bottles_written_off=remaining,
        )
    return {"batch": batch_view(store, get_batch(store, args.code))}


def report(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    as_of = parse_date(args.as_of, "as-of") if args.as_of else date.today()
    rows = store.all(
        "SELECT b.*, l.code AS lot_code, l.name AS lot_name,"
        " l.vintage AS lot_vintage, l.style AS lot_style,"
        " l.status AS lot_status FROM sparkling_batches b"
        " JOIN wine_lots l ON l.id = b.lot_id ORDER BY b.tirage_on, b.id"
    )
    views = [batch_view(store, row, as_of=as_of) for row in rows]
    by_status: dict[str, dict[str, Any]] = {}
    for status in STATUSES:
        group = [view for view in views if view["status"] == status]
        by_status[status] = {
            "batches": len(group),
            "bottles_filled": sum(int(v["bottles_filled"]) for v in group),
            "remaining_on_lees": sum(int(v["remaining_on_lees"]) for v in group),
            "disgorged_bottles": sum(int(v["disgorged_bottles"]) for v in group),
        }
    on_lees = [view for view in views if view["status"] in ON_LEES]
    buckets = {
        "under_9_months": 0,
        "9_to_17_months": 0,
        "18_to_35_months": 0,
        "36_plus_months": 0,
    }
    for view in on_lees:
        months = int(view["lees_age_months"])
        bottles = int(view["remaining_on_lees"])
        if months < 9:
            buckets["under_9_months"] += bottles
        elif months < 18:
            buckets["9_to_17_months"] += bottles
        elif months < 36:
            buckets["18_to_35_months"] += bottles
        else:
            buckets["36_plus_months"] += bottles
    losses_by_stage: dict[str, int] = {}
    losses_by_kind: dict[str, int] = {}
    for view in views:
        for loss in view["losses"]:
            stage = str(loss["stage"])
            kind = str(loss["kind"])
            losses_by_stage[stage] = losses_by_stage.get(stage, 0) + int(
                loss["bottles"]
            )
            losses_by_kind[kind] = losses_by_kind.get(kind, 0) + int(loss["bottles"])
    disgorging = [view for view in views if int(view["disgorged_bottles"]) > 0]
    filled_disgorging = sum(int(v["bottles_filled"]) for v in disgorging)
    disgorged_total = sum(int(v["disgorged_bottles"]) for v in views)
    sweetness_counts: dict[str, int] = {}
    for view in disgorging:
        for entry in view["disgorgements"]:
            key = str(entry["sweetness"])
            sweetness_counts[key] = sweetness_counts.get(key, 0) + int(entry["bottles"])
    return {
        "as_of": as_of.isoformat(),
        "batches": len(views),
        "by_status": by_status,
        "lees_age_bottles": buckets,
        "ready_to_riddle": [
            view["code"]
            for view in on_lees
            if view["status"] == "ageing_on_lees" and view["lees_gate_met"]
        ],
        "pressure_warnings": [
            {"code": view["code"], "warnings": view["warnings"]}
            for view in views
            if any("pressure" in warning for warning in view["warnings"])
        ],
        "losses_by_stage": losses_by_stage,
        "losses_by_kind": losses_by_kind,
        "sweetness_bottles": sweetness_counts,
        "totals": {
            "bottles_filled": sum(int(v["bottles_filled"]) for v in views),
            "remaining_on_lees": sum(int(v["remaining_on_lees"]) for v in views),
            "disgorged_bottles": disgorged_total,
            "finished_bottles": sum(
                int(v["disgorged_bottles"]) for v in views if v["status"] == "finished"
            ),
            "loss_bottles": sum(int(v["loss_bottles"]) for v in views),
            "disgorge_yield_pct": percent(disgorged_total, filled_disgorging),
        },
    }


def register(sub: argparse._SubParsersAction[Any]) -> None:
    sparkling = sub.add_parser(
        "sparkling", help="sparkling tirage, lees ageing and disgorging"
    ).add_subparsers(dest="sparkling_command", required=True)
    p = sparkling.add_parser("add", help="tirage a base lot into bottle")
    p.add_argument("code")
    p.add_argument("--lot", required=True, help="base wine lot code")
    p.add_argument("--bottles", type=int, required=True)
    p.add_argument("--bottle-ml", type=int, default=750)
    p.add_argument("--method", choices=METHODS, default="traditional")
    p.add_argument("--on", help="tirage date (default today)")
    p.add_argument("--yeast-g-l", default="0.3")
    p.add_argument("--sugar-g-l", default="24")
    p.add_argument("--target-pressure-bar", default="6")
    p.add_argument("--min-lees-months", type=int, default=DEFAULT_MIN_LEES_MONTHS)
    p.add_argument("--notes")
    p.set_defaults(handler=add_batch)
    p = sparkling.add_parser("list", help="list sparkling batches")
    p.add_argument("--status", choices=STATUSES)
    p.add_argument("--method", choices=METHODS)
    p.add_argument("--lot")
    p.set_defaults(handler=list_batches)
    p = sparkling.add_parser("show", help="show a batch with its records")
    p.add_argument("code")
    p.add_argument("--as-of", help="lees age as of this date")
    p.set_defaults(handler=show_batch)
    p = sparkling.add_parser("age", help="move a tirage to lees ageing")
    p.add_argument("code")
    p.set_defaults(handler=age_batch)
    p = sparkling.add_parser("riddle", help="record riddling (lees-age gated)")
    p.add_argument("code")
    p.add_argument("--method", choices=RIDDLE_METHODS, default="gyropalette")
    p.add_argument("--bottles-turned", type=int, required=True)
    p.add_argument("--on", help="riddling date (default today)")
    p.add_argument("--override-reason", help="proceed under the lees minimum")
    p.add_argument("--notes")
    p.set_defaults(handler=riddle)
    p = sparkling.add_parser("pressure", help="record a bottle pressure reading")
    p.add_argument("code")
    p.add_argument("--bar", required=True, help="pressure in bar, e.g. 5.8")
    p.add_argument("--sample-bottles", type=int, default=1)
    p.add_argument("--on")
    p.add_argument("--notes")
    p.set_defaults(handler=pressure_reading)
    p = sparkling.add_parser("loss", help="record breakage or other bottle loss")
    p.add_argument("code")
    p.add_argument("--bottles", type=int, required=True)
    p.add_argument("--kind", choices=LOSS_KINDS, default="breakage")
    p.add_argument("--reason", required=True)
    p.add_argument("--on")
    p.set_defaults(handler=record_loss)
    p = sparkling.add_parser("disgorge", help="disgorge bottles with dosage")
    p.add_argument("code")
    p.add_argument("--bottles", type=int, required=True)
    p.add_argument("--dosage-g-l", default="8", help="dosage sugar g/L")
    p.add_argument("--closure", choices=CLOSURES, default="cork")
    p.add_argument("--loss-bottles", type=int, default=0)
    p.add_argument("--loss-reason")
    p.add_argument("--on", help="disgorging date (default today)")
    p.add_argument("--override-reason", help="proceed under the lees minimum")
    p.add_argument("--notes")
    p.set_defaults(handler=disgorge)
    p = sparkling.add_parser("finish", help="finish a fully disgorged batch")
    p.add_argument("code")
    p.add_argument("--on")
    p.set_defaults(handler=finish)
    p = sparkling.add_parser(
        "cancel", help="cancel before disgorging, writing bottles off"
    )
    p.add_argument("code")
    p.add_argument("--reason", required=True)
    p.add_argument("--on")
    p.set_defaults(handler=cancel)
    p = sparkling.add_parser("report", help="bottles by stage, lees age, yield")
    p.add_argument("--as-of")
    p.set_defaults(handler=report)
