"""Shared lookups used by more than one domain module."""

from __future__ import annotations

import sqlite3

from caskly.errors import NotFoundError
from caskly.store import Store
from caskly.values import format_scaled, parse_scaled


def get_block(store: Store, ref: str) -> sqlite3.Row:
    """Resolve a block by code (case-insensitive) or numeric id."""
    row = store.one(
        "SELECT * FROM blocks WHERE code = ? COLLATE NOCASE OR id = ?",
        (ref, int(ref) if ref.isdigit() else -1),
    )
    if row is None:
        raise NotFoundError(f"no block {ref!r}")
    return row


def get_variety(store: Store, ref: str) -> sqlite3.Row:
    """Resolve a variety by name (case-insensitive) or numeric id."""
    row = store.one(
        "SELECT * FROM varieties WHERE name = ? COLLATE NOCASE OR id = ?",
        (ref, int(ref) if ref.isdigit() else -1),
    )
    if row is None:
        raise NotFoundError(f"no variety {ref!r}")
    return row


def get_planting(store: Store, planting_id: int) -> sqlite3.Row:
    row = store.one(
        "SELECT p.*, b.code AS block_code, v.name AS variety_name,"
        " v.color AS variety_color"
        " FROM plantings p"
        " JOIN blocks b ON b.id = p.block_id"
        " JOIN varieties v ON v.id = p.variety_id"
        " WHERE p.id = ?",
        (planting_id,),
    )
    if row is None:
        raise NotFoundError(f"no planting {planting_id}")
    return row


def litres(ml: int) -> str:
    """Format millilitres as a litres string for views."""
    return format_scaled(ml, 1000)


def parse_litres(value: str, field: str = "volume-l") -> int:
    """Parse a litres decimal into integer millilitres."""
    return parse_scaled(value, field, 1000, minimum=0)


def sync_vessel_status(store: Store, vessel_id: int | None) -> None:
    """Re-derive empty/in_use from occupancy after a lot movement."""
    if vessel_id is None:
        return
    row = store.one("SELECT status FROM vessels WHERE id = ?", (vessel_id,))
    if row is None or row["status"] not in ("empty", "in_use"):
        return
    occupant = store.one(
        "SELECT id FROM wine_lots WHERE vessel_id = ? AND volume_ml > 0"
        " AND status NOT IN ('bottled', 'archived') LIMIT 1",
        (vessel_id,),
    )
    target = "in_use" if occupant is not None else "empty"
    if target != row["status"]:
        store.conn.execute(
            "UPDATE vessels SET status = ? WHERE id = ?", (target, vessel_id)
        )
