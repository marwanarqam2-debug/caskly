"""Till sessions: float, tender ledger, gift cards and cash-up."""

from __future__ import annotations

from helpers import Cli


def opened(cli: Cli, code: str = "T1", float_amount: str = "100") -> dict:
    return cli.ok("till", "open", code, "--float", float_amount, "--on", "2023-05-01")[
        "session"
    ]


def test_open_one_per_location(cli: Cli) -> None:
    cli.ok("init")
    session = opened(cli)
    assert session["status"] == "open"
    assert session["expected_cash_cents"] == 10000
    err = cli.fails(1, "till", "open", "T2", "--float", "50", "--on", "2023-05-01")
    assert "already open" in err["message"]
    # Another location may open its own drawer.
    cli.ok(
        "till",
        "open",
        "T2",
        "--float",
        "50",
        "--location",
        "market",
        "--on",
        "2023-05-01",
    )
    cli.fails(
        2,
        "till",
        "open",
        "T3",
        "--float",
        "-5",
        "--location",
        "event",
        "--on",
        "2023-05-01",
    )
    cli.fails(2, "till", "show", "NOPE")


def test_sales_refunds_and_cash_up(cli: Cli) -> None:
    cli.ok("init")
    opened(cli)
    cli.ok("till", "sale", "T1", "--amount", "45.50", "--on", "2023-05-01")
    cli.ok(
        "till",
        "sale",
        "T1",
        "--amount",
        "120",
        "--tender",
        "card",
        "--on",
        "2023-05-01",
    )
    cli.ok("till", "refund", "T1", "--amount", "5.50", "--on", "2023-05-01")
    cli.ok(
        "till",
        "payout",
        "T1",
        "--amount",
        "20",
        "--on",
        "2023-05-01",
        "--note",
        "ice and lemons",
    )
    cli.ok("till", "payin", "T1", "--amount", "10", "--on", "2023-05-01")
    session = cli.ok("till", "show", "T1")["session"]
    # 100 float + 45.50 cash - 5.50 refund - 20 payout + 10 payin.
    assert session["expected_cash_cents"] == 13000
    assert session["sales_cents"] == 16550
    assert session["sales_by_tender"]["card"] == "$120.00"
    # Exact count closes with zero variance.
    session = cli.ok("till", "close", "T1", "--counted", "130", "--on", "2023-05-01")[
        "session"
    ]
    assert session["status"] == "closed"
    assert session["variance_cents"] == 0
    # Closed sessions take no entries and cannot reclose.
    cli.fails(1, "till", "sale", "T1", "--amount", "1", "--on", "2023-05-01")
    cli.fails(1, "till", "close", "T1", "--counted", "130", "--on", "2023-05-01")
    # The location is free for the next session.
    opened(cli, "T2", "80")


def test_variance_needs_explanation(cli: Cli) -> None:
    cli.ok("init")
    opened(cli)
    cli.ok("till", "sale", "T1", "--amount", "50", "--on", "2023-05-01")
    # Expected 150; counting 140 is a $10 shortage, beyond tolerance.
    err = cli.fails(2, "till", "close", "T1", "--counted", "140", "--on", "2023-05-01")
    assert "variance" in err["message"]
    session = cli.ok(
        "till",
        "close",
        "T1",
        "--counted",
        "140",
        "--on",
        "2023-05-01",
        "--variance-note",
        "two $5 notes given as change twice",
    )["session"]
    assert session["variance_cents"] == -1000
    assert any("variance" in w for w in session["warnings"])
    # Small variance closes without a note.
    opened(cli, "T2", "100")
    session = cli.ok("till", "close", "T2", "--counted", "103", "--on", "2023-05-02")[
        "session"
    ]
    assert session["variance_cents"] == 300


def test_cash_out_capped_by_drawer(cli: Cli) -> None:
    cli.ok("init")
    opened(cli, float_amount="30")
    err = cli.fails(
        1, "till", "payout", "T1", "--amount", "30.01", "--on", "2023-05-01"
    )
    assert "drawer holds" in err["message"]
    cli.fails(1, "till", "refund", "T1", "--amount", "31", "--on", "2023-05-01")
    cli.ok("till", "sale", "T1", "--amount", "20", "--on", "2023-05-01")
    cli.ok("till", "payout", "T1", "--amount", "50", "--on", "2023-05-01")
    session = cli.ok("till", "show", "T1")["session"]
    assert session["expected_cash_cents"] == 0


def test_card_refund_capped_by_card_sales(cli: Cli) -> None:
    cli.ok("init")
    opened(cli)
    cli.ok(
        "till",
        "sale",
        "T1",
        "--amount",
        "80",
        "--tender",
        "card",
        "--on",
        "2023-05-01",
    )
    err = cli.fails(
        2,
        "till",
        "refund",
        "T1",
        "--amount",
        "80.01",
        "--tender",
        "card",
        "--on",
        "2023-05-01",
    )
    assert "cannot exceed" in err["message"]
    cli.ok(
        "till",
        "refund",
        "T1",
        "--amount",
        "80",
        "--tender",
        "card",
        "--on",
        "2023-05-01",
    )
    # Card movements never touch expected cash.
    session = cli.ok("till", "show", "T1")["session"]
    assert session["expected_cash_cents"] == 10000


def test_giftcard_tender_redeems_and_refunds(cli: Cli) -> None:
    cli.ok("init")
    cli.ok("giftcard", "issue", "GC1", "--amount", "60", "--on", "2023-04-01")
    opened(cli)
    cli.fails(
        2,
        "till",
        "sale",
        "T1",
        "--amount",
        "10",
        "--tender",
        "giftcard",
        "--on",
        "2023-05-01",
    )
    cli.ok(
        "till",
        "sale",
        "T1",
        "--amount",
        "25",
        "--tender",
        "giftcard",
        "--giftcard",
        "GC1",
        "--on",
        "2023-05-01",
    )
    card = cli.ok("giftcard", "show", "GC1")["gift_card"]
    assert card["balance_cents"] == 3500
    assert card["transactions"][-1]["reference"] == "till T1"
    # Over-balance gift-card sale refuses and records nothing.
    cli.fails(
        1,
        "till",
        "sale",
        "T1",
        "--amount",
        "35.01",
        "--tender",
        "giftcard",
        "--giftcard",
        "GC1",
        "--on",
        "2023-05-01",
    )
    session = cli.ok("till", "show", "T1")["session"]
    assert session["sales_cents"] == 2500
    # Refund back onto the card, capped by session gift-card sales.
    cli.fails(
        2,
        "till",
        "refund",
        "T1",
        "--amount",
        "25.01",
        "--tender",
        "giftcard",
        "--giftcard",
        "GC1",
        "--on",
        "2023-05-01",
    )
    cli.ok(
        "till",
        "refund",
        "T1",
        "--amount",
        "25",
        "--tender",
        "giftcard",
        "--giftcard",
        "GC1",
        "--on",
        "2023-05-01",
    )
    card = cli.ok("giftcard", "show", "GC1")["gift_card"]
    assert card["balance_cents"] == 6000


def test_report_and_lists(cli: Cli) -> None:
    cli.ok("init")
    opened(cli)
    cli.ok("till", "sale", "T1", "--amount", "50", "--on", "2023-05-01")
    cli.ok("till", "close", "T1", "--counted", "148", "--on", "2023-05-01")
    cli.ok(
        "till",
        "open",
        "M1",
        "--float",
        "40",
        "--location",
        "market",
        "--on",
        "2023-05-02",
    )
    report = cli.ok("till", "report")
    assert report["session_count"] == 2
    assert report["open_sessions"] == ["M1"]
    assert report["by_location"]["cellar_door"]["sales_cents"] == 5000
    assert report["total_variance"] == "-$2.00"
    listing = cli.ok("till", "list", "--status", "closed")
    assert [s["code"] for s in listing["sessions"]] == ["T1"]
    # Entries before the open date refuse.
    cli.fails(2, "till", "sale", "M1", "--amount", "1", "--on", "2023-05-01")


def test_sale_lines_must_sum_to_amount(cli: Cli) -> None:
    cli.ok("init")
    opened(cli)
    session = cli.ok(
        "till",
        "sale",
        "T1",
        "--amount",
        "75",
        "--on",
        "2023-05-01",
        "--line",
        "Shiraz 2022:2:30",
        "--line",
        "Tasting flight:1:15",
    )["session"]
    lines = session["entries"][-1]["lines"]
    assert [line["item"] for line in lines] == [
        "Shiraz 2022",
        "Tasting flight",
    ]
    assert lines[0]["line_total_cents"] == 6000
    # Lines that do not sum to the amount refuse and record nothing.
    err = cli.fails(
        2,
        "till",
        "sale",
        "T1",
        "--amount",
        "70",
        "--on",
        "2023-05-01",
        "--line",
        "Shiraz 2022:2:30",
    )
    assert "sum to" in err["message"]
    cli.fails(
        2,
        "till",
        "sale",
        "T1",
        "--amount",
        "10",
        "--on",
        "2023-05-01",
        "--line",
        "not-a-line",
    )
    cli.fails(
        2,
        "till",
        "sale",
        "T1",
        "--amount",
        "10",
        "--on",
        "2023-05-01",
        "--line",
        "Shiraz:0:10",
    )
    session = cli.ok("till", "show", "T1")["session"]
    assert session["sales_cents"] == 7500
    assert len(session["entries"]) == 1


def test_day_report_aggregates_locations(cli: Cli) -> None:
    cli.ok("init")
    opened(cli)
    cli.ok(
        "till",
        "open",
        "M1",
        "--float",
        "40",
        "--location",
        "market",
        "--on",
        "2023-05-01",
    )
    cli.ok(
        "till",
        "sale",
        "T1",
        "--amount",
        "60",
        "--on",
        "2023-05-01",
        "--line",
        "Shiraz 2022:2:30",
    )
    cli.ok(
        "till",
        "sale",
        "M1",
        "--amount",
        "30",
        "--tender",
        "card",
        "--on",
        "2023-05-01",
        "--line",
        "Shiraz 2022:1:30",
    )
    cli.ok("till", "refund", "T1", "--amount", "5", "--on", "2023-05-01")
    cli.ok("till", "payout", "T1", "--amount", "12", "--on", "2023-05-01")
    day = cli.ok("till", "day", "--on", "2023-05-01")
    assert day["sales_cents"] == 9000
    assert day["sales_by_tender"]["cash"] == "$60.00"
    assert day["refunds_cents"] == 500
    assert day["net_takings"] == "$85.00"
    assert day["payouts"] == "$12.00"
    assert day["sessions"] == ["M1", "T1"]
    assert day["items_sold"]["Shiraz 2022"] == {
        "quantity": 3,
        "total_cents": 9000,
    }
    empty = cli.ok("till", "day", "--on", "2023-05-02")
    assert empty["entries"] == 0
    assert empty["sales_cents"] == 0
