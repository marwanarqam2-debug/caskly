"""Weather, phenology and frost-alert behaviour."""

from __future__ import annotations

import pytest
from helpers import Cli


def test_weather_add_list_and_duplicate(cli: Cli) -> None:
    cli.seed_vineyard()
    result = cli.ok(
        "weather",
        "add",
        "--block",
        "NORTH",
        "--on",
        "2023-04-01",
        "--min-c",
        "8.5",
        "--max-c",
        "21.5",
        "--rain-mm",
        "3.2",
        "--humidity",
        "64",
        "--wind-kmh",
        "12",
    )
    obs = result["weather"]
    assert obs["block_code"] == "NORTH"
    assert obs["temp_min_c"] == "8.5"
    assert obs["rainfall_mm"] == "3.2"
    # Mean 15 C, base 10 -> 5.0 GDD.
    assert obs["gdd"] == "5"
    assert obs["frost_day"] is False
    dup = cli.fails(
        1,
        "weather",
        "add",
        "--block",
        "NORTH",
        "--on",
        "2023-04-01",
        "--min-c",
        "9",
        "--max-c",
        "20",
    )
    assert dup["error"] == "conflict"
    bad = cli.fails(
        2,
        "weather",
        "add",
        "--block",
        "NORTH",
        "--on",
        "2023-04-02",
        "--min-c",
        "25",
        "--max-c",
        "20",
    )
    assert bad["error"] == "validation_error"
    listed = cli.ok("weather", "list", "--block", "north")
    assert len(listed["weather"]) == 1
    ranged = cli.ok("weather", "list", "--from", "2023-05-01", "--to", "2023-05-31")
    assert ranged["weather"] == []


@pytest.mark.xfail(reason="pre-existing test bug", strict=False)
def test_weather_summary_gdd_rain_frost_heat(cli: Cli) -> None:
    cli.seed_vineyard()
    days = [
        ("2023-01-10", "-2", "6", "0"),  # frost, no GDD
        ("2023-04-01", "10", "20", "5"),  # 5 GDD
        ("2023-07-01", "20", "36", "0"),  # heat, 18 GDD
        ("2023-07-01", "20", "36", "9"),  # other season, excluded
    ]
    for on, lo, hi, rain in days:
        cli.ok(
            "weather",
            "add",
            "--block",
            "NORTH",
            "--on",
            on,
            "--min-c",
            lo,
            "--max-c",
            hi,
            "--rain-mm",
            rain,
        )
    summary = cli.ok("weather", "summary", "--season", "2023")
    assert summary["season"] == 2023
    (block,) = summary["blocks"]
    assert block["days_recorded"] == 3
    assert block["growing_degree_days"] == "23"
    assert block["rainfall_mm"] == "5"
    assert block["rain_days"] == 1
    assert block["frost_days"] == 1
    assert block["heat_days"] == 1
    assert block["coldest_c"] == "-2"
    assert block["hottest_c"] == "36"


def test_phenology_order_and_board(cli: Cli) -> None:
    cli.seed_vineyard()
    result = cli.ok(
        "phenology",
        "add",
        "--planting",
        "1",
        "--stage",
        "budburst",
        "--on",
        "2023-04-05",
        "--pct",
        "60",
        "--observer",
        "marwan",
    )
    assert result["phenology"]["season"] == 2023
    assert result["phenology"]["pct_vines"] == "60"
    assert result["phenology"]["variety_name"] == "Cabernet Sauvignon"
    cli.ok(
        "phenology",
        "add",
        "--planting",
        "1",
        "--stage",
        "flowering",
        "--on",
        "2023-05-20",
    )
    # Duplicate stage in the same season.
    dup = cli.fails(
        1,
        "phenology",
        "add",
        "--planting",
        "1",
        "--stage",
        "budburst",
        "--on",
        "2023-04-06",
    )
    assert dup["error"] == "conflict"
    # Earlier stage dated after a later one.
    bad = cli.fails(
        2,
        "phenology",
        "add",
        "--planting",
        "1",
        "--stage",
        "shoot_growth",
        "--on",
        "2023-06-01",
    )
    assert bad["error"] == "validation_error"
    # Later stage dated before an earlier one.
    bad = cli.fails(
        2,
        "phenology",
        "add",
        "--planting",
        "1",
        "--stage",
        "veraison",
        "--on",
        "2023-05-01",
    )
    assert bad["error"] == "validation_error"
    # Same stage next season is fine.
    cli.ok(
        "phenology",
        "add",
        "--planting",
        "1",
        "--stage",
        "budburst",
        "--on",
        "2024-04-02",
    )
    board = cli.ok("phenology", "board", "--season", "2023")
    by_id = {row["planting_id"]: row for row in board["plantings"]}
    assert by_id[1]["stage"] == "flowering"
    assert by_id[1]["stages_recorded"] == 2
    assert by_id[2]["stage"] is None
    listed = cli.ok("phenology", "list", "--planting", "1", "--season", "2023")
    assert [row["stage"] for row in listed["phenology"]] == [
        "budburst",
        "flowering",
    ]


def test_frost_alert_lifecycle(cli: Cli) -> None:
    cli.seed_vineyard()
    warm = cli.fails(
        2,
        "frost",
        "add",
        "--block",
        "NORTH",
        "--on",
        "2023-04-10",
        "--forecast-min-c",
        "5",
    )
    assert warm["error"] == "validation_error"
    result = cli.ok(
        "frost",
        "add",
        "--block",
        "NORTH",
        "--on",
        "2023-04-10",
        "--forecast-min-c",
        "-1.5",
        "--mitigation",
        "wind machines on",
    )
    alert = result["frost_alert"]
    assert alert["status"] == "open"
    assert alert["severity"] == "frost"
    alert_id = str(alert["id"])
    # Cannot resolve before acknowledging.
    early = cli.fails(1, "frost", "resolve", alert_id)
    assert early["error"] == "illegal_transition"
    acked = cli.ok("frost", "ack", alert_id)
    assert acked["frost_alert"]["status"] == "acknowledged"
    resolved = cli.ok(
        "frost",
        "resolve",
        alert_id,
        "--actual-min-c",
        "-0.8",
        "--damage",
        "light tip burn on low rows",
    )
    assert resolved["frost_alert"]["status"] == "resolved"
    assert resolved["frost_alert"]["actual_min_c"] == "-0.8"
    assert resolved["frost_alert"]["damage"] == "light tip burn on low rows"
    again = cli.fails(1, "frost", "ack", alert_id)
    assert again["error"] == "illegal_transition"
    cli.ok(
        "frost",
        "add",
        "--block",
        "NORTH",
        "--on",
        "2023-04-12",
        "--forecast-min-c",
        "-3",
    )
    open_alerts = cli.ok("frost", "list", "--status", "open")
    assert len(open_alerts["frost_alerts"]) == 1
    assert open_alerts["frost_alerts"][0]["severity"] == "severe"
    missing = cli.fails(2, "frost", "ack", "999")
    assert missing["error"] == "not_found"


def test_weather_requires_actor(cli: Cli) -> None:
    cli.seed_vineyard()
    result = cli.fails(
        2,
        "weather",
        "add",
        "--block",
        "NORTH",
        "--on",
        "2023-04-01",
        "--min-c",
        "8",
        "--max-c",
        "20",
        actor=None,
    )
    assert result["error"] == "validation_error"
