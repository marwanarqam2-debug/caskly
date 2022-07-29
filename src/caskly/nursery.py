"""Nursery propagation: cuttings, grafting, grading and dispatch.

New vines start a year or more before they are planted. A nursery
batch tracks one propagation run -- scion wood of one variety and
clone, grafted onto a rootstock or struck on its own roots -- from
collection through callusing, planting out in the nursery rows,
growing on, grading and dispatch to a block (or sale to a neighbour).

The counts only ever shrink, and the module enforces that: struck
cuttings cannot exceed what was started, graded firsts, seconds and
culls together cannot exceed what struck, and dispatched vines
cannot exceed what was graded in that grade. Grafted batches must
calluse before they are planted out; own-rooted cuttings skip that
stage. A batch whose take falls below a viable threshold is flagged
in the report rather than quietly carried, and dispatch is refused
until grading has happened, so nobody plants ungraded vines by
accident.
"""

from __future__ import annotations

import argparse
import sqlite3
from datetime import date
from typing import Any

from caskly.common import get_block, get_variety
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

METHODS = ("grafted", "own_rooted")
STATUSES = (
    "collected",
    "callusing",
    "planted",
    "growing",
    "graded",
    "dispatched",
    "failed",
    "closed",
)
GRADES = ("first", "second")
LOW_TAKE_PCT = 50.0
LOW_GRADE_OUT_PCT = 60.0


def _get_batch(store: Store, ref: str) -> sqlite3.Row:
    row = store.one(
        "SELECT n.*, v.name AS variety_name, v.color AS variety_color,"
        " b.code AS source_block_code FROM nursery_batches n"
        " JOIN varieties v ON v.id = n.variety_id"
        " LEFT JOIN blocks b ON b.id = n.source_block_id"
        " WHERE n.code = ? COLLATE NOCASE OR n.id = ?",
        (ref, int(ref) if ref.isdigit() else -1),
    )
    if row is None:
        raise NotFoundError(f"no nursery batch {ref!r}")
    return row


def _dispatches(store: Store, batch_id: int) -> list[sqlite3.Row]:
    return store.all(
        "SELECT d.*, b.code AS block_code FROM nursery_dispatches d"
        " LEFT JOIN blocks b ON b.id = d.block_id"
        " WHERE d.batch_id = ? ORDER BY d.dispatched_on, d.id",
        (batch_id,),
    )


def _batch_view(store: Store, batch: sqlite3.Row) -> dict[str, Any]:
    view = row_dict(batch) or {}
    started = int(batch["quantity_started"])
    struck = batch["quantity_struck"]
    graded_first = int(batch["quantity_first"])
    graded_second = int(batch["quantity_second"])
    culled = int(batch["quantity_culled"])
    dispatched_first = int(batch["dispatched_first"])
    dispatched_second = int(batch["dispatched_second"])
    view["take_pct"] = percent(int(struck), started) if struck is not None else None
    graded_total = graded_first + graded_second
    view["graded_total"] = graded_total
    view["grade_out_pct"] = (
        percent(graded_total, int(struck))
        if struck is not None and batch["status"] in ("graded", "dispatched", "closed")
        else None
    )
    view["remaining_first"] = graded_first - dispatched_first
    view["remaining_second"] = graded_second - dispatched_second
    view["remaining_total"] = view["remaining_first"] + view["remaining_second"]
    view["dispatches"] = [row_dict(d) for d in _dispatches(store, int(batch["id"]))]
    warnings: list[str] = []
    if view["take_pct"] is not None and float(view["take_pct"]) < LOW_TAKE_PCT:
        warnings.append(
            f"take is {view['take_pct']}% of started cuttings"
            f" (below {LOW_TAKE_PCT:.0f}%)"
        )
    if (
        view["grade_out_pct"] is not None
        and float(view["grade_out_pct"]) < LOW_GRADE_OUT_PCT
    ):
        warnings.append(
            f"only {view['grade_out_pct']}% of struck vines graded out"
            f" (below {LOW_GRADE_OUT_PCT:.0f}%)"
        )
    if culled and graded_total and culled > graded_total:
        warnings.append("more vines were culled than graded out")
    view["warnings"] = warnings
    return view


def add_batch(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    code = require_code(args.code)
    if args.method not in METHODS:
        raise ValidationError(f"method must be one of {METHODS}")
    variety = get_variety(store, args.variety)
    rootstock = optional_text(args.rootstock, max_len=100)
    if args.method == "grafted" and not rootstock:
        raise ValidationError("grafted batches need --rootstock")
    if args.method == "own_rooted" and rootstock:
        raise ValidationError("own-rooted batches have no rootstock")
    quantity = require_int(args.quantity, "quantity", minimum=1, maximum=1_000_000)
    collected = parse_date(args.on, "on") if args.on else date.today()
    source_block = get_block(store, args.source_block) if args.source_block else None
    with store.write(args.actor):
        if (
            store.one(
                "SELECT id FROM nursery_batches WHERE code = ? COLLATE NOCASE",
                (code,),
            )
            is not None
        ):
            raise ConflictError(f"nursery batch {code!r} already exists")
        cur = store.conn.execute(
            "INSERT INTO nursery_batches (code, variety_id, clone, rootstock,"
            " method, source_block_id, quantity_started, collected_on, notes,"
            " created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                code,
                variety["id"],
                optional_text(args.clone, max_len=100),
                rootstock,
                args.method,
                int(source_block["id"]) if source_block is not None else None,
                quantity,
                collected.isoformat(),
                optional_text(args.notes),
                now_iso(),
            ),
        )
        batch_id = int(cur.lastrowid or 0)
        store.audit(
            args.actor,
            "nursery.add",
            "nursery_batches",
            batch_id,
            {"code": code, "method": args.method, "quantity": quantity},
        )
    return {"batch": _batch_view(store, _get_batch(store, code))}


def _stage_transition(
    store: Store, args: argparse.Namespace, target: str
) -> dict[str, Any]:
    batch = _get_batch(store, args.batch)
    allowed = {
        "callusing": ("collected",),
        "planted": ("callusing", "collected"),
        "growing": ("planted",),
    }[target]
    if batch["status"] not in allowed:
        raise TransitionError(
            f"batch {batch['code']} is {batch['status']}; it cannot become {target}"
        )
    if target == "callusing" and batch["method"] != "grafted":
        raise TransitionError(
            f"batch {batch['code']} is own-rooted; only grafted batches calluse"
        )
    if (
        target == "planted"
        and batch["method"] == "grafted"
        and batch["status"] != "callusing"
    ):
        raise TransitionError(
            f"batch {batch['code']} is grafted and has not callused yet;"
            " calluse it before planting out"
        )
    struck = batch["quantity_struck"]
    if target == "planted":
        if args.struck is None:
            raise ValidationError(
                "--struck is required when planting out (how many took)"
            )
        struck = require_int(
            args.struck,
            "struck",
            minimum=0,
            maximum=int(batch["quantity_started"]),
        )
    on = parse_date(args.on, "on") if getattr(args, "on", None) else date.today()
    if on < parse_date(str(batch["collected_on"])):
        raise ValidationError("stage date is before the batch was collected")
    with store.write(args.actor):
        store.conn.execute(
            "UPDATE nursery_batches SET status = ?, quantity_struck = ?"
            " WHERE id = ?",
            (target, struck, batch["id"]),
        )
        store.audit(
            args.actor,
            f"nursery.{target}",
            "nursery_batches",
            int(batch["id"]),
            {"struck": struck} if target == "planted" else {},
        )
    return {"batch": _batch_view(store, _get_batch(store, args.batch))}


def grade_batch(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    batch = _get_batch(store, args.batch)
    if batch["status"] not in ("growing", "planted"):
        raise TransitionError(
            f"batch {batch['code']} is {batch['status']};"
            " grading happens after planting out"
        )
    struck = int(batch["quantity_struck"] or 0)
    first = require_int(args.first, "first", minimum=0)
    second = require_int(args.second, "second", minimum=0)
    culled = require_int(args.culled, "culled", minimum=0)
    if first + second + culled > struck:
        raise InsufficientError(
            f"first {first} + second {second} + culled {culled} exceeds"
            f" the {struck} vines that struck"
        )
    on = parse_date(args.on, "on") if args.on else date.today()
    with store.write(args.actor):
        store.conn.execute(
            "UPDATE nursery_batches SET status = 'graded', quantity_first = ?,"
            " quantity_second = ?, quantity_culled = ?, graded_on = ?"
            " WHERE id = ?",
            (first, second, culled, on.isoformat(), batch["id"]),
        )
        store.audit(
            args.actor,
            "nursery.grade",
            "nursery_batches",
            int(batch["id"]),
            {"first": first, "second": second, "culled": culled},
        )
    return {"batch": _batch_view(store, _get_batch(store, args.batch))}


def dispatch_batch(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    batch = _get_batch(store, args.batch)
    if batch["status"] != "graded":
        raise TransitionError(
            f"batch {batch['code']} is {batch['status']};"
            " only graded batches can be dispatched"
        )
    if args.grade not in GRADES:
        raise ValidationError(f"grade must be one of {GRADES}")
    quantity = require_int(args.quantity, "quantity", minimum=1)
    graded = int(batch[f"quantity_{args.grade}"])
    already = int(batch[f"dispatched_{args.grade}"])
    remaining = graded - already
    if quantity > remaining:
        raise InsufficientError(
            f"batch {batch['code']} has {remaining} {args.grade}-grade"
            f" vine(s) left; cannot dispatch {quantity}"
        )
    if not args.block and not args.destination:
        raise ValidationError("dispatch needs --block or --destination")
    block = get_block(store, args.block) if args.block else None
    destination = optional_text(args.destination, max_len=200)
    on = parse_date(args.on, "on") if args.on else date.today()
    if batch["graded_on"] and on < parse_date(str(batch["graded_on"])):
        raise ValidationError("dispatch date is before grading")
    new_dispatched = {
        "first": int(batch["dispatched_first"]),
        "second": int(batch["dispatched_second"]),
    }
    new_dispatched[args.grade] += quantity
    fully = new_dispatched["first"] >= int(batch["quantity_first"]) and new_dispatched[
        "second"
    ] >= int(batch["quantity_second"])
    with store.write(args.actor):
        cur = store.conn.execute(
            "INSERT INTO nursery_dispatches (batch_id, block_id, destination,"
            " grade, quantity, dispatched_on, notes, created_at)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (
                batch["id"],
                int(block["id"]) if block is not None else None,
                destination,
                args.grade,
                quantity,
                on.isoformat(),
                optional_text(args.notes),
                now_iso(),
            ),
        )
        dispatch_id = int(cur.lastrowid or 0)
        store.conn.execute(
            "UPDATE nursery_batches SET dispatched_first = ?,"
            " dispatched_second = ?, status = ? WHERE id = ?",
            (
                new_dispatched["first"],
                new_dispatched["second"],
                "dispatched" if fully else "graded",
                batch["id"],
            ),
        )
        store.audit(
            args.actor,
            "nursery.dispatch",
            "nursery_dispatches",
            dispatch_id,
            {
                "batch": batch["code"],
                "grade": args.grade,
                "quantity": quantity,
                "block": block["code"] if block is not None else None,
                "destination": destination or None,
            },
        )
    view = _batch_view(store, _get_batch(store, args.batch))
    return {"batch": view, "dispatch_id": dispatch_id}


def _close_batch(store: Store, args: argparse.Namespace, target: str) -> dict[str, Any]:
    batch = _get_batch(store, args.batch)
    allowed = {
        "failed": ("collected", "callusing", "planted", "growing", "graded"),
        "closed": ("graded", "dispatched"),
    }[target]
    if batch["status"] not in allowed:
        raise TransitionError(
            f"batch {batch['code']} is {batch['status']}; it cannot become {target}"
        )
    reason = require_text(args.reason, "reason", max_len=500)
    with store.write(args.actor):
        store.conn.execute(
            "UPDATE nursery_batches SET status = ?, notes = CASE"
            " WHEN notes = '' THEN ? ELSE notes || ' | ' || ? END WHERE id = ?",
            (target, f"{target}: {reason}", f"{target}: {reason}", batch["id"]),
        )
        store.audit(
            args.actor,
            f"nursery.{target}",
            "nursery_batches",
            int(batch["id"]),
            {"reason": reason},
        )
    return {"batch": _batch_view(store, _get_batch(store, args.batch))}


def list_batches(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    sql = (
        "SELECT n.*, v.name AS variety_name, v.color AS variety_color,"
        " b.code AS source_block_code FROM nursery_batches n"
        " JOIN varieties v ON v.id = n.variety_id"
        " LEFT JOIN blocks b ON b.id = n.source_block_id WHERE 1 = 1"
    )
    params: list[Any] = []
    if args.status:
        if args.status not in STATUSES:
            raise ValidationError(f"status must be one of {STATUSES}")
        sql += " AND n.status = ?"
        params.append(args.status)
    if args.method:
        if args.method not in METHODS:
            raise ValidationError(f"method must be one of {METHODS}")
        sql += " AND n.method = ?"
        params.append(args.method)
    if args.variety:
        sql += " AND n.variety_id = ?"
        params.append(get_variety(store, args.variety)["id"])
    rows = store.all(sql + " ORDER BY n.collected_on, n.code", tuple(params))
    return {"batches": [_batch_view(store, r) for r in rows]}


def show_batch(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    return {"batch": _batch_view(store, _get_batch(store, args.batch))}


def report(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    rows = store.all(
        "SELECT n.*, v.name AS variety_name, v.color AS variety_color,"
        " b.code AS source_block_code FROM nursery_batches n"
        " JOIN varieties v ON v.id = n.variety_id"
        " LEFT JOIN blocks b ON b.id = n.source_block_id"
        " ORDER BY n.collected_on, n.code"
    )
    entries = [_batch_view(store, r) for r in rows]
    live = [e for e in entries if e["status"] not in ("failed", "closed")]
    by_variety: dict[str, dict[str, Any]] = {}
    for entry in live:
        bucket = by_variety.setdefault(
            str(entry["variety_name"]),
            {
                "variety": entry["variety_name"],
                "batches": 0,
                "started": 0,
                "struck": 0,
                "graded": 0,
                "remaining": 0,
            },
        )
        bucket["batches"] += 1
        bucket["started"] += int(entry["quantity_started"])
        bucket["struck"] += int(entry["quantity_struck"] or 0)
        bucket["graded"] += int(entry["graded_total"])
        bucket["remaining"] += int(entry["remaining_total"])
    for bucket in by_variety.values():
        bucket["take_pct"] = percent(int(bucket["struck"]), int(bucket["started"]))
    return {
        "batches": [
            {
                "code": e["code"],
                "variety": e["variety_name"],
                "clone": e["clone"],
                "rootstock": e["rootstock"],
                "method": e["method"],
                "status": e["status"],
                "started": e["quantity_started"],
                "struck": e["quantity_struck"],
                "take_pct": e["take_pct"],
                "graded_total": e["graded_total"],
                "grade_out_pct": e["grade_out_pct"],
                "remaining_total": e["remaining_total"],
                "warnings": e["warnings"],
            }
            for e in entries
        ],
        "by_variety": sorted(by_variety.values(), key=lambda b: str(b["variety"])),
        "pipeline": {
            status: sum(1 for e in entries if e["status"] == status)
            for status in STATUSES
        },
        "vines_ready_to_dispatch": sum(
            int(e["remaining_total"]) for e in entries if e["status"] == "graded"
        ),
        "low_take_batches": [
            e["code"]
            for e in live
            if e["take_pct"] is not None and float(e["take_pct"]) < LOW_TAKE_PCT
        ],
    }


def register(sub: argparse._SubParsersAction[Any]) -> None:
    nursery = sub.add_parser(
        "nursery", help="propagation batches, grading and dispatch"
    ).add_subparsers(dest="nursery_command", required=True)
    p = nursery.add_parser("add", help="start a propagation batch")
    p.add_argument("code")
    p.add_argument("--variety", required=True)
    p.add_argument("--clone")
    p.add_argument("--method", default="grafted", choices=METHODS)
    p.add_argument("--rootstock", help="required for grafted batches")
    p.add_argument("--quantity", required=True, type=int, help="cuttings started")
    p.add_argument("--source-block", help="block the scion wood came from")
    p.add_argument("--on", help="collection date (default today)")
    p.add_argument("--notes")
    p.set_defaults(handler=add_batch)
    p = nursery.add_parser("list", help="list propagation batches")
    p.add_argument("--status", choices=STATUSES)
    p.add_argument("--method", choices=METHODS)
    p.add_argument("--variety")
    p.set_defaults(handler=list_batches)
    p = nursery.add_parser("show", help="show a batch with its dispatches")
    p.add_argument("batch")
    p.set_defaults(handler=show_batch)
    p = nursery.add_parser("calluse", help="move a grafted batch to callusing")
    p.add_argument("batch")
    p.add_argument("--on")
    p.set_defaults(handler=lambda s, a: _stage_transition(s, a, "callusing"))
    p = nursery.add_parser("plant", help="plant out, recording how many struck")
    p.add_argument("batch")
    p.add_argument("--struck", required=True, type=int)
    p.add_argument("--on")
    p.set_defaults(handler=lambda s, a: _stage_transition(s, a, "planted"))
    p = nursery.add_parser("grow", help="mark a planted batch as growing on")
    p.add_argument("batch")
    p.add_argument("--on")
    p.set_defaults(handler=lambda s, a: _stage_transition(s, a, "growing"))
    p = nursery.add_parser("grade", help="grade struck vines into firsts/seconds")
    p.add_argument("batch")
    p.add_argument("--first", required=True, type=int)
    p.add_argument("--second", type=int, default=0)
    p.add_argument("--culled", type=int, default=0)
    p.add_argument("--on")
    p.set_defaults(handler=grade_batch)
    p = nursery.add_parser("dispatch", help="dispatch graded vines")
    p.add_argument("batch")
    p.add_argument("--grade", default="first", choices=GRADES)
    p.add_argument("--quantity", required=True, type=int)
    p.add_argument("--block", help="destination block on the estate")
    p.add_argument("--destination", help="external destination (sale/neighbour)")
    p.add_argument("--on")
    p.add_argument("--notes")
    p.set_defaults(handler=dispatch_batch)
    for name, target in (("fail", "failed"), ("close", "closed")):
        p = nursery.add_parser(name, help=f"mark a batch {target}")
        p.add_argument("batch")
        p.add_argument("--reason", required=True)
        p.set_defaults(handler=lambda s, a, t=target: _close_batch(s, a, t))
    p = nursery.add_parser("report", help="pipeline, take and grade-out by variety")
    p.set_defaults(handler=report)
