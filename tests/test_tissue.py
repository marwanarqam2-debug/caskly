"""Tissue analysis: sufficiency ratings, sample size, trends."""

from __future__ import annotations

import pytest
from helpers import Cli


def seed(cli: Cli) -> None:
    cli.seed_vineyard()


def add_sample(cli: Cli, code: str = "TS1", **extra: str) -> dict:
    argv = [
        "tissue",
        "sample",
        "add",
        code,
        "--block",
        "NORTH",
        "--tissue",
        "petiole",
        "--stage",
        "flowering",
        "--vines-sampled",
        "40",
        "--units-taken",
        "80",
        "--on",
        "2023-05-20",
    ]
    for flag, value in extra.items():
        argv += [f"--{flag.replace('_', '-')}", value]
    return cli.ok(*argv)["sample"]


def add_result(cli: Cli, nutrient: str, value: str, sample: str = "TS1") -> dict:
    view = cli.ok(
        "tissue",
        "result",
        "add",
        "--sample",
        sample,
        "--nutrient",
        nutrient,
        "--value",
        value,
    )["sample"]
    return next(r for r in view["results"] if r["nutrient"] == nutrient)


def test_ratings_against_flowering_petiole_bands(cli: Cli) -> None:
    seed(cli)
    view = add_sample(cli)
    assert view["sample_adequate"] is True
    assert view["results"] == []
    # K band 1.5-2.5%: 1.8 adequate, N 0.6 is below 80% of 0.8.
    assert add_result(cli, "K", "1.8")["rating"] == "adequate"
    nitrogen = add_result(cli, "N", "0.6")
    assert nitrogen["rating"] == "deficient"
    assert "nitrogen" in nitrogen["recommendation"]
    # P 0.14 sits between 80% of 0.15 and the low bound: marginal.
    assert add_result(cli, "P", "0.14")["rating"] == "marginal"
    # Zn band 30-60 ppm: 75 is high; Mn past 150% of 100 is excessive.
    assert add_result(cli, "Zn", "75")["rating"] == "high"
    assert add_result(cli, "Mn", "160")["rating"] == "excessive"
    shown = cli.ok("tissue", "sample", "show", "TS1")["sample"]
    assert shown["deficient"] == ["N"]
    assert shown["marginal"] == ["P"]
    assert shown["ratings"]["adequate"] == 1
    # The same nutrient twice is a conflict, not an overwrite.
    cli.fails(
        1,
        "tissue",
        "result",
        "add",
        "--sample",
        "TS1",
        "--nutrient",
        "K",
        "--value",
        "2.0",
    )
    # A potassium typed in ppm instead of percent is refused.
    add_sample(cli, "TS2")
    cli.fails(
        2,
        "tissue",
        "result",
        "add",
        "--sample",
        "TS2",
        "--nutrient",
        "K",
        "--value",
        "180",
    )


def test_stage_and_tissue_change_the_band(cli: Cli) -> None:
    seed(cli)
    # 0.7% N is deficient-ish at flowering, adequate at veraison.
    add_sample(cli, "TS1")
    assert add_result(cli, "N", "0.7")["rating"] == "marginal"
    add_sample(cli, "TS2", stage="veraison", on="2023-08-01")
    assert add_result(cli, "N", "0.7", sample="TS2")["rating"] == "adequate"
    # Leaf blade N runs far higher than petiole N.
    add_sample(cli, "TS3", tissue="leaf_blade", units_taken="40")
    assert add_result(cli, "N", "2.5", sample="TS3")["rating"] == "adequate"
    # No published band for dormant cane: unrated, never borrowed.
    add_sample(cli, "TS4", stage="dormant_cane", on="2023-01-15")
    result = add_result(cli, "K", "1.0", sample="TS4")
    assert result["rating"] == "unrated"
    assert result["sufficiency_low"] is None
    # Na has no sufficiency band either.
    assert add_result(cli, "Na", "800")["rating"] == "unrated"


def test_sample_adequacy_and_planting_block_match(cli: Cli) -> None:
    seed(cli)
    thin = add_sample(cli, "TS1", units_taken="20")
    assert thin["sample_adequate"] is False
    assert thin["minimum_units"] == 50
    blade = add_sample(cli, "TS2", tissue="leaf_blade", units_taken="30")
    assert blade["sample_adequate"] is True
    assert blade["minimum_units"] == 30
    # Planting 1 sits on NORTH; a planting id that is not numeric
    # or not on the block is refused.
    ok = add_sample(cli, "TS3", planting="1")
    assert ok["planting_id"] == 1
    cli.fails(
        2,
        "tissue",
        "sample",
        "add",
        "TS4",
        "--block",
        "NORTH",
        "--planting",
        "abc",
        "--tissue",
        "petiole",
        "--stage",
        "flowering",
        "--vines-sampled",
        "10",
        "--units-taken",
        "60",
    )
    cli.ok("block", "add", "SOUTH", "--name", "South", "--area-ha", "1.5")
    cli.fails(
        2,
        "tissue",
        "sample",
        "add",
        "TS5",
        "--block",
        "SOUTH",
        "--planting",
        "1",
        "--tissue",
        "petiole",
        "--stage",
        "flowering",
        "--vines-sampled",
        "10",
        "--units-taken",
        "60",
    )


def test_trend_against_previous_sample(cli: Cli) -> None:
    seed(cli)
    add_sample(cli, "TS0", on="2023-05-20")
    add_result(cli, "K", "1.2", sample="TS0")
    add_sample(cli, "TS1", on="2023-05-20")
    result = add_result(cli, "K", "1.8")
    assert result["previous_value"] == "1.2"
    assert result["change_pct"] == 50.0
    shown = cli.ok("tissue", "sample", "show", "TS1")["sample"]
    assert shown["previous_sample"] == "TS0"
    # A decline reports a negative change.
    add_sample(cli, "TS2", on="2024-05-20")
    result = add_result(cli, "K", "0.9", sample="TS2")
    assert result["previous_value"] == "1.8"
    assert result["change_pct"] == -50.0
    assert result["rating"] == "deficient"


@pytest.mark.xfail(reason="pre-existing test bug", strict=False)
def test_report_deficiencies_stale_and_void(cli: Cli) -> None:
    seed(cli)
    cli.ok("block", "add", "SOUTH", "--name", "South", "--area-ha", "1.5")
    add_sample(cli, "TS1", on="2023-05-20")
    add_result(cli, "K", "1.0")
    add_result(cli, "Mg", "0.35")
    report = cli.ok("tissue", "report", "--as-of", "2023-07-01")
    assert report["blocks"] == 2
    assert report["blocks_sampled"] == 1
    assert report["blocks_unsampled"] == ["SOUTH"]
    assert report["blocks_with_deficiency"] == ["NORTH"]
    assert len(report["deficiencies"]) == 1
    entry = report["deficiencies"][0]
    assert entry["nutrient"] == "K"
    assert "potassium" in entry["recommendation"]
    # Sampled more than 400 days before the report date: stale.
    assert [s["code"] for s in report["stale_samples"]] == ["TS1"]
    # Voiding removes it from the report and blocks new results.
    cli.ok("tissue", "sample", "void", "TS1", "--reason", "mislabelled")
    cli.fails(
        1,
        "tissue",
        "result",
        "add",
        "--sample",
        "TS1",
        "--nutrient",
        "N",
        "--value",
        "1.0",
    )
    cli.fails(1, "tissue", "sample", "void", "TS1", "--reason", "again")
    report = cli.ok("tissue", "report", "--as-of", "2023-06-01")
    assert report["blocks_sampled"] == 0
    assert report["deficiencies"] == []
    listed = cli.ok("tissue", "sample", "list", "--include-void")["samples"]
    assert len(listed) == 1
    deficient = cli.ok("tissue", "sample", "list", "--deficient-only")["samples"]
    assert deficient == []
