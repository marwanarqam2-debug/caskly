"""Vineyard structure rules: varieties, blocks, plantings."""

from __future__ import annotations

from helpers import Cli


def test_variety_crud_and_duplicate(cli: Cli) -> None:
    cli.ok("init")
    added = cli.ok("variety", "add", "Syrah", "--color", "red", "--typical-brix", "25")[
        "variety"
    ]
    assert added["typical_brix"] == "25"
    err = cli.fails(1, "variety", "add", "syrah", "--color", "red")
    assert err["error"] == "conflict"
    cli.ok("variety", "add", "Riesling", "--color", "white")
    reds = cli.ok("variety", "list", "--color", "red")["varieties"]
    assert [row["name"] for row in reds] == ["Syrah"]
    shown = cli.ok("variety", "show", "Syrah")
    assert shown["live_vines"] == 0


def test_block_area_and_summary(cli: Cli) -> None:
    cli.seed_vineyard()
    block = cli.ok("block", "show", "north")
    assert block["block"]["area_ha"] == "2.5"
    assert block["live_vines"] == 6000
    assert block["vines_per_ha"] == 2400
    assert block["vine_share_by_color_pct"] == {"red": 66.7, "white": 33.3}
    listed = cli.ok("block", "list")["blocks"]
    assert listed[0]["plantings"] == 2
    summary = cli.ok("vineyard")
    assert summary["area_ha"] == "2.5"
    assert summary["live_vines"] == 6000
    assert summary["varieties"][0]["name"] == "Cabernet Sauvignon"


def test_planting_row_overlap_is_a_conflict(cli: Cli) -> None:
    cli.seed_vineyard()
    err = cli.fails(
        1,
        "planting",
        "add",
        "--block",
        "NORTH",
        "--variety",
        "Chardonnay",
        "--row-start",
        "20",
        "--row-end",
        "25",
        "--vines",
        "100",
        "--planted-on",
        "2024-04-01",
    )
    assert err["error"] == "conflict"
    assert "overlap" in err["message"]
    # Adjacent rows are fine.
    ok = cli.ok(
        "planting",
        "add",
        "--block",
        "NORTH",
        "--variety",
        "Chardonnay",
        "--row-start",
        "31",
        "--row-end",
        "32",
        "--vines",
        "400",
        "--planted-on",
        "2024-04-01",
        "--status",
        "young",
    )
    assert ok["planting"]["rows"] == "31-32"


def test_removed_planting_frees_its_rows(cli: Cli) -> None:
    cli.seed_vineyard()
    cli.ok("planting", "status", "2", "removed", "--on", "2023-11-01")
    shown = cli.ok("planting", "show", "2")["planting"]
    assert shown["removed_on"] == "2023-11-01"
    cli.ok(
        "planting",
        "add",
        "--block",
        "NORTH",
        "--variety",
        "Chardonnay",
        "--row-start",
        "21",
        "--row-end",
        "30",
        "--vines",
        "2100",
        "--planted-on",
        "2023-04-01",
        "--status",
        "young",
    )
    err = cli.fails(1, "planting", "status", "2", "producing")
    assert err["error"] == "illegal_transition"


def test_planting_status_machine(cli: Cli) -> None:
    cli.seed_vineyard()
    # Young vines come into production; producing vines can be grafted.
    assert (
        cli.ok("planting", "status", "2", "producing")["planting"]["status"]
        == "producing"
    )
    assert (
        cli.ok("planting", "status", "1", "grafted")["planting"]["status"] == "grafted"
    )
    # A grafted planting goes back through young before producing.
    cli.fails(1, "planting", "status", "1", "grafted")


def test_block_status_rules(cli: Cli) -> None:
    cli.seed_vineyard()
    # Producing vines block fallow/retired.
    err = cli.fails(1, "block", "status", "NORTH", "fallow")
    assert err["error"] == "illegal_transition"
    cli.ok("planting", "status", "1", "removed", "--on", "2023-11-01")
    # Young planting remains, so fallow is allowed now.
    assert cli.ok("block", "status", "NORTH", "fallow")["block"]["status"] == "fallow"
    # No new planting in a fallow block.
    cli.fails(
        1,
        "planting",
        "add",
        "--block",
        "NORTH",
        "--variety",
        "Chardonnay",
        "--row-start",
        "40",
        "--row-end",
        "41",
        "--vines",
        "100",
        "--planted-on",
        "2023-04-01",
    )
    cli.ok("block", "status", "NORTH", "active")
    cli.ok("planting", "status", "2", "removed", "--on", "2023-01-15")
    cli.ok("block", "status", "NORTH", "retired")
    cli.fails(1, "block", "status", "NORTH", "active")
    cli.fails(1, "block", "status", "NORTH", "retired")


def test_planting_filters(cli: Cli) -> None:
    cli.seed_vineyard()
    young = cli.ok("planting", "list", "--status", "young")["plantings"]
    assert len(young) == 1 and young[0]["variety_name"] == "Chardonnay"
    by_variety = cli.ok("planting", "list", "--variety", "Cabernet Sauvignon")[
        "plantings"
    ]
    assert len(by_variety) == 1
    assert cli.ok("planting", "list", "--block", "NORTH")["plantings"]
    cli.fails(2, "planting", "show", "999")
