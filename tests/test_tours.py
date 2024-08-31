"""Tour sessions, capacity, deposits, refund ladder and waitlists."""

from __future__ import annotations

from helpers import Cli


def seed(cli: Cli) -> None:
    cli.ok("init")
    cli.ok(
        "tours",
        "product-add",
        "CELLAR-TOUR",
        "--name",
        "Cellar tour",
        "--kind",
        "tour",
        "--capacity",
        "10",
        "--min-party",
        "4",
        "--duration-minutes",
        "90",
        "--price",
        "25",
        "--deposit-percent",
        "50",
    )
    cli.ok(
        "tours",
        "session-add",
        "TOUR-0601",
        "--product",
        "CELLAR-TOUR",
        "--date",
        "2023-06-01",
        "--start-time",
        "11:00",
        "--guide",
        "Ana",
    )


def book(cli: Cli, party: int, name: str = "Guest", **extra: str) -> dict:
    argv = [
        "tours",
        "booking-add",
        "TOUR-0601",
        "--guest-name",
        name,
        "--contact",
        "guest@example.com",
        "--party-size",
        str(party),
        "--on",
        "2023-05-01",
    ]
    for key, value in extra.items():
        argv += [f"--{key.replace('_', '-')}", value]
    return cli.ok(*argv)["booking"]


def test_product_and_session_rules(cli: Cli) -> None:
    seed(cli)
    err = cli.fails(
        2,
        "tours",
        "product-add",
        "BAD",
        "--name",
        "Bad",
        "--kind",
        "tour",
        "--capacity",
        "5",
        "--min-party",
        "9",
        "--price",
        "10",
    )
    assert "min-party cannot exceed" in err["message"]
    err = cli.fails(
        2,
        "tours",
        "session-add",
        "TOUR-X",
        "--product",
        "CELLAR-TOUR",
        "--date",
        "2023-06-01",
        "--start-time",
        "11:00",
    )
    assert "already runs" in err["message"]
    err = cli.fails(
        2,
        "tours",
        "session-add",
        "TOUR-Y",
        "--product",
        "CELLAR-TOUR",
        "--date",
        "2023-06-02",
        "--start-time",
        "25:00",
    )
    assert "HH:MM" in err["message"]
    shown = cli.ok("tours", "session-show", "tour-0601")["session"]
    assert shown["capacity"] == 10
    assert shown["places_left"] == 10
    assert shown["viable"] is False


def test_capacity_waitlist_and_promotion(cli: Cli) -> None:
    seed(cli)
    first = book(cli, 8, "Big party")
    assert first["status"] == "held"
    assert first["total_due"] == "$200.00"
    assert first["deposit_due"] == "$100.00"
    err = cli.fails(
        1,
        "tours",
        "booking-add",
        "TOUR-0601",
        "--guest-name",
        "Late",
        "--contact",
        "x@y.z",
        "--party-size",
        "4",
        "--on",
        "2023-05-01",
    )
    assert err["error"] == "insufficient_quantity"
    waiting = cli.ok(
        "tours",
        "booking-add",
        "TOUR-0601",
        "--guest-name",
        "Late",
        "--contact",
        "x@y.z",
        "--party-size",
        "4",
        "--waitlist",
        "--on",
        "2023-05-01",
    )["booking"]
    assert waiting["status"] == "waitlisted"
    # Waitlisted bookings take no money.
    err = cli.fails(
        1,
        "tours",
        "booking-pay",
        str(waiting["id"]),
        "--amount",
        "10",
    )
    assert "waitlisted" in err["message"]
    # A party bigger than the whole session can never book.
    err = cli.fails(
        2,
        "tours",
        "booking-add",
        "TOUR-0601",
        "--guest-name",
        "Huge",
        "--contact",
        "x@y.z",
        "--party-size",
        "11",
        "--on",
        "2023-05-01",
    )
    assert "private event" in err["message"]
    # Cancelling the big party promotes the waitlist.
    cancelled = cli.ok(
        "tours",
        "booking-cancel",
        str(first["id"]),
        "--on",
        "2023-05-10",
    )
    assert cancelled["waitlist_promoted"] == 1
    promoted = cli.ok("tours", "bookings", "--status", "held")["bookings"]
    assert [b["id"] for b in promoted] == [waiting["id"]]


def test_deposit_confirms_and_overpay_refused(cli: Cli) -> None:
    seed(cli)
    booking = book(cli, 4)
    partial = cli.ok(
        "tours",
        "booking-pay",
        str(booking["id"]),
        "--amount",
        "30",
        "--on",
        "2023-05-02",
    )["booking"]
    assert partial["status"] == "held"
    assert partial["deposit_met"] is False
    confirmed = cli.ok(
        "tours",
        "booking-pay",
        str(booking["id"]),
        "--amount",
        "20",
        "--on",
        "2023-05-03",
    )["booking"]
    assert confirmed["status"] == "confirmed"
    assert confirmed["balance_due"] == "$50.00"
    err = cli.fails(
        2,
        "tours",
        "booking-pay",
        str(booking["id"]),
        "--amount",
        "60",
        "--on",
        "2023-05-04",
    )
    assert "exceed" in err["message"]


def test_refund_ladder(cli: Cli) -> None:
    seed(cli)
    cases = [
        ("2023-05-10", 100),  # 22 days notice
        ("2023-05-20", 50),  # 12 days
        ("2023-05-28", 25),  # 4 days
        ("2023-05-31", 0),  # 1 day
    ]
    for cancel_on, expected in cases:
        booking = book(cli, 2, f"Guest {cancel_on}")
        cli.ok(
            "tours",
            "booking-pay",
            str(booking["id"]),
            "--amount",
            "50",
            "--on",
            "2023-05-01",
        )
        result = cli.ok(
            "tours",
            "booking-cancel",
            str(booking["id"]),
            "--on",
            cancel_on,
        )
        assert result["refund_percent"] == expected
        cents = 5000 * expected // 100
        assert result["refund"] == f"${cents // 100}.{cents % 100:02d}"


def test_session_confirm_minimum_and_cancel_refunds_all(cli: Cli) -> None:
    seed(cli)
    booking = book(cli, 2)
    cli.ok(
        "tours",
        "booking-pay",
        str(booking["id"]),
        "--amount",
        "50",
        "--on",
        "2023-05-01",
    )
    err = cli.fails(1, "tours", "session-confirm", "TOUR-0601")
    assert "minimum party" in err["message"]
    confirmed = cli.ok(
        "tours",
        "session-confirm",
        "TOUR-0601",
        "--override",
    )["session"]
    assert confirmed["status"] == "confirmed"
    # Cancelling the session refunds in full regardless of notice.
    result = cli.ok(
        "tours",
        "session-cancel",
        "TOUR-0601",
        "--reason",
        "guide ill",
        "--on",
        "2023-05-31",
    )
    assert result["refunded"] == "$50.00"
    assert result["session"]["status"] == "cancelled"
    bookings = cli.ok("tours", "bookings")["bookings"]
    assert bookings[0]["status"] == "cancelled"
    assert bookings[0]["refunded"] == "$50.00"


def test_check_in_no_show_and_report(cli: Cli) -> None:
    seed(cli)
    arriving = book(cli, 4, "Arriving")
    ghost = book(cli, 2, "Ghost")
    cli.ok(
        "tours",
        "booking-pay",
        str(arriving["id"]),
        "--amount",
        "50",
        "--on",
        "2023-05-01",
    )
    # Balance outstanding blocks check-in unless paid at the door.
    err = cli.fails(
        1,
        "tours",
        "check-in",
        str(arriving["id"]),
        "--on",
        "2023-06-01",
    )
    assert "still owes" in err["message"]
    err = cli.fails(
        2,
        "tours",
        "check-in",
        str(arriving["id"]),
        "--pay-at-door",
        "--on",
        "2023-05-31",
    )
    assert "session date" in err["message"]
    checked = cli.ok(
        "tours",
        "check-in",
        str(arriving["id"]),
        "--pay-at-door",
        "--on",
        "2023-06-01",
    )["booking"]
    assert checked["status"] == "checked_in"
    assert checked["paid_in_full"] is True
    done = cli.ok(
        "tours",
        "session-complete",
        "TOUR-0601",
        "--on",
        "2023-06-01",
    )
    assert done["no_show_places"] == 2
    assert done["session"]["status"] == "completed"
    report = cli.ok("tours", "report", "--since", "2023-01-01")
    assert report["guests_checked_in"] == 4
    assert report["no_show_places"] == 2
    assert report["no_show_percent"] == 33.3
    assert report["gross_takings"] == "$100.00"
    assert report["net_takings"] == "$100.00"
    assert ghost["status"] == "held"
