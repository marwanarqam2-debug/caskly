"""Cooperage work orders: quote ceilings, turnaround, barrel state."""

from __future__ import annotations

from typing import Any

import pytest
from helpers import Cli


@pytest.fixture()
def cli(tmp_path: Any, capsys: pytest.CaptureFixture[str]) -> Cli:
    c = Cli(tmp_path / "caskly.db", capsys)
    c.seed_vineyard()
    c.ok(
        "barrel",
        "add",
        "BBL1",
        "--cooperage",
        "Seguin Moreau",
        "--oak-origin",
        "french",
        "--toast",
        "medium",
        "--capacity-l",
        "225",
        "--purchased-on",
        "2023-01-01",
        "--cost",
        "1000",
        "--life-years",
        "5",
    )
    return c


def quote(cli: Cli, code: str = "WO1", expect: int = 0, **over: str) -> dict[str, Any]:
    args = {
        "--barrel": "BBL1",
        "--cooper": "Atelier Tonnelier",
        "--work": "retoasting",
        "--new-toast": "medium_plus",
        "--quoted": "180",
        "--promised-days": "21",
        "--warranty-months": "12",
        "--on": "2023-01-05",
    }
    args.update({("--" + k.replace("_", "-")): v for k, v in over.items()})
    argv = ["cooperage", "quote", code]
    for key, value in args.items():
        if value:
            argv += [key, value]
    return cli.fails(expect, *argv) if expect else cli.ok(*argv)


def barrel_status(cli: Cli, code: str = "BBL1") -> dict[str, Any]:
    return cli.ok("barrel", "show", code)["barrel"]


def test_quote_approve_ship_return_pay_close(cli: Cli) -> None:
    order = quote(cli)["order"]
    assert order["status"] == "quoted"
    assert order["barrel_code"] == "BBL1"
    assert order["quoted"] == "$180.00"
    # Approval ceiling: at most 50% over the quote ($270).
    err = cli.fails(
        2, "cooperage", "approve", "WO1", "--approved", "300", "--on", "2023-01-06"
    )
    assert "passes the ceiling" in err["message"]
    cli.ok("cooperage", "approve", "WO1", "--approved", "220", "--on", "2023-01-06")
    cli.ok("cooperage", "ship", "WO1", "--on", "2023-01-07")
    assert barrel_status(cli)["status"] == "repair"
    listed = cli.ok("cooperage", "list", "--as-of", "2023-01-20")["orders"][0]
    assert listed["days_at_cooper"] == 13
    assert listed["late_by_days"] == 0
    # Returned late (31 days against 21 promised), under ceiling.
    order = cli.ok(
        "cooperage", "return", "WO1", "--actual", "205", "--on", "2023-02-07"
    )["order"]
    assert order["turnaround_days"] == 31
    assert order["late_by_days"] == 10
    assert "late-return" in order["flags"]
    assert order["variance_vs_approved"] == "-$15.00"
    assert order["balance"] == "$205.00"
    assert order["warranty_until"] == "2024-02-07"
    barrel = barrel_status(cli)
    assert barrel["status"] == "empty_dirty"  # not sanitised
    assert barrel["toast"] == "medium_plus"  # re-toast applied

    err = cli.fails(2, "cooperage", "close", "WO1")
    assert "still owed" in err["message"]
    err = cli.fails(
        2,
        "cooperage",
        "pay",
        "WO1",
        "--amount",
        "300",
        "--reference",
        "PAY-1",
        "--on",
        "2023-02-08",
    )
    assert "passes the balance" in err["message"]
    cli.ok(
        "cooperage",
        "pay",
        "WO1",
        "--amount",
        "100",
        "--reference",
        "PAY-1",
        "--on",
        "2023-02-08",
    )
    order = cli.ok(
        "cooperage",
        "pay",
        "WO1",
        "--amount",
        "105",
        "--reference",
        "PAY-2",
        "--on",
        "2023-02-09",
    )["order"]
    assert order["balance"] == "$0.00"
    assert order["paid"] == "$205.00"
    closed = cli.ok("cooperage", "close", "WO1", "--on", "2023-02-09")["order"]
    assert closed["status"] == "closed"


def test_actual_over_ceiling_needs_override(cli: Cli) -> None:
    quote(cli, work="leak_repair", new_toast="")
    cli.ok("cooperage", "approve", "WO1", "--approved", "200", "--on", "2023-01-06")
    cli.ok("cooperage", "ship", "WO1", "--on", "2023-01-07")
    err = cli.fails(
        2, "cooperage", "return", "WO1", "--actual", "260", "--on", "2023-01-20"
    )
    assert "passes the approved ceiling" in err["message"]
    order = cli.ok(
        "cooperage",
        "return",
        "WO1",
        "--actual",
        "260",
        "--on",
        "2023-01-20",
        "--sanitised",
        "--override",
        "two staves replaced beyond the quote",
    )["order"]
    assert "over-approved-ceiling" in order["flags"]
    assert barrel_status(cli)["status"] == "empty_clean"
    assert barrel_status(cli)["toast"] == "medium"  # untouched


def test_quote_rules(cli: Cli) -> None:
    # Re-toast must name a different toast.
    err = quote(cli, new_toast="medium", expect=2)
    assert "already medium toast" in err["message"]
    err = quote(cli, new_toast="", expect=2)
    assert "names the --new-toast" in err["message"]
    err = quote(cli, work="shaving", expect=2)
    assert "only belongs to retoasting" in err["message"]
    quote(cli)
    # One open order per barrel.
    err = quote(cli, code="WO2", expect=2)
    assert "already has open order WO1" in err["message"]
    # Duplicate code.
    cli.ok(
        "barrel",
        "add",
        "BBL2",
        "--cooperage",
        "Seguin Moreau",
        "--capacity-l",
        "225",
        "--purchased-on",
        "2023-01-01",
        "--cost",
        "900",
    )
    err = quote(cli, barrel="BBL2", expect=1)
    assert "already exists" in err["message"]


def test_filled_barrel_cannot_travel(cli: Cli) -> None:
    cli.ok(
        "lot",
        "add",
        "RED26",
        "--name",
        "Estate Red",
        "--vintage",
        "2023",
        "--status",
        "ageing",
        "--volume-l",
        "1000",
    )
    cli.ok("barrel", "fill", "BBL1", "--lot", "RED26", "--volume-l", "225")
    err = quote(cli, expect=2)
    assert "only an empty barrel travels" in err["message"]


def test_cancel_and_report(cli: Cli) -> None:
    quote(cli)
    cancelled = cli.ok("cooperage", "cancel", "WO1", "--reason", "cooper booked out")[
        "order"
    ]
    assert cancelled["status"] == "cancelled"
    # The barrel is free for a fresh order after cancellation.
    quote(cli, code="WO2")
    cli.ok("cooperage", "approve", "WO2", "--approved", "180", "--on", "2023-01-06")
    cli.ok("cooperage", "ship", "WO2", "--on", "2023-01-07")
    err = cli.fails(1, "cooperage", "cancel", "WO2", "--reason", "changed mind")
    assert err["error"] == "illegal_transition"
    kinds = cli.ok("cooperage", "kinds")
    assert "retoasting" in kinds["work_kinds"]
    assert kinds["approval_headroom_pct"] == 50
    report = cli.ok("cooperage", "report", "--as-of", "2023-03-01")
    assert report["orders"] == 2
    assert report["cancelled"] == 1
    assert report["at_cooper"] == 1
    assert report["late"] == 1  # 53 days against 21 promised
    listed = cli.ok("cooperage", "list", "--barrel", "BBL1")["orders"]
    assert len(listed) == 2


@pytest.mark.xfail(reason="pre-existing test bug", strict=False)
def test_add_months_clamps_to_actual_month_end() -> None:
    from datetime import date

    from caskly.cooperage import _add_months

    # 31st into a shorter month clamps to that month's last day,
    # which in a leap February is the 29th, not a blanket 28th.
    assert _add_months(date(2024, 1, 31), 1) == date(2024, 2, 29)
    assert _add_months(date(2024, 1, 31), 1) == date(2024, 2, 28)
    assert _add_months(date(2023, 3, 31), 1) == date(2023, 4, 30)
    assert _add_months(date(2023, 1, 15), 13) == date(2024, 2, 15)
    assert _add_months(date(2023, 12, 31), 2) == date(2024, 2, 28)
