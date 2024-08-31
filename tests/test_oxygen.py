"""Dissolved oxygen: verdict bands, pickup, treatments, state."""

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
    cli.seed_vineyard()
    cli.ok(
        *argv(
            ["vessel", "add", "T1"],
            {
                "kind": "tank",
                "capacity_l": "5000",
                "material": "stainless",
                "location": "tank hall",
            },
        )
    )
    cli.ok(
        *argv(
            ["lot", "add", "L26-CHA"],
            {
                "name": "North Chardonnay",
                "vintage": "2023",
                "style": "white",
                "variety": "Chardonnay",
                "status": "ageing",
                "volume_l": "2000",
                "vessel": "T1",
                "started_on": "2023-09-20",
            },
        )
    )


def add_lot(
    cli: Cli,
    code: str,
    status: str = "ready",
    volume: str = "1000",
    style: str = "white",
) -> dict[str, Any]:
    return cli.ok(
        *argv(
            ["lot", "add", code],
            {
                "name": f"Lot {code}",
                "vintage": "2023",
                "style": style,
                "status": status,
                "volume_l": volume,
            },
        )
    )["lot"]


def reading_argv(code: str, **flags: str | None) -> list[str]:
    merged: dict[str, str | None] = {
        "lot": "L26-CHA",
        "context": "tank",
        "do_mg_l": "0.40",
        "on": "2023-11-01",
    }
    merged.update(flags)
    return argv(["oxygen", "reading", "add", code], merged)


def read(
    cli: Cli,
    code: str,
    do: str,
    lot: str = "L26-CHA",
    on: str = "2023-11-01",
    context: str = "tank",
) -> dict[str, Any]:
    return cli.ok(*reading_argv(code, lot=lot, do_mg_l=do, on=on, context=context))


def event_argv(code: str, **flags: str | None) -> list[str]:
    merged: dict[str, str | None] = {
        "lot": "L26-CHA",
        "operation": "racking",
        "on": "2023-11-05",
    }
    merged.update(flags)
    return argv(["oxygen", "event", "add", code], merged)


def treat_argv(code: str, **flags: str | None) -> list[str]:
    merged: dict[str, str | None] = {
        "lot": "L26-CHA",
        "kind": "sparging",
        "gas": "nitrogen",
        "duration_minutes": "30",
        "on": "2023-11-06",
    }
    merged.update(flags)
    return argv(["oxygen", "treat", "plan", code], merged)


def test_reading_verdict_bands(cli: Cli) -> None:
    seed(cli)
    # 0.50 protected, 0.51 and 1.00 watch, 1.01 and 2.50 elevated,
    # 2.51 excessive: the watch ceiling is the bottling QC limit.
    cases = [
        ("OR1", "0.50", "protected", "2023-11-01"),
        ("OR2", "0.51", "watch", "2023-11-02"),
        ("OR3", "1.00", "watch", "2023-11-03"),
        ("OR4", "1.01", "elevated", "2023-11-04"),
        ("OR5", "2.50", "elevated", "2023-11-05"),
        ("OR6", "2.51", "excessive", "2023-11-06"),
    ]
    for code, do, verdict, on in cases:
        result = read(cli, code, do, on=on)
        assert result["reading"]["verdict"] == verdict
        assert result["state"] == verdict
    listed = cli.ok("oxygen", "reading", "list", "--lot", "L26-CHA")["readings"]
    assert [r["code"] for r in listed] == [c[0] for c in reversed(cases)]
    watch = cli.ok("oxygen", "reading", "list", "--verdict", "watch")["readings"]
    assert [r["code"] for r in watch] == ["OR3", "OR2"]
    by_context = cli.ok(
        "oxygen", "reading", "list", "--context", "tank", "--include-void"
    )["readings"]
    assert len(by_context) == 6
    assert listed[0]["headroom_to_bottling_limit_mg_l"] == "-1.51"


def test_reading_saturation(cli: Cli) -> None:
    seed(cli)
    result = cli.ok(*reading_argv("OR1", do_mg_l="2.80", temp_c="15"))
    reading = result["reading"]
    assert reading["temp_c"] == "15"
    # Solubility at 15 C is about 10.0 mg/L, so 2.80 is ~28% of it.
    assert reading["saturation_mg_l"] == 10.03
    assert reading["percent_saturation"] == 27.9
    cold = cli.ok(*reading_argv("OR2", do_mg_l="2.80", temp_c="5", on="2023-11-02"))[
        "reading"
    ]
    # The same number in a colder tank is a smaller fraction.
    assert cold["saturation_mg_l"] > reading["saturation_mg_l"]
    assert cold["percent_saturation"] < reading["percent_saturation"]
    bare = read(cli, "OR3", "0.40", on="2023-11-03")["reading"]
    assert bare["saturation_mg_l"] is None
    assert bare["percent_saturation"] is None


def test_reading_validation(cli: Cli) -> None:
    seed(cli)
    cli.fails(2, *reading_argv("OX1", do_mg_l="-0.5"))
    cli.fails(2, *reading_argv("OX2", do_mg_l="25"))
    cli.fails(2, *reading_argv("OX3", temp_c="60"))
    cli.fails(2, *reading_argv("OX4", temp_c="-9"))
    err = cli.fails(2, *reading_argv("OX5", lot="NOPE"))
    assert "no wine lot" in err["message"]
    read(cli, "OR1", "0.40")
    err = cli.fails(1, *reading_argv("or1", do_mg_l="0.60"))
    assert "already exists" in err["message"]
    # The same value in the same context on the same day is a
    # duplicate record, not a second measurement.
    err = cli.fails(2, *reading_argv("OR2", do_mg_l="0.40"))
    assert "already records" in err["message"]
    # A different context that day is a genuinely different sample.
    read(cli, "OR2", "0.40", context="barrel")
    # Bottled wine belongs to bottling QC, not here.
    add_lot(cli, "L26-BOT", status="bottled")
    err = cli.fails(1, *reading_argv("OX6", lot="L26-BOT"))
    assert "bottled" in err["message"]


def test_void_reading_rederives_state(cli: Cli) -> None:
    seed(cli)
    read(cli, "OR1", "0.40", on="2023-11-01")
    read(cli, "OR2", "3.20", on="2023-11-02")
    lot = cli.ok("oxygen", "lot", "--lot", "L26-CHA")
    assert lot["state"] == "excessive"
    assert lot["trend_mg_l"] == "2.8"
    result = cli.ok(
        "oxygen", "reading", "void", "OR2", "--reason", "probe uncalibrated"
    )
    assert result["reading"]["status"] == "void"
    assert result["state"] == "protected"
    err = cli.fails(1, "oxygen", "reading", "void", "OR2", "--reason", "again")
    assert "already void" in err["message"]
    with pytest.raises(SystemExit):  # --reason is required
        cli.run("oxygen", "reading", "void", "OR1")
    listed = cli.ok("oxygen", "reading", "list", "--lot", "L26-CHA")["readings"]
    assert [r["code"] for r in listed] == ["OR1"]
    with_void = cli.ok(
        "oxygen", "reading", "list", "--lot", "L26-CHA", "--include-void"
    )["readings"]
    assert len(with_void) == 2


def test_event_pickup_bands(cli: Cli) -> None:
    seed(cli)
    read(cli, "OR1", "0.40", on="2023-11-04")
    read(cli, "OR2", "0.60", on="2023-11-05", context="racking")
    # 0.20 gained is minimal, the boundary included.
    result = cli.ok(
        *event_argv("OE1", before="OR1", after="OR2"),
        "--protected",
        "--gas",
        "nitrogen",
    )
    event = result["event"]
    assert event["pickup_mg_l"] == "0.2"
    assert event["pickup_verdict"] == "minimal"
    assert event["protected"] is True
    assert event["gas"] == "nitrogen"
    read(cli, "OR3", "0.60", on="2023-11-07")
    read(cli, "OR4", "1.10", on="2023-11-08", context="transfer")
    result = cli.ok(
        *event_argv(
            "OE2", operation="transfer", before="OR3", after="OR4", on="2023-11-08"
        )
    )
    assert result["event"]["pickup_mg_l"] == "0.5"
    assert result["event"]["pickup_verdict"] == "moderate"
    read(cli, "OR5", "1.10", on="2023-11-10")
    read(cli, "OR6", "1.61", on="2023-11-11", context="transfer")
    result = cli.ok(
        *event_argv(
            "OE3", operation="pumping", before="OR5", after="OR6", on="2023-11-11"
        )
    )
    assert result["event"]["pickup_verdict"] == "severe"
    lot = cli.ok("oxygen", "lot", "--lot", "L26-CHA")
    assert lot["events_bracketed"] == 3
    assert lot["total_pickup_mg_l"] == "1.21"
    assert lot["severe_pickup_events"] == 1
    protected = cli.ok("oxygen", "event", "list", "--protected")["events"]
    assert [e["code"] for e in protected] == ["OE1"]
    unprotected = cli.ok("oxygen", "event", "list", "--no-protected")["events"]
    assert [e["code"] for e in unprotected] == ["OE3", "OE2"]


def test_event_refusals(cli: Cli) -> None:
    seed(cli)
    add_lot(cli, "L26-OTH")
    read(cli, "OR1", "0.40", on="2023-11-04")
    read(cli, "OR2", "0.30", on="2023-11-05", context="racking")
    # Oxygen falling across a movement is a treatment, not pickup.
    err = cli.fails(2, *event_argv("OE1", before="OR1", after="OR2"))
    assert "does not" in err["message"] and "remove oxygen" in err["message"]
    # The same reading cannot bracket.
    cli.fails(2, *event_argv("OE2", before="OR1", after="OR1"))
    # Readings from another lot cannot bracket this lot's move.
    read(cli, "OR9", "0.50", lot="L26-OTH", on="2023-11-04")
    err = cli.fails(2, *event_argv("OE3", before="OR9"))
    assert "belongs to lot" in err["message"]
    # A before-reading measured after the operation brackets nothing.
    read(cli, "OR3", "0.50", on="2023-11-09")
    err = cli.fails(2, *event_argv("OE4", before="OR3"))
    assert "after the operation" in err["message"]
    # An after-reading measured before the operation likewise.
    err = cli.fails(2, *event_argv("OE5", after="OR1"))
    assert "before the operation" in err["message"]
    # Void readings cannot anchor.
    cli.ok("oxygen", "reading", "void", "OR3", "--reason", "misread")
    err = cli.fails(1, *event_argv("OE6", before="OR3", on="2023-11-10"))
    assert "void" in err["message"]
    # Protected names its gas; unprotected cannot claim one.
    err = cli.fails(2, *event_argv("OE7"), "--protected")
    assert "names its gas" in err["message"]
    err = cli.fails(2, *event_argv("OE8", gas="argon"))
    assert "cannot claim a gas" in err["message"]
    # An unbracketed event still records, with no pickup derived.
    result = cli.ok(*event_argv("OE9", operation="barrel_topping"))
    assert result["event"]["pickup_mg_l"] is None
    assert result["event"]["pickup_verdict"] is None
    cli.ok("oxygen", "event", "void", "OE9", "--reason", "logged twice")
    err = cli.fails(1, "oxygen", "event", "void", "OE9", "--reason", "again")
    assert "already void" in err["message"]


def test_treatment_gates(cli: Cli) -> None:
    seed(cli)
    read(cli, "OR1", "2.80", on="2023-11-01")
    # Gas kinds name their gas; mechanical kinds must not.
    err = cli.fails(2, *treat_argv("OT1", gas=None))
    assert "names its gas" in err["message"]
    err = cli.fails(2, *treat_argv("OT2", kind="vacuum_degas"))
    assert "uses no gas" in err["message"]
    # Duration caps bite per kind.
    err = cli.fails(2, *treat_argv("OT3", duration_minutes="241"))
    assert "duration-minutes" in err["message"]
    result = cli.ok(
        *treat_argv(
            "OT1",
            duration_minutes="90",
            target_do_mg_l="0.50",
            reading="OR1",
            budget="120",
            due="2023-11-10",
        )
    )
    treatment = result["treatment"]
    assert treatment["status"] == "planned"
    assert treatment["target_do_mg_l"] == "0.5"
    assert treatment["reading_do_mg_l"] == "2.8"
    assert treatment["stripping_risk"] is True  # sparge over an hour
    assert treatment["budget"] == "$120.00"
    # Anchor readings must belong to the lot and still stand.
    add_lot(cli, "L26-OTH")
    read(cli, "OR9", "2.00", lot="L26-OTH", on="2023-11-01")
    err = cli.fails(2, *treat_argv("OT4", reading="OR9"))
    assert "belongs to lot" in err["message"]
    cli.ok("oxygen", "reading", "void", "OR9", "--reason", "wrong tank")
    read(cli, "OR8", "2.00", lot="L26-OTH", on="2023-11-02")
    cli.ok("oxygen", "reading", "void", "OR1", "--reason", "recheck")
    err = cli.fails(1, *treat_argv("OT5", reading="OR1"))
    assert "void" in err["message"]
    # Due before planned is refused.
    cli.fails(2, *treat_argv("OT6", due="2023-11-01"))


def test_treatment_protected_override(cli: Cli) -> None:
    seed(cli)
    read(cli, "OR1", "0.40", on="2023-11-01")
    err = cli.fails(2, *treat_argv("OT1"))
    assert "already protected" in err["message"]
    result = cli.ok(*treat_argv("OT1", override_reason="pre-bottling insurance sparge"))
    assert result["treatment"]["override_reason"] == ("pre-bottling insurance sparge")
    # A lot with no reading at all may be planned without override.
    add_lot(cli, "L26-NEW")
    result = cli.ok(
        *treat_argv("OT2", lot="L26-NEW", kind="blanketing", duration_minutes="600")
    )
    assert result["treatment"]["stripping_risk"] is False


def test_treatment_completion_and_state(cli: Cli) -> None:
    seed(cli)
    read(cli, "OR1", "2.80", on="2023-11-01")
    cli.ok(*treat_argv("OT1", reading="OR1", target_do_mg_l="0.50", budget="120"))
    # Completion cannot predate planning.
    cli.fails(2, "oxygen", "treat", "done", "OT1", "--on", "2023-11-05")
    # A result reading from before the plan cannot verify it.
    err = cli.fails(
        2,
        "oxygen",
        "treat",
        "done",
        "OT1",
        "--result-reading",
        "OR1",
        "--on",
        "2023-11-07",
    )
    assert "cannot verify" in err["message"]
    read(cli, "OR2", "0.45", on="2023-11-07")
    result = cli.ok(
        "oxygen",
        "treat",
        "done",
        "OT1",
        "--result-reading",
        "OR2",
        "--on",
        "2023-11-07",
        "--actual-cost",
        "132",
    )
    treatment = result["treatment"]
    assert treatment["status"] == "done"
    assert treatment["result_do_mg_l"] == "0.45"
    assert treatment["reduction_mg_l"] == "2.35"
    assert treatment["target_met"] is True
    assert treatment["variance"] == "$12.00"
    assert treatment["cost_per_litre"] == "$0.06"
    # The verifying reading is the latest, so the state is its verdict.
    assert result["state"] == "protected"
    err = cli.fails(1, "oxygen", "treat", "done", "OT1", "--on", "2023-11-08")
    assert "not planned" in err["message"]
    err = cli.fails(1, "oxygen", "treat", "cancel", "OT1", "--reason", "too late")
    assert "not planned" in err["message"]


def test_treated_unverified_and_target_missed(cli: Cli) -> None:
    seed(cli)
    read(cli, "OR1", "2.80", on="2023-11-01")
    cli.ok(*treat_argv("OT1", reading="OR1", target_do_mg_l="0.50"))
    result = cli.ok("oxygen", "treat", "done", "OT1", "--on", "2023-11-07")
    # Degassed but unproven: no reading since the treatment.
    assert result["state"] == "treated_unverified"
    assert result["treatment"]["target_met"] is None
    lot = cli.ok("oxygen", "lot", "--lot", "L26-CHA")
    assert lot["state"] == "treated_unverified"
    assert lot["treatments_done"] == 1
    # A later reading that misses the old target still derives state.
    read(cli, "OR2", "0.90", on="2023-11-08")
    lot = cli.ok("oxygen", "lot", "--lot", "L26-CHA")
    assert lot["state"] == "watch"
    assert lot["trend_mg_l"] == "-1.9"
    # Cancelling a planned treatment needs a reason and sticks.
    cli.ok(
        *treat_argv(
            "OT2", kind="headspace_flush", duration_minutes="20", on="2023-11-09"
        )
    )
    result = cli.ok("oxygen", "treat", "cancel", "OT2", "--reason", "tank emptied")
    assert result["treatment"]["status"] == "cancelled"
    listed = cli.ok("oxygen", "treat", "list", "--status", "cancelled")
    assert [t["code"] for t in listed["treatments"]] == ["OT2"]


def test_lot_view_and_report(cli: Cli) -> None:
    seed(cli)
    add_lot(cli, "L26-RED", style="red", volume="3000")
    add_lot(cli, "L26-UNM", volume="500")
    read(cli, "OR1", "0.40", on="2023-11-01")
    read(cli, "OR2", "0.55", on="2023-11-04", context="racking")
    cli.ok(
        *event_argv("OE1", before="OR1", after="OR2", on="2023-11-04"),
        "--protected",
        "--gas",
        "argon",
    )
    read(cli, "OR3", "3.10", lot="L26-RED", on="2023-11-02")
    cli.ok(
        *treat_argv(
            "OT1",
            lot="L26-RED",
            reading="OR3",
            budget="200",
            on="2023-11-03",
            due="2023-11-05",
        )
    )
    lot = cli.ok("oxygen", "lot", "--lot", "L26-CHA")
    assert lot["state"] == "watch"
    assert lot["readings_recorded"] == 2
    assert lot["events_recorded"] == 1
    assert lot["total_pickup_mg_l"] == "0.15"
    report = cli.ok("oxygen", "report", "--as-of", "2023-11-10")
    assert report["lots_considered"] == 3
    assert report["lots_by_state"]["watch"] == 1
    assert report["lots_by_state"]["excessive"] == 1
    assert report["lots_by_state"]["unmeasured"] == 1
    assert report["volume_l_by_state"]["excessive"] == "3000"
    assert [x["lot_code"] for x in report["excessive_lots"]] == ["L26-RED"]
    assert [x["lot_code"] for x in report["unmeasured_lots"]] == ["L26-UNM"]
    assert [t["code"] for t in report["overdue_treatments"]] == ["OT1"]
    assert report["readings_recorded"] == 3
    # Latest readings are 0.55 and 3.10: mean 1.825, banker's
    # rounding to centi-mg/L gives 1.82.
    assert report["average_latest_do_mg_l"] == "1.82"
    assert report["events_bracketed"] == 1
    assert report["protected_bracketed_events"] == 1
    assert report["total_pickup_mg_l"] == "0.15"
    assert report["planned_budget"] == "$200.00"
    assert report["spend"] == "$0.00"


def test_actor_required_and_audit(cli: Cli) -> None:
    seed(cli)
    code, out, _ = cli.run("--json", *reading_argv("OR1"), actor=None)
    assert code == 2
    read(cli, "OR1", "2.80")
    cli.ok(*treat_argv("OT1", reading="OR1"))
    audit = cli.ok("audit", "--entity", "oxygen_treatments")["audit"]
    assert audit[0]["action"] == "oxygen.treat.plan"
    assert audit[0]["actor"] == "marwan"
    readings = cli.ok("audit", "--entity", "oxygen_readings")["audit"]
    assert readings[0]["action"] == "oxygen.reading.add"
    assert readings[0]["details"]["verdict"] == "excessive"
