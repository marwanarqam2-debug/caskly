"""Canopy work and irrigation records with derived depth and cost."""

from __future__ import annotations

from helpers import Cli


def test_irrigation_depth_and_moisture_warning(cli: Cli) -> None:
    cli.seed_vineyard()  # NORTH is 2.5 ha, plantings 1 (rows 1-20) + 2
    work = cli.ok(
        "work",
        "add",
        "IRR1",
        "--block",
        "NORTH",
        "--kind",
        "irrigation",
        "--on",
        "2026-07-01",
        "--water-l",
        "250000",
        "--method",
        "drip",
        "--soil-moisture-before",
        "18.5",
        "--soil-moisture-after",
        "24",
        "--crew-hours",
        "6.5",
        "--cost",
        "320",
    )["work"]
    # 250,000 L over 2.5 ha = 10 mm.
    assert work["depth_mm"] == "10"
    assert work["water_litres"] == "250000"
    assert work["area_ha"] == "2.5"
    assert work["cost_per_ha"] == "$128.00"
    assert work["soil_moisture_before_pct"] == "18.5"
    assert work["warnings"] == []

    dry = cli.ok(
        "work",
        "add",
        "IRR2",
        "--block",
        "NORTH",
        "--kind",
        "irrigation",
        "--on",
        "2026-07-15",
        "--water-l",
        "100000",
        "--soil-moisture-before",
        "22",
        "--soil-moisture-after",
        "21",
    )["work"]
    assert dry["method"] == "drip"  # default
    assert len(dry["warnings"]) == 1

    summary = cli.ok("work", "summary", "--season", "2026", "--as-of", "2026-07-25")
    assert summary["by_kind"][0]["kind"] == "irrigation"
    assert summary["by_kind"][0]["water_litres"] == "350000"
    block = summary["by_block"][0]
    assert block["last_irrigation_on"] == "2026-07-15"
    assert block["days_since_irrigation"] == 10
    assert summary["total_cost"] == "$320.00"


def test_canopy_work_rows_and_duplicates(cli: Cli) -> None:
    cli.seed_vineyard()
    work = cli.ok(
        "work",
        "add",
        "PRUNE1",
        "--block",
        "NORTH",
        "--planting",
        "1",
        "--kind",
        "pruning",
        "--on",
        "2026-02-10",
        "--crew-hours",
        "120",
        "--cost",
        "2400",
    )["work"]
    assert work["row_start"] == 1
    assert work["row_end"] == 20
    assert work["variety_name"] == "Cabernet Sauvignon"
    assert work["water_litres"] is None

    dup = cli.fails(
        1,
        "work",
        "add",
        "PRUNE2",
        "--block",
        "NORTH",
        "--planting",
        "1",
        "--kind",
        "pruning",
        "--on",
        "2026-02-10",
    )
    assert dup["error"] == "conflict"

    # Rows outside the planting, water on canopy work, and irrigation
    # without water are all unusable input.
    err = cli.fails(
        2,
        "work",
        "add",
        "BAD1",
        "--block",
        "NORTH",
        "--planting",
        "1",
        "--kind",
        "hedging",
        "--on",
        "2026-06-01",
        "--row-start",
        "18",
        "--row-end",
        "25",
    )
    assert err["error"] == "validation_error"
    err = cli.fails(
        2,
        "work",
        "add",
        "BAD2",
        "--block",
        "NORTH",
        "--kind",
        "hedging",
        "--on",
        "2026-06-01",
        "--water-l",
        "1000",
    )
    assert err["error"] == "validation_error"
    err = cli.fails(
        2,
        "work",
        "add",
        "BAD3",
        "--block",
        "NORTH",
        "--kind",
        "irrigation",
        "--on",
        "2026-06-01",
    )
    assert err["error"] == "validation_error"
    # Planting 2 is Chardonnay rows 21-30; wrong-block check needs a
    # second block.
    cli.ok("block", "add", "SOUTH", "--name", "South", "--area-ha", "1")
    err = cli.fails(
        2,
        "work",
        "add",
        "BAD4",
        "--block",
        "SOUTH",
        "--planting",
        "1",
        "--kind",
        "tying",
        "--on",
        "2026-03-01",
    )
    assert err["error"] == "validation_error"


def test_void_excludes_from_summary(cli: Cli) -> None:
    cli.seed_vineyard()
    cli.ok(
        "work",
        "add",
        "LEAF1",
        "--block",
        "NORTH",
        "--kind",
        "leaf_removal",
        "--on",
        "2026-06-20",
        "--crew-hours",
        "40",
        "--cost",
        "800",
    )
    voided = cli.ok("work", "void", "LEAF1", "--reason", "entered twice")["work"]
    assert voided["status"] == "void"
    err = cli.fails(1, "work", "void", "LEAF1", "--reason", "again")
    assert err["error"] == "illegal_transition"

    listed = cli.ok("work", "list", "--block", "NORTH")
    assert listed["work"] == []
    listed = cli.ok("work", "list", "--include-void")
    assert len(listed["work"]) == 1
    summary = cli.ok("work", "summary", "--season", "2026")
    assert summary["by_kind"] == []
    assert summary["total_cost"] == "$0.00"

    # After voiding, the same pass can be recorded correctly.
    cli.ok(
        "work",
        "add",
        "LEAF2",
        "--block",
        "NORTH",
        "--kind",
        "leaf_removal",
        "--on",
        "2026-06-20",
        "--crew-hours",
        "38",
        "--cost",
        "760",
    )
    shown = cli.ok("work", "show", "LEAF2")["work"]
    assert shown["crew_hours"] == "38"
    missing = cli.fails(2, "work", "show", "NOPE")
    assert missing["error"] == "not_found"
