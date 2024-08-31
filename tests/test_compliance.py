"""Compliance returns computed from bottling, dispatch and tastings."""

from __future__ import annotations

from helpers import Cli
from test_sales import draft_order, stocked, trade_customer


def december_books(cli: Cli) -> None:
    """100 cases bottled, 20 shipped to trade, all in Dec 2023."""
    stocked(cli, cases=100)
    # stocked() completes without --on, so date the run via a second
    # explicit completion is impossible; instead rely on ship dates
    # and use a wide custom period covering today for bottling.
    trade_customer(cli)
    draft_order(cli)
    cli.ok("order", "confirm", "ORD1")
    cli.ok("order", "ship", "ORD1", "--on", "2023-12-21")


def test_compute_snapshots_dispatch_and_duty(cli: Cli) -> None:
    december_books(cli)
    added = cli.ok(
        "compliance",
        "add",
        "DEC26",
        "--from",
        "2023-12-01",
        "--to",
        "2023-12-31",
        "--duty-rate",
        "2.50",
    )["return"]
    assert added["status"] == "draft"
    assert added["computed"] is False

    # Filing before computing is refused.
    err = cli.fails(2, "compliance", "file", "DEC26", "--on", "2024-01-05")
    assert err["error"] == "validation_error"

    computed = cli.ok("compliance", "compute", "DEC26")["return"]
    lines = {line["category"]: line for line in computed["lines"]}
    # 20 cases x 12 bottles x 750 ml = 180 litres dispatched.
    assert lines["trade_dispatch"]["computed_litres"] == "180"
    assert lines["trade_dispatch"]["cases"] == 20
    assert lines["trade_dispatch"]["bottles"] == 240
    assert lines["trade_dispatch"]["sources"] == 1
    assert lines["club_dispatch"]["computed_litres"] == "0"
    assert computed["dispatched_litres"] == "180"
    # 180 L at $2.50/L.
    assert computed["duty_estimate"] == "$450.00"

    filed = cli.ok(
        "compliance",
        "file",
        "DEC26",
        "--on",
        "2024-01-05",
        "--reference",
        "EXC-2023-12",
    )["return"]
    assert filed["status"] == "filed"
    assert filed["reference"] == "EXC-2023-12"

    # A filed return is frozen.
    err = cli.fails(1, "compliance", "compute", "DEC26")
    assert err["error"] == "illegal_transition"
    err = cli.fails(
        1,
        "compliance",
        "declare",
        "DEC26",
        "--category",
        "trade_dispatch",
        "--litres",
        "180",
    )
    assert err["error"] == "illegal_transition"

    accepted = cli.ok("compliance", "decide", "DEC26", "accepted")["return"]
    assert accepted["status"] == "accepted"
    summary = cli.ok("compliance", "summary", "--year", "2023")
    assert summary["returns_by_status"]["accepted"] == 1
    assert summary["duty_estimate_filed"] == "$450.00"
    cats = {c["category"]: c for c in summary["filed_categories"]}
    assert cats["trade_dispatch"]["litres"] == "180"


def test_overlap_kind_and_period_guards(cli: Cli) -> None:
    cli.ok("init")
    # A 40-day "monthly" period is unusable input.
    err = cli.fails(
        2,
        "compliance",
        "add",
        "BAD1",
        "--from",
        "2023-12-01",
        "--to",
        "2024-01-09",
    )
    assert err["error"] == "validation_error"
    err = cli.fails(
        2,
        "compliance",
        "add",
        "BAD2",
        "--kind",
        "custom",
        "--from",
        "2023-12-31",
        "--to",
        "2023-12-01",
    )
    assert err["error"] == "validation_error"

    cli.ok(
        "compliance",
        "add",
        "DEC26",
        "--from",
        "2023-12-01",
        "--to",
        "2023-12-31",
    )
    err = cli.fails(
        1,
        "compliance",
        "add",
        "DEC26B",
        "--kind",
        "custom",
        "--from",
        "2023-12-15",
        "--to",
        "2024-01-15",
    )
    assert err["error"] == "conflict"
    dup = cli.fails(
        1,
        "compliance",
        "add",
        "dec26",
        "--from",
        "2024-02-01",
        "--to",
        "2024-02-28",
    )
    assert dup["error"] == "conflict"
    # Adjacent periods are fine.
    cli.ok(
        "compliance",
        "add",
        "JAN27",
        "--from",
        "2024-01-01",
        "--to",
        "2024-01-31",
    )
    listed = cli.ok("compliance", "list", "--year", "2023")
    assert [r["code"] for r in listed["returns"]] == ["DEC26"]


def test_declared_variance_gate_and_rejection_cycle(cli: Cli) -> None:
    december_books(cli)
    cli.ok(
        "compliance",
        "add",
        "DEC26",
        "--from",
        "2023-12-01",
        "--to",
        "2023-12-31",
    )
    # Declare before compute: no line yet.
    err = cli.fails(
        2,
        "compliance",
        "declare",
        "DEC26",
        "--category",
        "trade_dispatch",
        "--litres",
        "170",
    )
    assert err["error"] == "validation_error"

    cli.ok("compliance", "compute", "DEC26")
    declared = cli.ok(
        "compliance",
        "declare",
        "DEC26",
        "--category",
        "trade_dispatch",
        "--litres",
        "170",
    )["return"]
    line = next(
        item for item in declared["lines"] if item["category"] == "trade_dispatch"
    )
    assert line["declared_litres"] == "170"
    assert line["variance_pct"] == -5.6

    # Recompute keeps the declared volume.
    again = cli.ok("compliance", "compute", "DEC26")["return"]
    line = next(item for item in again["lines"] if item["category"] == "trade_dispatch")
    assert line["declared_litres"] == "170"

    # >5% variance blocks filing until acknowledged; early filing too.
    err = cli.fails(2, "compliance", "file", "DEC26", "--on", "2023-12-20")
    assert err["error"] == "validation_error"
    err = cli.fails(1, "compliance", "file", "DEC26", "--on", "2024-01-05")
    assert err["error"] == "conflict"
    cli.ok(
        "compliance",
        "file",
        "DEC26",
        "--on",
        "2024-01-05",
        "--acknowledge-variance",
    )

    # Rejection frees the period; reopening then conflicts with the
    # replacement return.
    cli.ok("compliance", "decide", "DEC26", "rejected")
    cli.ok(
        "compliance",
        "add",
        "DEC26R",
        "--from",
        "2023-12-01",
        "--to",
        "2023-12-31",
    )
    err = cli.fails(1, "compliance", "decide", "DEC26", "draft")
    assert err["error"] == "conflict"
    err = cli.fails(1, "compliance", "decide", "DEC26R", "accepted")
    assert err["error"] == "illegal_transition"
    shown = cli.ok("compliance", "show", "DEC26R")["return"]
    assert shown["status"] == "draft"
    missing = cli.fails(2, "compliance", "show", "NOPE")
    assert missing["error"] == "not_found"
