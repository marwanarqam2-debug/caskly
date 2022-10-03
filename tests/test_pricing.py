"""Price lists, tiers, promotions and quotes."""

from __future__ import annotations

from helpers import Cli
from test_sales import stocked


def trade_list(cli: Cli, code: str = "TRADE26") -> dict:
    cli.ok(
        "price",
        "list-add",
        code,
        "--channel",
        "trade",
        "--from",
        "2026-01-01",
        "--to",
        "2026-12-31",
    )
    cli.ok(
        "price",
        "line",
        code,
        "--stock",
        "BOT1",
        "--min-cases",
        "1",
        "--case-price",
        "240",
    )
    cli.ok(
        "price",
        "line",
        code,
        "--stock",
        "BOT1",
        "--min-cases",
        "20",
        "--case-price",
        "210",
    )
    return cli.ok("price", "activate", code)["price_list"]


def test_tier_rules(cli: Cli) -> None:
    stocked(cli, cases=100)
    cli.ok("price", "list-add", "TRADE26", "--channel", "trade", "--from", "2026-01-01")
    cli.ok(
        "price",
        "line",
        "TRADE26",
        "--stock",
        "BOT1",
        "--min-cases",
        "1",
        "--case-price",
        "240",
    )
    # Bulk tier priced above the small tier refuses.
    cli.fails(
        2,
        "price",
        "line",
        "TRADE26",
        "--stock",
        "BOT1",
        "--min-cases",
        "20",
        "--case-price",
        "250",
    )
    # Duplicate tier refuses; removing then re-adding works.
    cli.fails(
        1,
        "price",
        "line",
        "TRADE26",
        "--stock",
        "BOT1",
        "--min-cases",
        "1",
        "--case-price",
        "230",
    )
    cli.ok("price", "unline", "TRADE26", "--stock", "BOT1", "--min-cases", "1")
    cli.ok(
        "price",
        "line",
        "TRADE26",
        "--stock",
        "BOT1",
        "--min-cases",
        "1",
        "--case-price",
        "235",
    )
    # A small tier undercutting an existing bulk tier refuses.
    cli.ok(
        "price",
        "line",
        "TRADE26",
        "--stock",
        "BOT1",
        "--min-cases",
        "20",
        "--case-price",
        "210",
    )
    cli.ok("price", "unline", "TRADE26", "--stock", "BOT1", "--min-cases", "1")
    cli.fails(
        2,
        "price",
        "line",
        "TRADE26",
        "--stock",
        "BOT1",
        "--min-cases",
        "1",
        "--case-price",
        "200",
    )


def test_activation_overlap_and_immutability(cli: Cli) -> None:
    stocked(cli, cases=100)
    # Empty draft cannot activate.
    cli.ok("price", "list-add", "EMPTY", "--channel", "trade", "--from", "2026-01-01")
    cli.fails(1, "price", "activate", "EMPTY")
    active = trade_list(cli)
    assert active["status"] == "active"
    assert active["line_count"] == 2
    # Active lists are immutable.
    cli.fails(
        1,
        "price",
        "line",
        "TRADE26",
        "--stock",
        "BOT1",
        "--min-cases",
        "50",
        "--case-price",
        "190",
    )
    # Overlapping active list for the same channel refuses.
    cli.ok(
        "price", "list-add", "TRADE26B", "--channel", "trade", "--from", "2026-06-01"
    )
    cli.ok("price", "line", "TRADE26B", "--stock", "BOT1", "--case-price", "245")
    result = cli.fails(1, "price", "activate", "TRADE26B")
    assert "overlaps" in result["message"]
    # A different channel may overlap freely.
    cli.ok(
        "price", "list-add", "RETAIL26", "--channel", "retail", "--from", "2026-01-01"
    )
    cli.ok("price", "line", "RETAIL26", "--stock", "BOT1", "--case-price", "300")
    cli.ok("price", "activate", "RETAIL26")
    # Archiving the incumbent frees the window.
    cli.ok("price", "archive", "TRADE26")
    cli.ok("price", "activate", "TRADE26B")


def test_quote_tiers_and_promotion(cli: Cli) -> None:
    stocked(cli, cases=100)
    trade_list(cli)
    # Small order prices at the 1-case tier.
    small = cli.ok(
        "price", "quote", "--channel", "trade", "--on", "2026-03-01", "--line", "BOT1:5"
    )
    assert small["price_list"] == "TRADE26"
    assert small["lines"][0]["case_price"] == "$240.00"
    assert small["net"] == "$1,200.00"
    # Bulk order prices at the 20-case tier.
    bulk = cli.ok(
        "price",
        "quote",
        "--channel",
        "trade",
        "--on",
        "2026-03-01",
        "--line",
        "BOT1:25",
    )
    assert bulk["lines"][0]["tier_min_cases"] == 20
    assert bulk["net"] == "$5,250.00"
    # Promotion applies only at/above its minimum, half-up.
    cli.ok(
        "price",
        "promo-add",
        "SPRING",
        "--channel",
        "trade",
        "--percent-off",
        "10",
        "--min-cases",
        "10",
        "--from",
        "2026-03-01",
        "--to",
        "2026-03-31",
    )
    promo = cli.ok(
        "price",
        "quote",
        "--channel",
        "trade",
        "--on",
        "2026-03-15",
        "--line",
        "BOT1:25",
    )
    assert promo["lines"][0]["promotion"] == "SPRING"
    assert promo["discount"] == "$525.00"
    assert promo["net"] == "$4,725.00"
    below_min = cli.ok(
        "price", "quote", "--channel", "trade", "--on", "2026-03-15", "--line", "BOT1:5"
    )
    assert below_min["discount_cents"] == 0
    # Outside the promo window there is no discount.
    after = cli.ok(
        "price",
        "quote",
        "--channel",
        "trade",
        "--on",
        "2026-04-15",
        "--line",
        "BOT1:25",
    )
    assert after["discount_cents"] == 0


def test_promotion_overlap_rules(cli: Cli) -> None:
    stocked(cli, cases=100)
    trade_list(cli)
    cli.ok(
        "price",
        "promo-add",
        "ALL10",
        "--channel",
        "trade",
        "--percent-off",
        "10",
        "--from",
        "2026-03-01",
        "--to",
        "2026-03-31",
    )
    # A stock-specific promo overlapping a channel-wide one refuses.
    cli.fails(
        1,
        "price",
        "promo-add",
        "BOT15",
        "--channel",
        "trade",
        "--stock",
        "BOT1",
        "--percent-off",
        "15",
        "--from",
        "2026-03-15",
        "--to",
        "2026-04-15",
    )
    # Non-overlapping is fine; cancelling frees the window too.
    cli.ok(
        "price",
        "promo-add",
        "MAY5",
        "--channel",
        "trade",
        "--percent-off",
        "5",
        "--from",
        "2026-05-01",
        "--to",
        "2026-05-31",
    )
    cli.ok("price", "promo-cancel", "ALL10", "--reason", "margin review")
    cli.ok(
        "price",
        "promo-add",
        "BOT15",
        "--channel",
        "trade",
        "--stock",
        "BOT1",
        "--percent-off",
        "15",
        "--from",
        "2026-03-15",
        "--to",
        "2026-04-15",
    )
    promos = cli.ok("price", "promos", "--status", "active")
    assert promos["count"] == 2


def test_quote_errors(cli: Cli) -> None:
    stocked(cli, cases=100)
    # No active list for the channel/date.
    cli.fails(
        1,
        "price",
        "quote",
        "--channel",
        "export",
        "--on",
        "2026-03-01",
        "--line",
        "BOT1:5",
    )
    trade_list(cli)
    # Date outside the list window.
    cli.fails(
        1,
        "price",
        "quote",
        "--channel",
        "trade",
        "--on",
        "2027-02-01",
        "--line",
        "BOT1:5",
    )
    # Malformed lines.
    cli.fails(
        2,
        "price",
        "quote",
        "--channel",
        "trade",
        "--on",
        "2026-03-01",
        "--line",
        "BOT1",
    )
    cli.fails(
        2,
        "price",
        "quote",
        "--channel",
        "trade",
        "--on",
        "2026-03-01",
        "--line",
        "BOT1:0",
    )
    cli.fails(
        2,
        "price",
        "quote",
        "--channel",
        "trade",
        "--on",
        "2026-03-01",
        "--line",
        "NOPE:5",
    )


def test_unpriced_stock_and_report(cli: Cli) -> None:
    stocked(cli, cases=100)
    report = cli.ok("price", "report", "--as-of", "2026-03-01")
    assert report["unpriced_stock"] == ["BOT1"]
    assert "trade" in report["channels_without_active_list"]
    trade_list(cli)
    cli.ok(
        "price",
        "promo-add",
        "SPRING",
        "--channel",
        "trade",
        "--percent-off",
        "10",
        "--from",
        "2026-03-01",
        "--to",
        "2026-03-31",
    )
    report = cli.ok("price", "report", "--as-of", "2026-03-15")
    assert report["unpriced_stock"] == []
    assert report["active_lists"] == 1
    assert report["live_promotions"] == ["SPRING"]
    lists = cli.ok("price", "lists", "--channel", "trade")
    assert lists["count"] == 1


def test_below_cost_warning(cli: Cli) -> None:
    # Bottling run with a recorded cost: $12,000 over 1,200 bottles
    # is $10 a bottle, $120 a case.
    cli.ok("init")
    cli.ok(
        "lot",
        "add",
        "EST26",
        "--name",
        "Estate Red",
        "--vintage",
        "2026",
        "--status",
        "ready",
        "--volume-l",
        "900",
    )
    cli.ok(
        "bottling",
        "add",
        "BOT1",
        "--lot",
        "EST26",
        "--planned-bottles",
        "1200",
        "--label-lot",
        "LBL-9",
    )
    cli.ok("bottling", "start", "BOT1")
    cli.ok("bottling", "qc", "BOT1", "--fill-ml", "748", "--do-mg-l", "0.60")
    cli.ok(
        "bottling",
        "complete",
        "BOT1",
        "--actual-bottles",
        "1200",
        "--cost",
        "12000",
    )
    cli.ok("price", "list-add", "TRADE26", "--channel", "trade", "--from", "2026-01-01")
    cli.ok("price", "line", "TRADE26", "--stock", "BOT1", "--case-price", "100")
    cli.ok("price", "activate", "TRADE26")
    quote = cli.ok(
        "price", "quote", "--channel", "trade", "--on", "2026-03-01", "--line", "BOT1:5"
    )
    line = quote["lines"][0]
    assert line["case_cost"] == "$120.00"
    assert line["margin_pct"] == -20.0
    assert any("below cost" in w for w in quote["warnings"])
