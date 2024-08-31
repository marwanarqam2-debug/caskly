"""Additions: agent compatibility, bench ladders, dose arithmetic."""

from __future__ import annotations

from typing import Any

import pytest
from helpers import Cli


@pytest.fixture()
def cli(tmp_path: Any, capsys: pytest.CaptureFixture[str]) -> Cli:
    c = Cli(tmp_path / "caskly.db", capsys)
    c.seed_vineyard()
    c.ok(
        "vessel",
        "add",
        "T1",
        "--kind",
        "tank",
        "--capacity-l",
        "5000",
        "--material",
        "stainless",
        "--location",
        "tank hall",
    )
    c.ok(
        "lot",
        "add",
        "L26-CHA",
        "--name",
        "North Chardonnay",
        "--vintage",
        "2023",
        "--style",
        "white",
        "--variety",
        "Chardonnay",
        "--status",
        "ready",
        "--volume-l",
        "2000",
        "--vessel",
        "T1",
        "--started-on",
        "2023-09-20",
    )
    return c


def agent(cli: Cli, code: str = "BENT1", **over: str) -> dict[str, Any]:
    flags = {
        "--name": "Sodium bentonite",
        "--category": "fining_mineral",
        "--form": "powder",
        "--purpose": "protein_stability",
        "--max-dose-g-hl": "100",
        "--typical-min-g-hl": "20",
        "--typical-max-g-hl": "60",
        "--unit-cost-per-kg": "4.00",
    }
    flags.update(over)
    argv = ["additions", "agent", "add", code]
    for flag, value in flags.items():
        if value:
            argv += [flag, value]
    return cli.ok(*argv)["agent"]


def egg_white(cli: Cli, code: str = "EGG1") -> dict[str, Any]:
    return agent(
        cli,
        code,
        **{
            "--name": "Egg white powder",
            "--category": "fining_protein",
            "--allergen-source": "egg",
            "--purpose": "phenolic_softening",
            "--max-dose-g-hl": "15",
            "--typical-min-g-hl": "3",
            "--typical-max-g-hl": "10",
            "--unit-cost-per-kg": "30.00",
        },
    )


def plan(cli: Cli, code: str = "ADD1", **over: str) -> dict[str, Any]:
    flags = {
        "--lot": "L26-CHA",
        "--agent": "BENT1",
        "--purpose": "protein_stability",
        "--dose-g-hl": "40",
        "--on": "2023-11-01",
    }
    flags.update(over)
    argv = ["additions", "plan", code]
    for flag, value in flags.items():
        if value:
            argv += [flag, value]
    return cli.ok(*argv)["addition"]


def apply(cli: Cli, code: str = "ADD1", **over: str) -> dict[str, Any]:
    flags = {
        "--preparation-note": "hydrated 1:10 in water, rested 12h",
        "--settling-days": "7",
        "--on": "2023-11-02",
    }
    flags.update(over)
    argv = ["additions", "apply", code]
    for flag, value in flags.items():
        if value:
            argv += [flag, value]
    return cli.ok(*argv)["addition"]


def test_agent_view_derives_labelling_and_usage(cli: Cli) -> None:
    view = agent(cli)
    assert view["max_dose_g_hl"] == "100"
    assert view["typical_min_g_hl"] == "20"
    assert view["unit_cost_per_kg"] == "$4.00"
    assert view["purposes"] == ["protein_stability"]
    assert view["labelling_required"] is False
    assert view["additions"] == 0
    assert view["grams_used"] == "0"
    egg = egg_white(cli)
    assert egg["labelling_required"] is True
    assert egg["allergen_source"] == "egg"


def test_protein_fining_must_declare_allergen(cli: Cli) -> None:
    err = cli.fails(
        2,
        "additions",
        "agent",
        "add",
        "CASEIN",
        "--name",
        "Casein",
        "--category",
        "fining_protein",
        "--form",
        "powder",
        "--purpose",
        "clarity",
        "--max-dose-g-hl",
        "50",
    )
    assert "must declare its allergen" in str(err)


def test_mineral_fining_cannot_invent_allergen(cli: Cli) -> None:
    err = cli.fails(
        2,
        "additions",
        "agent",
        "add",
        "BENTX",
        "--name",
        "Bentonite",
        "--category",
        "fining_mineral",
        "--form",
        "powder",
        "--allergen-source",
        "egg",
        "--purpose",
        "clarity",
        "--max-dose-g-hl",
        "100",
    )
    assert "declare allergen source none" in str(err)


def test_carbon_must_be_for_colour_or_aroma(cli: Cli) -> None:
    err = cli.fails(
        2,
        "additions",
        "agent",
        "add",
        "CARB1",
        "--name",
        "Carbon",
        "--category",
        "adsorbent",
        "--form",
        "powder",
        "--purpose",
        "clarity",
        "--max-dose-g-hl",
        "100",
    )
    assert "real purposes" in str(err)
    ok = agent(
        cli,
        "CARB1",
        **{
            "--name": "Activated carbon",
            "--category": "adsorbent",
            "--purpose": "colour_stripping",
            "--typical-min-g-hl": "",
            "--typical-max-g-hl": "",
        },
    )
    assert ok["category"] == "adsorbent"


def test_sheet_form_only_for_finings(cli: Cli) -> None:
    err = cli.fails(
        2,
        "additions",
        "agent",
        "add",
        "TAN1",
        "--name",
        "Tannin sheet",
        "--category",
        "tannin",
        "--form",
        "sheet",
        "--purpose",
        "phenolic_softening",
        "--max-dose-g-hl",
        "30",
    )
    assert "sheet form is a fining sheet" in str(err)


def test_typical_range_must_sit_inside_cap(cli: Cli) -> None:
    err = cli.fails(
        2,
        "additions",
        "agent",
        "add",
        "B1",
        "--name",
        "B",
        "--category",
        "fining_mineral",
        "--form",
        "powder",
        "--purpose",
        "clarity",
        "--max-dose-g-hl",
        "50",
        "--typical-min-g-hl",
        "20",
        "--typical-max-g-hl",
        "60",
    )
    assert "passes the agent's own max dose" in str(err)
    err = cli.fails(
        2,
        "additions",
        "agent",
        "add",
        "B2",
        "--name",
        "B",
        "--category",
        "fining_mineral",
        "--form",
        "powder",
        "--purpose",
        "clarity",
        "--max-dose-g-hl",
        "50",
        "--typical-min-g-hl",
        "20",
    )
    assert "needs both" in str(err)


def test_duplicate_agent_code_conflicts(cli: Cli) -> None:
    agent(cli)
    err = cli.fails(
        1,
        "additions",
        "agent",
        "add",
        "BENT1",
        "--name",
        "Again",
        "--category",
        "fining_mineral",
        "--form",
        "powder",
        "--purpose",
        "clarity",
        "--max-dose-g-hl",
        "100",
    )
    assert "already exists" in str(err)


def test_agent_list_filters(cli: Cli) -> None:
    agent(cli)
    egg_white(cli)
    all_agents = cli.ok("additions", "agent", "list")["agents"]
    assert [a["code"] for a in all_agents] == ["BENT1", "EGG1"] or len(all_agents) == 2
    labelling = cli.ok("additions", "agent", "list", "--labelling-required")["agents"]
    assert [a["code"] for a in labelling] == ["EGG1"]
    mineral = cli.ok("additions", "agent", "list", "--category", "fining_mineral")[
        "agents"
    ]
    assert [a["code"] for a in mineral] == ["BENT1"]


def test_retire_blocked_by_live_addition(cli: Cli) -> None:
    agent(cli)
    plan(cli)
    err = cli.fails(1, "additions", "agent", "retire", "BENT1", "--reason", "old stock")
    assert "live addition" in str(err)
    cli.ok("additions", "cancel", "ADD1", "--reason", "changed mind")
    retired = cli.ok("additions", "agent", "retire", "BENT1", "--reason", "old stock")[
        "agent"
    ]
    assert retired["status"] == "retired"
    err = cli.fails(1, "additions", "agent", "retire", "BENT1", "--reason", "again")
    assert "already retired" in str(err)
    err = cli.fails(
        1,
        "additions",
        "plan",
        "ADD2",
        "--lot",
        "L26-CHA",
        "--agent",
        "BENT1",
        "--purpose",
        "protein_stability",
        "--dose-g-hl",
        "40",
    )
    assert "retired" in str(err)


def trial(cli: Cli, code: str = "TR1", **over: str) -> dict[str, Any]:
    flags = {
        "--lot": "L26-CHA",
        "--agent": "BENT1",
        "--purpose": "protein_stability",
        "--on": "2023-10-20",
    }
    flags.update(over)
    argv = ["additions", "trial", "open", code]
    for flag, value in flags.items():
        if value:
            argv += [flag, value]
    return cli.ok(*argv)["trial"]


def dose(cli: Cli, code: str, dose_g_hl: str, score: str) -> dict[str, Any]:
    return cli.ok(
        "additions",
        "trial",
        "dose",
        code,
        "--dose-g-hl",
        dose_g_hl,
        "--score",
        score,
        "--on",
        "2023-10-22",
    )["trial"]


def test_bench_ladder_recommends_lowest_dose_on_target(cli: Cli) -> None:
    agent(cli)
    view = trial(cli)
    assert view["status"] == "open"
    assert view["recommended_dose_g_hl"] is None
    dose(cli, "TR1", "20", "2")
    dose(cli, "TR1", "40", "4")
    view = dose(cli, "TR1", "60", "5")
    assert view["recommended_dose_g_hl"] == "40"
    assert [d["meets_target"] for d in view["doses"]] == [False, True, True]
    concluded = cli.ok("additions", "trial", "conclude", "TR1", "--on", "2023-10-25")[
        "trial"
    ]
    assert concluded["status"] == "concluded"
    assert concluded["chosen_dose_g_hl"] == "40"


def test_bench_ladder_refuses_duplicate_rung(cli: Cli) -> None:
    agent(cli)
    trial(cli)
    dose(cli, "TR1", "40", "3")
    err = cli.fails(
        1,
        "additions",
        "trial",
        "dose",
        "TR1",
        "--dose-g-hl",
        "40",
        "--score",
        "4",
        "--on",
        "2023-10-22",
    )
    assert "two rungs at the same height" in str(err)


def test_bench_conclude_needs_two_rungs(cli: Cli) -> None:
    agent(cli)
    trial(cli)
    dose(cli, "TR1", "40", "5")
    err = cli.fails(2, "additions", "trial", "conclude", "TR1")
    assert "at least two trialled doses" in str(err)


def test_bench_conclude_untrialled_dose_needs_override(cli: Cli) -> None:
    agent(cli)
    trial(cli)
    dose(cli, "TR1", "20", "2")
    dose(cli, "TR1", "40", "4")
    err = cli.fails(
        2,
        "additions",
        "trial",
        "conclude",
        "TR1",
        "--chosen-dose-g-hl",
        "30",
    )
    assert "was not trialled" in str(err)
    concluded = cli.ok(
        "additions",
        "trial",
        "conclude",
        "TR1",
        "--chosen-dose-g-hl",
        "30",
        "--override",
        "interpolated between rungs",
    )["trial"]
    assert concluded["chosen_dose_g_hl"] == "30"


def test_bench_no_dose_on_target_needs_override(cli: Cli) -> None:
    agent(cli)
    trial(cli)
    dose(cli, "TR1", "20", "1")
    dose(cli, "TR1", "40", "2")
    err = cli.fails(2, "additions", "trial", "conclude", "TR1")
    assert "no trialled dose met the target" in str(err)
    concluded = cli.ok(
        "additions",
        "trial",
        "conclude",
        "TR1",
        "--chosen-dose-g-hl",
        "40",
        "--override",
        "best available, re-trial after racking",
    )["trial"]
    assert concluded["chosen_dose_g_hl"] == "40"
    assert concluded["recommended_dose_g_hl"] is None


def test_bench_abandon_and_closed_trial_refusals(cli: Cli) -> None:
    agent(cli)
    trial(cli)
    abandoned = cli.ok(
        "additions",
        "trial",
        "abandon",
        "TR1",
        "--reason",
        "lot blended",
        "--on",
        "2023-10-23",
    )["trial"]
    assert abandoned["status"] == "abandoned"
    err = cli.fails(
        1,
        "additions",
        "trial",
        "dose",
        "TR1",
        "--dose-g-hl",
        "40",
        "--score",
        "4",
    )
    assert "not open" in str(err)
    listed = cli.ok("additions", "trial", "list", "--status", "abandoned")["trials"]
    assert [t["code"] for t in listed] == ["TR1"]


def test_trial_purpose_must_be_catalogued(cli: Cli) -> None:
    agent(cli)
    err = cli.fails(
        2,
        "additions",
        "trial",
        "open",
        "TR9",
        "--lot",
        "L26-CHA",
        "--agent",
        "BENT1",
        "--purpose",
        "aroma",
    )
    assert "not aroma" in str(err)


def test_plan_derives_grams_and_cost_from_volume(cli: Cli) -> None:
    agent(cli)
    view = plan(cli)  # 40 g/hL on 2000 L = 800 g
    assert view["planned_grams"] == "800"
    assert view["dose_g_hl"] == "40"
    assert view["planned_cost"] == "$3.20"  # 0.8 kg at $4/kg
    assert view["status"] == "planned"
    assert view["dose_over_agent_max"] is False


def test_plan_over_cap_needs_override(cli: Cli) -> None:
    agent(cli)
    err = cli.fails(
        2,
        "additions",
        "plan",
        "ADD9",
        "--lot",
        "L26-CHA",
        "--agent",
        "BENT1",
        "--purpose",
        "protein_stability",
        "--dose-g-hl",
        "120",
    )
    assert "passes BENT1's max dose" in str(err)
    view = plan(
        cli,
        "ADD9",
        **{
            "--dose-g-hl": "120",
            "--override": "heat-unstable lot",
        },
    )
    assert view["dose_over_agent_max"] is True


def test_plan_must_follow_concluded_bench(cli: Cli) -> None:
    agent(cli)
    trial(cli)
    dose(cli, "TR1", "20", "2")
    dose(cli, "TR1", "40", "4")
    cli.ok("additions", "trial", "conclude", "TR1", "--on", "2023-10-25")
    err = cli.fails(
        2,
        "additions",
        "plan",
        "ADD9",
        "--lot",
        "L26-CHA",
        "--agent",
        "BENT1",
        "--purpose",
        "protein_stability",
        "--dose-g-hl",
        "60",
    )
    assert "away from bench trial TR1" in str(err)
    view = plan(cli, "ADD9", **{"--dose-g-hl": "48"})  # within 25%
    assert view["bench_trial_set_id"] is not None


def test_one_unracked_fining_per_lot(cli: Cli) -> None:
    agent(cli)
    egg_white(cli)
    plan(cli)
    err = cli.fails(
        1,
        "additions",
        "plan",
        "ADD2",
        "--lot",
        "L26-CHA",
        "--agent",
        "EGG1",
        "--purpose",
        "phenolic_softening",
        "--dose-g-hl",
        "5",
    )
    assert "un-racked fining" in str(err)


def test_non_fining_may_stack_on_fining(cli: Cli) -> None:
    agent(cli)
    agent(
        cli,
        "DAP1",
        **{
            "--name": "DAP nutrient",
            "--category": "nutrient",
            "--form": "granule",
            "--purpose": "fermentation_nutrition",
            "--max-dose-g-hl": "100",
            "--typical-min-g-hl": "",
            "--typical-max-g-hl": "",
        },
    )
    plan(cli)
    view = plan(
        cli,
        "ADD2",
        **{
            "--agent": "DAP1",
            "--purpose": "fermentation_nutrition",
            "--dose-g-hl": "25",
        },
    )
    assert view["status"] == "planned"


def test_apply_powder_fining_needs_preparation_and_settling(
    cli: Cli,
) -> None:
    agent(cli)
    plan(cli)
    err = cli.fails(2, "additions", "apply", "ADD1", "--settling-days", "7")
    assert "preparation-note" in str(err)
    err = cli.fails(
        2,
        "additions",
        "apply",
        "ADD1",
        "--preparation-note",
        "hydrated",
    )
    assert "settling-days" in str(err)
    view = apply(cli)
    assert view["status"] == "applied"
    assert view["actual_grams"] == "800"
    assert view["earliest_rack_on"] == "2023-11-09"
    assert view["variance_flag"] is False
    assert view["actual_cost"] == "$3.20"
    assert view["cost_source"] == "derived"


def test_apply_variance_flag_and_cost_override(cli: Cli) -> None:
    agent(cli)
    plan(cli)
    view = apply(cli, **{"--actual-grams": "1000", "--actual-cost": "5.00"})
    assert view["variance_flag"] is True
    assert view["actual_cost"] == "$5.00"
    assert view["cost_source"] == "override"


def test_apply_before_planned_refused(cli: Cli) -> None:
    agent(cli)
    plan(cli)
    err = cli.fails(
        2,
        "additions",
        "apply",
        "ADD1",
        "--preparation-note",
        "hydrated",
        "--settling-days",
        "7",
        "--on",
        "2023-10-31",
    )
    assert "before it was planned" in str(err)


def test_rack_early_needs_override(cli: Cli) -> None:
    agent(cli)
    plan(cli)
    apply(cli)
    err = cli.fails(2, "additions", "rack", "ADD1", "--on", "2023-11-05")
    assert "earliest rack-off is 2023-11-09" in str(err)
    racked = cli.ok("additions", "rack", "ADD1", "--on", "2023-11-10")["addition"]
    assert racked["status"] == "racked"
    assert racked["override_reason"] in (None, "")
    err = cli.fails(1, "additions", "rack", "ADD1")
    assert "only an applied addition" in str(err)


def test_cancel_only_from_planned(cli: Cli) -> None:
    agent(cli)
    plan(cli)
    apply(cli)
    err = cli.fails(1, "additions", "cancel", "ADD1", "--reason", "oops")
    assert "can only be racked off" in str(err)


def test_lot_state_labelling_and_spend(cli: Cli) -> None:
    egg_white(cli)
    plan(
        cli,
        "ADD1",
        **{
            "--agent": "EGG1",
            "--purpose": "phenolic_softening",
            "--dose-g-hl": "5",
        },
    )
    state = cli.ok("additions", "lot", "--lot", "L26-CHA")
    assert state["additions_state"] == "planned"
    assert state["labelling_required"] is False
    apply(cli)
    state = cli.ok("additions", "lot", "--lot", "L26-CHA", "--as-of", "2023-11-20")
    assert state["additions_state"] == "settling"
    assert state["labelling_allergens"] == ["egg"]
    assert state["labelling_required"] is True
    assert len(state["overdue_rack_offs"]) == 1
    # 5 g/hL on 2000 L = 100 g at $30/kg = $3.00
    assert state["spend"] == "$3.00"
    cli.ok("additions", "rack", "ADD1", "--on", "2023-11-21")
    state = cli.ok("additions", "lot", "--lot", "L26-CHA")
    assert state["additions_state"] == "racked"
    assert state["labelling_allergens"] == ["egg"]


def test_report_and_kinds(cli: Cli) -> None:
    agent(cli)
    egg_white(cli)
    plan(cli)
    apply(cli)
    report = cli.ok("additions", "report", "--as-of", "2023-11-20")
    assert report["additions_applied"] == 1
    assert report["additions_planned"] == 0
    assert len(report["overdue_rack_offs"]) == 1
    assert report["spend_by_category"]["fining_mineral"]["spend"] == "$3.20"
    assert report["spend"] == "$3.20"
    kinds = cli.ok("additions", "kinds")
    assert "fining_protein" in kinds["categories"]
    assert kinds["allergen_compatibility"]["fining_mineral"] == ["none"]
    assert kinds["bench_deviation_override_pct"] == 25


def test_list_additions_filters(cli: Cli) -> None:
    agent(cli)
    plan(cli)
    apply(cli)
    rows = cli.ok("additions", "list", "--status", "applied", "--lot", "L26-CHA")[
        "additions"
    ]
    assert [r["code"] for r in rows] == ["ADD1"]
    rows = cli.ok("additions", "list", "--category", "tannin")["additions"]
    assert rows == []
