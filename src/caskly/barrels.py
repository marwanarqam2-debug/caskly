"""Barrel programme: individual oak assets, fills and sanitation.

Unlike the generic vessels in the cellar module, a barrel here is a
tracked asset: cooperage, oak origin, toast, capacity, purchase
date and cost, with a lifecycle new -> filled -> empty_dirty ->
empty_clean -> filled ... plus repair and retired. Every fill
links a live wine lot and records the volume put in; the lot's own
volume is deliberately not deducted, because one lot commonly spans
many barrels and the lot record stays the cellar's measure of the
wine. Instead the programme sums active fills per lot and warns
when they exceed the lot volume, which is how double-counting a
barrel (or a stale lot volume) surfaces.

Emptying records wine recovered against wine filled; the
difference is evaporation and handling loss, annualised as the
angel's share percentage so a leaky barrel stands out from a sound
one. A barrel emptied is dirty: refilling is refused until a
sanitation record (steam, sulfur, ozone, water or citric) dated on
or after the emptying exists -- the status gate and the date gate
both apply, so backdating a sanitation before the emptying does
not open the gate. Fill count drives the oak-impact category (new
oak for the first two fills, seasoned, then neutral from the fifth
fill). Repairs take an empty barrel out of service until completed,
when it returns dirty and must be sanitised. Retirement needs an
empty barrel, a reason and a salvage value. The report carries
straight-line depreciation over each barrel's configured life, so
book value, empty-dirty barrels overdue for sanitation, fills
distribution and total evaporation are visible at a glance.
"""

from __future__ import annotations

import argparse
import sqlite3
from datetime import date
from typing import Any

from caskly.cellar import get_lot
from caskly.errors import (
    ConflictError,
    InsufficientError,
    NotFoundError,
    TransitionError,
    ValidationError,
    conflict_or_validation,
)
from caskly.store import Store, row_dict
from caskly.values import (
    format_money,
    format_scaled,
    now_iso,
    optional_text,
    parse_date,
    parse_money,
    parse_scaled,
    percent,
    require_choice,
    require_code,
    require_int,
    require_text,
)

OAK_ORIGINS = ("french", "american", "hungarian", "other")
TOAST_LEVELS = ("light", "medium", "medium_plus", "heavy", "untoasted")
STATUSES = ("new", "filled", "empty_clean", "empty_dirty", "repair", "retired")
SANITATION_METHODS = ("steam", "sulfur", "ozone", "water", "citric")
FILLABLE_LOT_STATUSES = ("fermenting", "ageing", "ready")
DEFAULT_LIFE_YEARS = 5
# Empty-dirty longer than this is overdue for sanitation.
DIRTY_OVERDUE_DAYS = 30
# Annualised evaporation above this reads as a leak, not angel's share.
ANGEL_SHARE_WARN_PCT = 5.0


def oak_impact(fill_count: int) -> str:
    """Oak impact category from how many times a barrel has been filled."""
    if fill_count == 0:
        return "unused"
    if fill_count <= 2:
        return "new_oak"
    if fill_count <= 4:
        return "seasoned"
    return "neutral"


def get_barrel(store: Store, ref: str) -> sqlite3.Row:
    """Resolve a barrel by code (case-insensitive) or numeric id."""
    row = store.one(
        "SELECT * FROM barrels WHERE code = ? COLLATE NOCASE OR id = ?",
        (ref, int(ref) if ref.isdigit() else -1),
    )
    if row is None:
        raise NotFoundError(f"no barrel {ref!r}")
    return row


def _fills(store: Store, barrel_id: int) -> list[sqlite3.Row]:
    return store.all(
        "SELECT f.*, l.code AS lot_code, l.vintage AS lot_vintage,"
        " l.volume_ml AS lot_volume_ml FROM barrel_fills f"
        " JOIN wine_lots l ON l.id = f.lot_id"
        " WHERE f.barrel_id = ? ORDER BY f.id",
        (barrel_id,),
    )


def _active_fill(store: Store, barrel_id: int) -> sqlite3.Row | None:
    return store.one(
        "SELECT f.*, l.code AS lot_code, l.vintage AS lot_vintage,"
        " l.volume_ml AS lot_volume_ml FROM barrel_fills f"
        " JOIN wine_lots l ON l.id = f.lot_id"
        " WHERE f.barrel_id = ? AND f.emptied_on IS NULL"
        " ORDER BY f.id DESC LIMIT 1",
        (barrel_id,),
    )


def _sanitations(store: Store, barrel_id: int) -> list[sqlite3.Row]:
    return store.all(
        "SELECT * FROM barrel_sanitation WHERE barrel_id = ?"
        " ORDER BY sanitised_on, id",
        (barrel_id,),
    )


def _repairs(store: Store, barrel_id: int) -> list[sqlite3.Row]:
    return store.all(
        "SELECT * FROM barrel_repairs WHERE barrel_id = ? ORDER BY id",
        (barrel_id,),
    )


def _lot_active_fill_ml(store: Store, lot_id: int) -> int:
    return int(
        store.scalar(
            "SELECT COALESCE(SUM(volume_ml), 0) FROM barrel_fills"
            " WHERE lot_id = ? AND emptied_on IS NULL",
            (lot_id,),
        )
        or 0
    )


def _angel_share_pct(filled_ml: int, recovered_ml: int, days: int) -> float:
    """Annualised evaporation percentage for one fill."""
    if filled_ml <= 0 or days <= 0:
        return 0.0
    loss_pct = (filled_ml - recovered_ml) * 100 / filled_ml
    return round(loss_pct * 365.25 / days, 2)


def _book_value_cents(barrel: sqlite3.Row, as_of: date) -> int:
    """Straight-line book value: cost written down over its life."""
    if barrel["status"] == "retired":
        return int(barrel["salvage_cents"])
    purchased = parse_date(str(barrel["purchased_on"]))
    age_days = max(0, (as_of - purchased).days)
    life_days = int(barrel["life_years"]) * 365
    cost = int(barrel["cost_cents"])
    depreciated = cost * min(age_days, life_days) // life_days
    return cost - depreciated


def _fill_view(row: sqlite3.Row, as_of: date) -> dict[str, Any]:
    view = row_dict(row) or {}
    filled_ml = int(view["volume_ml"])
    view["volume_l"] = format_scaled(filled_ml, 1000)
    filled_on = parse_date(str(view["filled_on"]))
    if view["emptied_on"]:
        emptied_on = parse_date(str(view["emptied_on"]))
        days = max(0, (emptied_on - filled_on).days)
        recovered = int(view["recovered_ml"] or 0)
        view["loss_ml"] = filled_ml - recovered
        view["loss_l"] = format_scaled(filled_ml - recovered, 1000)
        view["loss_pct"] = percent(filled_ml - recovered, filled_ml)
        view["angel_share_pct_per_year"] = _angel_share_pct(filled_ml, recovered, days)
    else:
        days = max(0, (as_of - filled_on).days)
        view["loss_ml"] = None
        view["angel_share_pct_per_year"] = None
    view["days_in_barrel"] = days
    return view


def barrel_view(
    store: Store, barrel: sqlite3.Row, *, as_of: date | None = None
) -> dict[str, Any]:
    view = row_dict(barrel) or {}
    as_of = as_of or date.today()
    fills = [_fill_view(row, as_of) for row in _fills(store, int(barrel["id"]))]
    sanitations = [
        row_dict(row) or {} for row in _sanitations(store, int(barrel["id"]))
    ]
    repairs = []
    for row in _repairs(store, int(barrel["id"])):
        entry = row_dict(row) or {}
        entry["cost"] = format_money(int(entry["cost_cents"]))
        repairs.append(entry)
    purchased = parse_date(str(barrel["purchased_on"]))
    age_days = max(0, (as_of - purchased).days)
    fill_count = len(fills)
    active = next((fill for fill in fills if fill["emptied_on"] is None), None)
    last_emptied = max(
        (str(fill["emptied_on"]) for fill in fills if fill["emptied_on"]),
        default=None,
    )
    dirty_days = None
    if barrel["status"] == "empty_dirty" and last_emptied:
        dirty_days = max(0, (as_of - parse_date(last_emptied)).days)
    view["capacity_l"] = format_scaled(int(barrel["capacity_ml"]), 1000)
    view["cost"] = format_money(int(barrel["cost_cents"]))
    view["salvage"] = format_money(int(barrel["salvage_cents"]))
    book = _book_value_cents(barrel, as_of)
    view["book_value_cents"] = book
    view["book_value"] = format_money(book)
    view["age_days"] = age_days
    view["age_years"] = round(age_days / 365.25, 1)
    view["fill_count"] = fill_count
    view["oak_impact"] = oak_impact(fill_count)
    view["fills"] = fills
    view["current_fill"] = active
    view["sanitations"] = sanitations
    view["last_sanitised_on"] = sanitations[-1]["sanitised_on"] if sanitations else None
    view["repairs"] = repairs
    view["repair_cost_cents"] = sum(int(r["cost_cents"]) for r in repairs)
    view["repair_cost"] = format_money(view["repair_cost_cents"])
    view["last_emptied_on"] = last_emptied
    view["dirty_days"] = dirty_days
    view["total_loss_ml"] = sum(
        int(fill["loss_ml"]) for fill in fills if fill["loss_ml"] is not None
    )
    warnings: list[str] = []
    if dirty_days is not None and dirty_days > DIRTY_OVERDUE_DAYS:
        warnings.append(
            f"empty and dirty for {dirty_days} days;" " sanitation is overdue"
        )
    if active is not None:
        lot_total = _lot_active_fill_ml(store, int(active["lot_id"]))
        lot_volume = int(active["lot_volume_ml"])
        if lot_total > lot_volume:
            warnings.append(
                f"active barrel fills for lot {active['lot_code']}"
                f" total {format_scaled(lot_total, 1000)} L, more"
                f" than the lot volume"
                f" {format_scaled(lot_volume, 1000)} L"
            )
    for fill in fills:
        share = fill["angel_share_pct_per_year"]
        if share is not None and float(share) > ANGEL_SHARE_WARN_PCT:
            warnings.append(
                f"fill of lot {fill['lot_code']} lost"
                f" {share}%/year, above the"
                f" {ANGEL_SHARE_WARN_PCT}% angel's-share warning level"
            )
    if barrel["status"] == "repair":
        warnings.append("barrel is out of service for repair")
    view["warnings"] = warnings
    return view


def _summary(view: dict[str, Any]) -> dict[str, Any]:
    current = view["current_fill"] or {}
    return {
        "code": view["code"],
        "cooperage": view["cooperage"],
        "oak_origin": view["oak_origin"],
        "toast": view["toast"],
        "capacity_l": view["capacity_l"],
        "status": view["status"],
        "fill_count": view["fill_count"],
        "oak_impact": view["oak_impact"],
        "age_years": view["age_years"],
        "current_lot": current.get("lot_code"),
        "book_value": view["book_value"],
        "warnings": view["warnings"],
    }


def _audit(
    store: Store, actor: str, action: str, barrel: sqlite3.Row, **details: Any
) -> None:
    store.audit(
        actor,
        f"barrel.{action}",
        "barrels",
        int(barrel["id"]),
        {"code": barrel["code"], **details},
    )


def _require_status(barrel: sqlite3.Row, allowed: tuple[str, ...], what: str) -> None:
    if barrel["status"] not in allowed:
        raise TransitionError(f"barrel {barrel['code']} is {barrel['status']}; {what}")


def add_barrel(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    code = require_code(args.code)
    cooperage = require_text(args.cooperage, "cooperage", max_len=200)
    oak_origin = require_choice(args.oak_origin, "oak-origin", OAK_ORIGINS)
    toast = require_choice(args.toast, "toast", TOAST_LEVELS)
    capacity_ml = parse_scaled(
        args.capacity_l, "capacity-l", 1000, minimum=1000, maximum=10_000_000
    )
    purchased_on = (
        parse_date(args.purchased_on, "purchased-on")
        if args.purchased_on
        else date.today()
    )
    cost_cents = parse_money(args.cost, "cost") if args.cost else 0
    if cost_cents < 0:
        raise ValidationError("cost must not be negative")
    life_years = require_int(args.life_years, "life-years", minimum=1, maximum=50)
    with store.write(args.actor):
        try:
            store.conn.execute(
                "INSERT INTO barrels (code, cooperage, oak_origin,"
                " toast, capacity_ml, purchased_on, cost_cents,"
                " life_years, notes, created_at)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    code,
                    cooperage,
                    oak_origin,
                    toast,
                    capacity_ml,
                    purchased_on.isoformat(),
                    cost_cents,
                    life_years,
                    optional_text(args.notes),
                    now_iso(),
                ),
            )
        except sqlite3.IntegrityError as exc:
            raise conflict_or_validation(
                exc, f"barrel {code!r} already exists"
            ) from exc
        _audit(
            store,
            args.actor,
            "add",
            get_barrel(store, code),
            cooperage=cooperage,
            oak_origin=oak_origin,
            toast=toast,
        )
    return {"barrel": barrel_view(store, get_barrel(store, code))}


def list_barrels(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    sql = "SELECT * FROM barrels WHERE 1 = 1"
    params: list[Any] = []
    if args.status:
        sql += " AND status = ?"
        params.append(require_choice(args.status, "status", STATUSES))
    if args.oak_origin:
        sql += " AND oak_origin = ?"
        params.append(require_choice(args.oak_origin, "oak-origin", OAK_ORIGINS))
    if args.toast:
        sql += " AND toast = ?"
        params.append(require_choice(args.toast, "toast", TOAST_LEVELS))
    rows = store.all(sql + " ORDER BY code", tuple(params))
    views = [_summary(barrel_view(store, row)) for row in rows]
    return {"barrels": views, "count": len(views)}


def show_barrel(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    as_of = parse_date(args.as_of, "as-of") if args.as_of else None
    return {"barrel": barrel_view(store, get_barrel(store, args.code), as_of=as_of)}


def _check_sanitation_gate(store: Store, barrel: sqlite3.Row) -> None:
    """Refill after emptying needs sanitation dated after emptying."""
    fills = _fills(store, int(barrel["id"]))
    emptied = [str(f["emptied_on"]) for f in fills if f["emptied_on"]]
    if not emptied:
        return  # a new barrel needs no sanitation before first fill
    last_emptied = max(emptied)
    sanitised = [
        str(row["sanitised_on"]) for row in _sanitations(store, int(barrel["id"]))
    ]
    if not sanitised or max(sanitised) < last_emptied:
        raise TransitionError(
            f"barrel {barrel['code']} was emptied on {last_emptied}"
            " and has no sanitation recorded on or after that date;"
            " sanitise it before refilling"
        )


def fill_barrel(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    barrel = get_barrel(store, args.code)
    if barrel["status"] == "empty_dirty":
        raise TransitionError(
            f"barrel {barrel['code']} is empty_dirty; sanitise it" " before refilling"
        )
    _require_status(
        barrel, ("new", "empty_clean"), "only a new or clean empty barrel fills"
    )
    lot = get_lot(store, args.lot)
    if lot["status"] not in FILLABLE_LOT_STATUSES:
        raise TransitionError(
            f"lot {lot['code']} is {lot['status']}; barrels fill from"
            " fermenting, ageing or ready lots"
        )
    volume_ml = parse_scaled(args.volume_l, "volume-l", 1000, minimum=1)
    if volume_ml > int(barrel["capacity_ml"]):
        raise InsufficientError(
            f"{format_scaled(volume_ml, 1000)} L does not fit barrel"
            f" {barrel['code']} capacity"
            f" {format_scaled(int(barrel['capacity_ml']), 1000)} L"
        )
    filled_on = parse_date(args.on, "on") if args.on else date.today()
    with store.write(args.actor):
        fresh = get_barrel(store, args.code)
        if fresh["status"] == "empty_dirty":
            raise TransitionError(
                f"barrel {fresh['code']} is empty_dirty; sanitise it"
                " before refilling"
            )
        _require_status(
            fresh, ("new", "empty_clean"), "only a new or clean empty barrel fills"
        )
        _check_sanitation_gate(store, fresh)
        fresh_lot = get_lot(store, args.lot)
        if fresh_lot["status"] not in FILLABLE_LOT_STATUSES:
            raise TransitionError(
                f"lot {fresh_lot['code']} is {fresh_lot['status']};"
                " barrels fill from fermenting, ageing or ready lots"
            )
        store.conn.execute(
            "INSERT INTO barrel_fills (barrel_id, lot_id, filled_on,"
            " volume_ml, notes, created_at) VALUES (?, ?, ?, ?, ?, ?)",
            (
                fresh["id"],
                fresh_lot["id"],
                filled_on.isoformat(),
                volume_ml,
                optional_text(args.notes),
                now_iso(),
            ),
        )
        store.conn.execute(
            "UPDATE barrels SET status = 'filled' WHERE id = ?", (fresh["id"],)
        )
        _audit(
            store,
            args.actor,
            "fill",
            fresh,
            lot=fresh_lot["code"],
            volume_l=format_scaled(volume_ml, 1000),
        )
    return {"barrel": barrel_view(store, get_barrel(store, args.code))}


def empty_barrel(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    barrel = get_barrel(store, args.code)
    _require_status(barrel, ("filled",), "only a filled barrel can be emptied")
    recovered_ml = parse_scaled(args.recovered_l, "recovered-l", 1000, minimum=0)
    on = parse_date(args.on, "on") if args.on else date.today()
    with store.write(args.actor):
        fresh = get_barrel(store, args.code)
        _require_status(fresh, ("filled",), "only a filled barrel can be emptied")
        active = _active_fill(store, int(fresh["id"]))
        if active is None:  # pragma: no cover - status guarantees a fill
            raise ConflictError(f"barrel {fresh['code']} has no active fill")
        if recovered_ml > int(active["volume_ml"]):
            raise ValidationError(
                f"recovered {format_scaled(recovered_ml, 1000)} L is"
                f" more than the {format_scaled(int(active['volume_ml']), 1000)} L"
                " filled; topping wine belongs to the lot record"
            )
        if on < parse_date(str(active["filled_on"])):
            raise ValidationError("emptying date is before the fill date")
        store.conn.execute(
            "UPDATE barrel_fills SET emptied_on = ?, recovered_ml = ?" " WHERE id = ?",
            (on.isoformat(), recovered_ml, active["id"]),
        )
        store.conn.execute(
            "UPDATE barrels SET status = 'empty_dirty' WHERE id = ?",
            (fresh["id"],),
        )
        days = (on - parse_date(str(active["filled_on"]))).days
        _audit(
            store,
            args.actor,
            "empty",
            fresh,
            lot=active["lot_code"],
            recovered_l=format_scaled(recovered_ml, 1000),
            angel_share_pct_per_year=_angel_share_pct(
                int(active["volume_ml"]), recovered_ml, days
            ),
        )
    return {"barrel": barrel_view(store, get_barrel(store, args.code))}


def sanitise(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    barrel = get_barrel(store, args.code)
    _require_status(
        barrel,
        ("empty_dirty", "empty_clean", "new"),
        "sanitation applies to an empty barrel",
    )
    method = require_choice(args.method, "method", SANITATION_METHODS)
    on = parse_date(args.on, "on") if args.on else date.today()
    with store.write(args.actor):
        fresh = get_barrel(store, args.code)
        _require_status(
            fresh,
            ("empty_dirty", "empty_clean", "new"),
            "sanitation applies to an empty barrel",
        )
        fills = _fills(store, int(fresh["id"]))
        emptied = [str(f["emptied_on"]) for f in fills if f["emptied_on"]]
        if emptied and on < parse_date(max(emptied)):
            raise ValidationError(
                f"sanitation date {on.isoformat()} is before the last"
                f" emptying {max(emptied)}"
            )
        store.conn.execute(
            "INSERT INTO barrel_sanitation (barrel_id, sanitised_on,"
            " method, notes, created_at) VALUES (?, ?, ?, ?, ?)",
            (fresh["id"], on.isoformat(), method, optional_text(args.notes), now_iso()),
        )
        if fresh["status"] == "empty_dirty":
            store.conn.execute(
                "UPDATE barrels SET status = 'empty_clean' WHERE id = ?",
                (fresh["id"],),
            )
        _audit(store, args.actor, "sanitise", fresh, method=method)
    return {"barrel": barrel_view(store, get_barrel(store, args.code))}


def repair(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    barrel = get_barrel(store, args.code)
    _require_status(
        barrel,
        ("new", "empty_clean", "empty_dirty"),
        "repairs need an empty barrel (empty it first)",
    )
    description = require_text(args.description, "description", max_len=500)
    on = parse_date(args.on, "on") if args.on else date.today()
    with store.write(args.actor):
        fresh = get_barrel(store, args.code)
        _require_status(
            fresh,
            ("new", "empty_clean", "empty_dirty"),
            "repairs need an empty barrel (empty it first)",
        )
        store.conn.execute(
            "INSERT INTO barrel_repairs (barrel_id, started_on,"
            " description, notes, created_at) VALUES (?, ?, ?, ?, ?)",
            (
                fresh["id"],
                on.isoformat(),
                description,
                optional_text(args.notes),
                now_iso(),
            ),
        )
        store.conn.execute(
            "UPDATE barrels SET status = 'repair' WHERE id = ?", (fresh["id"],)
        )
        _audit(store, args.actor, "repair", fresh, description=description)
    return {"barrel": barrel_view(store, get_barrel(store, args.code))}


def repair_done(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    barrel = get_barrel(store, args.code)
    _require_status(barrel, ("repair",), "only a barrel in repair completes one")
    cost_cents = parse_money(args.cost, "cost") if args.cost else 0
    if cost_cents < 0:
        raise ValidationError("cost must not be negative")
    on = parse_date(args.on, "on") if args.on else date.today()
    with store.write(args.actor):
        fresh = get_barrel(store, args.code)
        _require_status(fresh, ("repair",), "only a barrel in repair completes one")
        open_repair = store.one(
            "SELECT * FROM barrel_repairs WHERE barrel_id = ?"
            " AND completed_on IS NULL ORDER BY id DESC LIMIT 1",
            (fresh["id"],),
        )
        if open_repair is None:  # pragma: no cover - status guarantees one
            raise ConflictError(f"barrel {fresh['code']} has no open repair")
        if on < parse_date(str(open_repair["started_on"])):
            raise ValidationError("completion date is before the repair start")
        store.conn.execute(
            "UPDATE barrel_repairs SET completed_on = ?, cost_cents = ?"
            " WHERE id = ?",
            (on.isoformat(), cost_cents, open_repair["id"]),
        )
        # Back from the cooper it is dirty until sanitised.
        store.conn.execute(
            "UPDATE barrels SET status = 'empty_dirty' WHERE id = ?",
            (fresh["id"],),
        )
        _audit(
            store,
            args.actor,
            "repair_done",
            fresh,
            cost=format_money(cost_cents),
        )
    return {"barrel": barrel_view(store, get_barrel(store, args.code))}


def retire(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    barrel = get_barrel(store, args.code)
    _require_status(
        barrel,
        ("new", "empty_clean", "empty_dirty", "repair"),
        "a filled barrel cannot retire (empty it first);"
        " a retired barrel stays retired",
    )
    reason = require_text(args.reason, "reason", max_len=500)
    salvage_cents = parse_money(args.salvage, "salvage") if args.salvage else 0
    if salvage_cents < 0:
        raise ValidationError("salvage must not be negative")
    on = parse_date(args.on, "on") if args.on else date.today()
    with store.write(args.actor):
        fresh = get_barrel(store, args.code)
        _require_status(
            fresh,
            ("new", "empty_clean", "empty_dirty", "repair"),
            "a filled barrel cannot retire (empty it first)",
        )
        store.conn.execute(
            "UPDATE barrels SET status = 'retired', retired_on = ?,"
            " retire_reason = ?, salvage_cents = ? WHERE id = ?",
            (on.isoformat(), reason, salvage_cents, fresh["id"]),
        )
        _audit(
            store,
            args.actor,
            "retire",
            fresh,
            reason=reason,
            salvage=format_money(salvage_cents),
        )
    return {"barrel": barrel_view(store, get_barrel(store, args.code))}


def report(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    as_of = parse_date(args.as_of, "as-of") if args.as_of else date.today()
    rows = store.all("SELECT * FROM barrels ORDER BY code")
    views = [barrel_view(store, row, as_of=as_of) for row in rows]
    live = [view for view in views if view["status"] != "retired"]

    def grouped(key: str, values: tuple[str, ...]) -> dict[str, dict[str, Any]]:
        result: dict[str, dict[str, Any]] = {}
        for value in values:
            group = [view for view in views if view[key] == value]
            result[value] = {
                "barrels": len(group),
                "book_value_cents": sum(int(v["book_value_cents"]) for v in group),
            }
        return result

    fills_distribution = {
        "0": 0,
        "1": 0,
        "2": 0,
        "3_to_4": 0,
        "5_plus": 0,
    }
    for view in views:
        count = int(view["fill_count"])
        if count <= 2:
            fills_distribution[str(count)] += 1
        elif count <= 4:
            fills_distribution["3_to_4"] += 1
        else:
            fills_distribution["5_plus"] += 1
    shares = [
        float(fill["angel_share_pct_per_year"])
        for view in views
        for fill in view["fills"]
        if fill["angel_share_pct_per_year"] is not None
    ]
    ages = [float(view["age_years"]) for view in live]
    return {
        "as_of": as_of.isoformat(),
        "barrels": len(views),
        "by_status": grouped("status", STATUSES),
        "by_oak_origin": grouped("oak_origin", OAK_ORIGINS),
        "by_toast": grouped("toast", TOAST_LEVELS),
        "by_oak_impact": {
            impact: sum(1 for view in views if view["oak_impact"] == impact)
            for impact in ("unused", "new_oak", "seasoned", "neutral")
        },
        "fills_distribution": fills_distribution,
        "average_age_years": round(sum(ages) / len(ages), 1) if ages else 0.0,
        "sanitation_overdue": [
            {"code": view["code"], "dirty_days": view["dirty_days"]}
            for view in views
            if view["dirty_days"] is not None
            and int(view["dirty_days"]) > DIRTY_OVERDUE_DAYS
        ],
        "lot_overfill_warnings": [
            {"code": view["code"], "warnings": view["warnings"]}
            for view in views
            if any("active barrel fills" in w for w in view["warnings"])
        ],
        "totals": {
            "cost_cents": sum(int(v["cost_cents"]) for v in views),
            "cost": format_money(sum(int(v["cost_cents"]) for v in views)),
            "book_value_cents": sum(int(v["book_value_cents"]) for v in views),
            "book_value": format_money(sum(int(v["book_value_cents"]) for v in views)),
            "repair_cost_cents": sum(int(v["repair_cost_cents"]) for v in views),
            "salvage_cents": sum(
                int(v["salvage_cents"]) for v in views if v["status"] == "retired"
            ),
            "evaporation_loss_ml": sum(int(v["total_loss_ml"]) for v in views),
            "evaporation_loss_l": format_scaled(
                sum(int(v["total_loss_ml"]) for v in views), 1000
            ),
            "average_angel_share_pct_per_year": (
                round(sum(shares) / len(shares), 2) if shares else None
            ),
            "filled_volume_l": format_scaled(
                sum(
                    int(view["current_fill"]["volume_ml"])
                    for view in views
                    if view["current_fill"]
                ),
                1000,
            ),
        },
    }


def register(sub: argparse._SubParsersAction[Any]) -> None:
    barrel = sub.add_parser(
        "barrel", help="oak barrel assets, fills and sanitation"
    ).add_subparsers(dest="barrel_command", required=True)
    p = barrel.add_parser("add", help="register a barrel asset")
    p.add_argument("code")
    p.add_argument("--cooperage", required=True)
    p.add_argument("--oak-origin", choices=OAK_ORIGINS, default="french")
    p.add_argument("--toast", choices=TOAST_LEVELS, default="medium")
    p.add_argument("--capacity-l", default="225")
    p.add_argument("--purchased-on")
    p.add_argument("--cost", help="purchase cost, e.g. 950")
    p.add_argument("--life-years", type=int, default=DEFAULT_LIFE_YEARS)
    p.add_argument("--notes")
    p.set_defaults(handler=add_barrel)
    p = barrel.add_parser("list", help="list barrels")
    p.add_argument("--status", choices=STATUSES)
    p.add_argument("--oak-origin", choices=OAK_ORIGINS)
    p.add_argument("--toast", choices=TOAST_LEVELS)
    p.set_defaults(handler=list_barrels)
    p = barrel.add_parser("show", help="show a barrel, fills and repairs")
    p.add_argument("code")
    p.add_argument("--as-of")
    p.set_defaults(handler=show_barrel)
    p = barrel.add_parser("fill", help="fill a new or clean barrel from a lot")
    p.add_argument("code")
    p.add_argument("--lot", required=True)
    p.add_argument("--volume-l", required=True)
    p.add_argument("--on", help="fill date (default today)")
    p.add_argument("--notes")
    p.set_defaults(handler=fill_barrel)
    p = barrel.add_parser("empty", help="empty a barrel, recording recovery")
    p.add_argument("code")
    p.add_argument("--recovered-l", required=True)
    p.add_argument("--on", help="emptying date (default today)")
    p.set_defaults(handler=empty_barrel)
    p = barrel.add_parser("sanitise", help="record sanitation of an empty barrel")
    p.add_argument("code")
    p.add_argument("--method", choices=SANITATION_METHODS, default="steam")
    p.add_argument("--on")
    p.add_argument("--notes")
    p.set_defaults(handler=sanitise)
    p = barrel.add_parser("repair", help="send an empty barrel for repair")
    p.add_argument("code")
    p.add_argument("--description", required=True)
    p.add_argument("--on")
    p.add_argument("--notes")
    p.set_defaults(handler=repair)
    p = barrel.add_parser("repair-done", help="complete a repair (returns dirty)")
    p.add_argument("code")
    p.add_argument("--cost")
    p.add_argument("--on")
    p.set_defaults(handler=repair_done)
    p = barrel.add_parser("retire", help="retire an empty barrel with salvage")
    p.add_argument("code")
    p.add_argument("--reason", required=True)
    p.add_argument("--salvage")
    p.add_argument("--on")
    p.set_defaults(handler=retire)
    p = barrel.add_parser("report", help="barrels by status/oak, value, losses")
    p.add_argument("--as-of")
    p.set_defaults(handler=report)
