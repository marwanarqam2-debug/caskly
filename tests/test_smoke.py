"""Smoke taint: exposure index, marker risk, decision gates."""

from __future__ import annotations

from helpers import Cli


def _seed(cli: Cli) -> None:
    cli.seed_vineyard()
    cli.ok(
        "smoke",
        "event-add",
        "FIRE26",
        "--name",
        "Ridge fire",
        "--source",
        "wildfire",
        "--distance-km",
        "12.5",
        "--wind-direction",
        "NW",
        "--on",
        "2023-02-01",
    )


def test_exposure_index_and_window(cli: Cli) -> None:
    _seed(cli)
    reading = cli.ok(
        "smoke",
        "reading-add",
        "--event",
        "FIRE26",
        "--block",
        "NORTH",
        "--pm25",
        "180.5",
        "--hours",
        "10",
        "--on",
        "2023-02-02",
    )["reading"]
    assert reading["exposure_index"] == "1805"
    cli.ok(
        "smoke",
        "reading-add",
        "--event",
        "FIRE26",
        "--block",
        "NORTH",
        "--pm25",
        "90",
        "--hours",
        "20",
        "--on",
        "2023-02-03",
    )
    event = cli.ok("smoke", "event-list")["events"][0]
    block = event["exposure_by_block"][0]
    assert block["days"] == 2
    assert block["peak_pm25"] == "180.5"
    assert block["exposure_index"] == "3605"
    # One reading per block per day.
    err = cli.fails(
        1,
        "smoke",
        "reading-add",
        "--event",
        "FIRE26",
        "--block",
        "NORTH",
        "--pm25",
        "50",
        "--hours",
        "5",
        "--on",
        "2023-02-03",
    )
    assert err["error"] == "conflict"
    # Readings outside the window are refused.
    cli.fails(
        2,
        "smoke",
        "reading-add",
        "--event",
        "FIRE26",
        "--block",
        "NORTH",
        "--pm25",
        "50",
        "--hours",
        "5",
        "--on",
        "2023-01-31",
    )
    cli.ok("smoke", "event-end", "FIRE26", "--on", "2023-02-05")
    cli.fails(
        2,
        "smoke",
        "reading-add",
        "--event",
        "FIRE26",
        "--block",
        "NORTH",
        "--pm25",
        "50",
        "--hours",
        "5",
        "--on",
        "2023-02-06",
    )
    cli.fails(1, "smoke", "event-end", "FIRE26", "--on", "2023-02-06")


def test_marker_risk_thresholds(cli: Cli) -> None:
    _seed(cli)
    cases = [
        ("S-LOW", "0.8", "0.4", "low"),
        ("S-MOD", "2.5", "1.5", "moderate"),
        ("S-HIGH", "7", "3", "high"),
        ("S-SEV", "12", "6", "severe"),
    ]
    for code, guaiacol, methyl, risk in cases:
        sample = cli.ok(
            "smoke",
            "sample-add",
            code,
            "--event",
            "FIRE26",
            "--block",
            "NORTH",
            "--guaiacol",
            guaiacol,
            "--methylguaiacol",
            methyl,
            "--lab",
            "AWRI",
            "--on",
            "2023-02-10",
        )["sample"]
        assert sample["risk"] == risk, code
    report = cli.ok("smoke", "report")
    assert report["samples_by_risk"] == {
        "low": 1,
        "moderate": 1,
        "high": 1,
        "severe": 1,
    }


def test_decision_gates(cli: Cli) -> None:
    _seed(cli)
    # No sample, no decision.
    err = cli.fails(
        1,
        "smoke",
        "decide",
        "--event",
        "FIRE26",
        "--block",
        "NORTH",
        "--decision",
        "accept",
    )
    assert err["error"] == "illegal_transition"
    cli.ok(
        "smoke",
        "sample-add",
        "S1",
        "--event",
        "FIRE26",
        "--block",
        "NORTH",
        "--guaiacol",
        "9",
        "--methylguaiacol",
        "4",
        "--on",
        "2023-02-10",
    )
    # High risk: accept needs a written override.
    cli.fails(
        1,
        "smoke",
        "decide",
        "--event",
        "FIRE26",
        "--block",
        "NORTH",
        "--decision",
        "accept",
    )
    # Divert/reject need a reason for the record.
    cli.fails(
        2,
        "smoke",
        "decide",
        "--event",
        "FIRE26",
        "--block",
        "NORTH",
        "--decision",
        "divert",
    )
    decision = cli.ok(
        "smoke",
        "decide",
        "--event",
        "FIRE26",
        "--block",
        "NORTH",
        "--decision",
        "divert",
        "--reason",
        "bulk buyer accepts with disclosure",
        "--on",
        "2023-02-12",
    )["decision"]
    assert decision["risk_at_decision"] == "high"
    # A later decision supersedes; the trail keeps both.
    cli.ok(
        "smoke",
        "sample-add",
        "S2",
        "--event",
        "FIRE26",
        "--block",
        "NORTH",
        "--guaiacol",
        "1.2",
        "--methylguaiacol",
        "0.5",
        "--on",
        "2023-02-20",
    )
    decision = cli.ok(
        "smoke",
        "decide",
        "--event",
        "FIRE26",
        "--block",
        "NORTH",
        "--decision",
        "accept",
        "--on",
        "2023-02-21",
    )["decision"]
    assert decision["risk_at_decision"] == "low"
    report = cli.ok("smoke", "report")
    assert report["latest_decisions"][0]["decision"] == "accept"
    assert report["awaiting_decision"] == []
    assert report["decision_coverage_percent"] == 100.0


def test_assess_requires_decisions_and_mitigation_costs(
    cli: Cli,
) -> None:
    _seed(cli)
    cli.ok(
        "smoke",
        "sample-add",
        "S1",
        "--event",
        "FIRE26",
        "--block",
        "NORTH",
        "--guaiacol",
        "3",
        "--methylguaiacol",
        "1",
        "--on",
        "2023-02-10",
    )
    # Cannot assess an active event, nor an ended one with
    # undecided sampled blocks.
    cli.fails(1, "smoke", "event-assess", "FIRE26")
    cli.ok("smoke", "event-end", "FIRE26", "--on", "2023-02-08")
    err = cli.fails(1, "smoke", "event-assess", "FIRE26")
    assert err["error"] == "illegal_transition"
    report = cli.ok("smoke", "report")
    assert report["awaiting_decision"] == [
        {"event": "FIRE26", "block": "NORTH", "risk": "moderate"}
    ]
    cli.ok(
        "smoke",
        "decide",
        "--event",
        "FIRE26",
        "--block",
        "NORTH",
        "--decision",
        "monitor",
    )
    mitigation = cli.ok(
        "smoke",
        "mitigation-add",
        "--event",
        "FIRE26",
        "--block",
        "NORTH",
        "--action",
        "fruit_washing",
        "--cost",
        "1250.50",
        "--on",
        "2023-02-15",
    )["mitigation"]
    assert mitigation["event_mitigation_total"] == "$1,250.50"
    cli.ok(
        "smoke",
        "mitigation-add",
        "--event",
        "FIRE26",
        "--block",
        "NORTH",
        "--action",
        "carbon_fining",
        "--cost",
        "800",
    )
    event = cli.ok("smoke", "event-assess", "FIRE26")["event"]
    assert event["status"] == "assessed"
    report = cli.ok("smoke", "report")
    assert report["mitigation_total"] == "$2,050.50"
    assert report["mitigations_by_action"]["fruit_washing"]["count"] == 1
    # Duplicates and unknowns.
    cli.fails(
        1,
        "smoke",
        "event-add",
        "fire26",
        "--name",
        "Copy",
        "--source",
        "wildfire",
    )
    cli.fails(
        2,
        "smoke",
        "sample-add",
        "SX",
        "--event",
        "NOPE",
        "--block",
        "NORTH",
        "--guaiacol",
        "1",
        "--methylguaiacol",
        "1",
    )
