"""Trunk disease: incidence bands, remedial caps, recovery gating."""

from __future__ import annotations

from helpers import Cli


def _with_extra(argv: list[str], extra: dict[str, str]) -> list[str]:
    for flag, value in extra.items():
        argv += [f"--{flag.replace('_', '-')}", value]
    return argv


def survey(cli: Cli, code: str = "TS1", **extra: str) -> dict:
    argv = [
        "trunk",
        "survey",
        "add",
        code,
        "--planting",
        "1",
        "--disease",
        "esca",
        "--vines-inspected",
        "500",
        "--mild",
        "20",
        "--severe",
        "10",
        "--dead",
        "5",
        "--surveyor",
        "Ana",
        "--on",
        "2023-01-10",
    ]
    return cli.ok(*_with_extra(argv, extra))["survey"]


def survey_fails(cli: Cli, expected: int, code: str, **extra: str) -> None:
    argv = [
        "trunk",
        "survey",
        "add",
        code,
        "--planting",
        "1",
        "--vines-inspected",
        "100",
    ]
    cli.fails(expected, *_with_extra(argv, extra))


def plan(cli: Cli, code: str = "TT1", **extra: str) -> dict:
    argv = [
        "trunk",
        "treat",
        "plan",
        code,
        "--planting",
        "1",
        "--kind",
        "curettage",
        "--survey",
        "TS1",
        "--budget",
        "7000",
        "--due",
        "2023-03-15",
        "--on",
        "2023-02-01",
    ]
    return cli.ok(*_with_extra(argv, extra))["treatment"]


def plan_fails(cli: Cli, expected: int, code: str, **extra: str) -> None:
    argv = [
        "trunk",
        "treat",
        "plan",
        code,
        "--planting",
        "1",
        "--kind",
        "curettage",
    ]
    cli.fails(expected, *_with_extra(argv, extra))


def done(
    cli: Cli,
    code: str,
    vines: str,
    on: str = "2023-03-01",
    cost: str | None = None,
) -> dict:
    argv = [
        "trunk",
        "treat",
        "done",
        code,
        "--vines-treated",
        vines,
        "--on",
        on,
    ]
    if cost is not None:
        argv += ["--actual-cost", cost]
    return cli.ok(*argv)["treatment"]


def done_fails(
    cli: Cli, expected: int, code: str, vines: str, on: str = "2023-03-01"
) -> None:
    cli.fails(
        expected,
        "trunk",
        "treat",
        "done",
        code,
        "--vines-treated",
        vines,
        "--on",
        on,
    )


def curettage_and_follow_up(cli: Cli) -> None:
    """Baseline TS1, curettage TT1 done, follow-up TS2 recorded."""
    survey(cli)
    plan(cli)
    done(cli, "TT1", "35", cost="6300")
    survey(
        cli,
        "TS2",
        kind="follow_up",
        mild="8",
        severe="4",
        dead="3",
        recovered="20",
        on="2023-09-01",
    )


def test_survey_arithmetic_and_projection(cli: Cli) -> None:
    cli.seed_vineyard()
    view = survey(cli)
    # 35 symptomatic of 500 inspected on a 4000-vine planting.
    assert view["symptomatic"] == 35
    assert view["healthy"] == 465
    assert view["incidence_pct"] == 7.0
    assert view["mortality_pct"] == 1.0
    # (20 + 2*10 + 3*5) / (3*500) = 55/1500.
    assert view["severity_index"] == 3.7
    assert view["risk"] == "high"
    assert view["projected_symptomatic_vines"] == 280
    assert view["projected_dead_vines"] == 40
    assert view["block_code"] == "NORTH"
    assert view["variety_name"] == "Cabernet Sauvignon"
    assert view["status"] == "recorded"


def test_risk_bands_on_incidence_edges(cli: Cli) -> None:
    cli.seed_vineyard()
    # Planting 2 holds 2000 vines; inspect 1000 each time.
    cases = [
        ("10", 1.0, "low"),
        ("19", 1.9, "low"),
        ("20", 2.0, "moderate"),
        ("49", 4.9, "moderate"),
        ("50", 5.0, "high"),
        ("99", 9.9, "high"),
        ("100", 10.0, "severe"),
    ]
    for index, (mild, incidence, risk) in enumerate(cases):
        view = survey(
            cli,
            f"TB{index}",
            planting="2",
            disease="eutypa",
            vines_inspected="1000",
            mild=mild,
            severe="0",
            dead="0",
            on=f"2023-01-{10 + index:02d}",
        )
        assert view["incidence_pct"] == incidence
        assert view["risk"] == risk


def test_survey_refusals(cli: Cli) -> None:
    cli.seed_vineyard()
    survey(cli)
    survey_fails(cli, 1, "ts1")  # duplicate code, case-insensitive
    # The sample may not exceed the planting's 4000 vines.
    survey_fails(cli, 2, "TS2", vines_inspected="4001")
    # Grades must fit inside the vines inspected.
    survey_fails(cli, 2, "TS3", mild="60", severe="30", dead="20")
    # A baseline cannot claim recovered vines.
    survey_fails(cli, 2, "TS4", recovered="5")
    survey_fails(cli, 2, "TS5", planting="99")  # unknown planting
    # A removed planting takes no surveys or treatments.
    cli.ok("planting", "status", "2", "removed", "--on", "2023-01-05")
    survey_fails(cli, 1, "TS6", planting="2")
    plan_fails(cli, 1, "TT9", planting="2", kind="biocontrol")


def test_remedial_cap_and_cost_per_vine(cli: Cli) -> None:
    cli.seed_vineyard()
    survey(cli)
    planned = plan(cli)
    assert planned["status"] == "planned"
    assert planned["survey_code"] == "TS1"
    assert planned["budget"] == "$7,000.00"
    # Completion needs the vine count.
    cli.fails(2, "trunk", "treat", "done", "TT1", "--on", "2023-03-01")
    # Curettage is capped at the 35 symptomatic vines surveyed.
    done_fails(cli, 1, "TT1", "36")
    # Completion may not predate planning.
    done_fails(cli, 2, "TT1", "35", on="2023-01-15")
    finished = done(cli, "TT1", "35", cost="6300")
    assert finished["status"] == "done"
    assert finished["cost_per_vine"] == "$180.00"
    assert finished["variance"] == "-$700.00"
    # A done treatment cannot complete or cancel again.
    done_fails(cli, 1, "TT1", "1")
    cli.fails(1, "trunk", "treat", "cancel", "TT1", "--reason", "late")


def test_remedial_needs_a_survey_preventive_does_not(cli: Cli) -> None:
    cli.seed_vineyard()
    # Planting 2 has no survey: curettage refuses to complete.
    plan(cli, "TT1", planting="2", survey="")
    done_fails(cli, 1, "TT1", "10")
    # Wound protection is preventive: up to all 2000 vines, no survey
    # needed, and the actual cost defaults to the budget.
    plan(cli, "TT2", planting="2", kind="wound_protection", survey="", budget="4000")
    done_fails(cli, 1, "TT2", "2001")
    finished = done(cli, "TT2", "2000")
    assert finished["actual_cost"] == "$4,000.00"
    assert finished["cost_per_vine"] == "$2.00"
    assert finished["variance"] == "$0.00"


def test_plan_validation_and_cancel(cli: Cli) -> None:
    cli.seed_vineyard()
    survey(cli)
    # The justifying survey must belong to the same planting.
    plan_fails(cli, 2, "TT1", planting="2", survey="TS1")
    # Due may not precede planned.
    plan_fails(cli, 2, "TT2", on="2023-02-01", due="2023-01-01")
    plan(cli, "TT3")
    plan_fails(cli, 1, "tt3", kind="biocontrol")  # duplicate code
    # Cancelling needs a reason and is terminal.
    cli.fails(2, "trunk", "treat", "cancel", "TT3", "--reason", " ")
    cancelled = cli.ok(
        "trunk", "treat", "cancel", "TT3", "--reason", "crew unavailable"
    )["treatment"]
    assert cancelled["status"] == "cancelled"
    assert cancelled["cancel_reason"] == "crew unavailable"
    done_fails(cli, 1, "TT3", "5")
    listed = cli.ok("trunk", "treat", "list", "--status", "cancelled")
    assert [t["code"] for t in listed["treatments"]] == ["TT3"]


def test_follow_up_gating_and_recovery(cli: Cli) -> None:
    cli.seed_vineyard()
    survey(cli)
    # No completed treatment yet: a follow-up has nothing to follow.
    survey_fails(
        cli, 1, "TS2", kind="follow_up", vines_inspected="500", on="2023-09-01"
    )
    plan(cli)
    done(cli, "TT1", "35", cost="6300")
    # More recovered than the 35 symptomatic vines found is refused.
    survey_fails(
        cli,
        1,
        "TS2",
        kind="follow_up",
        vines_inspected="500",
        recovered="36",
        on="2023-09-01",
    )
    view = survey(
        cli,
        "TS2",
        kind="follow_up",
        mild="8",
        severe="4",
        dead="3",
        recovered="20",
        on="2023-09-01",
    )
    assert view["symptomatic"] == 15
    assert view["healthy"] == 465
    assert view["incidence_pct"] == 3.0
    # (8 + 2*4 + 3*3) / 1500 = 25/1500.
    assert view["severity_index"] == 1.7
    assert view["risk"] == "moderate"
    assert view["projected_symptomatic_vines"] == 120
    assert view["recovered_pct"] == 4.0


def test_void_survey_flow(cli: Cli) -> None:
    cli.seed_vineyard()
    survey(cli)
    cli.fails(2, "trunk", "survey", "void", "TS1", "--reason", " ")
    voided = cli.ok("trunk", "survey", "void", "TS1", "--reason", "wrong rows walked")[
        "survey"
    ]
    assert voided["status"] == "void"
    assert voided["void_reason"] == "wrong rows walked"
    cli.fails(1, "trunk", "survey", "void", "TS1", "--reason", "again")
    cli.fails(2, "trunk", "survey", "void", "NOPE", "--reason", "x")
    # Void surveys leave the lists and the summary unless asked for,
    # and cannot justify a treatment.
    assert cli.ok("trunk", "survey", "list")["surveys"] == []
    listed = cli.ok("trunk", "survey", "list", "--include-void")["surveys"]
    assert [s["code"] for s in listed] == ["TS1"]
    summary = cli.ok("trunk", "planting", "--planting", "1")
    assert summary["latest_survey"] is None
    assert summary["risk"] is None
    plan_fails(cli, 1, "TT1", survey="TS1")


def test_planting_summary_trend_and_recovered_cost(cli: Cli) -> None:
    cli.seed_vineyard()
    curettage_and_follow_up(cli)
    # Removal after the follow-up counts in spend and vines removed
    # but not in the cost of the recovery already counted.
    plan(
        cli,
        "TT2",
        kind="vine_removal",
        survey="TS2",
        budget="900",
        on="2023-09-10",
        due="2023-10-01",
    )
    done(cli, "TT2", "3", on="2023-09-20")
    plan(cli, "TT3", kind="biocontrol", survey="", on="2023-10-01", due="")
    summary = cli.ok("trunk", "planting", "--planting", "1")
    assert summary["block_code"] == "NORTH"
    assert summary["vine_count"] == 4000
    assert summary["surveys_recorded"] == 2
    assert summary["latest_survey"]["code"] == "TS2"
    assert summary["previous_survey"]["code"] == "TS1"
    assert summary["risk"] == "moderate"
    assert summary["incidence_delta_pct"] == -4.0  # 7.0% down to 3.0%
    assert summary["treatments_done"] == 2
    assert summary["treatments_planned"] == 1
    assert summary["treatments_cancelled"] == 0
    assert summary["vines_removed"] == 3
    assert summary["spend"] == "$7,200.00"
    assert summary["recovered_vines"] == 20
    # $6,300 of pre-follow-up spend over 20 recovered vines.
    assert summary["cost_per_recovered_vine"] == "$315.00"
    # An unsurveyed planting summarises empty, not as an error.
    empty = cli.ok("trunk", "planting", "--planting", "2")
    assert empty["latest_survey"] is None
    assert empty["incidence_delta_pct"] is None
    assert empty["cost_per_recovered_vine"] is None
    assert empty["spend"] == "$0.00"
    cli.fails(2, "trunk", "planting", "--planting", "99")


def test_report_risk_untreated_and_overdue(cli: Cli) -> None:
    cli.seed_vineyard()
    curettage_and_follow_up(cli)
    # Three dead vines pulled after the follow-up survey.
    plan(
        cli,
        "TT2",
        kind="vine_removal",
        survey="TS2",
        budget="900",
        on="2023-09-10",
        due="2023-10-01",
    )
    done(cli, "TT2", "3", on="2023-09-20")
    # Planting 2 is worse: 12% incidence projects 240 symptomatic.
    survey(
        cli,
        "TS3",
        planting="2",
        disease="botryosphaeria",
        vines_inspected="1000",
        mild="80",
        severe="30",
        dead="10",
        on="2023-09-05",
    )
    # A planned treatment past its due date at the report date.
    plan(
        cli,
        "TT3",
        planting="2",
        kind="trunk_renewal",
        survey="TS3",
        on="2023-09-10",
        due="2023-10-15",
    )
    report = cli.ok("trunk", "report", "--as-of", "2023-11-01")
    assert report["plantings_surveyed"] == 2
    assert report["plantings_by_risk"] == {"severe": 1, "moderate": 1}
    assert [p["planting_id"] for p in report["plantings"]] == [2, 1]
    worst, better = report["plantings"]
    assert worst["risk"] == "severe"
    assert worst["incidence_pct"] == 12.0
    assert worst["projected_symptomatic_vines"] == 240
    assert worst["untreated_symptomatic_vines"] == 240
    # 120 projected on planting 1, 3 removed since its survey.
    assert better["remedial_treated_since_survey"] == 3
    assert better["untreated_symptomatic_vines"] == 117
    assert report["untreated_symptomatic_vines"] == 357
    assert [t["code"] for t in report["overdue_treatments"]] == ["TT3"]
    assert report["spend"] == "$7,200.00"
    assert report["surveys_recorded"] == 3
    # Before the due date nothing is overdue.
    early = cli.ok("trunk", "report", "--as-of", "2023-10-01")
    assert early["overdue_treatments"] == []
    # Lists filter by planting.
    surveys = cli.ok("trunk", "survey", "list", "--planting", "1")["surveys"]
    assert [s["code"] for s in surveys] == ["TS2", "TS1"]
    treatments = cli.ok("trunk", "treat", "list", "--planting", "2")
    assert [t["code"] for t in treatments["treatments"]] == ["TT3"]
