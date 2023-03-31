"""Machinery: meter discipline, service due, fuel, downtime, value."""

from __future__ import annotations

from helpers import Cli


def seed(cli: Cli) -> None:
    cli.ok("init")
    cli.ok(
        "machinery",
        "add",
        "TRAC-1",
        "--kind",
        "tractor",
        "--make-model",
        "Fendt 211",
        "--year",
        "2022",
        "--cost",
        "90000",
        "--expected-life-hours",
        "10000",
        "--service-interval-hours",
        "500",
        "--tank-litres",
        "120",
        "--hours",
        "1000",
    )


def test_service_due_from_hours(cli: Cli) -> None:
    seed(cli)
    machine = cli.ok("machinery", "show", "TRAC-1", "--on", "2026-01-01")["machine"]
    assert machine["book_value"] == "$81,000.00"  # 1000 of 10000 hours used
    assert machine["next_service_at_hours"] == "1500"
    assert machine["service_overdue"] is False
    cli.fails(2, "machinery", "hours", "TRAC-1", "--reading", "999")
    machine = cli.ok(
        "machinery", "hours", "TRAC-1", "--reading", "1520", "--on", "2026-03-01"
    )["machine"]
    assert machine["service_overdue"] is True
    overdue = cli.ok("machinery", "list", "--overdue", "--on", "2026-03-01")
    assert overdue["count"] == 1
    machine = cli.ok(
        "machinery",
        "service",
        "TRAC-1",
        "--kind",
        "major",
        "--cost",
        "650",
        "--on",
        "2026-03-05",
    )["machine"]
    assert machine["service_overdue"] is False
    assert machine["next_service_at_hours"] == "2020"
    assert machine["spend_service"] == "$650.00"


def test_fuel_tank_cap_and_cost_per_hour(cli: Cli) -> None:
    seed(cli)
    cli.fails(
        2,
        "machinery",
        "fuel",
        "TRAC-1",
        "--litres",
        "121",
        "--cost",
        "200",
        "--on",
        "2026-02-01",
    )
    machine = cli.ok(
        "machinery",
        "fuel",
        "TRAC-1",
        "--litres",
        "100",
        "--cost",
        "160",
        "--on",
        "2026-02-01",
    )["machine"]
    assert machine["price_per_litre"] == "$1.60"
    assert machine["fuel_per_hour"] == "0.1"
    assert machine["cost_per_hour"] == "$0.16"


def test_breakdown_downtime_and_retire_gate(cli: Cli) -> None:
    seed(cli)
    machine = cli.ok(
        "machinery",
        "breakdown",
        "TRAC-1",
        "--kind",
        "hydraulics",
        "--description",
        "hose burst",
        "--out-of-service",
        "--on",
        "2026-04-01",
    )["machine"]
    assert machine["status"] == "out_of_service"
    breakdown_id = str(machine["breakdown_id"])
    cli.fails(
        1, "machinery", "retire", "TRAC-1", "--reason", "done", "--on", "2026-04-02"
    )
    machine = cli.ok(
        "machinery",
        "repair",
        "TRAC-1",
        "--breakdown",
        breakdown_id,
        "--cost",
        "420",
        "--on",
        "2026-04-06",
    )["machine"]
    assert machine["status"] == "active"
    assert machine["downtime_days"] == 5
    assert machine["spend_repairs"] == "$420.00"
    cli.fails(
        1,
        "machinery",
        "repair",
        "TRAC-1",
        "--breakdown",
        breakdown_id,
        "--on",
        "2026-04-07",
    )
    report = cli.ok("machinery", "report", "--on", "2026-04-10")
    assert report["downtime_days_last_year"] == 5
    assert report["availability_percent"] == 98.6
    machine = cli.ok(
        "machinery",
        "retire",
        "TRAC-1",
        "--reason",
        "replaced",
        "--salvage",
        "30000",
        "--on",
        "2026-05-01",
    )["machine"]
    assert machine["book_value"] == "$30,000.00"
    cli.fails(1, "machinery", "hours", "TRAC-1", "--reading", "2000")


def test_validation(cli: Cli) -> None:
    seed(cli)
    cli.fails(
        1,
        "machinery",
        "add",
        "TRAC-1",
        "--make-model",
        "X",
        "--year",
        "2020",
        "--cost",
        "1000",
    )
    cli.fails(
        2,
        "machinery",
        "add",
        "TRAC-2",
        "--kind",
        "drone",
        "--make-model",
        "X",
        "--year",
        "2020",
        "--cost",
        "1000",
    )
    cli.fails(
        2,
        "machinery",
        "add",
        "TRAC-3",
        "--make-model",
        "X",
        "--year",
        "2020",
        "--cost",
        "1000",
        "--expected-life-hours",
        "400",
        "--service-interval-hours",
        "500",
    )
    cli.fails(2, "machinery", "show", "NOPE")
