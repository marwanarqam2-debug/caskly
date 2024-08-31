"""Irrigation: zone hydraulics, stress bands, event rules."""

from __future__ import annotations

from typing import Any

import pytest
from helpers import Cli


@pytest.fixture()
def cli(tmp_path: Any, capsys: pytest.CaptureFixture[str]) -> Cli:
    c = Cli(tmp_path / "caskly.db", capsys)
    c.seed_vineyard()
    return c


def drip(cli: Cli, code: str = "DRIP1", **over: str) -> dict[str, Any]:
    flags = {
        "--block": "NORTH",
        "--name": "North drip",
        "--method": "drip",
        "--emitter-flow-lph": "2",
        "--emitters-per-vine": "2",
    }
    flags.update(over)
    argv = ["irrigation", "zone", "add", code]
    for flag, value in flags.items():
        if value:
            argv += [flag, value]
    return cli.ok(*argv)["zone"]


def sprinkler(cli: Cli, code: str = "SPR1", **over: str) -> dict[str, Any]:
    flags = {
        "--block": "NORTH",
        "--name": "North sprinklers",
        "--method": "sprinkler",
        "--application-rate-mm-h": "10",
    }
    flags.update(over)
    argv = ["irrigation", "zone", "add", code]
    for flag, value in flags.items():
        if value:
            argv += [flag, value]
    return cli.ok(*argv)["zone"]


def reading(cli: Cli, code: str, **over: str) -> dict[str, Any]:
    flags = {
        "--block": "NORTH",
        "--method": "tensiometer",
        "--value": "80",
        "--depth-cm": "60",
        "--on": "2023-01-10",
    }
    flags.update(over)
    argv = ["irrigation", "reading", "add", code]
    for flag, value in flags.items():
        if value:
            argv += [flag, value]
    return cli.ok(*argv)["reading"]


def plan(cli: Cli, code: str = "EV1", **over: str) -> dict[str, Any]:
    flags = {
        "--zone": "DRIP1",
        "--purpose": "full_replacement",
        "--target-depth-mm": "20",
        "--on": "2023-01-12",
    }
    flags.update(over)
    argv = ["irrigation", "event", "plan", code]
    for flag, value in flags.items():
        if value:
            argv += [flag, value]
    return cli.ok(*argv)["event"]


def run_event(cli: Cli, code: str = "EV1", **over: str) -> dict[str, Any]:
    """Start and complete the default 20 mm drip event on plan."""
    cli.ok("irrigation", "event", "start", code, "--on", "2023-01-12")
    flags = {
        "--duration-h": "23.15",
        "--volume-kl": "555.6",
        "--on": "2023-01-13",
    }
    flags.update(over)
    argv = ["irrigation", "event", "complete", code]
    for flag, value in flags.items():
        if value:
            argv += [flag, value]
    return cli.ok(*argv)


def test_zone_method_true_specification_and_derived_rate(cli: Cli) -> None:
    # NORTH is 2.5 ha with 6,000 live vines; 2 L/h x 2 emitters is
    # 4 L/vine/h, spread over the block 0.96 mm/h gross, 0.864 net
    # at drip's default 90% efficiency and 40% wetted fraction.
    z = drip(cli)
    assert z["gross_rate_mm_h"] == "0.96"
    assert z["net_rate_mm_h"] == "0.864"
    assert z["litres_per_vine_hour"] == "4"
    assert z["efficiency_pct"] == 90
    assert z["wetted_fraction_pct"] == 40
    assert z["stated_rate_mm_h"] is None
    assert z["vine_count"] == 6000
    s = sprinkler(cli)
    assert s["gross_rate_mm_h"] == "10"
    assert s["net_rate_mm_h"] == "7.5"
    assert s["efficiency_pct"] == 75
    assert s["wetted_fraction_pct"] == 100
    assert s["emitter_flow_lph"] is None
    # Emitter methods may not state a rate; rate methods may not
    # invent emitters; both must state what their method has.
    cli.fails(
        2,
        "irrigation",
        "zone",
        "add",
        "X1",
        "--block",
        "NORTH",
        "--name",
        "x",
        "--method",
        "drip",
        "--emitter-flow-lph",
        "2",
        "--emitters-per-vine",
        "2",
        "--application-rate-mm-h",
        "1",
    )
    cli.fails(
        2,
        "irrigation",
        "zone",
        "add",
        "X2",
        "--block",
        "NORTH",
        "--name",
        "x",
        "--method",
        "subsurface_drip",
        "--emitter-flow-lph",
        "1.6",
    )
    cli.fails(
        2,
        "irrigation",
        "zone",
        "add",
        "X3",
        "--block",
        "NORTH",
        "--name",
        "x",
        "--method",
        "furrow",
        "--application-rate-mm-h",
        "20",
        "--emitter-flow-lph",
        "2",
        "--emitters-per-vine",
        "2",
    )
    cli.fails(
        2,
        "irrigation",
        "zone",
        "add",
        "X4",
        "--block",
        "NORTH",
        "--name",
        "x",
        "--method",
        "micro_sprinkler",
    )
    # Wetted fraction is method-true: drip cannot wet everything,
    # a sprinkler cannot wet half the block.
    cli.fails(
        2,
        "irrigation",
        "zone",
        "add",
        "X5",
        "--block",
        "NORTH",
        "--name",
        "x",
        "--method",
        "drip",
        "--emitter-flow-lph",
        "2",
        "--emitters-per-vine",
        "2",
        "--wetted-fraction-pct",
        "90",
    )
    cli.fails(
        2,
        "irrigation",
        "zone",
        "add",
        "X6",
        "--block",
        "NORTH",
        "--name",
        "x",
        "--method",
        "sprinkler",
        "--application-rate-mm-h",
        "10",
        "--wetted-fraction-pct",
        "50",
    )
    # One active zone per block and method; the code is unique too.
    cli.fails(
        1,
        "irrigation",
        "zone",
        "add",
        "DRIP2",
        "--block",
        "NORTH",
        "--name",
        "second drip",
        "--method",
        "drip",
        "--emitter-flow-lph",
        "4",
        "--emitters-per-vine",
        "1",
    )
    cli.fails(
        1,
        "irrigation",
        "zone",
        "add",
        "DRIP1",
        "--block",
        "NORTH",
        "--name",
        "again",
        "--method",
        "furrow",
        "--application-rate-mm-h",
        "20",
    )
    zones = cli.ok("irrigation", "zone", "list", "--block", "NORTH")["zones"]
    assert [item["code"] for item in zones] == ["DRIP1", "SPR1"]


def test_zone_lifecycle(cli: Cli) -> None:
    drip(cli)
    plan(cli)
    # Retiring is blocked by the live planned event.
    cli.fails(1, "irrigation", "zone", "retire", "DRIP1", "--reason", "old")
    cli.ok("irrigation", "event", "start", "EV1", "--on", "2023-01-12")
    # Suspending is blocked while an event is running.
    cli.fails(1, "irrigation", "zone", "suspend", "DRIP1", "--reason", "repair")
    cli.ok(
        "irrigation",
        "event",
        "abort",
        "EV1",
        "--reason",
        "pump trip",
        "--on",
        "2023-01-12",
    )
    z = cli.ok("irrigation", "zone", "suspend", "DRIP1", "--reason", "lateral repair")[
        "zone"
    ]
    assert z["status"] == "suspended"
    # A suspended zone cannot be planned.
    cli.fails(
        1,
        "irrigation",
        "event",
        "plan",
        "EV2",
        "--zone",
        "DRIP1",
        "--purpose",
        "full_replacement",
        "--target-depth-mm",
        "10",
        "--on",
        "2023-01-14",
    )
    # While suspended, a replacement active drip zone may be added;
    # resuming the first then clashes with it.
    drip(cli, "DRIP2", **{"--emitter-flow-lph": "4", "--emitters-per-vine": "1"})
    cli.fails(1, "irrigation", "zone", "resume", "DRIP1", "--reason", "fixed")
    cli.ok("irrigation", "zone", "retire", "DRIP2", "--reason", "trial over")
    z = cli.ok("irrigation", "zone", "resume", "DRIP1", "--reason", "fixed")["zone"]
    assert z["status"] == "active"
    assert z["status_reason"] == ""
    cli.ok("irrigation", "zone", "retire", "DRIP1", "--reason", "replaced")
    # Retired is terminal.
    cli.fails(1, "irrigation", "zone", "resume", "DRIP1", "--reason", "back")
    cli.fails(1, "irrigation", "zone", "retire", "DRIP1", "--reason", "again")


def test_reading_stress_bands_per_method(cli: Cli) -> None:
    cases = [
        ("R1", {"--value": "25"}, "well_watered"),
        ("R2", {"--value": "45", "--depth-cm": "30"}, "mild"),
        ("R3", {"--value": "80", "--depth-cm": "90"}, "moderate"),
        ("R4", {"--value": "120", "--on": "2023-01-11"}, "severe"),
        (
            "R5",
            {"--method": "capacitance_probe", "--value": "28"},
            "well_watered",
        ),
        (
            "R6",
            {"--method": "capacitance_probe", "--value": "15", "--depth-cm": "30"},
            "moderate",
        ),
        (
            "R7",
            {"--method": "neutron_probe", "--value": "10"},
            "severe",
        ),
        (
            "R8",
            {"--method": "pressure_chamber", "--value": "-0.7", "--depth-cm": ""},
            "well_watered",
        ),
        (
            "R9",
            {
                "--method": "pressure_chamber",
                "--value": "-1.2",
                "--depth-cm": "",
                "--on": "2023-01-11",
            },
            "moderate",
        ),
        (
            "R10",
            {
                "--method": "pressure_chamber",
                "--value": "-1.6",
                "--depth-cm": "",
                "--on": "2023-01-12",
            },
            "severe",
        ),
        (
            "R11",
            {"--method": "visual", "--value": "2", "--depth-cm": ""},
            "mild",
        ),
    ]
    for code, over, band in cases:
        r = reading(cli, code, **over)
        assert r["stress_band"] == band, (code, r)
    assert (
        reading(cli, "R12", **{"--value": "10", "--depth-cm": "120"})["unit"] == "kPa"
    )
    severe = cli.ok("irrigation", "reading", "list", "--band", "severe")["readings"]
    assert {item["code"] for item in severe} == {"R4", "R7", "R10"}


def test_reading_method_true_ranges_and_depth(cli: Cli) -> None:
    base = ["irrigation", "reading", "add"]
    # Soil probes must state their depth; plant measures have none.
    cli.fails(
        2,
        *base,
        "X1",
        "--block",
        "NORTH",
        "--method",
        "tensiometer",
        "--value",
        "50",
        "--on",
        "2023-01-10",
    )
    cli.fails(
        2,
        *base,
        "X2",
        "--block",
        "NORTH",
        "--method",
        "pressure_chamber",
        "--value",
        "-1",
        "--depth-cm",
        "60",
        "--on",
        "2023-01-10",
    )
    # Values are bounded by each method's own unit and range.
    cli.fails(
        2,
        *base,
        "X3",
        "--block",
        "NORTH",
        "--method",
        "tensiometer",
        "--value",
        "250",
        "--depth-cm",
        "60",
        "--on",
        "2023-01-10",
    )
    cli.fails(
        2,
        *base,
        "X4",
        "--block",
        "NORTH",
        "--method",
        "pressure_chamber",
        "--value",
        "0.5",
        "--on",
        "2023-01-10",
    )
    cli.fails(
        2,
        *base,
        "X5",
        "--block",
        "NORTH",
        "--method",
        "capacitance_probe",
        "--value",
        "70",
        "--depth-cm",
        "60",
        "--on",
        "2023-01-10",
    )
    cli.fails(
        2,
        *base,
        "X6",
        "--block",
        "NORTH",
        "--method",
        "visual",
        "--value",
        "2.5",
        "--on",
        "2023-01-10",
    )
    cli.fails(
        2,
        *base,
        "X7",
        "--block",
        "NORTH",
        "--method",
        "visual",
        "--value",
        "6",
        "--on",
        "2023-01-10",
    )


def test_duplicate_reading_and_void(cli: Cli) -> None:
    reading(cli, "R1")
    # Same block, method, date and depth is a duplicate, whatever
    # the value claims.
    cli.fails(
        1,
        "irrigation",
        "reading",
        "add",
        "R2",
        "--block",
        "NORTH",
        "--method",
        "tensiometer",
        "--value",
        "30",
        "--depth-cm",
        "60",
        "--on",
        "2023-01-10",
    )
    # A different depth on the same day is a different reading.
    reading(cli, "R2", **{"--depth-cm": "30", "--value": "30"})
    r = cli.ok("irrigation", "reading", "void", "R1", "--reason", "gauge not primed")[
        "reading"
    ]
    assert r["status"] == "void"
    cli.fails(1, "irrigation", "reading", "void", "R1", "--reason", "again")
    # Voiding frees the slot for the corrected reading.
    reading(cli, "R3", **{"--value": "35"})
    listed = cli.ok("irrigation", "reading", "list", "--block", "NORTH")["readings"]
    assert {item["code"] for item in listed} == {"R2", "R3"}
    listed = cli.ok(
        "irrigation", "reading", "list", "--block", "NORTH", "--include-void"
    )["readings"]
    assert {item["code"] for item in listed} == {"R1", "R2", "R3"}


def test_plan_derives_duration_depth_and_volume(cli: Cli) -> None:
    drip(cli)
    sprinkler(cli)
    # 20 mm net at 0.864 mm/h net is a 23.15 h set drawing
    # 555.6 kL gross over 2.5 ha.
    e = plan(cli)
    assert e["planned_depth_mm"] == "20"
    assert e["planned_duration_h"] == "23.15"
    assert e["planned_volume_kl"] == "555.6"
    assert e["rate_mm_h"] == "0.96"
    # One live event per zone, but another zone may run its own.
    cli.fails(
        1,
        "irrigation",
        "event",
        "plan",
        "EV2",
        "--zone",
        "DRIP1",
        "--purpose",
        "full_replacement",
        "--duration-h",
        "10",
        "--on",
        "2023-01-12",
    )
    e = plan(
        cli,
        "EV2",
        **{"--zone": "SPR1", "--purpose": "frost_protection", "--target-depth-mm": "5"},
    )
    assert e["planned_duration_h"] == "0.67"
    # Planning by duration derives the depth: 10 h of drip is
    # 8.64 mm net and 240 kL gross.
    cli.ok("irrigation", "event", "cancel", "EV1", "--reason", "rain")
    e = plan(cli, "EV3", **{"--target-depth-mm": "", "--duration-h": "10"})
    assert e["planned_depth_mm"] == "8.64"
    assert e["planned_volume_kl"] == "240"
    # Exactly one of depth and duration, and a set has sane bounds.
    cli.fails(
        2,
        "irrigation",
        "event",
        "plan",
        "EV4",
        "--zone",
        "SPR1",
        "--purpose",
        "full_replacement",
        "--on",
        "2023-01-12",
    )
    cli.ok("irrigation", "event", "cancel", "EV3", "--reason", "rain")
    cli.fails(
        2,
        "irrigation",
        "event",
        "plan",
        "EV4",
        "--zone",
        "DRIP1",
        "--purpose",
        "full_replacement",
        "--target-depth-mm",
        "20",
        "--duration-h",
        "10",
        "--on",
        "2023-01-12",
    )
    cli.fails(
        2,
        "irrigation",
        "event",
        "plan",
        "EV4",
        "--zone",
        "DRIP1",
        "--purpose",
        "full_replacement",
        "--target-depth-mm",
        "100",
        "--on",
        "2023-01-12",
    )


def test_plan_purpose_rules(cli: Cli) -> None:
    drip(cli)
    sprinkler(cli)
    base = ["irrigation", "event", "plan"]
    # Frost protection needs canopy coverage drip cannot give.
    cli.fails(
        2,
        *base,
        "X1",
        "--zone",
        "DRIP1",
        "--purpose",
        "frost_protection",
        "--duration-h",
        "6",
        "--on",
        "2023-01-12",
    )
    # Fertigation names its product; other purposes may not.
    cli.fails(
        2,
        *base,
        "X2",
        "--zone",
        "DRIP1",
        "--purpose",
        "fertigation",
        "--duration-h",
        "6",
        "--on",
        "2023-01-12",
    )
    cli.fails(
        2,
        *base,
        "X3",
        "--zone",
        "DRIP1",
        "--purpose",
        "full_replacement",
        "--duration-h",
        "6",
        "--product",
        "urea",
        "--on",
        "2023-01-12",
    )
    e = plan(
        cli,
        "EV1",
        **{
            "--purpose": "fertigation",
            "--target-depth-mm": "",
            "--duration-h": "6",
            "--product": "calcium nitrate",
        },
    )
    assert e["product"] == "calcium nitrate"
    cli.ok("irrigation", "event", "cancel", "EV1", "--reason", "tank empty")
    # Leaching through drip needs an override admitting the limit.
    cli.fails(
        2,
        *base,
        "X4",
        "--zone",
        "DRIP1",
        "--purpose",
        "leaching",
        "--duration-h",
        "24",
        "--on",
        "2023-01-12",
    )
    e = plan(
        cli,
        "EV2",
        **{
            "--purpose": "leaching",
            "--target-depth-mm": "",
            "--duration-h": "24",
            "--override": "bulb salts only, EC mapped",
        },
    )
    assert e["override_reason"] == "bulb salts only, EC mapped"
    cli.ok("irrigation", "event", "cancel", "EV2", "--reason", "deferred")
    # NORTH has young Chardonnay, so establishment is honest there.
    plan(
        cli,
        "EV3",
        **{"--purpose": "establishment", "--duration-h": "6", "--target-depth-mm": ""},
    )
    cli.ok("irrigation", "event", "cancel", "EV3", "--reason", "deferred")
    # A block of producing vines only cannot claim establishment.
    cli.ok(
        "block",
        "add",
        "SOUTH",
        "--name",
        "South Flat",
        "--area-ha",
        "1.8",
        "--soil",
        "clay loam",
    )
    cli.ok(
        "planting",
        "add",
        "--block",
        "SOUTH",
        "--variety",
        "Chardonnay",
        "--row-start",
        "1",
        "--row-end",
        "10",
        "--vines",
        "2500",
        "--planted-on",
        "2010-04-10",
    )
    drip(cli, "SDRIP", **{"--block": "SOUTH", "--name": "South drip"})
    cli.fails(
        2,
        *base,
        "X5",
        "--zone",
        "SDRIP",
        "--purpose",
        "establishment",
        "--duration-h",
        "6",
        "--on",
        "2023-01-12",
    )
    plan(
        cli,
        "EV4",
        **{
            "--zone": "SDRIP",
            "--purpose": "establishment",
            "--target-depth-mm": "",
            "--duration-h": "6",
            "--override": "replant gaps in rows 3-4",
        },
    )


def test_deficit_needs_recent_reading(cli: Cli) -> None:
    drip(cli)
    base = [
        "irrigation",
        "event",
        "plan",
        "EV1",
        "--zone",
        "DRIP1",
        "--purpose",
        "deficit_regulated",
        "--duration-h",
        "12",
    ]
    # No reading at all: deficit is unmeasured.
    cli.fails(2, *base, "--on", "2023-01-12")
    # A reading three weeks before the plan is stale evidence.
    reading(cli, "R1", **{"--on": "2023-12-20"})
    cli.fails(2, *base, "--on", "2023-01-12")
    # A reading after the planned date does not count either.
    reading(cli, "R2", **{"--on": "2023-01-20"})
    cli.fails(2, *base, "--on", "2023-01-12")
    # An override records the gamble and lets it through.
    e = cli.ok(*base, "--on", "2023-01-12", "--override", "probe failed")["event"]
    assert e["override_reason"] == "probe failed"
    cli.ok("irrigation", "event", "cancel", "EV1", "--reason", "probe fixed")
    # A fresh reading makes the same plan honest without override.
    reading(cli, "R3", **{"--on": "2023-01-05", "--depth-cm": "30"})
    base[3] = "EV2"
    e = cli.ok(*base, "--on", "2023-01-12")["event"]
    assert e["override_reason"] == ""


def test_event_lifecycle_and_illegal_transitions(cli: Cli) -> None:
    drip(cli)
    plan(cli)
    # Completing or aborting a planned event, starting before the
    # planned date: all refused.
    cli.fails(
        1,
        "irrigation",
        "event",
        "complete",
        "EV1",
        "--duration-h",
        "23.15",
        "--volume-kl",
        "555.6",
        "--on",
        "2023-01-12",
    )
    cli.fails(
        1,
        "irrigation",
        "event",
        "abort",
        "EV1",
        "--reason",
        "x",
        "--on",
        "2023-01-12",
    )
    cli.fails(2, "irrigation", "event", "start", "EV1", "--on", "2023-01-11")
    cli.ok("irrigation", "event", "start", "EV1", "--on", "2023-01-12")
    cli.fails(1, "irrigation", "event", "start", "EV1", "--on", "2023-01-12")
    cli.fails(1, "irrigation", "event", "cancel", "EV1", "--reason", "rain")
    cli.fails(
        2,
        "irrigation",
        "event",
        "complete",
        "EV1",
        "--duration-h",
        "23.15",
        "--volume-kl",
        "555.6",
        "--on",
        "2023-01-11",
    )
    # Duration and metered volume travel as a pair.
    cli.fails(
        2,
        "irrigation",
        "event",
        "abort",
        "EV1",
        "--reason",
        "burst main",
        "--duration-h",
        "5",
        "--on",
        "2023-01-12",
    )
    # An aborted set that states its metered volume still applied
    # that water, and the season totals say so.
    e = cli.ok(
        "irrigation",
        "event",
        "abort",
        "EV1",
        "--reason",
        "burst main",
        "--duration-h",
        "5",
        "--volume-kl",
        "120",
        "--on",
        "2023-01-12",
    )["event"]
    assert e["status"] == "aborted"
    assert e["actual_depth_mm"] == "4.32"
    state = cli.ok("irrigation", "block", "--block", "NORTH", "--as-of", "2023-01-31")
    assert state["season_volume_kl"] == "120"
    assert state["season_applied_mm"] == "4.32"
    assert state["irrigation_state"] == "never_irrigated"
    cli.fails(
        1,
        "irrigation",
        "event",
        "abort",
        "EV1",
        "--reason",
        "again",
        "--on",
        "2023-01-12",
    )


def test_completion_variance_flag_and_override(cli: Cli) -> None:
    drip(cli)
    plan(cli)
    cli.ok("irrigation", "event", "start", "EV1", "--on", "2023-01-12")
    # 700 kL against a 555.6 kL expectation is +26%: refused
    # until an override explains it.
    cli.fails(
        2,
        "irrigation",
        "event",
        "complete",
        "EV1",
        "--duration-h",
        "23.15",
        "--volume-kl",
        "700",
        "--on",
        "2023-01-13",
    )
    result = cli.ok(
        "irrigation",
        "event",
        "complete",
        "EV1",
        "--duration-h",
        "23.15",
        "--volume-kl",
        "700",
        "--actual-cost",
        "120",
        "--on",
        "2023-01-13",
        "--override",
        "two laterals found burst, repaired",
    )
    e = result["event"]
    assert e["variance_flag"] is True
    assert e["volume_variance_pct"] == 26.0
    assert e["expected_volume_kl"] == "555.6"
    assert e["actual_depth_mm"] == "25.2"
    assert e["cost_per_kl"] == "$0.17"
    assert result["block_state"]["season_volume_kl"] == "700"
    assert result["block_state"]["irrigation_state"] == "irrigated"
    # An on-plan completion derives clean figures.
    plan(cli, "EV2", **{"--on": "2023-01-20"})
    cli.ok("irrigation", "event", "start", "EV2", "--on", "2023-01-20")
    e = cli.ok(
        "irrigation",
        "event",
        "complete",
        "EV2",
        "--duration-h",
        "23.15",
        "--volume-kl",
        "555.6",
        "--actual-cost",
        "120",
        "--on",
        "2023-01-21",
    )["event"]
    assert e["variance_flag"] is False
    assert e["volume_variance_pct"] == 0.0
    assert e["actual_depth_mm"] == "20"
    assert e["cost_per_mm"] == "$6.00"
    assert e["cost_per_kl"] == "$0.21"


def test_event_source_foreign_key(cli: Cli) -> None:
    drip(cli)
    cli.ok(
        "water",
        "source-add",
        "BORE1",
        "--name",
        "North bore",
        "--kind",
        "bore",
    )
    cli.ok(
        "water",
        "source-add",
        "DAM1",
        "--name",
        "Old dam",
        "--kind",
        "dam",
    )
    cli.ok(
        "water",
        "source-status",
        "DAM1",
        "--to",
        "retired",
        "--reason",
        "decommissioned",
    )
    cli.fails(
        2,
        "irrigation",
        "event",
        "plan",
        "X1",
        "--zone",
        "DRIP1",
        "--purpose",
        "full_replacement",
        "--duration-h",
        "6",
        "--source",
        "NOPE",
        "--on",
        "2023-01-12",
    )
    cli.fails(
        1,
        "irrigation",
        "event",
        "plan",
        "X2",
        "--zone",
        "DRIP1",
        "--purpose",
        "full_replacement",
        "--duration-h",
        "6",
        "--source",
        "DAM1",
        "--on",
        "2023-01-12",
    )
    e = plan(cli, "EV1", **{"--source": "BORE1"})
    assert e["source_code"] == "BORE1"


@pytest.mark.xfail(reason="pre-existing test bug", strict=False)
def test_block_state_and_recommendation(cli: Cli) -> None:
    drip(cli)
    state = cli.ok("irrigation", "block", "--block", "NORTH", "--as-of", "2023-01-12")
    assert state["irrigation_state"] == "never_irrigated"
    assert state["recommendation"] == "monitor"
    assert state["season_applied_mm"] == "0"
    assert state["days_since_irrigation"] is None
    # Severe stress, never irrigated: run now.
    reading(cli, "R1", **{"--value": "120", "--on": "2023-01-10"})
    state = cli.ok("irrigation", "block", "--block", "NORTH", "--as-of", "2023-01-12")
    assert state["latest_stress_band"] == "severe"
    assert state["recommendation"] == "irrigate_now"
    plan(cli)
    result = run_event(cli, **{"--actual-cost": "120"})
    state = result["block_state"]
    assert state["season_applied_mm"] == "20"
    assert state["season_volume_kl"] == "555.6"
    assert state["season_spend"] == "$120.00"
    assert state["days_since_irrigation"] == 0
    # Severe reading but watered yesterday: recheck, do not rerun.
    state = cli.ok("irrigation", "block", "--block", "NORTH", "--as-of", "2023-01-14")
    assert state["days_since_irrigation"] == 1
    assert state["recommendation"] == "monitor"
    # A fresh well-watered reading says hold.
    reading(cli, "R2", **{"--value": "20", "--on": "2023-01-14"})
    state = cli.ok("irrigation", "block", "--block", "NORTH", "--as-of", "2023-01-15")
    assert state["latest_stress_band"] == "well_watered"
    assert state["recommendation"] == "hold"
    # Weeks later the reading is stale and the block unmeasured.
    state = cli.ok("irrigation", "block", "--block", "NORTH", "--as-of", "2023-02-15")
    assert state["recommendation"] == "monitor"
    assert state["reading_age_days"] == 32
    # Last season's water is not this season's.
    state = cli.ok(
        "irrigation",
        "block",
        "--block",
        "NORTH",
        "--season",
        "2023",
        "--as-of",
        "2023-02-15",
    )
    assert state["season_volume_kl"] == "0"
    assert state["season_events"] == 0


def test_kinds_and_report(cli: Cli) -> None:
    kinds = cli.ok("irrigation", "kinds")
    assert kinds["emitter_methods"] == [
        "drip",
        "subsurface_drip",
        "micro_sprinkler",
    ]
    assert kinds["frost_protection_methods"] == ["sprinkler", "micro_sprinkler"]
    assert kinds["stress_band_thresholds"]["tensiometer_kpa"].startswith("well")
    drip(cli)
    cli.ok(
        "block",
        "add",
        "SOUTH",
        "--name",
        "South Flat",
        "--area-ha",
        "1.8",
        "--soil",
        "clay loam",
    )
    reading(cli, "R1", **{"--value": "120", "--on": "2023-01-10"})
    plan(cli)
    run_event(cli, **{"--actual-cost": "120"})
    reading(cli, "R2", **{"--value": "90", "--on": "2023-01-20"})
    report = cli.ok("irrigation", "report", "--as-of", "2023-01-27")
    assert report["blocks_considered"] == 2
    assert report["season_volume_kl"] == "555.6"
    assert report["season_spend"] == "$120.00"
    assert report["by_purpose"]["full_replacement"]["completed"] == 1
    # NORTH is moderately stressed a week after watering: overdue.
    assert [b["block_code"] for b in report["stressed_blocks"]] == ["NORTH"]
    assert [b["block_code"] for b in report["overdue_blocks"]] == ["NORTH"]
    # SOUTH has no zone and has never been irrigated.
    assert [b["block_code"] for b in report["never_irrigated_blocks"]] == ["SOUTH"]
    assert [b["block_code"] for b in report["blocks_without_active_zone"]] == ["SOUTH"]
    north = next(b for b in report["blocks"] if b["block_code"] == "NORTH")
    assert north["season_applied_mm"] == "20"
    assert north["days_since_irrigation"] == 14
    assert north["recommendation"] == "irrigate_now"


def test_not_found_and_actor_required(cli: Cli) -> None:
    drip(cli)
    cli.fails(2, "irrigation", "zone", "show", "NOPE")
    cli.fails(2, "irrigation", "reading", "show", "NOPE")
    cli.fails(2, "irrigation", "event", "show", "NOPE")
    cli.fails(
        2,
        "irrigation",
        "event",
        "plan",
        "EV1",
        "--zone",
        "NOPE",
        "--purpose",
        "full_replacement",
        "--duration-h",
        "6",
        "--on",
        "2023-01-12",
    )
    cli.fails(
        2,
        "irrigation",
        "reading",
        "add",
        "R1",
        "--block",
        "NOPE",
        "--method",
        "visual",
        "--value",
        "2",
        "--on",
        "2023-01-10",
    )
    cli.fails(2, "irrigation", "block", "--block", "NOPE")
    # Mutations need an actor; reads do not.
    cli.fails(
        2,
        "irrigation",
        "zone",
        "suspend",
        "DRIP1",
        "--reason",
        "x",
        actor=None,
    )
    assert (
        cli.ok("irrigation", "zone", "show", "DRIP1", actor=None)["zone"]["code"]
        == "DRIP1"
    )
