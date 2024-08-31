"""Wine auctions: catalogue, bidding rules, hammer, settlement."""

from __future__ import annotations

from helpers import Cli


def seed(cli: Cli) -> None:
    cli.ok("init")
    cli.ok(
        "auction",
        "add",
        "SPR26",
        "--title",
        "Spring library sale",
        "--held-on",
        "2023-04-18",
        "--venue",
        "Barrel hall",
        "--buyer-premium-percent",
        "15",
        "--min-increment",
        "10",
        "--settlement-days",
        "14",
    )
    cli.ok(
        "auction",
        "lot-add",
        "SPR26",
        "--lot",
        "1",
        "--wine",
        "Reserve Shiraz",
        "--vintage",
        "2015",
        "--bottles",
        "12",
        "--reserve",
        "600",
        "--estimate-low",
        "650",
        "--estimate-high",
        "900",
        "--seller",
        "Estate library",
    )
    cli.ok(
        "auction",
        "lot-add",
        "SPR26",
        "--lot",
        "2",
        "--wine",
        "Chardonnay",
        "--vintage",
        "2019",
        "--bottles",
        "6",
        "--reserve",
        "300",
    )
    cli.ok(
        "auction",
        "lot-add",
        "SPR26",
        "--lot",
        "3",
        "--wine",
        "Sparkling",
        "--vintage",
        "2020",
        "--bottles",
        "6",
        "--reserve",
        "200",
    )


def test_catalogue_rules(cli: Cli) -> None:
    cli.ok("init")
    cli.ok("auction", "add", "A1", "--title", "Sale", "--held-on", "2023-04-18")
    # Cannot open an empty auction.
    err = cli.fails(1, "auction", "open", "A1")
    assert "no catalogued lots" in err["message"]
    # Duplicate code and duplicate lot number conflict.
    cli.fails(
        1,
        "auction",
        "add",
        "A1",
        "--title",
        "Again",
        "--held-on",
        "2023-04-19",
    )
    cli.ok(
        "auction",
        "lot-add",
        "A1",
        "--lot",
        "1",
        "--wine",
        "Shiraz",
        "--vintage",
        "2015",
        "--reserve",
        "100",
    )
    cli.fails(
        1,
        "auction",
        "lot-add",
        "A1",
        "--lot",
        "1",
        "--wine",
        "Merlot",
        "--vintage",
        "2016",
        "--reserve",
        "100",
    )
    # Reserve above the high estimate and inverted estimates refuse.
    cli.fails(
        2,
        "auction",
        "lot-add",
        "A1",
        "--lot",
        "2",
        "--wine",
        "Merlot",
        "--vintage",
        "2016",
        "--reserve",
        "500",
        "--estimate-low",
        "200",
        "--estimate-high",
        "400",
    )
    cli.fails(
        2,
        "auction",
        "lot-add",
        "A1",
        "--lot",
        "2",
        "--wine",
        "Merlot",
        "--vintage",
        "2016",
        "--reserve",
        "100",
        "--estimate-low",
        "400",
        "--estimate-high",
        "200",
    )
    cli.ok("auction", "open", "A1")
    # Catalogue is frozen once open.
    cli.fails(
        1,
        "auction",
        "lot-add",
        "A1",
        "--lot",
        "2",
        "--wine",
        "Merlot",
        "--vintage",
        "2016",
        "--reserve",
        "100",
    )
    cli.fails(2, "auction", "show", "NOPE")
    cli.fails(2, "auction", "lot-show", "A1", "--lot", "99")


def test_bidding_increment_and_reserve(cli: Cli) -> None:
    seed(cli)
    # No bidding before the auction opens.
    cli.fails(
        1,
        "auction",
        "bid",
        "SPR26",
        "--lot",
        "1",
        "--bidder",
        "Ana",
        "--amount",
        "500",
        "--on",
        "2023-04-18",
    )
    cli.ok("auction", "open", "SPR26")
    # Opening bid may sit below reserve.
    lot = cli.ok(
        "auction",
        "bid",
        "SPR26",
        "--lot",
        "1",
        "--bidder",
        "Ana",
        "--amount",
        "500",
        "--on",
        "2023-04-18",
    )["lot"]
    assert lot["status"] == "open"
    assert lot["reserve_met"] is False
    # Next bid must beat the high by the $10 increment.
    err = cli.fails(
        1,
        "auction",
        "bid",
        "SPR26",
        "--lot",
        "1",
        "--bidder",
        "Ben",
        "--amount",
        "505",
        "--on",
        "2023-04-18",
    )
    assert "minimum increment" in err["message"]
    cli.ok(
        "auction",
        "bid",
        "SPR26",
        "--lot",
        "1",
        "--bidder",
        "Ben",
        "--amount",
        "510",
        "--on",
        "2023-04-18",
    )
    # Below reserve the hammer refuses; passing is the way out.
    err = cli.fails(
        1,
        "auction",
        "hammer",
        "SPR26",
        "--lot",
        "1",
        "--on",
        "2023-04-18",
    )
    assert "below" in err["message"] and "reserve" in err["message"]
    # A lot under bid cannot be withdrawn.
    cli.fails(1, "auction", "lot-withdraw", "SPR26", "--lot", "1")
    lot = cli.ok(
        "auction",
        "bid",
        "SPR26",
        "--lot",
        "1",
        "--bidder",
        "Ana",
        "--amount",
        "650",
        "--on",
        "2023-04-18",
    )["lot"]
    assert lot["reserve_met"] is True
    # Reserve met: passing refuses, hammer sells.
    cli.fails(1, "auction", "pass", "SPR26", "--lot", "1", "--on", "2023-04-18")
    lot = cli.ok("auction", "hammer", "SPR26", "--lot", "1", "--on", "2023-04-18")[
        "lot"
    ]
    assert lot["status"] == "sold"
    assert lot["buyer"] == "Ana"
    assert lot["hammer_cents"] == 65000
    # 15% buyer premium on $650 is $97.50.
    assert lot["buyer_premium"] == "$97.50"
    assert lot["total_due_cents"] == 74750
    assert lot["settlement"] == "unpaid"
    # Sold lots take no more bids.
    cli.fails(
        1,
        "auction",
        "bid",
        "SPR26",
        "--lot",
        "1",
        "--bidder",
        "Ben",
        "--amount",
        "700",
        "--on",
        "2023-04-18",
    )


def test_pass_withdraw_close_and_cancel(cli: Cli) -> None:
    seed(cli)
    cli.ok("auction", "open", "SPR26")
    # Withdraw an unbid lot; pass a no-bid lot and a below-reserve lot.
    lot = cli.ok("auction", "lot-withdraw", "SPR26", "--lot", "3")["lot"]
    assert lot["status"] == "withdrawn"
    cli.ok(
        "auction",
        "bid",
        "SPR26",
        "--lot",
        "2",
        "--bidder",
        "Ana",
        "--amount",
        "250",
        "--on",
        "2023-04-18",
    )
    lot = cli.ok("auction", "pass", "SPR26", "--lot", "2", "--on", "2023-04-18")["lot"]
    assert lot["status"] == "unsold"
    # Cannot close while lot 1 is still catalogued.
    err = cli.fails(1, "auction", "close", "SPR26")
    assert "still has 1 lot" in err["message"]
    cli.ok("auction", "pass", "SPR26", "--lot", "1", "--on", "2023-04-18")
    auction = cli.ok("auction", "close", "SPR26")["auction"]
    assert auction["status"] == "closed"
    assert auction["lots_unsold"] == 2
    assert auction["lots_withdrawn"] == 1
    # A separate auction cancels cleanly before anything sells...
    cli.ok(
        "auction",
        "add",
        "AUT26",
        "--title",
        "Autumn",
        "--held-on",
        "2023-10-03",
    )
    auction = cli.ok("auction", "cancel", "AUT26")["auction"]
    assert auction["status"] == "cancelled"
    # ...but not after a sale.
    cli.ok(
        "auction",
        "add",
        "WIN26",
        "--title",
        "Winter",
        "--held-on",
        "2023-07-11",
    )
    cli.ok(
        "auction",
        "lot-add",
        "WIN26",
        "--lot",
        "1",
        "--wine",
        "Port",
        "--vintage",
        "2005",
        "--reserve",
        "100",
    )
    cli.ok("auction", "open", "WIN26")
    cli.ok(
        "auction",
        "bid",
        "WIN26",
        "--lot",
        "1",
        "--bidder",
        "Ana",
        "--amount",
        "120",
        "--on",
        "2023-07-11",
    )
    cli.ok("auction", "hammer", "WIN26", "--lot", "1", "--on", "2023-07-11")
    cli.fails(1, "auction", "cancel", "WIN26")


def test_settlement_ledger_and_overdue(cli: Cli) -> None:
    seed(cli)
    cli.ok("auction", "open", "SPR26")
    cli.ok(
        "auction",
        "bid",
        "SPR26",
        "--lot",
        "1",
        "--bidder",
        "Ana",
        "--amount",
        "800",
        "--on",
        "2023-04-18",
    )
    cli.ok("auction", "hammer", "SPR26", "--lot", "1", "--on", "2023-04-18")
    # Total due $800 + 15% = $920. Overpayment refuses.
    err = cli.fails(
        1,
        "auction",
        "pay",
        "SPR26",
        "--lot",
        "1",
        "--amount",
        "920.01",
        "--on",
        "2023-04-20",
    )
    assert "exceeds" in err["message"]
    # Unsold/catalogued lots take no payments.
    cli.fails(
        1,
        "auction",
        "pay",
        "SPR26",
        "--lot",
        "2",
        "--amount",
        "10",
        "--on",
        "2023-04-20",
    )
    lot = cli.ok(
        "auction",
        "pay",
        "SPR26",
        "--lot",
        "1",
        "--amount",
        "400",
        "--method",
        "card",
        "--on",
        "2023-04-20",
    )["lot"]
    assert lot["settlement"] == "part_paid"
    assert lot["outstanding_cents"] == 52000
    # Settlement window is 14 days from 2023-04-18.
    shown = cli.ok("auction", "lot-show", "SPR26", "--lot", "1", "--on", "2023-05-02")
    assert shown["lot"]["settlement_overdue"] is False
    shown = cli.ok("auction", "lot-show", "SPR26", "--lot", "1", "--on", "2023-05-03")
    assert shown["lot"]["settlement_overdue"] is True
    assert len(shown["bids"]) == 1
    assert len(shown["payments"]) == 1
    lot = cli.ok(
        "auction",
        "pay",
        "SPR26",
        "--lot",
        "1",
        "--amount",
        "520",
        "--on",
        "2023-05-04",
    )["lot"]
    assert lot["settlement"] == "settled"
    assert lot["outstanding_cents"] == 0


def test_report_and_list(cli: Cli) -> None:
    seed(cli)
    cli.ok("auction", "open", "SPR26")
    cli.ok(
        "auction",
        "bid",
        "SPR26",
        "--lot",
        "1",
        "--bidder",
        "Ana",
        "--amount",
        "800",
        "--on",
        "2023-04-18",
    )
    cli.ok("auction", "hammer", "SPR26", "--lot", "1", "--on", "2023-04-18")
    cli.ok(
        "auction",
        "bid",
        "SPR26",
        "--lot",
        "2",
        "--bidder",
        "Ben",
        "--amount",
        "250",
        "--on",
        "2023-04-18",
    )
    cli.ok("auction", "pass", "SPR26", "--lot", "2", "--on", "2023-04-18")
    cli.ok("auction", "lot-withdraw", "SPR26", "--lot", "3")
    cli.ok(
        "auction",
        "pay",
        "SPR26",
        "--lot",
        "1",
        "--amount",
        "920",
        "--on",
        "2023-04-25",
    )
    cli.ok("auction", "close", "SPR26")
    report = cli.ok("auction", "report", "--on", "2023-05-01")
    assert report["lots_offered"] == 2
    assert report["lots_sold"] == 1
    assert report["sell_through_percent"] == 50.0
    assert report["hammer_total"] == "$800.00"
    assert report["premium_total"] == "$120.00"
    assert report["collected_total"] == "$920.00"
    assert report["outstanding_total"] == "$0.00"
    assert report["top_lot"]["wine"] == "Reserve Shiraz"
    assert report["settlement_overdue"] == []
    listing = cli.ok("auction", "list", "--status", "closed")
    assert [a["code"] for a in listing["auctions"]] == ["SPR26"]
    cli.fails(2, "auction", "list", "--status", "bogus")
