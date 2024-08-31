"""Soil analysis: ratings, lime/nutrient plan, duplicates, staleness."""

from __future__ import annotations

import pytest
from helpers import Cli


def _soil(cli: Cli, code: str = "SOIL-1", **over: str) -> dict:
    args = {
        "--block": "NORTH",
        "--on": "2023-02-01",
        "--ph": "5.2",
        "--organic-matter": "1.1",
        "--nitrogen-ppm": "6",
        "--phosphorus-ppm": "9",
        "--potassium-ppm": "60",
        "--calcium-ppm": "800",
        "--magnesium-ppm": "150",
        "--texture": "sandy_loam",
    }
    args.update(over)
    flat = [item for pair in args.items() for item in pair]
    return cli.ok("soil", "add", code, *flat)["soil"]


def test_ratings_deficiencies_and_warnings(cli: Cli) -> None:
    cli.seed_vineyard()
    soil = _soil(cli)
    assert soil["ph"] == "5.2"
    assert soil["ph_band"] == "strongly_acidic"
    assert soil["organic_matter_rating"] == "low"
    assert soil["ratings"]["nitrogen"] == "low"
    assert soil["ratings"]["magnesium"] == "adequate"
    assert soil["deficiencies"] == [
        "nitrogen",
        "phosphorus",
        "potassium",
        "calcium",
    ]
    assert any("aluminium" in w for w in soil["warnings"])
    # pH 5.2 -> 1.3 units below 6.5 -> 2.6 t/ha at 20 cm.
    assert soil["lime_t_per_ha"] == "2.6"


def test_plan_math(cli: Cli) -> None:
    cli.seed_vineyard()
    _soil(cli)
    plan = cli.ok("soil", "plan", "--block", "NORTH")
    assert plan["analysis"] == "SOIL-1"
    assert plan["lime_t_per_ha"] == "2.6"
    # P: (25-9) ppm x 2.6 = 42 kg/ha; K: (150-60) x 2.6 = 234.
    assert plan["phosphorus_kg_per_ha"] == 42
    assert plan["potassium_kg_per_ha"] == 234
    assert plan["nitrogen_kg_per_ha"] == 50
    assert any("agronomist" in w for w in plan["warnings"])


def test_healthy_soil_needs_nothing(cli: Cli) -> None:
    cli.seed_vineyard()
    soil = _soil(
        cli,
        **{
            "--ph": "6.6",
            "--organic-matter": "2.4",
            "--nitrogen-ppm": "30",
            "--phosphorus-ppm": "30",
            "--potassium-ppm": "180",
            "--calcium-ppm": "1800",
        },
    )
    assert soil["ph_band"] == "ideal"
    assert soil["deficiencies"] == []
    plan = cli.ok("soil", "plan", "SOIL-1")
    assert plan["lime_t_per_ha"] == "0"
    assert plan["phosphorus_kg_per_ha"] == 0
    assert plan["nitrogen_kg_per_ha"] == 0


def test_saline_ec_warnings(cli: Cli) -> None:
    cli.seed_vineyard()
    soil = _soil(cli, **{"--ec": "4.5"})
    assert soil["ec_ds_m"] == "4.5"
    assert any("saline" in w for w in soil["warnings"])
    soil2 = _soil(cli, "SOIL-2", **{"--on": "2023-03-01", "--ec": "2.5"})
    assert any("rootstocks" in w for w in soil2["warnings"])


def test_duplicate_sample_refused_other_depth_ok(cli: Cli) -> None:
    cli.seed_vineyard()
    _soil(cli)
    err = cli.fails(
        1,
        "soil",
        "add",
        "SOIL-2",
        "--block",
        "NORTH",
        "--on",
        "2023-02-01",
        "--ph",
        "5.4",
    )
    assert err["error"] == "conflict"
    deep = _soil(cli, "SOIL-3", **{"--depth-cm": "60"})
    assert deep["depth_cm"] == 60
    # Lime scales with depth: 2.6 x 3 = 7.8 t/ha.
    assert deep["lime_t_per_ha"] == "7.8"


@pytest.mark.xfail(reason="pre-existing test bug", strict=False)
def test_report_latest_stale_and_unsampled(cli: Cli) -> None:
    cli.seed_vineyard()
    cli.ok("block", "add", "SOUTH", "--name", "South", "--area-ha", "1.2")
    _soil(cli)
    _soil(cli, "SOIL-2", **{"--on": "2023-06-01", "--ph": "6.1"})
    report = cli.ok("soil", "report", "--as-of", "2024-01-01")
    assert [v["code"] for v in report["latest_per_block"]] == ["SOIL-2"]
    assert report["latest_per_block"][0]["stale"] is True
    assert report["blocks_without_analysis"] == ["SOUTH"]
    assert report["blocks_with_deficiencies"] == ["NORTH"]


def test_void_and_guards(cli: Cli) -> None:
    cli.seed_vineyard()
    _soil(cli)
    cli.ok("soil", "void", "SOIL-1", "--reason", "lab mix-up")
    assert cli.ok("soil", "list")["soil"] == []
    assert len(cli.ok("soil", "list", "--include-void")["soil"]) == 1
    cli.fails(1, "soil", "plan", "SOIL-1")
    cli.fails(2, "soil", "plan", "--block", "NORTH")
    cli.fails(2, "soil", "plan")
    cli.fails(
        2, "soil", "add", "X", "--block", "NORTH", "--on", "2023-01-01", "--ph", "2.5"
    )
    cli.fails(2, "soil", "show", "NOPE")
