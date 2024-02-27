"""Dissolved oxygen: readings, pickup events and inert-gas work.

Oxygen is the cellar's quiet tax. A white wine leaves the press
near saturation, and every racking, transfer and filtration either
keeps the air out or pays for it in browning, flattened aroma and
sulfur dioxide spent mopping up afterwards. Bottling QC already
judges the finished run against a 1.00 mg/L ceiling; this module
records how the wine got there, so a high bottling number can be
traced to the operation that let the air in.

* Readings are point measurements on a lot, in a stated context
  (tank, barrel, racking, transfer, bottling line), judged from
  the number itself: at most 0.50 mg/L is ``protected``, up to
  the 1.00 mg/L bottling ceiling is ``watch``, up to 2.50 mg/L
  is ``elevated``, above that ``excessive``. The verdict is
  computed, never typed in. When the sample temperature is
  recorded the reading also reports percent saturation against
  the standard solubility curve, because 2 mg/L in a cold tank
  and 2 mg/L in a warm one are different fractions of what the
  wine could hold. A mistaken reading is voided with a reason,
  and the lot's state re-derives from the previous reading.
* Pickup events are the operations that move wine -- racking,
  transfer, filtration, pumping, barrel topping, bottling --
  optionally bracketed by the readings taken before and after.
  Pickup is derived (after minus before) and judged: at most
  0.20 mg/L is ``minimal``, up to 0.50 ``moderate``, above that
  ``severe``. The bracketing readings must belong to the lot,
  still stand, and actually bracket the operation date; an
  after-reading below the before-reading is refused, since
  moving wine does not remove oxygen -- that is a treatment,
  recorded as one. Whether the operation ran under inert gas
  is recorded with the gas named, and the two must agree: a
  protected transfer names its gas, an unprotected one cannot
  claim one.
* Treatments are the deliberate removals: sparging, blanketing,
  headspace flushing, vacuum degassing and membrane contact,
  planned against a lot and optionally anchored to the reading
  that condemned it. Gas kinds must name their gas and the
  mechanical kinds must not; each kind carries a duration cap,
  because an afternoon of sparging strips aroma along with
  oxygen. Planning a treatment on a lot whose latest reading is
  already protected needs an override reason -- the gas would
  be spent proving a number that already holds. Completion may
  cite the verifying reading, which must belong to the lot and
  postdate the plan; whether the target was met is derived
  from it, never asserted.
* A lot's oxygen state is derived, never stored: the latest
  recorded reading's verdict, ``treated_unverified`` when a
  finished treatment postdates that reading (degassed is not
  the same as proven), or ``unmeasured``. Bottled and archived
  lots can neither be measured, moved nor treated here: once
  the wine is in glass its oxygen story belongs to bottling QC.
"""

from __future__ import annotations

import argparse
import sqlite3
from datetime import date
from typing import Any

from caskly.cellar import get_lot
from caskly.common import entity_auditor, litres, on_date, resolve_ref
from caskly.errors import (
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

CONTEXTS = ("tank", "barrel", "racking", "transfer", "bottling", "other")
VERDICTS = ("protected", "watch", "elevated", "excessive")
READING_STATUSES = ("recorded", "void")
OPERATIONS = (
    "racking",
    "transfer",
    "filtration",
    "pumping",
    "barrel_topping",
    "bottling",
    "other",
)
PICKUP_VERDICTS = ("minimal", "moderate", "severe")
EVENT_STATUSES = ("recorded", "void")
GASES = ("nitrogen", "argon", "co2", "mixed")
TREATMENT_KINDS = (
    "sparging",
    "blanketing",
    "headspace_flush",
    "vacuum_degas",
    "membrane_contact",
)
GAS_KINDS = ("sparging", "blanketing", "headspace_flush")
TREATMENT_STATUSES = ("planned", "done", "cancelled")
OXYGEN_STATES = (
    "protected",
    "watch",
    "elevated",
    "excessive",
    "treated_unverified",
    "unmeasured",
)
CLOSED_LOT_STATUSES = ("bottled", "archived")
REPORT_LOT_STATUSES = ("ageing", "ready")

# Reading verdict bands in centi-mg/L. The watch ceiling is the
# same 1.00 mg/L bottling QC enforces, so a lot in watch is one
# careless transfer from failing at the filler.
PROTECTED_MAX_CENTI = 50
WATCH_MAX_CENTI = 100
ELEVATED_MAX_CENTI = 250
DO_MAX_CENTI = 2000
TEMP_MIN_DECI_C = -50
TEMP_MAX_DECI_C = 400
# Pickup bands in centi-mg/L gained across one operation.
PICKUP_MINIMAL_MAX_CENTI = 20
PICKUP_MODERATE_MAX_CENTI = 50
# Duration caps in minutes. Sparging and membrane contact strip
# volatiles as they strip oxygen, so their caps are the tight
# ones; a blanket is only a gas cap over still wine.
DURATION_CAPS_MINUTES = {
    "sparging": 240,
    "blanketing": 1440,
    "headspace_flush": 120,
    "vacuum_degas": 480,
    "membrane_contact": 480,
}
# A sparge longer than this on any lot is flagged in the view as
# aroma-stripping risk, cap or no cap.
STRIPPING_RISK_MINUTES = 60

_audit = entity_auditor("oxygen")


def do_verdict(do_centi: int) -> str:
    """Verdict band for a dissolved-oxygen reading, centi-mg/L."""
    if do_centi <= PROTECTED_MAX_CENTI:
        return "protected"
    if do_centi <= WATCH_MAX_CENTI:
        return "watch"
    if do_centi <= ELEVATED_MAX_CENTI:
        return "elevated"
    return "excessive"


def pickup_verdict(pickup_centi: int) -> str:
    """Verdict band for oxygen gained across one operation."""
    if pickup_centi <= PICKUP_MINIMAL_MAX_CENTI:
        return "minimal"
    if pickup_centi <= PICKUP_MODERATE_MAX_CENTI:
        return "moderate"
    return "severe"


def saturation_mg_l(temp_deci_c: int) -> float:
    """Oxygen solubility in water at a temperature, mg/L.

    The standard APHA polynomial fit; wine holds a little less
    than water, so the percent saturation derived from it is a
    guide for comparing readings, not a laboratory claim.
    """
    temp = temp_deci_c / 10
    return 14.652 - 0.41022 * temp + 0.007991 * temp**2 - 0.000077774 * temp**3


def _money(value: str | None, field: str) -> int | None:
    if not value:
        return None
    cents = parse_money(value, field)
    if cents < 0:
        raise ValidationError(f"{field} must not be negative")
    return cents


def _do_centi(value: str | None, field: str = "do-mg-l") -> int | None:
    if value is None:
        return None
    return parse_scaled(value, field, 100, minimum=0, maximum=DO_MAX_CENTI)


def _require_open_lot(lot: sqlite3.Row, action: str) -> None:
    if lot["status"] in CLOSED_LOT_STATUSES:
        raise TransitionError(
            f"lot {lot['code']} is {lot['status']}; it cannot be {action}"
        )


_READING_SELECT = (
    "SELECT r.*, l.code AS lot_code, l.status AS lot_status"
    " FROM oxygen_readings r JOIN wine_lots l ON l.id = r.lot_id"
)
_EVENT_SELECT = (
    "SELECT e.*, l.code AS lot_code, l.status AS lot_status,"
    " b.code AS before_code, a.code AS after_code,"
    " b.do_centi_mg_l AS before_do_centi,"
    " a.do_centi_mg_l AS after_do_centi"
    " FROM oxygen_events e JOIN wine_lots l ON l.id = e.lot_id"
    " LEFT JOIN oxygen_readings b ON b.id = e.before_reading_id"
    " LEFT JOIN oxygen_readings a ON a.id = e.after_reading_id"
)
_TREATMENT_SELECT = (
    "SELECT t.*, l.code AS lot_code, l.status AS lot_status,"
    " l.style AS lot_style, l.volume_ml AS lot_volume_ml,"
    " r.code AS reading_code, r.do_centi_mg_l AS reading_do_centi,"
    " v.code AS result_code, v.do_centi_mg_l AS result_do_centi"
    " FROM oxygen_treatments t JOIN wine_lots l ON l.id = t.lot_id"
    " LEFT JOIN oxygen_readings r ON r.id = t.reading_id"
    " LEFT JOIN oxygen_readings v ON v.id = t.result_reading_id"
)


def get_reading(store: Store, ref: str) -> sqlite3.Row:
    return resolve_ref(store, _READING_SELECT, ref, "oxygen reading", key="r.code")


def get_event(store: Store, ref: str) -> sqlite3.Row:
    return resolve_ref(store, _EVENT_SELECT, ref, "oxygen event", key="e.code")


def get_treatment(store: Store, ref: str) -> sqlite3.Row:
    return resolve_ref(store, _TREATMENT_SELECT, ref, "oxygen treatment", key="t.code")


def _latest_reading(store: Store, lot_id: int) -> sqlite3.Row | None:
    return store.one(
        _READING_SELECT + " WHERE r.lot_id = ? AND r.status = 'recorded'"
        " ORDER BY r.measured_on DESC, r.id DESC LIMIT 1",
        (lot_id,),
    )


def _previous_reading(store: Store, lot_id: int, before_id: int) -> sqlite3.Row | None:
    return store.one(
        _READING_SELECT + " WHERE r.lot_id = ? AND r.status = 'recorded' AND r.id != ?"
        " ORDER BY r.measured_on DESC, r.id DESC LIMIT 1",
        (lot_id, before_id),
    )


def _latest_done_treatment(store: Store, lot_id: int) -> sqlite3.Row | None:
    return store.one(
        _TREATMENT_SELECT + " WHERE t.lot_id = ? AND t.status = 'done'"
        " ORDER BY t.done_on DESC, t.id DESC LIMIT 1",
        (lot_id,),
    )


def oxygen_state(store: Store, lot_id: int) -> dict[str, Any]:
    """Derive a lot's oxygen state from readings and treatments."""
    latest = _latest_reading(store, lot_id)
    latest_done = _latest_done_treatment(store, lot_id)
    if latest_done is not None and (
        latest is None or str(latest_done["done_on"]) > str(latest["measured_on"])
    ):
        state = "treated_unverified"
    elif latest is not None:
        state = str(latest["verdict"])
    else:
        state = "unmeasured"
    trend_centi: int | None = None
    if latest is not None:
        previous = _previous_reading(store, lot_id, int(latest["id"]))
        if previous is not None:
            trend_centi = int(latest["do_centi_mg_l"]) - int(previous["do_centi_mg_l"])
    return {
        "state": state,
        "latest_reading": None if latest is None else reading_view(latest),
        "latest_treatment": (
            None if latest_done is None else treatment_view(latest_done)
        ),
        "trend_mg_l": (
            None if trend_centi is None else format_scaled(trend_centi, 100)
        ),
    }


def reading_view(row: sqlite3.Row) -> dict[str, Any]:
    data = row_dict(row) or {}
    data.pop("lot_status", None)
    do_centi = int(data.pop("do_centi_mg_l"))
    data["do_mg_l"] = format_scaled(do_centi, 100)
    temp = data.pop("temp_deci_c")
    data["temp_c"] = None if temp is None else format_scaled(int(temp), 10)
    if temp is not None:
        saturation = saturation_mg_l(int(temp))
        data["saturation_mg_l"] = round(saturation, 2)
        data["percent_saturation"] = round(do_centi / 100 / saturation * 100, 1)
    else:
        data["saturation_mg_l"] = None
        data["percent_saturation"] = None
    data["headroom_to_bottling_limit_mg_l"] = format_scaled(
        WATCH_MAX_CENTI - do_centi, 100
    )
    return data


def event_view(row: sqlite3.Row) -> dict[str, Any]:
    data = row_dict(row) or {}
    data.pop("lot_status", None)
    before = data.pop("before_do_centi")
    after = data.pop("after_do_centi")
    data["before_do_mg_l"] = None if before is None else format_scaled(int(before), 100)
    data["after_do_mg_l"] = None if after is None else format_scaled(int(after), 100)
    if before is not None and after is not None:
        pickup = int(after) - int(before)
        data["pickup_mg_l"] = format_scaled(pickup, 100)
        data["pickup_verdict"] = pickup_verdict(pickup)
    else:
        data["pickup_mg_l"] = None
        data["pickup_verdict"] = None
    data["protected"] = bool(data["protected"])
    return data


def treatment_view(row: sqlite3.Row) -> dict[str, Any]:
    data = row_dict(row) or {}
    lot_volume_ml = int(data.pop("lot_volume_ml"))
    data.pop("lot_status", None)
    data.pop("lot_style", None)
    target = data.pop("target_do_centi_mg_l")
    data["target_do_mg_l"] = None if target is None else format_scaled(int(target), 100)
    reading_do = data.pop("reading_do_centi")
    result_do = data.pop("result_do_centi")
    data["reading_do_mg_l"] = (
        None if reading_do is None else format_scaled(int(reading_do), 100)
    )
    data["result_do_mg_l"] = (
        None if result_do is None else format_scaled(int(result_do), 100)
    )
    data["reduction_mg_l"] = (
        format_scaled(int(reading_do) - int(result_do), 100)
        if reading_do is not None and result_do is not None
        else None
    )
    data["target_met"] = (
        int(result_do) <= int(target)
        if target is not None and result_do is not None
        else None
    )
    budget = data.pop("budget_cents")
    actual = data.pop("actual_cost_cents")
    data["budget"] = None if budget is None else format_money(int(budget))
    data["actual_cost"] = None if actual is None else format_money(int(actual))
    data["variance"] = (
        format_money(int(actual) - int(budget))
        if budget is not None and actual is not None
        else None
    )
    data["cost_per_litre"] = (
        format_money(int(actual) * 1000 // lot_volume_ml)
        if actual is not None and lot_volume_ml
        else None
    )
    data["stripping_risk"] = (
        data["kind"] == "sparging"
        and int(data["duration_minutes"]) > STRIPPING_RISK_MINUTES
    )
    if data["status"] == "planned" and data.get("due_on"):
        data["overdue"] = str(data["due_on"]) < date.today().isoformat()
    else:
        data["overdue"] = False
    return data


def _check_reading_anchor(reading: sqlite3.Row, lot: sqlite3.Row, role: str) -> None:
    if int(reading["lot_id"]) != int(lot["id"]):
        raise ValidationError(
            f"{role} reading {reading['code']} belongs to lot"
            f" {reading['lot_code']}, not {lot['code']}"
        )
    if reading["status"] == "void":
        raise TransitionError(
            f"{role} reading {reading['code']} is void; it cannot" " anchor oxygen work"
        )


def add_reading(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    code = require_code(args.code)
    lot = get_lot(store, args.lot)
    _require_open_lot(lot, "oxygen-measured")
    context = require_choice(args.context, "context", CONTEXTS)
    do_centi = _do_centi(args.do_mg_l)
    if do_centi is None:
        raise ValidationError("a reading needs --do-mg-l")
    temp = (
        None
        if args.temp_c is None
        else parse_scaled(
            args.temp_c,
            "temp-c",
            10,
            minimum=TEMP_MIN_DECI_C,
            maximum=TEMP_MAX_DECI_C,
        )
    )
    measured_on = on_date(args)
    verdict = do_verdict(do_centi)
    duplicate = store.one(
        "SELECT code FROM oxygen_readings WHERE lot_id = ?"
        " AND measured_on = ? AND context = ? AND do_centi_mg_l = ?"
        " AND status = 'recorded'",
        (int(lot["id"]), measured_on.isoformat(), context, do_centi),
    )
    if duplicate is not None:
        raise ValidationError(
            f"reading {duplicate['code']} already records"
            f" {format_scaled(do_centi, 100)} mg/L for lot"
            f" {lot['code']} in {context} on"
            f" {measured_on.isoformat()}; void it to correct it"
        )
    with store.write(args.actor):
        try:
            cur = store.conn.execute(
                "INSERT INTO oxygen_readings (code, lot_id,"
                " measured_on, context, do_centi_mg_l, temp_deci_c,"
                " verdict, instrument, notes, created_at)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    code,
                    int(lot["id"]),
                    measured_on.isoformat(),
                    context,
                    do_centi,
                    temp,
                    verdict,
                    optional_text(args.instrument, max_len=200),
                    optional_text(args.notes),
                    now_iso(),
                ),
            )
        except sqlite3.IntegrityError as exc:
            raise conflict_or_validation(
                exc, f"oxygen reading {code} already exists"
            ) from exc
        _audit(
            store,
            args.actor,
            "reading.add",
            "oxygen_readings",
            int(cur.lastrowid or 0),
            code=code,
            lot=lot["code"],
            context=context,
            do_mg_l=format_scaled(do_centi, 100),
            verdict=verdict,
        )
    return {
        "reading": reading_view(get_reading(store, code)),
        "state": oxygen_state(store, int(lot["id"]))["state"],
    }


def void_reading(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    row = get_reading(store, args.code)
    if row["status"] == "void":
        raise TransitionError(f"oxygen reading {row['code']} is already void")
    reason = require_text(args.reason, "reason")
    with store.write(args.actor):
        store.conn.execute(
            "UPDATE oxygen_readings SET status = 'void',"
            " void_reason = ? WHERE id = ?",
            (reason, int(row["id"])),
        )
        _audit(
            store,
            args.actor,
            "reading.void",
            "oxygen_readings",
            int(row["id"]),
            code=row["code"],
            lot=row["lot_code"],
            reason=reason,
        )
    return {
        "reading": reading_view(get_reading(store, args.code)),
        "state": oxygen_state(store, int(row["lot_id"]))["state"],
    }


def list_readings(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    sql = _READING_SELECT + " WHERE 1 = 1"
    params: list[Any] = []
    if args.lot:
        sql += " AND r.lot_id = ?"
        params.append(int(get_lot(store, args.lot)["id"]))
    if args.context:
        sql += " AND r.context = ?"
        params.append(require_choice(args.context, "context", CONTEXTS))
    if args.verdict:
        sql += " AND r.verdict = ?"
        params.append(require_choice(args.verdict, "verdict", VERDICTS))
    if not args.include_void:
        sql += " AND r.status = 'recorded'"
    rows = store.all(sql + " ORDER BY r.measured_on DESC, r.id DESC", tuple(params))
    return {"readings": [reading_view(row) for row in rows]}


def add_event(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    code = require_code(args.code)
    lot = get_lot(store, args.lot)
    _require_open_lot(lot, "moved for oxygen tracking")
    operation = require_choice(args.operation, "operation", OPERATIONS)
    occurred_on = on_date(args)
    protected = bool(args.protected)
    gas = require_choice(args.gas, "gas", GASES) if args.gas else None
    if protected and gas is None:
        raise ValidationError(
            "a protected operation names its gas (--gas nitrogen,"
            " argon, co2 or mixed)"
        )
    if not protected and gas is not None:
        raise ValidationError(
            "an unprotected operation cannot claim a gas; drop"
            " --gas or record --protected"
        )
    before: sqlite3.Row | None = None
    after: sqlite3.Row | None = None
    if args.before:
        before = get_reading(store, args.before)
        _check_reading_anchor(before, lot, "before")
        if str(before["measured_on"]) > occurred_on.isoformat():
            raise ValidationError(
                f"before reading {before['code']} was measured"
                f" {before['measured_on']}, after the operation on"
                f" {occurred_on.isoformat()}"
            )
    if args.after:
        after = get_reading(store, args.after)
        _check_reading_anchor(after, lot, "after")
        if str(after["measured_on"]) < occurred_on.isoformat():
            raise ValidationError(
                f"after reading {after['code']} was measured"
                f" {after['measured_on']}, before the operation on"
                f" {occurred_on.isoformat()}"
            )
    if before is not None and after is not None:
        if int(before["id"]) == int(after["id"]):
            raise ValidationError("the same reading cannot bracket an operation")
        pickup = int(after["do_centi_mg_l"]) - int(before["do_centi_mg_l"])
        if pickup < 0:
            raise ValidationError(
                f"oxygen fell from"
                f" {format_scaled(int(before['do_centi_mg_l']), 100)}"
                f" to {format_scaled(int(after['do_centi_mg_l']), 100)}"
                " mg/L across the operation; moving wine does not"
                " remove oxygen -- record a treatment instead"
            )
    with store.write(args.actor):
        try:
            cur = store.conn.execute(
                "INSERT INTO oxygen_events (code, lot_id,"
                " occurred_on, operation, protected, gas,"
                " before_reading_id, after_reading_id, notes,"
                " created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    code,
                    int(lot["id"]),
                    occurred_on.isoformat(),
                    operation,
                    int(protected),
                    gas,
                    None if before is None else int(before["id"]),
                    None if after is None else int(after["id"]),
                    optional_text(args.notes),
                    now_iso(),
                ),
            )
        except sqlite3.IntegrityError as exc:
            raise conflict_or_validation(
                exc, f"oxygen event {code} already exists"
            ) from exc
        _audit(
            store,
            args.actor,
            "event.add",
            "oxygen_events",
            int(cur.lastrowid or 0),
            code=code,
            lot=lot["code"],
            operation=operation,
            protected=protected,
            gas=gas,
            pickup_mg_l=(
                format_scaled(
                    int(after["do_centi_mg_l"]) - int(before["do_centi_mg_l"]),
                    100,
                )
                if before is not None and after is not None
                else None
            ),
        )
    return {"event": event_view(get_event(store, code))}


def void_event(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    row = get_event(store, args.code)
    if row["status"] == "void":
        raise TransitionError(f"oxygen event {row['code']} is already void")
    reason = require_text(args.reason, "reason")
    with store.write(args.actor):
        store.conn.execute(
            "UPDATE oxygen_events SET status = 'void'," " void_reason = ? WHERE id = ?",
            (reason, int(row["id"])),
        )
        _audit(
            store,
            args.actor,
            "event.void",
            "oxygen_events",
            int(row["id"]),
            code=row["code"],
            lot=row["lot_code"],
            reason=reason,
        )
    return {"event": event_view(get_event(store, args.code))}


def list_events(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    sql = _EVENT_SELECT + " WHERE 1 = 1"
    params: list[Any] = []
    if args.lot:
        sql += " AND e.lot_id = ?"
        params.append(int(get_lot(store, args.lot)["id"]))
    if args.operation:
        sql += " AND e.operation = ?"
        params.append(require_choice(args.operation, "operation", OPERATIONS))
    if args.protected is not None:
        sql += " AND e.protected = ?"
        params.append(int(bool(args.protected)))
    if not args.include_void:
        sql += " AND e.status = 'recorded'"
    rows = store.all(sql + " ORDER BY e.occurred_on DESC, e.id DESC", tuple(params))
    return {"events": [event_view(row) for row in rows]}


def plan_treatment(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    code = require_code(args.code)
    lot = get_lot(store, args.lot)
    _require_open_lot(lot, "oxygen-treated")
    kind = require_choice(args.kind, "kind", TREATMENT_KINDS)
    gas = require_choice(args.gas, "gas", GASES) if args.gas else None
    if kind in GAS_KINDS and gas is None:
        raise ValidationError(f"{kind} names its gas (--gas)")
    if kind not in GAS_KINDS and gas is not None:
        raise ValidationError(f"{kind} is mechanical and uses no gas; drop --gas")
    duration = require_int(
        args.duration_minutes,
        "duration-minutes",
        minimum=1,
        maximum=DURATION_CAPS_MINUTES[kind],
    )
    target = _do_centi(args.target_do_mg_l, "target-do-mg-l")
    reading_id: int | None = None
    if args.reading:
        reading = get_reading(store, args.reading)
        _check_reading_anchor(reading, lot, "anchor")
        reading_id = int(reading["id"])
    override = optional_text(args.override_reason, max_len=500)
    latest = _latest_reading(store, int(lot["id"]))
    if latest is not None and latest["verdict"] == "protected" and not override:
        raise ValidationError(
            f"lot {lot['code']} last measured"
            f" {format_scaled(int(latest['do_centi_mg_l']), 100)}"
            " mg/L, already protected; record --override-reason"
            " if the treatment is intended anyway"
        )
    planned_on = on_date(args)
    due_on = parse_date(args.due, "due") if args.due else None
    if due_on is not None and due_on < planned_on:
        raise ValidationError("due date must not be before the planned date")
    budget = _money(args.budget, "budget")
    with store.write(args.actor):
        try:
            cur = store.conn.execute(
                "INSERT INTO oxygen_treatments (code, lot_id,"
                " reading_id, kind, gas, planned_on, due_on,"
                " duration_minutes, target_do_centi_mg_l,"
                " budget_cents, override_reason, contractor, notes,"
                " created_at)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    code,
                    int(lot["id"]),
                    reading_id,
                    kind,
                    gas,
                    planned_on.isoformat(),
                    due_on.isoformat() if due_on else None,
                    duration,
                    target,
                    budget,
                    override,
                    optional_text(args.contractor, max_len=200),
                    optional_text(args.notes),
                    now_iso(),
                ),
            )
        except sqlite3.IntegrityError as exc:
            raise conflict_or_validation(
                exc, f"oxygen treatment {code} already exists"
            ) from exc
        _audit(
            store,
            args.actor,
            "treat.plan",
            "oxygen_treatments",
            int(cur.lastrowid or 0),
            code=code,
            lot=lot["code"],
            kind=kind,
            gas=gas,
            duration_minutes=duration,
            override_reason=override or None,
        )
    return {"treatment": treatment_view(get_treatment(store, code))}


def complete_treatment(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    row = get_treatment(store, args.code)
    if row["status"] != "planned":
        raise TransitionError(
            f"treatment {row['code']} is {row['status']}, not planned"
        )
    lot = get_lot(store, str(row["lot_code"]))
    _require_open_lot(lot, "oxygen-treated")
    done_on = on_date(args)
    if done_on < parse_date(str(row["planned_on"])):
        raise ValidationError("completion must not predate planning")
    result_id: int | None = None
    if args.result_reading:
        result = get_reading(store, args.result_reading)
        _check_reading_anchor(result, lot, "result")
        if str(result["measured_on"]) < str(row["planned_on"]):
            raise ValidationError(
                f"result reading {result['code']} was measured"
                f" {result['measured_on']}, before the treatment was"
                f" planned on {row['planned_on']}; it cannot verify it"
            )
        result_id = int(result["id"])
    actual = _money(args.actual_cost, "actual-cost")
    if actual is None:
        actual = row["budget_cents"]
    with store.write(args.actor):
        store.conn.execute(
            "UPDATE oxygen_treatments SET status = 'done',"
            " done_on = ?, actual_cost_cents = ?,"
            " result_reading_id = ? WHERE id = ?",
            (done_on.isoformat(), actual, result_id, int(row["id"])),
        )
        _audit(
            store,
            args.actor,
            "treat.done",
            "oxygen_treatments",
            int(row["id"]),
            code=row["code"],
            lot=row["lot_code"],
            kind=row["kind"],
            actual_cost_cents=actual,
            result_reading=args.result_reading,
        )
    return {
        "treatment": treatment_view(get_treatment(store, args.code)),
        "state": oxygen_state(store, int(row["lot_id"]))["state"],
    }


def cancel_treatment(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    row = get_treatment(store, args.code)
    if row["status"] != "planned":
        raise TransitionError(
            f"treatment {row['code']} is {row['status']}, not planned"
        )
    reason = require_text(args.reason, "reason")
    with store.write(args.actor):
        store.conn.execute(
            "UPDATE oxygen_treatments SET status = 'cancelled',"
            " cancel_reason = ? WHERE id = ?",
            (reason, int(row["id"])),
        )
        _audit(
            store,
            args.actor,
            "treat.cancel",
            "oxygen_treatments",
            int(row["id"]),
            code=row["code"],
            lot=row["lot_code"],
            reason=reason,
        )
    return {"treatment": treatment_view(get_treatment(store, args.code))}


def list_treatments(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    sql = _TREATMENT_SELECT + " WHERE 1 = 1"
    params: list[Any] = []
    if args.lot:
        sql += " AND t.lot_id = ?"
        params.append(int(get_lot(store, args.lot)["id"]))
    if args.kind:
        sql += " AND t.kind = ?"
        params.append(require_choice(args.kind, "kind", TREATMENT_KINDS))
    if args.status:
        sql += " AND t.status = ?"
        params.append(require_choice(args.status, "status", TREATMENT_STATUSES))
    rows = store.all(sql + " ORDER BY t.planned_on DESC, t.id DESC", tuple(params))
    return {"treatments": [treatment_view(row) for row in rows]}


def _lot_pickup(store: Store, lot_id: int) -> tuple[int, int, int]:
    """(bracketed events, total pickup centi, severe events)."""
    row = store.one(
        "SELECT COUNT(*) AS bracketed,"
        " COALESCE(SUM(a.do_centi_mg_l - b.do_centi_mg_l), 0)"
        "   AS pickup,"
        " SUM(CASE WHEN a.do_centi_mg_l - b.do_centi_mg_l > ?"
        "     THEN 1 ELSE 0 END) AS severe"
        " FROM oxygen_events e"
        " JOIN oxygen_readings b ON b.id = e.before_reading_id"
        " JOIN oxygen_readings a ON a.id = e.after_reading_id"
        " WHERE e.lot_id = ? AND e.status = 'recorded'"
        " AND b.status = 'recorded' AND a.status = 'recorded'",
        (PICKUP_MODERATE_MAX_CENTI, lot_id),
    )
    if row is None:  # pragma: no cover - aggregate always returns
        return 0, 0, 0
    return int(row["bracketed"]), int(row["pickup"]), int(row["severe"] or 0)


def _lot_spend(store: Store, lot_id: int) -> tuple[int, int]:
    spend = store.scalar(
        "SELECT COALESCE(SUM(actual_cost_cents), 0)"
        " FROM oxygen_treatments WHERE lot_id = ? AND status = 'done'",
        (lot_id,),
    )
    planned = store.scalar(
        "SELECT COALESCE(SUM(budget_cents), 0)"
        " FROM oxygen_treatments WHERE lot_id = ? AND status = 'planned'",
        (lot_id,),
    )
    return int(spend or 0), int(planned or 0)


def show_lot(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    lot = get_lot(store, args.lot)
    state = oxygen_state(store, int(lot["id"]))
    readings = [
        reading_view(row)
        for row in store.all(
            _READING_SELECT + " WHERE r.lot_id = ? AND r.status = 'recorded'"
            " ORDER BY r.measured_on DESC, r.id DESC",
            (int(lot["id"]),),
        )
    ]
    events = [
        event_view(row)
        for row in store.all(
            _EVENT_SELECT + " WHERE e.lot_id = ? AND e.status = 'recorded'"
            " ORDER BY e.occurred_on DESC, e.id DESC",
            (int(lot["id"]),),
        )
    ]
    treatments = [
        treatment_view(row)
        for row in store.all(
            _TREATMENT_SELECT
            + " WHERE t.lot_id = ? ORDER BY t.planned_on DESC, t.id DESC",
            (int(lot["id"]),),
        )
    ]
    bracketed, pickup_centi, severe = _lot_pickup(store, int(lot["id"]))
    spend, planned_budget = _lot_spend(store, int(lot["id"]))
    volume_ml = int(lot["volume_ml"])
    return {
        "lot": {
            "code": lot["code"],
            "name": lot["name"],
            "vintage": int(lot["vintage"]),
            "style": lot["style"],
            "status": lot["status"],
            "volume_l": litres(volume_ml),
            "variety_name": lot["variety_name"],
        },
        "state": state["state"],
        "latest_reading": state["latest_reading"],
        "latest_treatment": state["latest_treatment"],
        "trend_mg_l": state["trend_mg_l"],
        "readings": readings,
        "readings_recorded": len(readings),
        "events": events,
        "events_recorded": len(events),
        "events_bracketed": bracketed,
        "total_pickup_mg_l": format_scaled(pickup_centi, 100),
        "severe_pickup_events": severe,
        "treatments": treatments,
        "treatments_planned": sum(
            1 for item in treatments if item["status"] == "planned"
        ),
        "treatments_done": sum(1 for item in treatments if item["status"] == "done"),
        "spend": format_money(spend),
        "planned_budget": format_money(planned_budget),
        "cost_per_litre": (
            format_money(spend * 1000 // volume_ml) if volume_ml else None
        ),
    }


def _lot_summary(store: Store, lot: sqlite3.Row) -> dict[str, Any]:
    state = oxygen_state(store, int(lot["id"]))
    latest = state["latest_reading"]
    bracketed, pickup_centi, severe = _lot_pickup(store, int(lot["id"]))
    return {
        "lot_code": lot["code"],
        "name": lot["name"],
        "vintage": int(lot["vintage"]),
        "style": lot["style"],
        "status": lot["status"],
        "volume_l": litres(int(lot["volume_ml"])),
        "state": state["state"],
        "latest_reading_code": None if latest is None else latest["code"],
        "latest_do_mg_l": None if latest is None else latest["do_mg_l"],
        "latest_measured_on": (None if latest is None else latest["measured_on"]),
        "trend_mg_l": state["trend_mg_l"],
        "events_bracketed": bracketed,
        "total_pickup_mg_l": format_scaled(pickup_centi, 100),
        "severe_pickup_events": severe,
    }


def report(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    as_of = parse_date(args.as_of, "as-of") if args.as_of else date.today()
    lots = store.all(
        "SELECT * FROM wine_lots WHERE status IN ('ageing', 'ready')" " ORDER BY code"
    )
    summaries = [_lot_summary(store, lot) for lot in lots]
    by_state = {state: 0 for state in OXYGEN_STATES}
    volume_by_state = {state: 0 for state in OXYGEN_STATES}
    for lot, summary in zip(lots, summaries, strict=True):
        state = str(summary["state"])
        by_state[state] += 1
        volume_by_state[state] += int(lot["volume_ml"])
    overdue = [
        treatment_view(row)
        for row in store.all(
            _TREATMENT_SELECT + " WHERE t.status = 'planned' AND t.due_on IS NOT NULL"
            " AND t.due_on < ? ORDER BY t.due_on, t.id",
            (as_of.isoformat(),),
        )
    ]
    measured = [
        summary for summary in summaries if summary["latest_do_mg_l"] is not None
    ]
    average_do = (
        format_scaled(
            round(
                sum(
                    parse_scaled(str(item["latest_do_mg_l"]), "do", 100)
                    for item in measured
                )
                / len(measured)
            ),
            100,
        )
        if measured
        else None
    )
    pickup = store.one(
        "SELECT COUNT(*) AS bracketed,"
        " COALESCE(SUM(a.do_centi_mg_l - b.do_centi_mg_l), 0)"
        "   AS pickup,"
        " SUM(CASE WHEN e.protected = 1 THEN 1 ELSE 0 END)"
        "   AS protected_events"
        " FROM oxygen_events e"
        " JOIN oxygen_readings b ON b.id = e.before_reading_id"
        " JOIN oxygen_readings a ON a.id = e.after_reading_id"
        " WHERE e.status = 'recorded'"
        " AND b.status = 'recorded' AND a.status = 'recorded'"
    )
    spend = store.scalar(
        "SELECT COALESCE(SUM(actual_cost_cents), 0)"
        " FROM oxygen_treatments WHERE status = 'done'"
    )
    planned_budget = store.scalar(
        "SELECT COALESCE(SUM(budget_cents), 0)"
        " FROM oxygen_treatments WHERE status = 'planned'"
    )
    readings_recorded = store.scalar(
        "SELECT COUNT(*) FROM oxygen_readings WHERE status = 'recorded'"
    )
    return {
        "as_of": as_of.isoformat(),
        "lots_considered": len(summaries),
        "lots_by_state": by_state,
        "volume_l_by_state": {
            state: litres(volume_by_state[state]) for state in OXYGEN_STATES
        },
        "excessive_lots": [item for item in summaries if item["state"] == "excessive"],
        "elevated_lots": [item for item in summaries if item["state"] == "elevated"],
        "treated_unverified_lots": [
            item for item in summaries if item["state"] == "treated_unverified"
        ],
        "unmeasured_lots": [
            item for item in summaries if item["state"] == "unmeasured"
        ],
        "overdue_treatments": overdue,
        "readings_recorded": int(readings_recorded or 0),
        "average_latest_do_mg_l": average_do,
        "events_bracketed": int(pickup["bracketed"]) if pickup else 0,
        "total_pickup_mg_l": format_scaled(int(pickup["pickup"]) if pickup else 0, 100),
        "protected_bracketed_events": (
            int(pickup["protected_events"] or 0) if pickup else 0
        ),
        "spend": format_money(int(spend or 0)),
        "planned_budget": format_money(int(planned_budget or 0)),
    }


def register(sub: argparse._SubParsersAction[Any]) -> None:
    top = sub.add_parser(
        "oxygen", help="dissolved oxygen readings, pickup and treatments"
    ).add_subparsers(dest="oxygen_command", required=True)
    reading = top.add_parser("reading", help="DO readings").add_subparsers(
        dest="reading_command", required=True
    )
    p = reading.add_parser("add", help="record a DO reading")
    p.add_argument("code")
    p.add_argument("--lot", required=True)
    p.add_argument("--context", required=True, choices=CONTEXTS)
    p.add_argument("--do-mg-l", required=True, help="dissolved oxygen, mg/L")
    p.add_argument("--temp-c", help="sample temperature, C")
    p.add_argument("--instrument")
    p.add_argument("--on", help="measured YYYY-MM-DD")
    p.add_argument("--notes")
    p.set_defaults(handler=add_reading)
    p = reading.add_parser("void", help="void a mistaken reading")
    p.add_argument("code")
    p.add_argument("--reason", required=True)
    p.set_defaults(handler=void_reading)
    p = reading.add_parser("list", help="list DO readings")
    p.add_argument("--lot")
    p.add_argument("--context", choices=CONTEXTS)
    p.add_argument("--verdict", choices=VERDICTS)
    p.add_argument("--include-void", action="store_true")
    p.set_defaults(handler=list_readings)
    event = top.add_parser("event", help="oxygen pickup events").add_subparsers(
        dest="event_command", required=True
    )
    p = event.add_parser("add", help="record a wine movement")
    p.add_argument("code")
    p.add_argument("--lot", required=True)
    p.add_argument("--operation", required=True, choices=OPERATIONS)
    p.add_argument(
        "--protected",
        action=argparse.BooleanOptionalAction,
        default=False,
        help="ran under inert gas (name it with --gas)",
    )
    p.add_argument("--gas", choices=GASES)
    p.add_argument("--before", help="reading taken before the operation")
    p.add_argument("--after", help="reading taken after the operation")
    p.add_argument("--on", help="occurred YYYY-MM-DD")
    p.add_argument("--notes")
    p.set_defaults(handler=add_event)
    p = event.add_parser("void", help="void a mistaken event")
    p.add_argument("code")
    p.add_argument("--reason", required=True)
    p.set_defaults(handler=void_event)
    p = event.add_parser("list", help="list pickup events")
    p.add_argument("--lot")
    p.add_argument("--operation", choices=OPERATIONS)
    p.add_argument(
        "--protected",
        action=argparse.BooleanOptionalAction,
        default=None,
    )
    p.add_argument("--include-void", action="store_true")
    p.set_defaults(handler=list_events)
    treat = top.add_parser("treat", help="oxygen treatments").add_subparsers(
        dest="treat_command", required=True
    )
    p = treat.add_parser("plan", help="plan an oxygen treatment")
    p.add_argument("code")
    p.add_argument("--lot", required=True)
    p.add_argument("--kind", required=True, choices=TREATMENT_KINDS)
    p.add_argument("--gas", choices=GASES)
    p.add_argument("--duration-minutes", required=True, type=int)
    p.add_argument("--target-do-mg-l", help="target after treatment, mg/L")
    p.add_argument("--reading", help="reading that prompted the treatment")
    p.add_argument(
        "--override-reason",
        help="why treating an already protected lot is intended",
    )
    p.add_argument("--budget", help="USD")
    p.add_argument("--due", help="due YYYY-MM-DD")
    p.add_argument("--contractor")
    p.add_argument("--on", help="planned YYYY-MM-DD")
    p.add_argument("--notes")
    p.set_defaults(handler=plan_treatment)
    p = treat.add_parser("done", help="complete a planned treatment")
    p.add_argument("code")
    p.add_argument("--result-reading", help="verifying reading")
    p.add_argument("--actual-cost", help="USD; defaults to budget")
    p.add_argument("--on", help="completed YYYY-MM-DD")
    p.set_defaults(handler=complete_treatment)
    p = treat.add_parser("cancel", help="cancel a planned treatment")
    p.add_argument("code")
    p.add_argument("--reason", required=True)
    p.set_defaults(handler=cancel_treatment)
    p = treat.add_parser("list", help="list treatments")
    p.add_argument("--lot")
    p.add_argument("--kind", choices=TREATMENT_KINDS)
    p.add_argument("--status", choices=TREATMENT_STATUSES)
    p.set_defaults(handler=list_treatments)
    p = top.add_parser("lot", help="one lot's oxygen state and history")
    p.add_argument("--lot", required=True)
    p.set_defaults(handler=show_lot)
    p = top.add_parser("report", help="oxygen across ageing/ready lots")
    p.add_argument("--as-of")
    p.set_defaults(handler=report)
