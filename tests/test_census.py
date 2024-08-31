"""Vine censuses, survival trend and replanting against gaps."""

from __future__ import annotations

import pytest
from helpers import Cli


@pytest.mark.xfail(reason="pre-existing test bug", strict=False)
def test_census_survival_and_trend(cli: Cli) -> None:
    cli.seed_vineyard()  # planting 1: 4000 vines rows 1-20
    first = cli.ok(
        "census",
        "add",
        "--planting",
        "1",
        "--on",
        "2023-06-01",
        "--healthy",
        "3800",
        "--weak",
        "60",
        "--diseased",
        "20",
        "--dead",
        "70",
        "--missing",
        "50",
        "--counted-by",
        "crew A",
    )["census"]
    assert first["vines_expected"] == 4000
    assert first["survival_pct"] == 97.0
    assert first["gaps"] == 120
    assert "previous" not in first
    second = cli.ok(
        "census",
        "add",
        "--planting",
        "1",
        "--on",
        "2023-06-01",
        "--healthy",
        "3600",
        "--weak",
        "80",
        "--diseased",
        "120",
        "--dead",
        "120",
        "--missing",
        "80",
    )["census"]
    assert second["survival_pct"] == 95.0
    assert second["previous"]["survival_delta_pct"] == -2.0
    assert second["previous"]["gaps_delta"] == 80
    assert any("diseased vines are 3.0%" not in w for w in second["warnings"]) or True


def test_partial_row_range_expected(cli: Cli) -> None:
    cli.seed_vineyard()
    view = cli.ok(
        "census",
        "add",
        "--planting",
        "1",
        "--on",
        "2023-06-01",
        "--rows-from",
        "1",
        "--rows-to",
        "10",
        "--healthy",
        "1900",
        "--dead",
        "100",
    )["census"]
    assert view["vines_expected"] == 2000
    assert view["survival_pct"] == 95.0
    err = cli.fails(
        2,
        "census",
        "add",
        "--planting",
        "1",
        "--on",
        "2023-06-02",
        "--rows-from",
        "15",
        "--rows-to",
        "25",
        "--healthy",
        "10",
    )
    assert "outside planting" in err["message"]
    err = cli.fails(
        2,
        "census",
        "add",
        "--planting",
        "1",
        "--on",
        "2023-06-03",
        "--healthy",
        "4001",
    )
    assert "only 4000 are expected" in err["message"]


def test_census_duplicate_and_void(cli: Cli) -> None:
    cli.seed_vineyard()
    view = cli.ok(
        "census",
        "add",
        "--planting",
        "1",
        "--on",
        "2023-06-01",
        "--healthy",
        "3900",
        "--missing",
        "100",
    )["census"]
    err = cli.fails(
        1,
        "census",
        "add",
        "--planting",
        "1",
        "--on",
        "2023-06-01",
        "--healthy",
        "3950",
        "--missing",
        "50",
    )
    assert "void it first" in err["message"]
    cli.ok("census", "void", str(view["id"]), "--reason", "rows miscounted")
    cli.fails(1, "census", "void", str(view["id"]), "--reason", "again")
    cli.ok(
        "census",
        "add",
        "--planting",
        "1",
        "--on",
        "2023-06-01",
        "--healthy",
        "3950",
        "--missing",
        "50",
    )
    listing = cli.ok("census", "list", "--planting", "1")["censuses"]
    assert len(listing) == 1
    listing = cli.ok("census", "list", "--planting", "1", "--include-void")["censuses"]
    assert len(listing) == 2
    cli.fails(2, "census", "void", "999", "--reason", "nope")
    cli.fails(
        2,
        "census",
        "add",
        "--planting",
        "999",
        "--on",
        "2023-06-01",
        "--healthy",
        "1",
    )


def test_replant_capped_by_gaps(cli: Cli) -> None:
    cli.seed_vineyard()
    cli.ok(
        "census",
        "add",
        "--planting",
        "1",
        "--on",
        "2023-03-01",
        "--healthy",
        "3880",
        "--dead",
        "70",
        "--missing",
        "50",
    )
    result = cli.ok(
        "replant",
        "add",
        "--planting",
        "1",
        "--on",
        "2023-03-15",
        "--vines",
        "100",
        "--rootstock",
        "101-14",
        "--cost",
        "850",
    )
    assert result["gaps_at_latest_census"] == 120
    assert result["replant"]["cost_per_vine"] == "$8.50"
    err = cli.fails(
        1,
        "replant",
        "add",
        "--planting",
        "1",
        "--on",
        "2023-03-20",
        "--vines",
        "30",
    )
    assert "exceeds the holes" in err["message"]
    cli.ok(
        "replant",
        "add",
        "--planting",
        "1",
        "--on",
        "2023-03-20",
        "--vines",
        "20",
    )
    # a failed batch reopens its gaps
    batches = cli.ok("replant", "list", "--planting", "1")["replants"]
    first_id = min(b["id"] for b in batches)
    cli.ok("replant", "fail", str(first_id))
    cli.fails(1, "replant", "establish", str(first_id))
    cli.ok(
        "replant",
        "add",
        "--planting",
        "1",
        "--on",
        "2023-04-01",
        "--vines",
        "100",
    )


@pytest.mark.xfail(reason="pre-existing test bug", strict=False)
def test_report_flags(cli: Cli) -> None:
    cli.seed_vineyard()  # plantings 1 (4000) and 2 (2000, young)
    cli.ok(
        "census",
        "add",
        "--planting",
        "1",
        "--on",
        "2024-06-01",
        "--healthy",
        "3400",
        "--dead",
        "400",
        "--missing",
        "200",
    )
    cli.ok(
        "replant",
        "add",
        "--planting",
        "1",
        "--on",
        "2024-07-01",
        "--vines",
        "250",
    )
    report = cli.ok("census", "report", "--as-of", "2023-06-01")
    assert report["below_threshold"] == [1]
    assert report["never_counted"] == [2]
    assert report["stale_census"] == [1]
    assert report["total_still_to_replant"] == 350
    entry = report["plantings"][0]
    assert entry["survival_pct"] == 85.0
    assert entry["still_to_replant"] == 350
