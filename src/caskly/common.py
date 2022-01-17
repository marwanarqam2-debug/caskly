"""Shared lookups used by more than one domain module."""

from __future__ import annotations

import sqlite3

from caskly.errors import NotFoundError
from caskly.store import Store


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
