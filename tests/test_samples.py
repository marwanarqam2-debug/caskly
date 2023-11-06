"""Trade/press samples: caps, duplicate guard, dispatch, outcomes."""

from __future__ import annotations

from helpers import Cli
from test_sales import stocked


def recipient(
    cli: Cli, code: str = "DIST1", channel: str = "distributor", cap: str | None = None
) -> dict:
    argv = [
        "sample",
        "recipient",
        "add",
        code,
        "--name",
        f"Recipient {code}",
        "--channel",
        channel,
        "--on",
        "2026-01-05",
    ]
    if cap:
        argv += ["--annual-cap", cap]
    return cli.ok(*argv)["recipient"]


def request(
    cli: Cli,
    code: str = "SMP1",
    recipient_code: str = "DIST1",
    bottles: str = "6",
    on: str = "2026-01-10",
    repeat_reason: str | None = None,
) -> dict:
    argv = [
        "sample",
        "request",
        "add",
        code,
        "--recipient",
        recipient_code,
        "--stock",
        "BOT1",
        "--bottles",
        bottles,
        "--purpose",
        "spring listing pitch",
        "--on",
        on,
    ]
    if repeat_reason:
        argv += ["--repeat-reason", repeat_reason]
    return cli.ok(*argv)["request"]


def dispatched(cli: Cli, code: str = "SMP1", on: str = "2026-01-15") -> dict:
    cli.ok("sample", "request", "approve", code, "--on", "2026-01-12")
    return cli.ok(
        "sample",
        "request",
        "dispatch",
        code,
        "--bottle-cost",
        "9.50",
        "--shipping",
        "14",
        "--on",
        on,
    )["request"]


def test_recipient_and_request_lifecycle(cli: Cli) -> None:
    stocked(cli, cases=10)
    view = recipient(cli, cap="24")
    assert view["channel"] == "distributor"
    assert view["cap_remaining"] == 24
    req = request(cli)
    assert req["status"] == "requested"
    assert req["stock_code"] == "BOT1"
    assert req["vintage"] == 2026
    assert req["total_cost"] is None
    sent = dispatched(cli)
    assert sent["status"] == "dispatched"
    assert sent["cases_broken"] == 1  # 6 bottles out of a 12-case
    assert sent["follow_up_due"] == "2026-02-05"  # 21 days on
    assert sent["total_cost_cents"] == 6 * 950 + 1400
    stock = cli.ok("stock", "show", "BOT1")["stock"]
    assert stock["cases_on_hand"] == 9
    assert stock["loose_bottles"] == 6
    outcome = cli.ok(
        "sample",
        "request",
        "outcome",
        "SMP1",
        "--outcome",
        "listed",
        "--on",
        "2026-02-01",
    )["request"]
    assert outcome["outcome"] == "listed"
    shown = cli.ok("sample", "recipient", "show", "DIST1", "--year", "2026")[
        "recipient"
    ]
    assert shown["committed_bottles"] == 6
    assert shown["cap_remaining"] == 18
    assert shown["conversions"] == 1


def test_duplicate_guard_and_repeat_reason(cli: Cli) -> None:
    stocked(cli, cases=10)
    recipient(cli)
    request(cli)
    dup = cli.fails(
        1,
        "sample",
        "request",
        "add",
        "SMP2",
        "--recipient",
        "DIST1",
        "--stock",
        "BOT1",
        "--bottles",
        "2",
        "--on",
        "2026-02-01",
    )
    assert dup["error"] == "conflict"
    again = request(
        cli,
        "SMP2",
        bottles="2",
        on="2026-02-01",
        repeat_reason="second buyer at the same distributor",
    )
    assert again["repeat_reason"].startswith("second buyer")
    # After the 90-day window a fresh request needs no reason, once
    # the earlier ones are closed.
    cli.ok("sample", "request", "decline", "SMP1", "--reason", "not this season")
    cli.ok("sample", "request", "cancel", "SMP2", "--reason", "buyer left")
    later = request(cli, "SMP3", bottles="2", on="2026-06-01")
    assert later["status"] == "requested"


def test_annual_cap_checked_at_approval_and_dispatch(cli: Cli) -> None:
    stocked(cli, cases=10)
    recipient(cli, cap="8")
    request(cli, "SMP1", bottles="6")
    request(
        cli, "SMP2", bottles="6", on="2026-01-11", repeat_reason="different region team"
    )
    cli.ok("sample", "request", "approve", "SMP1", "--on", "2026-01-12")
    over = cli.fails(1, "sample", "request", "approve", "SMP2", "--on", "2026-01-12")
    assert over["error"] == "conflict"
    assert "cap is 8" in over["message"]
    # A smaller request that fits the remaining 2 bottles approves.
    request(
        cli,
        "SMP3",
        bottles="2",
        on="2026-01-12",
        repeat_reason="top-up for the same pitch",
    )
    cli.ok("sample", "request", "approve", "SMP3", "--on", "2026-01-13")
    listed = cli.ok("sample", "recipient", "list", "--year", "2026")["recipients"]
    assert listed[0]["committed_bottles"] == 8
    assert listed[0]["cap_remaining"] == 0


def test_dispatch_never_touches_reserved_cases(cli: Cli) -> None:
    stocked(cli, cases=2)
    recipient(cli)
    # Reserve both cases through a confirmed sales order.
    cli.ok("customer", "add", "REST1", "--name", "Bistro", "--kind", "trade")
    cli.ok("order", "add", "ORD1", "--customer", "REST1")
    cli.ok(
        "order",
        "line",
        "ORD1",
        "--stock",
        "BOT1",
        "--cases",
        "2",
        "--price-per-case",
        "180",
    )
    cli.ok("order", "confirm", "ORD1")
    request(cli, bottles="4")
    cli.ok("sample", "request", "approve", "SMP1", "--on", "2026-01-12")
    short = cli.fails(
        1,
        "sample",
        "request",
        "dispatch",
        "SMP1",
        "--bottle-cost",
        "9",
        "--on",
        "2026-01-15",
    )
    assert short["error"] == "insufficient_quantity"
    still = cli.ok("sample", "request", "show", "SMP1")["request"]
    assert still["status"] == "approved"


def test_state_machine_and_validation(cli: Cli) -> None:
    stocked(cli, cases=10)
    recipient(cli)
    request(cli)
    # Dispatch before approval, outcome before dispatch.
    cli.fails(
        1,
        "sample",
        "request",
        "dispatch",
        "SMP1",
        "--bottle-cost",
        "9",
        "--on",
        "2026-01-15",
    )
    cli.fails(
        1,
        "sample",
        "request",
        "outcome",
        "SMP1",
        "--outcome",
        "listed",
        "--on",
        "2026-01-20",
    )
    # Approval before the request date is unusable input.
    cli.fails(2, "sample", "request", "approve", "SMP1", "--on", "2026-01-01")
    sent = dispatched(cli)
    assert sent["status"] == "dispatched"
    # Dispatched cannot be cancelled or re-approved.
    cli.fails(1, "sample", "request", "cancel", "SMP1", "--reason", "oops")
    cli.fails(1, "sample", "request", "approve", "SMP1", "--on", "2026-01-16")
    # Score rules: distributor outcomes take no score.
    cli.fails(
        2,
        "sample",
        "request",
        "outcome",
        "SMP1",
        "--outcome",
        "reviewed",
        "--score",
        "90",
        "--on",
        "2026-02-01",
    )
    cli.fails(
        2,
        "sample",
        "request",
        "outcome",
        "SMP1",
        "--outcome",
        "listed",
        "--score",
        "90",
        "--on",
        "2026-02-01",
    )
    # Outcome before dispatch date.
    cli.fails(
        2,
        "sample",
        "request",
        "outcome",
        "SMP1",
        "--outcome",
        "listed",
        "--on",
        "2026-01-01",
    )
    # Bottle bounds and unknown references.
    cli.fails(
        2,
        "sample",
        "request",
        "add",
        "SMP9",
        "--recipient",
        "DIST1",
        "--stock",
        "BOT1",
        "--bottles",
        "25",
        "--on",
        "2026-03-01",
    )
    cli.fails(
        2,
        "sample",
        "request",
        "add",
        "SMP9",
        "--recipient",
        "NOPE",
        "--stock",
        "BOT1",
        "--bottles",
        "2",
        "--on",
        "2026-03-01",
    )
    cli.fails(
        2,
        "sample",
        "recipient",
        "add",
        "X1",
        "--name",
        "X",
        "--channel",
        "press",
        "--annual-cap",
        "0",
    )


def test_press_scores_and_blocking(cli: Cli) -> None:
    stocked(cli, cases=10)
    recipient(cli, "CRITIC1", channel="press")
    request(cli, "SMP1", recipient_code="CRITIC1", bottles="2")
    dispatched(cli)
    # A press review without a score is incomplete.
    cli.fails(
        2,
        "sample",
        "request",
        "outcome",
        "SMP1",
        "--outcome",
        "reviewed",
        "--on",
        "2026-02-01",
    )
    reviewed = cli.ok(
        "sample",
        "request",
        "outcome",
        "SMP1",
        "--outcome",
        "reviewed",
        "--score",
        "92",
        "--on",
        "2026-02-01",
    )["request"]
    assert reviewed["score"] == 92
    blocked = cli.ok(
        "sample",
        "recipient",
        "block",
        "CRITIC1",
        "--reason",
        "three vintages, no coverage",
    )["recipient"]
    assert blocked["status"] == "blocked"
    cli.fails(
        1,
        "sample",
        "request",
        "add",
        "SMP2",
        "--recipient",
        "CRITIC1",
        "--stock",
        "BOT1",
        "--bottles",
        "2",
        "--on",
        "2026-05-01",
    )
    assert cli.ok("sample", "recipient", "list")["recipients"] == []
    assert (
        len(cli.ok("sample", "recipient", "list", "--include-blocked")["recipients"])
        == 1
    )
    cli.ok("sample", "recipient", "unblock", "CRITIC1")
    cli.fails(1, "sample", "recipient", "unblock", "CRITIC1")


def test_report_conversion_cost_and_overdue(cli: Cli) -> None:
    stocked(cli, cases=20)
    recipient(cli, "DIST1", cap="48")
    recipient(cli, "CRITIC1", channel="press")
    request(cli, "SMP1", bottles="6")
    dispatched(cli, "SMP1")
    cli.ok(
        "sample",
        "request",
        "outcome",
        "SMP1",
        "--outcome",
        "ordered",
        "--on",
        "2026-02-01",
    )
    request(cli, "SMP2", recipient_code="CRITIC1", bottles="2", on="2026-01-11")
    dispatched(cli, "SMP2", on="2026-01-16")
    request(cli, "SMP3", bottles="4", on="2026-01-20", repeat_reason="second region")
    report = cli.ok("sample", "report", "--year", "2026", "--as-of", "2026-03-01")
    assert report["dispatched_requests"] == 2
    assert report["conversions"] == 1
    assert report["conversion_pct"] == 50.0
    channels = {c["channel"]: c for c in report["channels"]}
    assert channels["distributor"]["cost_cents"] == 6 * 950 + 1400
    assert channels["distributor"]["cost_per_conversion"] == "$71.00"
    assert channels["press"]["reviews"] == 0
    overdue = [r["code"] for r in report["overdue_follow_ups"]]
    assert overdue == ["SMP2"]
    awaiting = [r["code"] for r in report["awaiting_decision_or_dispatch"]]
    assert awaiting == ["SMP3"]
    assert report["cap_usage"][0]["recipient"] == "DIST1"
    assert report["cap_usage"][0]["committed"] == 6
    by_status = cli.ok("sample", "request", "list", "--status", "dispatched")
    assert len(by_status["requests"]) == 2
    by_channel = cli.ok("sample", "request", "list", "--channel", "press")
    assert [r["code"] for r in by_channel["requests"]] == ["SMP2"]
