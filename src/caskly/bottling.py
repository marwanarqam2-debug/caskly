"""Bottling runs and finished-goods case stock.

A run turns a finished (``ready``) lot into cases of bottles.
Planned volume may never exceed the lot (checked at plan, start and
completion; the completion draw is actual bottles plus declared
fill loss). QC checks recorded in progress (fill volume, dissolved
oxygen, defects) are judged against fixed thresholds, and a run
cannot complete until its latest check passes. Completion packs
full cases into finished stock (loose bottles tracked separately)
with traceability to run and source lot; a lot emptied by bottling
becomes ``bottled`` and frees its vessel. Stock carries on-hand and
reserved cases so sales can never oversell availability.
"""

from __future__ import annotations

import argparse
import sqlite3
from typing import Any

from caskly.cellar import get_lot
from caskly.common import litres, parse_litres, sync_vessel_status
from caskly.errors import (
    InsufficientError,
    NotFoundError,
    TransitionError,
    ValidationError,
    conflict_or_validation,
)
from caskly.stock import get_stock, stock_view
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
)

RUN_STATUSES = ("planned", "in_progress", "completed", "cancelled")
CLOSURE_TYPES = ("cork", "screw_cap", "crown_cap", "glass_stopper", "synthetic")
# QC thresholds: mean fill within 2% of nominal, dissolved oxygen at
# or below 1.00 mg/L, and no defects in the sample.
FILL_TOLERANCE_PCT = 2
DO_LIMIT_X100 = 100


def get_run(store: Store, ref: str) -> sqlite3.Row:
    """Resolve a bottling run by code (case-insensitive) or numeric id."""
    row = store.one(
        "SELECT r.*, l.code AS lot_code, l.vintage AS lot_vintage,"
        " l.style AS lot_style, l.volume_ml AS lot_volume_ml,"
        " l.status AS lot_status, l.vessel_id AS lot_vessel_id"
        " FROM bottling_runs r JOIN wine_lots l ON l.id = r.lot_id"
        " WHERE r.code = ? COLLATE NOCASE OR r.id = ?",
        (ref, int(ref) if ref.isdigit() else -1),
    )
    if row is None:
        raise NotFoundError(f"no bottling run {ref!r}")
    return row


def _run_view(store: Store, row: sqlite3.Row) -> dict[str, Any]:
    data = row_dict(row) or {}
    bottle_ml = int(data["bottle_ml"])
    planned = int(data["planned_bottles"])
    actual = data["actual_bottles"]
    loss_ml = int(data.pop("loss_ml"))
    cost_cents = int(data.pop("run_cost_cents"))
    data["planned_volume_l"] = litres(planned * bottle_ml)
    data["lot_volume_l"] = litres(int(data.pop("lot_volume_ml")))
    data["loss_l"] = litres(loss_ml)
    data["run_cost"] = format_money(cost_cents)
    if actual is not None:
        actual = int(actual)
        drawn_ml = actual * bottle_ml + loss_ml
        data["drawn_l"] = litres(drawn_ml)
        data["fill_loss_pct"] = percent(loss_ml, drawn_ml, places=2)
        data["variance_pct"] = percent(actual - planned, planned, places=2)
        data["full_cases"] = actual // int(data["bottles_per_case"])
        data["loose_bottles"] = actual % int(data["bottles_per_case"])
        data["cost_per_bottle"] = (
            None if actual == 0 else format_money(round(cost_cents / actual))
        )
        data["cost_per_case"] = format_money(
            round(cost_cents / actual) * int(data["bottles_per_case"])
        )
    qc = store.all(
        "SELECT * FROM bottling_qc WHERE run_id = ? ORDER BY id", (row["id"],)
    )
    data["qc_checks"] = [_qc_view(check) for check in qc]
    return data


def _qc_view(row: sqlite3.Row) -> dict[str, Any]:
    data = row_dict(row) or {}
    do_value = data.pop("dissolved_oxygen_x100")
    data["dissolved_oxygen_mg_l"] = (
        None if do_value is None else format_scaled(int(do_value), 100)
    )
    data["passed"] = bool(data["passed"])
    return data


def _require_ready_lot(lot: sqlite3.Row, action: str) -> None:
    if lot["status"] != "ready":
        raise TransitionError(
            f"lot {lot['code']} is {lot['status']}; {action} needs a "
            "ready lot (move it ageing -> ready when the wine is finished)"
        )


def _check_volume(lot_code: str, lot_ml: int, needed_ml: int, what: str) -> None:
    if needed_ml > lot_ml:
        raise InsufficientError(
            f"{what} needs {litres(needed_ml)} L but lot {lot_code} "
            f"holds {litres(lot_ml)} L"
        )


def add_run(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    code = require_code(args.code)
    lot = get_lot(store, args.lot)
    _require_ready_lot(lot, "bottling")
    bottle_ml = require_int(args.bottle_ml, "bottle-ml", minimum=50, maximum=6000)
    planned = require_int(args.planned_bottles, "planned-bottles", minimum=1)
    per_case = require_int(args.per_case, "per-case", minimum=1, maximum=48)
    _check_volume(
        str(lot["code"]), int(lot["volume_ml"]), planned * bottle_ml, "planned run"
    )
    cost_cents = parse_money(args.cost, "cost") if args.cost else 0
    if cost_cents < 0:
        raise ValidationError("cost must not be negative")
    planned_on = (
        parse_date(args.planned_on, "planned-on").isoformat()
        if args.planned_on
        else None
    )
    with store.write(args.actor):
        try:
            cur = store.conn.execute(
                "INSERT INTO bottling_runs (code, lot_id, bottle_ml,"
                " closure_type, label_lot, planned_bottles, bottles_per_case,"
                " run_cost_cents, planned_on, notes, created_at)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    code,
                    lot["id"],
                    bottle_ml,
                    require_choice(args.closure, "closure", CLOSURE_TYPES),
                    optional_text(args.label_lot),
                    planned,
                    per_case,
                    cost_cents,
                    planned_on,
                    optional_text(args.notes),
                    now_iso(),
                ),
            )
        except sqlite3.IntegrityError as exc:
            raise conflict_or_validation(
                exc, f"bottling run {code!r} already exists"
            ) from exc
        run_id = int(cur.lastrowid or 0)
        store.audit(
            args.actor,
            "bottling.run_add",
            "bottling_run",
            run_id,
            {"code": code, "lot": lot["code"], "planned_bottles": planned},
        )
    return {"run": _run_view(store, get_run(store, code))}


def list_runs(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    sql = (
        "SELECT r.*, l.code AS lot_code, l.vintage AS lot_vintage,"
        " l.style AS lot_style, l.volume_ml AS lot_volume_ml,"
        " l.status AS lot_status, l.vessel_id AS lot_vessel_id"
        " FROM bottling_runs r JOIN wine_lots l ON l.id = r.lot_id WHERE 1 = 1"
    )
    params: list[Any] = []
    if args.status:
        sql += " AND r.status = ?"
        params.append(require_choice(args.status, "status", RUN_STATUSES))
    if args.lot:
        sql += " AND r.lot_id = ?"
        params.append(get_lot(store, args.lot)["id"])
    rows = store.all(sql + " ORDER BY r.id DESC", tuple(params))
    return {"runs": [_run_view(store, row) for row in rows]}


def show_run(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    return {"run": _run_view(store, get_run(store, args.code))}


def start_run(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    run = get_run(store, args.code)
    if run["status"] != "planned":
        raise TransitionError(
            f"run {run['code']} is {run['status']}; only a planned run can start"
        )
    lot = get_lot(store, str(run["lot_code"]))
    _require_ready_lot(lot, "bottling")
    _check_volume(
        str(lot["code"]),
        int(lot["volume_ml"]),
        int(run["planned_bottles"]) * int(run["bottle_ml"]),
        "planned run",
    )
    started_on = parse_date(args.on, "on").isoformat() if args.on else now_iso()[:10]
    with store.write(args.actor):
        store.conn.execute(
            "UPDATE bottling_runs SET status = 'in_progress', started_on = ?"
            " WHERE id = ?",
            (started_on, run["id"]),
        )
        store.audit(
            args.actor,
            "bottling.start",
            "bottling_run",
            int(run["id"]),
            {"code": run["code"], "lot": run["lot_code"]},
        )
    return {"run": _run_view(store, get_run(store, args.code))}


def add_qc(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    run = get_run(store, args.code)
    if run["status"] != "in_progress":
        raise TransitionError(
            f"run {run['code']} is {run['status']}; QC checks are recorded "
            "while the run is in progress"
        )
    sample = require_int(args.sample, "sample", minimum=1)
    defects = require_int(args.defects, "defects", minimum=0)
    if defects > sample:
        raise ValidationError("defects cannot exceed the sample size")
    fill_ml = (
        None
        if args.fill_ml is None
        else require_int(args.fill_ml, "fill-ml", minimum=1)
    )
    do_x100 = (
        None
        if args.do_mg_l is None
        else parse_scaled(args.do_mg_l, "do-mg-l", 100, minimum=0, maximum=2000)
    )
    if fill_ml is None and do_x100 is None and defects == 0:
        raise ValidationError(
            "a QC check needs a measurement (--fill-ml and/or --do-mg-l) "
            "or a defect count"
        )
    reasons: list[str] = []
    bottle_ml = int(run["bottle_ml"])
    if fill_ml is not None and abs(fill_ml - bottle_ml) * 100 > (
        FILL_TOLERANCE_PCT * bottle_ml
    ):
        reasons.append(
            f"mean fill {fill_ml} ml is more than {FILL_TOLERANCE_PCT}% "
            f"from the nominal {bottle_ml} ml"
        )
    if do_x100 is not None and do_x100 > DO_LIMIT_X100:
        reasons.append(
            f"dissolved oxygen {format_scaled(do_x100, 100)} mg/L exceeds "
            f"the {format_scaled(DO_LIMIT_X100, 100)} mg/L limit"
        )
    if defects:
        reasons.append(f"{defects} defective bottle(s) in the sample")
    passed = not reasons
    checked_on = parse_date(args.on, "on").isoformat() if args.on else now_iso()[:10]
    with store.write(args.actor):
        cur = store.conn.execute(
            "INSERT INTO bottling_qc (run_id, checked_on, sample_bottles,"
            " fill_ml, dissolved_oxygen_x100, defects, passed, notes,"
            " created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                run["id"],
                checked_on,
                sample,
                fill_ml,
                do_x100,
                defects,
                1 if passed else 0,
                optional_text(args.notes),
                now_iso(),
            ),
        )
        qc_id = int(cur.lastrowid or 0)
        store.audit(
            args.actor,
            "bottling.qc",
            "bottling_run",
            int(run["id"]),
            {"code": run["code"], "passed": passed},
        )
    row = store.one("SELECT * FROM bottling_qc WHERE id = ?", (qc_id,))
    if row is None:  # pragma: no cover - just inserted
        raise NotFoundError(f"no QC check {qc_id}")
    return {"run_code": run["code"], "qc": _qc_view(row), "reasons": reasons}


def complete_run(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    run = get_run(store, args.code)
    if run["status"] != "in_progress":
        raise TransitionError(
            f"run {run['code']} is {run['status']}; only an in-progress "
            "run can complete"
        )
    actual = require_int(args.actual_bottles, "actual-bottles", minimum=1)
    loss_ml = parse_litres(args.loss_l, "loss-l") if args.loss_l else 0
    cost_cents = (
        parse_money(args.cost, "cost") if args.cost else int(run["run_cost_cents"])
    )
    if cost_cents < 0:
        raise ValidationError("cost must not be negative")
    completed_on = parse_date(args.on, "on").isoformat() if args.on else now_iso()[:10]
    bottle_ml = int(run["bottle_ml"])
    drawn_ml = actual * bottle_ml + loss_ml
    with store.write(args.actor):
        fresh = get_run(store, args.code)
        if fresh["status"] != "in_progress":
            raise TransitionError(
                f"run {run['code']} is {fresh['status']}; only an "
                "in-progress run can complete"
            )
        latest_qc = store.one(
            "SELECT * FROM bottling_qc WHERE run_id = ? ORDER BY id DESC" " LIMIT 1",
            (run["id"],),
        )
        if latest_qc is None:
            raise TransitionError(
                f"run {run['code']} has no QC check; record one before " "completing"
            )
        if not latest_qc["passed"]:
            raise TransitionError(
                f"run {run['code']} latest QC check failed; fix the line "
                "and record a passing check before completing"
            )
        lot = get_lot(store, str(fresh["lot_code"]))
        _require_ready_lot(lot, "bottling")
        _check_volume(str(lot["code"]), int(lot["volume_ml"]), drawn_ml, "run")
        remaining_ml = int(lot["volume_ml"]) - drawn_ml
        store.conn.execute(
            "UPDATE wine_lots SET volume_ml = ?, status = ? WHERE id = ?",
            (
                remaining_ml,
                "bottled" if remaining_ml == 0 else lot["status"],
                lot["id"],
            ),
        )
        sync_vessel_status(
            store, None if lot["vessel_id"] is None else int(lot["vessel_id"])
        )
        store.conn.execute(
            "UPDATE bottling_runs SET status = 'completed',"
            " actual_bottles = ?, loss_ml = ?, run_cost_cents = ?,"
            " completed_on = ? WHERE id = ?",
            (actual, loss_ml, cost_cents, completed_on, run["id"]),
        )
        per_case = int(fresh["bottles_per_case"])
        cur = store.conn.execute(
            "INSERT INTO finished_stock (code, run_id, lot_id, bottle_ml,"
            " closure_type, label_lot, bottles_per_case, cases_on_hand,"
            " loose_bottles, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                fresh["code"],
                run["id"],
                lot["id"],
                bottle_ml,
                fresh["closure_type"],
                fresh["label_lot"],
                per_case,
                actual // per_case,
                actual % per_case,
                now_iso(),
            ),
        )
        stock_id = int(cur.lastrowid or 0)
        store.audit(
            args.actor,
            "bottling.complete",
            "bottling_run",
            int(run["id"]),
            {
                "code": run["code"],
                "lot": lot["code"],
                "actual_bottles": actual,
                "drawn_l": litres(drawn_ml),
                "cases": actual // per_case,
            },
        )
    return {
        "run": _run_view(store, get_run(store, args.code)),
        "stock": stock_view(get_stock(store, str(stock_id))),
    }


def cancel_run(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    run = get_run(store, args.code)
    if run["status"] not in ("planned", "in_progress"):
        raise TransitionError(
            f"run {run['code']} is {run['status']}; only planned or "
            "in-progress runs can be cancelled"
        )
    with store.write(args.actor):
        store.conn.execute(
            "UPDATE bottling_runs SET status = 'cancelled' WHERE id = ?",
            (run["id"],),
        )
        store.audit(
            args.actor,
            "bottling.cancel",
            "bottling_run",
            int(run["id"]),
            {"code": run["code"]},
        )
    return {"run": _run_view(store, get_run(store, args.code))}


def register(sub: argparse._SubParsersAction[Any]) -> None:
    bottling = sub.add_parser("bottling", help="bottling runs").add_subparsers(
        dest="bottling_command", required=True
    )
    p = bottling.add_parser("add", help="plan a bottling run from a ready lot")
    p.add_argument("code")
    p.add_argument("--lot", required=True)
    p.add_argument("--bottle-ml", type=int, default=750)
    p.add_argument("--closure", choices=CLOSURE_TYPES, default="cork")
    p.add_argument("--label-lot", help="label print lot for traceability")
    p.add_argument("--planned-bottles", type=int, required=True)
    p.add_argument("--per-case", type=int, default=12)
    p.add_argument("--cost", help="run cost, e.g. 1250.00")
    p.add_argument("--planned-on")
    p.add_argument("--notes")
    p.set_defaults(handler=add_run)
    p = bottling.add_parser("list", help="list bottling runs")
    p.add_argument("--status", choices=RUN_STATUSES)
    p.add_argument("--lot")
    p.set_defaults(handler=list_runs)
    p = bottling.add_parser("show", help="show a run with its QC checks")
    p.add_argument("code")
    p.set_defaults(handler=show_run)
    p = bottling.add_parser("start", help="start a planned run")
    p.add_argument("code")
    p.add_argument("--on")
    p.set_defaults(handler=start_run)
    p = bottling.add_parser("qc", help="record a QC check (in progress only)")
    p.add_argument("code")
    p.add_argument("--sample", type=int, default=12)
    p.add_argument("--fill-ml", type=int, help="mean fill volume of the sample")
    p.add_argument("--do-mg-l", help="dissolved oxygen, mg/L")
    p.add_argument("--defects", type=int, default=0)
    p.add_argument("--on")
    p.add_argument("--notes")
    p.set_defaults(handler=add_qc)
    p = bottling.add_parser("complete", help="complete a run into case stock")
    p.add_argument("code")
    p.add_argument("--actual-bottles", type=int, required=True)
    p.add_argument("--loss-l", help="fill/line loss in litres")
    p.add_argument("--cost", help="final run cost, e.g. 1310.50")
    p.add_argument("--on")
    p.set_defaults(handler=complete_run)
    p = bottling.add_parser("cancel", help="cancel a planned/in-progress run")
    p.add_argument("code")
    p.set_defaults(handler=cancel_run)
