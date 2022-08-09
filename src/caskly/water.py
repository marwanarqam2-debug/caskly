"""Water sources, seasonal allocations and metered use.

Water is the estate's hardest licence: a bore, dam, river offtake,
mains supply or recycled line each carries a seasonal allocation in
kilolitres, sometimes topped up by carryover banked from the season
before, and every draw against it is recorded. A use belongs to the
season of its calendar year, must sit inside that season's
allocation (allocated plus carryover) unless the operator explicitly
allows going over, and may carry the cumulative meter reading at the
time -- readings never run backwards, and a meter delta that does
not match the recorded quantity is flagged rather than hidden,
because that gap is where leaks and unrecorded draws live.

Sources move active <-> restricted -> retired, and retired is
terminal: no new allocations, no new use, no way back. A restricted
source is under a drought or licence restriction, so non-essential
amenity use (lawns, ornamental plantings) is refused outright while
irrigation, frost protection and cellar work continue. The report
shows, per source and season, what was allocated, what has been
used, what remains, and warns before the allocation runs out --
at 90% used, over the line, or while restricted.
"""

from __future__ import annotations

import argparse
import sqlite3
from datetime import date
from typing import Any

from caskly.common import get_block
from caskly.errors import (
    ConflictError,
    InsufficientError,
    NotFoundError,
    TransitionError,
    ValidationError,
)
from caskly.store import Store, row_dict
from caskly.values import (
    now_iso,
    optional_text,
    parse_date,
    percent,
    require_code,
    require_int,
    require_text,
)

KINDS = ("bore", "dam", "river", "mains", "recycled")
STATUSES = ("active", "restricted", "retired")
PURPOSES = ("irrigation", "frost_protection", "cellar", "amenity", "other")
SEASON_MIN = 2000
SEASON_MAX = 2100
NEAR_LIMIT_PCT = 90.0
METER_TOLERANCE_PCT = 10.0


def _require_season(value: int) -> int:
    return require_int(value, "season", minimum=SEASON_MIN, maximum=SEASON_MAX)


def _get_source(store: Store, ref: str) -> sqlite3.Row:
    row = store.one(
        "SELECT * FROM water_sources" " WHERE code = ? COLLATE NOCASE OR id = ?",
        (ref, int(ref) if ref.isdigit() else -1),
    )
    if row is None:
        raise NotFoundError(f"no water source {ref!r}")
    return row


def _allocation(store: Store, source_id: int, season: int) -> sqlite3.Row | None:
    return store.one(
        "SELECT * FROM water_allocations" " WHERE source_id = ? AND season_year = ?",
        (source_id, season),
    )


def _used_kl(store: Store, source_id: int, season: int) -> int:
    total = store.scalar(
        "SELECT COALESCE(SUM(quantity_kl), 0) FROM water_uses"
        " WHERE source_id = ? AND CAST(substr(used_on, 1, 4) AS INTEGER) = ?",
        (source_id, season),
    )
    return int(total or 0)


def _last_meter(store: Store, source_id: int) -> int | None:
    row = store.one(
        "SELECT meter_kl FROM water_uses"
        " WHERE source_id = ? AND meter_kl IS NOT NULL"
        " ORDER BY used_on DESC, id DESC LIMIT 1",
        (source_id,),
    )
    return None if row is None else int(row["meter_kl"])


def _by_purpose(store: Store, source_id: int, season: int) -> dict[str, int]:
    rows = store.all(
        "SELECT purpose, SUM(quantity_kl) AS total_kl FROM water_uses"
        " WHERE source_id = ? AND CAST(substr(used_on, 1, 4) AS INTEGER) = ?"
        " GROUP BY purpose",
        (source_id, season),
    )
    totals = {purpose: 0 for purpose in PURPOSES}
    for row in rows:
        totals[str(row["purpose"])] = int(row["total_kl"])
    return totals


def _season_summary(store: Store, source: sqlite3.Row, season: int) -> dict[str, Any]:
    """Allocation versus use for one source in one season."""
    alloc = _allocation(store, int(source["id"]), season)
    used = _used_kl(store, int(source["id"]), season)
    allocated = int(alloc["allocated_kl"]) if alloc is not None else 0
    carryover = int(alloc["carryover_kl"]) if alloc is not None else 0
    total = allocated + carryover
    remaining = total - used
    pct_used = percent(used, total)
    warnings: list[str] = []
    if alloc is None:
        warnings.append(f"no allocation for season {season}")
    elif remaining < 0:
        warnings.append(
            f"over allocation by {-remaining} kL" f" ({used} kL used of {total} kL)"
        )
    elif pct_used >= NEAR_LIMIT_PCT:
        warnings.append(
            f"{pct_used}% of the season {season} allocation used;"
            f" {remaining} kL remains"
        )
    if source["status"] == "restricted":
        warnings.append("source is restricted; amenity use is refused")
    return {
        "season_year": season,
        "allocation_id": int(alloc["id"]) if alloc is not None else None,
        "allocated_kl": allocated,
        "carryover_kl": carryover,
        "total_kl": total,
        "used_kl": used,
        "remaining_kl": remaining,
        "pct_used": pct_used,
        "over_allocated": remaining < 0,
        "by_purpose_kl": _by_purpose(store, int(source["id"]), season),
        "warnings": warnings,
    }


def _latest_season(store: Store, source_id: int) -> int | None:
    value = store.scalar(
        "SELECT MAX(season_year) FROM water_allocations WHERE source_id = ?",
        (source_id,),
    )
    return None if value is None else int(value)


def _source_view(
    store: Store, source: sqlite3.Row, season: int | None = None
) -> dict[str, Any]:
    view = row_dict(source) or {}
    source_id = int(source["id"])
    allocations = store.all(
        "SELECT * FROM water_allocations WHERE source_id = ?" " ORDER BY season_year",
        (source_id,),
    )
    view["allocations"] = [
        _season_summary(store, source, int(a["season_year"])) for a in allocations
    ]
    shown = season
    if shown is None:
        shown = _latest_season(store, source_id)
    if shown is None:
        shown = date.today().year
    summary = _season_summary(store, source, shown)
    view["season"] = summary
    view["remaining_kl"] = summary["remaining_kl"]
    view["pct_used"] = summary["pct_used"]
    view["total_used_kl"] = int(
        store.scalar(
            "SELECT COALESCE(SUM(quantity_kl), 0) FROM water_uses"
            " WHERE source_id = ?",
            (source_id,),
        )
        or 0
    )
    view["use_count"] = int(
        store.scalar(
            "SELECT COUNT(*) FROM water_uses WHERE source_id = ?",
            (source_id,),
        )
        or 0
    )
    view["last_meter_kl"] = _last_meter(store, source_id)
    view["warnings"] = summary["warnings"]
    return view


def _use_view(
    store: Store, row: sqlite3.Row, cumulative_kl: int | None = None
) -> dict[str, Any]:
    view = row_dict(row) or {}
    season = int(str(row["used_on"])[:4])
    view["season_year"] = season
    if cumulative_kl is None:
        cumulative_kl = int(
            store.scalar(
                "SELECT COALESCE(SUM(quantity_kl), 0) FROM water_uses"
                " WHERE source_id = ?"
                " AND CAST(substr(used_on, 1, 4) AS INTEGER) = ?"
                " AND (used_on < ? OR (used_on = ? AND id <= ?))",
                (
                    row["source_id"],
                    season,
                    row["used_on"],
                    row["used_on"],
                    row["id"],
                ),
            )
            or 0
        )
    view["cumulative_kl"] = cumulative_kl
    return view


def _get_use(store: Store, use_id: int) -> sqlite3.Row:
    row = store.one(
        "SELECT u.*, s.code AS source_code, b.code AS block_code"
        " FROM water_uses u"
        " JOIN water_sources s ON s.id = u.source_id"
        " LEFT JOIN blocks b ON b.id = u.block_id WHERE u.id = ?",
        (use_id,),
    )
    if row is None:
        raise NotFoundError(f"no water use {use_id}")
    return row


def add_source(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    code = require_code(args.code)
    if args.kind not in KINDS:
        raise ValidationError(f"kind must be one of {KINDS}")
    name = require_text(args.name, "name", max_len=200)
    licence_no = optional_text(args.licence_no, max_len=100)
    with store.write(args.actor):
        if (
            store.one(
                "SELECT id FROM water_sources WHERE code = ? COLLATE NOCASE",
                (code,),
            )
            is not None
        ):
            raise ConflictError(f"water source {code!r} already exists")
        cur = store.conn.execute(
            "INSERT INTO water_sources (code, name, kind, licence_no,"
            " notes, created_at) VALUES (?, ?, ?, ?, ?, ?)",
            (
                code,
                name,
                args.kind,
                licence_no,
                optional_text(args.notes),
                now_iso(),
            ),
        )
        source_id = int(cur.lastrowid or 0)
        store.audit(
            args.actor,
            "water.source.add",
            "water_sources",
            source_id,
            {"code": code, "kind": args.kind},
        )
    return {"source": _source_view(store, _get_source(store, code))}


def list_sources(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    sql = "SELECT * FROM water_sources WHERE 1 = 1"
    params: list[Any] = []
    if args.status:
        if args.status not in STATUSES:
            raise ValidationError(f"status must be one of {STATUSES}")
        sql += " AND status = ?"
        params.append(args.status)
    if args.kind:
        if args.kind not in KINDS:
            raise ValidationError(f"kind must be one of {KINDS}")
        sql += " AND kind = ?"
        params.append(args.kind)
    rows = store.all(sql + " ORDER BY code", tuple(params))
    return {"sources": [_source_view(store, r) for r in rows]}


def show_source(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    season = _require_season(args.season) if args.season else None
    return {"source": _source_view(store, _get_source(store, args.code), season)}


def set_source_status(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    source = _get_source(store, args.code)
    target = args.to
    if target not in STATUSES:
        raise ValidationError(f"status must be one of {STATUSES}")
    allowed = {
        "active": ("restricted",),
        "restricted": ("active",),
        "retired": ("active", "restricted"),
    }[target]
    if source["status"] == "retired":
        raise TransitionError(
            f"water source {source['code']} is retired; retirement is"
            " terminal and it cannot become "
            f"{target}"
        )
    if source["status"] not in allowed:
        raise TransitionError(
            f"water source {source['code']} is {source['status']};"
            f" it cannot become {target}"
        )
    reason = optional_text(getattr(args, "reason", None), max_len=500)
    if target in ("restricted", "retired") and not reason:
        raise ValidationError(f"--reason is required to mark {target}")
    with store.write(args.actor):
        store.conn.execute(
            "UPDATE water_sources SET status = ? WHERE id = ?",
            (target, source["id"]),
        )
        store.audit(
            args.actor,
            f"water.source.{target}",
            "water_sources",
            int(source["id"]),
            {"from": source["status"], "reason": reason} if reason else {},
        )
    return {"source": _source_view(store, _get_source(store, args.code))}


def allocate(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    source = _get_source(store, args.code)
    if source["status"] == "retired":
        raise TransitionError(
            f"water source {source['code']} is retired;" " no new allocations"
        )
    season = _require_season(args.season)
    allocated = require_int(args.kl, "kl", minimum=1)
    carryover = require_int(args.carryover_kl or 0, "carryover-kl", minimum=0)
    with store.write(args.actor):
        if _allocation(store, int(source["id"]), season) is not None:
            raise ConflictError(
                f"water source {source['code']} already has an allocation"
                f" for season {season}"
            )
        cur = store.conn.execute(
            "INSERT INTO water_allocations (source_id, season_year,"
            " allocated_kl, carryover_kl, notes, created_at)"
            " VALUES (?, ?, ?, ?, ?, ?)",
            (
                source["id"],
                season,
                allocated,
                carryover,
                optional_text(args.notes),
                now_iso(),
            ),
        )
        allocation_id = int(cur.lastrowid or 0)
        store.audit(
            args.actor,
            "water.allocate",
            "water_allocations",
            allocation_id,
            {
                "source": source["code"],
                "season_year": season,
                "allocated_kl": allocated,
                "carryover_kl": carryover,
            },
        )
    summary = _season_summary(store, _get_source(store, args.code), season)
    summary["id"] = allocation_id
    summary["source_code"] = source["code"]
    return {"allocation": summary}


def record_use(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    source = _get_source(store, args.code)
    if source["status"] == "retired":
        raise TransitionError(f"water source {source['code']} is retired; no new use")
    if args.purpose not in PURPOSES:
        raise ValidationError(f"purpose must be one of {PURPOSES}")
    quantity = require_int(args.kl, "kl", minimum=1)
    used_on = parse_date(args.on, "on") if args.on else date.today()
    season = _require_season(used_on.year)
    meter = (
        require_int(args.meter_kl, "meter-kl", minimum=0)
        if args.meter_kl is not None
        else None
    )
    block = get_block(store, args.block) if args.block else None
    if source["status"] == "restricted" and args.purpose == "amenity":
        raise ConflictError(
            f"water source {source['code']} is restricted;"
            " amenity use is refused while restrictions apply"
        )
    warnings: list[str] = []
    meter_delta: int | None = None
    with store.write(args.actor):
        fresh = _get_source(store, args.code)
        if fresh["status"] == "retired":
            raise TransitionError(
                f"water source {fresh['code']} is retired; no new use"
            )
        alloc = _allocation(store, int(source["id"]), season)
        if alloc is None:
            raise ConflictError(
                f"water source {source['code']} has no allocation for"
                f" season {season}; allocate before recording use"
            )
        total = int(alloc["allocated_kl"]) + int(alloc["carryover_kl"])
        used_before = _used_kl(store, int(source["id"]), season)
        if used_before + quantity > total and not args.allow_over:
            raise InsufficientError(
                f"water source {source['code']} has"
                f" {total - used_before} kL left of its season {season}"
                f" allocation ({used_before} kL used of {total} kL);"
                f" {quantity} kL does not fit -- pass --allow-over to"
                " record it anyway"
            )
        if meter is not None:
            last = _last_meter(store, int(source["id"]))
            if last is not None:
                if meter < last:
                    raise ValidationError(
                        f"meter reading {meter} kL is below the last"
                        f" recorded reading {last} kL for"
                        f" {source['code']}; meter readings do not"
                        " run backwards"
                    )
                meter_delta = meter - last
                drift = abs(meter_delta - quantity)
                if drift * 100 > quantity * METER_TOLERANCE_PCT:
                    warnings.append(
                        f"meter moved {meter_delta} kL but"
                        f" {quantity} kL was recorded"
                        f" ({percent(drift, quantity)}% apart);"
                        " check for leaks or unrecorded use"
                    )
        cur = store.conn.execute(
            "INSERT INTO water_uses (source_id, block_id, used_on,"
            " quantity_kl, purpose, meter_kl, notes, created_at)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (
                source["id"],
                int(block["id"]) if block is not None else None,
                used_on.isoformat(),
                quantity,
                args.purpose,
                meter,
                optional_text(args.notes),
                now_iso(),
            ),
        )
        use_id = int(cur.lastrowid or 0)
        store.audit(
            args.actor,
            "water.use",
            "water_uses",
            use_id,
            {
                "source": source["code"],
                "quantity_kl": quantity,
                "purpose": args.purpose,
                "season_year": season,
                "allow_over": bool(args.allow_over),
            },
        )
    view = _use_view(store, _get_use(store, use_id))
    summary = _season_summary(store, _get_source(store, args.code), season)
    view["meter_delta_kl"] = meter_delta
    view["remaining_kl"] = summary["remaining_kl"]
    view["pct_used"] = summary["pct_used"]
    view["over_allocation"] = summary["remaining_kl"] < 0
    if view["over_allocation"]:
        warnings.append(
            f"season {season} is now over allocation by"
            f" {-int(summary['remaining_kl'])} kL"
        )
    elif float(summary["pct_used"]) >= NEAR_LIMIT_PCT:
        warnings.append(
            f"{summary['pct_used']}% of the season {season} allocation"
            f" used; {summary['remaining_kl']} kL remains"
        )
    if source["status"] == "restricted":
        warnings.append("source is restricted")
    view["warnings"] = warnings
    return {"use": view}


def list_uses(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    source = _get_source(store, args.code)
    season = _require_season(args.season) if args.season else None
    sql = (
        "SELECT u.*, s.code AS source_code, b.code AS block_code"
        " FROM water_uses u"
        " JOIN water_sources s ON s.id = u.source_id"
        " LEFT JOIN blocks b ON b.id = u.block_id"
        " WHERE u.source_id = ?"
    )
    params: list[Any] = [source["id"]]
    if season is not None:
        sql += " AND CAST(substr(u.used_on, 1, 4) AS INTEGER) = ?"
        params.append(season)
    rows = store.all(sql + " ORDER BY u.used_on, u.id", tuple(params))
    uses: list[dict[str, Any]] = []
    running: dict[int, int] = {}
    for row in rows:
        row_season = int(str(row["used_on"])[:4])
        running[row_season] = running.get(row_season, 0) + int(row["quantity_kl"])
        uses.append(_use_view(store, row, running[row_season]))
    return {
        "source_code": source["code"],
        "season_year": season,
        "uses": uses,
        "total_kl": sum(int(u["quantity_kl"]) for u in uses),
        "by_purpose_kl": {
            purpose: sum(int(u["quantity_kl"]) for u in uses if u["purpose"] == purpose)
            for purpose in PURPOSES
        },
    }


def report(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    season = _require_season(args.season) if args.season else date.today().year
    sources = store.all("SELECT * FROM water_sources ORDER BY code")
    entries: list[dict[str, Any]] = []
    for source in sources:
        summary = _season_summary(store, source, season)
        entries.append(
            {
                "code": source["code"],
                "name": source["name"],
                "kind": source["kind"],
                "status": source["status"],
                "licence_no": source["licence_no"],
                "season_year": season,
                "allocated_kl": summary["allocated_kl"],
                "carryover_kl": summary["carryover_kl"],
                "total_kl": summary["total_kl"],
                "used_kl": summary["used_kl"],
                "remaining_kl": summary["remaining_kl"],
                "pct_used": summary["pct_used"],
                "over_allocated": summary["over_allocated"],
                "by_purpose_kl": summary["by_purpose_kl"],
                "last_meter_kl": _last_meter(store, int(source["id"])),
                "warnings": summary["warnings"],
            }
        )
    total_allocated = sum(int(e["allocated_kl"]) for e in entries)
    total_carryover = sum(int(e["carryover_kl"]) for e in entries)
    total_used = sum(int(e["used_kl"]) for e in entries)
    total = total_allocated + total_carryover
    return {
        "season_year": season,
        "sources": entries,
        "totals": {
            "allocated_kl": total_allocated,
            "carryover_kl": total_carryover,
            "total_kl": total,
            "used_kl": total_used,
            "remaining_kl": total - total_used,
            "pct_used": percent(total_used, total),
        },
        "over_allocated": [e["code"] for e in entries if e["over_allocated"]],
        "near_limit": [
            e["code"]
            for e in entries
            if not e["over_allocated"]
            and float(e["pct_used"]) >= NEAR_LIMIT_PCT
            and int(e["total_kl"]) > 0
        ],
        "restricted": [e["code"] for e in entries if e["status"] == "restricted"],
        "without_allocation": [
            e["code"]
            for e in entries
            if int(e["total_kl"]) == 0 and e["status"] != "retired"
        ],
    }


def register(sub: argparse._SubParsersAction[Any]) -> None:
    water = sub.add_parser(
        "water", help="water sources, allocations and metered use"
    ).add_subparsers(dest="water_command", required=True)
    p = water.add_parser("source-add", help="register a water source")
    p.add_argument("code")
    p.add_argument("--name", required=True)
    p.add_argument("--kind", required=True, choices=KINDS)
    p.add_argument("--licence-no")
    p.add_argument("--notes")
    p.set_defaults(handler=add_source)
    p = water.add_parser("source-list", help="list water sources")
    p.add_argument("--status", choices=STATUSES)
    p.add_argument("--kind", choices=KINDS)
    p.set_defaults(handler=list_sources)
    p = water.add_parser("source-show", help="show a source and its allocation summary")
    p.add_argument("code")
    p.add_argument("--season", type=int, help="season year (default latest)")
    p.set_defaults(handler=show_source)
    p = water.add_parser(
        "source-status", help="restrict, reactivate or retire a source"
    )
    p.add_argument("code")
    p.add_argument("--to", required=True, choices=STATUSES)
    p.add_argument("--reason", help="required for restricted/retired")
    p.set_defaults(handler=set_source_status)
    p = water.add_parser("allocate", help="set a source's allocation for a season")
    p.add_argument("code")
    p.add_argument("--season", type=int, required=True)
    p.add_argument("--kl", type=int, required=True, help="allocated kilolitres")
    p.add_argument("--carryover-kl", type=int, default=0)
    p.add_argument("--notes")
    p.set_defaults(handler=allocate)
    p = water.add_parser("use", help="record metered use against a source")
    p.add_argument("code")
    p.add_argument("--kl", type=int, required=True, help="kilolitres used")
    p.add_argument("--on", help="date used (default today)")
    p.add_argument("--purpose", default="irrigation", choices=PURPOSES)
    p.add_argument("--block", help="block the water went to")
    p.add_argument("--meter-kl", type=int, help="cumulative meter reading")
    p.add_argument(
        "--allow-over",
        action="store_true",
        help="record use beyond the season allocation",
    )
    p.add_argument("--notes")
    p.set_defaults(handler=record_use)
    p = water.add_parser("uses", help="list use entries with running totals")
    p.add_argument("code")
    p.add_argument("--season", type=int)
    p.set_defaults(handler=list_uses)
    p = water.add_parser("report", help="allocation, use and warnings per source")
    p.add_argument("--season", type=int, help="season year (default current)")
    p.set_defaults(handler=report)
