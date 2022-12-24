"""Laboratory instrument calibration, verification checks and quarantine.

Every measurement the winery acts on -- Brix at receival, pH and
titratable acidity in the cellar, SO2 before bottling, scale weights
at the weighbridge -- is only as good as the instrument behind it.
This module keeps the register of instruments and the two kinds of
evidence that they read true:

* a *calibration* against a traceable standard, recording the
  as-found and as-left error. The result is derived, not asserted:
  as-left error inside tolerance passes (or passes after adjustment
  when the as-found error was outside), as-left error outside
  tolerance fails and quarantines the instrument. A passing
  calibration sets the next due date one interval out and is the
  only way back from quarantine.
* a *verification check* between calibrations: a single reading of a
  known reference. Deviation inside tolerance is recorded and the
  instrument stays in service; deviation outside quarantines it
  immediately, because readings since the last good check are now
  suspect.

An instrument whose calibration is overdue is reported as such and
cannot pass a verification check back into compliance -- only a
calibration resets the clock. Retired instruments keep their history
but accept no new calibrations or checks.
"""

from __future__ import annotations

import argparse
import sqlite3
from datetime import date, timedelta
from typing import Any

from caskly.errors import (
    NotFoundError,
    TransitionError,
    ValidationError,
    conflict_or_validation,
)
from caskly.store import Store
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

INSTRUMENT_KINDS = (
    "hydrometer",
    "refractometer",
    "ph_meter",
    "titrator",
    "thermometer",
    "scale",
    "spectrophotometer",
    "gas_analyser",
)
INSTRUMENT_STATUSES = ("in_service", "quarantined", "retired")
CALIBRATION_RESULTS = ("pass", "adjusted", "fail")
DUE_SOON_DAYS = 30


def get_instrument(store: Store, ref: str) -> sqlite3.Row:
    row = store.one(
        "SELECT * FROM instruments WHERE code = ? COLLATE NOCASE",
        (ref,),
    )
    if row is None:
        raise NotFoundError(f"instrument {ref!r} not found")
    return row


def _last_calibration(store: Store, instrument_id: int) -> sqlite3.Row | None:
    return store.one(
        "SELECT * FROM calibrations WHERE instrument_id = ?"
        " ORDER BY calibrated_on DESC, id DESC LIMIT 1",
        (instrument_id,),
    )


def _due_on(store: Store, row: sqlite3.Row) -> str | None:
    last = _last_calibration(store, int(row["id"]))
    if last is None or last["result"] == "fail":
        return None
    return str(last["due_on"])


def instrument_view(
    store: Store, row: sqlite3.Row, as_of: date | None = None
) -> dict[str, Any]:
    as_of = as_of or date.today()
    last = _last_calibration(store, int(row["id"]))
    due = _due_on(store, row)
    overdue_days = 0
    if due is not None:
        overdue_days = max(0, (as_of - date.fromisoformat(due)).days)
    checks = int(
        store.scalar(
            "SELECT COUNT(*) FROM instrument_checks WHERE instrument_id = ?",
            (row["id"],),
        )
    )
    failed_checks = int(
        store.scalar(
            "SELECT COUNT(*) FROM instrument_checks"
            " WHERE instrument_id = ? AND within_tolerance = 0",
            (row["id"],),
        )
    )
    calibrations = int(
        store.scalar(
            "SELECT COUNT(*) FROM calibrations WHERE instrument_id = ?",
            (row["id"],),
        )
    )
    if row["status"] == "retired":
        compliance = "retired"
    elif row["status"] == "quarantined":
        compliance = "quarantined"
    elif due is None:
        compliance = "never_calibrated"
    elif overdue_days:
        compliance = "overdue"
    elif (date.fromisoformat(due) - as_of).days <= DUE_SOON_DAYS:
        compliance = "due_soon"
    else:
        compliance = "current"
    return {
        "code": row["code"],
        "name": row["name"],
        "kind": row["kind"],
        "serial_no": row["serial_no"],
        "location": row["location"],
        "unit": row["unit"],
        "status": row["status"],
        "compliance": compliance,
        "interval_days": int(row["interval_days"]),
        "tolerance": format_scaled(int(row["tolerance_x1000"]), 1000),
        "commissioned_on": row["commissioned_on"],
        "last_calibrated_on": None if last is None else last["calibrated_on"],
        "last_result": None if last is None else last["result"],
        "due_on": due,
        "overdue_days": overdue_days,
        "calibrations": calibrations,
        "checks": checks,
        "failed_checks": failed_checks,
        "notes": row["notes"],
    }


def _calibration_view(row: sqlite3.Row) -> dict[str, Any]:
    return {
        "id": int(row["id"]),
        "instrument": row["instrument_code"],
        "calibrated_on": row["calibrated_on"],
        "due_on": row["due_on"],
        "standard": row["standard"],
        "as_found_error": format_scaled(int(row["as_found_x1000"]), 1000),
        "as_left_error": format_scaled(int(row["as_left_x1000"]), 1000),
        "result": row["result"],
        "technician": row["technician"],
        "certificate": row["certificate"],
    }


def _check_view(row: sqlite3.Row) -> dict[str, Any]:
    return {
        "id": int(row["id"]),
        "instrument": row["instrument_code"],
        "checked_on": row["checked_on"],
        "reference": format_scaled(int(row["reference_x1000"]), 1000),
        "measured": format_scaled(int(row["measured_x1000"]), 1000),
        "deviation": format_scaled(int(row["deviation_x1000"]), 1000),
        "within_tolerance": bool(row["within_tolerance"]),
        "checked_by": row["checked_by"],
    }


def _audit(
    store: Store, actor: str, action: str, entity: str, row_id: int, **d: Any
) -> None:
    store.audit(actor, f"calibration.{action}", entity, row_id, d)


def _on(args: argparse.Namespace) -> date:
    return parse_date(args.on, "on") if getattr(args, "on", None) else date.today()


def instrument_add(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    code = require_code(args.code)
    name = require_text(args.name, "name")
    kind = require_choice(args.kind, "kind", INSTRUMENT_KINDS)
    serial = require_text(args.serial_no, "serial-no")
    location = require_text(args.location, "location")
    unit = require_text(args.unit, "unit", max_len=32)
    interval = require_int(args.interval_days, "interval-days", minimum=1, maximum=3650)
    tolerance = parse_scaled(args.tolerance, "tolerance", 1000, minimum=1)
    commissioned = (
        parse_date(args.commissioned, "commissioned")
        if args.commissioned
        else date.today()
    )
    with store.write(args.actor):
        clash = store.one(
            "SELECT code FROM instruments WHERE serial_no = ? COLLATE NOCASE",
            (serial,),
        )
        if clash is not None:
            raise ValidationError(
                f"serial {serial!r} already belongs to instrument {clash['code']}"
            )
        try:
            store.conn.execute(
                "INSERT INTO instruments (code, name, kind, serial_no,"
                " location, unit, interval_days, tolerance_x1000,"
                " commissioned_on, notes, created_at)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    code,
                    name,
                    kind,
                    serial,
                    location,
                    unit,
                    interval,
                    tolerance,
                    commissioned.isoformat(),
                    optional_text(args.notes),
                    now_iso(),
                ),
            )
        except sqlite3.IntegrityError as exc:
            raise conflict_or_validation(
                exc, f"instrument {code!r} already exists"
            ) from exc
        instrument = get_instrument(store, code)
        _audit(
            store,
            args.actor,
            "instrument_add",
            "instruments",
            int(instrument["id"]),
            code=code,
            kind=kind,
        )
    return {"instrument": instrument_view(store, get_instrument(store, code))}


def instrument_retire(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    with store.write(args.actor):
        instrument = get_instrument(store, args.code)
        if instrument["status"] == "retired":
            raise TransitionError(f"instrument {instrument['code']} is already retired")
        store.conn.execute(
            "UPDATE instruments SET status = 'retired' WHERE id = ?",
            (instrument["id"],),
        )
        _audit(
            store,
            args.actor,
            "retire",
            "instruments",
            int(instrument["id"]),
            code=instrument["code"],
        )
    return {"instrument": instrument_view(store, get_instrument(store, args.code))}


def instrument_show(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    as_of = parse_date(args.as_of, "as-of") if args.as_of else date.today()
    return {
        "instrument": instrument_view(store, get_instrument(store, args.code), as_of)
    }


def instrument_list(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    as_of = parse_date(args.as_of, "as-of") if args.as_of else date.today()
    sql = "SELECT * FROM instruments WHERE 1 = 1"
    params: list[Any] = []
    if args.kind:
        sql += " AND kind = ?"
        params.append(require_choice(args.kind, "kind", INSTRUMENT_KINDS))
    if args.status:
        sql += " AND status = ?"
        params.append(require_choice(args.status, "status", INSTRUMENT_STATUSES))
    if args.location:
        sql += " AND location = ? COLLATE NOCASE"
        params.append(args.location)
    rows = store.all(sql + " ORDER BY code", tuple(params))
    views = [instrument_view(store, row, as_of) for row in rows]
    if args.compliance:
        views = [v for v in views if v["compliance"] == args.compliance]
    return {"instruments": views, "count": len(views)}


def calibrate(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    on = _on(args)
    standard = require_text(args.standard, "standard")
    technician = require_text(args.technician, "technician")
    as_found = parse_scaled(args.as_found_error, "as-found-error", 1000)
    as_left = parse_scaled(args.as_left_error, "as-left-error", 1000)
    with store.write(args.actor):
        instrument = get_instrument(store, args.code)
        if instrument["status"] == "retired":
            raise TransitionError(
                f"instrument {instrument['code']} is retired;"
                " it cannot be calibrated"
            )
        if on < date.fromisoformat(instrument["commissioned_on"]):
            raise ValidationError(
                "calibration date is before the instrument was commissioned"
                f" on {instrument['commissioned_on']}"
            )
        last = _last_calibration(store, int(instrument["id"]))
        if last is not None and on < date.fromisoformat(last["calibrated_on"]):
            raise ValidationError(
                "calibration date is before the previous calibration"
                f" on {last['calibrated_on']}"
            )
        tolerance = int(instrument["tolerance_x1000"])
        if abs(as_left) > tolerance:
            result = "fail"
        elif abs(as_found) > tolerance:
            result = "adjusted"
        else:
            result = "pass"
        due = on + timedelta(days=int(instrument["interval_days"]))
        cursor = store.conn.execute(
            "INSERT INTO calibrations (instrument_id, calibrated_on, due_on,"
            " standard, as_found_x1000, as_left_x1000, result, technician,"
            " certificate, actor, created_at)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                instrument["id"],
                on.isoformat(),
                due.isoformat(),
                standard,
                as_found,
                as_left,
                result,
                technician,
                optional_text(args.certificate),
                args.actor,
                now_iso(),
            ),
        )
        new_status = "quarantined" if result == "fail" else "in_service"
        store.conn.execute(
            "UPDATE instruments SET status = ? WHERE id = ?",
            (new_status, instrument["id"]),
        )
        _audit(
            store,
            args.actor,
            "calibrate",
            "calibrations",
            int(cursor.lastrowid or 0),
            code=instrument["code"],
            result=result,
        )
    view = instrument_view(store, get_instrument(store, args.code), on)
    return {"instrument": view, "result": result, "due_on": due.isoformat()}


def calibration_list(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    sql = (
        "SELECT c.*, i.code AS instrument_code FROM calibrations c"
        " JOIN instruments i ON i.id = c.instrument_id WHERE 1 = 1"
    )
    params: list[Any] = []
    if args.instrument:
        instrument = get_instrument(store, args.instrument)
        sql += " AND c.instrument_id = ?"
        params.append(instrument["id"])
    if args.result:
        sql += " AND c.result = ?"
        params.append(require_choice(args.result, "result", CALIBRATION_RESULTS))
    rows = store.all(sql + " ORDER BY c.calibrated_on, c.id", tuple(params))
    views = [_calibration_view(row) for row in rows]
    return {"calibrations": views, "count": len(views)}


def check_add(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    on = _on(args)
    reference = parse_scaled(args.reference, "reference", 1000)
    measured = parse_scaled(args.measured, "measured", 1000)
    checked_by = require_text(args.checked_by, "checked-by")
    with store.write(args.actor):
        instrument = get_instrument(store, args.code)
        if instrument["status"] == "retired":
            raise TransitionError(
                f"instrument {instrument['code']} is retired;" " it cannot be checked"
            )
        if instrument["status"] == "quarantined":
            raise TransitionError(
                f"instrument {instrument['code']} is quarantined;"
                " only a calibration can return it to service"
            )
        due = _due_on(store, instrument)
        if due is None:
            raise TransitionError(
                f"instrument {instrument['code']} has no current"
                " calibration; calibrate it before verification checks"
            )
        if on > date.fromisoformat(due):
            raise TransitionError(
                f"instrument {instrument['code']} calibration expired"
                f" on {due}; a check cannot extend it, calibrate instead"
            )
        deviation = measured - reference
        within = abs(deviation) <= int(instrument["tolerance_x1000"])
        cursor = store.conn.execute(
            "INSERT INTO instrument_checks (instrument_id, checked_on,"
            " reference_x1000, measured_x1000, deviation_x1000,"
            " within_tolerance, checked_by, actor, created_at)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                instrument["id"],
                on.isoformat(),
                reference,
                measured,
                deviation,
                1 if within else 0,
                checked_by,
                args.actor,
                now_iso(),
            ),
        )
        if not within:
            store.conn.execute(
                "UPDATE instruments SET status = 'quarantined' WHERE id = ?",
                (instrument["id"],),
            )
        _audit(
            store,
            args.actor,
            "check",
            "instrument_checks",
            int(cursor.lastrowid or 0),
            code=instrument["code"],
            within_tolerance=within,
        )
        check_id = int(cursor.lastrowid or 0)
    row = store.one(
        "SELECT c.*, i.code AS instrument_code FROM instrument_checks c"
        " JOIN instruments i ON i.id = c.instrument_id WHERE c.id = ?",
        (check_id,),
    )
    if row is None:  # pragma: no cover - the row was just inserted
        raise NotFoundError(f"instrument check {check_id} not found")
    return {
        "check": _check_view(row),
        "instrument": instrument_view(store, get_instrument(store, args.code), on),
    }


def check_list(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    sql = (
        "SELECT c.*, i.code AS instrument_code FROM instrument_checks c"
        " JOIN instruments i ON i.id = c.instrument_id WHERE 1 = 1"
    )
    params: list[Any] = []
    if args.instrument:
        instrument = get_instrument(store, args.instrument)
        sql += " AND c.instrument_id = ?"
        params.append(instrument["id"])
    if args.failed_only:
        sql += " AND c.within_tolerance = 0"
    rows = store.all(sql + " ORDER BY c.checked_on, c.id", tuple(params))
    views = [_check_view(row) for row in rows]
    return {"checks": views, "count": len(views)}


def overdue_list(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    as_of = parse_date(args.as_of, "as-of") if args.as_of else date.today()
    views = [
        instrument_view(store, row, as_of)
        for row in store.all(
            "SELECT * FROM instruments WHERE status != 'retired' ORDER BY code"
        )
    ]
    attention = [
        v
        for v in views
        if v["compliance"] in ("overdue", "due_soon", "never_calibrated", "quarantined")
    ]
    attention.sort(key=lambda v: (-int(v["overdue_days"]), str(v["code"])))
    return {
        "as_of": as_of.isoformat(),
        "instruments": attention,
        "count": len(attention),
    }


def calibration_report(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    as_of = parse_date(args.as_of, "as-of") if args.as_of else date.today()
    views = [
        instrument_view(store, row, as_of)
        for row in store.all("SELECT * FROM instruments ORDER BY code")
    ]
    active = [v for v in views if v["status"] != "retired"]
    current = [v for v in active if v["compliance"] in ("current", "due_soon")]
    by_kind: dict[str, dict[str, int]] = {}
    for view in views:
        bucket = by_kind.setdefault(
            str(view["kind"]), {"instruments": 0, "current": 0, "overdue": 0}
        )
        bucket["instruments"] += 1
        if view["compliance"] in ("current", "due_soon"):
            bucket["current"] += 1
        if view["compliance"] == "overdue":
            bucket["overdue"] += 1
    results = {
        str(row["result"]): int(row["n"])
        for row in store.all(
            "SELECT result, COUNT(*) AS n FROM calibrations GROUP BY result"
        )
    }
    total_checks = int(store.scalar("SELECT COUNT(*) FROM instrument_checks"))
    failed_checks = int(
        store.scalar(
            "SELECT COUNT(*) FROM instrument_checks WHERE within_tolerance = 0"
        )
    )
    return {
        "as_of": as_of.isoformat(),
        "instruments": len(views),
        "active": len(active),
        "current": len(current),
        "compliance_percent": percent(len(current), len(active)),
        "overdue": sum(1 for v in active if v["compliance"] == "overdue"),
        "due_soon": sum(1 for v in active if v["compliance"] == "due_soon"),
        "quarantined": sum(1 for v in active if v["status"] == "quarantined"),
        "never_calibrated": sum(
            1 for v in active if v["compliance"] == "never_calibrated"
        ),
        "by_kind": by_kind,
        "calibration_results": results,
        "checks": total_checks,
        "failed_checks": failed_checks,
        "check_pass_percent": percent(total_checks - failed_checks, total_checks),
    }


def register(sub: argparse._SubParsersAction[Any]) -> None:
    cal = sub.add_parser(
        "calibration", help="instrument calibration and verification"
    ).add_subparsers(dest="calibration_command", required=True)

    p = cal.add_parser("instrument-add", help="register an instrument")
    p.add_argument("code")
    p.add_argument("--name", required=True)
    p.add_argument("--kind", required=True, choices=INSTRUMENT_KINDS)
    p.add_argument("--serial-no", required=True)
    p.add_argument("--location", required=True)
    p.add_argument("--unit", required=True)
    p.add_argument("--interval-days", type=int, required=True)
    p.add_argument("--tolerance", required=True)
    p.add_argument("--commissioned")
    p.add_argument("--notes")
    p.set_defaults(handler=instrument_add)

    p = cal.add_parser("instrument-retire", help="retire an instrument")
    p.add_argument("code")
    p.set_defaults(handler=instrument_retire)

    p = cal.add_parser("instrument-show", help="show an instrument")
    p.add_argument("code")
    p.add_argument("--as-of")
    p.set_defaults(handler=instrument_show)

    p = cal.add_parser("instruments", help="list instruments")
    p.add_argument("--kind")
    p.add_argument("--status")
    p.add_argument("--location")
    p.add_argument("--compliance")
    p.add_argument("--as-of")
    p.set_defaults(handler=instrument_list)

    p = cal.add_parser("calibrate", help="record a calibration")
    p.add_argument("code")
    p.add_argument("--standard", required=True)
    p.add_argument("--as-found-error", required=True)
    p.add_argument("--as-left-error", required=True)
    p.add_argument("--technician", required=True)
    p.add_argument("--certificate")
    p.add_argument("--on")
    p.set_defaults(handler=calibrate)

    p = cal.add_parser("calibrations", help="list calibrations")
    p.add_argument("--instrument")
    p.add_argument("--result")
    p.set_defaults(handler=calibration_list)

    p = cal.add_parser("check", help="record a verification check")
    p.add_argument("code")
    p.add_argument("--reference", required=True)
    p.add_argument("--measured", required=True)
    p.add_argument("--checked-by", required=True)
    p.add_argument("--on")
    p.set_defaults(handler=check_add)

    p = cal.add_parser("checks", help="list verification checks")
    p.add_argument("--instrument")
    p.add_argument("--failed-only", action="store_true")
    p.set_defaults(handler=check_list)

    p = cal.add_parser("overdue", help="instruments needing attention")
    p.add_argument("--as-of")
    p.set_defaults(handler=overdue_list)

    p = cal.add_parser("report", help="calibration compliance totals")
    p.add_argument("--as-of")
    p.set_defaults(handler=calibration_report)
