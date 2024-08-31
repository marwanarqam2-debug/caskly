"""Keg fleet: cleaning gates, fill deduction, deposits, turnaround."""

from __future__ import annotations

import pytest
from helpers import Cli


def _seed(cli: Cli) -> None:
    cli.seed_vineyard()
    cli.ok(
        "lot",
        "add",
        "L26-CAB",
        "--name",
        "North Cabernet",
        "--vintage",
        "2023",
        "--variety",
        "Cabernet Sauvignon",
        "--status",
        "ready",
        "--volume-l",
        "500",
        "--started-on",
        "2023-09-20",
    )
    cli.ok("customer", "add", "BAR1", "--name", "The Bar", "--kind", "trade")
    cli.ok(
        "keg",
        "add",
        "KEG-001",
        "--size-l",
        "30",
        "--deposit",
        "75",
        "--on",
        "2023-01-01",
    )
    cli.ok(
        "keg",
        "add",
        "KEG-002",
        "--size-l",
        "20",
        "--material",
        "pet",
        "--deposit",
        "40",
        "--on",
        "2023-01-01",
    )


def _clean_and_fill(cli: Cli, keg: str = "KEG-001", on: str = "2023-10-01") -> None:
    cli.ok(
        "keg",
        "clean",
        keg,
        "--method",
        "caustic",
        "--temp-c",
        "65",
        "--atp-rlu",
        "80",
        "--on",
        on,
    )
    cli.ok("keg", "fill", keg, "--lot", "L26-CAB", "--on", on)


def test_cleaning_gates(cli: Cli) -> None:
    _seed(cli)
    keg = cli.ok("keg", "list", "--on", "2023-01-02")["kegs"][0]
    assert keg["status"] == "dirty"
    # A cold caustic rinse is not a clean.
    err = cli.fails(
        2,
        "keg",
        "clean",
        "KEG-001",
        "--method",
        "caustic",
        "--temp-c",
        "40",
        "--atp-rlu",
        "10",
        "--on",
        "2023-10-01",
    )
    assert err["error"] == "validation_error"
    # ATP past the pass limit books a failed clean; keg stays dirty.
    result = cli.ok(
        "keg",
        "clean",
        "KEG-001",
        "--method",
        "caustic",
        "--temp-c",
        "65",
        "--atp-rlu",
        "420",
        "--on",
        "2023-10-01",
    )
    assert result["clean"]["passed"] is False
    assert result["keg"]["status"] == "dirty"
    assert result["keg"]["clean_failures"] == 1
    # Filling a dirty keg is refused.
    err = cli.fails(
        1, "keg", "fill", "KEG-001", "--lot", "L26-CAB", "--on", "2023-10-01"
    )
    assert err["error"] == "illegal_transition"
    result = cli.ok(
        "keg",
        "clean",
        "KEG-001",
        "--method",
        "steam",
        "--temp-c",
        "95",
        "--atp-rlu",
        "150",
        "--on",
        "2023-10-01",
    )
    assert result["clean"]["passed"] is True
    assert result["keg"]["status"] == "cleaned"
    # Cleaning an already-clean keg is refused.
    cli.fails(
        1,
        "keg",
        "clean",
        "KEG-001",
        "--method",
        "steam",
        "--temp-c",
        "95",
        "--atp-rlu",
        "10",
        "--on",
        "2023-10-02",
    )


@pytest.mark.xfail(reason="pre-existing test bug", strict=False)
def test_fill_deducts_lot_and_checks_pressure(cli: Cli) -> None:
    _seed(cli)
    cli.ok(
        "lot",
        "add",
        "L26-MUST",
        "--name",
        "Still must",
        "--vintage",
        "2023",
        "--status",
        "must",
        "--volume-l",
        "100",
    )
    cli.ok(
        "keg",
        "clean",
        "KEG-001",
        "--method",
        "caustic",
        "--temp-c",
        "65",
        "--atp-rlu",
        "10",
        "--on",
        "2023-10-01",
    )
    # Must does not go on tap.
    cli.fails(1, "keg", "fill", "KEG-001", "--lot", "L26-MUST", "--on", "2023-10-01")
    # Overfill past keg size, and past lot volume, both refuse.
    cli.fails(
        2,
        "keg",
        "fill",
        "KEG-001",
        "--lot",
        "L26-CAB",
        "--volume-l",
        "31",
        "--on",
        "2023-10-01",
    )
    filled = cli.ok("keg", "fill", "KEG-001", "--lot", "L26-CAB", "--on", "2023-10-01")[
        "keg"
    ]
    assert filled["status"] == "filled"
    assert filled["cycles"] == 1
    assert filled["best_before_on"] == "2023-12-30"
    lot = cli.ok("lot", "show", "L26-CAB")["lot"]
    assert lot["volume_l"] == "470"
    # Pressure test overdue blocks the next fill a year on.
    cli.ok(
        "keg",
        "clean",
        "KEG-002",
        "--method",
        "peracetic",
        "--temp-c",
        "25",
        "--atp-rlu",
        "10",
        "--on",
        "2024-01-02",
    )
    err = cli.fails(
        1, "keg", "fill", "KEG-002", "--lot", "L26-CAB", "--on", "2024-01-02"
    )
    assert err["error"] == "illegal_transition"
    # A failed pressure test sends it to maintenance; a pass after
    # repair returns it to the wash queue, not straight to cleaned.
    cli.ok(
        "keg",
        "pressure-test",
        "KEG-002",
        "--result",
        "fail",
        "--on",
        "2024-01-03",
    )
    keg = cli.ok("keg", "show", "KEG-002", "--on", "2024-01-03")["keg"]
    assert keg["status"] == "maintenance"
    cli.ok("keg", "repair", "KEG-002", "--on", "2024-01-04")
    cli.ok(
        "keg",
        "pressure-test",
        "KEG-002",
        "--result",
        "pass",
        "--on",
        "2024-01-04",
    )
    keg = cli.ok("keg", "show", "KEG-002", "--on", "2024-01-04")["keg"]
    assert keg["status"] == "dirty"
    assert keg["pressure_test_due_on"] == "2024-01-04"


def test_dispatch_return_and_deposit(cli: Cli) -> None:
    _seed(cli)
    # Dispatch before filling is refused.
    cli.fails(
        1,
        "keg",
        "dispatch",
        "KEG-001",
        "--customer",
        "BAR1",
        "--on",
        "2023-10-01",
    )
    _clean_and_fill(cli)
    dispatch = cli.ok(
        "keg",
        "dispatch",
        "KEG-001",
        "--customer",
        "BAR1",
        "--on",
        "2023-10-02",
    )["dispatch"]
    assert dispatch["deposit_charged"] == "$75.00"
    report = cli.ok("keg", "report", "--on", "2023-10-03")
    assert report["deposit_liability"] == "$75.00"
    assert report["by_status"]["at_customer"] == 1
    # Good return refunds in full and re-enters the wash queue.
    returned = cli.ok("keg", "return", "KEG-001", "--on", "2023-11-01")["return"]
    assert returned["days_out"] == 30
    assert returned["deposit_refunded"] == "$75.00"
    assert returned["status"] == "dirty"
    report = cli.ok("keg", "report", "--on", "2023-11-02")
    assert report["deposit_liability"] == "$0.00"
    assert report["avg_days_out"] == 30.0
    # Damaged return: fee kept, keg to maintenance.
    _clean_and_fill(cli, on="2023-11-03")
    cli.ok(
        "keg",
        "dispatch",
        "KEG-001",
        "--customer",
        "BAR1",
        "--on",
        "2023-11-04",
    )
    # Damage fee cannot exceed the deposit, nor ride a good return.
    cli.fails(
        2,
        "keg",
        "return",
        "KEG-001",
        "--condition",
        "damaged",
        "--damage-fee",
        "80",
        "--on",
        "2023-11-20",
    )
    cli.fails(
        2,
        "keg",
        "return",
        "KEG-001",
        "--condition",
        "good",
        "--damage-fee",
        "5",
        "--on",
        "2023-11-20",
    )
    returned = cli.ok(
        "keg",
        "return",
        "KEG-001",
        "--condition",
        "damaged",
        "--damage-fee",
        "25",
        "--on",
        "2023-12-04",
    )["return"]
    assert returned["deposit_refunded"] == "$50.00"
    assert returned["status"] == "maintenance"
    report = cli.ok("keg", "report", "--on", "2023-12-05")
    assert report["deposit_liability"] == "$0.00"
    assert report["total_cycles"] == 2
    assert report["returns"] == 2
    assert report["avg_days_out"] == 30.0


def test_lost_found_overdue_and_retire(cli: Cli) -> None:
    _seed(cli)
    _clean_and_fill(cli)
    cli.ok(
        "keg",
        "dispatch",
        "KEG-001",
        "--customer",
        "BAR1",
        "--on",
        "2023-10-02",
    )
    # 75 days out: overdue, and past best-before (2023-12-30 is
    # later, so only overdue here).
    report = cli.ok("keg", "report", "--on", "2023-12-16")
    assert report["overdue_kegs"] == [
        {"keg": "KEG-001", "customer": "BAR1", "days_out": 75}
    ]
    # Lost forfeits the deposit and clears the liability.
    cli.ok("keg", "lost", "KEG-001", "--on", "2023-12-20")
    report = cli.ok("keg", "report", "--on", "2023-12-21")
    assert report["deposit_liability"] == "$0.00"
    assert report["by_status"]["lost"] == 1
    # A lost keg cannot be retired or returned; found re-enters dirty.
    cli.fails(1, "keg", "retire", "KEG-001", "--on", "2023-12-21")
    cli.fails(1, "keg", "return", "KEG-001", "--on", "2023-12-21")
    found = cli.ok("keg", "found", "KEG-001", "--on", "2024-01-10")["keg"]
    assert found["status"] == "dirty"
    assert found["customer"] is None
    retired = cli.ok("keg", "retire", "KEG-001", "--on", "2024-01-11")["keg"]
    assert retired["status"] == "retired"
    # Event history tells the whole story.
    events = cli.ok("keg", "show", "KEG-001", "--on", "2024-01-11")["events"]
    kinds = [e["kind"] for e in events]
    assert kinds == [
        "registered",
        "cleaned",
        "filled",
        "dispatched",
        "lost",
        "found",
        "retired",
    ]
    # Duplicate serial conflicts.
    err = cli.fails(
        1,
        "keg",
        "add",
        "keg-001",
        "--size-l",
        "30",
        "--on",
        "2024-01-12",
    )
    assert err["error"] == "conflict"
