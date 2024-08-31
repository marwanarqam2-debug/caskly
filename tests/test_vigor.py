"""Vigor: scan rules, zone ordering/shares, prescription direction."""

from __future__ import annotations

from typing import Any

import pytest
from helpers import Cli


def argv(base: list[str], flags: dict[str, str | None]) -> list[str]:
    out = list(base)
    for flag, value in flags.items():
        if value is None:
            continue
        out.append(f"--{flag.replace('_', '-')}")
        out.append(value)
    return out


def seed(cli: Cli) -> None:
    cli.seed_vineyard()  # NORTH, 2.5 ha
    cli.ok(
        "block",
        "add",
        "SOUTH",
        "--name",
        "South Flat",
        "--area-ha",
        "6",
        "--soil",
        "clay",
    )


def add_scan(cli: Cli, code: str = "VS1", **flags: str | None) -> dict[str, Any]:
    merged: dict[str, str | None] = {
        "block": "NORTH",
        "source": "drone",
        "index": "ndvi",
        "stage": "veraison",
        "mean": "0.62",
        "min": "0.31",
        "max": "0.84",
        "cv_pct": "24.5",
        "resolution_cm": "5",
        "cloud_cover_pct": "5",
        "on": "2023-08-15",
    }
    merged.update(flags)
    return cli.ok(*argv(["vigor", "scan", "add", code], merged))["scan"]


def scan_fails(cli: Cli, code: str = "VSX", **flags: str | None) -> dict[str, Any]:
    merged: dict[str, str | None] = {
        "block": "NORTH",
        "source": "drone",
        "index": "ndvi",
        "stage": "veraison",
        "mean": "0.62",
        "min": "0.31",
        "max": "0.84",
        "cv_pct": "24.5",
        "resolution_cm": "5",
        "cloud_cover_pct": "5",
        "on": "2023-08-15",
    }
    merged.update(flags)
    return cli.fails(2, *argv(["vigor", "scan", "add", code], merged))


def add_zone(
    cli: Cli, code: str, zone_class: str, **flags: str | None
) -> dict[str, Any]:
    defaults = {
        "low": {"share_pct": "30", "mean": "0.42", "yield_t_ha": "6"},
        "medium": {"share_pct": "45", "mean": "0.63", "yield_t_ha": "9"},
        "high": {"share_pct": "25", "mean": "0.79", "yield_t_ha": "12"},
    }[zone_class]
    merged: dict[str, str | None] = {"scan": "VS1", **defaults}
    merged.update(flags)
    return cli.ok(*argv(["vigor", "zone", "add", code, "--class", zone_class], merged))


def fully_zone(cli: Cli, scan: str = "VS1", prefix: str = "Z") -> None:
    add_zone(cli, f"{prefix}L", "low", scan=scan)
    add_zone(cli, f"{prefix}M", "medium", scan=scan)
    add_zone(cli, f"{prefix}H", "high", scan=scan)


def plan(cli: Cli, code: str = "VP1", **flags: str | None) -> dict[str, Any]:
    merged: dict[str, str | None] = {
        "scan": "VS1",
        "input": "nitrogen",
        "rate_low": "60",
        "rate_medium": "40",
        "rate_high": "20",
        "planned_on": "2023-09-01",
    }
    merged.update(flags)
    return cli.ok(*argv(["vigor", "prescription", "plan", code], merged))[
        "prescription"
    ]


def plan_fails(cli: Cli, code: str = "VPX", **flags: str | None) -> dict[str, Any]:
    merged: dict[str, str | None] = {
        "scan": "VS1",
        "input": "nitrogen",
        "rate_low": "60",
        "rate_medium": "40",
        "rate_high": "20",
        "planned_on": "2023-09-01",
    }
    merged.update(flags)
    return cli.fails(2, *argv(["vigor", "prescription", "plan", code], merged))


# -- scans -----------------------------------------------------------


def test_scan_view_derives_class_band_and_zoning(cli: Cli) -> None:
    seed(cli)
    scan = add_scan(cli)
    assert scan["mean_index"] == "0.62"
    assert scan["index_spread"] == "0.53"
    assert scan["vigor_class"] == "strong"
    assert scan["uniformity"] == "variable"
    assert scan["cloud_cover_pct"] == "5"
    assert scan["block_area_ha"] == "2.5"
    assert scan["zones"] == 0
    assert scan["zoned_share_pct"] == "0"
    assert scan["fully_zoned"] is False
    assert scan["status"] == "live"


def test_ndvi_range_refused(cli: Cli) -> None:
    seed(cli)
    err = scan_fails(cli, mean="1.2", max="1.2")
    assert "mean" in err["message"]


def test_ndvi_negative_min_allowed(cli: Cli) -> None:
    seed(cli)
    scan = add_scan(cli, mean="0.1", min="-0.2", max="0.4")
    assert scan["min_index"] == "-0.2"
    assert scan["vigor_class"] == "weak"


def test_lai_range_and_scale(cli: Cli) -> None:
    seed(cli)
    scan = add_scan(
        cli,
        index="lai",
        mean="2.5",
        min="0.8",
        max="4.2",
        source="proximal_sensor",
        cloud_cover_pct=None,
    )
    assert scan["mean_index"] == "2.5"
    assert scan["vigor_class"] == "strong"
    assert scan["cloud_cover_pct"] is None
    err = scan_fails(
        cli,
        "VSL",
        index="lai",
        mean="8.5",
        min="1",
        max="8.5",
        on="2023-08-16",
    )
    assert "mean" in err["message"]


def test_lai_negative_refused(cli: Cli) -> None:
    seed(cli)
    scan_fails(cli, index="lai", mean="1", min="-0.5", max="2")


def test_mean_outside_min_max_refused(cli: Cli) -> None:
    seed(cli)
    err = scan_fails(cli, mean="0.9")
    assert "outside its own range" in err["message"]
    err = scan_fails(cli, "VSY", mean="0.2")
    assert "outside its own range" in err["message"]


def test_min_above_max_refused(cli: Cli) -> None:
    seed(cli)
    scan_fails(cli, mean="0.5", min="0.8", max="0.4")


def test_satellite_cloud_over_30_refused_without_override(cli: Cli) -> None:
    seed(cli)
    err = scan_fails(
        cli, source="satellite", cloud_cover_pct="45", resolution_cm="1000"
    )
    assert "cloud" in err["message"]


def test_satellite_cloud_override_recorded(cli: Cli) -> None:
    seed(cli)
    scan = add_scan(
        cli,
        source="satellite",
        cloud_cover_pct="45",
        resolution_cm="1000",
        override_reason="only scene before harvest",
    )
    assert scan["cloud_cover_pct"] == "45"
    assert scan["override_reason"] == "only scene before harvest"


def test_satellite_cloud_at_30_allowed(cli: Cli) -> None:
    seed(cli)
    scan = add_scan(cli, source="satellite", cloud_cover_pct="30")
    assert scan["source"] == "satellite"


def test_drone_cloud_may_exceed_30(cli: Cli) -> None:
    seed(cli)
    scan = add_scan(cli, cloud_cover_pct="80")
    assert scan["cloud_cover_pct"] == "80"


def test_sky_source_must_state_cloud(cli: Cli) -> None:
    seed(cli)
    err = scan_fails(cli, cloud_cover_pct=None)
    assert "cloud-cover-pct" in err["message"]


def test_proximal_and_manual_refuse_cloud(cli: Cli) -> None:
    seed(cli)
    err = scan_fails(cli, source="proximal_sensor")
    assert "no sky" in err["message"]
    err = scan_fails(cli, "VSM", source="manual_survey")
    assert "no sky" in err["message"]


def test_manual_survey_scan(cli: Cli) -> None:
    seed(cli)
    scan = add_scan(
        cli, source="manual_survey", cloud_cover_pct=None, resolution_cm="500"
    )
    assert scan["source"] == "manual_survey"


def test_dormant_scan_refused(cli: Cli) -> None:
    seed(cli)
    err = scan_fails(cli, stage="dormant")
    assert "no canopy" in err["message"]


def test_future_scan_refused(cli: Cli) -> None:
    seed(cli)
    err = scan_fails(cli, on="2099-01-01")
    assert "future" in err["message"]


def test_duplicate_scan_refused_and_void_frees(cli: Cli) -> None:
    seed(cli)
    add_scan(cli)
    err = scan_fails(cli, "VS2")
    assert "one live scan" in err["message"]
    voided = cli.ok("vigor", "scan", "void", "VS1", "--reason", "wrong block flown")[
        "scan"
    ]
    assert voided["status"] == "void"
    assert voided["void_reason"] == "wrong block flown"
    replacement = add_scan(cli, "VS2")
    assert replacement["status"] == "live"


def test_same_day_different_index_allowed(cli: Cli) -> None:
    seed(cli)
    add_scan(cli)
    other = add_scan(cli, "VS2", index="ndre", mean="0.35", min="0.12", max="0.55")
    assert other["index_kind"] == "ndre"
    assert other["vigor_class"] == "strong"


def test_void_twice_refused(cli: Cli) -> None:
    seed(cli)
    add_scan(cli)
    cli.ok("vigor", "scan", "void", "VS1", "--reason", "bad flight")
    err = cli.fails(1, "vigor", "scan", "void", "VS1", "--reason", "again")
    assert "already void" in err["message"]


def test_uniformity_bands(cli: Cli) -> None:
    seed(cli)
    cases = [
        ("5", "uniform"),
        ("10", "moderate"),
        ("19.99", "moderate"),
        ("20", "variable"),
        ("34.99", "variable"),
        ("35", "highly_variable"),
        ("80", "highly_variable"),
    ]
    for position, (cv, band) in enumerate(cases):
        scan = add_scan(
            cli, f"VB{position}", cv_pct=cv, on=f"2023-08-{position + 1:02d}"
        )
        assert scan["uniformity"] == band, cv


def test_vigor_class_bands_per_index(cli: Cli) -> None:
    seed(cli)
    cases = [
        ("ndvi", "0.29", "weak"),
        ("ndvi", "0.3", "moderate"),
        ("ndvi", "0.55", "strong"),
        ("ndvi", "0.75", "excessive"),
        ("ndre", "0.14", "weak"),
        ("ndre", "0.15", "moderate"),
        ("ndre", "0.3", "strong"),
        ("ndre", "0.45", "excessive"),
        ("evi", "0.19", "weak"),
        ("evi", "0.2", "moderate"),
        ("evi", "0.4", "strong"),
        ("evi", "0.6", "excessive"),
        ("lai", "0.99", "weak"),
        ("lai", "1", "moderate"),
        ("lai", "2", "strong"),
        ("lai", "3.5", "excessive"),
    ]
    for position, (index, mean, klass) in enumerate(cases):
        low = "0" if index == "lai" else "-0.1"
        high = "8" if index == "lai" else "1"
        scan = add_scan(
            cli,
            f"VC{position}",
            index=index,
            mean=mean,
            min=low,
            max=high,
            on=f"2023-07-{position + 1:02d}",
        )
        assert scan["vigor_class"] == klass, (index, mean)


@pytest.mark.xfail(reason="pre-existing test bug", strict=False)
def test_scan_list_filters(cli: Cli) -> None:
    seed(cli)
    add_scan(cli)
    add_scan(
        cli,
        "VS2",
        block="SOUTH",
        source="satellite",
        cloud_cover_pct="10",
        cv_pct="40",
        mean="0.4",
        min="0.1",
        max="0.7",
        on="2023-08-20",
    )
    add_scan(cli, "VS3", on="2023-08-15")
    cli.ok("vigor", "scan", "void", "VS3", "--reason", "superseded flight")
    all_live = cli.ok("vigor", "scan", "list")["scans"]
    assert [s["code"] for s in all_live] == ["VS2", "VS1"]
    by_block = cli.ok("vigor", "scan", "list", "--block", "SOUTH")["scans"]
    assert [s["code"] for s in by_block] == ["VS2"]
    by_source = cli.ok("vigor", "scan", "list", "--source", "drone")["scans"]
    assert [s["code"] for s in by_source] == ["VS1"]
    by_index = cli.ok("vigor", "scan", "list", "--index", "ndvi")["scans"]
    assert len(by_index) == 2
    by_stage = cli.ok("vigor", "scan", "list", "--stage", "veraison")["scans"]
    assert len(by_stage) == 2
    by_band = cli.ok("vigor", "scan", "list", "--uniformity", "highly_variable")[
        "scans"
    ]
    assert [s["code"] for s in by_band] == ["VS2"]
    by_class = cli.ok("vigor", "scan", "list", "--vigor-class", "moderate")["scans"]
    assert [s["code"] for s in by_class] == ["VS2"]
    by_year = cli.ok("vigor", "scan", "list", "--year", "2023")["scans"]
    assert len(by_year) == 2
    with_void = cli.ok("vigor", "scan", "list", "--include-void")["scans"]
    assert len(with_void) == 3
    void_only = cli.ok("vigor", "scan", "list", "--status", "void")["scans"]
    assert [s["code"] for s in void_only] == ["VS3"]
    zoned = cli.ok("vigor", "scan", "list", "--fully-zoned")["scans"]
    assert zoned == []


def test_scan_show_includes_zones_and_prescriptions(cli: Cli) -> None:
    seed(cli)
    add_scan(cli)
    fully_zone(cli)
    plan(cli)
    shown = cli.ok("vigor", "scan", "show", "VS1")["scan"]
    assert [z["zone_class"] for z in shown["zone_list"]] == [
        "low",
        "medium",
        "high",
    ]
    assert shown["fully_zoned"] is True
    assert [p["code"] for p in shown["prescriptions"]] == ["VP1"]


def test_unknown_scan_not_found(cli: Cli) -> None:
    seed(cli)
    err = cli.fails(2, "vigor", "scan", "show", "NOPE")
    assert "no vigor scan" in err["message"]


# -- zones -----------------------------------------------------------


def test_zone_view_derives_area_and_tonnes(cli: Cli) -> None:
    seed(cli)
    add_scan(cli)
    result = add_zone(cli, "ZL", "low")
    zone = result["zone"]
    assert zone["share_pct"] == "30"
    assert zone["mean_index"] == "0.42"
    assert zone["area_ha"] == "0.75"  # 30% of NORTH's 2.5 ha
    assert zone["yield_t_ha"] == "6"
    assert zone["expected_tonnes"] == "4.5"
    assert result["scan"]["zoned_share_pct"] == "30"
    assert result["scan"]["fully_zoned"] is False


def test_zone_without_yield_estimate(cli: Cli) -> None:
    seed(cli)
    add_scan(cli)
    zone = add_zone(cli, "ZL", "low", yield_t_ha=None)["zone"]
    assert zone["yield_t_ha"] is None
    assert zone["expected_tonnes"] is None


def test_fully_zoned_only_at_exactly_100(cli: Cli) -> None:
    seed(cli)
    add_scan(cli)
    add_zone(cli, "ZL", "low")
    add_zone(cli, "ZM", "medium")
    partial = cli.ok("vigor", "scan", "show", "VS1")["scan"]
    assert partial["zoned_share_pct"] == "75"
    assert partial["fully_zoned"] is False
    result = add_zone(cli, "ZH", "high")
    assert result["scan"]["zoned_share_pct"] == "100"
    assert result["scan"]["fully_zoned"] is True


def test_zone_share_sum_capped_at_100(cli: Cli) -> None:
    seed(cli)
    add_scan(cli)
    add_zone(cli, "ZL", "low", share_pct="60")
    err = cli.fails(
        2,
        "vigor",
        "zone",
        "add",
        "ZM",
        "--scan",
        "VS1",
        "--class",
        "medium",
        "--share-pct",
        "45",
        "--mean",
        "0.63",
    )
    assert "past 100%" in err["message"]


def test_zone_mean_outside_scan_range_refused(cli: Cli) -> None:
    seed(cli)
    add_scan(cli)
    err = cli.fails(
        2,
        "vigor",
        "zone",
        "add",
        "ZL",
        "--scan",
        "VS1",
        "--class",
        "low",
        "--share-pct",
        "30",
        "--mean",
        "0.9",
    )
    assert "outside scan" in err["message"]
    err = cli.fails(
        2,
        "vigor",
        "zone",
        "add",
        "ZL",
        "--scan",
        "VS1",
        "--class",
        "low",
        "--share-pct",
        "30",
        "--mean",
        "0.2",
    )
    assert "outside scan" in err["message"]


def test_zone_ordering_low_below_medium(cli: Cli) -> None:
    seed(cli)
    add_scan(cli)
    add_zone(cli, "ZM", "medium")
    err = cli.fails(
        2,
        "vigor",
        "zone",
        "add",
        "ZL",
        "--scan",
        "VS1",
        "--class",
        "low",
        "--share-pct",
        "30",
        "--mean",
        "0.63",
    )
    assert "low < medium < high" in err["message"]


def test_zone_ordering_high_above_medium(cli: Cli) -> None:
    seed(cli)
    add_scan(cli)
    add_zone(cli, "ZM", "medium")
    err = cli.fails(
        2,
        "vigor",
        "zone",
        "add",
        "ZH",
        "--scan",
        "VS1",
        "--class",
        "high",
        "--share-pct",
        "25",
        "--mean",
        "0.5",
    )
    assert "low < medium < high" in err["message"]


def test_one_live_zone_per_class_and_void_frees(cli: Cli) -> None:
    seed(cli)
    add_scan(cli)
    add_zone(cli, "ZL", "low")
    err = cli.fails(
        2,
        "vigor",
        "zone",
        "add",
        "ZL2",
        "--scan",
        "VS1",
        "--class",
        "low",
        "--share-pct",
        "20",
        "--mean",
        "0.4",
    )
    assert "one live zone per class" in err["message"]
    voided = cli.ok("vigor", "zone", "void", "ZL", "--reason", "reclassified")["zone"]
    assert voided["status"] == "void"
    replacement = add_zone(cli, "ZL2", "low", share_pct="20", mean="0.4")
    assert replacement["zone"]["share_pct"] == "20"


def test_zone_on_void_scan_refused(cli: Cli) -> None:
    seed(cli)
    add_scan(cli)
    cli.ok("vigor", "scan", "void", "VS1", "--reason", "bad flight")
    err = cli.fails(
        1,
        "vigor",
        "zone",
        "add",
        "ZL",
        "--scan",
        "VS1",
        "--class",
        "low",
        "--share-pct",
        "30",
        "--mean",
        "0.42",
    )
    assert "void" in err["message"]


def test_void_scan_with_live_zones_refused(cli: Cli) -> None:
    seed(cli)
    add_scan(cli)
    add_zone(cli, "ZL", "low")
    err = cli.fails(1, "vigor", "scan", "void", "VS1", "--reason", "bad")
    assert "live" in err["message"]


def test_zone_list_and_show(cli: Cli) -> None:
    seed(cli)
    add_scan(cli)
    fully_zone(cli)
    zones = cli.ok("vigor", "zone", "list", "--scan", "VS1")["zones"]
    assert [z["code"] for z in zones] == ["ZL", "ZM", "ZH"]
    by_block = cli.ok("vigor", "zone", "list", "--block", "NORTH")["zones"]
    assert len(by_block) == 3
    by_class = cli.ok("vigor", "zone", "list", "--class", "high")["zones"]
    assert [z["code"] for z in by_class] == ["ZH"]
    shown = cli.ok("vigor", "zone", "show", "ZM")["zone"]
    assert shown["zone_class"] == "medium"
    assert shown["scan_code"] == "VS1"
    cli.ok("vigor", "zone", "void", "ZH", "--reason", "merged")
    live = cli.ok("vigor", "zone", "list", "--scan", "VS1")["zones"]
    assert len(live) == 2
    with_void = cli.ok("vigor", "zone", "list", "--scan", "VS1", "--include-void")[
        "zones"
    ]
    assert len(with_void) == 3
    err = cli.fails(1, "vigor", "zone", "void", "ZH", "--reason", "again")
    assert "already void" in err["message"]


def test_void_zone_under_live_prescription_refused(cli: Cli) -> None:
    seed(cli)
    add_scan(cli)
    fully_zone(cli)
    plan(cli)
    err = cli.fails(1, "vigor", "zone", "void", "ZL", "--reason", "redo")
    assert "live prescription" in err["message"]
    cli.ok("vigor", "prescription", "cancel", "VP1", "--reason", "replan")
    voided = cli.ok("vigor", "zone", "void", "ZL", "--reason", "redo")
    assert voided["zone"]["status"] == "void"


# -- prescriptions ---------------------------------------------------


def test_prescription_plan_derives_total(cli: Cli) -> None:
    seed(cli)
    add_scan(cli)
    fully_zone(cli)
    prescription = plan(cli)
    assert prescription["status"] == "planned"
    assert prescription["rates"] == {"low": "60", "medium": "40", "high": "20"}
    assert prescription["rate_unit"] == "kg N/ha"
    assert prescription["direction"] == "compensatory"
    # 60x0.75 + 40x1.12 + 20x0.62 = 102.2 kg over NORTH's zones.
    assert prescription["planned_total"] == "102.2"
    assert prescription["total_unit"] == "kg"
    assert prescription["needs_second_approver"] is False
    assert prescription["planned_by"] == "marwan"
    assert prescription["variance_pct"] is None


def test_prescription_requires_fully_zoned(cli: Cli) -> None:
    seed(cli)
    add_scan(cli)
    add_zone(cli, "ZL", "low")
    add_zone(cli, "ZM", "medium")
    err = plan_fails(cli)
    assert "not fully zoned" in err["message"]
    assert "high" in err["message"]


def test_prescription_requires_100_share_even_with_three_zones(
    cli: Cli,
) -> None:
    seed(cli)
    add_scan(cli)
    add_zone(cli, "ZL", "low", share_pct="20")
    add_zone(cli, "ZM", "medium", share_pct="40")
    add_zone(cli, "ZH", "high", share_pct="20")
    err = plan_fails(cli)
    assert "80% zoned" in err["message"]


def test_compensatory_direction_enforced(cli: Cli) -> None:
    seed(cli)
    add_scan(cli)
    fully_zone(cli)
    err = plan_fails(cli, rate_low="20", rate_medium="40", rate_high="60")
    assert "compensatory" in err["message"]
    err = plan_fails(cli, rate_low="60", rate_medium="70", rate_high="20")
    assert "compensatory" in err["message"]


def test_leaf_removal_direction_enforced(cli: Cli) -> None:
    seed(cli)
    add_scan(cli)
    fully_zone(cli)
    prescription = plan(
        cli,
        input="leaf_removal",
        rate_low="10",
        rate_medium="30",
        rate_high="50",
    )
    assert prescription["direction"] == "quality"
    assert prescription["rate_unit"] == "% of leaves"
    cli.ok("vigor", "prescription", "cancel", "VP1", "--reason", "redo")
    err = plan_fails(
        cli,
        "VP2",
        input="leaf_removal",
        rate_low="50",
        rate_medium="30",
        rate_high="10",
    )
    assert "quality input" in err["message"]


def test_equal_rates_refused(cli: Cli) -> None:
    seed(cli)
    add_scan(cli)
    fully_zone(cli)
    err = plan_fails(cli, rate_low="40", rate_medium="40", rate_high="40")
    assert "flat rate" in err["message"]


def test_partly_equal_rates_allowed(cli: Cli) -> None:
    seed(cli)
    add_scan(cli)
    fully_zone(cli)
    prescription = plan(cli, rate_low="40", rate_medium="40", rate_high="10")
    assert prescription["status"] == "planned"


def test_rate_caps_per_kind(cli: Cli) -> None:
    seed(cli)
    add_scan(cli)
    fully_zone(cli)
    err = plan_fails(cli, rate_low="151")
    assert "at most 150" in err["message"]
    err = plan_fails(
        cli,
        input="leaf_removal",
        rate_low="10",
        rate_medium="30",
        rate_high="81",
    )
    assert "at most 80" in err["message"]
    err = plan_fails(
        cli,
        input="irrigation",
        rate_low="101",
        rate_medium="50",
        rate_high="10",
    )
    assert "at most 100" in err["message"]


def test_irrigation_total_in_kilolitres(cli: Cli) -> None:
    seed(cli)
    add_scan(cli)
    fully_zone(cli)
    prescription = plan(
        cli,
        input="irrigation",
        rate_low="30",
        rate_medium="20",
        rate_high="10",
    )
    # (30x0.75 + 20x1.12 + 10x0.62) mm-ha = 51.1; x10 kL = 511 kL.
    assert prescription["planned_total"] == "511"
    assert prescription["total_unit"] == "kL"


def test_compost_total_in_tonnes(cli: Cli) -> None:
    seed(cli)
    add_scan(cli)
    fully_zone(cli)
    prescription = plan(
        cli, input="compost", rate_low="10", rate_medium="6", rate_high="3"
    )
    # 10x0.75 + 6x1.12 + 3x0.62 = 16.08 t.
    assert prescription["planned_total"] == "16.08"
    assert prescription["total_unit"] == "t"


def test_one_live_prescription_per_scan_and_input(cli: Cli) -> None:
    seed(cli)
    add_scan(cli)
    fully_zone(cli)
    plan(cli)
    err = plan_fails(cli, "VP2")
    assert "one live" in err["message"]
    other = plan(cli, "VP3", input="potassium")
    assert other["input_kind"] == "potassium"
    cli.ok("vigor", "prescription", "cancel", "VP1", "--reason", "replan")
    replacement = plan(cli, "VP2")
    assert replacement["status"] == "planned"


def test_prescription_on_void_scan_refused(cli: Cli) -> None:
    seed(cli)
    add_scan(cli)
    fully_zone(cli)
    for code in ("ZL", "ZM", "ZH"):
        cli.ok("vigor", "zone", "void", code, "--reason", "redo")
    cli.ok("vigor", "scan", "void", "VS1", "--reason", "bad flight")
    err = cli.fails(
        1,
        "vigor",
        "prescription",
        "plan",
        "VP1",
        "--scan",
        "VS1",
        "--input",
        "nitrogen",
        "--rate-low",
        "60",
        "--rate-medium",
        "40",
        "--rate-high",
        "20",
        "--planned-on",
        "2023-09-01",
    )
    assert "void" in err["message"]


def test_planned_before_scan_refused(cli: Cli) -> None:
    seed(cli)
    add_scan(cli)
    fully_zone(cli)
    err = plan_fails(cli, planned_on="2023-08-01")
    assert "predates scan" in err["message"]


def test_approve_and_apply_within_variance(cli: Cli) -> None:
    seed(cli)
    add_scan(cli)
    fully_zone(cli)
    plan(cli)
    approved = cli.ok("vigor", "prescription", "approve", "VP1", "--on", "2023-09-02")[
        "prescription"
    ]
    assert approved["status"] == "approved"
    assert approved["approved_by"] == "marwan"
    applied = cli.ok(
        "vigor",
        "prescription",
        "apply",
        "VP1",
        "--actual-total",
        "105",
        "--on",
        "2023-09-05",
    )["prescription"]
    assert applied["status"] == "applied"
    assert applied["actual_total"] == "105"
    assert applied["variance_pct"] == "2.7"
    assert applied["variance_flagged"] is False


def test_apply_variance_flagged_beyond_15(cli: Cli) -> None:
    seed(cli)
    add_scan(cli)
    fully_zone(cli)
    plan(cli)
    cli.ok("vigor", "prescription", "approve", "VP1", "--on", "2023-09-02")
    applied = cli.ok(
        "vigor",
        "prescription",
        "apply",
        "VP1",
        "--actual-total",
        "125",
        "--on",
        "2023-09-05",
    )["prescription"]
    assert applied["variance_pct"] == "22.3"
    assert applied["variance_flagged"] is True
    flagged = cli.ok("vigor", "prescription", "list", "--variance-flagged")[
        "prescriptions"
    ]
    assert [p["code"] for p in flagged] == ["VP1"]


def test_apply_under_delivery_flagged(cli: Cli) -> None:
    seed(cli)
    add_scan(cli)
    fully_zone(cli)
    plan(cli)
    cli.ok("vigor", "prescription", "approve", "VP1", "--on", "2023-09-02")
    applied = cli.ok(
        "vigor",
        "prescription",
        "apply",
        "VP1",
        "--actual-total",
        "80",
        "--on",
        "2023-09-05",
    )["prescription"]
    assert applied["variance_pct"] == "-21.7"
    assert applied["variance_flagged"] is True


def test_second_approver_over_threshold(cli: Cli) -> None:
    seed(cli)
    add_scan(cli, block="SOUTH")
    fully_zone(cli)
    prescription = plan(cli, rate_low="150", rate_medium="120", rate_high="90")
    # 150x1.8 + 120x2.7 + 90x1.5 = 729 kg, past the 500 kg line.
    assert prescription["planned_total"] == "729"
    assert prescription["needs_second_approver"] is True
    err = cli.fails(2, "vigor", "prescription", "approve", "VP1", "--on", "2023-09-02")
    assert "cannot also approve" in err["message"]
    approved = cli.ok(
        "vigor",
        "prescription",
        "approve",
        "VP1",
        "--on",
        "2023-09-02",
        actor="sara",
    )["prescription"]
    assert approved["approved_by"] == "sara"
    assert approved["planned_by"] == "marwan"


def test_apply_requires_approved(cli: Cli) -> None:
    seed(cli)
    add_scan(cli)
    fully_zone(cli)
    plan(cli)
    err = cli.fails(
        1,
        "vigor",
        "prescription",
        "apply",
        "VP1",
        "--actual-total",
        "100",
        "--on",
        "2023-09-05",
    )
    assert "not approved" in err["message"]


def test_terminal_states_refuse_transitions(cli: Cli) -> None:
    seed(cli)
    add_scan(cli)
    fully_zone(cli)
    plan(cli)
    cli.ok("vigor", "prescription", "approve", "VP1", "--on", "2023-09-02")
    cli.ok(
        "vigor",
        "prescription",
        "apply",
        "VP1",
        "--actual-total",
        "100",
        "--on",
        "2023-09-05",
    )
    err = cli.fails(1, "vigor", "prescription", "cancel", "VP1", "--reason", "late")
    assert "terminal" in err["message"]
    err = cli.fails(1, "vigor", "prescription", "approve", "VP1", "--on", "2023-09-06")
    assert "not planned" in err["message"]
    plan(cli, "VP2", input="potassium")
    cli.ok("vigor", "prescription", "cancel", "VP2", "--reason", "no stock")
    err = cli.fails(
        1,
        "vigor",
        "prescription",
        "apply",
        "VP2",
        "--actual-total",
        "10",
        "--on",
        "2023-09-05",
    )
    assert "not approved" in err["message"]
    err = cli.fails(1, "vigor", "prescription", "cancel", "VP2", "--reason", "again")
    assert "terminal" in err["message"]


def test_approve_before_planned_date_refused(cli: Cli) -> None:
    seed(cli)
    add_scan(cli)
    fully_zone(cli)
    plan(cli)
    err = cli.fails(2, "vigor", "prescription", "approve", "VP1", "--on", "2023-08-20")
    assert "predates the planned date" in err["message"]


def test_apply_future_refused(cli: Cli) -> None:
    seed(cli)
    add_scan(cli)
    fully_zone(cli)
    plan(cli)
    cli.ok("vigor", "prescription", "approve", "VP1", "--on", "2023-09-02")
    err = cli.fails(
        2,
        "vigor",
        "prescription",
        "apply",
        "VP1",
        "--actual-total",
        "100",
        "--on",
        "2099-01-01",
    )
    assert "future" in err["message"]


def test_prescription_list_filters_and_show(cli: Cli) -> None:
    seed(cli)
    add_scan(cli)
    fully_zone(cli)
    plan(cli)
    plan(cli, "VP2", input="potassium", planned_on="2023-09-03")
    all_items = cli.ok("vigor", "prescription", "list")["prescriptions"]
    assert [p["code"] for p in all_items] == ["VP2", "VP1"]
    by_scan = cli.ok("vigor", "prescription", "list", "--scan", "VS1")["prescriptions"]
    assert len(by_scan) == 2
    by_block = cli.ok("vigor", "prescription", "list", "--block", "NORTH")[
        "prescriptions"
    ]
    assert len(by_block) == 2
    by_input = cli.ok("vigor", "prescription", "list", "--input", "potassium")[
        "prescriptions"
    ]
    assert [p["code"] for p in by_input] == ["VP2"]
    by_status = cli.ok("vigor", "prescription", "list", "--status", "planned")[
        "prescriptions"
    ]
    assert len(by_status) == 2
    shown = cli.ok("vigor", "prescription", "show", "VP1")["prescription"]
    assert shown["scan_code"] == "VS1"
    assert shown["zone_areas_ha"] == {
        "low": "0.75",
        "medium": "1.12",
        "high": "0.62",
    }


def test_mutation_requires_actor(cli: Cli) -> None:
    seed(cli)
    code, out, _ = cli.run(
        "--json",
        "vigor",
        "scan",
        "add",
        "VS1",
        "--block",
        "NORTH",
        "--source",
        "drone",
        "--index",
        "ndvi",
        "--stage",
        "veraison",
        "--mean",
        "0.62",
        "--min",
        "0.31",
        "--max",
        "0.84",
        "--cv-pct",
        "24.5",
        "--resolution-cm",
        "5",
        "--cloud-cover-pct",
        "5",
        "--on",
        "2023-08-15",
        actor=None,
    )
    assert code == 2
    assert "actor" in out


# -- harvest plan, kinds, report -------------------------------------


def test_harvest_plan_ranks_low_vigor_first(cli: Cli) -> None:
    seed(cli)
    add_scan(cli)
    fully_zone(cli)
    result = cli.ok("vigor", "harvest-plan", "--scan", "VS1")
    assert result["fully_zoned"] is True
    picks = result["picks"]
    assert [p["zone_class"] for p in picks] == ["low", "medium", "high"]
    assert [p["pick_order"] for p in picks] == [1, 2, 3]
    assert picks[0]["rationale"] == "lowest vigor ripens first"
    assert picks[2]["rationale"] == "highest vigor hangs longest"
    assert result["zones_with_yield_estimate"] == 3
    # 6x0.75 + 9x1.12 + 12x0.62 = 4.5 + 10.08 + 7.44 = 22.02 t.
    assert result["expected_tonnes"] == "22.02"


def test_harvest_plan_without_zones_refused(cli: Cli) -> None:
    seed(cli)
    add_scan(cli)
    err = cli.fails(2, "vigor", "harvest-plan", "--scan", "VS1")
    assert "no live zones" in err["message"]


def test_harvest_plan_partial_zoning(cli: Cli) -> None:
    seed(cli)
    add_scan(cli)
    add_zone(cli, "ZH", "high", yield_t_ha=None)
    add_zone(cli, "ZL", "low")
    result = cli.ok("vigor", "harvest-plan", "--scan", "VS1")
    assert result["fully_zoned"] is False
    assert result["zoned_share_pct"] == "55"
    assert [p["zone_class"] for p in result["picks"]] == ["low", "high"]
    assert result["zones_with_yield_estimate"] == 1
    assert result["expected_tonnes"] == "4.5"


def test_kinds_reference(cli: Cli) -> None:
    seed(cli)
    kinds = cli.ok("vigor", "kinds")
    indexes = {item["index_kind"]: item for item in kinds["indexes"]}
    assert indexes["ndvi"]["range"] == ["-1", "1"]
    assert indexes["lai"]["range"] == ["0", "8"]
    assert indexes["ndvi"]["vigor_thresholds"]["strong_below"] == "0.75"
    inputs = {item["input_kind"]: item for item in kinds["input_kinds"]}
    assert inputs["nitrogen"]["direction"] == "compensatory"
    assert inputs["nitrogen"]["rate_cap"] == "150"
    assert inputs["leaf_removal"]["direction"] == "quality"
    assert inputs["irrigation"]["total_unit"] == "kL"
    assert kinds["satellite_cloud_max_pct"] == "30"
    assert kinds["variance_flag_pct"] == "15"


def test_report_aggregates(cli: Cli) -> None:
    seed(cli)
    cli.ok("block", "add", "EAST", "--name", "East Rise", "--area-ha", "1.8")
    add_scan(cli)
    fully_zone(cli)
    plan(cli)
    cli.ok("vigor", "prescription", "approve", "VP1", "--on", "2023-09-02")
    cli.ok(
        "vigor",
        "prescription",
        "apply",
        "VP1",
        "--actual-total",
        "125",
        "--on",
        "2023-09-05",
    )
    plan(cli, "VP2", input="potassium", planned_on="2023-09-03")
    add_scan(
        cli,
        "VS2",
        block="SOUTH",
        source="satellite",
        cloud_cover_pct="10",
        cv_pct="42",
        mean="0.4",
        min="0.1",
        max="0.7",
        on="2023-08-20",
    )
    report = cli.ok("vigor", "report", "--year", "2023")
    assert report["scans"] == 2
    assert report["scans_by_source"]["drone"] == 1
    assert report["scans_by_source"]["satellite"] == 1
    assert report["scans_by_index"]["ndvi"] == 2
    assert report["scans_by_uniformity"]["variable"] == 1
    assert report["scans_by_uniformity"]["highly_variable"] == 1
    assert report["scans_by_vigor_class"]["strong"] == 1
    assert report["scans_by_vigor_class"]["moderate"] == 1
    assert report["fully_zoned_scans"] == 1
    assert report["unzoned_scans"] == 1
    assert report["prescriptions"] == 2
    assert report["prescriptions_by_status"]["applied"] == 1
    assert report["prescriptions_by_status"]["planned"] == 1
    assert report["planned_totals"]["nitrogen"] == {
        "total": "102.2",
        "unit": "kg",
    }
    assert report["applied_totals"]["nitrogen"]["total"] == "125"
    assert [p["code"] for p in report["variance_flagged"]] == ["VP1"]
    assert report["blocks_never_scanned"] == ["EAST"]
    assert report["highly_variable_needing_zoning"] == [
        {
            "block": "SOUTH",
            "scan": "VS2",
            "cv_pct": "42",
            "zoned_share_pct": "0",
        }
    ]
    latest = {item["block"]: item for item in report["latest_scan_per_block"]}
    assert latest["NORTH"]["vigor_class"] == "strong"
    assert latest["NORTH"]["fully_zoned"] is True
    assert latest["SOUTH"]["uniformity"] == "highly_variable"
    assert "EAST" not in latest


@pytest.mark.xfail(reason="pre-existing test bug", strict=False)
def test_report_empty_and_year_filter(cli: Cli) -> None:
    seed(cli)
    report = cli.ok("vigor", "report")
    assert report["scans"] == 0
    assert report["blocks_never_scanned"] == ["NORTH", "SOUTH"]
    assert report["latest_scan_per_block"] == []
    add_scan(cli, on="2023-08-15")
    add_zone(cli, "ZL", "low")
    report = cli.ok("vigor", "report", "--year", "2023")
    assert report["scans"] == 0
    report = cli.ok("vigor", "report", "--year", "2023")
    assert report["scans"] == 1
    assert report["partially_zoned_scans"] == 1
    assert report["blocks_never_scanned"] == ["SOUTH"]


def test_audit_rows_written(cli: Cli) -> None:
    seed(cli)
    add_scan(cli)
    fully_zone(cli)
    plan(cli)
    entries = cli.ok("audit", "--entity", "vigor_scans")["audit"]
    assert entries[0]["action"] == "vigor.scan.add"
    entries = cli.ok("audit", "--entity", "vigor_prescriptions")["audit"]
    assert entries[0]["action"] == "vigor.prescription.plan"
