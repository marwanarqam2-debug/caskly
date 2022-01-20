"""Vineyard structure: grape varieties, blocks and plantings.

A *block* is a contiguous piece of vineyard with one soil/aspect
identity. A *planting* occupies a run of rows inside a block with one
variety/clone/rootstock combination. Plantings are the unit that
scouting, spraying and harvest later attach to, so their rules are
strict: row runs of live plantings in a block may not overlap, a
retired or fallow block takes no new planting, and a block cannot be
retired while vines are still producing in it.
"""

from __future__ import annotations

import argparse
import sqlite3
from typing import Any

from caskly.common import get_block, get_planting, get_variety
from caskly.errors import ConflictError, TransitionError, conflict_or_validation
from caskly.store import Store, row_dict, rows_dict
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

COLORS = ("red", "white", "rose")
BLOCK_STATUSES = ("active", "fallow", "retired")
PLANTING_STATUSES = ("young", "producing", "grafted", "removed")
LIVE_PLANTING = ("young", "producing", "grafted")


def _variety_view(row: sqlite3.Row) -> dict[str, Any]:
    data = row_dict(row) or {}
    brix = data.pop("typical_brix_x10")
    data["typical_brix"] = None if brix is None else format_scaled(brix, 10)
    return data


def _block_view(row: sqlite3.Row) -> dict[str, Any]:
    data = row_dict(row) or {}
    data["area_ha"] = format_scaled(int(data["area_m2"]), 10000)
    return data


def _planting_view(row: sqlite3.Row) -> dict[str, Any]:
    data = row_dict(row) or {}
    data["rows"] = f"{data['row_start']}-{data['row_end']}"
    data["row_count"] = int(data["row_end"]) - int(data["row_start"]) + 1
    return data


# ---------------------------------------------------------------- varieties


def add_variety(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    name = require_text(args.name, "name", max_len=80)
    color = require_choice(args.color, "color", COLORS)
    brix = (
        None
        if args.typical_brix is None
        else parse_scaled(
            args.typical_brix, "typical-brix", 10, minimum=100, maximum=350
        )
    )
    with store.write(args.actor):
        try:
            cur = store.conn.execute(
                "INSERT INTO varieties"
                " (name, color, origin, typical_brix_x10, notes, created_at)"
                " VALUES (?, ?, ?, ?, ?, ?)",
                (
                    name,
                    color,
                    optional_text(args.origin),
                    brix,
                    optional_text(args.notes),
                    now_iso(),
                ),
            )
        except sqlite3.IntegrityError as exc:
            raise conflict_or_validation(
                exc, f"variety {name!r} already exists"
            ) from exc
        variety_id = int(cur.lastrowid or 0)
        store.audit(args.actor, "variety.add", "variety", variety_id, {"name": name})
    return {"variety": _variety_view(get_variety(store, str(variety_id)))}


def list_varieties(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    sql = "SELECT * FROM varieties"
    params: tuple[Any, ...] = ()
    if args.color:
        sql += " WHERE color = ?"
        params = (require_choice(args.color, "color", COLORS),)
    rows = store.all(sql + " ORDER BY name", params)
    return {"varieties": [_variety_view(row) for row in rows]}


def show_variety(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    variety = get_variety(store, args.ref)
    plantings = store.all(
        "SELECT p.*, b.code AS block_code FROM plantings p"
        " JOIN blocks b ON b.id = p.block_id"
        " WHERE p.variety_id = ? AND p.status != 'removed'"
        " ORDER BY b.code, p.row_start",
        (variety["id"],),
    )
    vines = sum(int(row["vine_count"]) for row in plantings)
    return {
        "variety": _variety_view(variety),
        "live_plantings": len(plantings),
        "live_vines": vines,
        "plantings": [_planting_view(row) for row in plantings],
    }


# ------------------------------------------------------------------- blocks


def add_block(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    code = require_code(args.code)
    name = require_text(args.name, "name", max_len=120)
    area_m2 = parse_scaled(args.area_ha, "area-ha", 10000, minimum=1)
    with store.write(args.actor):
        try:
            cur = store.conn.execute(
                "INSERT INTO blocks"
                " (code, name, area_m2, soil, aspect, elevation_m, status,"
                "  notes, created_at)"
                " VALUES (?, ?, ?, ?, ?, ?, 'active', ?, ?)",
                (
                    code,
                    name,
                    area_m2,
                    optional_text(args.soil),
                    optional_text(args.aspect),
                    args.elevation_m,
                    optional_text(args.notes),
                    now_iso(),
                ),
            )
        except sqlite3.IntegrityError as exc:
            raise conflict_or_validation(exc, f"block {code!r} already exists") from exc
        block_id = int(cur.lastrowid or 0)
        store.audit(args.actor, "block.add", "block", block_id, {"code": code})
    return {"block": _block_view(get_block(store, str(block_id)))}


def list_blocks(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    sql = (
        "SELECT b.*, COALESCE(SUM(CASE WHEN p.status != 'removed'"
        " THEN p.vine_count END), 0) AS live_vines,"
        " COUNT(CASE WHEN p.status != 'removed' THEN p.id END) AS plantings"
        " FROM blocks b LEFT JOIN plantings p ON p.block_id = b.id"
    )
    params: tuple[Any, ...] = ()
    if args.status:
        sql += " WHERE b.status = ?"
        params = (require_choice(args.status, "status", BLOCK_STATUSES),)
    rows = store.all(sql + " GROUP BY b.id ORDER BY b.code", params)
    blocks = []
    for row in rows:
        view = _block_view(row)
        view["vines_per_ha"] = round(
            int(row["live_vines"]) * 10000 / int(row["area_m2"])
        )
        blocks.append(view)
    return {"blocks": blocks}


def show_block(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    block = get_block(store, args.ref)
    plantings = store.all(
        "SELECT p.*, v.name AS variety_name, v.color AS variety_color"
        " FROM plantings p JOIN varieties v ON v.id = p.variety_id"
        " WHERE p.block_id = ? ORDER BY p.row_start",
        (block["id"],),
    )
    live = [row for row in plantings if row["status"] != "removed"]
    vines = sum(int(row["vine_count"]) for row in live)
    by_color: dict[str, int] = {}
    for row in live:
        by_color[row["variety_color"]] = by_color.get(row["variety_color"], 0) + int(
            row["vine_count"]
        )
    return {
        "block": _block_view(block),
        "live_vines": vines,
        "vines_per_ha": round(vines * 10000 / int(block["area_m2"])),
        "vine_share_by_color_pct": {
            color: percent(count, vines) for color, count in sorted(by_color.items())
        },
        "plantings": [_planting_view(row) for row in plantings],
    }


def set_block_status(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    block = get_block(store, args.ref)
    target = require_choice(args.status, "status", BLOCK_STATUSES)
    current = str(block["status"])
    if target == current:
        raise TransitionError(f"block {block['code']} is already {target}")
    if current == "retired":
        raise TransitionError(f"block {block['code']} is retired and cannot reopen")
    with store.write(args.actor):
        if target in ("fallow", "retired"):
            producing = int(
                store.scalar(
                    "SELECT COUNT(*) FROM plantings"
                    " WHERE block_id = ? AND status = 'producing'",
                    (block["id"],),
                )
                or 0
            )
            if producing:
                raise TransitionError(
                    f"block {block['code']} still has {producing} producing "
                    "planting(s); remove or graft them first"
                )
        store.conn.execute(
            "UPDATE blocks SET status = ? WHERE id = ?", (target, block["id"])
        )
        store.audit(
            args.actor,
            "block.status",
            "block",
            int(block["id"]),
            {"from": current, "to": target},
        )
    return {"block": _block_view(get_block(store, str(block["id"])))}


# ---------------------------------------------------------------- plantings


def _check_row_overlap(
    store: Store, block_id: int, row_start: int, row_end: int
) -> None:
    clash = store.one(
        "SELECT id, row_start, row_end FROM plantings"
        " WHERE block_id = ? AND status != 'removed'"
        " AND row_start <= ? AND row_end >= ?",
        (block_id, row_end, row_start),
    )
    if clash is not None:
        raise ConflictError(
            f"rows {row_start}-{row_end} overlap planting {clash['id']} "
            f"(rows {clash['row_start']}-{clash['row_end']})"
        )


def add_planting(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    block = get_block(store, args.block)
    variety = get_variety(store, args.variety)
    if block["status"] != "active":
        raise TransitionError(
            f"block {block['code']} is {block['status']}; "
            "plantings need an active block"
        )
    row_start = require_int(args.row_start, "row-start", minimum=1)
    row_end = require_int(args.row_end, "row-end", minimum=row_start)
    vines = require_int(args.vines, "vines", minimum=1)
    planted = parse_date(args.planted_on, "planted-on")
    status = require_choice(args.status, "status", LIVE_PLANTING)
    with store.write(args.actor):
        _check_row_overlap(store, int(block["id"]), row_start, row_end)
        cur = store.conn.execute(
            "INSERT INTO plantings"
            " (block_id, variety_id, clone, rootstock, row_start, row_end,"
            "  vine_count, row_spacing_cm, vine_spacing_cm, planted_on,"
            "  status, notes, created_at)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                block["id"],
                variety["id"],
                optional_text(args.clone),
                optional_text(args.rootstock),
                row_start,
                row_end,
                vines,
                args.row_spacing_cm,
                args.vine_spacing_cm,
                planted.isoformat(),
                status,
                optional_text(args.notes),
                now_iso(),
            ),
        )
        planting_id = int(cur.lastrowid or 0)
        store.audit(
            args.actor,
            "planting.add",
            "planting",
            planting_id,
            {
                "block": block["code"],
                "variety": variety["name"],
                "rows": f"{row_start}-{row_end}",
            },
        )
    return {"planting": _planting_view(get_planting(store, planting_id))}


def list_plantings(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    sql = (
        "SELECT p.*, b.code AS block_code, v.name AS variety_name,"
        " v.color AS variety_color FROM plantings p"
        " JOIN blocks b ON b.id = p.block_id"
        " JOIN varieties v ON v.id = p.variety_id WHERE 1 = 1"
    )
    params: list[Any] = []
    if args.block:
        sql += " AND p.block_id = ?"
        params.append(get_block(store, args.block)["id"])
    if args.variety:
        sql += " AND p.variety_id = ?"
        params.append(get_variety(store, args.variety)["id"])
    if args.status:
        sql += " AND p.status = ?"
        params.append(require_choice(args.status, "status", PLANTING_STATUSES))
    rows = store.all(sql + " ORDER BY b.code, p.row_start", tuple(params))
    return {"plantings": [_planting_view(row) for row in rows]}


def show_planting(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    return {"planting": _planting_view(get_planting(store, args.id))}


def set_planting_status(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    planting = get_planting(store, args.id)
    target = require_choice(args.status, "status", PLANTING_STATUSES)
    current = str(planting["status"])
    allowed: dict[str, tuple[str, ...]] = {
        "young": ("producing", "grafted", "removed"),
        "producing": ("grafted", "removed"),
        "grafted": ("young", "producing", "removed"),
        "removed": (),
    }
    if target not in allowed[current]:
        raise TransitionError(
            f"planting {args.id} cannot go from {current} to {target}"
        )
    removed_on = None
    if target == "removed":
        removed_on = parse_date(args.on or now_iso()[:10], "on").isoformat()
    with store.write(args.actor):
        store.conn.execute(
            "UPDATE plantings SET status = ?, removed_on = ? WHERE id = ?",
            (target, removed_on, args.id),
        )
        store.audit(
            args.actor,
            "planting.status",
            "planting",
            args.id,
            {"from": current, "to": target},
        )
    return {"planting": _planting_view(get_planting(store, args.id))}


def vineyard_summary(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    blocks = store.all("SELECT * FROM blocks ORDER BY code")
    totals = store.one(
        "SELECT COALESCE(SUM(vine_count), 0) AS vines, COUNT(*) AS plantings"
        " FROM plantings WHERE status != 'removed'"
    )
    by_variety = store.all(
        "SELECT v.name, v.color, SUM(p.vine_count) AS vines"
        " FROM plantings p JOIN varieties v ON v.id = p.variety_id"
        " WHERE p.status != 'removed' GROUP BY v.id ORDER BY vines DESC"
    )
    area_m2 = sum(int(row["area_m2"]) for row in blocks if row["status"] != "retired")
    vines = int(totals["vines"]) if totals else 0
    return {
        "blocks": len(blocks),
        "active_blocks": sum(1 for row in blocks if row["status"] == "active"),
        "area_ha": format_scaled(area_m2, 10000),
        "live_plantings": int(totals["plantings"]) if totals else 0,
        "live_vines": vines,
        "vines_per_ha": round(vines * 10000 / area_m2) if area_m2 else 0,
        "varieties": rows_dict(by_variety),
    }


# ---------------------------------------------------------------------- CLI


def register(sub: argparse._SubParsersAction[Any]) -> None:
    variety = sub.add_parser("variety", help="grape varieties").add_subparsers(
        dest="variety_command", required=True
    )
    p = variety.add_parser("add", help="add a variety")
    p.add_argument("name")
    p.add_argument("--color", required=True, choices=COLORS)
    p.add_argument("--origin")
    p.add_argument("--typical-brix", help="typical harvest Brix, e.g. 23.5")
    p.add_argument("--notes")
    p.set_defaults(handler=add_variety)
    p = variety.add_parser("list", help="list varieties")
    p.add_argument("--color", choices=COLORS)
    p.set_defaults(handler=list_varieties)
    p = variety.add_parser("show", help="show a variety and its plantings")
    p.add_argument("ref", help="variety name or id")
    p.set_defaults(handler=show_variety)

    block = sub.add_parser("block", help="vineyard blocks").add_subparsers(
        dest="block_command", required=True
    )
    p = block.add_parser("add", help="add a block")
    p.add_argument("code")
    p.add_argument("--name", required=True)
    p.add_argument("--area-ha", required=True, help="area in hectares, e.g. 2.35")
    p.add_argument("--soil")
    p.add_argument("--aspect")
    p.add_argument("--elevation-m", type=int)
    p.add_argument("--notes")
    p.set_defaults(handler=add_block)
    p = block.add_parser("list", help="list blocks with live vine counts")
    p.add_argument("--status", choices=BLOCK_STATUSES)
    p.set_defaults(handler=list_blocks)
    p = block.add_parser("show", help="show a block and its plantings")
    p.add_argument("ref", help="block code or id")
    p.set_defaults(handler=show_block)
    p = block.add_parser("status", help="change block status")
    p.add_argument("ref")
    p.add_argument("status", choices=BLOCK_STATUSES)
    p.set_defaults(handler=set_block_status)

    planting = sub.add_parser("planting", help="row plantings").add_subparsers(
        dest="planting_command", required=True
    )
    p = planting.add_parser("add", help="plant a run of rows")
    p.add_argument("--block", required=True)
    p.add_argument("--variety", required=True)
    p.add_argument("--clone")
    p.add_argument("--rootstock")
    p.add_argument("--row-start", type=int, required=True)
    p.add_argument("--row-end", type=int, required=True)
    p.add_argument("--vines", type=int, required=True)
    p.add_argument("--row-spacing-cm", type=int)
    p.add_argument("--vine-spacing-cm", type=int)
    p.add_argument("--planted-on", required=True, help="YYYY-MM-DD")
    p.add_argument("--status", choices=LIVE_PLANTING, default="producing")
    p.add_argument("--notes")
    p.set_defaults(handler=add_planting)
    p = planting.add_parser("list", help="list plantings")
    p.add_argument("--block")
    p.add_argument("--variety")
    p.add_argument("--status", choices=PLANTING_STATUSES)
    p.set_defaults(handler=list_plantings)
    p = planting.add_parser("show", help="show one planting")
    p.add_argument("id", type=int)
    p.set_defaults(handler=show_planting)
    p = planting.add_parser("status", help="change planting status")
    p.add_argument("id", type=int)
    p.add_argument("status", choices=PLANTING_STATUSES)
    p.add_argument("--on", help="removal date YYYY-MM-DD (for removed)")
    p.set_defaults(handler=set_planting_status)

    p = sub.add_parser("vineyard", help="vineyard-wide summary")
    p.set_defaults(handler=vineyard_summary)
