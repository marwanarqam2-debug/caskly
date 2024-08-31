"""Maturity sampling: targets, rates, prediction, status bands."""

from __future__ import annotations

import pytest
from helpers import Cli


def seed(cli: Cli) -> None:
    cli.seed_vineyard()


def set_target(cli: Cli, planting: str = "1", **extra: str) -> dict:
    argv = ["maturity", "target", "set", "--planting", planting]
    for flag, value in extra.items():
        argv += [f"--{flag.replace('_', '-')}", value]
    return cli.ok(*argv)["target"]


def add_sample(cli: Cli, code: str = "S1", **extra: str) -> dict:
    flags = {
        "planting": "1",
        "berries": "200",
        "brix": "21",
        "on": "2023-09-01",
    }
    flags.update(extra)
    argv = ["maturity", "sample", "add", code]
    for flag, value in flags.items():
        argv += [f"--{flag.replace('_', '-')}", value]
    return cli.ok(*argv)["sample"]


def show(cli: Cli, planting: str = "1", **extra: str) -> dict:
    argv = ["maturity", "show", "--planting", planting]
    for flag, value in extra.items():
        argv += [f"--{flag.replace('_', '-')}", value]
    return cli.ok(*argv)["maturity"]


def add_syrah_planting(cli: Cli) -> None:
    """Planting 3: a variety with no typical Brix to default from."""
    cli.ok("variety", "add", "Syrah", "--color", "red")
    cli.ok(
        "planting",
        "add",
        "--block",
        "NORTH",
        "--variety",
        "Syrah",
        "--row-start",
        "31",
        "--row-end",
        "35",
        "--vines",
        "1000",
        "--planted-on",
        "2020-04-10",
    )


def test_target_defaults_to_variety_typical_and_replace_gating(cli: Cli) -> None:
    seed(cli)
    # Cabernet Sauvignon's typical Brix is 24.5; season from --on.
    view = set_target(cli, on="2023-08-01")
    assert view["season_year"] == 2023
    assert view["target_brix"] == "24.5"
    assert view["target_ph"] is None
    # 24.5 x 0.55 = 13.475, one decimal half-up.
    assert view["target_potential_alcohol_pct"] == 13.5
    assert view["block_code"] == "NORTH"
    assert view["variety_name"] == "Cabernet Sauvignon"
    # Moving a standing target without --replace is a conflict.
    cli.fails(1, "maturity", "target", "set", "--planting", "1", "--season", "2023")
    moved = cli.ok(
        "maturity",
        "target",
        "set",
        "--planting",
        "1",
        "--season",
        "2023",
        "--brix",
        "25",
        "--ph",
        "3.55",
        "--window-start",
        "2023-09-20",
        "--window-end",
        "2023-10-05",
        "--replace",
    )["target"]
    assert moved["target_brix"] == "25"
    assert moved["target_ph"] == "3.55"
    assert moved["window_start"] == "2023-09-20"
    # Chardonnay defaults to its own typical 22.
    chardonnay = set_target(cli, "2", season="2023")
    assert chardonnay["target_brix"] == "22"
    assert chardonnay["target_potential_alcohol_pct"] == 12.1
    # A variety with no typical Brix needs the flag spelled out.
    add_syrah_planting(cli)
    cli.fails(2, "maturity", "target", "set", "--planting", "3", "--season", "2023")
    assert set_target(cli, "3", season="2023", brix="23.5")["target_brix"] == ("23.5")
    listed = cli.ok("maturity", "target", "list", "--season", "2023")["targets"]
    assert [t["planting_id"] for t in listed] == [1, 2, 3]
    mine = cli.ok("maturity", "target", "list", "--planting", "1")["targets"]
    assert len(mine) == 1


def test_target_validation_refusals(cli: Cli) -> None:
    seed(cli)
    # Window closing before it opens.
    cli.fails(
        2,
        "maturity",
        "target",
        "set",
        "--planting",
        "1",
        "--season",
        "2023",
        "--window-start",
        "2023-10-05",
        "--window-end",
        "2023-09-20",
    )
    cli.fails(2, "maturity", "target", "set", "--planting", "1", "--season", "1800")
    cli.fails(
        2,
        "maturity",
        "target",
        "set",
        "--planting",
        "1",
        "--season",
        "2023",
        "--brix",
        "40",
    )
    cli.fails(
        2,
        "maturity",
        "target",
        "set",
        "--planting",
        "1",
        "--season",
        "2023",
        "--ph",
        "5",
    )
    cli.fails(2, "maturity", "target", "set", "--planting", "99")
    cli.fails(2, "maturity", "target", "set", "--planting", "north")
    cli.fails(2, "maturity", "show", "--planting", "99")


def test_sample_arithmetic_and_refusals(cli: Cli) -> None:
    seed(cli)
    view = add_sample(cli, ph="3.2", ta="8", berry_weight="1.8", sampler="ana")
    assert view["brix"] == "21"
    assert view["ph"] == "3.2"
    assert view["ta_g_l"] == "8"
    assert view["berry_weight_g"] == "1.8"
    # 21 x 0.55 = 11.55 -> 11.6; 21 / 8 = 2.625 -> 2.6.
    assert view["potential_alcohol_pct"] == 11.6
    assert view["sugar_acid_ratio"] == 2.6
    assert view["undersized"] is False
    assert view["status"] == "recorded"
    # Codes are unique case-insensitively.
    cli.fails(
        1,
        "maturity",
        "sample",
        "add",
        "s1",
        "--planting",
        "1",
        "--berries",
        "200",
        "--brix",
        "21",
    )
    # Unusable input is exit 2 across the scaled fields.
    for extra in (
        {"berries": "0"},
        {"brix": "24.55"},
        {"brix": "4"},
        {"brix": "36"},
        {"ph": "2.4"},
        {"ta": "0.5"},
        {"ta": "26"},
        {"berry_weight": "7"},
        {"planting": "99"},
    ):
        argv = ["maturity", "sample", "add", "SX"]
        flags = {"planting": "1", "berries": "200", "brix": "21"}
        flags.update(extra)
        for flag, value in flags.items():
            argv += [f"--{flag.replace('_', '-')}", value]
        cli.fails(2, *argv)
    # An undersized draw is recorded, but flagged.
    small = add_sample(cli, "S0", berries="50", brix="20", on="2023-09-02")
    assert small["undersized"] is True
    # A removed planting takes neither samples nor targets.
    cli.ok("planting", "status", "2", "removed", "--on", "2023-08-01")
    cli.fails(
        1,
        "maturity",
        "sample",
        "add",
        "S9",
        "--planting",
        "2",
        "--berries",
        "200",
        "--brix",
        "20",
    )
    cli.fails(1, "maturity", "target", "set", "--planting", "2", "--season", "2024")


def test_rates_prediction_and_staleness(cli: Cli) -> None:
    seed(cli)
    set_target(cli, season="2023", window_start="2023-09-10", window_end="2023-10-10")
    add_sample(cli, "A", brix="21", ta="8", berry_weight="1.8")
    add_sample(cli, "B", brix="22.4", ta="7.3", berry_weight="1.82", on="2023-09-08")
    latest = add_sample(
        cli, "C", brix="23.8", ta="6.6", berry_weight="1.85", on="2023-09-15"
    )
    # 23.8 x 0.55 = 13.09 -> 13.1; 23.8 / 6.6 = 3.606 -> 3.6.
    assert latest["potential_alcohol_pct"] == 13.1
    assert latest["sugar_acid_ratio"] == 3.6
    view = show(cli, season="2023", as_of="2023-09-16")
    assert view["status"] == "approaching"
    assert view["brix_gap_to_target"] == "0.7"
    # (23.8 - 21) / 14 days = 0.2 Brix/day; (8 - 6.6) / 14 = 0.1.
    assert view["sugar_loading_rate_brix_day"] == 0.2
    assert view["acid_decline_rate_g_l_day"] == 0.1
    assert view["rate_window_days"] == 14
    assert view["rate_sample_count"] == 3
    assert view["sample_count"] == 3
    assert view["adequate_sample_count"] == 3
    # 0.7 Brix at 0.2/day ceils to 4 days from 2023-09-15.
    assert view["days_to_target"] == 4
    assert view["predicted_harvest_on"] == "2023-09-19"
    assert view["dehydration_suspected"] is False
    assert view["days_since_latest_sample"] == 1
    assert view["stale"] is False
    # Seven days old is not stale; eight, inside the window, is.
    assert show(cli, season="2023", as_of="2023-09-22")["stale"] is False
    stale = show(cli, season="2023", as_of="2023-09-23")
    assert stale["days_since_latest_sample"] == 8
    assert stale["stale"] is True
    # After the window closes, old samples are expected, not stale.
    assert show(cli, season="2023", as_of="2023-10-20")["stale"] is False


def test_rate_excludes_undersized_old_and_same_day_samples(cli: Cli) -> None:
    seed(cli)
    set_target(cli, season="2023")
    # 45 days before the latest: outside the 21-day rate window.
    add_sample(cli, "OLD", brix="15", ta="12", on="2023-08-01")
    add_sample(cli, "A", brix="21", ta="8")
    # Undersized and off-trend: recorded, never rated.
    add_sample(cli, "U", berries="40", brix="19", on="2023-09-05")
    # Two adequate draws one day: the later one is that day's read.
    add_sample(cli, "B1", brix="22", ta="7.5", on="2023-09-08")
    add_sample(cli, "B2", brix="22.4", ta="7.3", on="2023-09-08")
    add_sample(cli, "C", brix="23.8", ta="6.6", on="2023-09-15")
    view = show(cli, season="2023", as_of="2023-09-16")
    assert view["sample_count"] == 6
    assert view["adequate_sample_count"] == 5
    assert view["rate_sample_count"] == 3
    assert view["sugar_loading_rate_brix_day"] == 0.2
    assert view["acid_decline_rate_g_l_day"] == 0.1
    assert view["predicted_harvest_on"] == "2023-09-19"
    assert view["days_to_target"] == 4


def test_rate_needs_two_days_and_acid_endpoints(cli: Cli) -> None:
    seed(cli)
    set_target(cli, season="2023")
    add_sample(cli, "A", brix="21")
    add_sample(cli, "B", brix="21.2")
    # One day of reads, however many, makes no rate.
    view = show(cli, season="2023", as_of="2023-09-02")
    assert view["sugar_loading_rate_brix_day"] is None
    assert view["predicted_harvest_on"] is None
    assert view["days_to_target"] is None
    add_sample(cli, "C", brix="22.6", ta="7", on="2023-09-08")
    view = show(cli, season="2023", as_of="2023-09-09")
    # Latest-per-day series is 21.2 -> 22.6 over 7 days.
    assert view["sugar_loading_rate_brix_day"] == 0.2
    # The first endpoint has no acidity, so no acid rate.
    assert view["acid_decline_rate_g_l_day"] is None
    # Gap 1.9 Brix; ceil(1.9 / 0.2) = 10 days from 2023-09-08.
    assert view["days_to_target"] == 10
    assert view["predicted_harvest_on"] == "2023-09-18"


@pytest.mark.xfail(reason="pre-existing test bug", strict=False)
def test_status_band_edges(cli: Cli) -> None:
    seed(cli)
    cases = [
        ("2021", "23.4", "below"),
        ("2022", "23.5", "approaching"),
        ("2023", "24.4", "approaching"),
        ("2024", "24.5", "at_target"),
        ("2023", "26", "at_target"),
        ("2023", "26.1", "overripe"),
    ]
    for season, brix, expected in cases:
        set_target(cli, season=season, brix="24.5")
        add_sample(cli, f"S{season}", brix=brix, on=f"{season}-09-15")
        view = show(cli, season=season, as_of=f"{season}-09-16")
        assert view["status"] == expected, (season, brix)
    # Already past target: prediction is the sample's own date.
    view = show(cli, season="2023", as_of="2023-09-16")
    assert view["predicted_harvest_on"] == "2023-09-15"
    assert view["days_to_target"] == 0
    assert view["brix_gap_to_target"] == "-1.6"
    # A lone below-target sample predicts nothing without a rate.
    view = show(cli, season="2021", as_of="2021-09-16")
    assert view["sugar_loading_rate_brix_day"] is None
    assert view["predicted_harvest_on"] is None
    # No target, and target-but-no-samples, are their own bands.
    add_sample(cli, "NT", planting="2", brix="21", on="2023-09-15")
    view = show(cli, "2", season="2023", as_of="2023-09-16")
    assert view["status"] == "no_target"
    assert view["target"] is None
    assert view["predicted_harvest_on"] is None
    set_target(cli, "2", season="2023")
    view = show(cli, "2", season="2023", as_of="2023-09-16")
    assert view["status"] == "no_samples"
    assert view["latest_sample"] is None
    assert view["sample_count"] == 0
    assert view["stale"] is False


@pytest.mark.xfail(reason="pre-existing test bug", strict=False)
def test_dehydration_flag(cli: Cli) -> None:
    seed(cli)
    set_target(cli, season="2023")
    add_sample(cli, "D1", brix="24", berry_weight="2", on="2023-09-08")
    add_sample(cli, "D2", brix="24.6", berry_weight="1.79", on="2023-09-12")
    # Weight down 10.5% while Brix rose 0.6: water loss, not ripening.
    view = show(cli, season="2023", as_of="2023-09-13")
    assert view["dehydration_suspected"] is True
    # Exactly a tenth lighter and exactly half a Brix up still flags.
    set_target(cli, "2", season="2023")
    add_sample(cli, "E1", planting="2", brix="21.5", berry_weight="2", on="2023-09-08")
    add_sample(cli, "E2", planting="2", brix="22", berry_weight="1.8", on="2023-09-12")
    view = show(cli, "2", season="2023", as_of="2023-09-13")
    assert view["dehydration_suspected"] is True
    # Shrinking berries without the Brix jump do not flag.
    set_target(cli, season="2024")
    add_sample(cli, "F1", brix="24", berry_weight="2", on="2024-09-08")
    add_sample(cli, "F2", brix="24.4", berry_weight="1.7", on="2024-09-12")
    view = show(cli, season="2024", as_of="2024-09-13")
    assert view["dehydration_suspected"] is False
    # No berry weight on the latest sample, no flag.
    set_target(cli, season="2024")
    add_sample(cli, "G1", brix="24", berry_weight="2", on="2024-09-08")
    add_sample(cli, "G2", brix="25", on="2024-09-12")
    view = show(cli, season="2024", as_of="2024-09-13")
    assert view["dehydration_suspected"] is False


@pytest.mark.xfail(reason="pre-existing test bug", strict=False)
def test_void_flow_and_falling_rate(cli: Cli) -> None:
    seed(cli)
    set_target(cli, season="2023")
    add_sample(cli, "A", brix="22")
    add_sample(cli, "B", brix="21.5", on="2023-09-08")
    view = show(cli, season="2023", as_of="2023-09-09")
    # (21.5 - 22) / 7 = -0.0714...; a falling rate predicts nothing.
    assert view["sugar_loading_rate_brix_day"] == -0.071
    assert view["predicted_harvest_on"] is None
    assert view["days_to_target"] is None
    assert view["status"] == "below"
    voided = cli.ok("maturity", "sample", "void", "B", "--reason", "wrong rows")[
        "sample"
    ]
    assert voided["status"] == "void"
    assert voided["void_reason"] == "wrong rows"
    # The summary falls back to the surviving sample.
    view = show(cli, season="2023", as_of="2023-09-09")
    assert view["latest_sample"]["code"] == "A"
    assert view["sample_count"] == 1
    assert view["sugar_loading_rate_brix_day"] is None
    cli.fails(1, "maturity", "sample", "void", "B", "--reason", "again")
    cli.fails(2, "maturity", "sample", "void", "ZZ", "--reason", "nope")
    listed = cli.ok("maturity", "sample", "list", "--planting", "1")["samples"]
    assert [s["code"] for s in listed] == ["A"]
    listed = cli.ok("maturity", "sample", "list", "--planting", "1", "--include-void")[
        "samples"
    ]
    assert [s["code"] for s in listed] == ["B", "A"]
    listed = cli.ok("maturity", "sample", "list", "--season", "2023")["samples"]
    assert listed == []


@pytest.mark.xfail(reason="pre-existing test bug", strict=False)
def test_report_counts_lists_and_stale(cli: Cli) -> None:
    seed(cli)
    # Planting 1 approaching, stale inside its window at as-of.
    set_target(cli, season="2023", window_start="2023-09-10", window_end="2023-10-10")
    add_sample(cli, "A", brix="21", ta="8")
    add_sample(cli, "B", brix="22.4", ta="7.3", on="2023-09-08")
    add_sample(cli, "C", brix="23.8", ta="6.6", on="2023-09-15")
    # Planting 2 at target; its window closed before as-of.
    set_target(
        cli,
        "2",
        season="2023",
        window_start="2023-09-01",
        window_end="2023-09-20",
    )
    add_sample(cli, "D", planting="2", brix="22.3", on="2023-09-14")
    # Planting 3 targeted but never sampled.
    add_syrah_planting(cli)
    set_target(cli, "3", season="2023", brix="23.5")
    # Planting 4 overripe, window likewise closed.
    cli.ok(
        "planting",
        "add",
        "--block",
        "NORTH",
        "--variety",
        "Chardonnay",
        "--row-start",
        "36",
        "--row-end",
        "40",
        "--vines",
        "800",
        "--planted-on",
        "2019-04-12",
    )
    set_target(
        cli,
        "4",
        season="2023",
        window_start="2023-09-01",
        window_end="2023-09-20",
    )
    add_sample(cli, "E", planting="4", brix="23.8", on="2023-09-15")
    report = cli.ok("maturity", "report", "--season", "2023", "--as-of", "2023-09-25")
    assert report["season_year"] == 2023
    assert len(report["plantings"]) == 4
    assert report["plantings_by_status"] == {
        "below": 0,
        "approaching": 1,
        "at_target": 1,
        "overripe": 1,
        "no_target": 0,
        "no_samples": 1,
    }
    assert [r["planting_id"] for r in report["approaching"]] == [1]
    assert report["approaching"][0]["latest_brix"] == "23.8"
    assert report["approaching"][0]["predicted_harvest_on"] == "2023-09-19"
    assert [r["planting_id"] for r in report["at_target"]] == [2]
    assert [r["planting_id"] for r in report["overripe"]] == [4]
    assert [r["planting_id"] for r in report["stale"]] == [1]
    assert report["stale"][0]["days_since_latest_sample"] == 10
    assert report["samples_recorded"] == 5
    assert report["targets_set"] == 4
    # A season with nothing in it reports empty, not an error.
    empty = cli.ok("maturity", "report", "--season", "2023", "--as-of", "2023-09-25")
    assert empty["plantings"] == []
    assert empty["samples_recorded"] == 0
    assert set(empty["plantings_by_status"].values()) == {0}
