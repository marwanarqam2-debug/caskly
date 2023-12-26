"""Top-working: vine ceilings, take rates, retraining gates."""

from __future__ import annotations

from helpers import Cli


def seed(cli: Cli) -> None:
    cli.seed_vineyard()
    cli.ok("variety", "add", "Syrah", "--color", "red")


def add_project(cli: Cli, code: str = "TW1", **extra: str) -> dict:
    argv = [
        "topwork",
        "project",
        "add",
        code,
        "--planting",
        "1",
        "--to-variety",
        "Syrah",
        "--method",
        "chip_bud",
        "--vines-target",
        "1000",
        "--mature-yield-kg-vine",
        "3",
        "--budget",
        "8000",
    ]
    for flag, value in extra.items():
        argv += [f"--{flag.replace('_', '-')}", value]
    return cli.ok(*argv)["project"]


def graft(cli: Cli, vines: str = "1000", on: str = "2026-02-01") -> dict:
    cli.ok(
        "topwork",
        "op",
        "plan",
        "TO1",
        "--project",
        "TW1",
        "--kind",
        "grafting",
        "--budget",
        "6000",
        "--on",
        "2026-01-15",
    )
    return cli.ok(
        "topwork",
        "op",
        "done",
        "TO1",
        "--vines-done",
        vines,
        "--actual-cost",
        "5500",
        "--on",
        on,
    )["operation"]


def assess(cli: Cli, code: str = "TA1", **extra: str) -> dict:
    argv = [
        "topwork",
        "assess",
        "add",
        code,
        "--project",
        "TW1",
        "--vines-checked",
        "200",
        "--takes",
        "170",
        "--weak",
        "10",
        "--dead",
        "20",
        "--on",
        "2026-05-01",
    ]
    for flag, value in extra.items():
        argv += [f"--{flag.replace('_', '-')}", value]
    return cli.ok(*argv)["assessment"]


def test_project_validation_and_vine_ceiling(cli: Cli) -> None:
    seed(cli)
    view = add_project(cli)
    assert view["from_variety"] == "Cabernet Sauvignon"
    assert view["to_variety"] == "Syrah"
    assert view["block_code"] == "NORTH"
    assert view["status"] == "planned"
    # Converting to the variety already there is refused.
    cli.fails(
        2,
        "topwork",
        "project",
        "add",
        "TW2",
        "--planting",
        "1",
        "--to-variety",
        "Cabernet Sauvignon",
        "--method",
        "t_bud",
        "--vines-target",
        "100",
    )
    # Planting 1 holds 4000 vines; live targets may not pass it.
    cli.fails(
        1,
        "topwork",
        "project",
        "add",
        "TW3",
        "--planting",
        "1",
        "--to-variety",
        "Chardonnay",
        "--method",
        "t_bud",
        "--vines-target",
        "3500",
    )
    cli.fails(
        2,
        "topwork",
        "project",
        "add",
        "TW4",
        "--planting",
        "1",
        "--to-variety",
        "Chardonnay",
        "--method",
        "t_bud",
        "--vines-target",
        "4500",
    )
    # Abandoning needs a reason and frees the vines.
    cli.fails(2, "topwork", "project", "status", "TW1", "--status", "abandoned")
    cli.ok(
        "topwork",
        "project",
        "status",
        "TW1",
        "--status",
        "abandoned",
        "--override-reason",
        "market moved back to Cabernet",
    )
    freed = add_project(cli, "TW5", vines_target="4000")
    assert freed["vines_target"] == 4000


def test_grafting_moves_project_and_caps_vines(cli: Cli) -> None:
    seed(cli)
    add_project(cli)
    # Sucker removal before grafting is out of order.
    cli.fails(
        1,
        "topwork",
        "op",
        "plan",
        "TO0",
        "--project",
        "TW1",
        "--kind",
        "sucker_removal",
    )
    # Grafted status cannot be set by hand.
    cli.fails(1, "topwork", "project", "status", "TW1", "--status", "grafted")
    # Grafting completion needs the vine count.
    cli.ok(
        "topwork",
        "op",
        "plan",
        "TO1",
        "--project",
        "TW1",
        "--kind",
        "grafting",
        "--on",
        "2026-01-15",
    )
    cli.fails(2, "topwork", "op", "done", "TO1", "--on", "2026-02-01")
    cli.fails(
        1,
        "topwork",
        "op",
        "done",
        "TO1",
        "--vines-done",
        "1200",
        "--on",
        "2026-02-01",
    )
    done = cli.ok(
        "topwork",
        "op",
        "done",
        "TO1",
        "--vines-done",
        "1000",
        "--actual-cost",
        "5500",
        "--on",
        "2026-02-01",
    )["operation"]
    assert done["cost_per_vine"] == "$5.50"
    shown = cli.ok("topwork", "project", "show", "TW1")["project"]
    assert shown["status"] == "grafted"
    assert shown["grafted_on"] == "2026-02-01"
    assert shown["grafted_share_pct"] == 100.0
    assert shown["spend"] == "$5,500.00"
    assert shown["budget_remaining"] == "$2,500.00"


def test_take_rate_projection_and_retraining_gate(cli: Cli) -> None:
    seed(cli)
    add_project(cli)
    graft(cli)
    # Retraining wants a take count first.
    cli.fails(1, "topwork", "project", "status", "TW1", "--status", "retraining")
    view = assess(cli)
    # 170/200 = 85% take; 1000 targeted projects 850 established.
    assert view["take_rate_pct"] == 85.0
    assert view["projected_established_vines"] == 850
    assert view["regraft_shortfall_vines"] == 150
    shown = cli.ok("topwork", "project", "show", "TW1")["project"]
    # $5,500 over 850 established vines.
    assert shown["cost_per_established_vine"] == "$6.47"
    cli.ok("topwork", "project", "status", "TW1", "--status", "retraining")
    # Counts that sum past the checked vines are refused.
    cli.fails(
        2,
        "topwork",
        "assess",
        "add",
        "TA2",
        "--project",
        "TW1",
        "--vines-checked",
        "100",
        "--takes",
        "90",
        "--dead",
        "20",
    )


def test_poor_take_blocks_retraining_and_lists_regraft(cli: Cli) -> None:
    seed(cli)
    add_project(cli)
    graft(cli)
    view = assess(cli, vines_checked="100", takes="55", weak="15", dead="30")
    assert view["take_rate_pct"] == 55.0
    cli.fails(1, "topwork", "project", "status", "TW1", "--status", "retraining")
    report = cli.ok("topwork", "report", "--as-of", "2026-06-01")
    assert report["weighted_take_rate_pct"] == 55.0
    assert [p["code"] for p in report["regraft_needed"]] == ["TW1"]
    assert report["projected_established_vines"] == 550
    # An override is recorded, not silent.
    shown = cli.ok(
        "topwork",
        "project",
        "status",
        "TW1",
        "--status",
        "retraining",
        "--override-reason",
        "re-graft crew booked for spring",
    )["project"]
    assert shown["status"] == "retraining"
    assert shown["status_reason"] == "re-graft crew booked for spring"
    # Voiding the count removes the projection.
    cli.ok("topwork", "assess", "void", "TA1", "--reason", "wrong rows")
    report = cli.ok("topwork", "report", "--as-of", "2026-06-01")
    assert report["weighted_take_rate_pct"] is None
    assert [p["code"] for p in report["unassessed_grafted"]] == ["TW1"]


def test_producing_needs_the_retraining_season(cli: Cli) -> None:
    seed(cli)
    add_project(cli)
    graft(cli, on="2026-02-01")
    assess(cli)
    cli.ok("topwork", "project", "status", "TW1", "--status", "retraining")
    # Three months after grafting is not a producing vine.
    cli.fails(
        1,
        "topwork",
        "project",
        "status",
        "TW1",
        "--status",
        "producing",
        "--on",
        "2026-05-01",
    )
    shown = cli.ok(
        "topwork",
        "project",
        "status",
        "TW1",
        "--status",
        "producing",
        "--on",
        "2026-12-01",
    )["project"]
    assert shown["status"] == "producing"
    # Producing is terminal for operations.
    cli.fails(
        1,
        "topwork",
        "op",
        "plan",
        "TO9",
        "--project",
        "TW1",
        "--kind",
        "training",
    )
    listed = cli.ok("topwork", "project", "list", "--include-finished")["projects"]
    assert len(listed) == 1
    live = cli.ok("topwork", "project", "list")["projects"]
    assert live == []
    ops = cli.ok("topwork", "op", "list", "--project", "TW1")["operations"]
    assert len(ops) == 1
    assessments = cli.ok("topwork", "assess", "list", "--project", "TW1")["assessments"]
    assert assessments[0]["take_rate_pct"] == 85.0
