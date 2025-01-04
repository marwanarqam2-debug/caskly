"""Cellar: vessels, wine lots and crush intake.

A vessel is a physical container (tank, barrel, cask, amphora, bin)
with a capacity and a lifecycle; a wine lot is the liquid that lives
in at most one vessel at a time. The invariants that make cellar
records trustworthy live here:

* a vessel holds at most one lot with volume, and never more than
  its capacity;
* vessel ``in_use`` is derived from occupancy, never set by hand, so
  the register cannot claim a tank is both empty and full;
* crush intake draws down accepted harvest picks -- the cumulative
  kilograms crushed from a pick may never exceed the pick weight,
  the lot vintage must match the pick year, and a named variety on
  the lot must match the pick's planting variety;
* splitting a lot conserves volume exactly (millilitres are
  integers, so nothing is lost to rounding).
"""

from __future__ import annotations

import argparse
import sqlite3
from typing import Any

from caskly.common import (
    get_variety,
    litres,
    parse_litres,
    resolve_ref,
    sync_vessel_status,
)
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

VESSEL_KINDS = ("tank", "barrel", "cask", "amphora", "bin")
VESSEL_STATUSES = ("empty", "in_use", "cleaning", "maintenance", "retired")
LOT_STYLES = ("red", "white", "rose", "sparkling", "fortified", "dessert")
LOT_STATUSES = ("must", "fermenting", "ageing", "ready", "bottled", "archived")

# Manual vessel transitions. ``in_use`` is entered and left only by
# placing or removing a lot, so it appears in no manual target list.
VESSEL_TRANSITIONS: dict[str, tuple[str, ...]] = {
    "empty": ("cleaning", "maintenance", "retired"),
    "in_use": (),
    "cleaning": ("empty", "maintenance", "retired"),
    "maintenance": ("cleaning", "empty", "retired"),
    "retired": ("maintenance",),
}

LOT_TRANSITIONS: dict[str, tuple[str, ...]] = {
    "must": ("fermenting", "archived"),
    "fermenting": ("ageing", "archived"),
    "ageing": ("ready", "fermenting", "archived"),
    "ready": ("ageing", "bottled", "archived"),
    "bottled": ("archived",),
    "archived": (),
}

# Plausible juice yield window, millilitres of juice per kilogram of
# fruit. Outside it the entry is almost certainly a units mistake.
MIN_YIELD_ML_PER_KG = 300
MAX_YIELD_ML_PER_KG = 900


# ------------------------------------------------------------------- lookups


def get_vessel(store: Store, ref: str) -> sqlite3.Row:
    """Resolve a vessel by code (case-insensitive) or numeric id."""
    return resolve_ref(store, "SELECT * FROM vessels", ref, "vessel")


def get_lot(store: Store, ref: str) -> sqlite3.Row:
    """Resolve a wine lot by code (case-insensitive) or numeric id."""
    return resolve_ref(
        store,
        "SELECT l.*, v.code AS vessel_code, v.capacity_ml AS vessel_capacity_ml,"
        " vr.name AS variety_name FROM wine_lots l LEFT JOIN vessels v ON v.id ="
        " l.vessel_id LEFT JOIN varieties vr ON vr.id = l.variety_id",
        ref,
        "wine lot",
        key="l.code",
    )


def _occupant(store: Store, vessel_id: int) -> sqlite3.Row | None:
    return store.one(
        "SELECT * FROM wine_lots WHERE vessel_id = ? AND volume_ml > 0"
        " AND status NOT IN ('bottled', 'archived') ORDER BY id LIMIT 1",
        (vessel_id,),
    )


def _vessel_view_from(row: sqlite3.Row, occupant: sqlite3.Row | None) -> dict[str, Any]:
    data = row_dict(row) or {}
    capacity = int(data.pop("capacity_ml"))
    data["capacity_l"] = litres(capacity)
    used = 0 if occupant is None else int(occupant["volume_ml"])
    data["used_l"] = litres(used)
    data["fill_pct"] = percent(used, capacity)
    data["lot_code"] = None if occupant is None else occupant["code"]
    return data


def _vessel_view(store: Store, row: sqlite3.Row) -> dict[str, Any]:
    return _vessel_view_from(row, _occupant(store, int(row["id"])))


def _occupants(store: Store, vessel_ids: list[int]) -> dict[int, sqlite3.Row]:
    """First occupant per vessel for a whole list, in one query.

    Same rule as _occupant (volume > 0, not bottled/archived,
    lowest lot id wins); batching it keeps ``vessel list`` at two
    queries however many vessels the estate has.
    """
    if not vessel_ids:
        return {}
    marks = ", ".join("?" for _ in vessel_ids)
    rows = store.all(
        "SELECT vessel_id, code, volume_ml FROM wine_lots"  # noqa: S608
        f" WHERE vessel_id IN ({marks}) AND volume_ml > 0"
        " AND status NOT IN ('bottled', 'archived') ORDER BY id",
        tuple(vessel_ids),
    )
    found: dict[int, sqlite3.Row] = {}
    for row in rows:
        found.setdefault(int(row["vessel_id"]), row)
    return found


def _lot_view(row: sqlite3.Row) -> dict[str, Any]:
    data = row_dict(row) or {}
    volume = int(data.pop("volume_ml"))
    data["volume_l"] = litres(volume)
    capacity = data.pop("vessel_capacity_ml", None)
    data["fill_pct"] = None if not capacity else percent(volume, int(capacity))
    return data


def _check_vessel_accepts(
    store: Store, vessel: sqlite3.Row, lot_id: int | None, volume_ml: int
) -> None:
    """Raise unless ``vessel`` may hold ``volume_ml`` for ``lot_id``."""
    if vessel["status"] in ("cleaning", "maintenance", "retired"):
        raise TransitionError(
            f"vessel {vessel['code']} is {vessel['status']}; " "it cannot receive wine"
        )
    occupant = _occupant(store, int(vessel["id"]))
    if occupant is not None and int(occupant["id"]) != lot_id:
        raise TransitionError(
            f"vessel {vessel['code']} already holds lot {occupant['code']}"
        )
    if volume_ml > int(vessel["capacity_ml"]):
        raise InsufficientError(
            f"{litres(volume_ml)} L does not fit vessel {vessel['code']} "
            f"(capacity {litres(int(vessel['capacity_ml']))} L)"
        )


# ------------------------------------------------------------------- vessels


def add_vessel(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    code = require_code(args.code)
    capacity_ml = parse_scaled(args.capacity_l, "capacity-l", 1000, minimum=1)
    acquired = (
        None
        if args.acquired_on is None
        else parse_date(args.acquired_on, "acquired-on").isoformat()
    )
    with store.write(args.actor):
        try:
            cur = store.conn.execute(
                "INSERT INTO vessels (code, kind, material, capacity_ml,"
                " location, status, acquired_on, notes, created_at,"
                " toast, oak_origin, fill_number)"
                " VALUES (?, ?, ?, ?, ?, 'empty', ?, ?, ?, ?, ?, ?)",
                (
                    code,
                    require_choice(args.kind, "kind", VESSEL_KINDS),
                    optional_text(args.material),
                    capacity_ml,
                    optional_text(args.location),
                    acquired,
                    optional_text(args.notes),
                    now_iso(),
                    optional_text(args.toast),
                    optional_text(args.oak_origin),
                    args.fill_number,
                ),
            )
        except sqlite3.IntegrityError as exc:
            raise conflict_or_validation(
                exc, f"vessel {code!r} already exists"
            ) from exc
        vessel_id = int(cur.lastrowid or 0)
        store.audit(
            args.actor,
            "cellar.vessel_add",
            "vessel",
            vessel_id,
            {"code": code, "capacity_l": litres(capacity_ml)},
        )
    return {"vessel": _vessel_view(store, get_vessel(store, code))}


def list_vessels(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    sql = "SELECT * FROM vessels WHERE 1 = 1"
    params: list[Any] = []
    if args.kind:
        sql += " AND kind = ?"
        params.append(require_choice(args.kind, "kind", VESSEL_KINDS))
    if args.status:
        sql += " AND status = ?"
        params.append(require_choice(args.status, "status", VESSEL_STATUSES))
    if args.location:
        sql += " AND location = ? COLLATE NOCASE"
        params.append(args.location)
    rows = store.all(sql + " ORDER BY code", tuple(params))
    occupants = _occupants(store, [int(row["id"]) for row in rows])
    return {
        "vessels": [
            _vessel_view_from(row, occupants.get(int(row["id"]))) for row in rows
        ]
    }


def show_vessel(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    vessel = get_vessel(store, args.code)
    lots = store.all(
        "SELECT l.*, v.code AS vessel_code,"
        " v.capacity_ml AS vessel_capacity_ml, vr.name AS variety_name"
        " FROM wine_lots l LEFT JOIN vessels v ON v.id = l.vessel_id"
        " LEFT JOIN varieties vr ON vr.id = l.variety_id"
        " WHERE l.vessel_id = ? ORDER BY l.code",
        (vessel["id"],),
    )
    return {
        "vessel": _vessel_view(store, vessel),
        "lots": [_lot_view(row) for row in lots],
    }


def set_vessel_status(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    vessel = get_vessel(store, args.code)
    target = require_choice(args.status, "status", VESSEL_STATUSES)
    if target == "in_use":
        raise TransitionError(
            "in_use is derived from occupancy; place a lot in the vessel"
        )
    occupant = _occupant(store, int(vessel["id"]))
    if occupant is not None:
        raise TransitionError(
            f"vessel {vessel['code']} holds lot {occupant['code']}; "
            "move or empty it first"
        )
    if target not in VESSEL_TRANSITIONS[str(vessel["status"])]:
        raise TransitionError(
            f"vessel {vessel['code']} cannot go from " f"{vessel['status']} to {target}"
        )
    with store.write(args.actor):
        store.conn.execute(
            "UPDATE vessels SET status = ? WHERE id = ?", (target, vessel["id"])
        )
        store.audit(
            args.actor,
            "cellar.vessel_status",
            "vessel",
            int(vessel["id"]),
            {"code": vessel["code"], "to": target},
        )
    return {"vessel": _vessel_view(store, get_vessel(store, args.code))}


# ---------------------------------------------------------------------- lots


def add_lot(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    code = require_code(args.code)
    vintage = require_int(args.vintage, "vintage", minimum=1900, maximum=2100)
    volume_ml = parse_litres(args.volume_l) if args.volume_l else 0
    variety_id: int | None = None
    if args.variety:
        variety_id = int(get_variety(store, args.variety)["id"])
    vessel = get_vessel(store, args.vessel) if args.vessel else None
    started = (
        None
        if args.started_on is None
        else parse_date(args.started_on, "started-on").isoformat()
    )
    with store.write(args.actor):
        if vessel is not None:
            _check_vessel_accepts(store, vessel, None, volume_ml)
        try:
            cur = store.conn.execute(
                "INSERT INTO wine_lots (code, name, vintage, variety_id,"
                " style, status, volume_ml, vessel_id, started_on,"
                " notes, created_at)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    code,
                    require_text(args.name, "name"),
                    vintage,
                    variety_id,
                    require_choice(args.style, "style", LOT_STYLES),
                    require_choice(args.status, "status", LOT_STATUSES),
                    volume_ml,
                    None if vessel is None else vessel["id"],
                    started,
                    optional_text(args.notes),
                    now_iso(),
                ),
            )
        except sqlite3.IntegrityError as exc:
            raise conflict_or_validation(exc, f"lot {code!r} already exists") from exc
        lot_id = int(cur.lastrowid or 0)
        if vessel is not None:
            sync_vessel_status(store, int(vessel["id"]))
        store.audit(
            args.actor,
            "cellar.lot_add",
            "wine_lot",
            lot_id,
            {"code": code, "vintage": vintage, "volume_l": litres(volume_ml)},
        )
    return {"lot": _lot_view(get_lot(store, code))}


def list_lots(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    sql = (
        "SELECT l.*, v.code AS vessel_code,"
        " v.capacity_ml AS vessel_capacity_ml, vr.name AS variety_name"
        " FROM wine_lots l LEFT JOIN vessels v ON v.id = l.vessel_id"
        " LEFT JOIN varieties vr ON vr.id = l.variety_id WHERE 1 = 1"
    )
    params: list[Any] = []
    if args.vintage:
        sql += " AND l.vintage = ?"
        params.append(args.vintage)
    if args.style:
        sql += " AND l.style = ?"
        params.append(require_choice(args.style, "style", LOT_STYLES))
    if args.status:
        sql += " AND l.status = ?"
        params.append(require_choice(args.status, "status", LOT_STATUSES))
    if args.vessel:
        sql += " AND l.vessel_id = ?"
        params.append(get_vessel(store, args.vessel)["id"])
    rows = store.all(sql + " ORDER BY l.vintage, l.code", tuple(params))
    return {"lots": [_lot_view(row) for row in rows]}


def show_lot(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    lot = get_lot(store, args.code)
    sources = store.all(
        "SELECT c.*, b.code AS block_code FROM crush_sources c"
        " JOIN harvest_picks h ON h.id = c.pick_id"
        " JOIN blocks b ON b.id = h.block_id"
        " WHERE c.lot_id = ? ORDER BY c.id",
        (lot["id"],),
    )
    source_views = []
    for row in sources:
        data = row_dict(row) or {}
        data["kg"] = format_scaled(int(data.pop("kg_grams")), 1000)
        data["juice_l"] = litres(int(data.pop("juice_ml")))
        source_views.append(data)
    return {"lot": _lot_view(lot), "crush_sources": source_views}


def set_lot_status(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    lot = get_lot(store, args.code)
    target = require_choice(args.status, "status", LOT_STATUSES)
    if target not in LOT_TRANSITIONS[str(lot["status"])]:
        raise TransitionError(
            f"lot {lot['code']} cannot go from {lot['status']} to {target}"
        )
    if target == "bottled" and int(lot["volume_ml"]) > 0:
        raise TransitionError(
            f"lot {lot['code']} still holds {litres(int(lot['volume_ml']))} L; "
            "bottle it through a bottling run or empty it first"
        )
    if target == "fermenting" and int(lot["volume_ml"]) == 0:
        raise TransitionError(f"lot {lot['code']} is empty; nothing to ferment")
    with store.write(args.actor):
        store.conn.execute(
            "UPDATE wine_lots SET status = ? WHERE id = ?", (target, lot["id"])
        )
        sync_vessel_status(
            store, None if lot["vessel_id"] is None else int(lot["vessel_id"])
        )
        store.audit(
            args.actor,
            "cellar.lot_status",
            "wine_lot",
            int(lot["id"]),
            {"code": lot["code"], "to": target},
        )
    return {"lot": _lot_view(get_lot(store, args.code))}


def transfer_lot(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    """Move a whole lot to another vessel (or unassign it)."""
    lot = get_lot(store, args.code)
    if lot["status"] in ("bottled", "archived"):
        raise TransitionError(f"lot {lot['code']} is {lot['status']}; it cannot move")
    if args.clear and args.vessel:
        raise ValidationError("pass either --vessel or --clear, not both")
    if not args.clear and not args.vessel:
        raise ValidationError("pass --vessel CODE or --clear")
    vessel = get_vessel(store, args.vessel) if args.vessel else None
    old_vessel_id = None if lot["vessel_id"] is None else int(lot["vessel_id"])
    with store.write(args.actor):
        if vessel is not None:
            _check_vessel_accepts(store, vessel, int(lot["id"]), int(lot["volume_ml"]))
        store.conn.execute(
            "UPDATE wine_lots SET vessel_id = ? WHERE id = ?",
            (None if vessel is None else vessel["id"], lot["id"]),
        )
        sync_vessel_status(store, old_vessel_id)
        if vessel is not None:
            sync_vessel_status(store, int(vessel["id"]))
        store.audit(
            args.actor,
            "cellar.lot_transfer",
            "wine_lot",
            int(lot["id"]),
            {
                "code": lot["code"],
                "from_vessel": lot["vessel_code"],
                "to_vessel": None if vessel is None else vessel["code"],
            },
        )
    return {"lot": _lot_view(get_lot(store, args.code))}


def split_lot(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    """Split part of a lot into a new lot, conserving volume exactly."""
    lot = get_lot(store, args.code)
    if lot["status"] in ("bottled", "archived"):
        raise TransitionError(f"lot {lot['code']} is {lot['status']}; it cannot split")
    new_code = require_code(args.new_code, "new-code")
    volume_ml = parse_litres(args.volume_l)
    if volume_ml <= 0:
        raise ValidationError("volume-l must be positive")
    if volume_ml >= int(lot["volume_ml"]):
        raise InsufficientError(
            f"split of {litres(volume_ml)} L leaves nothing in lot "
            f"{lot['code']} ({litres(int(lot['volume_ml']))} L); "
            "transfer the whole lot instead"
        )
    vessel = get_vessel(store, args.vessel) if args.vessel else None
    with store.write(args.actor):
        if vessel is not None:
            _check_vessel_accepts(store, vessel, None, volume_ml)
        store.conn.execute(
            "UPDATE wine_lots SET volume_ml = volume_ml - ? WHERE id = ?",
            (volume_ml, lot["id"]),
        )
        try:
            cur = store.conn.execute(
                "INSERT INTO wine_lots (code, name, vintage, variety_id,"
                " style, status, volume_ml, vessel_id, started_on,"
                " notes, created_at)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    new_code,
                    optional_text(args.name) or f"{lot['name']} (split)",
                    lot["vintage"],
                    lot["variety_id"],
                    lot["style"],
                    lot["status"],
                    volume_ml,
                    None if vessel is None else vessel["id"],
                    lot["started_on"],
                    optional_text(args.notes),
                    now_iso(),
                ),
            )
        except sqlite3.IntegrityError as exc:
            raise conflict_or_validation(
                exc, f"lot {new_code!r} already exists"
            ) from exc
        new_id = int(cur.lastrowid or 0)
        if vessel is not None:
            sync_vessel_status(store, int(vessel["id"]))
        store.audit(
            args.actor,
            "cellar.lot_split",
            "wine_lot",
            int(lot["id"]),
            {"code": lot["code"], "into": new_code, "volume_l": litres(volume_ml)},
        )
        store.audit(
            args.actor,
            "cellar.lot_add",
            "wine_lot",
            new_id,
            {"code": new_code, "split_from": lot["code"]},
        )
    return {
        "lot": _lot_view(get_lot(store, args.code)),
        "new_lot": _lot_view(get_lot(store, new_code)),
    }


def adjust_lot_volume(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    """Record a measured volume change (evaporation, sampling, loss)."""
    lot = get_lot(store, args.code)
    if lot["status"] in ("bottled", "archived"):
        raise TransitionError(
            f"lot {lot['code']} is {lot['status']}; its volume is frozen"
        )
    reason = require_text(args.reason, "reason")
    delta_ml = parse_scaled(args.delta_l, "delta-l", 1000)
    if delta_ml == 0:
        raise ValidationError("delta-l must not be zero")
    new_volume = int(lot["volume_ml"]) + delta_ml
    if new_volume < 0:
        raise InsufficientError(
            f"lot {lot['code']} holds {litres(int(lot['volume_ml']))} L; "
            f"cannot remove {litres(-delta_ml)} L"
        )
    with store.write(args.actor):
        if lot["vessel_id"] is not None and delta_ml > 0:
            vessel = get_vessel(store, str(lot["vessel_code"]))
            _check_vessel_accepts(store, vessel, int(lot["id"]), new_volume)
        store.conn.execute(
            "UPDATE wine_lots SET volume_ml = ? WHERE id = ?",
            (new_volume, lot["id"]),
        )
        sync_vessel_status(
            store, None if lot["vessel_id"] is None else int(lot["vessel_id"])
        )
        store.audit(
            args.actor,
            "cellar.lot_adjust",
            "wine_lot",
            int(lot["id"]),
            {
                "code": lot["code"],
                "delta_l": litres(delta_ml),
                "reason": reason,
            },
        )
    return {"lot": _lot_view(get_lot(store, args.code))}


# --------------------------------------------------------------------- crush


def add_crush(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    """Crush part of an accepted pick into a lot, adding its juice."""
    lot = get_lot(store, args.lot)
    if lot["status"] not in ("must", "fermenting"):
        raise TransitionError(
            f"lot {lot['code']} is {lot['status']}; crush intake needs "
            "a must or fermenting lot"
        )
    pick = store.one(
        "SELECT h.*, b.code AS block_code, p.variety_id AS pick_variety_id,"
        " v.name AS variety_name FROM harvest_picks h"
        " JOIN blocks b ON b.id = h.block_id"
        " LEFT JOIN plantings p ON p.id = h.planting_id"
        " LEFT JOIN varieties v ON v.id = p.variety_id WHERE h.id = ?",
        (args.pick,),
    )
    if pick is None:
        raise NotFoundError(f"no harvest pick {args.pick}")
    if pick["status"] != "accepted":
        raise TransitionError(
            f"pick {args.pick} is {pick['status']}; only accepted picks crush"
        )
    if int(str(pick["picked_on"])[:4]) != int(lot["vintage"]):
        raise ValidationError(
            f"pick {args.pick} is from {str(pick['picked_on'])[:4]} but lot "
            f"{lot['code']} is vintage {lot['vintage']}"
        )
    if (
        lot["variety_id"] is not None
        and pick["pick_variety_id"] is not None
        and int(lot["variety_id"]) != int(pick["pick_variety_id"])
    ):
        raise ValidationError(
            f"pick {args.pick} is {pick['variety_name']} but lot "
            f"{lot['code']} is {lot['variety_name']}"
        )
    kg_grams = parse_scaled(args.kg, "kg", 1000, minimum=1)
    juice_ml = parse_litres(args.juice_l, "juice-l")
    if juice_ml <= 0:
        raise ValidationError("juice-l must be positive")
    yield_ml_per_kg = juice_ml * 1000 // kg_grams
    if not MIN_YIELD_ML_PER_KG <= yield_ml_per_kg <= MAX_YIELD_ML_PER_KG:
        raise ValidationError(
            f"juice yield {yield_ml_per_kg} ml/kg is outside the plausible "
            f"{MIN_YIELD_ML_PER_KG}-{MAX_YIELD_ML_PER_KG} ml/kg window; "
            "check the units"
        )
    crushed_on = parse_date(args.on, "on").isoformat() if args.on else None
    with store.write(args.actor):
        already = int(
            store.scalar(
                "SELECT COALESCE(SUM(kg_grams), 0) FROM crush_sources"
                " WHERE pick_id = ?",
                (args.pick,),
            )
            or 0
        )
        if already + kg_grams > int(pick["kg_grams"]):
            raise InsufficientError(
                f"pick {args.pick} is {format_scaled(int(pick['kg_grams']), 1000)}"
                f" kg and {format_scaled(already, 1000)} kg is already crushed; "
                f"cannot crush another {format_scaled(kg_grams, 1000)} kg"
            )
        new_volume = int(lot["volume_ml"]) + juice_ml
        if lot["vessel_id"] is not None:
            vessel = get_vessel(store, str(lot["vessel_code"]))
            _check_vessel_accepts(store, vessel, int(lot["id"]), new_volume)
        cur = store.conn.execute(
            "INSERT INTO crush_sources (lot_id, pick_id, kg_grams,"
            " juice_ml, crushed_on, notes, created_at)"
            " VALUES (?, ?, ?, ?, ?, ?, ?)",
            (
                lot["id"],
                args.pick,
                kg_grams,
                juice_ml,
                crushed_on,
                optional_text(args.notes),
                now_iso(),
            ),
        )
        crush_id = int(cur.lastrowid or 0)
        store.conn.execute(
            "UPDATE wine_lots SET volume_ml = ? WHERE id = ?",
            (new_volume, lot["id"]),
        )
        sync_vessel_status(
            store, None if lot["vessel_id"] is None else int(lot["vessel_id"])
        )
        store.audit(
            args.actor,
            "cellar.crush",
            "wine_lot",
            int(lot["id"]),
            {
                "code": lot["code"],
                "pick": args.pick,
                "kg": format_scaled(kg_grams, 1000),
                "juice_l": litres(juice_ml),
            },
        )
    return {
        "crush_id": crush_id,
        "yield_ml_per_kg": yield_ml_per_kg,
        "lot": _lot_view(get_lot(store, args.lot)),
    }


def cellar_summary(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    vessels = store.all("SELECT * FROM vessels ORDER BY code")
    capacity = sum(int(row["capacity_ml"]) for row in vessels)
    lots = store.all(
        "SELECT * FROM wine_lots WHERE status NOT IN ('bottled', 'archived')"
    )
    volume = sum(int(row["volume_ml"]) for row in lots)
    by_status: dict[str, dict[str, Any]] = {}
    for row in lots:
        entry = by_status.setdefault(
            str(row["status"]), {"status": row["status"], "lots": 0, "volume_ml": 0}
        )
        entry["lots"] += 1
        entry["volume_ml"] += int(row["volume_ml"])
    by_vintage: dict[int, dict[str, Any]] = {}
    for row in lots:
        entry = by_vintage.setdefault(
            int(row["vintage"]),
            {"vintage": int(row["vintage"]), "lots": 0, "volume_ml": 0},
        )
        entry["lots"] += 1
        entry["volume_ml"] += int(row["volume_ml"])
    vessel_status: dict[str, int] = {}
    for row in vessels:
        vessel_status[str(row["status"])] = vessel_status.get(str(row["status"]), 0) + 1

    def finish(entries: list[dict[str, Any]]) -> list[dict[str, Any]]:
        for entry in entries:
            entry["volume_l"] = litres(int(entry.pop("volume_ml")))
        return entries

    return {
        "vessels": len(vessels),
        "vessels_by_status": vessel_status,
        "capacity_l": litres(capacity),
        "wine_volume_l": litres(volume),
        "utilisation_pct": percent(volume, capacity),
        "lots_by_status": finish(
            [by_status[key] for key in LOT_STATUSES if key in by_status]
        ),
        "lots_by_vintage": finish(
            [by_vintage[key] for key in sorted(by_vintage, reverse=True)]
        ),
    }


# ----------------------------------------------------------------------- CLI


def register(sub: argparse._SubParsersAction[Any]) -> None:
    vessel = sub.add_parser("vessel", help="cellar vessels").add_subparsers(
        dest="vessel_command", required=True
    )
    p = vessel.add_parser("add", help="register a vessel")
    p.add_argument("code")
    p.add_argument("--kind", choices=VESSEL_KINDS, default="tank")
    p.add_argument("--capacity-l", required=True)
    p.add_argument("--material")
    p.add_argument("--location")
    p.add_argument("--acquired-on")
    p.add_argument("--toast", help="barrel toast, e.g. medium-plus")
    p.add_argument("--oak-origin", help="e.g. French, American, Hungarian")
    p.add_argument("--fill-number", type=int, help="1 for a new barrel")
    p.add_argument("--notes")
    p.set_defaults(handler=add_vessel)
    p = vessel.add_parser("list", help="list vessels")
    p.add_argument("--kind", choices=VESSEL_KINDS)
    p.add_argument("--status", choices=VESSEL_STATUSES)
    p.add_argument("--location")
    p.set_defaults(handler=list_vessels)
    p = vessel.add_parser("show", help="show a vessel and its lots")
    p.add_argument("code")
    p.set_defaults(handler=show_vessel)
    p = vessel.add_parser("status", help="cleaning/maintenance/retired moves")
    p.add_argument("code")
    p.add_argument("status", choices=VESSEL_STATUSES)
    p.set_defaults(handler=set_vessel_status)

    lot = sub.add_parser("lot", help="wine lots").add_subparsers(
        dest="lot_command", required=True
    )
    p = lot.add_parser("add", help="create a wine lot")
    p.add_argument("code")
    p.add_argument("--name", required=True)
    p.add_argument("--vintage", type=int, required=True)
    p.add_argument("--style", choices=LOT_STYLES, default="red")
    p.add_argument("--variety")
    p.add_argument("--status", choices=LOT_STATUSES, default="must")
    p.add_argument("--volume-l")
    p.add_argument("--vessel")
    p.add_argument("--started-on")
    p.add_argument("--notes")
    p.set_defaults(handler=add_lot)
    p = lot.add_parser("list", help="list wine lots")
    p.add_argument("--vintage", type=int)
    p.add_argument("--style", choices=LOT_STYLES)
    p.add_argument("--status", choices=LOT_STATUSES)
    p.add_argument("--vessel")
    p.set_defaults(handler=list_lots)
    p = lot.add_parser("show", help="show a lot and its crush sources")
    p.add_argument("code")
    p.set_defaults(handler=show_lot)
    p = lot.add_parser("status", help="move a lot through its lifecycle")
    p.add_argument("code")
    p.add_argument("status", choices=LOT_STATUSES)
    p.set_defaults(handler=set_lot_status)
    p = lot.add_parser("transfer", help="move a whole lot to a vessel")
    p.add_argument("code")
    p.add_argument("--vessel")
    p.add_argument("--clear", action="store_true")
    p.set_defaults(handler=transfer_lot)
    p = lot.add_parser("split", help="split part of a lot into a new lot")
    p.add_argument("code")
    p.add_argument("--new-code", required=True)
    p.add_argument("--volume-l", required=True)
    p.add_argument("--vessel")
    p.add_argument("--name")
    p.add_argument("--notes")
    p.set_defaults(handler=split_lot)
    p = lot.add_parser("adjust", help="record a measured volume change")
    p.add_argument("code")
    p.add_argument("--delta-l", required=True, help="signed litres, e.g. -12.5")
    p.add_argument("--reason", required=True)
    p.set_defaults(handler=adjust_lot_volume)

    crush = sub.add_parser("crush", help="crush intake").add_subparsers(
        dest="crush_command", required=True
    )
    p = crush.add_parser("add", help="crush part of an accepted pick into a lot")
    p.add_argument("--lot", required=True)
    p.add_argument("--pick", type=int, required=True)
    p.add_argument("--kg", required=True)
    p.add_argument("--juice-l", required=True)
    p.add_argument("--on", help="YYYY-MM-DD")
    p.add_argument("--notes")
    p.set_defaults(handler=add_crush)

    p = sub.add_parser("cellar", help="cellar capacity and volume summary")
    p.set_defaults(handler=cellar_summary)
