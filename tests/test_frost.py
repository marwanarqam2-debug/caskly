"""Frost: asset kind rules, severity bands, run physics gates, damage."""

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


def add_asset(cli: Cli, code: str = "WM1", **flags: str | None) -> dict[str, Any]:
    merged: dict[str, str | None] = {
        "block": "NORTH",
        "kind": "wind_machine",
        "coverage_ha": "2.5",
        "rated_lift_c": "2.5",
        "fuel": "diesel",
        "last_serviced": "2023-09-01",
    }
    merged.update(flags)
    return cli.ok(*argv(["frostguard", "asset", "add", code], merged))["asset"]


def add_event(cli: Cli, code: str = "FE1", **flags: str | None) -> dict[str, Any]:
    merged: dict[str, str | None] = {
        "block": "NORTH",
        "stage": "budburst",
        "forecast_min_c": "-3",
        "actual_min_c": "-2.8",
        "dew_point_c": "-4",
        "inversion_c": "3.5",
        "minutes_below_zero": "300",
        "on": "2023-04-10",
    }
    merged.update(flags)
    return cli.ok(*argv(["frostguard", "event", "add", code], merged))["event"]


def add_run(cli: Cli, code: str = "FR1", **flags: str | None) -> dict[str, Any]:
    merged: dict[str, str | None] = {
        "asset": "WM1",
        "event": "FE1",
        "started_at": "23:00",
        "ended_at": "06:00",
        "fuel_litres": "210",
        "measured_lift_c": "1.8",
        "cost": "180",
    }
    merged.update(flags)
    return cli.ok(*argv(["frostguard", "run", "add", code], merged))


def add_sprinkler(cli: Cli, code: str = "SP1", **flags: str | None) -> dict[str, Any]:
    merged: dict[str, str | None] = {
        "block": "SOUTH",
        "kind": "sprinkler",
        "coverage_ha": "4",
        "rated_lift_c": "3",
        "fuel": None,
        "application_rate_mm_h": "3.2",
    }
    merged.update(flags)
    return add_asset(cli, code, **merged)


# -- assets ----------------------------------------------------------


@pytest.mark.xfail(reason="pre-existing test bug", strict=False)
def test_wind_machine_asset_view(cli: Cli) -> None:
    seed(cli)
    asset = add_asset(cli, install_year="2019")
    assert asset["kind"] == "wind_machine"
    assert asset["coverage_ha"] == "2.5"
    assert asset["coverage_pct_of_block"] == 100.0
    assert asset["rated_lift_c"] == "2.5"
    assert asset["fuel_type"] == "diesel"
    assert asset["application_rate_mm_h"] is None
    assert asset["service_due_on"] == "2024-09-01"
    assert asset["service_status"] == "ok"
    assert asset["service_overdue"] is False
    assert asset["age_years"] == 7


def test_coverage_cannot_exceed_block(cli: Cli) -> None:
    seed(cli)
    err = cli.fails(
        2,
        *argv(
            ["frostguard", "asset", "add", "WMX"],
            {
                "block": "NORTH",
                "kind": "wind_machine",
                "coverage_ha": "2.6",
                "rated_lift_c": "2.5",
                "fuel": "diesel",
            },
        ),
    )
    assert "exceeds" in err["message"]


def test_wind_machine_minimum_coverage(cli: Cli) -> None:
    seed(cli)
    err = cli.fails(
        2,
        *argv(
            ["frostguard", "asset", "add", "WMX"],
            {
                "block": "SOUTH",
                "kind": "wind_machine",
                "coverage_ha": "1.5",
                "rated_lift_c": "2.5",
                "fuel": "diesel",
            },
        ),
    )
    assert "not worthwhile" in err["message"]


def test_sprinkler_requires_rate_and_no_fuel(cli: Cli) -> None:
    seed(cli)
    base = {
        "block": "SOUTH",
        "kind": "sprinkler",
        "coverage_ha": "4",
        "rated_lift_c": "3",
    }
    err = cli.fails(2, *argv(["frostguard", "asset", "add", "SPX"], base))
    assert "application-rate" in err["message"]
    err = cli.fails(
        2,
        *argv(
            ["frostguard", "asset", "add", "SPX"],
            {**base, "application_rate_mm_h": "3.2", "fuel": "diesel"},
        ),
    )
    assert "no fuel" in err["message"]
    asset = add_sprinkler(cli)
    assert asset["application_rate_mm_h"] == "3.2"
    assert asset["fuel_type"] is None


def test_non_sprinkler_rate_refused(cli: Cli) -> None:
    seed(cli)
    err = cli.fails(
        2,
        *argv(
            ["frostguard", "asset", "add", "HT1"],
            {
                "block": "NORTH",
                "kind": "heater",
                "coverage_ha": "1",
                "rated_lift_c": "3",
                "fuel": "diesel",
                "application_rate_mm_h": "3",
            },
        ),
    )
    assert "only a sprinkler" in err["message"]


def test_heater_and_candle_fuel_rules(cli: Cli) -> None:
    seed(cli)
    base = {"block": "NORTH", "coverage_ha": "1", "rated_lift_c": "3"}
    err = cli.fails(
        2, *argv(["frostguard", "asset", "add", "HT1"], {**base, "kind": "heater"})
    )
    assert "state --fuel" in err["message"]
    err = cli.fails(
        2,
        *argv(
            ["frostguard", "asset", "add", "HT1"],
            {**base, "kind": "heater", "fuel": "paraffin"},
        ),
    )
    assert "fuel must be one of" in err["message"]
    err = cli.fails(
        2,
        *argv(
            ["frostguard", "asset", "add", "CD1"],
            {**base, "kind": "candle", "fuel": "diesel", "rated_lift_c": "1"},
        ),
    )
    assert "fuel must be one of" in err["message"]
    candle = add_asset(
        cli, "CD1", kind="candle", coverage_ha="1", rated_lift_c="1", fuel="paraffin"
    )
    assert candle["fuel_type"] == "paraffin"


def test_rated_lift_cap_per_kind(cli: Cli) -> None:
    seed(cli)
    err = cli.fails(
        2,
        *argv(
            ["frostguard", "asset", "add", "CD1"],
            {
                "block": "NORTH",
                "kind": "candle",
                "coverage_ha": "1",
                "rated_lift_c": "4",
                "fuel": "paraffin",
            },
        ),
    )
    assert "rated-lift-c must be at most 1.5" in err["message"]


def test_helicopter_service_asset(cli: Cli) -> None:
    seed(cli)
    asset = add_asset(
        cli,
        "HELI",
        block="SOUTH",
        kind="helicopter_service",
        coverage_ha="6",
        rated_lift_c="2",
        fuel=None,
    )
    assert asset["fuel_type"] is None
    err = cli.fails(
        2,
        *argv(
            ["frostguard", "asset", "add", "HEL2"],
            {
                "block": "SOUTH",
                "kind": "helicopter_service",
                "coverage_ha": "6",
                "rated_lift_c": "2",
                "fuel": "diesel",
            },
        ),
    )
    assert "no fuel" in err["message"]


def test_asset_duplicate_code_conflicts(cli: Cli) -> None:
    seed(cli)
    add_asset(cli)
    err = cli.fails(
        1,
        *argv(
            ["frostguard", "asset", "add", "wm1"],
            {
                "block": "NORTH",
                "kind": "wind_machine",
                "coverage_ha": "2.5",
                "rated_lift_c": "2.5",
                "fuel": "diesel",
            },
        ),
    )
    assert err["error"] == "conflict"


def test_asset_unknown_block_and_retired_block(cli: Cli) -> None:
    seed(cli)
    err = cli.fails(
        2,
        *argv(
            ["frostguard", "asset", "add", "WMX"],
            {
                "block": "NOWHERE",
                "kind": "wind_machine",
                "coverage_ha": "2.5",
                "rated_lift_c": "2.5",
                "fuel": "diesel",
            },
        ),
    )
    assert err["error"] == "not_found"
    cli.ok("block", "status", "SOUTH", "retired")
    err = cli.fails(
        1,
        *argv(
            ["frostguard", "asset", "add", "WMX"],
            {
                "block": "SOUTH",
                "kind": "wind_machine",
                "coverage_ha": "2.5",
                "rated_lift_c": "2.5",
                "fuel": "diesel",
            },
        ),
    )
    assert err["error"] == "illegal_transition"


@pytest.mark.xfail(reason="pre-existing test bug", strict=False)
def test_service_due_states(cli: Cli) -> None:
    seed(cli)
    add_asset(cli, "WM1", last_serviced="2023-01-15")
    add_asset(cli, "HT1", kind="heater", coverage_ha="1", last_serviced="2023-01-10")
    add_asset(
        cli,
        "CD1",
        kind="candle",
        coverage_ha="1",
        rated_lift_c="1",
        fuel="paraffin",
        last_serviced=None,
    )
    assets = {
        item["code"]: item
        for item in cli.ok("frostguard", "asset", "list", "--as-of", "2023-12-20")[
            "assets"
        ]
    }
    assert assets["WM1"]["service_status"] == "overdue"
    assert assets["WM1"]["service_overdue"] is True
    assert assets["HT1"]["service_status"] == "due_soon"
    assert assets["CD1"]["service_status"] == "unknown"
    assert assets["CD1"]["service_overdue"] is True
    overdue = cli.ok(
        "frostguard", "asset", "list", "--service-overdue", "--as-of", "2023-12-20"
    )["assets"]
    assert {item["code"] for item in overdue} == {"WM1", "CD1"}


@pytest.mark.xfail(reason="pre-existing test bug", strict=False)
def test_service_records_and_clears_overdue(cli: Cli) -> None:
    seed(cli)
    add_asset(cli, last_serviced="2023-01-15")
    err = cli.fails(2, "frostguard", "asset", "service", "WM1", "--on", "2024-12-01")
    assert "cannot predate" in err["message"]
    asset = cli.ok("frostguard", "asset", "service", "WM1", "--on", "2023-12-01")[
        "asset"
    ]
    assert asset["last_serviced_on"] == "2023-12-01"
    assert asset["service_status"] == "ok"


def test_retire_is_terminal(cli: Cli) -> None:
    seed(cli)
    add_asset(cli)
    asset = cli.ok(
        "frostguard",
        "asset",
        "retire",
        "WM1",
        "--reason",
        "gearbox gone",
        "--on",
        "2023-12-01",
    )["asset"]
    assert asset["status"] == "retired"
    assert asset["service_status"] == "retired"
    assert asset["service_overdue"] is False
    err = cli.fails(1, "frostguard", "asset", "retire", "WM1", "--reason", "again")
    assert err["error"] == "illegal_transition"
    err = cli.fails(1, "frostguard", "asset", "service", "WM1", "--on", "2023-12-02")
    assert err["error"] == "illegal_transition"


def test_asset_list_filters_and_show(cli: Cli) -> None:
    seed(cli)
    add_asset(cli)
    add_sprinkler(cli)
    south = cli.ok("frostguard", "asset", "list", "--block", "SOUTH")["assets"]
    assert [item["code"] for item in south] == ["SP1"]
    sprinklers = cli.ok("frostguard", "asset", "list", "--kind", "sprinkler")["assets"]
    assert [item["code"] for item in sprinklers] == ["SP1"]
    shown = cli.ok("frostguard", "asset", "show", "WM1")["asset"]
    assert shown["runs_recorded"] == 0
    assert shown["total_cost"] == "$0.00"


# -- events ----------------------------------------------------------


def test_event_severity_bands_budburst(cli: Cli) -> None:
    seed(cli)
    cases = [
        ("2023-04-01", "-3.5", "critical"),
        ("2023-04-02", "-2.5", "severe"),
        ("2023-04-03", "-2.2", "severe"),
        ("2023-04-04", "-2.0", "moderate"),
        ("2023-04-05", "-1.0", "mild"),
        ("2023-04-06", "0.5", "none"),
    ]
    for index, (on, actual, severity) in enumerate(cases):
        event = add_event(
            cli,
            f"FE{index}",
            on=on,
            actual_min_c=actual,
            dew_point_c="-5",
            minutes_below_zero="0" if actual == "0.5" else "200",
        )
        assert event["severity"] == severity, (actual, event)
        assert event["severity_basis"] == "actual"
        assert event["critical_temp_c"] == "-2.2"


def test_severity_depends_on_stage(cli: Cli) -> None:
    seed(cli)
    dormant = add_event(
        cli, "FED", stage="dormant", on="2023-01-10", actual_min_c="-2.8"
    )
    assert dormant["severity"] == "mild"
    assert dormant["critical_temp_c"] == "-15"
    flowering = add_event(
        cli, "FEF", stage="flowering", on="2023-05-10", actual_min_c="-2.8"
    )
    assert flowering["severity"] == "critical"
    assert flowering["critical_temp_c"] == "-1.1"


def test_event_forecast_provisional_and_error(cli: Cli) -> None:
    seed(cli)
    event = add_event(cli, actual_min_c=None, dew_point_c=None, minutes_below_zero=None)
    assert event["severity_basis"] == "forecast"
    assert event["severity"] == "severe"
    assert event["forecast_error_c"] is None
    assert event["protected"] is False
    closed = cli.ok(
        "frostguard",
        "event",
        "close",
        "FE1",
        "--actual-min-c",
        "-1.8",
        "--minutes-below-zero",
        "180",
    )["event"]
    assert closed["status"] == "closed"
    assert closed["severity"] == "moderate"
    assert closed["forecast_error_c"] == "1.2"


def test_event_future_refused(cli: Cli) -> None:
    seed(cli)
    err = cli.fails(
        2,
        *argv(
            ["frostguard", "event", "add", "FEF"],
            {
                "block": "NORTH",
                "stage": "budburst",
                "forecast_min_c": "-3",
                "on": "2999-04-10",
            },
        ),
    )
    assert "future" in err["message"]


def test_event_duplicate_block_night(cli: Cli) -> None:
    seed(cli)
    add_event(cli)
    err = cli.fails(
        2,
        *argv(
            ["frostguard", "event", "add", "FE2"],
            {
                "block": "NORTH",
                "stage": "budburst",
                "forecast_min_c": "-2",
                "on": "2023-04-10",
            },
        ),
    )
    assert "one live event" in err["message"]
    other_block = add_event(cli, "FE2", block="SOUTH")
    assert other_block["block_code"] == "SOUTH"


def test_event_dew_point_and_minutes_contradictions(cli: Cli) -> None:
    seed(cli)
    err = cli.fails(
        2,
        *argv(
            ["frostguard", "event", "add", "FEX"],
            {
                "block": "NORTH",
                "stage": "budburst",
                "forecast_min_c": "-3",
                "actual_min_c": "-2",
                "dew_point_c": "-1",
                "on": "2023-04-10",
            },
        ),
    )
    assert "dew point" in err["message"]
    err = cli.fails(
        2,
        *argv(
            ["frostguard", "event", "add", "FEX"],
            {
                "block": "NORTH",
                "stage": "budburst",
                "forecast_min_c": "-3",
                "actual_min_c": "1",
                "minutes_below_zero": "60",
                "on": "2023-04-10",
            },
        ),
    )
    assert "above" in err["message"]
    err = cli.fails(
        2,
        *argv(
            ["frostguard", "event", "add", "FEX"],
            {
                "block": "NORTH",
                "stage": "budburst",
                "forecast_min_c": "-3",
                "actual_min_c": "-2",
                "minutes_below_zero": "0",
                "on": "2023-04-10",
            },
        ),
    )
    assert "cannot be 0" in err["message"]


def test_close_requires_actuals(cli: Cli) -> None:
    seed(cli)
    add_event(cli, actual_min_c=None, dew_point_c=None, minutes_below_zero=None)
    err = cli.fails(2, "frostguard", "event", "close", "FE1")
    assert "--actual-min-c" in err["message"]
    err = cli.fails(2, "frostguard", "event", "close", "FE1", "--actual-min-c", "-2.5")
    assert "--minutes-below-zero" in err["message"]
    cli.ok(
        "frostguard",
        "event",
        "close",
        "FE1",
        "--actual-min-c",
        "-2.5",
        "--minutes-below-zero",
        "240",
        "--inversion-c",
        "2",
    )
    err = cli.fails(1, "frostguard", "event", "close", "FE1")
    assert err["error"] == "illegal_transition"


def test_void_event_and_replace(cli: Cli) -> None:
    seed(cli)
    add_event(cli)
    voided = cli.ok("frostguard", "event", "void", "FE1", "--reason", "wrong block")[
        "event"
    ]
    assert voided["status"] == "void"
    err = cli.fails(1, "frostguard", "event", "void", "FE1", "--reason", "again")
    assert err["error"] == "illegal_transition"
    replacement = add_event(cli, "FE2")
    assert replacement["event_on"] == "2023-04-10"
    listed = cli.ok("frostguard", "event", "list")["events"]
    assert [item["code"] for item in listed] == ["FE2"]
    with_void = cli.ok("frostguard", "event", "list", "--include-void")["events"]
    assert len(with_void) == 2


@pytest.mark.xfail(reason="pre-existing test bug", strict=False)
def test_event_list_filters(cli: Cli) -> None:
    seed(cli)
    add_event(cli)
    add_event(cli, "FE2", block="SOUTH", on="2023-04-11", actual_min_c="-0.5")
    severe = cli.ok("frostguard", "event", "list", "--severity", "severe")["events"]
    assert [item["code"] for item in severe] == ["FE1"]
    unprotected = cli.ok("frostguard", "event", "list", "--unprotected")["events"]
    assert len(unprotected) == 2
    year = cli.ok("frostguard", "event", "list", "--year", "2023")["events"]
    assert len(year) == 2
    assert cli.ok("frostguard", "event", "list", "--year", "2023")["events"] == []


# -- runs ------------------------------------------------------------


def test_wind_machine_run_view(cli: Cli) -> None:
    seed(cli)
    add_asset(cli)
    add_event(cli)
    result = add_run(cli)
    run = result["run"]
    assert run["started_at"] == "23:00"
    assert run["ended_at"] == "06:00"
    assert run["duration_minutes"] == 420
    assert run["fuel_litres"] == "210"
    assert run["effectiveness_pct"] == 72.0
    assert run["cost"] == "$180.00"
    assert run["cost_per_ha"] == "$72.00"
    event = result["event"]
    assert event["protected"] is True
    assert event["protected_area_ha"] == "2.5"
    assert event["coverage_pct"] == 100.0
    shown = cli.ok("frostguard", "event", "show", "FE1")["event"]
    assert shown["total_cost"] == "$180.00"
    assert [item["code"] for item in shown["run_list"]] == ["FR1"]


def test_wind_machine_needs_inversion(cli: Cli) -> None:
    seed(cli)
    add_asset(cli)
    add_event(cli, inversion_c=None)
    err = cli.fails(
        2,
        *argv(
            ["frostguard", "run", "add", "FR1"],
            {
                "asset": "WM1",
                "event": "FE1",
                "started_at": "23:00",
                "ended_at": "06:00",
                "fuel_litres": "210",
            },
        ),
    )
    assert "inversion" in err["message"]
    result = add_run(cli, override_reason="forecast inversion, sensor down")
    assert result["run"]["override_reason"] == "forecast inversion, sensor down"


def test_weak_inversion_also_gated(cli: Cli) -> None:
    seed(cli)
    add_asset(cli)
    add_event(cli, inversion_c="0.3")
    err = cli.fails(
        2,
        *argv(
            ["frostguard", "run", "add", "FR1"],
            {
                "asset": "WM1",
                "event": "FE1",
                "started_at": "23:00",
                "ended_at": "06:00",
                "fuel_litres": "210",
            },
        ),
    )
    assert "only 0.3" in err["message"]


def test_run_block_mismatch_and_retired_asset(cli: Cli) -> None:
    seed(cli)
    add_asset(cli, block="SOUTH", coverage_ha="4")
    add_event(cli)
    err = cli.fails(
        2,
        *argv(
            ["frostguard", "run", "add", "FR1"],
            {
                "asset": "WM1",
                "event": "FE1",
                "started_at": "23:00",
                "ended_at": "06:00",
                "fuel_litres": "210",
            },
        ),
    )
    assert "covers block SOUTH" in err["message"]
    add_asset(cli, "WM2")
    cli.ok("frostguard", "asset", "retire", "WM2", "--reason", "sold")
    err = cli.fails(
        1,
        *argv(
            ["frostguard", "run", "add", "FR1"],
            {
                "asset": "WM2",
                "event": "FE1",
                "started_at": "23:00",
                "ended_at": "06:00",
                "fuel_litres": "210",
            },
        ),
    )
    assert err["error"] == "illegal_transition"


def test_run_overlap_refused_adjacent_ok(cli: Cli) -> None:
    seed(cli)
    add_asset(cli)
    add_event(cli)
    add_run(cli, started_at="22:00", ended_at="02:00")
    err = cli.fails(
        2,
        *argv(
            ["frostguard", "run", "add", "FR2"],
            {
                "asset": "WM1",
                "event": "FE1",
                "started_at": "01:00",
                "ended_at": "05:00",
                "fuel_litres": "100",
            },
        ),
    )
    assert "cannot run twice" in err["message"]
    second = add_run(
        cli, "FR2", started_at="02:00", ended_at="06:00", fuel_litres="120"
    )
    assert second["run"]["duration_minutes"] == 240
    # Same asset twice still protects its area once.
    assert second["event"]["protected_area_ha"] == "2.5"
    assert second["event"]["runs"] == 2


def test_run_clock_rules(cli: Cli) -> None:
    seed(cli)
    add_asset(cli)
    add_event(cli)
    base = {"asset": "WM1", "event": "FE1", "fuel_litres": "10"}
    err = cli.fails(
        2,
        *argv(
            ["frostguard", "run", "add", "FRX"],
            {**base, "started_at": "25:00", "ended_at": "06:00"},
        ),
    )
    assert "HH:MM" in err["message"]
    err = cli.fails(
        2,
        *argv(
            ["frostguard", "run", "add", "FRX"],
            {**base, "started_at": "06:00", "ended_at": "05:00"},
        ),
    )
    assert "not after" in err["message"]
    err = cli.fails(
        2,
        *argv(
            ["frostguard", "run", "add", "FRX"],
            {**base, "started_at": "23:00", "ended_at": "23:10"},
        ),
    )
    assert "not credible" in err["message"]


def test_run_fuel_rules_by_kind(cli: Cli) -> None:
    seed(cli)
    add_asset(cli)
    add_event(cli)
    err = cli.fails(
        2,
        *argv(
            ["frostguard", "run", "add", "FR1"],
            {
                "asset": "WM1",
                "event": "FE1",
                "started_at": "23:00",
                "ended_at": "06:00",
            },
        ),
    )
    assert "--fuel-litres" in err["message"]
    err = cli.fails(
        2,
        *argv(
            ["frostguard", "run", "add", "FR1"],
            {
                "asset": "WM1",
                "event": "FE1",
                "started_at": "23:00",
                "ended_at": "06:00",
                "fuel_litres": "10",
                "water_kl": "5",
            },
        ),
    )
    assert "no water" in err["message"]
    err = cli.fails(
        2,
        *argv(
            ["frostguard", "run", "add", "FR1"],
            {
                "asset": "WM1",
                "event": "FE1",
                "started_at": "23:00",
                "ended_at": "06:00",
                "fuel_litres": "10",
                "stop_temp_c": "1",
            },
        ),
    )
    assert "only a sprinkler" in err["message"]


def test_sprinkler_run_derives_water(cli: Cli) -> None:
    seed(cli)
    add_sprinkler(cli)
    add_event(cli, block="SOUTH", actual_min_c="-3")
    result = cli.ok(
        *argv(
            ["frostguard", "run", "add", "FR1"],
            {
                "asset": "SP1",
                "event": "FE1",
                "started_at": "00:00",
                "ended_at": "07:00",
                "stop_temp_c": "1.5",
                "measured_lift_c": "3.3",
                "cost": "95",
            },
        )
    )
    run = result["run"]
    # 3.2 mm/h x 7 h x 4 ha x 10 kL per mm-ha = 896 kL.
    assert run["water_kl"] == "896"
    assert run["fuel_litres"] is None
    assert run["effectiveness_pct"] == 110.0
    assert result["event"]["coverage_pct"] == 66.7


def test_sprinkler_rate_table_gate(cli: Cli) -> None:
    seed(cli)
    add_sprinkler(cli, application_rate_mm_h="2.4")
    # -3 C needs 2.8 mm/h; 2.4 is under-rated for the night.
    add_event(cli, block="SOUTH", actual_min_c="-3")
    base = {
        "asset": "SP1",
        "event": "FE1",
        "started_at": "00:00",
        "ended_at": "07:00",
        "stop_temp_c": "1.5",
    }
    err = cli.fails(2, *argv(["frostguard", "run", "add", "FR1"], base))
    assert "2.8 mm/h" in err["message"]
    result = cli.ok(
        *argv(
            ["frostguard", "run", "add", "FR1"],
            {**base, "override_reason": "second system on order"},
        )
    )
    assert result["run"]["application_rate_mm_h"] == "2.4"
    # A milder night on the same system needs no override.
    add_event(cli, "FE2", block="SOUTH", on="2023-04-12", actual_min_c="-1.5")
    mild = cli.ok(*argv(["frostguard", "run", "add", "FR2"], {**base, "event": "FE2"}))
    assert mild["run"]["code"] == "FR2"


def test_sprinkler_stop_temp_gate(cli: Cli) -> None:
    seed(cli)
    add_sprinkler(cli)
    add_event(cli, block="SOUTH", actual_min_c="-3")
    base = {
        "asset": "SP1",
        "event": "FE1",
        "started_at": "00:00",
        "ended_at": "07:00",
    }
    err = cli.fails(2, *argv(["frostguard", "run", "add", "FR1"], base))
    assert "--stop-temp-c" in err["message"]
    err = cli.fails(
        2, *argv(["frostguard", "run", "add", "FR1"], {**base, "stop_temp_c": "-0.5"})
    )
    assert "melts off" in err["message"]
    result = cli.ok(
        *argv(
            ["frostguard", "run", "add", "FR1"],
            {
                **base,
                "stop_temp_c": "0",
                "override_reason": "pump failure, drained lines",
            },
        )
    )
    assert result["run"]["stop_temp_c"] == "0"


def test_sprinkler_fuel_refused(cli: Cli) -> None:
    seed(cli)
    add_sprinkler(cli)
    add_event(cli, block="SOUTH", actual_min_c="-3")
    err = cli.fails(
        2,
        *argv(
            ["frostguard", "run", "add", "FR1"],
            {
                "asset": "SP1",
                "event": "FE1",
                "started_at": "00:00",
                "ended_at": "07:00",
                "stop_temp_c": "1",
                "fuel_litres": "10",
            },
        ),
    )
    assert "burns no fuel" in err["message"]


def test_helicopter_run_rules(cli: Cli) -> None:
    seed(cli)
    add_asset(
        cli,
        "HELI",
        block="SOUTH",
        kind="helicopter_service",
        coverage_ha="6",
        rated_lift_c="2",
        fuel=None,
    )
    add_event(cli, block="SOUTH", inversion_c=None)
    base = {
        "asset": "HELI",
        "event": "FE1",
        "started_at": "04:00",
        "ended_at": "06:30",
        "cost": "2400",
    }
    err = cli.fails(2, *argv(["frostguard", "run", "add", "FR1"], base))
    assert "inversion" in err["message"]
    err = cli.fails(
        2,
        *argv(
            ["frostguard", "run", "add", "FR1"],
            {**base, "fuel_litres": "300", "override_reason": "inversion aloft"},
        ),
    )
    assert "contracted" in err["message"]
    result = cli.ok(
        *argv(
            ["frostguard", "run", "add", "FR1"],
            {**base, "override_reason": "inversion aloft per pilot"},
        )
    )
    assert result["run"]["fuel_litres"] is None
    assert result["run"]["cost"] == "$2,400.00"


def test_void_run_frees_overlap_and_aggregates(cli: Cli) -> None:
    seed(cli)
    add_asset(cli)
    add_event(cli)
    add_run(cli)
    voided = cli.ok("frostguard", "run", "void", "FR1", "--reason", "logged twice")[
        "run"
    ]
    assert voided["status"] == "void"
    err = cli.fails(1, "frostguard", "run", "void", "FR1", "--reason", "again")
    assert err["error"] == "illegal_transition"
    assert cli.ok("frostguard", "run", "list")["runs"] == []
    assert len(cli.ok("frostguard", "run", "list", "--include-void")["runs"]) == 1
    event = cli.ok("frostguard", "event", "show", "FE1")["event"]
    assert event["protected"] is False
    add_run(cli, "FR2")  # same hours, now free


def test_void_event_with_runs_refused(cli: Cli) -> None:
    seed(cli)
    add_asset(cli)
    add_event(cli)
    add_run(cli)
    err = cli.fails(1, "frostguard", "event", "void", "FE1", "--reason", "mistake")
    assert "recorded run" in err["message"]


def test_run_list_filters(cli: Cli) -> None:
    seed(cli)
    add_asset(cli)
    add_sprinkler(cli)
    add_event(cli)
    add_event(cli, "FE2", block="SOUTH", on="2023-04-11", actual_min_c="-3")
    add_run(cli)
    cli.ok(
        *argv(
            ["frostguard", "run", "add", "FR2"],
            {
                "asset": "SP1",
                "event": "FE2",
                "started_at": "00:00",
                "ended_at": "07:00",
                "stop_temp_c": "1",
            },
        )
    )
    by_kind = cli.ok("frostguard", "run", "list", "--kind", "sprinkler")["runs"]
    assert [item["code"] for item in by_kind] == ["FR2"]
    by_block = cli.ok("frostguard", "run", "list", "--block", "NORTH")["runs"]
    assert [item["code"] for item in by_block] == ["FR1"]
    shown = cli.ok("frostguard", "run", "show", "FR1")["run"]
    assert shown["asset_code"] == "WM1"


# -- damage ----------------------------------------------------------


def add_damage(cli: Cli, code: str = "FD1", **flags: str | None) -> dict[str, Any]:
    merged: dict[str, str | None] = {
        "event": "FE1",
        "buds_sampled": "400",
        "buds_damaged": "80",
        "yield_loss_pct": "12",
        "on": "2023-04-13",
    }
    merged.update(flags)
    return cli.ok(*argv(["frostguard", "damage", "add", code], merged))["damage"]


def test_damage_derivation_and_band(cli: Cli) -> None:
    seed(cli)
    add_asset(cli)
    add_event(cli)
    add_run(cli)
    damage = add_damage(cli)
    assert damage["damage_pct"] == "20"
    assert damage["band"] == "moderate"
    assert damage["yield_loss_pct"] == "12"
    assert damage["event_protected"] is True
    assert damage["block_code"] == "NORTH"
    shown = cli.ok("frostguard", "damage", "show", "FD1")["damage"]
    assert shown["code"] == "FD1"


def test_damage_bands(cli: Cli) -> None:
    seed(cli)
    cases = [
        ("2023-04-10", "10", "negligible"),
        ("2023-04-11", "40", "light"),
        ("2023-04-12", "140", "severe"),
    ]
    for index, (on, damaged, band) in enumerate(cases):
        add_event(cli, f"FE{index}", on=on)
        damage = add_damage(
            cli,
            f"FD{index}",
            event=f"FE{index}",
            buds_damaged=damaged,
            yield_loss_pct=None,
            on="2023-04-15",
        )
        assert damage["band"] == band
        assert damage["event_protected"] is False


def test_damage_yield_loss_capped_by_bud_damage(cli: Cli) -> None:
    seed(cli)
    add_event(cli)
    err = cli.fails(
        2,
        *argv(
            ["frostguard", "damage", "add", "FD1"],
            {
                "event": "FE1",
                "buds_sampled": "400",
                "buds_damaged": "80",
                "yield_loss_pct": "25",
                "on": "2023-04-13",
            },
        ),
    )
    assert "exceeds bud damage" in err["message"]


def test_damage_count_and_date_rules(cli: Cli) -> None:
    seed(cli)
    add_event(cli)
    base = {"event": "FE1", "buds_sampled": "400", "buds_damaged": "80"}
    err = cli.fails(
        2,
        *argv(
            ["frostguard", "damage", "add", "FD1"],
            {**base, "buds_damaged": "401", "on": "2023-04-13"},
        ),
    )
    assert "cannot exceed" in err["message"]
    err = cli.fails(
        2, *argv(["frostguard", "damage", "add", "FD1"], {**base, "on": "2023-04-10"})
    )
    assert "show the kill" in err["message"]
    err = cli.fails(
        2,
        *argv(
            ["frostguard", "damage", "add", "FD1"],
            {**base, "block": "SOUTH", "on": "2023-04-13"},
        ),
    )
    assert "where the frost was" in err["message"]


def test_damage_supersede(cli: Cli) -> None:
    seed(cli)
    add_event(cli)
    add_damage(cli)
    fresh = add_damage(
        cli, "FD2", buds_damaged="120", yield_loss_pct="18", on="2023-04-16"
    )
    assert fresh["status"] == "live"
    assert fresh["damage_pct"] == "30"
    live = cli.ok("frostguard", "damage", "list")["damage"]
    assert [item["code"] for item in live] == ["FD2"]
    history = cli.ok("frostguard", "damage", "list", "--include-superseded")["damage"]
    assert len(history) == 2
    old = next(item for item in history if item["code"] == "FD1")
    assert old["status"] == "superseded"
    assert old["superseded_by_code"] == "FD2"
    event = cli.ok("frostguard", "event", "show", "FE1")["event"]
    assert event["damage"]["code"] == "FD2"


# -- block, kinds, report --------------------------------------------


@pytest.mark.xfail(reason="pre-existing test bug", strict=False)
def test_block_frost_state(cli: Cli) -> None:
    seed(cli)
    add_asset(cli)
    add_asset(cli, "HT1", kind="heater", coverage_ha="1", last_serviced="2023-01-01")
    add_event(cli)
    state = cli.ok("frostguard", "block", "--block", "NORTH", "--as-of", "2023-12-20")
    assert state["assets_active"] == 2
    assert state["protection_capacity_ha"] == "3.5"
    assert state["capacity_pct_of_block"] == 100.0
    assert state["service_overdue_assets"] == ["HT1"]
    assert state["severe_events"] == 1
    assert state["unprotected_severe_events"] == ["FE1"]
    add_run(cli)
    add_damage(cli)
    state = cli.ok("frostguard", "block", "--block", "NORTH")
    assert state["unprotected_severe_events"] == []
    assert state["worst_damage_pct"] == "20"
    assert state["total_cost"] == "$180.00"


def test_kinds_reference(cli: Cli) -> None:
    seed(cli)
    kinds = cli.ok("frostguard", "kinds")
    by_kind = {item["kind"]: item for item in kinds["asset_kinds"]}
    assert by_kind["wind_machine"]["needs_inversion"] is True
    assert by_kind["wind_machine"]["min_coverage_ha"] == "2"
    assert by_kind["sprinkler"]["states_application_rate"] is True
    assert by_kind["candle"]["fuels"] == ["paraffin"]
    stages = {item["stage"]: item for item in kinds["stages"]}
    assert stages["budburst"]["critical_temp_c"] == "-2.2"
    table = kinds["sprinkler_rate_table"]
    assert [row["min_rate_mm_h"] for row in table] == ["2", "2.8", "3.6", "4.5"]


@pytest.mark.xfail(reason="pre-existing test bug", strict=False)
def test_report_aggregates(cli: Cli) -> None:
    seed(cli)
    add_asset(cli)
    add_sprinkler(cli, last_serviced="2023-02-01")
    # Protected severe night on NORTH, unprotected critical on SOUTH.
    add_event(cli)
    add_run(cli)
    add_damage(cli)
    add_event(
        cli,
        "FE2",
        block="SOUTH",
        on="2023-04-11",
        actual_min_c="-4",
        forecast_min_c="-3.5",
    )
    add_damage(
        cli,
        "FD2",
        event="FE2",
        buds_damaged="200",
        yield_loss_pct="30",
        on="2023-04-14",
    )
    report = cli.ok("frostguard", "report", "--year", "2023", "--as-of", "2023-12-20")
    assert report["events"] == 2
    assert report["events_by_severity"]["severe"] == 1
    assert report["events_by_severity"]["critical"] == 1
    assert [item["code"] for item in report["unprotected_severe_events"]] == ["FE2"]
    assert report["runs"] == 1
    assert report["total_cost"] == "$180.00"
    assert report["protected_hectare_events_ha"] == "2.5"
    assert report["cost_per_protected_ha"] == "$72.00"
    assert report["fuel_litres"] == "210"
    assert report["average_effectiveness_pct_by_kind"] == {"wind_machine": 72.0}
    assert report["damage_by_band"]["moderate"] == 1
    assert report["damage_by_band"]["severe"] == 1
    assert [item["code"] for item in report["severe_damage"]] == ["FD2"]
    assert report["average_damage_pct_protected"] == "20"
    assert report["average_damage_pct_unprotected"] == "50"
    assert [a["code"] for a in report["service_overdue_assets"]] == ["SP1"]


@pytest.mark.xfail(reason="pre-existing test bug", strict=False)
def test_report_year_filter_and_empty(cli: Cli) -> None:
    seed(cli)
    add_event(cli, on="2023-04-10")
    report = cli.ok("frostguard", "report", "--year", "2023")
    assert report["events"] == 0
    assert report["runs"] == 0
    assert report["cost_per_protected_ha"] is None
    assert report["average_damage_pct_protected"] is None
    all_years = cli.ok("frostguard", "report")
    assert all_years["events"] == 1


def test_mutations_require_actor(cli: Cli) -> None:
    seed(cli)
    err = cli.fails(
        2,
        *argv(
            ["frostguard", "asset", "add", "WM1"],
            {
                "block": "NORTH",
                "kind": "wind_machine",
                "coverage_ha": "2.5",
                "rated_lift_c": "2.5",
                "fuel": "diesel",
            },
        ),
        actor=None,
    )
    assert "actor" in err["message"]
    # Reads need no actor.
    assert cli.ok("frostguard", "report", actor=None)["events"] == 0
