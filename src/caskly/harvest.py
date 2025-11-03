"""Harvest: picks and the bins they travel in.

A pick records one pass over a block (or one planting) on one date:
weight, ripeness readings (Brix, pH, titratable acidity), method and
crew. Two cross-entity rules guard it: the block must be clear of
spray withholding periods on the pick date, and a named planting
must actually be in production. Bins subdivide a pick for transport;
their total may never exceed the pick weight, and a rejected pick's
bins stop moving.
"""

from __future__ import annotations

import argparse
import sqlite3
from typing import Any

from caskly.common import get_block, get_planting
from caskly.errors import (
    InsufficientError,
    NotFoundError,
    TransitionError,
    ValidationError,
    conflict_or_validation,
)
from caskly.protection import assert_harvest_clear
from caskly.store import Store, row_dict
from caskly.values import (
    format_scaled,
    now_iso,
    optional_text,
    parse_date,
    parse_scaled,
    require_choice,
    require_code,
)

METHODS = ("hand", "machine")
PICK_STATUSES = ("recorded", "accepted", "rejected")
BIN_STATUSES = ("full", "in_transit", "emptied", "rejected")


def _pick_view(row: sqlite3.Row) -> dict[str, Any]:
    data = row_dict(row) or {}
    data["kg"] = format_scaled(int(data.pop("kg_grams")), 1000)
    for field, scale in (("brix_x10", 10), ("ph_x100", 100), ("ta_x100", 100)):
        value = data.pop(field)
        data[field.rsplit("_", 1)[0]] = (
            None if value is None else format_scaled(int(value), scale)
        )
    return data


def _bin_view(row: sqlite3.Row) -> dict[str, Any]:
    data = row_dict(row) or {}
    data["kg"] = format_scaled(int(data.pop("kg_grams")), 1000)
    return data


def _get_pick(store: Store, pick_id: int) -> sqlite3.Row:
    row = store.one(
        "SELECT h.*, b.code AS block_code, v.name AS variety_name,"
        " v.typical_brix_x10 FROM harvest_picks h"
        " JOIN blocks b ON b.id = h.block_id"
        " LEFT JOIN plantings p ON p.id = h.planting_id"
        " LEFT JOIN varieties v ON v.id = p.variety_id"
        " WHERE h.id = ?",
        (pick_id,),
    )
    if row is None:
        raise NotFoundError(f"no harvest pick {pick_id}")
    return row


def _binned_grams(store: Store, pick_id: int) -> int:
    return int(
        store.scalar(
            "SELECT COALESCE(SUM(kg_grams), 0) FROM harvest_bins"
            " WHERE pick_id = ? AND status != 'rejected'",
            (pick_id,),
        )
        or 0
    )


def _ripeness_note(row: sqlite3.Row) -> str | None:
    """Flag picks far from the variety's typical Brix, if known."""
    if row["brix_x10"] is None or row["typical_brix_x10"] is None:
        return None
    delta = int(row["brix_x10"]) - int(row["typical_brix_x10"])
    if delta <= -20:
        return "under-ripe versus variety typical Brix"
    if delta >= 20:
        return "over-ripe versus variety typical Brix"
    return "near variety typical Brix"


# --------------------------------------------------------------------- picks


def add_pick(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    block = get_block(store, args.block)
    if block["status"] == "retired":
        raise TransitionError(f"block {block['code']} is retired; no harvest")
    planting_id: int | None = None
    if args.planting is not None:
        planting = get_planting(store, args.planting)
        if int(planting["block_id"]) != int(block["id"]):
            raise ValidationError(
                f"planting {args.planting} is in block "
                f"{planting['block_code']}, not {block['code']}"
            )
        if planting["status"] != "producing":
            raise TransitionError(
                f"planting {args.planting} is {planting['status']}; "
                "only producing plantings are harvested"
            )
        planting_id = args.planting
    picked = parse_date(args.on, "on")
    kg_grams = parse_scaled(args.kg, "kg", 1000, minimum=1)
    brix = (
        None
        if args.brix is None
        else parse_scaled(args.brix, "brix", 10, minimum=50, maximum=400)
    )
    ph = (
        None
        if args.ph is None
        else parse_scaled(args.ph, "ph", 100, minimum=200, maximum=600)
    )
    ta = (
        None
        if args.ta is None
        else parse_scaled(args.ta, "ta", 100, minimum=0, maximum=3000)
    )
    with store.write(args.actor):
        assert_harvest_clear(store, int(block["id"]), picked)
        cur = store.conn.execute(
            "INSERT INTO harvest_picks"
            " (block_id, planting_id, picked_on, kg_grams, brix_x10,"
            "  ph_x100, ta_x100, method, crew, status, notes, created_at)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 'recorded', ?, ?)",
            (
                block["id"],
                planting_id,
                picked.isoformat(),
                kg_grams,
                brix,
                ph,
                ta,
                require_choice(args.method, "method", METHODS),
                optional_text(args.crew),
                optional_text(args.notes),
                now_iso(),
            ),
        )
        pick_id = int(cur.lastrowid or 0)
        store.audit(
            args.actor,
            "harvest.pick",
            "harvest_pick",
            pick_id,
            {"block": block["code"], "kg": format_scaled(kg_grams, 1000)},
        )
    row = _get_pick(store, pick_id)
    return {"pick": _pick_view(row), "ripeness": _ripeness_note(row)}


def list_picks(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    sql = (
        "SELECT h.*, b.code AS block_code, v.name AS variety_name"
        " FROM harvest_picks h JOIN blocks b ON b.id = h.block_id"
        " LEFT JOIN plantings p ON p.id = h.planting_id"
        " LEFT JOIN varieties v ON v.id = p.variety_id WHERE 1 = 1"
    )
    params: list[Any] = []
    if args.block:
        sql += " AND h.block_id = ?"
        params.append(get_block(store, args.block)["id"])
    if args.season:
        sql += " AND substr(h.picked_on, 1, 4) = ?"
        params.append(str(args.season))
    if args.status:
        sql += " AND h.status = ?"
        params.append(require_choice(args.status, "status", PICK_STATUSES))
    rows = store.all(sql + " ORDER BY h.picked_on, h.id", tuple(params))
    return {"picks": [_pick_view(row) for row in rows]}


def show_pick(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    row = _get_pick(store, args.id)
    bins = store.all(
        "SELECT * FROM harvest_bins WHERE pick_id = ? ORDER BY code", (args.id,)
    )
    binned = _binned_grams(store, args.id)
    return {
        "pick": _pick_view(row),
        "ripeness": _ripeness_note(row),
        "binned_kg": format_scaled(binned, 1000),
        "unbinned_kg": format_scaled(int(row["kg_grams"]) - binned, 1000),
        "bins": [_bin_view(item) for item in bins],
    }


def set_pick_status(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    row = _get_pick(store, args.id)
    target = require_choice(args.status, "status", PICK_STATUSES)
    if row["status"] != "recorded" or target == "recorded":
        raise TransitionError(
            f"pick {args.id} is {row['status']}; only recorded picks "
            "can be accepted or rejected"
        )
    with store.write(args.actor):
        store.conn.execute(
            "UPDATE harvest_picks SET status = ? WHERE id = ?", (target, args.id)
        )
        store.audit(
            args.actor,
            "harvest.pick_status",
            "harvest_pick",
            args.id,
            {"to": target},
        )
    return {"pick": _pick_view(_get_pick(store, args.id))}


def yield_report(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    season = str(args.season)
    # Producing vine counts ride along as a grouped LEFT JOIN, so
    # the report is one query per grouping, not one per block.
    by_block = store.all(
        "SELECT b.code AS block_code, b.area_m2,"
        " SUM(h.kg_grams) AS kg_grams, COUNT(*) AS picks,"
        " SUM(h.kg_grams * h.brix_x10) AS brix_weighted,"
        " SUM(CASE WHEN h.brix_x10 IS NOT NULL THEN h.kg_grams END)"
        "   AS brix_grams,"
        " COALESCE(pv.vines, 0) AS vines"
        " FROM harvest_picks h JOIN blocks b ON b.id = h.block_id"
        " LEFT JOIN (SELECT block_id, SUM(vine_count) AS vines"
        "   FROM plantings WHERE status = 'producing'"
        "   GROUP BY block_id) pv ON pv.block_id = b.id"
        " WHERE substr(h.picked_on, 1, 4) = ? AND h.status != 'rejected'"
        " GROUP BY b.id ORDER BY b.code",
        (season,),
    )
    blocks = []
    for row in by_block:
        grams = int(row["kg_grams"])
        area_m2 = int(row["area_m2"])
        vines = int(row["vines"])
        avg_brix = None
        if row["brix_grams"]:
            brix_grams = int(row["brix_grams"])
            avg_brix = format_scaled(
                (2 * int(row["brix_weighted"]) + brix_grams) // (2 * brix_grams),
                10,
            )
        # Display ratios rounded half-up in integer arithmetic:
        # tonnes/ha = grams / (1000 * area_m2 / 10000) / 1000,
        # kg/vine = grams / 1000 / vines; both to two decimals.
        tonnes_centi = (
            (2 * grams * 10000 * 100 + 1000 * 1000 * area_m2)
            // (2 * 1000 * 1000 * area_m2)
            if area_m2
            else 0
        )
        kg_vine_centi = (
            (2 * grams * 100 + 1000 * vines) // (2 * 1000 * vines) if vines else None
        )
        blocks.append(
            {
                "block": row["block_code"],
                "picks": int(row["picks"]),
                "kg": format_scaled(grams, 1000),
                "tonnes_per_ha": tonnes_centi / 100,
                "kg_per_vine": (None if kg_vine_centi is None else kg_vine_centi / 100),
                "weighted_brix": avg_brix,
            }
        )
    by_variety = store.all(
        "SELECT COALESCE(v.name, '(block pick)') AS variety,"
        " SUM(h.kg_grams) AS kg_grams, COUNT(*) AS picks"
        " FROM harvest_picks h"
        " LEFT JOIN plantings p ON p.id = h.planting_id"
        " LEFT JOIN varieties v ON v.id = p.variety_id"
        " WHERE substr(h.picked_on, 1, 4) = ? AND h.status != 'rejected'"
        " GROUP BY variety ORDER BY kg_grams DESC",
        (season,),
    )
    varieties = [
        {
            "variety": row["variety"],
            "picks": int(row["picks"]),
            "kg": format_scaled(int(row["kg_grams"]), 1000),
        }
        for row in by_variety
    ]
    total_grams = sum(int(row["kg_grams"]) for row in by_block)
    return {
        "season": args.season,
        "total_kg": format_scaled(total_grams, 1000),
        "by_block": blocks,
        "by_variety": varieties,
    }


# ---------------------------------------------------------------------- bins


def add_bin(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    pick = _get_pick(store, args.pick)
    if pick["status"] == "rejected":
        raise TransitionError(f"pick {args.pick} is rejected; no bins")
    code = require_code(args.code)
    kg_grams = parse_scaled(args.kg, "kg", 1000, minimum=1)
    with store.write(args.actor):
        already = _binned_grams(store, args.pick)
        if already + kg_grams > int(pick["kg_grams"]):
            raise InsufficientError(
                f"bins would total {format_scaled(already + kg_grams, 1000)} kg"
                f" but pick {args.pick} is only"
                f" {format_scaled(int(pick['kg_grams']), 1000)} kg"
            )
        try:
            cur = store.conn.execute(
                "INSERT INTO harvest_bins"
                " (code, pick_id, kg_grams, status, notes, created_at)"
                " VALUES (?, ?, ?, 'full', ?, ?)",
                (code, args.pick, kg_grams, optional_text(args.notes), now_iso()),
            )
        except sqlite3.IntegrityError as exc:
            raise conflict_or_validation(exc, f"bin {code!r} already exists") from exc
        bin_id = int(cur.lastrowid or 0)
        store.audit(
            args.actor,
            "harvest.bin",
            "harvest_bin",
            bin_id,
            {"code": code, "pick": args.pick},
        )
    row = store.one("SELECT * FROM harvest_bins WHERE id = ?", (bin_id,))
    if row is None:  # pragma: no cover - just inserted
        raise NotFoundError(f"no bin {bin_id}")
    return {"bin": _bin_view(row)}


def list_bins(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    sql = (
        "SELECT bn.*, b.code AS block_code FROM harvest_bins bn"
        " JOIN harvest_picks h ON h.id = bn.pick_id"
        " JOIN blocks b ON b.id = h.block_id WHERE 1 = 1"
    )
    params: list[Any] = []
    if args.pick:
        sql += " AND bn.pick_id = ?"
        params.append(args.pick)
    if args.status:
        sql += " AND bn.status = ?"
        params.append(require_choice(args.status, "status", BIN_STATUSES))
    rows = store.all(sql + " ORDER BY bn.code", tuple(params))
    return {"bins": [_bin_view(row) for row in rows]}


def set_bin_status(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    row = store.one(
        "SELECT bn.*, h.status AS pick_status FROM harvest_bins bn"
        " JOIN harvest_picks h ON h.id = bn.pick_id WHERE bn.code = ?"
        " COLLATE NOCASE",
        (require_code(args.code),),
    )
    if row is None:
        raise NotFoundError(f"no bin {args.code!r}")
    target = require_choice(args.status, "status", BIN_STATUSES)
    allowed: dict[str, tuple[str, ...]] = {
        "full": ("in_transit", "emptied", "rejected"),
        "in_transit": ("emptied", "rejected"),
        "emptied": (),
        "rejected": (),
    }
    if target not in allowed[str(row["status"])]:
        raise TransitionError(
            f"bin {args.code} cannot go from {row['status']} to {target}"
        )
    if row["pick_status"] == "rejected" and target != "rejected":
        raise TransitionError(
            f"pick {row['pick_id']} is rejected; its bins cannot move"
        )
    with store.write(args.actor):
        store.conn.execute(
            "UPDATE harvest_bins SET status = ? WHERE id = ?",
            (target, row["id"]),
        )
        store.audit(
            args.actor,
            "harvest.bin_status",
            "harvest_bin",
            int(row["id"]),
            {"code": args.code, "to": target},
        )
    updated = store.one("SELECT * FROM harvest_bins WHERE id = ?", (row["id"],))
    if updated is None:  # pragma: no cover - just updated
        raise NotFoundError(f"no bin {args.code!r}")
    return {"bin": _bin_view(updated)}


# ---------------------------------------------------------------------- CLI


def register(sub: argparse._SubParsersAction[Any]) -> None:
    harvest = sub.add_parser("harvest", help="harvest picks").add_subparsers(
        dest="harvest_command", required=True
    )
    p = harvest.add_parser("add", help="record a pick")
    p.add_argument("--block", required=True)
    p.add_argument("--planting", type=int)
    p.add_argument("--on", required=True, help="YYYY-MM-DD")
    p.add_argument("--kg", required=True)
    p.add_argument("--brix")
    p.add_argument("--ph")
    p.add_argument("--ta", help="titratable acidity g/L")
    p.add_argument("--method", choices=METHODS, default="hand")
    p.add_argument("--crew")
    p.add_argument("--notes")
    p.set_defaults(handler=add_pick)
    p = harvest.add_parser("list", help="list picks")
    p.add_argument("--block")
    p.add_argument("--season", type=int)
    p.add_argument("--status", choices=PICK_STATUSES)
    p.set_defaults(handler=list_picks)
    p = harvest.add_parser("show", help="show a pick and its bins")
    p.add_argument("id", type=int)
    p.set_defaults(handler=show_pick)
    p = harvest.add_parser("status", help="accept or reject a pick")
    p.add_argument("id", type=int)
    p.add_argument("status", choices=PICK_STATUSES)
    p.set_defaults(handler=set_pick_status)
    p = harvest.add_parser("yield", help="season yield by block and variety")
    p.add_argument("--season", type=int, required=True)
    p.set_defaults(handler=yield_report)

    bin_cmd = sub.add_parser("bin", help="harvest bins").add_subparsers(
        dest="bin_command", required=True
    )
    p = bin_cmd.add_parser("add", help="add a bin to a pick")
    p.add_argument("code")
    p.add_argument("--pick", type=int, required=True)
    p.add_argument("--kg", required=True)
    p.add_argument("--notes")
    p.set_defaults(handler=add_bin)
    p = bin_cmd.add_parser("list", help="list bins")
    p.add_argument("--pick", type=int)
    p.add_argument("--status", choices=BIN_STATUSES)
    p.set_defaults(handler=list_bins)
    p = bin_cmd.add_parser("status", help="move a bin")
    p.add_argument("code")
    p.add_argument("status", choices=BIN_STATUSES)
    p.set_defaults(handler=set_bin_status)
