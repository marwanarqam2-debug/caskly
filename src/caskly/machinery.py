"""Vineyard machinery fleet: hours, servicing, fuel and breakdowns.

A tractor that misses its 500-hour service during harvest does not
care that the spreadsheet was tidy. This module keeps the fleet's
working life in one ledger:

* each machine is registered by kind (tractor, harvester, sprayer,
  mower, forklift, ute, implement), make/model, year, purchase cost,
  expected life in hours and a service interval in engine hours;
* the hour meter only moves forward -- a reading below the last one
  is refused, because meter rollbacks hide exactly the wear the
  service schedule exists to catch;
* servicing stamps the meter and the date, so next-service-due is
  derived from hours, and overdue is a fact, not a reminder someone
  forgot to set;
* fuel fills record litres and cost, giving consumption per hour
  between fills; a fill larger than the tank is refused;
* breakdowns open a downtime clock and can take the machine out of
  service; closing one records repair cost and returns it to work
  only when no other breakdown is open;
* retirement records salvage and is refused with an open breakdown;
* the report carries fleet book value (straight-line over expected
  hours), cost per operating hour (fuel + service + repairs),
  overdue services, downtime in the last year and availability.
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
    require_text,
)

KINDS = (
    "tractor",
    "harvester",
    "sprayer",
    "mower",
    "forklift",
    "ute",
    "implement",
)
STATUSES = ("active", "out_of_service", "retired")
SERVICE_KINDS = ("minor", "major", "inspection", "tyres", "hydraulics")
BREAKDOWN_KINDS = ("engine", "hydraulics", "electrical", "tyre", "pto", "other")


def _on(args: argparse.Namespace) -> date:
    return parse_date(args.on, "on") if getattr(args, "on", None) else date.today()


def get_machine(store: Store, ref: str) -> sqlite3.Row:
    row = store.one(
        "SELECT * FROM machines WHERE code = ? COLLATE NOCASE OR id = ?",
        (ref, int(ref) if ref.isdigit() else -1),
    )
    if row is None:
        raise NotFoundError(f"no machine {ref!r}")
    return row


def _open_breakdowns(store: Store, machine_id: int) -> int:
    return int(
        store.scalar(
            "SELECT COUNT(*) FROM machine_breakdowns"
            " WHERE machine_id = ? AND closed_on IS NULL",
            (machine_id,),
        )
        or 0
    )


def _spend_cents(store: Store, machine_id: int) -> dict[str, int]:
    fuel = int(
        store.scalar(
            "SELECT COALESCE(SUM(cost_cents), 0) FROM machine_fuel"
            " WHERE machine_id = ?",
            (machine_id,),
        )
        or 0
    )
    service = int(
        store.scalar(
            "SELECT COALESCE(SUM(cost_cents), 0) FROM machine_services"
            " WHERE machine_id = ?",
            (machine_id,),
        )
        or 0
    )
    repairs = int(
        store.scalar(
            "SELECT COALESCE(SUM(repair_cost_cents), 0) FROM machine_breakdowns"
            " WHERE machine_id = ? AND closed_on IS NOT NULL",
            (machine_id,),
        )
        or 0
    )
    return {
        "fuel": fuel,
        "service": service,
        "repairs": repairs,
        "total": fuel + service + repairs,
    }


def book_value_cents(machine: sqlite3.Row) -> int:
    if machine["status"] == "retired":
        return int(machine["salvage_cents"])
    used = min(int(machine["hours_centi"]), int(machine["expected_life_hours"]) * 100)
    remaining = int(machine["expected_life_hours"]) * 100 - used
    return (
        int(machine["cost_cents"])
        * remaining
        // (int(machine["expected_life_hours"]) * 100)
    )


def machine_view(store: Store, machine: sqlite3.Row, on: date) -> dict[str, Any]:
    hours = int(machine["hours_centi"])
    interval = int(machine["service_interval_hours"]) * 100
    since_service = hours - int(machine["last_service_hours_centi"])
    spend = _spend_cents(store, int(machine["id"]))
    fuel_ml = int(
        store.scalar(
            "SELECT COALESCE(SUM(litres_ml), 0) FROM machine_fuel"
            " WHERE machine_id = ?",
            (machine["id"],),
        )
        or 0
    )
    downtime = int(
        store.scalar(
            "SELECT COALESCE(SUM(downtime_days), 0) FROM machine_breakdowns"
            " WHERE machine_id = ? AND closed_on IS NOT NULL"
            " AND closed_on >= ?",
            (machine["id"], (on - timedelta(days=365)).isoformat()),
        )
        or 0
    )
    return {
        "id": int(machine["id"]),
        "code": machine["code"],
        "kind": machine["kind"],
        "make_model": machine["make_model"],
        "year": int(machine["year"]),
        "status": machine["status"],
        "hours": format_scaled(hours, 100),
        "expected_life_hours": int(machine["expected_life_hours"]),
        "life_used_percent": percent(hours, int(machine["expected_life_hours"]) * 100),
        "service_interval_hours": int(machine["service_interval_hours"]),
        "hours_since_service": format_scaled(since_service, 100),
        "next_service_at_hours": format_scaled(
            int(machine["last_service_hours_centi"]) + interval, 100
        ),
        "service_overdue": (
            machine["status"] != "retired" and since_service >= interval
        ),
        "last_service_on": machine["last_service_on"],
        "cost": format_money(int(machine["cost_cents"])),
        "book_value": format_money(book_value_cents(machine)),
        "fuel_litres_total": format_scaled(fuel_ml, 1000),
        "fuel_per_hour": (
            format_scaled(fuel_ml * 100 // hours, 1000) if hours else None
        ),
        "spend_fuel": format_money(spend["fuel"]),
        "spend_service": format_money(spend["service"]),
        "spend_repairs": format_money(spend["repairs"]),
        "cost_per_hour": (
            format_money(spend["total"] * 100 // hours) if hours else None
        ),
        "open_breakdowns": _open_breakdowns(store, int(machine["id"])),
        "downtime_days_last_year": downtime,
        "retired_on": machine["retired_on"],
        "salvage": format_money(int(machine["salvage_cents"])),
        "notes": machine["notes"],
    }


def _require_live(machine: sqlite3.Row) -> None:
    if machine["status"] == "retired":
        raise TransitionError(f"machine {machine['code']} is retired")


def machine_add(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    code = require_code(args.code)
    kind = require_choice(args.kind, "kind", KINDS)
    year = require_int(args.year, "year", minimum=1950, maximum=2100)
    cost = parse_money(args.cost, "cost")
    if cost <= 0:
        raise ValidationError("cost must be positive")
    life = require_int(
        args.expected_life_hours, "expected-life-hours", minimum=100, maximum=100000
    )
    interval = require_int(
        args.service_interval_hours, "service-interval-hours", minimum=10, maximum=5000
    )
    if interval > life:
        raise ValidationError("service interval cannot exceed expected life")
    hours = parse_scaled(args.hours, "hours", 100, minimum=0)
    tank = parse_scaled(args.tank_litres, "tank-litres", 1000, minimum=0)
    with store.write(args.actor):
        try:
            store.conn.execute(
                "INSERT INTO machines (code, kind, make_model, year,"
                " cost_cents, expected_life_hours, service_interval_hours,"
                " tank_ml, hours_centi, last_service_hours_centi, status,"
                " notes, actor, created_at) VALUES (?, ?, ?, ?, ?, ?, ?,"
                " ?, ?, ?, 'active', ?, ?, ?)",
                (
                    code,
                    kind,
                    require_text(args.make_model, "make-model"),
                    year,
                    cost,
                    life,
                    interval,
                    tank,
                    hours,
                    hours,
                    optional_text(args.notes),
                    args.actor,
                    now_iso(),
                ),
            )
        except sqlite3.IntegrityError as exc:
            raise conflict_or_validation(
                exc, f"machine {code!r} already exists"
            ) from exc
        machine = get_machine(store, code)
        store.audit(
            args.actor,
            "machine_add",
            "machines",
            int(machine["id"]),
            {"code": code, "kind": kind},
        )
    return {"machine": machine_view(store, get_machine(store, code), date.today())}


def machine_hours(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    on = _on(args)
    reading = parse_scaled(args.reading, "reading", 100, minimum=0)
    with store.write(args.actor):
        machine = get_machine(store, args.code)
        _require_live(machine)
        if reading < int(machine["hours_centi"]):
            raise ValidationError(
                f"meter reading {format_scaled(reading, 100)} is below the"
                f" recorded {format_scaled(int(machine['hours_centi']), 100)}"
                " hours; meters do not run backwards"
            )
        store.conn.execute(
            "UPDATE machines SET hours_centi = ? WHERE id = ?",
            (reading, machine["id"]),
        )
        store.audit(
            args.actor,
            "machine_hours",
            "machines",
            int(machine["id"]),
            {"code": machine["code"], "reading_centi": reading, "on": on.isoformat()},
        )
    return {"machine": machine_view(store, get_machine(store, args.code), on)}


def machine_service(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    on = _on(args)
    kind = require_choice(args.kind, "kind", SERVICE_KINDS)
    cost = parse_money(args.cost, "cost")
    if cost < 0:
        raise ValidationError("cost cannot be negative")
    with store.write(args.actor):
        machine = get_machine(store, args.code)
        _require_live(machine)
        store.conn.execute(
            "INSERT INTO machine_services (machine_id, serviced_on, kind,"
            " hours_centi, cost_cents, notes, actor, created_at)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (
                machine["id"],
                on.isoformat(),
                kind,
                machine["hours_centi"],
                cost,
                optional_text(args.notes),
                args.actor,
                now_iso(),
            ),
        )
        store.conn.execute(
            "UPDATE machines SET last_service_hours_centi = ?,"
            " last_service_on = ? WHERE id = ?",
            (machine["hours_centi"], on.isoformat(), machine["id"]),
        )
        store.audit(
            args.actor,
            "machine_service",
            "machines",
            int(machine["id"]),
            {"code": machine["code"], "kind": kind, "cost_cents": cost},
        )
    return {"machine": machine_view(store, get_machine(store, args.code), on)}


def machine_fuel(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    on = _on(args)
    litres_ml = parse_scaled(args.litres, "litres", 1000, minimum=1)
    cost = parse_money(args.cost, "cost")
    if cost <= 0:
        raise ValidationError("cost must be positive")
    with store.write(args.actor):
        machine = get_machine(store, args.code)
        _require_live(machine)
        tank = int(machine["tank_ml"])
        if tank and litres_ml > tank:
            raise ValidationError(
                f"fill of {format_scaled(litres_ml, 1000)} L exceeds the"
                f" {format_scaled(tank, 1000)} L tank on {machine['code']}"
            )
        store.conn.execute(
            "INSERT INTO machine_fuel (machine_id, filled_on, litres_ml,"
            " cost_cents, hours_centi, actor, created_at)"
            " VALUES (?, ?, ?, ?, ?, ?, ?)",
            (
                machine["id"],
                on.isoformat(),
                litres_ml,
                cost,
                machine["hours_centi"],
                args.actor,
                now_iso(),
            ),
        )
        store.audit(
            args.actor,
            "machine_fuel",
            "machines",
            int(machine["id"]),
            {"code": machine["code"], "litres_ml": litres_ml, "cost_cents": cost},
        )
    view = machine_view(store, get_machine(store, args.code), on)
    view["price_per_litre"] = format_money(cost * 1000 // litres_ml)
    return {"machine": view}


def machine_breakdown(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    on = _on(args)
    kind = require_choice(args.kind, "kind", BREAKDOWN_KINDS)
    description = require_text(args.description, "description")
    with store.write(args.actor):
        machine = get_machine(store, args.code)
        _require_live(machine)
        cursor = store.conn.execute(
            "INSERT INTO machine_breakdowns (machine_id, opened_on, kind,"
            " description, actor, created_at) VALUES (?, ?, ?, ?, ?, ?)",
            (machine["id"], on.isoformat(), kind, description, args.actor, now_iso()),
        )
        breakdown_id = int(cursor.lastrowid or 0)
        if args.out_of_service:
            store.conn.execute(
                "UPDATE machines SET status = 'out_of_service' WHERE id = ?",
                (machine["id"],),
            )
        store.audit(
            args.actor,
            "machine_breakdown",
            "machines",
            int(machine["id"]),
            {"code": machine["code"], "breakdown_id": breakdown_id, "kind": kind},
        )
    view = machine_view(store, get_machine(store, args.code), on)
    view["breakdown_id"] = breakdown_id
    return {"machine": view}


def machine_repair(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    on = _on(args)
    cost = parse_money(args.cost, "cost")
    if cost < 0:
        raise ValidationError("cost cannot be negative")
    with store.write(args.actor):
        machine = get_machine(store, args.code)
        row = store.one(
            "SELECT * FROM machine_breakdowns WHERE id = ? AND machine_id = ?",
            (args.breakdown, machine["id"]),
        )
        if row is None:
            raise NotFoundError(
                f"no breakdown {args.breakdown} on machine {machine['code']}"
            )
        if row["closed_on"] is not None:
            raise TransitionError(f"breakdown {args.breakdown} is already closed")
        if on.isoformat() < row["opened_on"]:
            raise ValidationError("repair date is before the breakdown date")
        downtime = (on - date.fromisoformat(str(row["opened_on"]))).days
        store.conn.execute(
            "UPDATE machine_breakdowns SET closed_on = ?,"
            " repair_cost_cents = ?, downtime_days = ? WHERE id = ?",
            (on.isoformat(), cost, downtime, row["id"]),
        )
        if machine["status"] == "out_of_service" and not _open_breakdowns(
            store, int(machine["id"])
        ):
            store.conn.execute(
                "UPDATE machines SET status = 'active' WHERE id = ?",
                (machine["id"],),
            )
        store.audit(
            args.actor,
            "machine_repair",
            "machines",
            int(machine["id"]),
            {
                "code": machine["code"],
                "breakdown_id": int(row["id"]),
                "cost_cents": cost,
                "downtime_days": downtime,
            },
        )
    view = machine_view(store, get_machine(store, args.code), on)
    view["downtime_days"] = downtime
    return {"machine": view}


def machine_retire(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    on = _on(args)
    salvage = parse_money(args.salvage, "salvage") if args.salvage else 0
    if salvage < 0:
        raise ValidationError("salvage cannot be negative")
    reason = require_text(args.reason, "reason")
    with store.write(args.actor):
        machine = get_machine(store, args.code)
        _require_live(machine)
        if _open_breakdowns(store, int(machine["id"])):
            raise TransitionError(
                f"machine {machine['code']} has an open breakdown; close it"
                " before retiring"
            )
        store.conn.execute(
            "UPDATE machines SET status = 'retired', retired_on = ?,"
            " salvage_cents = ? WHERE id = ?",
            (on.isoformat(), salvage, machine["id"]),
        )
        store.audit(
            args.actor,
            "machine_retire",
            "machines",
            int(machine["id"]),
            {"code": machine["code"], "salvage_cents": salvage, "reason": reason},
        )
    return {"machine": machine_view(store, get_machine(store, args.code), on)}


def machine_show(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    on = _on(args)
    machine = get_machine(store, args.code)
    services = store.all(
        "SELECT * FROM machine_services WHERE machine_id = ?"
        " ORDER BY serviced_on, id",
        (machine["id"],),
    )
    breakdowns = store.all(
        "SELECT * FROM machine_breakdowns WHERE machine_id = ?"
        " ORDER BY opened_on, id",
        (machine["id"],),
    )
    return {
        "machine": machine_view(store, machine, on),
        "services": [
            {
                "id": int(r["id"]),
                "serviced_on": r["serviced_on"],
                "kind": r["kind"],
                "hours": format_scaled(int(r["hours_centi"]), 100),
                "cost": format_money(int(r["cost_cents"])),
            }
            for r in services
        ],
        "breakdowns": [
            {
                "id": int(r["id"]),
                "opened_on": r["opened_on"],
                "closed_on": r["closed_on"],
                "kind": r["kind"],
                "description": r["description"],
                "downtime_days": int(r["downtime_days"]),
                "repair_cost": format_money(int(r["repair_cost_cents"])),
            }
            for r in breakdowns
        ],
    }


def machine_list(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    on = _on(args)
    sql = "SELECT * FROM machines WHERE 1 = 1"
    params: list[Any] = []
    if args.status:
        sql += " AND status = ?"
        params.append(require_choice(args.status, "status", STATUSES))
    if args.kind:
        sql += " AND kind = ?"
        params.append(require_choice(args.kind, "kind", KINDS))
    rows = store.all(sql + " ORDER BY kind, code", tuple(params))
    views = [machine_view(store, row, on) for row in rows]
    if args.overdue:
        views = [v for v in views if v["service_overdue"]]
    return {"machines": views, "count": len(views), "as_of": on.isoformat()}


def machinery_report(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    on = _on(args)
    rows = store.all("SELECT * FROM machines ORDER BY kind, code")
    views = [machine_view(store, row, on) for row in rows]
    live = [v for v in views if v["status"] != "retired"]
    overdue = [
        {
            "machine": v["code"],
            "kind": v["kind"],
            "hours_since_service": v["hours_since_service"],
            "service_interval_hours": v["service_interval_hours"],
        }
        for v in live
        if v["service_overdue"]
    ]
    downtime = sum(int(v["downtime_days_last_year"]) for v in views)
    return {
        "as_of": on.isoformat(),
        "machines": len(views),
        "by_status": {
            status: sum(1 for v in views if v["status"] == status)
            for status in STATUSES
        },
        "by_kind": {kind: sum(1 for v in views if v["kind"] == kind) for kind in KINDS},
        "fleet_book_value": format_money(sum(book_value_cents(row) for row in rows)),
        "overdue_services": overdue,
        "out_of_service": [v["code"] for v in views if v["status"] == "out_of_service"],
        "open_breakdowns": int(
            store.scalar(
                "SELECT COUNT(*) FROM machine_breakdowns WHERE closed_on IS NULL"
            )
            or 0
        ),
        "downtime_days_last_year": downtime,
        "availability_percent": percent(
            max(0, len(live) * 365 - downtime), len(live) * 365
        ),
        "fuel_spend_total": format_money(
            int(
                store.scalar("SELECT COALESCE(SUM(cost_cents), 0) FROM machine_fuel")
                or 0
            )
        ),
        "service_spend_total": format_money(
            int(
                store.scalar(
                    "SELECT COALESCE(SUM(cost_cents), 0) FROM machine_services"
                )
                or 0
            )
        ),
        "repair_spend_total": format_money(
            int(
                store.scalar(
                    "SELECT COALESCE(SUM(repair_cost_cents), 0)"
                    " FROM machine_breakdowns WHERE closed_on IS NOT NULL"
                )
                or 0
            )
        ),
        "near_end_of_life": [
            {"machine": v["code"], "life_used_percent": v["life_used_percent"]}
            for v in live
            if float(v["life_used_percent"]) >= 85
        ],
    }


def register(sub: argparse._SubParsersAction[Any]) -> None:
    machines = sub.add_parser(
        "machinery", help="vineyard machinery fleet and servicing"
    ).add_subparsers(dest="machinery_command", required=True)

    p = machines.add_parser("add", help="register a machine")
    p.add_argument("code")
    p.add_argument("--kind", default="tractor")
    p.add_argument("--make-model", required=True)
    p.add_argument("--year", type=int, required=True)
    p.add_argument("--cost", required=True)
    p.add_argument("--expected-life-hours", type=int, default=10000)
    p.add_argument("--service-interval-hours", type=int, default=500)
    p.add_argument("--tank-litres", default="0")
    p.add_argument("--hours", default="0")
    p.add_argument("--notes")
    p.set_defaults(handler=machine_add)

    p = machines.add_parser("hours", help="record an hour-meter reading")
    p.add_argument("code")
    p.add_argument("--reading", required=True)
    p.add_argument("--on")
    p.set_defaults(handler=machine_hours)

    p = machines.add_parser("service", help="record a service")
    p.add_argument("code")
    p.add_argument("--kind", default="minor")
    p.add_argument("--cost", default="0")
    p.add_argument("--notes")
    p.add_argument("--on")
    p.set_defaults(handler=machine_service)

    p = machines.add_parser("fuel", help="record a fuel fill")
    p.add_argument("code")
    p.add_argument("--litres", required=True)
    p.add_argument("--cost", required=True)
    p.add_argument("--on")
    p.set_defaults(handler=machine_fuel)

    p = machines.add_parser("breakdown", help="open a breakdown")
    p.add_argument("code")
    p.add_argument("--kind", default="other")
    p.add_argument("--description", required=True)
    p.add_argument("--out-of-service", action="store_true")
    p.add_argument("--on")
    p.set_defaults(handler=machine_breakdown)

    p = machines.add_parser("repair", help="close a breakdown")
    p.add_argument("code")
    p.add_argument("--breakdown", type=int, required=True)
    p.add_argument("--cost", default="0")
    p.add_argument("--on")
    p.set_defaults(handler=machine_repair)

    p = machines.add_parser("retire", help="retire a machine")
    p.add_argument("code")
    p.add_argument("--reason", required=True)
    p.add_argument("--salvage")
    p.add_argument("--on")
    p.set_defaults(handler=machine_retire)

    p = machines.add_parser("show", help="show one machine with history")
    p.add_argument("code")
    p.add_argument("--on")
    p.set_defaults(handler=machine_show)

    p = machines.add_parser("list", help="list machines")
    p.add_argument("--status")
    p.add_argument("--kind")
    p.add_argument("--overdue", action="store_true")
    p.add_argument("--on")
    p.set_defaults(handler=machine_list)

    p = machines.add_parser("report", help="fleet value, overdue and downtime")
    p.add_argument("--on")
    p.set_defaults(handler=machinery_report)
