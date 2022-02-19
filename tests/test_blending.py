"""Blending: recipes, approval guards, execution and trial scaling."""

from __future__ import annotations

from helpers import Cli


def cellar_lots(cli: Cli) -> None:
    """CAB 2000 L and MER 800 L ageing, with lab readings, plus tank T3."""
    cli.ok("init")
    cli.ok("vessel", "add", "T1", "--capacity-l", "3000")
    cli.ok("vessel", "add", "T2", "--capacity-l", "1000")
    cli.ok("vessel", "add", "T3", "--capacity-l", "2000")
    cli.ok(
        "lot",
        "add",
        "CAB",
        "--name",
        "Cabernet",
        "--vintage",
        "2026",
        "--status",
        "ageing",
        "--volume-l",
        "2000",
        "--vessel",
        "T1",
    )
    cli.ok(
        "lot",
        "add",
        "MER",
        "--name",
        "Merlot",
        "--vintage",
        "2026",
        "--status",
        "ageing",
        "--volume-l",
        "800",
        "--vessel",
        "T2",
    )
    cli.ok(
        "lab",
        "add",
        "--lot",
        "CAB",
        "--on",
        "2026-12-01",
        "--alcohol",
        "13.5",
        "--ph",
        "3.60",
        "--ta",
        "5.5",
    )
    cli.ok(
        "lab",
        "add",
        "--lot",
        "MER",
        "--on",
        "2026-12-01",
        "--alcohol",
        "12.5",
        "--ph",
        "3.40",
        "--ta",
        "6.5",
    )


def draft_blend(cli: Cli, cab_pct: str = "70", mer_pct: str = "30") -> None:
    cli.ok(
        "blend",
        "add",
        "BL1",
        "--name",
        "Estate Red",
        "--target-l",
        "1000",
        "--new-lot",
        "EST26",
        "--vintage",
        "2026",
        "--vessel",
        "T3",
    )
    cli.ok("blend", "component", "BL1", "--lot", "CAB", "--percent", cab_pct)
    cli.ok("blend", "component", "BL1", "--lot", "MER", "--percent", mer_pct)


def test_execute_new_lot_conserves_volume_and_weights_lab(cli: Cli) -> None:
    cellar_lots(cli)
    draft_blend(cli)
    shown = cli.ok("blend", "show", "BL1")["blend"]
    assert shown["percent_total"] == "100"
    assert shown["percent_ok"] is True
    draws = {c["source_code"]: c["planned_draw_l"] for c in shown["components"]}
    assert draws == {"CAB": "700", "MER": "300"}

    cli.ok("blend", "approve", "BL1")
    result = cli.ok("blend", "execute", "BL1", "--on", "2026-12-20")
    assert result["destination_lot"] == "EST26"
    assert result["lab_coverage_pct"] == 100.0
    lab = result["weighted_lab_estimate"]
    assert lab["alcohol_pct"] == "13.2"  # 0.7*13.5 + 0.3*12.5
    assert lab["ta_g_l"] == "5.8"
    # pH combined through [H+], not the linear average 3.54.
    assert lab["ph"] == "3.53"

    lots = {lot["code"]: lot for lot in cli.ok("lot", "list")["lots"]}
    assert lots["CAB"]["volume_l"] == "1300"
    assert lots["MER"]["volume_l"] == "500"
    assert lots["EST26"]["volume_l"] == "1000"
    assert lots["EST26"]["vessel_code"] == "T3"
    assert lots["EST26"]["status"] == "ageing"
    # The weighted estimate is on the destination lot's lab record.
    readings = cli.ok("lab", "list", "--lot", "EST26")["readings"]
    assert len(readings) == 1
    assert "weighted estimate" in readings[0]["notes"]
    # Executed plans are immutable.
    assert cli.fails(1, "blend", "execute", "BL1")["error"] == "illegal_transition"
    assert cli.fails(1, "blend", "cancel", "BL1")["error"] == "illegal_transition"
    err = cli.fails(1, "blend", "component", "BL1", "--lot", "CAB", "--percent", "5")
    assert err["error"] == "illegal_transition"


def test_percent_must_sum_to_100_within_tolerance(cli: Cli) -> None:
    cellar_lots(cli)
    draft_blend(cli, cab_pct="70", mer_pct="20")
    err = cli.fails(2, "blend", "approve", "BL1")
    assert err["error"] == "validation_error"
    assert "90" in err["message"]
    # Fix the recipe in draft: remove and re-add at 29.6 (sum 99.6,
    # inside the 0.5 tolerance) and approval normalises the draws.
    cli.ok("blend", "remove", "BL1", "--lot", "MER")
    cli.ok("blend", "component", "BL1", "--lot", "MER", "--percent", "29.6")
    cli.ok("blend", "approve", "BL1")
    result = cli.ok("blend", "execute", "BL1")
    drawn = {c["source_code"]: c["drawn_l"] for c in result["blend"]["components"]}
    # 1000 L split 70 : 29.6 normalised, conserving the total exactly.
    assert drawn == {"CAB": "702.812", "MER": "297.188"}


def test_cannot_draw_more_than_source_holds(cli: Cli) -> None:
    cellar_lots(cli)
    # 50% of 2000 L target = 1000 L from MER, which holds 800 L.
    cli.ok(
        "blend",
        "add",
        "BL1",
        "--name",
        "Big",
        "--target-l",
        "2000",
        "--new-lot",
        "EST26",
        "--vintage",
        "2026",
    )
    cli.ok("blend", "component", "BL1", "--lot", "CAB", "--percent", "50")
    cli.ok("blend", "component", "BL1", "--lot", "MER", "--percent", "50")
    err = cli.fails(1, "blend", "approve", "BL1")
    assert err["error"] == "insufficient_quantity"
    assert "MER" in err["message"]


def test_execution_rechecks_volume_after_approval(cli: Cli) -> None:
    cellar_lots(cli)
    draft_blend(cli)
    cli.ok("blend", "approve", "BL1")
    # The cellar moves: MER is drawn down below the planned 300 L.
    cli.ok("lot", "adjust", "MER", "--delta-l", "-600", "--reason", "sold bulk")
    err = cli.fails(1, "blend", "execute", "BL1")
    assert err["error"] == "insufficient_quantity"
    # Nothing moved: sources and plan are untouched.
    lots = {lot["code"]: lot for lot in cli.ok("lot", "list")["lots"]}
    assert lots["CAB"]["volume_l"] == "2000"
    assert cli.ok("blend", "show", "BL1")["blend"]["status"] == "approved"


def test_credit_existing_destination_and_capacity(cli: Cli) -> None:
    cellar_lots(cli)
    cli.ok(
        "lot",
        "add",
        "EST26",
        "--name",
        "Estate",
        "--vintage",
        "2026",
        "--status",
        "ageing",
        "--volume-l",
        "1500",
        "--vessel",
        "T3",
    )
    cli.ok(
        "blend",
        "add",
        "BL1",
        "--name",
        "Top up",
        "--target-l",
        "1000",
        "--dest-lot",
        "EST26",
    )
    cli.ok("blend", "component", "BL1", "--lot", "CAB", "--percent", "70")
    cli.ok("blend", "component", "BL1", "--lot", "MER", "--percent", "30")
    cli.ok("blend", "approve", "BL1")
    # 1500 + 1000 L overflows the 2000 L vessel.
    err = cli.fails(1, "blend", "execute", "BL1")
    assert err["error"] == "insufficient_quantity"
    cli.ok("lot", "adjust", "EST26", "--delta-l", "-600", "--reason", "racked off")
    result = cli.ok("blend", "execute", "BL1")
    assert result["destination_lot"] == "EST26"
    lots = {lot["code"]: lot for lot in cli.ok("lot", "list")["lots"]}
    assert lots["EST26"]["volume_l"] == "1900"


def test_trial_scaling_flags_shortfall(cli: Cli) -> None:
    cellar_lots(cli)
    draft_blend(cli)
    trial = cli.ok("blend", "trial", "BL1", "--volume-l", "100")
    assert trial["feasible"] is True
    rows = {c["source_code"]: c for c in trial["components"]}
    assert rows["CAB"]["volume_l"] == "70"
    assert rows["MER"]["volume_l"] == "30"
    big = cli.ok("blend", "trial", "BL1", "--volume-l", "4000")
    assert big["feasible"] is False
    rows = {c["source_code"]: c for c in big["components"]}
    assert rows["MER"]["shortfall_l"] == "400"  # needs 1200, holds 800
    # Trial is read-only.
    lots = {lot["code"]: lot for lot in cli.ok("lot", "list")["lots"]}
    assert lots["CAB"]["volume_l"] == "2000"


def test_plan_validation_and_state_machine(cli: Cli) -> None:
    cellar_lots(cli)
    # Exactly one destination mode.
    err = cli.fails(
        2,
        "blend",
        "add",
        "BL1",
        "--name",
        "X",
        "--target-l",
        "100",
    )
    assert err["error"] == "validation_error"
    err = cli.fails(
        2,
        "blend",
        "add",
        "BL1",
        "--name",
        "X",
        "--target-l",
        "100",
        "--dest-lot",
        "CAB",
        "--new-lot",
        "EST26",
        "--vintage",
        "2026",
    )
    assert err["error"] == "validation_error"
    # New-lot code must be free and carry a vintage.
    err = cli.fails(
        2,
        "blend",
        "add",
        "BL1",
        "--name",
        "X",
        "--target-l",
        "100",
        "--new-lot",
        "CAB",
        "--vintage",
        "2026",
    )
    assert "already exists" in err["message"]
    err = cli.fails(
        2,
        "blend",
        "add",
        "BL1",
        "--name",
        "X",
        "--target-l",
        "100",
        "--new-lot",
        "EST26",
    )
    assert "--vintage" in err["message"]

    draft_blend(cli)
    # Duplicate component and duplicate plan code conflict.
    err = cli.fails(
        1,
        "blend",
        "component",
        "BL1",
        "--lot",
        "CAB",
        "--percent",
        "10",
    )
    assert err["error"] == "conflict"
    err = cli.fails(
        1,
        "blend",
        "add",
        "BL1",
        "--name",
        "Again",
        "--target-l",
        "10",
        "--dest-lot",
        "CAB",
    )
    assert err["error"] == "conflict"
    # Cannot execute a draft; cancel freezes the plan.
    assert cli.fails(1, "blend", "execute", "BL1")["error"] == "illegal_transition"
    cli.ok("blend", "cancel", "BL1")
    assert cli.fails(1, "blend", "approve", "BL1")["error"] == "illegal_transition"
    assert cli.fails(1, "blend", "trial", "BL1", "--volume-l", "10")["error"] == (
        "illegal_transition"
    )
    listed = cli.ok("blend", "list", "--status", "cancelled")["blends"]
    assert [plan["code"] for plan in listed] == ["BL1"]


def test_destination_cannot_be_component_and_warnings(cli: Cli) -> None:
    cellar_lots(cli)
    cli.ok(
        "lot",
        "add",
        "OLD",
        "--name",
        "Old vine",
        "--vintage",
        "2024",
        "--style",
        "white",
        "--status",
        "ready",
        "--volume-l",
        "500",
    )
    cli.ok(
        "blend",
        "add",
        "BL1",
        "--name",
        "Odd",
        "--target-l",
        "200",
        "--dest-lot",
        "CAB",
    )
    err = cli.fails(
        2,
        "blend",
        "component",
        "BL1",
        "--lot",
        "CAB",
        "--percent",
        "50",
    )
    assert "destination" in err["message"]
    cli.ok("blend", "component", "BL1", "--lot", "MER", "--percent", "50")
    cli.ok("blend", "component", "BL1", "--lot", "OLD", "--percent", "50")
    warnings = cli.ok("blend", "show", "BL1")["warnings"]
    assert any("vintages" in warning for warning in warnings)
    assert any("styles" in warning for warning in warnings)
    # A must lot cannot be a component.
    cli.ok(
        "lot",
        "add",
        "MUST1",
        "--name",
        "Must",
        "--vintage",
        "2026",
        "--status",
        "must",
        "--volume-l",
        "100",
    )
    err = cli.fails(
        1,
        "blend",
        "component",
        "BL1",
        "--lot",
        "MUST1",
        "--percent",
        "5",
    )
    assert err["error"] == "illegal_transition"
