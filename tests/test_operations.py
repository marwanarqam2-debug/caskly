"""Equipment, maintenance and staff-task behaviour."""

from __future__ import annotations

from helpers import Cli


def _seed_equipment(cli: Cli) -> None:
    cli.seed_vineyard()
    cli.ok(
        "equipment",
        "add",
        "TRACTOR-1",
        "--name",
        "Fendt 211",
        "--kind",
        "tractor",
        "--acquired-on",
        "2020-03-01",
        "--service-interval-days",
        "180",
        "--last-serviced-on",
        "2026-01-01",
        "--meter-hours",
        "1200.5",
    )


def test_equipment_service_due_derivation(cli: Cli) -> None:
    _seed_equipment(cli)
    listed = cli.ok("equipment", "list", "--as-of", "2026-07-15")
    (tractor,) = listed["equipment"]
    assert tractor["next_service_due"] == "2026-06-30"
    assert tractor["service_overdue"] is True
    assert tractor["meter_hours"] == "1200.5"
    soon = cli.ok("equipment", "list", "--as-of", "2026-06-20")
    assert soon["equipment"][0]["service_due_soon"] is True
    assert soon["equipment"][0]["service_overdue"] is False
    dup = cli.fails(1, "equipment", "add", "tractor-1", "--name", "Copy")
    assert dup["error"] == "conflict"


def test_maintenance_moves_due_date_and_meter(cli: Cli) -> None:
    _seed_equipment(cli)
    result = cli.ok(
        "equipment",
        "maintenance",
        "TRACTOR-1",
        "--kind",
        "service",
        "--on",
        "2026-07-01",
        "--cost",
        "450.00",
        "--meter-hours",
        "1350",
        "--technician",
        "sam",
    )
    assert result["maintenance"]["cost"] == "$450.00"
    assert result["equipment"]["last_serviced_on"] == "2026-07-01"
    assert result["equipment"]["next_service_due"] == "2026-12-28"
    # A repair does not reset the service clock.
    cli.ok(
        "equipment",
        "maintenance",
        "TRACTOR-1",
        "--kind",
        "repair",
        "--on",
        "2026-08-01",
        "--cost",
        "120",
    )
    shown = cli.ok("equipment", "show", "TRACTOR-1")
    assert shown["equipment"]["last_serviced_on"] == "2026-07-01"
    assert shown["maintenance_cost_total"] == "$570.00"
    assert len(shown["maintenance"]) == 2
    # Meter readings cannot go backwards.
    bad = cli.fails(
        2,
        "equipment",
        "maintenance",
        "TRACTOR-1",
        "--on",
        "2026-08-02",
        "--meter-hours",
        "1000",
    )
    assert bad["error"] == "validation_error"


def test_task_lifecycle_and_priority_order(cli: Cli) -> None:
    _seed_equipment(cli)
    low = cli.ok(
        "task",
        "add",
        "Paint fence",
        "--kind",
        "vineyard",
        "--block",
        "NORTH",
        "--priority",
        "low",
        "--due-on",
        "2026-05-01",
    )["task"]
    urgent = cli.ok(
        "task",
        "add",
        "Fix sprayer pump",
        "--kind",
        "maintenance",
        "--equipment",
        "TRACTOR-1",
        "--priority",
        "urgent",
        "--assignee",
        "sam",
        "--due-on",
        "2026-04-01",
        "--estimate-hours",
        "2.5",
    )["task"]
    assert urgent["equipment_code"] == "TRACTOR-1"
    assert urgent["estimate_hours"] == "2.5"
    listed = cli.ok("task", "list", "--status", "open")
    assert [t["id"] for t in listed["tasks"]] == [urgent["id"], low["id"]]
    started = cli.ok("task", "start", str(urgent["id"]))
    assert started["task"]["status"] == "in_progress"
    again = cli.fails(1, "task", "start", str(urgent["id"]))
    assert again["error"] == "illegal_transition"
    done = cli.ok("task", "complete", str(urgent["id"]), "--on", "2026-04-02")
    assert done["task"]["completed_on"] == "2026-04-02"
    cancelled = cli.ok("task", "cancel", str(low["id"]))
    assert cancelled["task"]["status"] == "cancelled"
    # Maintenance tasks must name their equipment.
    bad = cli.fails(2, "task", "add", "Service something", "--kind", "maintenance")
    assert bad["error"] == "validation_error"


def test_completing_task_can_record_service(cli: Cli) -> None:
    _seed_equipment(cli)
    task = cli.ok(
        "task",
        "add",
        "180-day service",
        "--kind",
        "maintenance",
        "--equipment",
        "TRACTOR-1",
        "--due-on",
        "2026-06-30",
    )["task"]
    cli.ok(
        "task",
        "complete",
        str(task["id"]),
        "--on",
        "2026-06-29",
        "--record-service",
        "--cost",
        "380.50",
        "--technician",
        "sam",
    )
    shown = cli.ok("equipment", "show", "TRACTOR-1")
    assert shown["equipment"]["last_serviced_on"] == "2026-06-29"
    assert shown["maintenance"][0]["cost"] == "$380.50"
    assert "via task" in shown["maintenance"][0]["notes"]


def test_retirement_guards(cli: Cli) -> None:
    _seed_equipment(cli)
    task = cli.ok(
        "task",
        "add",
        "Check hydraulics",
        "--kind",
        "maintenance",
        "--equipment",
        "TRACTOR-1",
    )["task"]
    blocked = cli.fails(1, "equipment", "status", "TRACTOR-1", "retired")
    assert blocked["error"] == "illegal_transition"
    cli.ok("task", "cancel", str(task["id"]))
    retired = cli.ok("equipment", "status", "TRACTOR-1", "retired")
    assert retired["equipment"]["status"] == "retired"
    # Retired is terminal and refuses new work.
    back = cli.fails(1, "equipment", "status", "TRACTOR-1", "active")
    assert back["error"] == "illegal_transition"
    new_task = cli.fails(1, "task", "add", "Use it anyway", "--equipment", "TRACTOR-1")
    assert new_task["error"] == "illegal_transition"
    maint = cli.fails(1, "equipment", "maintenance", "TRACTOR-1", "--on", "2026-09-01")
    assert maint["error"] == "illegal_transition"


def test_ops_report(cli: Cli) -> None:
    _seed_equipment(cli)
    cli.ok(
        "equipment",
        "add",
        "PRESS-1",
        "--name",
        "Pneumatic press",
        "--kind",
        "press",
        "--service-interval-days",
        "365",
        "--last-serviced-on",
        "2026-06-01",
    )
    cli.ok("equipment", "status", "PRESS-1", "maintenance")
    cli.ok(
        "task",
        "add",
        "Prune north rows",
        "--kind",
        "vineyard",
        "--block",
        "NORTH",
        "--due-on",
        "2026-06-01",
    )
    cli.ok("task", "add", "Order bottles", "--due-on", "2026-12-01")
    report = cli.ok("ops", "--as-of", "2026-07-15")
    assert [e["code"] for e in report["service_overdue"]] == ["TRACTOR-1"]
    assert [e["code"] for e in report["equipment_in_maintenance"]] == ["PRESS-1"]
    assert [t["title"] for t in report["overdue_tasks"]] == ["Prune north rows"]
    assert report["tasks_by_status"]["open"] == 2
    overdue = cli.ok("task", "list", "--overdue", "--as-of", "2026-07-15")
    assert len(overdue["tasks"]) == 1
    assert overdue["tasks"][0]["overdue"] is True
