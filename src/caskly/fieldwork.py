"""Vineyard field work: canopy operations and irrigation.

Every pass through the vines is recorded against a block (and
optionally one planting, whose row run bounds the rows worked):
pruning, shoot thinning, leaf removal, hedging, tying, suckering,
cover-crop work, fertilising and irrigation. Irrigation carries the
water applied and the method, from which the depth in millimetres
over the worked area and litres per vine are derived; soil-moisture
readings before/after are kept so a pass that did not wet the soil
is visible. Crew hours and cost roll up per block and season, so
the cost of a canopy programme is a query, not a guess.

Work cannot be recorded on a retired block or a removed planting,
an identical pass (same block, kind, date and rows) is refused as a
duplicate, and a mistaken record is voided with a reason rather
than deleted -- summaries only count live records.
"""

from __future__ import annotations

import argparse
import sqlite3
from typing import Any

from caskly.common import get_block, get_planting, litres, parse_litres
from caskly.errors import (
    ConflictError,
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
    require_choice,
    require_code,
    require_int,
    require_text,
)

KINDS = (
    "pruning",
    "shoot_thinning",
    "leaf_removal",
    "hedging",
    "tying",
    "suckering",
    "cover_crop",
    "fertilising",
    "irrigation",
    "other",
)
METHODS = ("drip", "sprinkler", "furrow", "flood", "manual")
STATUSES = ("recorded", "void")


def get_work(store: Store, ref: str) -> sqlite3.Row:
    row = store.one(
        "SELECT w.*, b.code AS block_code, b.area_m2 AS block_area_m2,"
        " v.name AS variety_name FROM vineyard_work w"
        " JOIN blocks b ON b.id = w.block_id"
        " LEFT JOIN plantings p ON p.id = w.planting_id"
        " LEFT JOIN varieties v ON v.id = p.variety_id"
        " WHERE w.code = ? COLLATE NOCASE OR w.id = ?",
        (ref, int(ref) if ref.isdigit() else -1),
    )
    if row is None:
        raise NotFoundError(f"no field work record {ref!r}")
    return row


def _worked_area_m2(store: Store, row: sqlite3.Row) -> int:
    """Area the pass covered: planting share of the block, else block."""
    if row["planting_id"] is None:
        return int(row["block_area_m2"])
    planting = get_planting(store, int(row["planting_id"]))
    live_vines = int(
        store.scalar(
            "SELECT COALESCE(SUM(vine_count), 0) FROM plantings"
            " WHERE block_id = ? AND status != 'removed'",
            (row["block_id"],),
        )
        or 0
    )
    if live_vines <= 0:
        return int(row["block_area_m2"])
    rows_worked = int(row["row_end"]) - int(row["row_start"]) + 1
    rows_total = int(planting["row_end"]) - int(planting["row_start"]) + 1
    share = int(planting["vine_count"]) / live_vines
    return max(1, round(int(row["block_area_m2"]) * share * rows_worked / rows_total))


def work_view(store: Store, row: sqlite3.Row) -> dict[str, Any]:
    data = row_dict(row) or {}
    area_m2 = _worked_area_m2(store, row)
    data.pop("block_area_m2", None)
    data["area_ha"] = format_scaled(area_m2, 10000)
    water_ml = int(data.pop("water_ml"))
    data["water_litres"] = litres(water_ml) if water_ml else None
    if water_ml:
        # 1 mm over 1 m2 is 1 litre; depth_x10 = ml / (100 * m2).
        data["depth_mm"] = format_scaled(round(water_ml / (100 * area_m2)), 10)
    else:
        data["depth_mm"] = None
    for field in ("soil_moisture_before_x10", "soil_moisture_after_x10"):
        value = data.pop(field)
        data[field.removesuffix("_x10") + "_pct"] = (
            None if value is None else format_scaled(int(value), 10)
        )
    data["crew_hours"] = format_scaled(int(data.pop("crew_hours_x10")), 10)
    cost = int(data.pop("cost_cents"))
    data["cost"] = format_money(cost)
    data["cost_per_ha"] = format_money(round(cost * 10000 / area_m2))
    warnings: list[str] = []
    before = row["soil_moisture_before_x10"]
    after = row["soil_moisture_after_x10"]
    if (
        row["kind"] == "irrigation"
        and before is not None
        and after is not None
        and int(after) <= int(before)
    ):
        warnings.append(
            "soil moisture did not rise after irrigation;"
            " check emitters or the reading"
        )
    data["warnings"] = warnings
    return data


def add_work(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    code = require_code(args.code)
    kind = require_choice(args.kind, "kind", KINDS)
    block = get_block(store, args.block)
    if block["status"] == "retired":
        raise TransitionError(f"block {block['code']} is retired")
    on_date = parse_date(args.on, "on")
    planting = None
    if args.planting is not None:
        planting = get_planting(store, args.planting)
        if int(planting["block_id"]) != int(block["id"]):
            raise ValidationError(
                f"planting {args.planting} is in block"
                f" {planting['block_code']}, not {block['code']}"
            )
        if planting["status"] == "removed":
            raise TransitionError(f"planting {args.planting} has been removed")
        if on_date.isoformat() < str(planting["planted_on"]):
            raise ValidationError(
                "work date is before the planting was planted"
                f" ({planting['planted_on']})"
            )
    row_start = args.row_start
    row_end = args.row_end
    if (row_start is None) != (row_end is None):
        raise ValidationError("give both --row-start and --row-end")
    if planting is not None and row_start is None:
        row_start, row_end = int(planting["row_start"]), int(planting["row_end"])
    if row_start is not None:
        require_int(row_start, "row-start", minimum=1)
        require_int(row_end, "row-end", minimum=row_start)
        if planting is not None and (
            row_start < int(planting["row_start"]) or row_end > int(planting["row_end"])
        ):
            raise ValidationError(
                f"rows {row_start}-{row_end} are outside the"
                f" planting's rows {planting['row_start']}-"
                f"{planting['row_end']}"
            )
    water_ml = 0
    method = ""
    if kind == "irrigation":
        if args.water_l is None:
            raise ValidationError("irrigation needs --water-l")
        water_ml = parse_litres(args.water_l, "water-l")
        if water_ml <= 0:
            raise ValidationError("water-l must be positive")
        method = require_choice(args.method or "drip", "method", METHODS)
    elif args.water_l is not None or args.method is not None:
        raise ValidationError("--water-l/--method only apply to irrigation work")
    moisture: dict[str, int | None] = {}
    for field, value in (
        ("soil-moisture-before", args.soil_moisture_before),
        ("soil-moisture-after", args.soil_moisture_after),
    ):
        moisture[field] = (
            None
            if value is None
            else parse_scaled(value, field, 10, minimum=0, maximum=1000)
        )
    crew_x10 = (
        0
        if args.crew_hours is None
        else parse_scaled(args.crew_hours, "crew-hours", 10, minimum=0)
    )
    cost = 0 if args.cost is None else parse_money(args.cost, "cost")
    if cost < 0:
        raise ValidationError("cost cannot be negative")
    with store.write(args.actor):
        duplicate = store.one(
            "SELECT code FROM vineyard_work WHERE block_id = ?"
            " AND kind = ? AND on_date = ? AND status = 'recorded'"
            " AND COALESCE(row_start, -1) = COALESCE(?, -1)"
            " AND COALESCE(row_end, -1) = COALESCE(?, -1) LIMIT 1",
            (block["id"], kind, on_date.isoformat(), row_start, row_end),
        )
        if duplicate is not None:
            raise ConflictError(
                f"{kind} on {block['code']} rows {row_start}-{row_end}"
                f" on {on_date} is already recorded as"
                f" {duplicate['code']}"
            )
        try:
            cur = store.conn.execute(
                "INSERT INTO vineyard_work (code, block_id, planting_id,"
                " kind, on_date, row_start, row_end, water_ml, method,"
                " soil_moisture_before_x10, soil_moisture_after_x10,"
                " crew_hours_x10, cost_cents, notes, created_at)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    code,
                    block["id"],
                    None if planting is None else planting["id"],
                    kind,
                    on_date.isoformat(),
                    row_start,
                    row_end,
                    water_ml,
                    method,
                    moisture["soil-moisture-before"],
                    moisture["soil-moisture-after"],
                    crew_x10,
                    cost,
                    optional_text(args.notes),
                    now_iso(),
                ),
            )
        except sqlite3.IntegrityError as exc:
            raise conflict_or_validation(
                exc, f"field work record {code} already exists"
            ) from exc
        store.audit(
            args.actor,
            "work.add",
            "vineyard_work",
            int(cur.lastrowid or 0),
            {
                "code": code,
                "block": block["code"],
                "kind": kind,
                "on": on_date.isoformat(),
            },
        )
    return {"work": work_view(store, get_work(store, code))}


def void_work(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    work = get_work(store, args.code)
    if work["status"] == "void":
        raise TransitionError(f"work record {work['code']} is already void")
    reason = require_text(args.reason, "reason")
    with store.write(args.actor):
        store.conn.execute(
            "UPDATE vineyard_work SET status = 'void', void_reason = ?" " WHERE id = ?",
            (reason, work["id"]),
        )
        store.audit(
            args.actor,
            "work.void",
            "vineyard_work",
            int(work["id"]),
            {"code": work["code"], "reason": reason},
        )
    return {"work": work_view(store, get_work(store, args.code))}


def list_work(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    sql = (
        "SELECT w.*, b.code AS block_code, b.area_m2 AS block_area_m2,"
        " v.name AS variety_name FROM vineyard_work w"
        " JOIN blocks b ON b.id = w.block_id"
        " LEFT JOIN plantings p ON p.id = w.planting_id"
        " LEFT JOIN varieties v ON v.id = p.variety_id WHERE 1 = 1"
    )
    params: list[Any] = []
    if args.block:
        sql += " AND w.block_id = ?"
        params.append(get_block(store, args.block)["id"])
    if args.kind:
        sql += " AND w.kind = ?"
        params.append(require_choice(args.kind, "kind", KINDS))
    if args.season:
        sql += " AND substr(w.on_date, 1, 4) = ?"
        params.append(str(args.season))
    if not args.include_void:
        sql += " AND w.status = 'recorded'"
    rows = store.all(sql + " ORDER BY w.on_date DESC, w.id DESC", tuple(params))
    return {"work": [work_view(store, row) for row in rows]}


def show_work(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    return {"work": work_view(store, get_work(store, args.code))}


def summary(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    season = None if args.season is None else str(args.season)
    block_id = None
    if args.block:
        block_id = int(get_block(store, args.block)["id"])
    kind_rows = store.all(
        "SELECT kind, COUNT(*) AS passes,"
        " SUM(crew_hours_x10) AS crew_x10, SUM(cost_cents) AS cost,"
        " SUM(water_ml) AS water_ml FROM vineyard_work"
        " WHERE status = 'recorded'"
        " AND (? IS NULL OR substr(on_date, 1, 4) = ?)"
        " AND (? IS NULL OR block_id = ?)"
        " GROUP BY kind ORDER BY kind",
        (season, season, block_id, block_id),
    )
    block_rows = store.all(
        "SELECT b.code AS block_code, COUNT(*) AS passes,"
        " SUM(w.crew_hours_x10) AS crew_x10,"
        " SUM(w.cost_cents) AS cost,"
        " SUM(CASE WHEN w.kind = 'irrigation' THEN w.water_ml ELSE 0 END)"
        "   AS water_ml,"
        " MAX(CASE WHEN w.kind = 'irrigation' THEN w.on_date END)"
        "   AS last_irrigation"
        " FROM vineyard_work w JOIN blocks b ON b.id = w.block_id"
        " WHERE w.status = 'recorded'"
        " AND (? IS NULL OR substr(w.on_date, 1, 4) = ?)"
        " AND (? IS NULL OR w.block_id = ?)"
        " GROUP BY b.code ORDER BY b.code",
        (season, season, block_id, block_id),
    )
    as_of = parse_date(args.as_of, "as-of") if args.as_of else None
    blocks = []
    for row in block_rows:
        last = row["last_irrigation"]
        days_since = None
        if as_of is not None and last:
            days_since = (as_of - parse_date(str(last))).days
        blocks.append(
            {
                "block_code": row["block_code"],
                "passes": int(row["passes"]),
                "crew_hours": format_scaled(int(row["crew_x10"] or 0), 10),
                "cost": format_money(int(row["cost"] or 0)),
                "irrigation_litres": litres(int(row["water_ml"] or 0)),
                "last_irrigation_on": last,
                "days_since_irrigation": days_since,
            }
        )
    return {
        "season": args.season,
        "by_kind": [
            {
                "kind": row["kind"],
                "passes": int(row["passes"]),
                "crew_hours": format_scaled(int(row["crew_x10"] or 0), 10),
                "cost": format_money(int(row["cost"] or 0)),
                "water_litres": litres(int(row["water_ml"] or 0)),
            }
            for row in kind_rows
        ],
        "by_block": blocks,
        "total_cost": format_money(sum(int(row["cost"] or 0) for row in kind_rows)),
        "total_crew_hours": format_scaled(
            sum(int(row["crew_x10"] or 0) for row in kind_rows), 10
        ),
    }


def register(sub: argparse._SubParsersAction[Any]) -> None:
    work = sub.add_parser(
        "work", help="vineyard field work and irrigation"
    ).add_subparsers(dest="work_command", required=True)
    p = work.add_parser("add", help="record a field-work pass")
    p.add_argument("code")
    p.add_argument("--block", required=True)
    p.add_argument("--planting", type=int)
    p.add_argument("--kind", choices=KINDS, required=True)
    p.add_argument("--on", required=True, help="YYYY-MM-DD")
    p.add_argument("--row-start", type=int)
    p.add_argument("--row-end", type=int)
    p.add_argument("--water-l", help="irrigation volume in litres")
    p.add_argument("--method", choices=METHODS)
    p.add_argument("--soil-moisture-before", help="percent")
    p.add_argument("--soil-moisture-after", help="percent")
    p.add_argument("--crew-hours")
    p.add_argument("--cost", help="USD")
    p.add_argument("--notes")
    p.set_defaults(handler=add_work)
    p = work.add_parser("void", help="void a mistaken record")
    p.add_argument("code")
    p.add_argument("--reason", required=True)
    p.set_defaults(handler=void_work)
    p = work.add_parser("list", help="list field work")
    p.add_argument("--block")
    p.add_argument("--kind", choices=KINDS)
    p.add_argument("--season", type=int)
    p.add_argument("--include-void", action="store_true")
    p.set_defaults(handler=list_work)
    p = work.add_parser("show", help="show one record")
    p.add_argument("code")
    p.set_defaults(handler=show_work)
    p = work.add_parser("summary", help="passes, hours, cost, water")
    p.add_argument("--block")
    p.add_argument("--season", type=int)
    p.add_argument("--as-of", help="for days-since-irrigation")
    p.set_defaults(handler=summary)
