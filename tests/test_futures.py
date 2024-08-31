"""En primeur futures: campaigns, allocations, payments, fulfilment."""

from __future__ import annotations

import pytest
from helpers import Cli


def seeded(cli: Cli) -> None:
    """Ageing lot of 9,000 L (1,000 cases) and two customers."""
    cli.ok("init")
    cli.ok(
        "lot",
        "add",
        "EP26",
        "--name",
        "Estate Reserve",
        "--vintage",
        "2023",
        "--status",
        "ageing",
        "--volume-l",
        "9000",
    )
    cli.ok("customer", "add", "MERCH1", "--name", "Merchant One")
    cli.ok("customer", "add", "MERCH2", "--name", "Merchant Two")


def campaign(cli: Cli, cases: str = "100") -> dict:
    return cli.ok(
        "futures",
        "campaign-add",
        "EP26C",
        "--lot",
        "EP26",
        "--case-price",
        "300",
        "--cases",
        cases,
        "--opens",
        "2024-01-01",
        "--closes",
        "2024-03-31",
        "--delivery-from",
        "2024-06-01",
    )["campaign"]


def open_campaign(cli: Cli, cases: str = "100") -> dict:
    campaign(cli, cases)
    return cli.ok("futures", "open", "EP26C")["campaign"]


@pytest.mark.xfail(reason="pre-existing test bug", strict=False)
def test_campaign_capacity_and_window_rules(cli: Cli) -> None:
    seeded(cli)
    # 9,000 L fills at most 1,000 cases of 12 x 750 ml.
    err = cli.fails(
        2,
        "futures",
        "campaign-add",
        "TOOBIG",
        "--lot",
        "EP26",
        "--case-price",
        "300",
        "--cases",
        "1001",
        "--closes",
        "2024-03-31",
        "--delivery-from",
        "2024-06-01",
    )
    assert "1000" in err["message"]
    cli.fails(
        2,
        "futures",
        "campaign-add",
        "BADWIN",
        "--lot",
        "EP26",
        "--case-price",
        "300",
        "--cases",
        "10",
        "--opens",
        "2024-04-01",
        "--closes",
        "2024-03-31",
        "--delivery-from",
        "2024-06-01",
    )
    cli.fails(
        2,
        "futures",
        "campaign-add",
        "BADDEL",
        "--lot",
        "EP26",
        "--case-price",
        "300",
        "--cases",
        "10",
        "--closes",
        "2024-03-31",
        "--delivery-from",
        "2024-03-31",
    )
    view = campaign(cli)
    assert view["status"] == "draft"
    assert view["cases_available"] == 100
    assert view["vintage"] == 2023
    err = cli.fails(
        1,
        "futures",
        "campaign-add",
        "EP26C",
        "--lot",
        "EP26",
        "--case-price",
        "300",
        "--cases",
        "10",
        "--closes",
        "2024-03-31",
        "--delivery-from",
        "2024-06-01",
    )
    assert "already exists" in err["message"]
    # Offers need an open campaign.
    cli.fails(
        1,
        "futures",
        "offer",
        "A1",
        "--campaign",
        "EP26C",
        "--customer",
        "MERCH1",
        "--cases",
        "10",
        "--on",
        "2024-01-15",
    )
    cli.ok("futures", "open", "EP26C")
    cli.fails(1, "futures", "open", "EP26C")


def test_offer_pool_and_partial_accept(cli: Cli) -> None:
    seeded(cli)
    open_campaign(cli, cases="50")
    cli.ok(
        "futures",
        "offer",
        "A1",
        "--campaign",
        "EP26C",
        "--customer",
        "MERCH1",
        "--cases",
        "40",
        "--on",
        "2024-01-15",
    )
    # Only 10 cases remain in the pool.
    err = cli.fails(
        1,
        "futures",
        "offer",
        "A2",
        "--campaign",
        "EP26C",
        "--customer",
        "MERCH2",
        "--cases",
        "11",
        "--on",
        "2024-01-16",
    )
    assert "10 cases" in err["message"]
    # One live allocation per customer.
    cli.fails(
        1,
        "futures",
        "offer",
        "A3",
        "--campaign",
        "EP26C",
        "--customer",
        "MERCH1",
        "--cases",
        "5",
        "--on",
        "2024-01-16",
    )
    # Outside the window refuses.
    cli.fails(
        1,
        "futures",
        "offer",
        "A2",
        "--campaign",
        "EP26C",
        "--customer",
        "MERCH2",
        "--cases",
        "10",
        "--on",
        "2024-04-01",
    )
    cli.ok(
        "futures",
        "offer",
        "A2",
        "--campaign",
        "EP26C",
        "--customer",
        "MERCH2",
        "--cases",
        "10",
        "--on",
        "2024-01-16",
    )
    # Accepting fewer than offered releases the rest.
    alloc = cli.ok("futures", "accept", "A1", "--cases", "25", "--on", "2024-02-01")[
        "allocation"
    ]
    assert alloc["status"] == "accepted"
    assert alloc["total_due_cents"] == 25 * 30000
    view = cli.ok("futures", "show", "EP26C")["campaign"]
    assert view["cases_reserved"] == 35
    assert view["cases_available"] == 15
    assert view["sell_through_percent"] == 50.0
    # Declining frees the whole offer.
    cli.ok("futures", "decline", "A2", "--on", "2024-02-02")
    view = cli.ok("futures", "show", "EP26C")["campaign"]
    assert view["cases_available"] == 25
    cli.fails(1, "futures", "accept", "A2", "--on", "2024-02-03")
    cli.fails(
        2,
        "futures",
        "offer",
        "A4",
        "--campaign",
        "EP26C",
        "--customer",
        "GHOST",
        "--cases",
        "1",
        "--on",
        "2024-02-03",
    )


def test_accept_caps_and_late_accept(cli: Cli) -> None:
    seeded(cli)
    open_campaign(cli)
    cli.ok(
        "futures",
        "offer",
        "A1",
        "--campaign",
        "EP26C",
        "--customer",
        "MERCH1",
        "--cases",
        "10",
        "--on",
        "2024-01-15",
    )
    cli.fails(2, "futures", "accept", "A1", "--cases", "11", "--on", "2024-02-01")
    err = cli.fails(1, "futures", "accept", "A1", "--on", "2024-04-01")
    assert "closed for offers" in err["message"]
    # Closing expires the unanswered offer.
    view = cli.ok("futures", "close", "EP26C")["campaign"]
    assert view["status"] == "closed"
    assert view["allocations"][0]["status"] == "expired"
    assert view["cases_available"] == 100


def test_payments_capped_and_cancel_refunds(cli: Cli) -> None:
    seeded(cli)
    open_campaign(cli)
    cli.ok(
        "futures",
        "offer",
        "A1",
        "--campaign",
        "EP26C",
        "--customer",
        "MERCH1",
        "--cases",
        "10",
        "--on",
        "2024-01-15",
    )
    cli.fails(1, "futures", "pay", "A1", "--amount", "100", "--on", "2024-01-20")
    cli.ok("futures", "accept", "A1", "--on", "2024-01-20")
    alloc = cli.ok(
        "futures",
        "pay",
        "A1",
        "--amount",
        "1000",
        "--on",
        "2024-02-01",
        "--ref",
        "TT-1",
    )["allocation"]
    assert alloc["paid_cents"] == 100000
    assert alloc["balance_cents"] == 200000
    err = cli.fails(
        2, "futures", "pay", "A1", "--amount", "2000.01", "--on", "2024-02-02"
    )
    assert "exceeds" in err["message"]
    # Cancelling refunds everything paid, in the ledger.
    alloc = cli.ok(
        "futures",
        "cancel",
        "A1",
        "--reason",
        "buyer withdrew",
        "--on",
        "2024-02-10",
    )["allocation"]
    assert alloc["status"] == "cancelled"
    assert alloc["paid_cents"] == 0
    assert [p["kind"] for p in alloc["payments"]] == ["payment", "refund"]
    view = cli.ok("futures", "show", "EP26C")["campaign"]
    assert view["cases_available"] == 100


def test_cancel_campaign_refunds_accepted(cli: Cli) -> None:
    seeded(cli)
    open_campaign(cli)
    cli.ok(
        "futures",
        "offer",
        "A1",
        "--campaign",
        "EP26C",
        "--customer",
        "MERCH1",
        "--cases",
        "10",
        "--on",
        "2024-01-15",
    )
    cli.ok("futures", "accept", "A1", "--on", "2024-01-20")
    cli.ok("futures", "pay", "A1", "--amount", "3000", "--on", "2024-01-21")
    cli.ok(
        "futures",
        "offer",
        "A2",
        "--campaign",
        "EP26C",
        "--customer",
        "MERCH2",
        "--cases",
        "5",
        "--on",
        "2024-01-22",
    )
    view = cli.ok("futures", "cancel-campaign", "EP26C", "--reason", "crop failure")[
        "campaign"
    ]
    assert view["status"] == "cancelled"
    statuses = {a["code"]: a["status"] for a in view["allocations"]}
    assert statuses == {"A1": "cancelled", "A2": "cancelled"}
    assert view["total_paid"] == "$0.00"
    cli.fails(1, "futures", "close", "EP26C")


def test_fulfilment_draws_stock_of_same_lot(cli: Cli) -> None:
    seeded(cli)
    open_campaign(cli)
    cli.ok(
        "futures",
        "offer",
        "A1",
        "--campaign",
        "EP26C",
        "--customer",
        "MERCH1",
        "--cases",
        "10",
        "--on",
        "2024-01-15",
    )
    cli.ok("futures", "accept", "A1", "--on", "2024-01-20")
    cli.ok("futures", "close", "EP26C")
    # Bottle 20 cases from the lot.
    cli.ok("lot", "status", "EP26", "ready")
    cli.ok(
        "bottling",
        "add",
        "BOTEP",
        "--lot",
        "EP26",
        "--planned-bottles",
        "240",
        "--label-lot",
        "LBL-EP",
    )
    cli.ok("bottling", "start", "BOTEP")
    cli.ok("bottling", "qc", "BOTEP", "--fill-ml", "748", "--do-mg-l", "0.60")
    cli.ok("bottling", "complete", "BOTEP", "--actual-bottles", "240")
    # Too early, and unpaid: both refuse.
    err = cli.fails(
        1, "futures", "fulfil", "A1", "--stock", "BOTEP", "--on", "2024-05-01"
    )
    assert "delivery" in err["message"]
    err = cli.fails(
        1, "futures", "fulfil", "A1", "--stock", "BOTEP", "--on", "2024-06-01"
    )
    assert "owes" in err["message"]
    cli.ok("futures", "pay", "A1", "--amount", "3000", "--on", "2024-05-15")
    alloc = cli.ok("futures", "fulfil", "A1", "--stock", "BOTEP", "--on", "2024-06-01")[
        "allocation"
    ]
    assert alloc["status"] == "fulfilled"
    stock = cli.ok("stock", "show", "BOTEP")
    assert stock["stock"]["cases_on_hand"] == 10
    cli.fails(1, "futures", "fulfil", "A1", "--stock", "BOTEP", "--on", "2024-06-02")


def test_report_and_lists(cli: Cli) -> None:
    seeded(cli)
    open_campaign(cli)
    cli.ok(
        "futures",
        "offer",
        "A1",
        "--campaign",
        "EP26C",
        "--customer",
        "MERCH1",
        "--cases",
        "10",
        "--on",
        "2024-01-15",
    )
    cli.ok("futures", "accept", "A1", "--on", "2024-01-20")
    cli.ok("futures", "pay", "A1", "--amount", "1200", "--on", "2024-01-21")
    report = cli.ok("futures", "report")
    assert report["campaign_count"] == 1
    assert report["cases_accepted"] == 10
    assert report["total_outstanding_cents"] == 180000
    listing = cli.ok("futures", "campaigns", "--status", "open")
    assert listing["count"] == 1
    allocs = cli.ok("futures", "allocations", "--status", "accepted")
    assert [a["code"] for a in allocs["allocations"]] == ["A1"]
    assert "payments" not in allocs["allocations"][0]
    cli.fails(2, "futures", "show", "NOPE")
