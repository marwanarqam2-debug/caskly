"""Cellar CO2 safety: the gas fermentation makes and lungs cannot see.

Fermenting must exhales carbon dioxide, which is heavier than
air and pools in pits, sumps and low cellar corners. It has no
smell and no colour; the first symptom at high concentration is
collapse. So the cellar is divided into monitored zones, each
with sensors, and the readings drive an alarm state machine
against the occupational limits:

* 5,000 ppm is the 8-hour time-weighted average limit -- at or
  above it a zone is in ``warning``.
* 30,000 ppm is the 15-minute short-term exposure limit -- at
  or above it the zone is in ``alarm``, latched.
* 40,000 ppm is immediately dangerous to life -- ``lockout``,
  also latched, and no reading short of the full clearing
  procedure brings it down.

A latched alarm does not clear because one later reading looks
kind: gas stratifies, and a sensor can sit in a clean pocket
while the pit below is lethal. Clearing takes a recorded
ventilation run started after the alarm began, then three
consecutive readings below the TWA limit. Entry permits are
the human side of the same rule: issuing one is refused while
the zone is in alarm or lockout, while any active sensor's
calibration is overdue (an uncalibrated sensor's "safe" is a
guess), or while the zone has no active sensor at all.
Permits expire; one closed after its expiry is recorded as
expired, not tidied into closed.
"""

from __future__ import annotations

import argparse
import sqlite3
from datetime import date, datetime, timedelta
from typing import Any

from caskly.coldchain import parse_moment
from caskly.common import by_code, entity_auditor, insert_row, int_field
from caskly.errors import (
    EntryBlockedError,
    TransitionError,
    ValidationError,
    conflict_or_validation,
)
from caskly.store import Store, row_dict
from caskly.values import (
    div_half_up,
    now_iso,
    optional_text,
    parse_date,
    require_choice,
    require_code,
    require_text,
)

STATES = ("normal", "warning", "alarm", "lockout")
VENT_METHODS = ("fan", "purge", "natural")
SENSOR_STATUSES = ("active", "retired")
PERMIT_STATUSES = ("open", "closed", "expired")
# Occupational limits, in ppm.
TWA_PPM = 5_000
STEL_PPM = 30_000
IDLH_PPM = 40_000
# Consecutive sub-TWA readings, after ventilation, to clear.
CLEAR_READINGS = 3
MAX_PPM = 100_000

_audit = entity_auditor("co2")


def _check(condition: bool, message: str) -> None:
    if not condition:
        raise ValidationError(message)


def next_state(state: str, ppm: int, ventilated: bool, streak: int) -> tuple[str, int]:
    """One reading through the alarm state machine.

    Returns the new state and the sustained-clear streak.
    Escalation is immediate; de-escalation from a latched
    alarm/lockout needs ventilation plus ``CLEAR_READINGS``
    consecutive readings below the TWA limit, and any reading
    at or above that limit resets the streak.
    """
    if ppm >= IDLH_PPM:
        return "lockout", 0
    if ppm >= STEL_PPM:
        return ("lockout" if state == "lockout" else "alarm"), 0
    if ppm >= TWA_PPM:
        return (state if state in ("alarm", "lockout") else "warning"), 0
    if state in ("alarm", "lockout"):
        if not ventilated:
            return state, 0
        if streak + 1 >= CLEAR_READINGS:
            return "normal", 0
        return state, streak + 1
    return "normal", 0


def window_average_ppm(
    readings: list[tuple[datetime, int]], minutes: int
) -> int | None:
    """Highest mean ppm over any trailing window of ``minutes``.

    Each reading closes a window reaching back ``minutes``;
    the mean is exact integer arithmetic, half-up. With an
    8-hour window this is the TWA judgement, with 15 minutes
    the STEL one -- both from the same readings.
    """
    best: int | None = None
    for index, (moment, _ppm) in enumerate(readings):
        window = [
            ppm
            for at, ppm in readings[: index + 1]
            if moment - at <= timedelta(minutes=minutes)
        ]
        mean = div_half_up(sum(window), len(window))
        if best is None or mean > best:
            best = mean
    return best


def get_zone(store: Store, ref: str) -> sqlite3.Row:
    return by_code(store, "co2_zones", ref, "CO2 zone")


def get_sensor(store: Store, ref: str) -> sqlite3.Row:
    return by_code(store, "co2_sensors", ref, "CO2 sensor")


def _sensors(store: Store, zone_id: int) -> list[sqlite3.Row]:
    return store.all(
        "SELECT * FROM co2_sensors WHERE zone_id = ? ORDER BY code",
        (zone_id,),
    )


def _readings(store: Store, zone_id: int) -> list[tuple[datetime, int]]:
    rows = store.all(
        "SELECT recorded_at, ppm FROM co2_readings WHERE zone_id = ?"
        " ORDER BY recorded_at, id",
        (zone_id,),
    )
    return [(parse_moment(str(row["recorded_at"])), int(row["ppm"])) for row in rows]


def _ventilated_since(
    store: Store, zone_id: int, alarm_since: str | None, until: datetime
) -> bool:
    if alarm_since is None:
        return False
    row = store.one(
        "SELECT id FROM co2_ventilations WHERE zone_id = ?"
        " AND started_at >= ? AND started_at <= ? LIMIT 1",
        (zone_id, alarm_since, until.strftime("%Y-%m-%dT%H:%M")),
    )
    return row is not None


def zone_view(
    store: Store, row: sqlite3.Row, as_of: date | None = None
) -> dict[str, Any]:
    today = as_of or date.today()
    data = row_dict(row) or {}
    sensors = _sensors(store, int(row["id"]))
    active = [s for s in sensors if s["status"] == "active"]
    overdue = [
        str(s["code"])
        for s in active
        if parse_date(str(s["calibration_due_on"])) < today
    ]
    readings = _readings(store, int(row["id"]))
    data["sensors"] = [str(s["code"]) for s in sensors]
    data["active_sensors"] = len(active)
    data["overdue_calibrations"] = overdue
    data["readings"] = len(readings)
    data["latest_ppm"] = readings[-1][1] if readings else None
    data["latest_at"] = readings[-1][0].strftime("%Y-%m-%dT%H:%M") if readings else None
    data["worst_ppm"] = max((ppm for _at, ppm in readings), default=None)
    data["twa_8h_ppm"] = window_average_ppm(readings, 8 * 60)
    data["stel_15m_ppm"] = window_average_ppm(readings, 15)
    alarm_since = row["alarm_since"]
    data["ventilated_since_alarm"] = _ventilated_since(
        store,
        int(row["id"]),
        None if alarm_since is None else str(alarm_since),
        readings[-1][0] if readings else datetime.max.replace(tzinfo=None),
    )
    data["open_permits"] = int(
        store.scalar(
            "SELECT COUNT(*) FROM co2_permits WHERE zone_id = ?" " AND status = 'open'",
            (int(row["id"]),),
        )
        or 0
    )
    flags: list[str] = []
    if row["alarm_state"] in ("alarm", "lockout"):
        flags.append(str(row["alarm_state"]))
    if overdue:
        flags.append("calibration-overdue")
    if not active:
        flags.append("unmonitored")
    data["flags"] = flags
    return data


def sensor_view(row: sqlite3.Row, as_of: date | None = None) -> dict[str, Any]:
    today = as_of or date.today()
    data = row_dict(row) or {}
    due = parse_date(str(row["calibration_due_on"]))
    data["calibration_overdue"] = row["status"] == "active" and due < today
    data["days_overdue"] = max((today - due).days, 0)
    return data


def permit_view(row: sqlite3.Row) -> dict[str, Any]:
    return row_dict(row) or {}


def add_zone(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    code = require_code(args.code)
    with store.write(args.actor):
        try:
            zone_id = insert_row(
                store,
                "co2_zones",
                code=code,
                name=require_text(args.name, "name"),
                location=optional_text(args.location),
                alarm_state="normal",
                alarm_since=None,
                clear_streak=0,
                notes=optional_text(args.notes),
                created_at=now_iso(),
            )
        except sqlite3.IntegrityError as exc:
            raise conflict_or_validation(
                exc, f"CO2 zone {code} already exists"
            ) from exc
        _audit(store, args.actor, "zone_add", "co2_zones", zone_id, code=code)
    return {"zone": zone_view(store, get_zone(store, code))}


def add_sensor(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    code = require_code(args.code)
    zone = get_zone(store, args.zone)
    due = parse_date(args.calibration_due, "calibration-due")
    with store.write(args.actor):
        try:
            sensor_id = insert_row(
                store,
                "co2_sensors",
                code=code,
                zone_id=int(zone["id"]),
                model=optional_text(args.model),
                calibration_due_on=due.isoformat(),
                last_calibrated_on=None,
                status="active",
                notes=optional_text(args.notes),
                created_at=now_iso(),
            )
        except sqlite3.IntegrityError as exc:
            raise conflict_or_validation(
                exc, f"CO2 sensor {code} already exists"
            ) from exc
        _audit(
            store,
            args.actor,
            "sensor_add",
            "co2_sensors",
            sensor_id,
            code=code,
            zone=zone["code"],
        )
    row = get_sensor(store, code)
    view = sensor_view(row)
    view["zone_code"] = zone["code"]
    return {"sensor": view}


def calibrate_sensor(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    row = get_sensor(store, args.code)
    if row["status"] != "active":
        raise TransitionError(f"sensor {row['code']} is retired; calibration is moot")
    on = parse_date(args.on, "on") if args.on else date.today()
    interval = int_field(args.interval_days, "interval-days", minimum=30, maximum=730)
    due = on + timedelta(days=interval)
    with store.write(args.actor):
        store.conn.execute(
            "UPDATE co2_sensors SET last_calibrated_on = ?,"
            " calibration_due_on = ? WHERE id = ?",
            (on.isoformat(), due.isoformat(), int(row["id"])),
        )
        _audit(
            store,
            args.actor,
            "calibrate",
            "co2_sensors",
            int(row["id"]),
            code=row["code"],
            due=due.isoformat(),
        )
    return {"sensor": sensor_view(get_sensor(store, args.code), as_of=on)}


def retire_sensor(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    row = get_sensor(store, args.code)
    if row["status"] != "active":
        raise TransitionError(f"sensor {row['code']} is already retired")
    with store.write(args.actor):
        store.conn.execute(
            "UPDATE co2_sensors SET status = 'retired' WHERE id = ?",
            (int(row["id"]),),
        )
        _audit(
            store,
            args.actor,
            "sensor_retire",
            "co2_sensors",
            int(row["id"]),
            code=row["code"],
        )
    return {"sensor": sensor_view(get_sensor(store, args.code))}


def add_reading(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    sensor = get_sensor(store, args.sensor)
    if sensor["status"] != "active":
        raise TransitionError(
            f"sensor {sensor['code']} is retired; its readings"
            " cannot drive the alarm"
        )
    zone = get_zone(store, str(sensor["zone_id"]))
    ppm = int_field(args.ppm, "ppm", minimum=0, maximum=MAX_PPM)
    at = (
        parse_moment(args.at)
        if args.at
        else datetime.now().replace(second=0, microsecond=0)
    )
    readings = _readings(store, int(zone["id"]))
    _check(
        not readings or at >= readings[-1][0],
        "readings are chronological; this one predates the"
        " zone's latest and cannot move the alarm backwards",
    )
    alarm_since = zone["alarm_since"]
    ventilated = _ventilated_since(
        store,
        int(zone["id"]),
        None if alarm_since is None else str(alarm_since),
        at,
    )
    state, streak = next_state(
        str(zone["alarm_state"]), ppm, ventilated, int(zone["clear_streak"])
    )
    stamp = at.strftime("%Y-%m-%dT%H:%M")
    if state in ("alarm", "lockout") and zone["alarm_state"] not in (
        "alarm",
        "lockout",
    ):
        new_since: str | None = stamp
    elif state in ("alarm", "lockout"):
        new_since = None if alarm_since is None else str(alarm_since)
    else:
        new_since = None
    with store.write(args.actor):
        reading_id = insert_row(
            store,
            "co2_readings",
            sensor_id=int(sensor["id"]),
            zone_id=int(zone["id"]),
            ppm=ppm,
            recorded_at=stamp,
            created_at=now_iso(),
        )
        store.conn.execute(
            "UPDATE co2_zones SET alarm_state = ?, alarm_since = ?,"
            " clear_streak = ? WHERE id = ?",
            (state, new_since, streak, int(zone["id"])),
        )
        _audit(
            store,
            args.actor,
            "reading",
            "co2_readings",
            reading_id,
            zone=zone["code"],
            sensor=sensor["code"],
            ppm=ppm,
            state=state,
        )
    return {
        "reading": {
            "zone_code": zone["code"],
            "sensor_code": sensor["code"],
            "ppm": ppm,
            "recorded_at": stamp,
            "zone_state": state,
            "clear_streak": streak,
            "ventilated_since_alarm": ventilated,
        }
    }


def add_ventilation(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    zone = get_zone(store, args.zone)
    method = require_choice(args.method, "method", VENT_METHODS)
    minutes = int_field(args.minutes, "minutes", minimum=1, maximum=1440)
    at = (
        parse_moment(args.at)
        if args.at
        else datetime.now().replace(second=0, microsecond=0)
    )
    stamp = at.strftime("%Y-%m-%dT%H:%M")
    with store.write(args.actor):
        vent_id = insert_row(
            store,
            "co2_ventilations",
            zone_id=int(zone["id"]),
            method=method,
            started_at=stamp,
            minutes=minutes,
            notes=optional_text(args.notes),
            created_at=now_iso(),
        )
        _audit(
            store,
            args.actor,
            "ventilate",
            "co2_ventilations",
            vent_id,
            zone=zone["code"],
            method=method,
            minutes=minutes,
        )
    return {
        "ventilation": {
            "zone_code": zone["code"],
            "method": method,
            "started_at": stamp,
            "minutes": minutes,
            "zone_state": zone["alarm_state"],
        }
    }


def issue_permit(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    code = require_code(args.code)
    zone = get_zone(store, args.zone)
    at = (
        parse_moment(args.at)
        if args.at
        else datetime.now().replace(second=0, microsecond=0)
    )
    hours = int_field(args.hours, "hours", minimum=1, maximum=12)
    state = str(zone["alarm_state"])
    if state in ("alarm", "lockout"):
        raise EntryBlockedError(
            f"zone {zone['code']} is in {state}; no entry permit"
            " until the alarm clears"
        )
    sensors = _sensors(store, int(zone["id"]))
    active = [s for s in sensors if s["status"] == "active"]
    if not active:
        raise EntryBlockedError(
            f"zone {zone['code']} has no active sensor; entry"
            " into an unmonitored zone is refused"
        )
    overdue = [
        str(s["code"])
        for s in active
        if parse_date(str(s["calibration_due_on"])) < at.date()
    ]
    if overdue:
        raise EntryBlockedError(
            f"sensor calibration overdue ({', '.join(overdue)});"
            " its safe reading cannot be trusted for entry"
        )
    expires = at + timedelta(hours=hours)
    with store.write(args.actor):
        try:
            permit_id = insert_row(
                store,
                "co2_permits",
                code=code,
                zone_id=int(zone["id"]),
                entrant=require_text(args.entrant, "entrant"),
                purpose=optional_text(args.purpose),
                issued_at=at.strftime("%Y-%m-%dT%H:%M"),
                expires_at=expires.strftime("%Y-%m-%dT%H:%M"),
                closed_at=None,
                status="open",
                notes=optional_text(args.notes),
                created_at=now_iso(),
            )
        except sqlite3.IntegrityError as exc:
            raise conflict_or_validation(
                exc, f"entry permit {code} already exists"
            ) from exc
        _audit(
            store,
            args.actor,
            "permit_issue",
            "co2_permits",
            permit_id,
            code=code,
            zone=zone["code"],
            entrant=args.entrant,
        )
    row = by_code(store, "co2_permits", code, "entry permit")
    view = permit_view(row)
    view["zone_code"] = zone["code"]
    view["zone_state"] = state
    return {"permit": view}


def close_permit(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    row = by_code(store, "co2_permits", args.code, "entry permit")
    if row["status"] != "open":
        raise TransitionError(
            f"permit {row['code']} is {row['status']}; only an"
            " open permit can be closed"
        )
    at = (
        parse_moment(args.at)
        if args.at
        else datetime.now().replace(second=0, microsecond=0)
    )
    issued = parse_moment(str(row["issued_at"]))
    _check(at >= issued, "a permit cannot close before it was issued")
    expires = parse_moment(str(row["expires_at"]))
    status = "closed" if at <= expires else "expired"
    stamp = at.strftime("%Y-%m-%dT%H:%M")
    with store.write(args.actor):
        store.conn.execute(
            "UPDATE co2_permits SET status = ?, closed_at = ? WHERE id = ?",
            (status, stamp, int(row["id"])),
        )
        _audit(
            store,
            args.actor,
            "permit_close",
            "co2_permits",
            int(row["id"]),
            code=row["code"],
            status=status,
        )
    return {"permit": permit_view(by_code(store, "co2_permits", args.code, "permit"))}


def list_zones(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    as_of = parse_date(args.as_of, "as-of") if args.as_of else None
    rows = store.all("SELECT * FROM co2_zones ORDER BY code")
    return {"zones": [zone_view(store, row, as_of) for row in rows]}


def show_zone(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    as_of = parse_date(args.as_of, "as-of") if args.as_of else None
    return {"zone": zone_view(store, get_zone(store, args.code), as_of)}


def list_sensors(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    as_of = parse_date(args.as_of, "as-of") if args.as_of else None
    rows = store.all(
        "SELECT s.*, z.code AS zone_code FROM co2_sensors s"
        " JOIN co2_zones z ON z.id = s.zone_id ORDER BY s.code"
    )
    views = []
    for row in rows:
        view = sensor_view(row, as_of)
        views.append(view)
    return {"sensors": views}


def list_permits(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    sql = (
        "SELECT p.*, z.code AS zone_code FROM co2_permits p"
        " JOIN co2_zones z ON z.id = p.zone_id WHERE 1 = 1"
    )
    params: list[Any] = []
    if args.status:
        sql += " AND p.status = ?"
        params.append(require_choice(args.status, "status", PERMIT_STATUSES))
    rows = store.all(sql + " ORDER BY p.code", tuple(params))
    return {"permits": [permit_view(row) for row in rows]}


def kinds(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    return {
        "states": list(STATES),
        "twa_ppm": TWA_PPM,
        "stel_ppm": STEL_PPM,
        "idlh_ppm": IDLH_PPM,
        "clear_readings": CLEAR_READINGS,
        "vent_methods": list(VENT_METHODS),
    }


def report(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    at = (
        parse_moment(args.at)
        if args.at
        else datetime.now().replace(second=0, microsecond=0)
    )
    zones = [
        zone_view(store, row, at.date())
        for row in store.all("SELECT * FROM co2_zones ORDER BY code")
    ]
    overdue = []
    for row in store.all(
        "SELECT s.*, z.code AS zone_code FROM co2_sensors s"
        " JOIN co2_zones z ON z.id = s.zone_id"
        " WHERE s.status = 'active' ORDER BY s.code"
    ):
        view = sensor_view(row, at.date())
        if view["calibration_overdue"]:
            overdue.append(
                {
                    "sensor": row["code"],
                    "zone": row["zone_code"],
                    "due_on": row["calibration_due_on"],
                    "days_overdue": view["days_overdue"],
                }
            )
    permits = store.all(
        "SELECT p.*, z.code AS zone_code FROM co2_permits p"
        " JOIN co2_zones z ON z.id = p.zone_id"
        " WHERE p.status = 'open' ORDER BY p.code"
    )
    stamp = at.strftime("%Y-%m-%dT%H:%M")
    open_permits = [permit_view(p) for p in permits if p["expires_at"] > stamp]
    expired_open = [permit_view(p) for p in permits if p["expires_at"] <= stamp]
    return {
        "zones": len(zones),
        **{s: sum(1 for z in zones if z["alarm_state"] == s) for s in STATES},
        "zone_status": zones,
        "overdue_calibrations": overdue,
        "open_permits": open_permits,
        "expired_open_permits": expired_open,
        "flagged": [z for z in zones if z["flags"]],
    }


def register(sub: argparse._SubParsersAction[Any]) -> None:
    top = sub.add_parser(
        "co2", help="cellar CO2 safety monitoring and entry permits"
    ).add_subparsers(dest="co2_command", required=True)
    p = top.add_parser("zone-add", help="register a monitored cellar zone")
    p.add_argument("code")
    p.add_argument("--name", required=True)
    p.add_argument("--location")
    p.add_argument("--notes")
    p.set_defaults(handler=add_zone)
    p = top.add_parser("sensor-add", help="register a sensor in a zone")
    p.add_argument("code")
    p.add_argument("--zone", required=True)
    p.add_argument("--model")
    p.add_argument("--calibration-due", required=True)
    p.add_argument("--notes")
    p.set_defaults(handler=add_sensor)
    p = top.add_parser("calibrate", help="record a sensor calibration")
    p.add_argument("code")
    p.add_argument("--on")
    p.add_argument("--interval-days", default="180")
    p.set_defaults(handler=calibrate_sensor)
    p = top.add_parser("sensor-retire", help="retire a sensor")
    p.add_argument("code")
    p.set_defaults(handler=retire_sensor)
    p = top.add_parser("reading", help="record a ppm reading")
    p.add_argument("--sensor", required=True)
    p.add_argument("--ppm", required=True)
    p.add_argument("--at")
    p.set_defaults(handler=add_reading)
    p = top.add_parser("ventilate", help="record a ventilation run")
    p.add_argument("--zone", required=True)
    p.add_argument("--method", required=True, choices=VENT_METHODS)
    p.add_argument("--minutes", required=True)
    p.add_argument("--at")
    p.add_argument("--notes")
    p.set_defaults(handler=add_ventilation)
    p = top.add_parser("permit", help="issue an entry permit")
    p.add_argument("code")
    p.add_argument("--zone", required=True)
    p.add_argument("--entrant", required=True)
    p.add_argument("--purpose")
    p.add_argument("--hours", default="4")
    p.add_argument("--at")
    p.add_argument("--notes")
    p.set_defaults(handler=issue_permit)
    p = top.add_parser("permit-close", help="close an entry permit")
    p.add_argument("code")
    p.add_argument("--at")
    p.set_defaults(handler=close_permit)
    p = top.add_parser("zones", help="list zones with alarm state")
    p.add_argument("--as-of")
    p.set_defaults(handler=list_zones)
    p = top.add_parser("zone-show", help="one zone in detail")
    p.add_argument("code")
    p.add_argument("--as-of")
    p.set_defaults(handler=show_zone)
    p = top.add_parser("sensors", help="list sensors and calibration")
    p.add_argument("--as-of")
    p.set_defaults(handler=list_sensors)
    p = top.add_parser("permits", help="list entry permits")
    p.add_argument("--status", choices=PERMIT_STATUSES)
    p.set_defaults(handler=list_permits)
    p = top.add_parser("kinds", help="limits and the clearing rule")
    p.set_defaults(handler=kinds)
    p = top.add_parser("report", help="zone status, overdue, permits")
    p.add_argument("--at")
    p.set_defaults(handler=report)
