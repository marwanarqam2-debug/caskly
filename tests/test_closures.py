"""Closures: sampling plans, TCA soak, draws and recalls."""

from __future__ import annotations

from typing import Any

import pytest
from helpers import Cli

from caskly.closures import sampling_plan


@pytest.fixture()
def cli(tmp_path: Any, capsys: pytest.CaptureFixture[str]) -> Cli:
    c = Cli(tmp_path / "caskly.db", capsys)
    c.seed_vineyard()
    return c


def receive(
    cli: Cli, code: str = "CK1", expect: int = 0, **over: str
) -> dict[str, Any]:
    args = {
        "--kind": "natural-cork",
        "--supplier": "CorkCo",
        "--quantity": "10000",
        "--unit-cost": "0.85",
        "--on": "2026-01-05",
    }
    args.update({"--" + k.replace("_", "-"): v for k, v in over.items()})
    argv = ["closures", "receive", code]
    for key, value in args.items():
        if value:
            argv += [key, value]
    return cli.fails(expect, *argv) if expect else cli.ok(*argv)


def inspect(
    cli: Cli, code: str = "CK1", expect: int = 0, **over: str
) -> dict[str, Any]:
    args = {
        "--sampled": "125",
        "--critical": "0",
        "--major": "2",
        "--minor": "5",
        "--tca-ppt": "0.8",
        "--moisture-pct": "6",
        "--on": "2026-01-10",
    }
    args.update({"--" + k.replace("_", "-"): v for k, v in over.items()})
    argv = ["closures", "inspect", code]
    for key, value in args.items():
        if value:
            argv += [key, value]
    return cli.fails(expect, *argv) if expect else cli.ok(*argv)


def test_sampling_plan_bands() -> None:
    assert sampling_plan(400) == (50, 0, 1, 3)
    assert sampling_plan(40) == (40, 0, 1, 3)  # inspected whole
    assert sampling_plan(10_000) == (125, 1, 3, 7)
    assert sampling_plan(200_000) == (500, 3, 10, 21)


def test_receive_quarantine_and_kinds(cli: Cli) -> None:
    view = receive(cli)["lot"]
    assert view["status"] == "quarantined"
    assert view["sampling_plan"]["sample_size"] == 125
    assert view["remaining"] == 10_000
    kinds = cli.ok("closures", "kinds")
    assert kinds["kinds"]["screwcap"]["torque_band_cnm"] == [80, 160]
    assert kinds["tca_ceiling_ppt"] == "1.5"
    receive(cli, expect=1)
    receive(cli, "CK2", expect=2, quantity="0")
    receive(cli, "CK3", expect=2, unit_cost="0")


def test_quarantined_lot_cannot_be_drawn(cli: Cli) -> None:
    receive(cli)
    cli.fails(
        1,
        "closures",
        "draw",
        "CK1",
        "--count",
        "100",
        "--bottling-ref",
        "BOT-1",
        "--on",
        "2026-01-06",
    )


def test_inspection_accepts_within_plan(cli: Cli) -> None:
    receive(cli)
    view = inspect(cli)["lot"]
    assert view["status"] == "accepted"
    assert view["inspections"][0]["verdict"] == "accepted"
    assert view["inspections"][0]["tca_ppt"] == "0.8"
    # A second inspection has no quarantine to release.
    inspect(cli, expect=1)


def test_undersampled_inspection_refused(cli: Cli) -> None:
    receive(cli)
    inspect(cli, expect=2, sampled="50")
    inspect(cli, expect=2, sampled="20000")
    inspect(cli, expect=2, critical="200")


def test_defect_classes_each_fail_the_lot(cli: Cli) -> None:
    receive(cli, "CK1")
    view = inspect(cli, "CK1", critical="2")["lot"]  # accept is 1
    assert view["status"] == "rejected"
    assert "critical" in view["inspections"][0]["failures"]
    receive(cli, "CK2")
    view = inspect(cli, "CK2", major="4")["lot"]
    assert view["status"] == "rejected"
    receive(cli, "CK3")
    view = inspect(cli, "CK3", minor="8")["lot"]
    assert view["status"] == "rejected"


def test_tca_and_moisture_fail_the_lot(cli: Cli) -> None:
    receive(cli, "CK1")
    view = inspect(cli, "CK1", tca_ppt="2.4")["lot"]
    assert view["status"] == "rejected"
    assert "TCA" in view["inspections"][0]["failures"]
    receive(cli, "CK2")
    view = inspect(cli, "CK2", moisture_pct="11")["lot"]
    assert view["status"] == "rejected"
    receive(cli, "CK3")
    inspect(cli, "CK3", expect=2, tca_ppt="")  # cork declares its soak


def test_screwcap_torque_band(cli: Cli) -> None:
    receive(cli, "SC1", kind="screwcap", quantity="5000", unit_cost="0.12")
    view = inspect(
        cli,
        "SC1",
        sampled="125",
        tca_ppt="",
        moisture_pct="",
        torque_cnm="200",
    )["lot"]
    assert view["status"] == "rejected"
    receive(cli, "SC2", kind="screwcap", quantity="5000", unit_cost="0.12")
    view = inspect(
        cli,
        "SC2",
        sampled="125",
        tca_ppt="",
        moisture_pct="",
        torque_cnm="120",
    )["lot"]
    assert view["status"] == "accepted"


def test_draws_deplete_and_cannot_overdraw(cli: Cli) -> None:
    receive(cli, quantity="500")
    inspect(cli, sampled="50", major="1", minor="3")
    cli.fails(
        2,
        "closures",
        "draw",
        "CK1",
        "--count",
        "501",
        "--bottling-ref",
        "BOT-1",
        "--on",
        "2026-01-12",
    )
    view = cli.ok(
        "closures",
        "draw",
        "CK1",
        "--count",
        "450",
        "--bottling-ref",
        "BOT-1",
        "--on",
        "2026-01-12",
    )["lot"]
    assert view["remaining"] == 50
    assert "running-low" in view["flags"]
    view = cli.ok(
        "closures",
        "draw",
        "CK1",
        "--count",
        "50",
        "--bottling-ref",
        "BOT-2",
        "--on",
        "2026-01-13",
    )["lot"]
    assert view["status"] == "depleted"


def test_recall_claim_and_settle(cli: Cli) -> None:
    receive(cli)
    inspect(cli)
    cli.ok(
        "closures",
        "draw",
        "CK1",
        "--count",
        "3000",
        "--bottling-ref",
        "BOT-1",
        "--on",
        "2026-02-01",
    )
    view = cli.ok(
        "closures",
        "recall",
        "CK1",
        "--reason",
        "musty bottles reported",
        "--on",
        "2026-03-01",
    )["lot"]
    assert view["status"] == "recalled"
    assert view["used"] == 3000
    cli.fails(
        1,
        "closures",
        "draw",
        "CK1",
        "--count",
        "10",
        "--bottling-ref",
        "BOT-2",
        "--on",
        "2026-03-02",
    )
    # Lot value is 10,000 x $0.85.
    cli.fails(
        2,
        "closures",
        "claim",
        "CK1",
        "--amount",
        "9000",
        "--reason",
        "taint",
        "--on",
        "2026-03-10",
    )
    cli.fails(
        2,
        "closures",
        "claim",
        "CK1",
        "--amount",
        "100",
        "--reason",
        "taint",
        "--on",
        "2026-10-01",  # past 180 days
    )
    view = cli.ok(
        "closures",
        "claim",
        "CK1",
        "--amount",
        "6000",
        "--reason",
        "taint",
        "--on",
        "2026-03-10",
    )["lot"]
    assert view["claim"] == "$6,000.00"
    cli.fails(
        2,
        "closures",
        "settle",
        "CK1",
        "--amount",
        "6001",
        "--on",
        "2026-04-01",
    )
    view = cli.ok(
        "closures", "settle", "CK1", "--amount", "4500", "--on", "2026-04-01"
    )["lot"]
    assert view["status"] == "closed"


def test_rejected_lot_claim_and_report(cli: Cli) -> None:
    receive(cli, "CK1")
    inspect(cli, "CK1", tca_ppt="3")
    view = cli.ok(
        "closures",
        "claim",
        "CK1",
        "--amount",
        "8500",
        "--reason",
        "TCA failure",
        "--on",
        "2026-01-20",
    )["lot"]
    assert view["claim"] == "$8,500.00"
    receive(cli, "CK2", supplier="OtherCork", on="2026-01-01")
    listed = cli.ok("closures", "list", "--supplier", "OtherCork")["lots"]
    assert [lot["code"] for lot in listed] == ["CK2"]
    report = cli.ok("closures", "report", "--as-of", "2026-03-01")
    assert report["lots"] == 2
    assert report["rejected"] == 1
    assert report["quarantined"] == 1
    assert any("quarantine-stale" in v["flags"] for v in report["flagged"])
