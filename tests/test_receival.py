"""Harvest receival: capacity, slots, weighbridge, queue delay."""

from __future__ import annotations

from typing import Any

import pytest
from helpers import Cli

from caskly.receival import net_payable_kg


@pytest.fixture()
def cli(tmp_path: Any, capsys: pytest.CaptureFixture[str]) -> Cli:
    c = Cli(tmp_path / "caskly.db", capsys)
    c.ok("init")
    c.ok("block", "add", "NORTH", "--name", "North Block", "--area-ha", "4")
    c.ok("block", "add", "SOUTH", "--name", "South Block", "--area-ha", "3")
    c.ok(
        "receival",
        "day-add",
        "DAY1",
        "--on",
        "2023-09-10",
        "--capacity-t",
        "60",
        "--hourly-t",
        "15",
    )
    return c


def book(
    cli: Cli,
    code: str,
    slot: str,
    tonnes: str,
    block: str = "NORTH",
    expect: int = 0,
) -> dict[str, Any]:
    argv = (
        "receival",
        "book",
        code,
        "--day",
        "DAY1",
        "--block",
        block,
        "--slot",
        slot,
        "--expected-t",
        tonnes,
    )
    return cli.fails(expect, *argv) if expect else cli.ok(*argv)


def test_weighbridge_arithmetic() -> None:
    figures = net_payable_kg(32_000, 12_000, 30)  # 3.0% MOG
    assert figures == {"net_kg": 20_000, "dockage_kg": 600, "payable_kg": 19_400}


def test_capacity_and_slot_discipline(cli: Cli) -> None:
    book(cli, "L1", "07:00", "12")
    # Slot holds 12 of 15 t hourly; another 4 t does not fit the slot.
    book(cli, "L2", "07:00", "4", expect=2)
    book(cli, "L2", "08:00", "15")
    book(cli, "L3", "09:00", "15", block="SOUTH")
    book(cli, "L4", "10:00", "15", block="SOUTH")
    # Day is at 57 of 60 t; 4 t more overbooks the pad.
    book(cli, "L5", "11:00", "4", expect=2)
    out = book(cli, "L5", "11:00", "3")
    assert out["booking"]["status"] == "booked"
    # Cancelling frees capacity for a replacement load.
    cli.fails(2, "receival", "advance", "L5", "--to", "cancelled")
    cli.ok(
        "receival",
        "advance",
        "L5",
        "--to",
        "cancelled",
        "--reason",
        "picker breakdown",
    )
    book(cli, "L6", "11:00", "3")
    day = cli.ok("receival", "show", "DAY1")["day"]
    assert day["booked_t"] == "60"
    assert "fully-booked" in day["flags"]


def test_load_lifecycle_and_delay(cli: Cli) -> None:
    book(cli, "L1", "07:00", "12")
    # Cannot weigh before arriving, cannot tip before weighing.
    cli.fails(
        1,
        "receival",
        "advance",
        "L1",
        "--to",
        "weighed",
        "--gross-t",
        "24",
        "--tare-t",
        "12",
    )
    cli.ok(
        "receival",
        "advance",
        "L1",
        "--to",
        "arrived",
        "--at",
        "2023-09-10T07:05:00",
    )
    # Tare past gross is refused.
    cli.fails(
        2,
        "receival",
        "advance",
        "L1",
        "--to",
        "weighed",
        "--gross-t",
        "12",
        "--tare-t",
        "24",
    )
    out = cli.ok(
        "receival",
        "advance",
        "L1",
        "--to",
        "weighed",
        "--gross-t",
        "25.2",
        "--tare-t",
        "12",
        "--mog-pct",
        "2.5",
    )
    booking = out["booking"]
    assert booking["net_t"] == "13.2"
    assert booking["dockage_t"] == "0.33"
    assert booking["payable_t"] == "12.87"
    assert booking["variance_pct"] == 10.0
    out = cli.ok(
        "receival",
        "advance",
        "L1",
        "--to",
        "tipped",
        "--at",
        "2023-09-10T11:35:00",
    )
    assert out["booking"]["queue_delay_minutes"] == 270
    assert "long-queue-delay" in out["booking"]["flags"]
    # Tipped fruit cannot be cancelled away.
    cli.fails(
        1,
        "receival",
        "advance",
        "L1",
        "--to",
        "cancelled",
        "--reason",
        "mistake",
    )


def test_report_forecast_by_block(cli: Cli) -> None:
    book(cli, "L1", "07:00", "10")
    book(cli, "L2", "08:00", "10", block="SOUTH")
    for code, gross in (("L1", "23"), ("L2", "21")):
        cli.ok(
            "receival",
            "advance",
            code,
            "--to",
            "arrived",
            "--at",
            "2023-09-10T07:00:00",
        )
        cli.ok(
            "receival",
            "advance",
            code,
            "--to",
            "weighed",
            "--gross-t",
            gross,
            "--tare-t",
            "12",
            "--mog-pct",
            "0",
        )
        cli.ok(
            "receival",
            "advance",
            code,
            "--to",
            "tipped",
            "--at",
            "2023-09-10T08:00:00",
        )
    report = cli.ok("receival", "report", "--season", "2023")
    assert report["net_t"] == "20"
    assert report["forecast_by_block"]["NORTH"]["variance_pct"] == 10.0
    assert report["forecast_by_block"]["SOUTH"]["variance_pct"] == -10.0
    assert report["avg_queue_delay_minutes"] == 60
    kinds = cli.ok("receival", "kinds")
    assert kinds["delay_flag_minutes"] == 180
    days = cli.ok("receival", "list")
    assert [d["code"] for d in days["days"]] == ["DAY1"]
