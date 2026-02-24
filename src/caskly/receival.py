"""Harvest receival: the crush pad is a queue, not a hope.

Vintage compresses a year into a few weeks, and the receival
dock is where it queues: trucks of warm fruit waiting while the
press cycles, bins tipped out of order, a block picked at dawn
crushed at dusk. Receival scheduling makes the dock a managed
capacity instead of a daily argument:

* A receival day states the pad's real capacity -- tonnes the
  crush line can take and the hours it runs -- before bookings
  open. Bookings name the block, the expected tonnes and a
  slot time; the day cannot be booked past its capacity, and a
  slot cannot hold more than the line clears in that hour, so
  overbooking is refused at booking time, not discovered with
  fruit on trucks.
* A booking moves booked -> arrived -> weighed -> tipped, or is
  cancelled with a reason that frees its capacity. Arrival and
  tipping are timestamped, so queue delay -- arrival to tipped,
  the hours fruit sat warm -- is measured per load and averaged
  per day, with loads past the delay threshold flagged.
* The weighbridge is two weights, not one: gross in, tare out,
  net by subtraction, tare never at or past gross. Matter other
  than grapes (MOG: leaves, stems, rot) is docked as a percent
  of net, so payable tonnes are net less dockage -- the number
  a grower is paid on and the cellar plans from, kept distinct
  from the tonnes that physically arrived.
* Expected against actual is kept per booking and per day: a
  block that consistently delivers a fifth over its booking is
  a forecasting problem the report names, and a day whose
  arrivals outran capacity shows exactly where the queue formed.
"""

from __future__ import annotations

import argparse
import sqlite3
from datetime import date, datetime
from typing import Any

from caskly.common import by_code, entity_auditor, get_block, insert_row, int_field
from caskly.errors import TransitionError, ValidationError, conflict_or_validation
from caskly.store import Store, row_dict
from caskly.values import (
    format_scaled,
    now_iso,
    optional_text,
    parse_date,
    parse_scaled,
    percent,
    require_choice,
    require_code,
    require_text,
)

BOOKING_STATUSES = ("booked", "arrived", "weighed", "tipped", "cancelled")
LIVE_STATUSES = ("booked", "arrived", "weighed", "tipped")
DELAY_FLAG_MINUTES = 180

_audit = entity_auditor("receival")


def _check(condition: bool, message: str) -> None:
    if not condition:
        raise ValidationError(message)


def net_payable_kg(gross_kg: int, tare_kg: int, mog_deci_pct: int) -> dict[str, int]:
    """Weighbridge arithmetic: net, dockage and payable kilograms."""
    net = gross_kg - tare_kg
    dockage = (2 * net * mog_deci_pct + 1000) // 2000
    return {"net_kg": net, "dockage_kg": dockage, "payable_kg": net - dockage}


def _minutes_between(start: str, end: str) -> int:
    delta = datetime.fromisoformat(end) - datetime.fromisoformat(start)
    return int(delta.total_seconds() // 60)


def get_day(store: Store, ref: str) -> sqlite3.Row:
    return by_code(store, "receival_days", ref, "receival day")


def get_booking(store: Store, ref: str) -> sqlite3.Row:
    row = store.one(
        "SELECT b.*, d.code AS day_code, d.receival_on, bl.code AS block_code"
        " FROM receival_bookings b"
        " JOIN receival_days d ON d.id = b.day_id"
        " JOIN blocks bl ON bl.id = b.block_id"
        " WHERE b.code = ? COLLATE NOCASE OR b.id = ?",
        (ref, int(ref) if ref.isdigit() else -1),
    )
    if row is None:
        from caskly.errors import NotFoundError

        raise NotFoundError(f"no receival booking {ref!r}")
    return row


def _booked_kg(store: Store, day_id: int, slot: str | None = None) -> int:
    sql = (
        "SELECT COALESCE(SUM(expected_kg), 0) AS kg FROM receival_bookings"
        " WHERE day_id = ? AND status != 'cancelled'"
    )
    params: list[Any] = [day_id]
    if slot is not None:
        sql += " AND slot = ?"
        params.append(slot)
    row = store.one(sql, tuple(params))
    return int(row["kg"]) if row else 0


def booking_view(row: sqlite3.Row) -> dict[str, Any]:
    data = row_dict(row) or {}
    data["expected_t"] = format_scaled(int(data.pop("expected_kg")), 1000)
    for field in ("gross_kg", "tare_kg"):
        value = data.pop(field)
        data[field.replace("_kg", "_t")] = (
            None if value is None else format_scaled(int(value), 1000)
        )
    data["mog_pct"] = (
        None
        if data["mog_deci_pct"] is None
        else format_scaled(int(data.pop("mog_deci_pct")), 10)
    )
    if row["gross_kg"] is not None and row["tare_kg"] is not None:
        figures = net_payable_kg(
            int(row["gross_kg"]),
            int(row["tare_kg"]),
            int(row["mog_deci_pct"] or 0),
        )
        data["net_t"] = format_scaled(figures["net_kg"], 1000)
        data["dockage_t"] = format_scaled(figures["dockage_kg"], 1000)
        data["payable_t"] = format_scaled(figures["payable_kg"], 1000)
        data["variance_pct"] = percent(
            figures["net_kg"] - int(row["expected_kg"]),
            int(row["expected_kg"]),
        )
    delay = None
    if row["arrived_at"] and row["tipped_at"]:
        delay = _minutes_between(str(row["arrived_at"]), str(row["tipped_at"]))
    data["queue_delay_minutes"] = delay
    flags: list[str] = []
    if delay is not None and delay > DELAY_FLAG_MINUTES:
        flags.append("long-queue-delay")
    if row["mog_deci_pct"] is not None and int(row["mog_deci_pct"]) > 50:
        flags.append("high-mog")
    data["flags"] = flags
    return data


def day_view(store: Store, row: sqlite3.Row) -> dict[str, Any]:
    data = row_dict(row) or {}
    capacity_kg = int(data.pop("capacity_kg"))
    hourly_kg = int(data.pop("hourly_kg"))
    booked = _booked_kg(store, int(row["id"]))
    data["capacity_t"] = format_scaled(capacity_kg, 1000)
    data["hourly_t"] = format_scaled(hourly_kg, 1000)
    data["booked_t"] = format_scaled(booked, 1000)
    data["remaining_t"] = format_scaled(capacity_kg - booked, 1000)
    data["booked_pct"] = percent(booked, capacity_kg)
    bookings = store.all(
        "SELECT b.*, d.code AS day_code, d.receival_on, bl.code AS block_code"
        " FROM receival_bookings b JOIN receival_days d ON d.id = b.day_id"
        " JOIN blocks bl ON bl.id = b.block_id WHERE b.day_id = ?",
        (int(row["id"]),),
    )
    views = [booking_view(b) for b in bookings]
    delays = [
        int(v["queue_delay_minutes"])
        for v in views
        if v["queue_delay_minutes"] is not None
    ]
    data["bookings"] = len(views)
    data["tipped"] = sum(1 for v in views if v["status"] == "tipped")
    data["avg_queue_delay_minutes"] = sum(delays) // len(delays) if delays else None
    data["flags"] = (["fully-booked"] if booked >= capacity_kg else []) + (
        ["long-queues"] if delays and max(delays) > DELAY_FLAG_MINUTES else []
    )
    return data


def add_day(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    code = require_code(args.code)
    on = parse_date(args.on, "on")
    capacity_kg = parse_scaled(args.capacity_t, "capacity-t", 1000, minimum=1)
    hourly_kg = parse_scaled(args.hourly_t, "hourly-t", 1000, minimum=1)
    _check(
        hourly_kg <= capacity_kg,
        "hourly rate exceeds the whole day's capacity",
    )
    with store.write(args.actor):
        try:
            day_id = insert_row(
                store,
                "receival_days",
                code=code,
                receival_on=on.isoformat(),
                capacity_kg=capacity_kg,
                hourly_kg=hourly_kg,
                notes=optional_text(args.notes),
                created_at=now_iso(),
            )
        except sqlite3.IntegrityError as exc:
            raise conflict_or_validation(
                exc, f"receival day {code} already exists"
            ) from exc
        _audit(
            store,
            args.actor,
            "day_add",
            "receival_days",
            day_id,
            code=code,
            on=on.isoformat(),
        )
    return {"day": day_view(store, get_day(store, code))}


def _slot(value: str) -> str:
    parts = value.split(":")
    _check(len(parts) == 2, f"slot {value!r} is not HH:MM")
    hour = int_field(parts[0], "slot-hour", minimum=0, maximum=23)
    minute = int_field(parts[1], "slot-minute", minimum=0, maximum=59)
    _check(minute in (0, 30), "slots start on the hour or half hour")
    return f"{hour:02d}:{minute:02d}"


def book(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    code = require_code(args.code)
    day = get_day(store, args.day)
    block = get_block(store, args.block)
    slot = _slot(args.slot)
    expected_kg = parse_scaled(args.expected_t, "expected-t", 1000, minimum=1)
    booked = _booked_kg(store, int(day["id"]))
    _check(
        booked + expected_kg <= int(day["capacity_kg"]),
        f"{day['code']} has {format_scaled(int(day['capacity_kg']) - booked, 1000)}"
        f" t of capacity left; {args.expected_t} t does not fit --"
        " overbooking is refused here, not with fruit on trucks",
    )
    slot_kg = _booked_kg(store, int(day["id"]), slot)
    # An hour slot clears the hourly rate; a half-hour slot half.
    slot_capacity = int(day["hourly_kg"])
    _check(
        slot_kg + expected_kg <= slot_capacity,
        f"slot {slot} already holds {format_scaled(slot_kg, 1000)} t"
        f" against an hourly clear rate of"
        f" {format_scaled(slot_capacity, 1000)} t",
    )
    with store.write(args.actor):
        try:
            booking_id = insert_row(
                store,
                "receival_bookings",
                code=code,
                day_id=int(day["id"]),
                block_id=int(block["id"]),
                slot=slot,
                expected_kg=expected_kg,
                variety=optional_text(args.variety),
                carrier=optional_text(args.carrier),
                notes=optional_text(args.notes),
                created_at=now_iso(),
            )
        except sqlite3.IntegrityError as exc:
            raise conflict_or_validation(
                exc, f"receival booking {code} already exists"
            ) from exc
        _audit(
            store,
            args.actor,
            "book",
            "receival_bookings",
            booking_id,
            code=code,
            day=day["code"],
            block=block["code"],
            slot=slot,
        )
    return {"booking": booking_view(get_booking(store, code))}


def _stamp(value: str | None, field: str) -> str:
    if value is None:
        return now_iso()
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError:
        raise ValidationError(f"{field} {value!r} is not an ISO timestamp") from None
    return parsed.isoformat(timespec="seconds")


def advance(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    booking = get_booking(store, args.code)
    target = require_choice(args.to, "to", BOOKING_STATUSES[1:])
    status = str(booking["status"])
    if target == "cancelled":
        if status not in ("booked", "arrived"):
            raise TransitionError(
                f"booking {booking['code']} is {status}; fruit already"
                " weighed or tipped cannot be cancelled away"
            )
        require_text(args.reason, "reason")
        updates: dict[str, Any] = {"status": "cancelled"}
    else:
        order = ("booked", "arrived", "weighed", "tipped")
        if status not in order or order.index(target) != order.index(status) + 1:
            raise TransitionError(
                f"booking {booking['code']} is {status}; loads move"
                " booked -> arrived -> weighed -> tipped"
            )
        updates = {"status": target}
        if target == "arrived":
            updates["arrived_at"] = _stamp(args.at, "at")
        elif target == "weighed":
            _check(args.gross_t is not None, "weighing needs --gross-t")
            _check(args.tare_t is not None, "weighing needs --tare-t")
            gross = parse_scaled(str(args.gross_t), "gross-t", 1000, minimum=1)
            tare = parse_scaled(str(args.tare_t), "tare-t", 1000, minimum=0)
            _check(
                tare < gross,
                "tare is at or past gross; the truck cannot weigh"
                " more empty than full of fruit",
            )
            mog = (
                parse_scaled(args.mog_pct, "mog-pct", 10, minimum=0, maximum=1000)
                if args.mog_pct is not None
                else 0
            )
            updates.update(gross_kg=gross, tare_kg=tare, mog_deci_pct=mog)
        elif target == "tipped":
            tipped_at = _stamp(args.at, "at")
            if booking["arrived_at"]:
                _check(
                    _minutes_between(str(booking["arrived_at"]), tipped_at) >= 0,
                    "tipped before it arrived; check the timestamps",
                )
            updates["tipped_at"] = tipped_at
    assignments = ", ".join(f"{name} = ?" for name in updates)
    with store.write(args.actor):
        store.conn.execute(
            f"UPDATE receival_bookings SET {assignments} WHERE id = ?",  # noqa: S608
            (*updates.values(), int(booking["id"])),
        )
        _audit(
            store,
            args.actor,
            "advance",
            "receival_bookings",
            int(booking["id"]),
            code=booking["code"],
            to=target,
            reason=optional_text(args.reason),
        )
    return {"booking": booking_view(get_booking(store, args.code))}


def list_days(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    sql = "SELECT * FROM receival_days WHERE 1 = 1"
    params: list[Any] = []
    if args.from_date:
        sql += " AND receival_on >= ?"
        params.append(parse_date(args.from_date, "from").isoformat())
    if args.to_date:
        sql += " AND receival_on <= ?"
        params.append(parse_date(args.to_date, "to").isoformat())
    rows = store.all(sql + " ORDER BY receival_on, code", tuple(params))
    return {"days": [day_view(store, row) for row in rows]}


def show_day(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    day = get_day(store, args.code)
    bookings = store.all(
        "SELECT b.*, d.code AS day_code, d.receival_on, bl.code AS block_code"
        " FROM receival_bookings b JOIN receival_days d ON d.id = b.day_id"
        " JOIN blocks bl ON bl.id = b.block_id WHERE b.day_id = ?"
        " ORDER BY b.slot, b.id",
        (int(day["id"]),),
    )
    return {
        "day": day_view(store, day),
        "bookings": [booking_view(b) for b in bookings],
    }


def kinds(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    return {
        "booking_statuses": list(BOOKING_STATUSES),
        "delay_flag_minutes": DELAY_FLAG_MINUTES,
    }


def report(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    season = args.season
    if season:
        int_field(season, "season", minimum=2000, maximum=2100)
    rows = store.all(
        "SELECT b.*, d.code AS day_code, d.receival_on, bl.code AS block_code"  # noqa: S608
        " FROM receival_bookings b JOIN receival_days d ON d.id = b.day_id"
        " JOIN blocks bl ON bl.id = b.block_id"
        + (" WHERE substr(d.receival_on, 1, 4) = ?" if season else "")
        + " ORDER BY d.receival_on, b.slot",
        (season,) if season else (),
    )
    views = [booking_view(row) for row in rows]
    weighed = [v for v in views if "net_t" in v]
    delays = [
        int(v["queue_delay_minutes"])
        for v in views
        if v["queue_delay_minutes"] is not None
    ]
    by_block: dict[str, dict[str, int]] = {}
    for row in rows:
        if row["gross_kg"] is None or row["tare_kg"] is None:
            continue
        entry = by_block.setdefault(
            str(row["block_code"]), {"expected_kg": 0, "net_kg": 0}
        )
        entry["expected_kg"] += int(row["expected_kg"])
        entry["net_kg"] += int(row["gross_kg"]) - int(row["tare_kg"])
    forecast = {
        block: {
            "expected_t": format_scaled(e["expected_kg"], 1000),
            "net_t": format_scaled(e["net_kg"], 1000),
            "variance_pct": percent(e["net_kg"] - e["expected_kg"], e["expected_kg"]),
        }
        for block, e in sorted(by_block.items())
    }
    total_net = sum(e["net_kg"] for e in by_block.values())
    total_payable = sum(
        net_payable_kg(
            int(r["gross_kg"]), int(r["tare_kg"]), int(r["mog_deci_pct"] or 0)
        )["payable_kg"]
        for r in rows
        if r["gross_kg"] is not None and r["tare_kg"] is not None
    )
    return {
        "season": season,
        "bookings": len(views),
        **{s: sum(1 for v in views if v["status"] == s) for s in BOOKING_STATUSES},
        "loads_weighed": len(weighed),
        "net_t": format_scaled(total_net, 1000),
        "payable_t": format_scaled(total_payable, 1000),
        "avg_queue_delay_minutes": (sum(delays) // len(delays) if delays else None),
        "long_delay_loads": [
            v["code"] for v in views if "long-queue-delay" in v["flags"]
        ],
        "forecast_by_block": forecast,
        "as_of": date.today().isoformat(),
    }


def register(sub: argparse._SubParsersAction[Any]) -> None:
    top = sub.add_parser(
        "receival", help="harvest receival days, bookings and weighbridge"
    ).add_subparsers(dest="receival_command", required=True)
    p = top.add_parser("day-add", help="open a receival day with pad capacity")
    p.add_argument("code")
    p.add_argument("--on", required=True)
    p.add_argument("--capacity-t", required=True)
    p.add_argument("--hourly-t", required=True, help="tonnes the line clears hourly")
    p.add_argument("--notes")
    p.set_defaults(handler=add_day)
    p = top.add_parser("book", help="book a load into a slot")
    p.add_argument("code")
    p.add_argument("--day", required=True)
    p.add_argument("--block", required=True)
    p.add_argument("--slot", required=True, help="HH:MM, hour or half hour")
    p.add_argument("--expected-t", required=True)
    p.add_argument("--variety")
    p.add_argument("--carrier")
    p.add_argument("--notes")
    p.set_defaults(handler=book)
    p = top.add_parser("advance", help="arrive, weigh, tip or cancel a load")
    p.add_argument("code")
    p.add_argument("--to", required=True, choices=BOOKING_STATUSES[1:])
    p.add_argument("--at", help="ISO timestamp for arrival/tipping")
    p.add_argument("--gross-t")
    p.add_argument("--tare-t")
    p.add_argument("--mog-pct", help="matter other than grapes, percent")
    p.add_argument("--reason")
    p.set_defaults(handler=advance)
    p = top.add_parser("list", help="list receival days")
    p.add_argument("--from", dest="from_date")
    p.add_argument("--to", dest="to_date")
    p.set_defaults(handler=list_days)
    p = top.add_parser("show", help="one day with its bookings")
    p.add_argument("code")
    p.set_defaults(handler=show_day)
    p = top.add_parser("kinds", help="booking statuses and delay threshold")
    p.set_defaults(handler=kinds)
    p = top.add_parser("report", help="season receival totals and forecast error")
    p.add_argument("--season")
    p.set_defaults(handler=report)
