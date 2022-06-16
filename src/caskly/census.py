"""Vine health censuses and replanting: counting what is actually alive.

A planting's vine count is what was put in the ground, not what is
still there. A census walks a row range and counts healthy, weak,
diseased, dead and missing vines against the number expected in
that range (the planting's density pro-rated by rows). From that
Caskly derives survival and productive percentages, compares with
the previous census of the same planting so decline is visible as a
trend rather than a surprise, and sizes the replanting job.

Replants are recorded against the gaps a census found: cumulative
replanting since the latest census cannot exceed its missing plus
dead count unless explicitly allowed, so the books cannot claim
more new vines than there were holes. A replant batch is planted,
then either established or failed; failed batches reopen their gaps.

The report flags plantings below a survival threshold, stale or
missing censuses, and the total vines still to replant.
"""

from __future__ import annotations

import argparse
import sqlite3
from datetime import date
from typing import Any

from caskly.common import get_block, get_planting
from caskly.errors import (
    ConflictError,
    NotFoundError,
    TransitionError,
    ValidationError,
)
from caskly.store import Store, row_dict
from caskly.values import (
    format_money,
    now_iso,
    optional_text,
    parse_date,
    parse_money,
    percent,
    require_int,
    require_text,
)

CENSUS_STATUSES = ("recorded", "void")
REPLANT_STATUSES = ("planted", "established", "failed")
STALE_DAYS = 365


def _expected_vines(planting: sqlite3.Row, rows_from: int, rows_to: int) -> int:
    total_rows = int(planting["row_end"]) - int(planting["row_start"]) + 1
    covered = rows_to - rows_from + 1
    return round(int(planting["vine_count"]) * covered / total_rows)


def _get_census(store: Store, census_id: int) -> sqlite3.Row:
    row = store.one(
        "SELECT c.*, p.block_id, b.code AS block_code,"
        " v.name AS variety_name FROM vine_censuses c"
        " JOIN plantings p ON p.id = c.planting_id"
        " JOIN blocks b ON b.id = p.block_id"
        " JOIN varieties v ON v.id = p.variety_id WHERE c.id = ?",
        (census_id,),
    )
    if row is None:
        raise NotFoundError(f"no vine census {census_id}")
    return row


def census_view(row: sqlite3.Row) -> dict[str, Any]:
    view = row_dict(row) or {}
    expected = int(row["vines_expected"])
    alive = int(row["healthy"]) + int(row["weak"]) + int(row["diseased"])
    counted = alive + int(row["dead"]) + int(row["missing"])
    view["alive"] = alive
    view["counted"] = counted
    view["uncounted"] = expected - counted
    view["gaps"] = int(row["dead"]) + int(row["missing"])
    view["survival_pct"] = percent(alive, expected)
    view["productive_pct"] = percent(int(row["healthy"]), expected)
    warnings: list[str] = []
    if counted < expected:
        warnings.append(
            f"{expected - counted} of {expected} expected vines were not"
            " accounted for in the count"
        )
    if int(row["diseased"]) and percent(int(row["diseased"]), expected) >= 5:
        warnings.append(
            f"diseased vines are {percent(int(row['diseased']), expected)}%"
            " of the planting; investigate before replanting into it"
        )
    view["warnings"] = warnings
    return view


def _latest_census(
    store: Store, planting_id: int, before: str | None = None
) -> sqlite3.Row | None:
    sql = (
        "SELECT c.*, p.block_id, b.code AS block_code,"
        " v.name AS variety_name FROM vine_censuses c"
        " JOIN plantings p ON p.id = c.planting_id"
        " JOIN blocks b ON b.id = p.block_id"
        " JOIN varieties v ON v.id = p.variety_id"
        " WHERE c.planting_id = ? AND c.status = 'recorded'"
    )
    params: list[Any] = [planting_id]
    if before:
        sql += " AND c.counted_on < ?"
        params.append(before)
    return store.one(
        sql + " ORDER BY c.counted_on DESC, c.id DESC LIMIT 1", tuple(params)
    )


def add_census(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    planting = get_planting(store, args.planting)
    if planting["status"] == "removed":
        raise TransitionError(
            f"planting {planting['id']} in block {planting['block_code']}"
            " is removed; there is nothing to count"
        )
    counted_on = parse_date(args.on, "on")
    if counted_on < parse_date(str(planting["planted_on"])):
        raise ValidationError(
            f"census date {counted_on} is before the planting date"
            f" {planting['planted_on']}"
        )
    rows_from = (
        args.rows_from if args.rows_from is not None else int(planting["row_start"])
    )
    rows_to = args.rows_to if args.rows_to is not None else int(planting["row_end"])
    if rows_from > rows_to:
        raise ValidationError("rows-from must not exceed rows-to")
    if rows_from < int(planting["row_start"]) or rows_to > int(planting["row_end"]):
        raise ValidationError(
            f"rows {rows_from}-{rows_to} are outside planting"
            f" {planting['id']}'s rows {planting['row_start']}-"
            f"{planting['row_end']}"
        )
    counts = {
        name: require_int(getattr(args, name), name, minimum=0)
        for name in ("healthy", "weak", "diseased", "dead", "missing")
    }
    expected = _expected_vines(planting, rows_from, rows_to)
    counted = sum(counts.values())
    if counted > expected:
        raise ValidationError(
            f"counted {counted} vines in rows {rows_from}-{rows_to} but"
            f" only {expected} are expected there; recount or widen the"
            " row range"
        )
    if counted == 0:
        raise ValidationError("a census counting no vines records nothing")
    with store.write(args.actor):
        duplicate = store.one(
            "SELECT id FROM vine_censuses WHERE planting_id = ?"
            " AND counted_on = ? AND status = 'recorded'",
            (planting["id"], counted_on.isoformat()),
        )
        if duplicate is not None:
            raise ConflictError(
                f"planting {planting['id']} already has census"
                f" {duplicate['id']} on {counted_on}; void it first if it"
                " was wrong"
            )
        cur = store.conn.execute(
            "INSERT INTO vine_censuses (planting_id, counted_on, rows_from,"
            " rows_to, vines_expected, healthy, weak, diseased, dead,"
            " missing, counted_by, notes, created_at)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                planting["id"],
                counted_on.isoformat(),
                rows_from,
                rows_to,
                expected,
                counts["healthy"],
                counts["weak"],
                counts["diseased"],
                counts["dead"],
                counts["missing"],
                optional_text(args.counted_by, max_len=200),
                optional_text(args.notes),
                now_iso(),
            ),
        )
        census_id = int(cur.lastrowid or 0)
        store.audit(
            args.actor,
            "census.add",
            "vine_censuses",
            census_id,
            {
                "planting": int(planting["id"]),
                "block": planting["block_code"],
                "survival_pct": percent(
                    counts["healthy"] + counts["weak"] + counts["diseased"],
                    expected,
                ),
            },
        )
    view = census_view(_get_census(store, census_id))
    previous = _latest_census(store, int(planting["id"]), before=counted_on.isoformat())
    if previous is not None:
        prev_view = census_view(previous)
        view["previous"] = {
            "census_id": int(previous["id"]),
            "counted_on": previous["counted_on"],
            "survival_pct": prev_view["survival_pct"],
            "survival_delta_pct": round(
                float(view["survival_pct"]) - float(prev_view["survival_pct"]), 1
            ),
            "gaps_delta": int(view["gaps"]) - int(prev_view["gaps"]),
        }
    return {"census": view}


def void_census(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    census = _get_census(store, args.census_id)
    if census["status"] == "void":
        raise TransitionError(f"census {census['id']} is already void")
    reason = require_text(args.reason, "reason", max_len=500)
    with store.write(args.actor):
        store.conn.execute(
            "UPDATE vine_censuses SET status = 'void', void_reason = ?" " WHERE id = ?",
            (reason, census["id"]),
        )
        store.audit(
            args.actor,
            "census.void",
            "vine_censuses",
            int(census["id"]),
            {"reason": reason},
        )
    return {"census": census_view(_get_census(store, args.census_id))}


def list_censuses(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    sql = (
        "SELECT c.*, p.block_id, b.code AS block_code,"
        " v.name AS variety_name FROM vine_censuses c"
        " JOIN plantings p ON p.id = c.planting_id"
        " JOIN blocks b ON b.id = p.block_id"
        " JOIN varieties v ON v.id = p.variety_id WHERE 1 = 1"
    )
    params: list[Any] = []
    if args.planting:
        sql += " AND c.planting_id = ?"
        params.append(get_planting(store, args.planting)["id"])
    if args.block:
        sql += " AND p.block_id = ?"
        params.append(get_block(store, args.block)["id"])
    if not args.include_void:
        sql += " AND c.status = 'recorded'"
    rows = store.all(sql + " ORDER BY c.counted_on DESC, c.id DESC", tuple(params))
    return {"censuses": [census_view(row) for row in rows]}


def _replanted_since_census(
    store: Store, planting_id: int, census: sqlite3.Row | None
) -> int:
    sql = (
        "SELECT COALESCE(SUM(vines), 0) FROM replant_records"
        " WHERE planting_id = ? AND status != 'failed'"
    )
    params: list[Any] = [planting_id]
    if census is not None:
        sql += " AND planted_on >= ?"
        params.append(census["counted_on"])
    return int(store.scalar(sql, tuple(params)) or 0)


def add_replant(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    planting = get_planting(store, args.planting)
    if planting["status"] == "removed":
        raise TransitionError(
            f"planting {planting['id']} is removed; replanting it is a new"
            " planting, not a replant"
        )
    planted_on = parse_date(args.on, "on")
    vines = require_int(args.vines, "vines", minimum=1)
    cost = parse_money(args.cost, "cost") if args.cost else 0
    if cost < 0:
        raise ValidationError("cost cannot be negative")
    census = _latest_census(store, int(planting["id"]))
    gaps = None
    if census is not None:
        gaps = int(census["dead"]) + int(census["missing"])
        already = _replanted_since_census(store, int(planting["id"]), census)
        if already + vines > gaps and not args.allow_over:
            raise ConflictError(
                f"latest census ({census['counted_on']}) found {gaps} gaps"
                f" and {already} vines have been replanted since;"
                f" planting {vines} more exceeds the holes there are"
                " (pass --allow-over for infill beyond the census)"
            )
    with store.write(args.actor):
        cur = store.conn.execute(
            "INSERT INTO replant_records (planting_id, census_id,"
            " planted_on, vines, rootstock, cost_cents, notes, created_at)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (
                planting["id"],
                int(census["id"]) if census is not None else None,
                planted_on.isoformat(),
                vines,
                optional_text(args.rootstock, max_len=100),
                cost,
                optional_text(args.notes),
                now_iso(),
            ),
        )
        replant_id = int(cur.lastrowid or 0)
        store.audit(
            args.actor,
            "replant.add",
            "replant_records",
            replant_id,
            {"planting": int(planting["id"]), "vines": vines},
        )
    return {
        "replant": _replant_view(_get_replant(store, replant_id)),
        "gaps_at_latest_census": gaps,
    }


def _get_replant(store: Store, replant_id: int) -> sqlite3.Row:
    row = store.one(
        "SELECT r.*, b.code AS block_code, v.name AS variety_name"
        " FROM replant_records r"
        " JOIN plantings p ON p.id = r.planting_id"
        " JOIN blocks b ON b.id = p.block_id"
        " JOIN varieties v ON v.id = p.variety_id WHERE r.id = ?",
        (replant_id,),
    )
    if row is None:
        raise NotFoundError(f"no replant record {replant_id}")
    return row


def _replant_view(row: sqlite3.Row) -> dict[str, Any]:
    view = row_dict(row) or {}
    cost = int(view.pop("cost_cents"))
    view["cost"] = format_money(cost)
    view["cost_cents"] = cost
    view["cost_per_vine"] = (
        format_money(round(cost / int(row["vines"]))) if cost else None
    )
    return view


def set_replant_status(
    store: Store, args: argparse.Namespace, status: str
) -> dict[str, Any]:
    replant = _get_replant(store, args.replant_id)
    if replant["status"] != "planted":
        raise TransitionError(
            f"replant {replant['id']} is {replant['status']}; only a"
            " planted batch can be resolved"
        )
    with store.write(args.actor):
        store.conn.execute(
            "UPDATE replant_records SET status = ? WHERE id = ?",
            (status, replant["id"]),
        )
        store.audit(
            args.actor,
            f"replant.{status}",
            "replant_records",
            int(replant["id"]),
            {"vines": int(replant["vines"])},
        )
    return {"replant": _replant_view(_get_replant(store, args.replant_id))}


def list_replants(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    sql = (
        "SELECT r.*, b.code AS block_code, v.name AS variety_name"
        " FROM replant_records r"
        " JOIN plantings p ON p.id = r.planting_id"
        " JOIN blocks b ON b.id = p.block_id"
        " JOIN varieties v ON v.id = p.variety_id WHERE 1 = 1"
    )
    params: list[Any] = []
    if args.planting:
        sql += " AND r.planting_id = ?"
        params.append(get_planting(store, args.planting)["id"])
    if args.status:
        if args.status not in REPLANT_STATUSES:
            raise ValidationError(f"status must be one of {REPLANT_STATUSES}")
        sql += " AND r.status = ?"
        params.append(args.status)
    rows = store.all(sql + " ORDER BY r.planted_on DESC, r.id DESC", tuple(params))
    return {"replants": [_replant_view(row) for row in rows]}


def report(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    as_of = parse_date(args.as_of, "as-of") if args.as_of else date.today()
    threshold = require_int(
        args.survival_threshold, "survival-threshold", minimum=0, maximum=100
    )
    plantings = store.all(
        "SELECT p.*, b.code AS block_code, v.name AS variety_name"
        " FROM plantings p JOIN blocks b ON b.id = p.block_id"
        " JOIN varieties v ON v.id = p.variety_id"
        " WHERE p.status != 'removed' ORDER BY b.code, p.id"
    )
    entries: list[dict[str, Any]] = []
    below: list[int] = []
    never_counted: list[int] = []
    stale: list[int] = []
    total_to_replant = 0
    for planting in plantings:
        census = _latest_census(store, int(planting["id"]))
        entry: dict[str, Any] = {
            "planting_id": int(planting["id"]),
            "block_code": planting["block_code"],
            "variety_name": planting["variety_name"],
            "vine_count": int(planting["vine_count"]),
            "census_on": None,
            "survival_pct": None,
            "gaps": None,
            "replanted_since": 0,
            "still_to_replant": None,
        }
        if census is None:
            never_counted.append(int(planting["id"]))
        else:
            view = census_view(census)
            replanted = _replanted_since_census(store, int(planting["id"]), census)
            still = max(int(view["gaps"]) - replanted, 0)
            entry.update(
                census_on=census["counted_on"],
                survival_pct=view["survival_pct"],
                productive_pct=view["productive_pct"],
                gaps=view["gaps"],
                replanted_since=replanted,
                still_to_replant=still,
            )
            total_to_replant += still
            if float(view["survival_pct"]) < threshold:
                below.append(int(planting["id"]))
            age_days = (as_of - parse_date(str(census["counted_on"]))).days
            if age_days > STALE_DAYS:
                stale.append(int(planting["id"]))
        entries.append(entry)
    return {
        "as_of": as_of.isoformat(),
        "survival_threshold_pct": threshold,
        "plantings": entries,
        "below_threshold": below,
        "never_counted": never_counted,
        "stale_census": stale,
        "total_still_to_replant": total_to_replant,
    }


def register(sub: argparse._SubParsersAction[Any]) -> None:
    cen = sub.add_parser("census", help="vine health censuses").add_subparsers(
        dest="census_command", required=True
    )
    p = cen.add_parser("add", help="count vines in a planting")
    p.add_argument("--planting", type=int, required=True)
    p.add_argument("--on", required=True, help="YYYY-MM-DD")
    p.add_argument("--rows-from", type=int)
    p.add_argument("--rows-to", type=int)
    p.add_argument("--healthy", type=int, required=True)
    p.add_argument("--weak", type=int, default=0)
    p.add_argument("--diseased", type=int, default=0)
    p.add_argument("--dead", type=int, default=0)
    p.add_argument("--missing", type=int, default=0)
    p.add_argument("--counted-by")
    p.add_argument("--notes")
    p.set_defaults(handler=add_census)
    p = cen.add_parser("void", help="void a mistaken census")
    p.add_argument("census_id", type=int)
    p.add_argument("--reason", required=True)
    p.set_defaults(handler=void_census)
    p = cen.add_parser("list", help="list censuses")
    p.add_argument("--planting", type=int)
    p.add_argument("--block")
    p.add_argument("--include-void", action="store_true")
    p.set_defaults(handler=list_censuses)
    p = cen.add_parser("report", help="survival and replanting report")
    p.add_argument("--as-of")
    p.add_argument("--survival-threshold", type=int, default=90)
    p.set_defaults(handler=report)

    rep = sub.add_parser("replant", help="replanting gaps").add_subparsers(
        dest="replant_command", required=True
    )
    p = rep.add_parser("add", help="record replanted vines")
    p.add_argument("--planting", type=int, required=True)
    p.add_argument("--on", required=True, help="YYYY-MM-DD")
    p.add_argument("--vines", type=int, required=True)
    p.add_argument("--rootstock")
    p.add_argument("--cost", help="total USD")
    p.add_argument("--allow-over", action="store_true")
    p.add_argument("--notes")
    p.set_defaults(handler=add_replant)
    for name, status in (("establish", "established"), ("fail", "failed")):
        p = rep.add_parser(name, help=f"mark a replant batch {status}")
        p.add_argument("replant_id", type=int)
        p.set_defaults(handler=lambda s, a, st=status: set_replant_status(s, a, st))
    p = rep.add_parser("list", help="list replant batches")
    p.add_argument("--planting", type=int)
    p.add_argument("--status", choices=REPLANT_STATUSES)
    p.set_defaults(handler=list_replants)
