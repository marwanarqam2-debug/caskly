"""Winery restaurant: tables, menu, reservations, service, bill."""

from __future__ import annotations

from helpers import Cli


def seed(cli: Cli) -> None:
    cli.ok("init")
    cli.ok(
        "restaurant",
        "table-add",
        "T1",
        "--name",
        "Terrace one",
        "--area",
        "terrace",
        "--seats",
        "4",
    )
    cli.ok(
        "restaurant",
        "table-add",
        "T2",
        "--name",
        "Garden two",
        "--area",
        "garden",
        "--seats",
        "2",
    )
    cli.ok(
        "restaurant",
        "dish-add",
        "BURRATA",
        "--name",
        "Burrata",
        "--course",
        "starter",
        "--price",
        "16",
        "--cost",
        "5",
        "--allergens",
        "milk",
    )
    cli.ok(
        "restaurant",
        "dish-add",
        "LAMB",
        "--name",
        "Lamb shoulder",
        "--course",
        "main",
        "--price",
        "38",
        "--cost",
        "13",
    )
    cli.ok(
        "restaurant",
        "dish-add",
        "ESTATE-RED",
        "--name",
        "Estate red",
        "--course",
        "wine",
        "--price",
        "45",
        "--cost",
        "12",
    )


def book(cli: Cli, code: str = "R1", **over: str) -> dict:
    args = {
        "--table": "T1",
        "--guest": "Ana",
        "--party-size": "4",
        "--reserved-on": "2026-09-12",
        "--slot": "dinner",
        "--deposit-per-person": "10",
        "--booked-on": "2026-09-01",
    }
    args.update(over)
    flat: list[str] = []
    for key, value in args.items():
        flat += [key, value]
    return cli.ok("restaurant", "book", code, *flat)["reservation"]


def test_table_and_dish_validation(cli: Cli) -> None:
    seed(cli)
    cli.fails(1, "restaurant", "table-add", "T1", "--name", "Dup", "--seats", "2")
    cli.fails(2, "restaurant", "table-add", "T9", "--name", "Bad", "--seats", "0")
    # Plate cost above price is a loss-maker the menu refuses.
    cli.fails(
        2,
        "restaurant",
        "dish-add",
        "LOSS",
        "--name",
        "Loss",
        "--price",
        "10",
        "--cost",
        "12",
    )
    cli.fails(
        2,
        "restaurant",
        "dish-add",
        "FREE",
        "--name",
        "Free",
        "--price",
        "0",
        "--cost",
        "0",
    )
    menu = cli.ok("restaurant", "menu", "--course", "main")
    assert menu["count"] == 1
    assert menu["dishes"][0]["food_cost_percent"] == 34.2
    assert menu["dishes"][0]["margin"] == "$25.00"
    tables = cli.ok("restaurant", "tables", "--area", "garden")
    assert [t["code"] for t in tables["tables"]] == ["T2"]


def test_booking_rules(cli: Cli) -> None:
    seed(cli)
    reservation = book(cli)
    assert reservation["deposit_due_cents"] == 4000
    assert reservation["status"] == "booked"
    # Same table, same slot: gone. Lunch the same day is free.
    cli.fails(
        1,
        "restaurant",
        "book",
        "R2",
        "--table",
        "T1",
        "--guest",
        "Ben",
        "--party-size",
        "2",
        "--reserved-on",
        "2026-09-12",
        "--slot",
        "dinner",
        "--booked-on",
        "2026-09-01",
    )
    lunch = book(cli, "R2", **{"--slot": "lunch", "--party-size": "2"})
    assert lunch["slot"] == "lunch"
    # Party larger than the table, and a date in the past.
    cli.fails(
        1,
        "restaurant",
        "book",
        "R3",
        "--table",
        "T2",
        "--guest",
        "Big",
        "--party-size",
        "6",
        "--reserved-on",
        "2026-09-13",
        "--booked-on",
        "2026-09-01",
    )
    cli.fails(
        2,
        "restaurant",
        "book",
        "R3",
        "--table",
        "T2",
        "--guest",
        "Late",
        "--party-size",
        "2",
        "--reserved-on",
        "2026-08-01",
        "--booked-on",
        "2026-09-01",
    )
    cli.fails(
        2,
        "restaurant",
        "book",
        "R3",
        "--table",
        "NOPE",
        "--guest",
        "Ghost",
        "--party-size",
        "2",
        "--reserved-on",
        "2026-09-13",
        "--booked-on",
        "2026-09-01",
    )


def test_deposit_gate_and_service_flow(cli: Cli) -> None:
    seed(cli)
    book(cli)
    # Payments before seating are capped at the deposit.
    cli.fails(1, "restaurant", "pay", "R1", "--amount", "41", "--on", "2026-09-02")
    cli.ok("restaurant", "pay", "R1", "--amount", "25", "--on", "2026-09-02")
    # Cannot seat with deposit short, nor on the wrong day.
    cli.fails(1, "restaurant", "seat", "R1", "--on", "2026-09-12")
    cli.ok("restaurant", "pay", "R1", "--amount", "15", "--on", "2026-09-03")
    cli.fails(1, "restaurant", "seat", "R1", "--on", "2026-09-11")
    seated = cli.ok("restaurant", "seat", "R1", "--on", "2026-09-12")
    assert seated["reservation"]["status"] == "seated"
    # Order, fire, serve; void only before firing.
    line1 = cli.ok("restaurant", "order", "R1", "--dish", "BURRATA", "--quantity", "2")[
        "line_id"
    ]
    line2 = cli.ok("restaurant", "order", "R1", "--dish", "LAMB", "--quantity", "4")[
        "line_id"
    ]
    line3 = cli.ok(
        "restaurant", "order", "R1", "--dish", "ESTATE-RED", "--quantity", "1"
    )["line_id"]
    cli.fails(1, "restaurant", "serve", "R1", "--line", str(line1))
    cli.ok("restaurant", "fire", "R1", "--line", str(line1))
    cli.fails(1, "restaurant", "void", "R1", "--line", str(line1))
    cli.ok("restaurant", "serve", "R1", "--line", str(line1))
    cli.ok("restaurant", "void", "R1", "--line", str(line3))
    # Completion blocked while a line is still in the kitchen.
    cli.fails(1, "restaurant", "complete", "R1")
    cli.ok("restaurant", "fire", "R1", "--line", str(line2))
    cli.ok("restaurant", "serve", "R1", "--line", str(line2))
    shown = cli.ok("restaurant", "show", "R1")
    # Subtotal 2x16 + 4x38 = 184; service 10% = 18.40; deposit paid 40.
    assert shown["reservation"]["subtotal"] == "$184.00"
    assert shown["reservation"]["total_cents"] == 20240
    assert shown["reservation"]["balance_outstanding_cents"] == 16240
    cli.fails(1, "restaurant", "complete", "R1")
    cli.fails(1, "restaurant", "pay", "R1", "--amount", "200", "--on", "2026-09-12")
    cli.ok("restaurant", "pay", "R1", "--amount", "162.40", "--on", "2026-09-12")
    cli.ok("restaurant", "tip", "R1", "--amount", "20", "--on", "2026-09-12")
    done = cli.ok("restaurant", "complete", "R1")["reservation"]
    assert done["status"] == "completed"
    assert done["tips_cents"] == 2000
    assert done["food_cost_percent"] == 33.7


def test_reprice_freezes_ordered_lines(cli: Cli) -> None:
    seed(cli)
    book(cli, **{"--deposit-per-person": "0"})
    cli.ok("restaurant", "seat", "R1", "--on", "2026-09-12")
    cli.ok("restaurant", "order", "R1", "--dish", "LAMB", "--quantity", "1")
    cli.ok("restaurant", "dish-reprice", "LAMB", "--price", "42")
    shown = cli.ok("restaurant", "show", "R1")
    assert shown["lines"][0]["unit_price"] == "$38.00"
    cli.fails(2, "restaurant", "dish-reprice", "LAMB", "--price", "10")
    # A dish with lines in service cannot retire.
    cli.fails(1, "restaurant", "dish-retire", "LAMB")


def test_cancel_ladder_and_no_show(cli: Cli) -> None:
    seed(cli)
    book(cli, "EARLY", **{"--reserved-on": "2026-09-20"})
    cli.ok("restaurant", "pay", "EARLY", "--amount", "40", "--on", "2026-09-02")
    cancelled = cli.ok("restaurant", "cancel", "EARLY", "--on", "2026-09-10")[
        "reservation"
    ]
    assert cancelled["refund_owed_cents"] == 4000
    cli.fails(
        1, "restaurant", "refund", "EARLY", "--amount", "41", "--on", "2026-09-10"
    )
    refunded = cli.ok(
        "restaurant", "refund", "EARLY", "--amount", "40", "--on", "2026-09-10"
    )["reservation"]
    assert refunded["refund_owed_cents"] == 0
    # One day of notice: half the deposit back, half forfeited.
    book(cli, "LATE", **{"--reserved-on": "2026-09-21"})
    cli.ok("restaurant", "pay", "LATE", "--amount", "40", "--on", "2026-09-02")
    late = cli.ok("restaurant", "cancel", "LATE", "--on", "2026-09-20")["reservation"]
    assert late["refund_owed_cents"] == 2000
    assert late["forfeited"] == "$20.00"
    # No-show forfeits the whole deposit, and not before the day.
    book(cli, "GHOST", **{"--reserved-on": "2026-09-22"})
    cli.ok("restaurant", "pay", "GHOST", "--amount", "40", "--on", "2026-09-02")
    cli.fails(1, "restaurant", "no-show", "GHOST", "--on", "2026-09-21")
    ghost = cli.ok("restaurant", "no-show", "GHOST", "--on", "2026-09-22")[
        "reservation"
    ]
    assert ghost["status"] == "no_show"
    assert ghost["forfeited"] == "$40.00"
    # The freed slot can be rebooked.
    rebooked = book(cli, "AGAIN", **{"--reserved-on": "2026-09-22"})
    assert rebooked["status"] == "booked"


def test_retire_guards_and_report(cli: Cli) -> None:
    seed(cli)
    book(cli, **{"--deposit-per-person": "0"})
    cli.fails(1, "restaurant", "table-retire", "T1", "--on", "2026-09-01")
    cli.ok("restaurant", "seat", "R1", "--on", "2026-09-12")
    line = cli.ok("restaurant", "order", "R1", "--dish", "LAMB", "--quantity", "4")[
        "line_id"
    ]
    cli.ok("restaurant", "fire", "R1", "--line", str(line))
    cli.ok("restaurant", "serve", "R1", "--line", str(line))
    # 4x38 = 152 + 10% service = 167.20.
    cli.ok("restaurant", "pay", "R1", "--amount", "167.20", "--on", "2026-09-12")
    cli.ok("restaurant", "complete", "R1")
    book(cli, "GHOST", **{"--reserved-on": "2026-09-13", "--deposit-per-person": "10"})
    cli.ok("restaurant", "pay", "GHOST", "--amount", "40", "--on", "2026-09-02")
    cli.ok("restaurant", "no-show", "GHOST", "--on", "2026-09-13")
    retired = cli.ok("restaurant", "table-retire", "T2", "--on", "2026-09-14")["table"]
    assert retired["status"] == "retired"
    cli.fails(
        1,
        "restaurant",
        "book",
        "R9",
        "--table",
        "T2",
        "--guest",
        "Late",
        "--party-size",
        "2",
        "--reserved-on",
        "2026-09-20",
        "--booked-on",
        "2026-09-14",
    )
    report = cli.ok("restaurant", "report", "--on", "2026-09-14")
    assert report["completed"] == 1
    assert report["covers"] == 4
    assert report["revenue_cents"] == 16720
    assert report["average_spend_per_cover"] == "$41.80"
    assert report["food_cost_percent"] == 34.2
    assert report["no_show_percent"] == 50.0
    assert report["forfeited_total"] == "$40.00"
    assert report["by_course"]["main"]["quantity"] == 4
    listing = cli.ok("restaurant", "list", "--status", "completed")
    assert listing["count"] == 1
