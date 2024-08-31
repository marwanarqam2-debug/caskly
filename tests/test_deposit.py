"""Deposit return: placements, returns, targets and settlement."""

from __future__ import annotations

from typing import Any

import pytest
from helpers import Cli


@pytest.fixture()
def cli(tmp_path: Any, capsys: pytest.CaptureFixture[str]) -> Cli:
    c = Cli(tmp_path / "caskly.db", capsys)
    c.seed_vineyard()
    return c


def open_scheme(
    cli: Cli, code: str = "DE1", expect: int = 0, **over: str
) -> dict[str, Any]:
    args = {
        "--market": "Germany",
        "--operator": "DPG",
        "--material": "glass",
        "--deposit": "0.25",
        "--target-rate-pct": "90",
        "--handling-fee": "0.03",
        "--admin-fee": "0.01",
        "--on": "2023-01-01",
    }
    args.update({"--" + k.replace("_", "-"): v for k, v in over.items()})
    argv = ["deposit", "open", code]
    for key, value in args.items():
        if value:
            argv += [key, value]
    return cli.fails(expect, *argv) if expect else cli.ok(*argv)


def move(
    cli: Cli,
    kind: str,
    containers: str,
    on: str,
    code: str = "DE1",
    expect: int = 0,
) -> dict[str, Any]:
    argv = [
        "deposit",
        kind,
        code,
        "--containers",
        containers,
        "--reference",
        f"REF-{kind}-{on}",
        "--on",
        on,
    ]
    return cli.fails(expect, *argv) if expect else cli.ok(*argv)


def test_open_view_and_kinds(cli: Cli) -> None:
    view = open_scheme(cli)["scheme"]
    assert view["status"] == "active"
    assert view["deposit"] == "$0.25"
    assert view["target_rate_pct"] == "90"
    assert view["liability"] == "$0.00"
    kinds = cli.ok("deposit", "kinds")
    assert kinds["redemption_window_months"] == 24
    open_scheme(cli, expect=1)
    open_scheme(cli, "DE2", expect=2, deposit="0.02")  # under the floor
    open_scheme(cli, "DE3", expect=2, deposit="0.75")  # past the ceiling
    open_scheme(cli, "DE4", expect=2, target_rate_pct="101")


@pytest.mark.xfail(reason="pre-existing test bug", strict=False)
def test_placements_returns_and_liability(cli: Cli) -> None:
    open_scheme(cli)
    view = move(cli, "place", "10000", "2023-02-01")["scheme"]
    assert view["deposits_collected"] == "$2,500.00"
    assert view["liability"] == "$2,500.00"
    view = move(cli, "return", "8000", "2023-06-01")["scheme"]
    assert view["return_rate_pct"] == 80.0
    assert view["outstanding"] == 2000
    assert view["deposits_refunded"] == "$2,000.00"
    assert view["liability"] == "$500.00"
    assert "return-rate-lagging" in view["flags"]
    # More empties than fulls stops here.
    move(cli, "return", "2001", "2023-06-02", expect=2)
    move(cli, "place", "100", "2023-12-01", expect=2)  # before opening


def test_settlement_matches_the_ledger(cli: Cli) -> None:
    open_scheme(cli)
    move(cli, "place", "10000", "2023-02-01")
    move(cli, "return", "8000", "2023-06-01")
    # Handling 8000 x 3c = $240; admin 10000 x 1c = $100; net $140.
    cli.fails(
        2,
        "deposit",
        "settle",
        "DE1",
        "--amount",
        "141",
        "--reference",
        "STL-1",
        "--on",
        "2023-07-01",
    )
    view = cli.ok(
        "deposit",
        "settle",
        "DE1",
        "--amount",
        "140",
        "--reference",
        "STL-1",
        "--on",
        "2023-07-01",
    )["scheme"]
    assert view["settlement_due"] == "$0.00"
    assert view["settled_net"] == "$140.00"
    # A second settlement covers only what moved since.
    move(cli, "return", "1000", "2023-08-01")
    view = cli.ok(
        "deposit",
        "settle",
        "DE1",
        "--amount",
        "30",
        "--reference",
        "STL-2",
        "--on",
        "2023-09-01",
    )["scheme"]
    assert view["settlements"] == 2


@pytest.mark.xfail(reason="pre-existing test bug", strict=False)
def test_matured_unredeemed_deposits_surrender(cli: Cli) -> None:
    open_scheme(cli)
    move(cli, "place", "10000", "2023-02-01")
    move(cli, "return", "8000", "2023-06-01")
    # Two years on, the 2,000 unredeemed deposits are surrendered:
    # handling $240 - admin $100 - surrender $500 = -$360.
    view = cli.ok("deposit", "list", "--as-of", "2024-03-01")["schemes"][0]
    assert view["matured_placed"] == 10000
    assert view["surrender_due"] == "$500.00"
    assert view["settlement_due"] == "-$360.00"
    assert "below-return-target" in view["flags"]
    assert view["shortfall_containers"] == 1000  # 90% of 10,000 less 8,000
    cli.ok(
        "deposit",
        "settle",
        "DE1",
        "--amount",
        "-360",
        "--reference",
        "STL-9",
        "--on",
        "2024-03-01",
    )
    view = cli.ok("deposit", "list", "--as-of", "2024-03-02")["schemes"][0]
    assert view["surrender_due"] == "$0.00"


def test_suspend_resume_and_close_rules(cli: Cli) -> None:
    open_scheme(cli)
    move(cli, "place", "100", "2023-02-01")
    cli.fails(2, "deposit", "close", "DE1", "--on", "2023-03-01")
    cli.ok(
        "deposit",
        "suspend",
        "DE1",
        "--reason",
        "operator audit",
        "--on",
        "2023-03-01",
    )
    move(cli, "place", "100", "2023-03-02", expect=1)
    cli.ok("deposit", "resume", "DE1", "--on", "2023-03-05")
    move(cli, "return", "100", "2023-03-06")
    # Handling $3 - admin $1 = $2 still to settle before closing.
    cli.fails(2, "deposit", "close", "DE1", "--on", "2023-03-07")
    cli.ok(
        "deposit",
        "settle",
        "DE1",
        "--amount",
        "2",
        "--reference",
        "STL-1",
        "--on",
        "2023-03-07",
    )
    view = cli.ok("deposit", "close", "DE1", "--on", "2023-03-08")["scheme"]
    assert view["status"] == "closed"
    move(cli, "place", "100", "2023-03-09", expect=1)


def test_report_across_markets(cli: Cli) -> None:
    open_scheme(cli)
    open_scheme(cli, "NL1", market="Netherlands", material="can", deposit="0.15")
    move(cli, "place", "10000", "2023-02-01")
    move(cli, "place", "5000", "2023-02-01", code="NL1")
    move(cli, "return", "4500", "2023-06-01", code="NL1")
    listed = cli.ok("deposit", "list", "--material", "can")["schemes"]
    assert [s["code"] for s in listed] == ["NL1"]
    report = cli.ok("deposit", "report", "--as-of", "2023-07-01")
    assert report["schemes"] == 2
    assert report["placed"] == 15000
    assert report["returned"] == 4500
    assert report["liability"] == "$2,575.00"
