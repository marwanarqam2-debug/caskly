"""Wine-club memberships/shipments and cellar-door tastings."""

from __future__ import annotations

from helpers import Cli
from test_sales import stocked


def club_customer(cli: Cli) -> None:
    cli.ok(
        "customer",
        "add",
        "CLUB1",
        "--name",
        "Amina Club",
        "--kind",
        "club",
        "--email",
        "amina@example.com",
    )


def test_membership_tier_discount_and_guards(cli: Cli) -> None:
    stocked(cli)
    cli.ok("customer", "add", "REST1", "--name", "Bistro", "--kind", "trade")
    bad = cli.fails(2, "club", "join", "REST1", "--joined-on", "2026-01-15")
    assert bad["error"] == "validation_error"
    club_customer(cli)
    joined = cli.ok(
        "club",
        "join",
        "CLUB1",
        "--tier",
        "reserve",
        "--joined-on",
        "2026-01-15",
        "--cases-per-shipment",
        "2",
        "--shipments-per-year",
        "4",
    )["membership"]
    assert joined["discount_pct"] == "15"
    assert joined["status"] == "active"
    dup = cli.fails(1, "club", "join", "CLUB1", "--joined-on", "2026-02-01")
    assert dup["error"] == "conflict"
    members = cli.ok("club", "members", "--tier", "reserve")
    assert len(members["memberships"]) == 1


def test_club_shipment_reserves_and_ships(cli: Cli) -> None:
    stocked(cli, cases=10)
    club_customer(cli)
    cli.ok(
        "club",
        "join",
        "CLUB1",
        "--tier",
        "reserve",
        "--joined-on",
        "2026-01-15",
    )
    cli.ok(
        "club",
        "shipment",
        "SHIP1",
        "--customer",
        "CLUB1",
        "--planned-on",
        "2026-03-01",
    )
    empty = cli.fails(2, "club", "pack", "SHIP1")
    assert empty["error"] == "validation_error"
    cli.ok(
        "club",
        "line",
        "SHIP1",
        "--stock",
        "BOT1",
        "--cases",
        "2",
        "--price-per-case",
        "200",
    )
    shown = cli.ok("club", "show", "SHIP1")["shipment"]
    assert shown["subtotal"] == "$400.00"
    assert shown["discount"] == "$60.00"
    assert shown["total"] == "$340.00"
    cli.ok("club", "pack", "SHIP1")
    stock = cli.ok("stock", "show", "BOT1")["stock"]
    assert stock["cases_reserved"] == 2
    assert stock["cases_available"] == 8
    # Lines are frozen once packed.
    frozen = cli.fails(
        1,
        "club",
        "line",
        "SHIP1",
        "--stock",
        "BOT1",
        "--cases",
        "1",
        "--price-per-case",
        "200",
    )
    assert frozen["error"] == "illegal_transition"
    shipped = cli.ok("club", "ship", "SHIP1", "--on", "2026-03-02")
    assert shipped["shipment"]["shipped_on"] == "2026-03-02"
    stock = cli.ok("stock", "show", "BOT1")["stock"]
    assert stock["cases_on_hand"] == 8
    assert stock["cases_reserved"] == 0
    cancel = cli.fails(1, "club", "cancel", "SHIP1")
    assert cancel["error"] == "illegal_transition"


def test_club_pause_freezes_and_cancel_releases(cli: Cli) -> None:
    stocked(cli, cases=5)
    club_customer(cli)
    cli.ok("club", "join", "CLUB1", "--joined-on", "2026-01-15")
    cli.ok("club", "shipment", "SHIP1", "--customer", "CLUB1")
    cli.ok(
        "club",
        "line",
        "SHIP1",
        "--stock",
        "BOT1",
        "--cases",
        "3",
        "--price-per-case",
        "180",
    )
    cli.ok("club", "status", "CLUB1", "paused")
    frozen = cli.fails(1, "club", "pack", "SHIP1")
    assert frozen["error"] == "illegal_transition"
    cli.ok("club", "status", "CLUB1", "active")
    # Overselling the club shipment is refused at pack time.
    cli.ok("club", "shipment", "SHIP2", "--customer", "CLUB1")
    cli.ok(
        "club",
        "line",
        "SHIP2",
        "--stock",
        "BOT1",
        "--cases",
        "4",
        "--price-per-case",
        "180",
    )
    cli.ok("club", "pack", "SHIP1")
    oversell = cli.fails(1, "club", "pack", "SHIP2")
    assert oversell["error"] == "insufficient_quantity"
    # Membership cannot cancel with a packed shipment waiting.
    blocked = cli.fails(1, "club", "status", "CLUB1", "cancelled")
    assert blocked["error"] == "illegal_transition"
    cli.ok("club", "cancel", "SHIP1")
    stock = cli.ok("stock", "show", "BOT1")["stock"]
    assert stock["cases_reserved"] == 0
    assert stock["cases_available"] == 5
    cli.ok("club", "status", "CLUB1", "cancelled")
    again = cli.fails(1, "club", "status", "CLUB1", "active")
    assert again["error"] == "illegal_transition"


def test_tasting_capacity_bookings_and_no_show(cli: Cli) -> None:
    stocked(cli, cases=2)
    club_customer(cli)
    cli.ok(
        "tasting",
        "add",
        "TASTE1",
        "--title",
        "Spring release",
        "--on",
        "2026-04-18",
        "--capacity",
        "10",
        "--fee",
        "25",
        "--host",
        "marwan",
    )
    first = cli.ok("tasting", "book", "TASTE1", "--customer", "CLUB1", "--seats", "4")
    assert first["tasting"]["seats_available"] == 6
    assert first["tasting"]["fee_total_booked"] == "$100.00"
    guest = cli.ok(
        "tasting",
        "book",
        "TASTE1",
        "--guest",
        "Walk-in group",
        "--seats",
        "6",
    )
    assert guest["tasting"]["seats_available"] == 0
    full = cli.fails(1, "tasting", "book", "TASTE1", "--guest", "Late", "--seats", "1")
    assert full["error"] == "insufficient_quantity"
    # Cancelling a booking frees its seats.
    cli.ok("tasting", "unbook", str(guest["booking_id"]))
    cli.ok("tasting", "book", "TASTE1", "--guest", "Late", "--seats", "2")
    cli.ok("tasting", "attend", str(first["booking_id"]))
    done = cli.ok("tasting", "complete", "TASTE1")["tasting"]
    assert done["status"] == "completed"
    statuses = {b["guest_name"]: b["status"] for b in done["bookings"]}
    assert statuses["Amina Club"] == "attended"
    assert statuses["Late"] == "no_show"
    assert statuses["Walk-in group"] == "cancelled"
    closed = cli.fails(1, "tasting", "book", "TASTE1", "--guest", "Too late")
    assert closed["error"] == "illegal_transition"


def test_tasting_pour_draws_loose_then_breaks_cases(cli: Cli) -> None:
    stocked(cli, cases=2)  # 24 bottles in 2 cases, no loose
    cli.ok(
        "tasting",
        "add",
        "TASTE1",
        "--title",
        "Barrel sample",
        "--on",
        "2026-04-18",
        "--capacity",
        "8",
    )
    poured = cli.ok("tasting", "pour", "TASTE1", "--stock", "BOT1", "--bottles", "5")[
        "tasting"
    ]
    assert poured["bottles_poured"] == 5
    stock = cli.ok("stock", "show", "BOT1")["stock"]
    # One case broken: 1 case left, 7 loose.
    assert stock["cases_on_hand"] == 1
    assert stock["loose_bottles"] == 7
    # Next pour uses loose bottles first.
    cli.ok("tasting", "pour", "TASTE1", "--stock", "BOT1", "--bottles", "7")
    stock = cli.ok("stock", "show", "BOT1")["stock"]
    assert stock["cases_on_hand"] == 1
    assert stock["loose_bottles"] == 0
    # More than the unreserved bottles is refused.
    too_much = cli.fails(
        1, "tasting", "pour", "TASTE1", "--stock", "BOT1", "--bottles", "13"
    )
    assert too_much["error"] == "insufficient_quantity"
    # A tasting that opened bottles cannot be cancelled.
    blocked = cli.fails(1, "tasting", "cancel", "TASTE1")
    assert blocked["error"] == "illegal_transition"
    shown = cli.ok("tasting", "show", "TASTE1")["tasting"]
    assert shown["wines"][0]["bottles_opened"] == 12


def test_tasting_cancel_releases_bookings(cli: Cli) -> None:
    cli.ok("init")
    cli.ok(
        "tasting",
        "add",
        "TASTE1",
        "--title",
        "Harvest lunch",
        "--on",
        "2026-09-12",
        "--capacity",
        "20",
    )
    cli.ok("tasting", "book", "TASTE1", "--guest", "Group", "--seats", "5")
    cancelled = cli.ok("tasting", "cancel", "TASTE1")["tasting"]
    assert cancelled["status"] == "cancelled"
    assert cancelled["bookings"][0]["status"] == "cancelled"
    assert cancelled["seats_booked"] == 0
    listed = cli.ok("tasting", "list", "--status", "cancelled")
    assert len(listed["tastings"]) == 1
