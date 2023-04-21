"""Wedding venue hire: spaces, deposits, conflicts, refund tiers."""

from __future__ import annotations

from helpers import Cli


def seed(cli: Cli) -> None:
    cli.ok("init")
    cli.ok(
        "wedding",
        "space-add",
        "HALL",
        "--name",
        "Barrel hall",
        "--capacity-seated",
        "120",
        "--capacity-standing",
        "180",
        "--hire-fee",
        "4000",
        "--deposit-percent",
        "25",
    )
    cli.ok(
        "wedding",
        "space-add",
        "LAWN",
        "--name",
        "Vineyard lawn",
        "--capacity-seated",
        "200",
        "--capacity-standing",
        "300",
        "--hire-fee",
        "2500",
        "--deposit-percent",
        "20",
    )


def book(
    cli: Cli,
    code: str = "W1",
    event_on: str = "2026-09-12",
    guests: int = 100,
    space: str = "HALL",
) -> dict:
    return cli.ok(
        "wedding",
        "book",
        code,
        "--space",
        space,
        "--client",
        "Ana and Ben",
        "--event-on",
        event_on,
        "--guests",
        str(guests),
        "--booked-on",
        "2026-01-10",
    )["booking"]


def test_space_and_booking_validation(cli: Cli) -> None:
    cli.ok("init")
    # Standing capacity below seated is nonsense.
    cli.fails(
        2,
        "wedding",
        "space-add",
        "HALL",
        "--name",
        "Hall",
        "--capacity-seated",
        "120",
        "--capacity-standing",
        "100",
        "--hire-fee",
        "4000",
    )
    seed_spaces = cli.ok(
        "wedding",
        "space-add",
        "HALL",
        "--name",
        "Barrel hall",
        "--capacity-seated",
        "120",
        "--capacity-standing",
        "180",
        "--hire-fee",
        "4000",
        "--deposit-percent",
        "25",
    )["space"]
    assert seed_spaces["hire_fee"] == "$4,000.00"
    cli.fails(
        1,
        "wedding",
        "space-add",
        "HALL",
        "--name",
        "Again",
        "--capacity-seated",
        "10",
        "--capacity-standing",
        "10",
        "--hire-fee",
        "100",
    )
    # Guests must fit; event cannot predate the booking.
    err = cli.fails(
        1,
        "wedding",
        "book",
        "W1",
        "--space",
        "HALL",
        "--client",
        "Ana",
        "--event-on",
        "2026-09-12",
        "--guests",
        "181",
        "--booked-on",
        "2026-01-10",
    )
    assert "do not fit" in err["message"]
    cli.fails(
        2,
        "wedding",
        "book",
        "W1",
        "--space",
        "HALL",
        "--client",
        "Ana",
        "--event-on",
        "2026-01-01",
        "--guests",
        "50",
        "--booked-on",
        "2026-01-10",
    )
    booking = book(cli)
    assert booking["status"] == "enquiry"
    assert booking["deposit_due_cents"] == 100000  # 25% of $4,000
    assert booking["deposit_paid"] is False
    cli.fails(2, "wedding", "show", "NOPE")
    cli.fails(
        2,
        "wedding",
        "book",
        "W2",
        "--space",
        "NOPE",
        "--client",
        "Ana",
        "--event-on",
        "2026-09-12",
        "--guests",
        "50",
        "--booked-on",
        "2026-01-10",
    )


def test_confirm_needs_deposit_and_free_date(cli: Cli) -> None:
    seed(cli)
    book(cli, "W1")
    book(cli, "W2")  # same space, same day: both enquiries for now
    # Deposit first.
    err = cli.fails(1, "wedding", "confirm", "W1")
    assert "deposit" in err["message"]
    cli.ok("wedding", "pay", "W1", "--amount", "600", "--on", "2026-01-12")
    cli.fails(1, "wedding", "confirm", "W1")
    cli.ok("wedding", "pay", "W1", "--amount", "400", "--on", "2026-01-20")
    booking = cli.ok("wedding", "confirm", "W1")["booking"]
    assert booking["status"] == "confirmed"
    assert booking["deposit_paid"] is True
    # W2 pays its deposit but the date is gone.
    cli.ok("wedding", "pay", "W2", "--amount", "1000", "--on", "2026-01-21")
    err = cli.fails(1, "wedding", "confirm", "W2")
    assert "already booked" in err["message"]
    # Cancelling W2 as an enquiry refunds everything paid.
    booking = cli.ok("wedding", "cancel", "W2", "--on", "2026-01-22")["booking"]
    assert booking["refund_percent"] == 100
    assert booking["refund_owed_cents"] == 100000
    # A different space on the same day is fine.
    book(cli, "W3", space="LAWN")
    cli.ok("wedding", "pay", "W3", "--amount", "500", "--on", "2026-01-22")
    assert cli.ok("wedding", "confirm", "W3")["booking"]["status"] == ("confirmed")
    # Space with a future confirmed booking cannot retire.
    cli.fails(1, "wedding", "space-retire", "HALL", "--on", "2026-02-01")


def test_extras_payments_and_completion(cli: Cli) -> None:
    seed(cli)
    book(cli)
    cli.ok(
        "wedding",
        "extra",
        "W1",
        "--item",
        "Glass hire",
        "--quantity",
        "120",
        "--unit-price",
        "2.50",
    )
    booking = cli.ok(
        "wedding",
        "extra",
        "W1",
        "--item",
        "Barrel tables",
        "--quantity",
        "6",
        "--unit-price",
        "40",
    )["booking"]
    # $4,000 hire + $300 glasses + $240 tables.
    assert booking["total_cents"] == 454000
    assert booking["extras_total"] == "$540.00"
    # Overpayment refuses.
    err = cli.fails(
        1,
        "wedding",
        "pay",
        "W1",
        "--amount",
        "4540.01",
        "--on",
        "2026-01-12",
    )
    assert "exceeds" in err["message"]
    cli.ok("wedding", "pay", "W1", "--amount", "1000", "--on", "2026-01-12")
    cli.ok("wedding", "confirm", "W1")
    # Cannot complete before the day, nor with a balance owing.
    cli.fails(1, "wedding", "complete", "W1", "--on", "2026-09-11")
    err = cli.fails(1, "wedding", "complete", "W1", "--on", "2026-09-12")
    assert "still owes" in err["message"]
    cli.ok("wedding", "pay", "W1", "--amount", "3540", "--on", "2026-09-01")
    booking = cli.ok("wedding", "complete", "W1", "--on", "2026-09-12")["booking"]
    assert booking["status"] == "completed"
    assert booking["balance_outstanding_cents"] == 0
    # Completed bookings are frozen.
    cli.fails(1, "wedding", "extra", "W1", "--item", "Late", "--unit-price", "10")
    cli.fails(1, "wedding", "pay", "W1", "--amount", "1", "--on", "2026-09-13")
    shown = cli.ok("wedding", "show", "W1")
    assert len(shown["extras"]) == 2
    assert len(shown["payments"]) == 2


def test_cancellation_refund_tiers(cli: Cli) -> None:
    seed(cli)
    # Each booking pays $2,000, then cancels at a different notice.
    cases = [
        # code, event, cancel date, expected percent
        ("WA", "2026-12-01", "2026-05-01", 100),  # >180 days
        ("WB", "2026-09-12", "2026-05-20", 75),  # 115 days
        ("WC", "2026-09-12", "2026-07-20", 50),  # 54 days
        ("WD", "2026-09-12", "2026-08-25", 25),  # 18 days
        ("WE", "2026-09-12", "2026-09-05", 0),  # 7 days
    ]
    for code, event_on, _cancel, _pct in cases:
        book(cli, code, event_on=event_on)
        cli.ok("wedding", "pay", code, "--amount", "2000", "--on", "2026-01-12")
        # Confirm only WA/WB path conflicts: same-day others would
        # clash, so confirm each then cancel before the next confirms.
        cli.ok("wedding", "confirm", code)
        booking = cli.ok("wedding", "cancel", code, "--on", _cancel)["booking"]
        assert booking["refund_percent"] == _pct, code
        assert booking["refund_owed_cents"] == 200000 * _pct // 100, code
    # Refund payout ledger is capped at what is owed.
    cli.fails(
        1,
        "wedding",
        "refund",
        "WB",
        "--amount",
        "1500.01",
        "--on",
        "2026-05-21",
    )
    booking = cli.ok(
        "wedding", "refund", "WB", "--amount", "1500", "--on", "2026-05-21"
    )["booking"]
    assert booking["refund_owed_cents"] == 0
    assert booking["refunded"] == "$1,500.00"
    # No refund on a live booking; no double cancellation.
    book(cli, "WF", event_on="2027-03-01")
    cli.fails(1, "wedding", "refund", "WF", "--amount", "1", "--on", "2026-02-01")
    cli.fails(1, "wedding", "cancel", "WA", "--on", "2026-05-02")


def test_report_and_lists(cli: Cli) -> None:
    seed(cli)
    book(cli, "W1")
    cli.ok("wedding", "pay", "W1", "--amount", "1000", "--on", "2026-01-12")
    cli.ok("wedding", "confirm", "W1")
    book(cli, "W2", event_on="2026-10-03", space="LAWN")
    cli.ok("wedding", "pay", "W2", "--amount", "2500", "--on", "2026-01-12")
    cli.ok("wedding", "confirm", "W2")
    cli.ok("wedding", "complete", "W2", "--on", "2026-10-03")
    book(cli, "W3", event_on="2026-11-07")
    report = cli.ok("wedding", "report", "--on", "2026-06-01")
    assert report["spaces"] == 2
    assert report["confirmed"] == 1
    assert report["completed"] == 1
    assert report["enquiries"] == 1
    assert report["booked_revenue"] == "$6,500.00"
    assert report["collected_total"] == "$3,500.00"
    assert report["outstanding_total"] == "$3,000.00"
    assert [u["code"] for u in report["upcoming"]] == ["W1"]
    assert report["by_space"]["HALL"]["revenue"] == "$4,000.00"
    listing = cli.ok("wedding", "list", "--status", "confirmed")
    assert [b["code"] for b in listing["bookings"]] == ["W1"]
    spaces = cli.ok("wedding", "spaces", "--on", "2026-06-01")
    hall = [s for s in spaces["spaces"] if s["code"] == "HALL"][0]
    assert hall["upcoming_confirmed"] == 1
    cli.fails(2, "wedding", "list", "--status", "bogus")
    # Retiring an idle space works and blocks new bookings.
    cli.ok(
        "wedding",
        "space-add",
        "CELLAR",
        "--name",
        "Old cellar",
        "--capacity-seated",
        "40",
        "--capacity-standing",
        "60",
        "--hire-fee",
        "900",
    )
    cli.ok("wedding", "space-retire", "CELLAR", "--on", "2026-06-01")
    cli.fails(
        1,
        "wedding",
        "book",
        "W9",
        "--space",
        "CELLAR",
        "--client",
        "Ana",
        "--event-on",
        "2026-12-01",
        "--guests",
        "30",
        "--booked-on",
        "2026-06-02",
    )
