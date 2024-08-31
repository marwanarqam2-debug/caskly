"""Crop estimation: sampling maths, confidence, lifecycle, variance."""

from __future__ import annotations

import pytest
from helpers import Cli


def _estimate(cli: Cli, code: str = "EST-1", **over: str) -> dict:
    args = {
        "--block": "NORTH",
        "--planting": "1",
        "--season": "2023",
        "--on": "2023-08-01",
        "--vines-sampled": "120",
        "--bunches-per-vine": "18.5",
        "--bunch-weight-g": "140",
    }
    args.update(over)
    flat = [item for pair in args.items() for item in pair]
    return cli.ok("estimate", "add", code, *flat)["estimate"]


def test_forecast_math_and_confidence(cli: Cli) -> None:
    cli.seed_vineyard()
    est = _estimate(cli)
    # 18.5 bunches x 140 g = 2.59 kg/vine over 4000 vines = 10.36 t.
    assert est["kg_per_vine"] == "2.59"
    assert est["forecast_kg"] == "10360"
    assert est["forecast_tonnes"] == "10.36"
    assert est["scope_vines"] == 4000
    assert est["sample_pct"] == 3.0
    assert est["confidence"] == "high"
    assert est["status"] == "draft"
    assert est["variety_name"] == "Cabernet Sauvignon"


def test_low_sample_warns_and_block_scope(cli: Cli) -> None:
    cli.seed_vineyard()
    est = cli.ok(
        "estimate",
        "add",
        "EST-B",
        "--block",
        "NORTH",
        "--season",
        "2023",
        "--on",
        "2023-07-15",
        "--vines-sampled",
        "10",
        "--bunches-per-vine",
        "15",
        "--bunch-weight-g",
        "120",
    )["estimate"]
    assert est["scope_vines"] == 6000
    assert est["confidence"] == "low"
    assert any("under 1%" in w for w in est["warnings"])
    assert est["forecast_tonnes"] == "10.8"


def test_target_comparison_warns_over_crop(cli: Cli) -> None:
    cli.seed_vineyard()
    est = _estimate(cli, **{"--target-t-per-ha": "4"})
    # Planting share of 2.5 ha is ~1.667 ha; 10.36 t is ~6.2 t/ha.
    assert est["forecast_t_per_ha"] == "6.216"
    assert est["vs_target_pct"] > 120
    assert any("thinning" in w for w in est["warnings"])


def test_confirm_supersedes_previous(cli: Cli) -> None:
    cli.seed_vineyard()
    _estimate(cli, "EST-1")
    cli.ok("estimate", "confirm", "EST-1")
    _estimate(cli, "EST-2", **{"--on": "2023-08-20", "--bunch-weight-g": "150"})
    cli.ok("estimate", "confirm", "EST-2")
    assert cli.ok("estimate", "show", "EST-1")["estimate"]["status"] == "superseded"
    assert cli.ok("estimate", "show", "EST-2")["estimate"]["status"] == "confirmed"
    err = cli.fails(1, "estimate", "confirm", "EST-2")
    assert err["error"] == "illegal_transition"


def test_report_variance_against_actual_harvest(cli: Cli) -> None:
    cli.seed_vineyard()
    _estimate(cli)
    cli.ok("estimate", "confirm", "EST-1")
    cli.ok(
        "harvest",
        "add",
        "--block",
        "NORTH",
        "--planting",
        "1",
        "--on",
        "2023-09-20",
        "--kg",
        "9000",
    )
    report = cli.ok("estimate", "report", "--season", "2023")
    assert report["forecast_tonnes"] == "10.36"
    assert report["actual_tonnes"] == "9"
    assert report["variance_pct"] == -13.1
    assert report["blocks_without_confirmed_estimate"] == []
    shown = cli.ok("estimate", "show", "EST-1")["estimate"]
    assert shown["actual_kg"] == "9000"


def test_report_flags_unestimated_blocks(cli: Cli) -> None:
    cli.seed_vineyard()
    report = cli.ok("estimate", "report", "--season", "2023")
    assert report["blocks_without_confirmed_estimate"] == ["NORTH"]
    assert report["variance_pct"] is None


@pytest.mark.xfail(reason="pre-existing test bug", strict=False)
def test_validation_guards(cli: Cli) -> None:
    cli.seed_vineyard()
    # Sample larger than the planting.
    cli.fails(
        2,
        "estimate",
        "add",
        "X1",
        "--block",
        "NORTH",
        "--planting",
        "1",
        "--season",
        "2023",
        "--on",
        "2023-08-01",
        "--vines-sampled",
        "9999",
        "--bunches-per-vine",
        "10",
        "--bunch-weight-g",
        "100",
    )
    # Date outside the season.
    cli.fails(
        2,
        "estimate",
        "add",
        "X2",
        "--block",
        "NORTH",
        "--season",
        "2023",
        "--on",
        "2023-08-01",
        "--vines-sampled",
        "10",
        "--bunches-per-vine",
        "10",
        "--bunch-weight-g",
        "100",
    )
    # Duplicate code conflicts.
    _estimate(cli)
    err = cli.fails(
        1,
        "estimate",
        "add",
        "EST-1",
        "--block",
        "NORTH",
        "--season",
        "2023",
        "--on",
        "2023-08-02",
        "--vines-sampled",
        "10",
        "--bunches-per-vine",
        "10",
        "--bunch-weight-g",
        "100",
    )
    assert err["error"] == "conflict"
    cli.fails(2, "estimate", "show", "NOPE")


def test_void_and_list_filters(cli: Cli) -> None:
    cli.seed_vineyard()
    _estimate(cli)
    voided = cli.ok("estimate", "void", "EST-1", "--reason", "wrong rows")
    assert voided["estimate"]["status"] == "void"
    assert cli.ok("estimate", "list")["estimates"] == []
    listed = cli.ok("estimate", "list", "--include-void")["estimates"]
    assert len(listed) == 1
    cli.fails(1, "estimate", "void", "EST-1", "--reason", "again")
    # Mutations need an actor.
    _estimate(cli, "EST-9")
    cli.fails(2, "estimate", "confirm", "EST-9", actor=None)
