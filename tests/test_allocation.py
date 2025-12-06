"""Allocation: fair shares, claim windows, waitlist top-ups."""

from __future__ import annotations

from typing import Any

import pytest
from helpers import Cli

from caskly.allocation import fair_shares


@pytest.fixture()
def cli(tmp_path: Any, capsys: pytest.CaptureFixture[str]) -> Cli:
    c = Cli(tmp_path / "caskly.db", capsys)
    c.ok("init")
    for code, name in (
        ("COL1", "Collector One"),
        ("RES1", "Reserve One"),
        ("CLA1", "Classic One"),
        ("CLA2", "Classic Two"),
    ):
        c.ok("customer", "add", code, "--name", name, "--kind", "club")
    return c


def offer(
    cli: Cli, code: str = "ALLOC1", expect: int = 0, **over: str
) -> dict[str, Any]:
    args = {
        "--wine": "Estate Cabernet",
        "--vintage": "2021",
        "--bottles": "60",
        "--price": "90",
        "--max-per-member": "24",
        "--opens-on": "2026-03-01",
        "--closes-on": "2026-03-14",
        "--claim-days": "14",
        "--on": "2026-02-20",
    }
    args.update({("--" + k.replace("_", "-")): v for k, v in over.items()})
    argv = ["allocation", "add", code]
    for key, value in args.items():
        if value:
            argv += [key, value]
    return cli.fails(expect, *argv) if expect else cli.ok(*argv)


def ask(
    cli: Cli,
    customer: str,
    tier: str,
    bottles: str,
    code: str = "ALLOC1",
    on: str = "2026-03-05",
    expect: int = 0,
) -> dict[str, Any]:
    argv = (
        "allocation",
        "request",
        code,
        "--customer",
        customer,
        "--tier",
        tier,
        "--bottles",
        bottles,
        "--on",
        on,
    )
    return cli.fails(expect, *argv) if expect else cli.ok(*argv)


def test_fair_shares_weight_cap_and_round_exactly() -> None:
    # Demand fits supply: everyone filled, cap binds the greedy.
    assert fair_shares([(10, 3), (10, 1)], 60, 24) == [10, 10]
    assert fair_shares([(100, 3), (10, 1)], 60, 24) == [24, 10]
    # Oversubscribed 3:2:1 over 60 bottles splits 30/20/10, then
    # the cap frees 6 from the collector for the other two, 2:1.
    assert fair_shares([(40, 3), (40, 2), (40, 1)], 60, 24) == [24, 24, 12]
    # Largest remainder, earliest request wins the tie.
    assert fair_shares([(10, 1), (10, 1), (10, 1)], 10, 24) == [4, 3, 3]
    # Shares never invent bottles.
    shares = fair_shares([(7, 3), (5, 2), (9, 1), (3, 1)], 13, 6)
    assert sum(shares) == 13
    assert all(share <= 6 for share in shares)


def test_requests_need_an_open_offer_inside_its_window(cli: Cli) -> None:
    offer(cli)
    err = ask(cli, "COL1", "collector", "12", expect=1)
    assert "requests need an open offer" in err["message"]
    cli.ok("allocation", "open", "ALLOC1")
    err = ask(cli, "COL1", "collector", "12", on="2026-02-28", expect=2)
    assert "outside the window" in err["message"]
    err = ask(cli, "COL1", "collector", "12", on="2026-03-15", expect=2)
    assert "outside the window" in err["message"]
    ask(cli, "COL1", "collector", "12")
    err = ask(cli, "COL1", "collector", "6", expect=2)
    assert "already has a live request" in err["message"]


def test_oversubscribed_allocation_follows_the_weights(cli: Cli) -> None:
    offer(cli)
    cli.ok("allocation", "open", "ALLOC1")
    ask(cli, "COL1", "collector", "40")
    ask(cli, "RES1", "reserve", "40")
    ask(cli, "CLA1", "classic", "40")
    err = cli.fails(1, "allocation", "allocate", "ALLOC1")
    assert "allocation runs on a closed offer" in err["message"]
    cli.ok("allocation", "close", "ALLOC1", "--on", "2026-03-14")
    result = cli.ok("allocation", "allocate", "ALLOC1", "--on", "2026-03-15")
    shares = {r["customer_code"]: r["bottles_allocated"] for r in result["requests"]}
    assert shares == {"COL1": 24, "RES1": 24, "CLA1": 12}
    assert result["offer"]["bottles_committed"] == 60
    assert result["offer"]["bottles_uncommitted"] == 0
    assert result["offer"]["oversubscription_pct"] == 100.0
    statuses = {r["customer_code"]: r["status"] for r in result["requests"]}
    assert statuses["CLA1"] == "partially_allocated"
    assert result["requests"][0]["claim_by"] == "2026-03-29"


def test_claims_are_paid_in_full_before_fulfilment(cli: Cli) -> None:
    offer(cli, bottles="24")
    cli.ok("allocation", "open", "ALLOC1")
    ask(cli, "COL1", "collector", "12")
    cli.ok("allocation", "close", "ALLOC1")
    cli.ok("allocation", "allocate", "ALLOC1", "--on", "2026-03-15")
    err = cli.fails(1, "allocation", "fulfil", "ALLOC1", "--customer", "COL1")
    assert "payment in full" in err["message"]
    err = cli.fails(
        2,
        "allocation",
        "pay",
        "ALLOC1",
        "--customer",
        "COL1",
        "--amount",
        "1080.01",
        "--on",
        "2026-03-20",
    )
    assert "passes the" in err["message"]
    part = cli.ok(
        "allocation",
        "pay",
        "ALLOC1",
        "--customer",
        "COL1",
        "--amount",
        "500",
        "--on",
        "2026-03-20",
    )["request"]
    assert part["balance"] == "$580.00"
    assert part["status"] == "allocated"
    paid = cli.ok(
        "allocation",
        "pay",
        "ALLOC1",
        "--customer",
        "COL1",
        "--amount",
        "580",
        "--on",
        "2026-03-21",
    )["request"]
    assert paid["status"] == "paid"
    done = cli.ok("allocation", "fulfil", "ALLOC1", "--customer", "COL1")
    assert done["request"]["status"] == "fulfilled"
    assert done["offer"]["status"] == "fulfilled"
    assert done["offer"]["revenue_collected"] == "$1,080.00"


def test_expired_claims_feed_the_waitlist(cli: Cli) -> None:
    offer(cli, bottles="30", max_per_member="30")
    cli.ok("allocation", "open", "ALLOC1")
    ask(cli, "COL1", "collector", "30")
    ask(cli, "CLA1", "classic", "30")
    cli.ok("allocation", "close", "ALLOC1")
    first = cli.ok("allocation", "allocate", "ALLOC1", "--on", "2026-03-15")
    shares = {r["customer_code"]: r["bottles_allocated"] for r in first["requests"]}
    assert shares == {"COL1": 23, "CLA1": 7}  # 3:1 over 30, remainder up
    # The classic member part-pays, which holds the claim; the
    # collector never pays and lapses after 2026-03-29.
    cli.ok(
        "allocation",
        "pay",
        "ALLOC1",
        "--customer",
        "CLA1",
        "--amount",
        "100",
        "--on",
        "2026-03-20",
    )
    err = cli.fails(
        2,
        "allocation",
        "pay",
        "ALLOC1",
        "--customer",
        "COL1",
        "--amount",
        "100",
        "--on",
        "2026-03-30",
    )
    assert "claim expired" in err["message"]
    swept = cli.ok("allocation", "expire", "ALLOC1", "--on", "2026-03-30")
    assert swept["expired"] == 1
    assert swept["bottles_returned"] == 23
    topped = cli.ok("allocation", "allocate", "ALLOC1", "--on", "2026-03-31")
    shares = {
        r["customer_code"]: (r["bottles_allocated"], r["status"])
        for r in topped["requests"]
    }
    assert shares["CLA1"] == (30, "allocated")  # waitlist filled in full
    balances = {r["customer_code"]: r["balance"] for r in topped["requests"]}
    assert balances["CLA1"] == "$2,600.00"  # 30 x $90 less the $100 held
    assert shares["COL1"] == (0, "expired")
    assert topped["offer"]["bottles_committed"] == 30


def test_decline_returns_bottles_and_cancel_honours_allocations(
    cli: Cli,
) -> None:
    offer(cli, bottles="20", max_per_member="20")
    cli.ok("allocation", "open", "ALLOC1")
    ask(cli, "RES1", "reserve", "20")
    ask(cli, "CLA1", "classic", "20")
    cli.ok("allocation", "close", "ALLOC1")
    cli.ok("allocation", "allocate", "ALLOC1", "--on", "2026-03-15")
    err = cli.fails(
        1, "allocation", "cancel", "ALLOC1", "--reason", "changed our minds"
    )
    assert "honoured, not cancelled" in err["message"]
    declined = cli.ok(
        "allocation",
        "decline",
        "ALLOC1",
        "--customer",
        "RES1",
        "--reason",
        "cellar full",
    )["offer"]
    assert declined["bottles_uncommitted"] == 13
    topped = cli.ok("allocation", "allocate", "ALLOC1", "--on", "2026-03-16")
    shares = {r["customer_code"]: r["bottles_allocated"] for r in topped["requests"]}
    assert shares["CLA1"] == 20


def test_report_counts_fill_by_tier(cli: Cli) -> None:
    offer(cli)
    cli.ok("allocation", "open", "ALLOC1")
    ask(cli, "COL1", "collector", "40")
    ask(cli, "RES1", "reserve", "40")
    ask(cli, "CLA1", "classic", "40")
    cli.ok("allocation", "close", "ALLOC1")
    cli.ok("allocation", "allocate", "ALLOC1", "--on", "2026-03-15")
    report = cli.ok("allocation", "report", "--as-of", "2026-03-16")
    assert report["offers"] == 1
    assert report["closed"] == 1
    assert report["bottles_demanded"] == 120
    assert report["bottles_committed"] == 60
    assert report["tier_fill"]["collector"]["fill_pct"] == 60.0
    assert report["tier_fill"]["classic"]["fill_pct"] == 30.0
    kinds = cli.ok("allocation", "kinds")
    assert kinds["tier_weights"] == {"collector": 3, "reserve": 2, "classic": 1}
    listed = cli.ok("allocation", "list", "--status", "closed")["offers"]
    assert [o["code"] for o in listed] == ["ALLOC1"]
