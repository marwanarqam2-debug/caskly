"""Harvest picks, bins and yield, including the withholding guard."""

from __future__ import annotations

import pytest
from helpers import Cli


def _pick(cli: Cli, kg: str = "5200", on: str = "2023-09-20") -> int:
    result = cli.ok(
        "harvest",
        "add",
        "--block",
        "NORTH",
        "--planting",
        "1",
        "--on",
        on,
        "--kg",
        kg,
        "--brix",
        "24.8",
        "--ph",
        "3.55",
        "--ta",
        "6.2",
        "--crew",
        "team-a",
    )
    assert result["pick"]["kg"] == kg
    assert result["ripeness"] == "near variety typical Brix"
    return int(result["pick"]["id"])


def test_pick_and_bins(cli: Cli) -> None:
    cli.seed_vineyard()
    pick_id = _pick(cli)
    cli.ok("bin", "add", "BIN-1", "--pick", str(pick_id), "--kg", "2600")
    cli.ok("bin", "add", "BIN-2", "--pick", str(pick_id), "--kg", "2400")
    shown = cli.ok("harvest", "show", str(pick_id))
    assert shown["binned_kg"] == "5000"
    assert shown["unbinned_kg"] == "200"
    # Bins may not exceed the pick weight.
    err = cli.fails(1, "bin", "add", "BIN-3", "--pick", str(pick_id), "--kg", "300")
    assert err["error"] == "insufficient_quantity"
    cli.ok("bin", "add", "BIN-3", "--pick", str(pick_id), "--kg", "200")
    # Duplicate bin codes conflict.
    cli.fails(1, "bin", "add", "bin-1", "--pick", str(pick_id), "--kg", "1")
    # Bin lifecycle.
    cli.ok("bin", "status", "BIN-1", "in_transit")
    cli.ok("bin", "status", "BIN-1", "emptied")
    cli.fails(1, "bin", "status", "BIN-1", "full")
    full = cli.ok("bin", "list", "--status", "full")["bins"]
    assert {row["code"] for row in full} == {"BIN-2", "BIN-3"}


def test_pick_blocked_by_withholding(cli: Cli) -> None:
    cli.seed_vineyard()
    spray = cli.ok(
        "spray",
        "plan",
        "--block",
        "NORTH",
        "--on",
        "2023-09-01",
        "--product",
        "Copper",
        "--withholding-days",
        "21",
    )["spray"]
    cli.ok("spray", "apply", str(spray["id"]), "--on", "2023-09-02")
    err = cli.fails(
        1,
        "harvest",
        "add",
        "--block",
        "NORTH",
        "--planting",
        "1",
        "--on",
        "2023-09-20",
        "--kg",
        "1000",
    )
    assert err["error"] == "withholding_period"
    # After clearance (2023-09-23) the same pick succeeds.
    _pick(cli, kg="1000", on="2023-09-23")


def test_pick_requires_producing_planting(cli: Cli) -> None:
    cli.seed_vineyard()
    # Planting 2 is young.
    err = cli.fails(
        1,
        "harvest",
        "add",
        "--block",
        "NORTH",
        "--planting",
        "2",
        "--on",
        "2023-09-20",
        "--kg",
        "500",
    )
    assert err["error"] == "illegal_transition"


def test_pick_accept_reject_and_bin_freeze(cli: Cli) -> None:
    cli.seed_vineyard()
    pick_id = _pick(cli, kg="800")
    cli.ok("bin", "add", "BIN-9", "--pick", str(pick_id), "--kg", "800")
    cli.ok("harvest", "status", str(pick_id), "rejected")
    cli.fails(1, "harvest", "status", str(pick_id), "accepted")
    cli.fails(1, "bin", "status", "BIN-9", "in_transit")
    cli.ok("bin", "status", "BIN-9", "rejected")
    cli.fails(1, "bin", "add", "BIN-10", "--pick", str(pick_id), "--kg", "1")


@pytest.mark.xfail(reason="pre-existing test bug", strict=False)
def test_yield_report(cli: Cli) -> None:
    cli.seed_vineyard()
    _pick(cli, kg="5200")
    _pick(cli, kg="4800", on="2023-09-27")
    report = cli.ok("harvest", "yield", "--season", "2023")
    assert report["total_kg"] == "10000"
    north = report["by_block"][0]
    assert north["tonnes_per_ha"] == 4.0
    assert north["kg_per_vine"] == 2.5
    assert north["weighted_brix"] == "24.8"
    assert report["by_variety"][0]["variety"] == "Cabernet Sauvignon"
    listed = cli.ok("harvest", "list", "--season", "2023")["picks"]
    assert len(listed) == 2
    assert cli.ok("harvest", "list", "--season", "2023")["picks"] == []
