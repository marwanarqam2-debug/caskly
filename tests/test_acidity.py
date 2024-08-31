"""Acidity: balance bands, VA/pH guardrails, dose math, lifecycle."""

from __future__ import annotations

from typing import Any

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
        "context": "ageing",
        "method": "titration",
        "ta_g_l": "6.5",
        "ph": "3.20",
        "on": "2023-11-01",
    }
    merged.update(flags)
    return argv(["acidity", "reading", "add", code], merged)


def read(cli: Cli, code: str, **flags: str | None) -> dict[str, Any]:
    return cli.ok(*reading_argv(code, **flags))


def adjustment_argv(code: str, **flags: str | None) -> list[str]:
    merged: dict[str, str | None] = {
        "lot": "L26-CHA",
        "agent": "tartaric",
        "delta_ta_g_l": "0.5",
        "on": "2023-11-06",
    }
    merged.update(flags)
    return argv(["acidity", "adjustment", "plan", code], merged)


def plan(cli: Cli, code: str, **flags: str | None) -> dict[str, Any]:
    return cli.ok(*adjustment_argv(code, **flags))["adjustment"]


def test_balanced_reading_derives_band_fields(cli: Cli) -> None:
    seed(cli)
    result = read(
        cli,
        "AR1",
        malic_g_l="2.0",
        va_g_l="0.45",
        residual_sugar_g_l="13",
    )
    reading = result["reading"]
    assert result["state"] == "balanced"
    assert reading["assessment"] == "balanced"
    assert reading["ta_g_l"] == "6.5"
    assert reading["ta_band_g_l"] == ["5.5", "8"]
    assert reading["ph_band"] == ["3", "3.4"]
    assert reading["ta_position"] == "in_band"
    assert reading["ph_position"] == "in_band"
    assert reading["ta_delta_to_band_g_l"] == "0"
    assert reading["vessel_code"] == "T1"
    assert reading["va_status"] == "sound"
    assert reading["blend_blocked"] is False
    assert reading["ph_risk"] == "stable"
    # 2.0 g/L malic is 2.24 as tartaric, 34.5% of TA 6.5.
    assert reading["malic_share_of_ta_pct"] == 34.5
    assert reading["sugar_acid_ratio"] == 2.0


def test_assessment_bands_and_boundaries(cli: Cli) -> None:
    seed(cli)
    cases = [
        ("AR1", "5.5", "3.40", "balanced"),
        ("AR2", "8.0", "3.00", "balanced"),
        ("AR3", "5.49", "3.20", "flat"),
        ("AR4", "6.5", "3.41", "flat"),
        ("AR5", "8.01", "3.20", "sharp"),
        ("AR6", "6.5", "2.99", "sharp"),
        ("AR7", "8.5", "3.55", "conflicting"),
        ("AR8", "5.0", "2.95", "conflicting"),
    ]
    for index, (code, ta, ph, expected) in enumerate(cases):
        result = read(cli, code, ta_g_l=ta, ph=ph, on=f"2023-11-{index + 1:02d}")
        assert result["reading"]["assessment"] == expected
        assert result["state"] == expected


def test_ta_delta_to_band_is_signed(cli: Cli) -> None:
    seed(cli)
    low = read(cli, "AR1", ta_g_l="5.0", ph="3.55")["reading"]
    assert low["ta_delta_to_band_g_l"] == "0.5"
    high = read(cli, "AR2", ta_g_l="8.6", ph="3.20", on="2023-11-02")["reading"]
    assert high["ta_delta_to_band_g_l"] == "-0.6"


def test_style_bands_differ_for_red(cli: Cli) -> None:
    seed(cli)
    add_lot(cli, "L26-CAB", style="red")
    # TA 5.0 / pH 3.60 is flat for a white, balanced for a red.
    result = read(cli, "AR1", lot="L26-CAB", ta_g_l="5.0", ph="3.60")
    assert result["reading"]["assessment"] == "balanced"
    assert result["reading"]["ta_band_g_l"] == ["4.5", "7"]


def test_va_status_bands_white(cli: Cli) -> None:
    seed(cli)
    cases = [
        ("AR1", "0.59", "sound", False),
        ("AR2", "0.60", "watch", False),
        ("AR3", "0.89", "watch", False),
        ("AR4", "0.90", "elevated", False),
        ("AR5", "1.07", "elevated", False),
        ("AR6", "1.08", "over_limit", True),
    ]
    for index, (code, va, status, blocked) in enumerate(cases):
        reading = read(cli, code, va_g_l=va, on=f"2023-11-{index + 1:02d}")["reading"]
        assert reading["va_status"] == status
        assert reading["blend_blocked"] is blocked
        assert reading["va_ceiling_g_l"] == "1.08"


def test_va_ceiling_is_higher_for_red(cli: Cli) -> None:
    seed(cli)
    add_lot(cli, "L26-CAB", style="red")
    reading = read(cli, "AR1", lot="L26-CAB", va_g_l="1.19")["reading"]
    assert reading["va_status"] == "elevated"
    assert reading["blend_blocked"] is False
    reading = read(cli, "AR2", lot="L26-CAB", va_g_l="1.20", on="2023-11-02")["reading"]
    assert reading["va_status"] == "over_limit"
    assert reading["blend_blocked"] is True


def test_ph_risk_bands(cli: Cli) -> None:
    seed(cli)
    cases = [
        ("AR1", "3.60", "stable"),
        ("AR2", "3.61", "watch"),
        ("AR3", "3.80", "watch"),
        ("AR4", "3.81", "unstable"),
    ]
    for index, (code, ph, risk) in enumerate(cases):
        reading = read(cli, code, ph=ph, on=f"2023-11-{index + 1:02d}")["reading"]
        assert reading["ph_risk"] == risk


def test_reading_sanity_bounds(cli: Cli) -> None:
    seed(cli)
    for flags in (
        {"ta_g_l": "0"},
        {"ta_g_l": "20.01"},
        {"ph": "2.49"},
        {"ph": "4.51"},
        {"malic_g_l": "15.01"},
        {"va_g_l": "3.001"},
        {"residual_sugar_g_l": "400.1"},
        {"ta_g_l": "6.555"},
    ):
        err = cli.fails(2, *reading_argv("ARX", **flags))
        assert err["error"] == "validation_error"


def test_malic_cannot_exceed_ta(cli: Cli) -> None:
    seed(cli)
    # 6.2 malic is 6.94 as tartaric, past TA 6.5 plus tolerance.
    err = cli.fails(2, *reading_argv("AR1", malic_g_l="6.2"))
    assert "part cannot" in err["message"]
    # 6.0 malic (6.72 as tartaric) is within the 0.30 tolerance
    # and accepted as bench noise.
    read(cli, "AR1", malic_g_l="6.0")


def test_exact_duplicate_reading_refused(cli: Cli) -> None:
    seed(cli)
    read(cli, "AR1", va_g_l="0.45")
    err = cli.fails(2, *reading_argv("AR2", va_g_l="0.45"))
    assert "AR1" in err["message"]
    # A different method the same day is a genuine second look.
    read(cli, "AR2", va_g_l="0.45", method="ftir")


def test_duplicate_code_conflicts(cli: Cli) -> None:
    seed(cli)
    read(cli, "AR1")
    err = cli.fails(1, *reading_argv("ar1", ta_g_l="6.6"))
    assert err["error"] == "conflict"


def test_void_reading_rederives_state(cli: Cli) -> None:
    seed(cli)
    read(cli, "AR1", ta_g_l="5.0", ph="3.55")
    read(cli, "AR2", ta_g_l="6.5", ph="3.20", on="2023-11-02")
    result = cli.ok("acidity", "reading", "void", "AR2", "--reason", "sample swapped")
    assert result["reading"]["status"] == "void"
    assert result["state"] == "flat"
    listed = cli.ok("acidity", "reading", "list", "--lot", "L26-CHA")["readings"]
    assert [item["code"] for item in listed] == ["AR1"]
    listed = cli.ok("acidity", "reading", "list", "--lot", "L26-CHA", "--include-void")[
        "readings"
    ]
    assert len(listed) == 2


def test_void_twice_is_transition_error(cli: Cli) -> None:
    seed(cli)
    read(cli, "AR1")
    cli.ok("acidity", "reading", "void", "AR1", "--reason", "bad sample")
    err = cli.fails(1, "acidity", "reading", "void", "AR1", "--reason", "again")
    assert err["error"] == "illegal_transition"


def test_reading_list_filters(cli: Cli) -> None:
    seed(cli)
    read(cli, "AR1", ta_g_l="5.0", ph="3.55")
    read(cli, "AR2", on="2023-11-02", method="ftir", context="pre_blend")
    flat = cli.ok("acidity", "reading", "list", "--assessment", "flat")["readings"]
    assert [item["code"] for item in flat] == ["AR1"]
    ftir = cli.ok("acidity", "reading", "list", "--method", "ftir")["readings"]
    assert [item["code"] for item in ftir] == ["AR2"]
    pre = cli.ok("acidity", "reading", "list", "--context", "pre_blend")["readings"]
    assert [item["code"] for item in pre] == ["AR2"]


def test_bottled_lot_cannot_be_measured(cli: Cli) -> None:
    seed(cli)
    add_lot(cli, "L26-BOT", status="bottled")
    err = cli.fails(1, *reading_argv("AR1", lot="L26-BOT"))
    assert err["error"] == "illegal_transition"


def test_unknown_lot_is_not_found(cli: Cli) -> None:
    seed(cli)
    err = cli.fails(2, *reading_argv("AR1", lot="NOPE"))
    assert err["error"] == "not_found"


def test_agents_listing(cli: Cli) -> None:
    seed(cli)
    agents = cli.ok("acidity", "agents")["agents"]
    by_name = {item["agent"]: item for item in agents}
    assert len(agents) == 7
    assert by_name["tartaric"]["effectiveness"] == "1"
    assert by_name["citric"]["max_single_delta_ta_g_l"] == "0.5"
    assert by_name["calcium_carbonate"]["direction"] == "deacidify"
    assert by_name["potassium_tartrate"]["effectiveness"] == "0.45"


def test_tartaric_dose_from_delta(cli: Cli) -> None:
    seed(cli)
    read(cli, "AR1", ta_g_l="5.0", ph="3.55")
    adjustment = plan(cli, "AA1", delta_ta_g_l="1.0", budget="25")
    # 1.0 g/L on 2000 L at effectiveness 1.00 is 2000 g.
    assert adjustment["planned_product_g"] == "2000"
    assert adjustment["dose_g_per_l"] == "1"
    assert adjustment["delta_ta_g_l"] == "1"
    assert adjustment["direction"] == "acidify"
    assert adjustment["baseline_code"] == "AR1"
    assert adjustment["projected_ta_g_l"] == "6"
    assert adjustment["status"] == "planned"
    assert adjustment["bench_trial_required"] is False


def test_dose_by_agent_effectiveness(cli: Cli) -> None:
    seed(cli)
    read(cli, "AR1", ta_g_l="5.0", ph="3.55")
    # Each pair is chosen so the dose is a round 1000/2000 g:
    # grams = delta * volume / effectiveness.
    cases = [
        ("AA1", "malic", "0.56", "1000"),
        ("AA2", "lactic", "0.83", "2000"),
        ("AA3", "citric", "0.5", "854.71"),
    ]
    for code, agent, delta, grams in cases:
        adjustment = plan(cli, code, agent=agent, delta_ta_g_l=delta)
        assert adjustment["planned_product_g"] == grams


def test_deacidifier_doses(cli: Cli) -> None:
    seed(cli)
    add_lot(cli, "L26-RED", style="red", volume="1000")
    read(cli, "AR1", lot="L26-RED", ta_g_l="7.5", ph="3.30")
    cases = [
        ("AA1", "potassium_bicarbonate", "0.75", "1000"),
        ("AA2", "potassium_tartrate", "0.45", "1000"),
    ]
    for code, agent, delta, grams in cases:
        adjustment = plan(cli, code, lot="L26-RED", agent=agent, delta_ta_g_l=delta)
        assert adjustment["planned_product_g"] == grams
        assert adjustment["direction"] == "deacidify"
        assert adjustment["delta_ta_g_l"] == f"-{delta}"


def test_target_ta_plan(cli: Cli) -> None:
    seed(cli)
    read(cli, "AR1", ta_g_l="5.0", ph="3.55")
    adjustment = plan(cli, "AA1", delta_ta_g_l=None, target_ta_g_l="6.0")
    assert adjustment["delta_ta_g_l"] == "1"
    assert adjustment["target_ta_g_l"] == "6"
    assert adjustment["planned_product_g"] == "2000"


def test_target_ta_wrong_direction_refused(cli: Cli) -> None:
    seed(cli)
    read(cli, "AR1", ta_g_l="6.5", ph="3.20")
    err = cli.fails(
        2,
        *adjustment_argv("AA1", delta_ta_g_l=None, target_ta_g_l="5.5"),
    )
    assert "deacidify" in err["message"]
    err = cli.fails(
        2,
        *adjustment_argv(
            "AA1",
            agent="calcium_carbonate",
            delta_ta_g_l=None,
            target_ta_g_l="7.5",
        ),
    )
    assert "acidify" in err["message"]


def test_target_ta_already_met_refused(cli: Cli) -> None:
    seed(cli)
    read(cli, "AR1", ta_g_l="6.5", ph="3.20")
    err = cli.fails(
        2,
        *adjustment_argv("AA1", delta_ta_g_l=None, target_ta_g_l="6.5"),
    )
    assert "already measures" in err["message"]


def test_exactly_one_target_required(cli: Cli) -> None:
    seed(cli)
    read(cli, "AR1")
    cli.fails(2, *adjustment_argv("AA1", target_ta_g_l="7.0"))
    cli.fails(2, *adjustment_argv("AA1", delta_ta_g_l=None))


def test_target_without_baseline_refused(cli: Cli) -> None:
    seed(cli)
    err = cli.fails(
        2,
        *adjustment_argv("AA1", delta_ta_g_l=None, target_ta_g_l="6.0"),
    )
    assert "baseline" in err["message"]
    # A bare delta without any reading is allowed, unverifiable.
    adjustment = plan(cli, "AA1")
    assert adjustment["baseline_code"] is None
    assert adjustment["projected_ta_g_l"] is None


def test_agent_cap_enforced(cli: Cli) -> None:
    seed(cli)
    read(cli, "AR1", ta_g_l="5.0", ph="3.55")
    err = cli.fails(2, *adjustment_argv("AA1", agent="citric", delta_ta_g_l="0.51"))
    assert "at most 0.5" in err["message"]
    err = cli.fails(2, *adjustment_argv("AA1", delta_ta_g_l="2.51"))
    assert "at most 2.5" in err["message"]


def test_large_adjustment_needs_bench_trial(cli: Cli) -> None:
    seed(cli)
    read(cli, "AR1", ta_g_l="4.5", ph="3.60")
    err = cli.fails(2, *adjustment_argv("AA1", delta_ta_g_l="1.01"))
    assert "bench trial" in err["message"]
    adjustment = plan(
        cli,
        "AA1",
        delta_ta_g_l="1.5",
        bench_trial_on="2023-11-05",
        bench_trial_ta_g_l="5.9",
    )
    assert adjustment["bench_trial_required"] is True
    assert adjustment["bench_trial_ta_g_l"] == "5.9"
    assert adjustment["planned_product_g"] == "3000"


def test_bench_trial_must_move_the_right_way(cli: Cli) -> None:
    seed(cli)
    read(cli, "AR1", ta_g_l="4.5", ph="3.60")
    err = cli.fails(
        2,
        *adjustment_argv(
            "AA1",
            delta_ta_g_l="1.5",
            bench_trial_on="2023-11-05",
            bench_trial_ta_g_l="4.4",
        ),
    )
    assert "did not move" in err["message"]


def test_bench_trial_pairing_and_date(cli: Cli) -> None:
    seed(cli)
    read(cli, "AR1", ta_g_l="4.5", ph="3.60")
    cli.fails(
        2,
        *adjustment_argv("AA1", delta_ta_g_l="1.5", bench_trial_on="2023-11-05"),
    )
    cli.fails(
        2,
        *adjustment_argv(
            "AA1",
            delta_ta_g_l="1.5",
            bench_trial_on="2023-11-07",
            bench_trial_ta_g_l="5.9",
        ),
    )


def test_projected_ta_window_gate(cli: Cli) -> None:
    seed(cli)
    read(cli, "AR1", ta_g_l="10.8", ph="3.10")
    err = cli.fails(2, *adjustment_argv("AA1", delta_ta_g_l="0.5"))
    assert "projects TA to 11.3" in err["message"]
    adjustment = plan(cli, "AA1", delta_ta_g_l="0.5", override_reason="ice wine must")
    assert adjustment["override_reason"] == "ice wine must"


def test_ph_direction_gates(cli: Cli) -> None:
    seed(cli)
    read(cli, "AR1", ta_g_l="8.5", ph="2.85")
    err = cli.fails(2, *adjustment_argv("AA1", delta_ta_g_l="0.5"))
    assert "pH 2.85" in err["message"]
    add_lot(cli, "L26-FLAT", style="red")
    read(cli, "AR2", lot="L26-FLAT", ta_g_l="4.0", ph="3.95")
    err = cli.fails(
        2,
        *adjustment_argv(
            "AA2",
            lot="L26-FLAT",
            agent="potassium_bicarbonate",
            delta_ta_g_l="0.5",
        ),
    )
    assert "pH 3.95" in err["message"]


def test_va_blocked_lot_needs_override(cli: Cli) -> None:
    seed(cli)
    read(cli, "AR1", ta_g_l="5.0", ph="3.55", va_g_l="1.20")
    err = cli.fails(2, *adjustment_argv("AA1"))
    assert "blend-blocked" in err["message"]
    plan(cli, "AA1", override_reason="VA treatment running in parallel")


def test_baseline_anchor_rules(cli: Cli) -> None:
    seed(cli)
    add_lot(cli, "L26-OTH")
    read(cli, "AR1")
    read(cli, "AR2", lot="L26-OTH")
    err = cli.fails(2, *adjustment_argv("AA1", reading="AR2"))
    assert "belongs to lot" in err["message"]
    cli.ok("acidity", "reading", "void", "AR1", "--reason", "bad")
    err = cli.fails(1, *adjustment_argv("AA1", reading="AR1"))
    assert err["error"] == "illegal_transition"


def test_empty_lot_cannot_be_adjusted(cli: Cli) -> None:
    seed(cli)
    add_lot(cli, "L26-EMPTY", volume="0")
    err = cli.fails(2, *adjustment_argv("AA1", lot="L26-EMPTY"))
    assert "holds no wine" in err["message"]


def test_due_before_planned_refused(cli: Cli) -> None:
    seed(cli)
    read(cli, "AR1")
    cli.fails(2, *adjustment_argv("AA1", due="2023-11-01"))


def test_approve_then_done_happy_path(cli: Cli) -> None:
    seed(cli)
    read(cli, "AR1", ta_g_l="5.0", ph="3.55")
    plan(cli, "AA1", delta_ta_g_l="1.0", budget="25")
    approved = cli.ok("acidity", "adjustment", "approve", "AA1", "--on", "2023-11-06")[
        "adjustment"
    ]
    assert approved["status"] == "approved"
    assert approved["approved_by"] == "marwan"
    read(cli, "AR2", ta_g_l="5.95", ph="3.38", on="2023-11-12")
    result = cli.ok(
        "acidity",
        "adjustment",
        "done",
        "AA1",
        "--result-reading",
        "AR2",
        "--actual-cost",
        "24.50",
        "--on",
        "2023-11-12",
    )
    adjustment = result["adjustment"]
    assert adjustment["status"] == "done"
    assert adjustment["achieved_delta_ta_g_l"] == "0.95"
    assert adjustment["variance_ta_g_l"] == "-0.05"
    assert adjustment["variance_flag"] is False
    assert adjustment["target_met"] is True
    assert adjustment["actual_product_g"] == "2000"
    assert adjustment["variance"] == "-$0.50"
    assert result["state"] == "balanced"


def test_done_before_approve_refused(cli: Cli) -> None:
    seed(cli)
    read(cli, "AR1", ta_g_l="5.0", ph="3.55")
    plan(cli, "AA1")
    err = cli.fails(1, "acidity", "adjustment", "done", "AA1")
    assert "not approved" in err["message"]


def test_approve_twice_refused(cli: Cli) -> None:
    seed(cli)
    read(cli, "AR1", ta_g_l="5.0", ph="3.55")
    plan(cli, "AA1")
    cli.ok("acidity", "adjustment", "approve", "AA1", "--on", "2023-11-06")
    err = cli.fails(1, "acidity", "adjustment", "approve", "AA1", "--on", "2023-11-07")
    assert err["error"] == "illegal_transition"


def test_large_adjustment_needs_second_approver(cli: Cli) -> None:
    seed(cli)
    read(cli, "AR1", ta_g_l="4.5", ph="3.60")
    plan(
        cli,
        "AA1",
        delta_ta_g_l="1.5",
        bench_trial_on="2023-11-05",
        bench_trial_ta_g_l="5.9",
    )
    err = cli.fails(1, "acidity", "adjustment", "approve", "AA1", "--on", "2023-11-06")
    assert "someone other" in err["message"]
    approved = cli.ok(
        "acidity",
        "adjustment",
        "approve",
        "AA1",
        "--on",
        "2023-11-06",
        actor="winemaker",
    )["adjustment"]
    assert approved["approved_by"] == "winemaker"


def test_approval_before_planning_refused(cli: Cli) -> None:
    seed(cli)
    read(cli, "AR1", ta_g_l="5.0", ph="3.55")
    plan(cli, "AA1")
    cli.fails(2, "acidity", "adjustment", "approve", "AA1", "--on", "2023-11-01")


def test_cancel_from_planned_and_approved(cli: Cli) -> None:
    seed(cli)
    read(cli, "AR1", ta_g_l="5.0", ph="3.55")
    plan(cli, "AA1")
    cancelled = cli.ok(
        "acidity", "adjustment", "cancel", "AA1", "--reason", "blend instead"
    )["adjustment"]
    assert cancelled["status"] == "cancelled"
    plan(cli, "AA2")
    cli.ok("acidity", "adjustment", "approve", "AA2", "--on", "2023-11-06")
    cancelled = cli.ok(
        "acidity", "adjustment", "cancel", "AA2", "--reason", "tank moved"
    )["adjustment"]
    assert cancelled["status"] == "cancelled"
    err = cli.fails(1, "acidity", "adjustment", "cancel", "AA2", "--reason", "again")
    assert err["error"] == "illegal_transition"


def test_result_reading_rules(cli: Cli) -> None:
    seed(cli)
    add_lot(cli, "L26-OTH")
    read(cli, "AR1", ta_g_l="5.0", ph="3.55", on="2023-11-01")
    read(cli, "AR0", ta_g_l="5.1", ph="3.50", on="2023-10-20")
    read(cli, "ARX", lot="L26-OTH", on="2023-11-10")
    plan(cli, "AA1", delta_ta_g_l="1.0", reading="AR1")
    cli.ok("acidity", "adjustment", "approve", "AA1", "--on", "2023-11-06")
    # Baseline cannot verify itself.
    cli.fails(
        2,
        "acidity",
        "adjustment",
        "done",
        "AA1",
        "--result-reading",
        "AR1",
        "--on",
        "2023-11-12",
    )
    # A reading from before planning cannot verify it.
    cli.fails(
        2,
        "acidity",
        "adjustment",
        "done",
        "AA1",
        "--result-reading",
        "AR0",
        "--on",
        "2023-11-12",
    )
    # Another lot's reading cannot verify it.
    cli.fails(
        2,
        "acidity",
        "adjustment",
        "done",
        "AA1",
        "--result-reading",
        "ARX",
        "--on",
        "2023-11-12",
    )


def test_done_without_result_is_unverified(cli: Cli) -> None:
    seed(cli)
    read(cli, "AR1", ta_g_l="5.0", ph="3.55")
    plan(cli, "AA1", delta_ta_g_l="1.0")
    cli.ok("acidity", "adjustment", "approve", "AA1", "--on", "2023-11-06")
    result = cli.ok("acidity", "adjustment", "done", "AA1", "--on", "2023-11-08")
    assert result["state"] == "adjusted_unverified"
    assert result["adjustment"]["achieved_delta_ta_g_l"] is None
    assert result["adjustment"]["target_met"] is None
    # A fresh reading after the dose settles the state again.
    settled = read(cli, "AR2", ta_g_l="6.0", ph="3.35", on="2023-11-15")
    assert settled["state"] == "balanced"


def test_variance_flag_on_shortfall(cli: Cli) -> None:
    seed(cli)
    read(cli, "AR1", ta_g_l="5.0", ph="3.55")
    plan(cli, "AA1", delta_ta_g_l="1.0")
    cli.ok("acidity", "adjustment", "approve", "AA1", "--on", "2023-11-06")
    read(cli, "AR2", ta_g_l="5.4", ph="3.48", on="2023-11-12")
    adjustment = cli.ok(
        "acidity",
        "adjustment",
        "done",
        "AA1",
        "--result-reading",
        "AR2",
        "--on",
        "2023-11-12",
    )["adjustment"]
    assert adjustment["achieved_delta_ta_g_l"] == "0.4"
    assert adjustment["variance_ta_g_l"] == "-0.6"
    assert adjustment["variance_flag"] is True
    assert adjustment["target_met"] is False


def test_deacidify_achieved_delta(cli: Cli) -> None:
    seed(cli)
    add_lot(cli, "L26-RED", style="red", volume="1000")
    read(cli, "AR1", lot="L26-RED", ta_g_l="7.5", ph="3.30")
    plan(
        cli,
        "AA1",
        lot="L26-RED",
        agent="calcium_carbonate",
        delta_ta_g_l="1.5",
        bench_trial_on="2023-11-05",
        bench_trial_ta_g_l="6.1",
    )
    cli.ok(
        "acidity",
        "adjustment",
        "approve",
        "AA1",
        "--on",
        "2023-11-06",
        actor="winemaker",
    )
    read(cli, "AR2", lot="L26-RED", ta_g_l="6.05", ph="3.45", on="2023-11-12")
    adjustment = cli.ok(
        "acidity",
        "adjustment",
        "done",
        "AA1",
        "--result-reading",
        "AR2",
        "--on",
        "2023-11-12",
    )["adjustment"]
    # 1.5 g/L on 1000 L of CaCO3 at 1.50 effectiveness is 1000 g.
    assert adjustment["planned_product_g"] == "1000"
    assert adjustment["achieved_delta_ta_g_l"] == "-1.45"
    assert adjustment["variance_flag"] is False
    assert adjustment["target_met"] is True


def test_actual_product_and_cost_defaults(cli: Cli) -> None:
    seed(cli)
    read(cli, "AR1", ta_g_l="5.0", ph="3.55")
    plan(cli, "AA1", delta_ta_g_l="1.0", budget="25")
    cli.ok("acidity", "adjustment", "approve", "AA1", "--on", "2023-11-06")
    adjustment = cli.ok(
        "acidity",
        "adjustment",
        "done",
        "AA1",
        "--actual-product-g",
        "1950",
        "--on",
        "2023-11-08",
    )["adjustment"]
    assert adjustment["actual_product_g"] == "1950"
    assert adjustment["actual_cost"] == "$25.00"
    assert adjustment["variance"] == "$0.00"


def test_adjustment_list_filters(cli: Cli) -> None:
    seed(cli)
    read(cli, "AR1", ta_g_l="5.0", ph="3.55")
    plan(cli, "AA1")
    plan(cli, "AA2", agent="malic", delta_ta_g_l="0.56")
    malic = cli.ok("acidity", "adjustment", "list", "--agent", "malic")["adjustments"]
    assert [item["code"] for item in malic] == ["AA2"]
    planned = cli.ok("acidity", "adjustment", "list", "--status", "planned")[
        "adjustments"
    ]
    assert len(planned) == 2
    acidify = cli.ok("acidity", "adjustment", "list", "--direction", "acidify")[
        "adjustments"
    ]
    assert len(acidify) == 2
    deacidify = cli.ok("acidity", "adjustment", "list", "--direction", "deacidify")[
        "adjustments"
    ]
    assert deacidify == []


def test_lot_view_aggregates(cli: Cli) -> None:
    seed(cli)
    read(cli, "AR1", ta_g_l="5.0", ph="3.55", va_g_l="0.45")
    plan(cli, "AA1", delta_ta_g_l="1.0", budget="25")
    cli.ok("acidity", "adjustment", "approve", "AA1", "--on", "2023-11-06")
    read(cli, "AR2", ta_g_l="5.4", ph="3.48", on="2023-11-12")
    cli.ok(
        "acidity",
        "adjustment",
        "done",
        "AA1",
        "--result-reading",
        "AR2",
        "--actual-cost",
        "30",
        "--on",
        "2023-11-12",
    )
    plan(cli, "AA2", delta_ta_g_l="0.5", budget="10", on="2023-11-13")
    view = cli.ok("acidity", "lot", "--lot", "L26-CHA")
    assert view["state"] == "flat"
    assert view["trend_ta_g_l"] == "0.4"
    assert view["trend_ph"] == "-0.07"
    assert view["readings_recorded"] == 2
    assert view["adjustments_done"] == 1
    assert view["adjustments_planned"] == 1
    assert view["variance_flagged"] == 1
    assert view["spend"] == "$30.00"
    assert view["planned_budget"] == "$10.00"
    assert view["blend_blocked"] is False


def test_unmeasured_lot_view(cli: Cli) -> None:
    seed(cli)
    view = cli.ok("acidity", "lot", "--lot", "L26-CHA")
    assert view["state"] == "unmeasured"
    assert view["latest_reading"] is None
    assert view["ph_risk"] is None


def test_report_rollup(cli: Cli) -> None:
    seed(cli)
    read(cli, "AR1", ta_g_l="5.0", ph="3.55", va_g_l="0.45")
    add_lot(cli, "L26-VA", style="red")
    read(
        cli,
        "AR2",
        lot="L26-VA",
        ta_g_l="5.5",
        ph="3.90",
        va_g_l="1.30",
    )
    add_lot(cli, "L26-NEW")
    plan(cli, "AA1", delta_ta_g_l="1.0", budget="25", due="2023-11-10")
    plan(cli, "AA2", delta_ta_g_l="0.5", due="2023-11-20")
    report = cli.ok("acidity", "report", "--as-of", "2023-11-15")
    assert report["lots_considered"] == 3
    assert report["lots_by_state"]["flat"] == 2
    assert report["lots_by_state"]["unmeasured"] == 1
    assert [item["lot_code"] for item in report["outside_band_lots"]] == [
        "L26-CHA",
        "L26-VA",
    ]
    assert [item["lot_code"] for item in report["va_watchlist"]] == ["L26-VA"]
    assert [item["lot_code"] for item in report["blend_blocked_lots"]] == ["L26-VA"]
    assert [item["lot_code"] for item in report["ph_unstable_lots"]] == ["L26-VA"]
    assert [item["code"] for item in report["overdue_adjustments"]] == ["AA1"]
    assert [item["code"] for item in report["due_within_7_days"]] == ["AA2"]
    assert len(report["pending_adjustments"]) == 2
    assert report["average_latest_ta_g_l"] == "5.25"
    assert report["readings_recorded"] == 2
    assert report["planned_budget"] == "$25.00"


def test_report_history_and_variance(cli: Cli) -> None:
    seed(cli)
    read(cli, "AR1", ta_g_l="5.0", ph="3.55")
    plan(cli, "AA1", delta_ta_g_l="1.0", budget="25")
    cli.ok("acidity", "adjustment", "approve", "AA1", "--on", "2023-11-06")
    read(cli, "AR2", ta_g_l="5.4", ph="3.48", on="2023-11-12")
    cli.ok(
        "acidity",
        "adjustment",
        "done",
        "AA1",
        "--result-reading",
        "AR2",
        "--actual-cost",
        "30",
        "--on",
        "2023-11-12",
    )
    report = cli.ok("acidity", "report", "--as-of", "2023-11-15")
    assert report["adjustments_done"] == 1
    history = report["adjustment_history"]
    assert history[0]["code"] == "AA1"
    assert history[0]["delta_ta_g_l"] == "1"
    assert history[0]["achieved_delta_ta_g_l"] == "0.4"
    assert [item["code"] for item in report["variance_flagged_adjustments"]] == ["AA1"]
    assert report["spend"] == "$30.00"


def test_mutation_requires_actor(cli: Cli) -> None:
    seed(cli)
    err = cli.fails(2, *reading_argv("AR1"), actor=None)
    assert err["error"] == "validation_error"
    # Reads work without an actor.
    assert cli.ok("acidity", "agents", actor=None)["agents"]


def test_audit_trail(cli: Cli) -> None:
    seed(cli)
    read(cli, "AR1", ta_g_l="5.0", ph="3.55")
    plan(cli, "AA1")
    cli.ok("acidity", "adjustment", "approve", "AA1", "--on", "2023-11-06")
    audit = cli.ok("audit", "--entity", "acidity_adjustments")["audit"]
    actions = [entry["action"] for entry in audit]
    assert actions == ["acidity.adjustment.approve", "acidity.adjustment.plan"]
