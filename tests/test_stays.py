"""Guest stays: rooms, seasonal rates, housekeeping, billing."""

from __future__ import annotations

from helpers import Cli


def seed(cli: Cli) -> None:
    cli.ok("init")
    cli.ok(
        "stay",
        "room-add",
        "R1",
        "--name",
        "Barrel loft",
        "--kind",
        "suite",
        "--max-guests",
        "3",
        "--base-rate",
        "180",
    )
    cli.ok(
        "stay",
        "room-add",
        "C1",
        "--name",
        "Vine cottage",
        "--kind",
        "cottage",
        "--max-guests",
        "5",
        "--base-rate",
        "260",
    )
    cli.ok(
        "stay",
        "rate-add",
        "--room",
        "R1",
        "--label",
        "Harvest",
        "--starts-on",
        "2023-09-10",
        "--ends-on",
        "2023-09-20",
        "--nightly",
        "240",
    )


def book(cli: Cli, code: str = "S1", **over: str) -> dict:
    args = {
        "--room": "R1",
        "--guest": "Ana",
        "--guests": "2",
        "--check-in": "2023-09-09",
        "--check-out": "2023-09-12",
        "--booked-on": "2023-08-01",
    }
    args.update(over)
    flat: list[str] = []
    for key, value in args.items():
        flat += [key, value]
    return cli.ok("stay", "book", code, *flat)["stay"]


def test_room_and_rate_validation(cli: Cli) -> None:
    seed(cli)
    cli.fails(
        1,
        "stay",
        "room-add",
        "R1",
        "--name",
        "Dup",
        "--max-guests",
        "2",
        "--base-rate",
        "100",
    )
    cli.fails(
        2,
        "stay",
        "room-add",
        "R9",
        "--name",
        "Free",
        "--max-guests",
        "2",
        "--base-rate",
        "0",
    )
    # Seasonal windows for one room cannot overlap.
    cli.fails(
        1,
        "stay",
        "rate-add",
        "--room",
        "R1",
        "--label",
        "Clash",
        "--starts-on",
        "2023-09-15",
        "--ends-on",
        "2023-09-25",
        "--nightly",
        "200",
    )
    cli.fails(
        2,
        "stay",
        "rate-add",
        "--room",
        "R1",
        "--label",
        "Backwards",
        "--starts-on",
        "2023-10-05",
        "--ends-on",
        "2023-10-01",
        "--nightly",
        "200",
    )
    rates = cli.ok("stay", "rates", "--room", "R1")
    assert rates["count"] == 1
    assert rates["base_rate"] == "$180.00"
    rooms = cli.ok("stay", "rooms")
    assert rooms["count"] == 2
    assert all(r["clean"] for r in rooms["rooms"])


def test_seasonal_pricing_and_overlap(cli: Cli) -> None:
    seed(cli)
    stay = book(cli)
    # Nights: 9th at base 180, 10th and 11th at harvest 240.
    assert stay["nights"] == 3
    assert stay["room_total_cents"] == 66000
    assert stay["deposit_due_cents"] == 18000
    assert stay["average_nightly"] == "$220.00"
    # Overlapping stay refused; checkout day is free for the next guest.
    cli.fails(
        1,
        "stay",
        "book",
        "S2",
        "--room",
        "R1",
        "--guest",
        "Ben",
        "--check-in",
        "2023-09-11",
        "--check-out",
        "2023-09-13",
        "--booked-on",
        "2023-08-01",
    )
    nxt = book(cli, "S2", **{"--check-in": "2023-09-12", "--check-out": "2023-09-13"})
    assert nxt["room_total_cents"] == 24000
    # Party too big, backwards dates, check-in before booking.
    cli.fails(
        1,
        "stay",
        "book",
        "S3",
        "--room",
        "R1",
        "--guest",
        "Big",
        "--guests",
        "6",
        "--check-in",
        "2023-10-01",
        "--check-out",
        "2023-10-02",
        "--booked-on",
        "2023-08-01",
    )
    cli.fails(
        2,
        "stay",
        "book",
        "S3",
        "--room",
        "R1",
        "--guest",
        "Back",
        "--check-in",
        "2023-10-02",
        "--check-out",
        "2023-10-02",
        "--booked-on",
        "2023-08-01",
    )
    cli.fails(
        2,
        "stay",
        "book",
        "S3",
        "--room",
        "R1",
        "--guest",
        "Past",
        "--check-in",
        "2023-07-01",
        "--check-out",
        "2023-07-02",
        "--booked-on",
        "2023-08-01",
    )


def test_checkin_housekeeping_and_checkout(cli: Cli) -> None:
    seed(cli)
    book(cli)
    # Deposit caps pre-arrival payments and gates check-in.
    cli.fails(1, "stay", "pay", "S1", "--amount", "181", "--on", "2023-08-02")
    cli.fails(1, "stay", "check-in", "S1", "--on", "2023-09-09")
    cli.ok("stay", "pay", "S1", "--amount", "180", "--on", "2023-08-02")
    cli.fails(1, "stay", "check-in", "S1", "--on", "2023-09-08")
    # A pending housekeeping task blocks check-in until done.
    task = cli.ok(
        "stay",
        "task-add",
        "--room",
        "R1",
        "--kind",
        "inspect",
        "--due-on",
        "2023-09-09",
    )["task_id"]
    cli.fails(1, "stay", "check-in", "S1", "--on", "2023-09-09")
    cli.ok("stay", "task-done", "--task", str(task), "--on", "2023-09-09")
    cli.fails(1, "stay", "task-done", "--task", str(task), "--on", "2023-09-09")
    inside = cli.ok("stay", "check-in", "S1", "--on", "2023-09-09")["stay"]
    assert inside["status"] == "checked_in"
    cli.ok(
        "stay",
        "extra",
        "S1",
        "--item",
        "Breakfast",
        "--quantity",
        "2",
        "--unit-price",
        "25",
    )
    shown = cli.ok("stay", "show", "S1")
    assert shown["stay"]["total_cents"] == 71000
    assert shown["stay"]["balance_outstanding_cents"] == 53000
    cli.fails(1, "stay", "check-out", "S1", "--on", "2023-09-12")
    cli.ok("stay", "pay", "S1", "--amount", "530", "--on", "2023-09-12")
    done = cli.ok("stay", "check-out", "S1", "--on", "2023-09-12")["stay"]
    assert done["status"] == "completed"
    # Checkout queued a cleaning task; the room reads dirty.
    tasks = cli.ok("stay", "tasks", "--room", "R1", "--status", "pending")
    assert tasks["count"] == 1
    assert tasks["tasks"][0]["kind"] == "clean"
    rooms = cli.ok("stay", "rooms", "--on", "2023-09-12")
    loft = [r for r in rooms["rooms"] if r["code"] == "R1"][0]
    assert loft["clean"] is False


def test_extend_reprices_added_nights(cli: Cli) -> None:
    seed(cli)
    book(cli)
    book(cli, "S2", **{"--check-in": "2023-09-14", "--check-out": "2023-09-15"})
    # Extending into S2 is refused; two free nights price at harvest.
    cli.fails(1, "stay", "extend", "S1", "--check-out", "2023-09-15")
    cli.fails(2, "stay", "extend", "S1", "--check-out", "2023-09-12")
    extended = cli.ok("stay", "extend", "S1", "--check-out", "2023-09-14")["stay"]
    assert extended["nights"] == 5
    assert extended["room_total_cents"] == 66000 + 48000


def test_cancel_ladder_and_no_show(cli: Cli) -> None:
    seed(cli)
    book(cli, "EARLY", **{"--check-in": "2023-10-10", "--check-out": "2023-10-12"})
    cli.ok("stay", "pay", "EARLY", "--amount", "180", "--on", "2023-08-02")
    cancelled = cli.ok("stay", "cancel", "EARLY", "--on", "2023-09-01")["stay"]
    assert cancelled["refund_owed_cents"] == 18000
    cli.fails(1, "stay", "refund", "EARLY", "--amount", "181", "--on", "2023-09-01")
    refunded = cli.ok(
        "stay", "refund", "EARLY", "--amount", "180", "--on", "2023-09-01"
    )["stay"]
    assert refunded["refund_owed_cents"] == 0
    # Four days of notice: half back.
    book(cli, "LATE", **{"--check-in": "2023-10-10", "--check-out": "2023-10-12"})
    cli.ok("stay", "pay", "LATE", "--amount", "180", "--on", "2023-08-02")
    late = cli.ok("stay", "cancel", "LATE", "--on", "2023-10-06")["stay"]
    assert late["refund_owed_cents"] == 9000
    assert late["forfeited"] == "$90.00"
    # No-show forfeits the deposit, not before the day.
    book(cli, "GHOST", **{"--check-in": "2023-10-10", "--check-out": "2023-10-12"})
    cli.ok("stay", "pay", "GHOST", "--amount", "180", "--on", "2023-08-02")
    cli.fails(1, "stay", "no-show", "GHOST", "--on", "2023-10-09")
    ghost = cli.ok("stay", "no-show", "GHOST", "--on", "2023-10-10")["stay"]
    assert ghost["forfeited"] == "$180.00"


def test_retire_guard_and_report(cli: Cli) -> None:
    seed(cli)
    book(cli)
    cli.fails(1, "stay", "room-retire", "R1", "--on", "2023-08-15")
    cli.ok("stay", "pay", "S1", "--amount", "180", "--on", "2023-08-02")
    cli.ok("stay", "check-in", "S1", "--on", "2023-09-09")
    cli.ok("stay", "pay", "S1", "--amount", "480", "--on", "2023-09-12")
    cli.ok("stay", "check-out", "S1", "--on", "2023-09-12")
    book(
        cli,
        "GHOST",
        **{"--room": "C1", "--check-in": "2023-09-12", "--check-out": "2023-09-13"},
    )
    cli.ok("stay", "pay", "GHOST", "--amount", "260", "--on", "2023-08-02")
    cli.ok("stay", "no-show", "GHOST", "--on", "2023-09-12")
    retired = cli.ok("stay", "room-retire", "C1", "--on", "2023-09-13")["room"]
    assert retired["status"] == "retired"
    cli.fails(
        1,
        "stay",
        "book",
        "S9",
        "--room",
        "C1",
        "--guest",
        "Late",
        "--check-in",
        "2023-10-01",
        "--check-out",
        "2023-10-02",
        "--booked-on",
        "2023-09-13",
    )
    report = cli.ok("stay", "report", "--on", "2023-09-12")
    assert report["completed"] == 1
    assert report["room_nights_sold"] == 3
    assert report["average_daily_rate"] == "$220.00"
    assert report["total_revenue_cents"] == 66000
    assert report["no_show_percent"] == 50.0
    assert report["dirty_rooms"] == ["R1"]
    listing = cli.ok("stay", "list", "--status", "completed")
    assert listing["count"] == 1
