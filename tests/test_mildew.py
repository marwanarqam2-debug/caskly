"""Mildew forecasting: 10:10:24, wetness table, powdery index."""

from __future__ import annotations

from datetime import date, timedelta
from typing import Any

from helpers import Cli

from caskly.mildew import (
    WeatherDay,
    expected_symptoms_on,
    incubation_state,
    powdery_walk,
    primary_conditions,
    risk_band,
    secondary_conditions,
    secondary_wetness_needed,
)


def seeded(cli: Cli) -> Cli:
    cli.seed_vineyard()
    return cli


def weather(
    cli: Cli,
    on: str,
    *,
    block: str = "NORTH",
    temp_min: str = "15",
    temp_max: str = "25",
    rain: str = "0",
    wetness: str = "0",
    rh: str = "60",
    warm: str = "0",
) -> dict[str, Any]:
    return cli.ok(
        "mildew",
        "weather-add",
        "--block",
        block,
        "--on",
        on,
        "--temp-min",
        temp_min,
        "--temp-max",
        temp_max,
        "--rain-mm",
        rain,
        "--leaf-wetness-h",
        wetness,
        "--rh-pct",
        rh,
        "--warm-hours",
        warm,
    )["weather"]


def raw_weather(on: str, block: str = "NORTH", **over: str) -> tuple[str, ...]:
    fields = {
        "--temp-min": "10",
        "--temp-max": "20",
        "--rain-mm": "0",
        "--leaf-wetness-h": "0",
        "--rh-pct": "60",
    }
    fields.update(over)
    argv = ["mildew", "weather-add", "--block", block, "--on", on]
    for flag, value in fields.items():
        argv += [flag, value]
    return tuple(argv)


def primary_day(cli: Cli, on: str, block: str = "NORTH") -> dict[str, Any]:
    return weather(
        cli, on, block=block, temp_min="10", temp_max="20", rain="10", rh="90"
    )


def warm_days(cli: Cli, start: date, count: int) -> None:
    """Mean-20C days: exactly 100 deci-degree-days of incubation."""
    for offset in range(count):
        weather(cli, (start + timedelta(days=offset)).isoformat())


def assess(
    cli: Cli, start: str, end: str, as_of: str | None = None, block: str = "NORTH"
) -> dict[str, Any]:
    argv = ["mildew", "assess", "--block", block, "--from", start, "--to", end]
    if as_of:
        argv += ["--as-of", as_of]
    return cli.ok(*argv)


def day(
    on: date,
    temp_min: int = 180,
    temp_max: int = 280,
    rain: int = 0,
    wetness: int = 0,
    warm: int = 60,
) -> WeatherDay:
    return WeatherDay(on, temp_min, temp_max, rain, wetness, 70, warm)


def test_downy_rules_pure() -> None:
    base = date(2026, 5, 1)
    # 10:10:24 boundaries are inclusive on both legs.
    assert primary_conditions(day(base, temp_min=100, rain=100))
    assert not primary_conditions(day(base, temp_min=99, rain=100))
    assert not primary_conditions(day(base, temp_min=100, rain=99))
    # Wetness table edges, deci-C mean to deci-hours needed.
    assert secondary_wetness_needed(99) is None
    assert secondary_wetness_needed(100) == 120
    assert secondary_wetness_needed(129) == 120
    assert secondary_wetness_needed(130) == 90
    assert secondary_wetness_needed(209) == 60
    assert secondary_wetness_needed(210) == 50
    assert secondary_wetness_needed(259) == 50
    assert secondary_wetness_needed(260) == 70
    assert secondary_wetness_needed(300) == 70
    assert secondary_wetness_needed(301) is None
    # Mean 20.0C needs exactly 6.0 wet hours.
    assert secondary_conditions(day(base, 160, 240, wetness=60))
    assert not secondary_conditions(day(base, 160, 240, wetness=59))


def test_powdery_walk_pure() -> None:
    start = date(2026, 6, 1)
    days = [day(start + timedelta(days=n)) for n in range(8)]
    walk = powdery_walk(days)
    # Trigger on the third qualifying day, then +20 to the cap.
    assert [entry[1] for entry in walk] == [0, 0, 20, 40, 60, 80, 100, 100]
    assert walk[2][2] is True
    # A quiet day decays by 10; two in a row lose the trigger.
    quiet = [day(start + timedelta(days=n), warm=0) for n in range(3, 5)]
    walk = powdery_walk(days[:3] + quiet)
    assert [entry[1] for entry in walk[3:]] == [10, 0]
    assert walk[-1][2] is False
    # 35.0C exactly does not reset; 35.1C does, warm hours or not.
    hot = powdery_walk(days[:3] + [day(start + timedelta(days=3), temp_max=350)])
    assert hot[-1][1] == 40
    hotter = powdery_walk(days[:3] + [day(start + timedelta(days=3), temp_max=351)])
    assert hotter[-1][1:] == (0, False, 0)
    # A missing day breaks the trigger streak.
    gapped = powdery_walk(
        [day(start), day(start + timedelta(days=1)), day(start + timedelta(days=3))]
    )
    assert gapped[-1][1:] == (0, False, 1)
    assert risk_band(30) == "low"
    assert risk_band(40) == "moderate"
    assert risk_band(60) == "high"


def test_incubation_pure() -> None:
    infection = date(2026, 5, 1)
    # Mean 15C on the infection day: 50 deci-DD/day, 20 days out.
    assert expected_symptoms_on(infection, day(infection, 100, 200), "downy") == date(
        2026, 5, 21
    )
    # A cold infection day projects at the floor rate, not never.
    assert expected_symptoms_on(infection, day(infection, 0, 100), "downy") == date(
        2026, 5, 21
    )
    # Ten mean-20C days accumulate exactly the downy threshold.
    days = [day(infection + timedelta(days=n), 150, 250) for n in range(1, 11)]
    status, progress, crossing = incubation_state(
        infection, "downy", days, date(2026, 5, 11)
    )
    assert (status, progress, crossing) == ("symptoms-due", 1000, date(2026, 5, 11))
    # Fourteen days of grace, then expired on the fifteenth.
    assert incubation_state(infection, "downy", days, date(2026, 5, 25))[0] == (
        "symptoms-due"
    )
    assert incubation_state(infection, "downy", days, date(2026, 5, 26))[0] == "expired"
    assert incubation_state(infection, "downy", [], infection)[0] == "forecast"
    assert incubation_state(infection, "downy", [], date(2026, 5, 2))[0] == "incubating"


def test_weather_record_and_errors(cli: Cli) -> None:
    seeded(cli)
    view = primary_day(cli, "2026-05-01")
    assert view["block_code"] == "NORTH"
    assert view["mean_temp_deci_c"] == 150
    assert view["primary_conditions"] is True
    assert view["rain_deci_mm"] == 100
    err = cli.fails(1, *raw_weather("2026-05-01", **{"--rain-mm": "10"}))
    assert err["error"] == "conflict"
    # Max below min, impossible values, unknown block: exit 2.
    cli.fails(2, *raw_weather("2026-05-02", **{"--temp-min": "20", "--temp-max": "10"}))
    cli.fails(2, *raw_weather("2026-05-02", **{"--leaf-wetness-h": "24.1"}))
    err = cli.fails(2, *raw_weather("2026-05-02", block="NOPE"))
    assert err["error"] == "not_found"
    weather(cli, "2026-05-03")
    listed = cli.ok(
        "mildew",
        "weather-list",
        "--block",
        "NORTH",
        "--from",
        "2026-05-03",
        "--to",
        "2026-05-03",
    )["weather"]
    assert [row["observed_on"] for row in listed] == ["2026-05-03"]


def test_primary_lifecycle(cli: Cli) -> None:
    seeded(cli)
    primary_day(cli, "2026-05-01")
    result = assess(cli, "2026-05-01", "2026-05-01")
    event = result["created"][0]
    assert event["code"] == "MIL-NORTH-20260501-DP"
    assert event["kind"] == "primary"
    assert event["status"] == "forecast"
    assert event["expected_symptoms_on"] == "2026-05-21"
    # Nothing to scout yet: confirming a forecast is illegal.
    err = cli.fails(1, "mildew", "event-confirm", event["code"], "--on", "2026-05-01")
    assert err["error"] == "illegal_transition"
    warm_days(cli, date(2026, 5, 2), 4)
    result = assess(cli, "2026-05-02", "2026-05-05")
    assert result["created"] == []
    assert result["advanced"] == [
        {"code": event["code"], "from": "forecast", "to": "incubating"}
    ]
    assert result["open_events"][0]["incubation_progress_deci_dd"] == 400
    assert result["flags"] == ["incubating"]
    warm_days(cli, date(2026, 5, 6), 6)
    result = assess(cli, "2026-05-06", "2026-05-11")
    assert result["advanced"][0]["to"] == "symptoms-due"
    shown = cli.ok("mildew", "event-show", event["code"], "--as-of", "2026-05-11")[
        "event"
    ]
    assert shown["symptoms_due_on"] == "2026-05-11"
    assert shown["incubation_progress_deci_dd"] == 1000
    # A scout visit cannot predate the infection.
    cli.fails(2, "mildew", "event-confirm", event["code"], "--on", "2026-04-30")
    confirmed = cli.ok(
        "mildew",
        "event-confirm",
        event["code"],
        "--on",
        "2026-05-12",
        "--notes",
        "oil spots, row 4",
    )["event"]
    assert confirmed["status"] == "confirmed"
    assert confirmed["scouted_on"] == "2026-05-12"
    cli.fails(1, "mildew", "event-confirm", event["code"], "--on", "2026-05-13")
    cli.fails(1, "mildew", "event-refute", event["code"], "--on", "2026-05-13")


def test_unscouted_event_expires(cli: Cli) -> None:
    seeded(cli)
    primary_day(cli, "2026-05-01")
    warm_days(cli, date(2026, 5, 2), 10)
    result = assess(cli, "2026-05-01", "2026-05-01", as_of="2026-05-25")
    assert result["created"][0]["status"] == "symptoms-due"
    code = result["created"][0]["code"]
    result = assess(cli, "2026-05-01", "2026-05-01", as_of="2026-05-26")
    assert result["advanced"] == [
        {"code": code, "from": "symptoms-due", "to": "expired"}
    ]
    cli.fails(1, "mildew", "event-confirm", code, "--on", "2026-05-26")


def test_secondary_needs_primary_and_coalesces(cli: Cli) -> None:
    seeded(cli)
    cli.ok("block", "add", "SOUTH", "--name", "South Field", "--area-ha", "1.5")
    wet = {"temp_min": "16", "temp_max": "24", "wetness": "6", "rh": "95"}
    # Perfect secondary weather, but no primary yet: no inoculum.
    weather(cli, "2026-05-01", block="SOUTH", **wet)
    primary_day(cli, "2026-05-03", block="SOUTH")
    weather(cli, "2026-05-04", block="SOUTH", **wet)  # same wet spell
    weather(cli, "2026-05-06", block="SOUTH", **wet)
    result = assess(cli, "2026-05-01", "2026-05-06", block="SOUTH")
    assert [(e["kind"], e["infection_on"]) for e in result["created"]] == [
        ("primary", "2026-05-03"),
        ("secondary", "2026-05-06"),
    ]
    assert result["created"][0]["status"] == "incubating"
    assert result["created"][1]["status"] == "forecast"
    # Re-assessing the same range raises nothing twice.
    assert assess(cli, "2026-05-01", "2026-05-06", block="SOUTH")["created"] == []


def test_powdery_index_and_event(cli: Cli) -> None:
    seeded(cli)
    for offset in range(5):
        weather(
            cli,
            (date(2026, 6, 1) + timedelta(days=offset)).isoformat(),
            temp_min="18",
            temp_max="28",
            rh="70",
            warm="6",
        )
    index = cli.ok("mildew", "index", "--block", "NORTH", "--as-of", "2026-06-03")
    assert index["index"] == 20
    assert index["triggered"] is True
    assert index["band"] == "low"
    result = assess(cli, "2026-06-01", "2026-06-05")
    event = result["created"][0]
    assert event["disease"] == "powdery"
    assert event["kind"] == "index"
    assert event["risk_index"] == 60
    assert event["infection_on"] == "2026-06-05"
    # Mean 23C, 130 deci-DD/day against 700: six days out.
    assert event["expected_symptoms_on"] == "2026-06-11"
    assert result["powdery_index"] == 60
    assert result["flags"] == ["powdery-high"]
    # One day over 35C and the index is gone.
    hot = weather(cli, "2026-06-06", temp_min="25", temp_max="35.1", rh="70", warm="6")
    assert hot["powdery_qualifying"] is False
    index = cli.ok("mildew", "index", "--block", "NORTH", "--as-of", "2026-06-06")
    assert index["index"] == 0
    assert index["triggered"] is False
    assert index["qualifying_days_to_trigger"] == 3


def test_refuted_primary_allows_a_new_one(cli: Cli) -> None:
    seeded(cli)
    primary_day(cli, "2026-05-01")
    weather(cli, "2026-05-02")
    result = assess(cli, "2026-05-01", "2026-05-02")
    code = result["created"][0]["code"]
    assert result["created"][0]["status"] == "incubating"
    refuted = cli.ok("mildew", "event-refute", code, "--on", "2026-05-03")["event"]
    assert refuted["status"] == "refuted"
    primary_day(cli, "2026-05-10")
    result = assess(cli, "2026-05-10", "2026-05-10")
    assert result["created"][0]["kind"] == "primary"
    assert result["created"][0]["code"] == "MIL-NORTH-20260510-DP"
    events = cli.ok("mildew", "events", "--disease", "downy")["events"]
    assert [event["status"] for event in events] == ["refuted", "forecast"]


def test_report_flags_and_season(cli: Cli) -> None:
    seeded(cli)
    primary_day(cli, "2026-05-01")
    for offset in range(5):
        weather(
            cli,
            (date(2026, 5, 2) + timedelta(days=offset)).isoformat(),
            temp_min="18",
            temp_max="28",
            rh="70",
            warm="6",
        )
    assess(cli, "2026-05-01", "2026-05-06")
    report = cli.ok("mildew", "report", "--as-of", "2026-05-06")
    assert report["flagged_blocks"] == ["NORTH"]
    block = report["blocks"][0]
    assert block["powdery_index"] == 60
    assert block["incubating"] == 1
    assert block["flags"] == ["incubating", "powdery-high"]
    assert report["season"]["events"] == 2
    assert report["season"]["downy"] == 1
    assert report["season"]["powdery"] == 1
    assert report["season"]["confirmed"] == 0


def test_filters_kinds_and_assess_errors(cli: Cli) -> None:
    seeded(cli)
    # No weather in range, and an inverted range, are unusable.
    cli.fails(
        2,
        "mildew",
        "assess",
        "--block",
        "NORTH",
        "--from",
        "2026-06-01",
        "--to",
        "2026-06-30",
    )
    primary_day(cli, "2026-05-01")
    cli.fails(
        2,
        "mildew",
        "assess",
        "--block",
        "NORTH",
        "--from",
        "2026-05-02",
        "--to",
        "2026-05-01",
    )
    assess(cli, "2026-05-01", "2026-05-01")
    forecasts = cli.ok("mildew", "events", "--status", "forecast")["events"]
    assert [event["kind"] for event in forecasts] == ["primary"]
    assert cli.ok("mildew", "events", "--disease", "powdery")["events"] == []
    err = cli.fails(2, "mildew", "event-show", "MIL-NOPE")
    assert err["error"] == "not_found"
    kinds = cli.ok("mildew", "kinds")
    assert kinds["primary_rain_deci_mm"] == 100
    assert kinds["powdery_high_index"] == 60
    assert kinds["incubation_deci_dd"] == {"downy": 1000, "powdery": 700}
    assert kinds["secondary_wetness_table"][2]["wetness_needed_deci_h"] == 60
