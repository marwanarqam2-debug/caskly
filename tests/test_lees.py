"""Lees: sur-lie programmes, batonnage, risk, racking off."""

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
    cli.ok("vessel", "add", "T1", "--kind", "tank", "--capacity-l", "5000")
    cli.ok("vessel", "add", "B1", "--kind", "barrel", "--capacity-l", "300")
    cli.ok("vessel", "add", "T2", "--kind", "tank", "--capacity-l", "5000")
    cli.ok(
        *argv(
            ["lot", "add", "L26-CHA"],
            {
                "name": "North Chardonnay",
                "vintage": "2026",
                "style": "white",
                "variety": "Chardonnay",
                "status": "ageing",
                "volume_l": "2000",
                "vessel": "T1",
                "started_on": "2026-09-22",
            },
        )
    )
    cli.ok(
        *argv(
            ["lot", "add", "L26-BAR"],
            {
                "name": "Barrel Chardonnay",
                "vintage": "2026",
                "style": "white",
                "variety": "Chardonnay",
                "status": "ageing",
                "volume_l": "225",
                "vessel": "B1",
                "started_on": "2026-09-22",
            },
        )
    )
    cli.ok(
        *argv(
            ["lot", "add", "L26-MUST"],
            {
                "name": "Fresh Must",
                "vintage": "2026",
                "style": "white",
                "status": "must",
                "volume_l": "500",
                "started_on": "2026-09-22",
            },
        )
    )


def plan(cli: Cli, code: str = "LP1", **flags: str | None) -> dict[str, Any]:
    merged: dict[str, str | None] = {
        "lot": "L26-CHA",
        "lees_kind": "fine",
        "style": "sur_lie_white",
        "planned_on": "2026-01-05",
    }
    merged.update(flags)
    return cli.ok(*argv(["lees", "programme", "plan", code], merged))["programme"]


def plan_fails(
    cli: Cli, expected: int = 2, code: str = "LPX", **flags: str | None
) -> dict[str, Any]:
    merged: dict[str, str | None] = {
        "lot": "L26-CHA",
        "lees_kind": "fine",
        "style": "sur_lie_white",
        "planned_on": "2026-01-05",
    }
    merged.update(flags)
    return cli.fails(expected, *argv(["lees", "programme", "plan", code], merged))


def start(cli: Cli, code: str = "LP1", **flags: str | None) -> dict[str, Any]:
    merged: dict[str, str | None] = {
        "lees_volume_l": "80",
        "lees_depth_mm": "120",
        "free_so2_mg_l": "25",
        "on": "2026-01-10",
    }
    merged.update(flags)
    return cli.ok(*argv(["lees", "programme", "start", code], merged))["programme"]


def stir(cli: Cli, code: str = "LS1", **flags: str | None) -> dict[str, Any]:
    merged: dict[str, str | None] = {
        "programme": "LP1",
        "method": "batonnage_rod",
        "minutes": "15",
        "aroma": "yeasty",
        "turbidity_ntu": "180",
        "temp_c": "13",
        "free_so2_mg_l": "22",
        "on": "2026-01-24",
    }
    merged.update(flags)
    return cli.ok(*argv(["lees", "stirring", "add", code], merged))["stirring"]


def test_plan_defaults_and_guards(cli: Cli) -> None:
    seed(cli)
    view = plan(cli)
    assert view["status"] == "planned"
    assert view["stir_interval_days"] == 14
    assert view["min_months"] == 3
    assert view["target_months"] == 9
    assert view["vessel_code"] == "T1"
    # One live programme per lot.
    err = plan_fails(cli, expected=1)
    assert err["error"] == "conflict"
    # Must has no lees yet.
    plan_fails(cli, expected=1, lot="L26-MUST")
    # Target below minimum, gross held long, barrel style in tank,
    # wrong vessel without override.
    plan_fails(cli, lot="L26-BAR", min_months="6", target_months="3")
    plan_fails(cli, lot="L26-BAR", lees_kind="gross", target_months="9")
    plan_fails(cli, lot="L26-CHA", style="barrel_fermented", code="LPY")
    plan_fails(cli, lot="L26-BAR", vessel="T1")
    gross = plan(
        cli,
        "LP2",
        lot="L26-BAR",
        lees_kind="gross",
        style="barrel_fermented",
        target_months="2",
        min_months="1",
    )
    assert gross["stir_interval_days"] == 7
    kinds = cli.ok("lees", "kinds")
    styles = {s["style"]: s for s in kinds["styles"]}
    assert styles["sparkling_base"]["target_months"] == 18
    assert styles["barrel_fermented"]["barrel_required"] is True


def test_start_stir_schedule_and_pause(cli: Cli) -> None:
    seed(cli)
    plan(cli)
    # Stirring before start is a transition refusal.
    cli.fails(
        1,
        *argv(
            ["lees", "stirring", "add", "LS0"],
            {
                "programme": "LP1",
                "method": "batonnage_rod",
                "minutes": "10",
                "aroma": "clean",
                "on": "2026-01-10",
            },
        ),
    )
    # Lees bed over 15% of the lot needs an override.
    cli.fails(
        2,
        *argv(
            ["lees", "programme", "start", "LP1"],
            {"lees_volume_l": "400", "on": "2026-01-10"},
        ),
    )
    view = start(cli)
    assert view["status"] == "active"
    assert view["initial_volume_l"] == "2000"
    assert view["lees_volume_pct"] == 4.0
    assert view["next_stir_due_on"] == "2026-01-24"
    assert view["autolysis_slowed_by_so2"] is False
    cli.fails(1, "lees", "programme", "start", "LP1", "--on", "2026-01-11")
    # Barrel methods in a tank, implausible duration, undescribed
    # reductive aroma.
    cli.fails(
        2,
        *argv(
            ["lees", "stirring", "add", "LSX"],
            {
                "programme": "LP1",
                "method": "barrel_roll",
                "minutes": "10",
                "aroma": "clean",
                "on": "2026-01-24",
            },
        ),
    )
    cli.fails(
        2,
        *argv(
            ["lees", "stirring", "add", "LSX"],
            {
                "programme": "LP1",
                "method": "batonnage_rod",
                "minutes": "300",
                "aroma": "clean",
                "on": "2026-01-24",
            },
        ),
    )
    cli.fails(
        2,
        *argv(
            ["lees", "stirring", "add", "LSX"],
            {
                "programme": "LP1",
                "method": "batonnage_rod",
                "minutes": "10",
                "aroma": "reductive",
                "on": "2026-01-24",
            },
        ),
    )
    view = stir(cli)
    assert view["gap_days"] == 14
    assert view["overdue_gap"] is False
    assert view["programme"]["next_stir_due_on"] == "2026-02-07"
    # A late stirring flags the gap it left.
    late = stir(
        cli,
        "LS2",
        on="2026-03-15",
        aroma="reductive",
        aroma_note="struck match, clears with air",
    )
    assert late["gap_days"] == 50
    assert late["overdue_gap"] is True
    # Out-of-order stirring refused.
    cli.fails(
        2,
        *argv(
            ["lees", "stirring", "add", "LS3"],
            {
                "programme": "LP1",
                "method": "batonnage_rod",
                "minutes": "10",
                "aroma": "clean",
                "on": "2026-03-01",
            },
        ),
    )
    listed = cli.ok(
        "lees", "stirring", "list", "--programme", "LP1", "--aroma", "reductive"
    )["stirrings"]
    assert [s["code"] for s in listed] == ["LS2"]
    voided = cli.ok(
        "lees", "stirring", "void", "LS2", "--reason", "logged against wrong tank"
    )["stirring"]
    assert voided["status"] == "void"
    cli.fails(1, "lees", "stirring", "void", "LS2", "--reason", "again")
    # Pause blocks stirring; resume restores it.
    paused = cli.ok(
        "lees", "programme", "pause", "LP1", "--reason", "cellar closed for vintage"
    )["programme"]
    assert paused["status"] == "paused"
    cli.fails(
        1,
        *argv(
            ["lees", "stirring", "add", "LS4"],
            {
                "programme": "LP1",
                "method": "batonnage_rod",
                "minutes": "10",
                "aroma": "clean",
                "on": "2026-03-20",
            },
        ),
    )
    resumed = cli.ok("lees", "programme", "resume", "LP1")["programme"]
    assert resumed["status"] == "active"
    cli.fails(1, "lees", "programme", "resume", "LP1")
    overdue = cli.ok(
        "lees", "programme", "list", "--overdue-only", "--as-of", "2026-04-01"
    )["programmes"]
    assert [p["code"] for p in overdue] == ["LP1"]
    assert overdue[0]["stir_overdue_days"] > 30


def test_assessment_risk_and_autolysis(cli: Cli) -> None:
    seed(cli)
    plan(cli)
    start(cli, free_so2_mg_l="60")
    shown = cli.ok("lees", "programme", "show", "LP1", "--as-of", "2026-07-10")[
        "programme"
    ]
    assert shown["autolysis_slowed_by_so2"] is True
    assert shown["months_on_lees"] == "5.9"
    assert shown["autolysis_stage"] == "developing"
    assert shown["minimum_reached"] is True
    assert shown["target_reached"] is False
    # Sound assessment soon after a stirring.
    stir(cli)
    sound = cli.ok(
        *argv(
            ["lees", "assessment", "add", "LA1"],
            {
                "programme": "LP1",
                "free_so2_mg_l": "24",
                "reductive_score": "0",
                "turbidity_ntu": "90",
                "temp_c": "13",
                "dissolved_o2_mg_l": "0.4",
                "on": "2026-01-26",
            },
        )
    )["assessment"]
    assert sound["verdict"] == "sound"
    assert sound["days_since_stir"] == 2
    # Duplicate live assessment on the date conflicts.
    cli.fails(
        1,
        *argv(
            ["lees", "assessment", "add", "LA2"],
            {
                "programme": "LP1",
                "free_so2_mg_l": "24",
                "reductive_score": "0",
                "on": "2026-01-26",
            },
        ),
    )
    # Neglected, warm, low-SO2, reductive: faulty risk.
    bad = cli.ok(
        *argv(
            ["lees", "assessment", "add", "LA3"],
            {
                "programme": "LP1",
                "free_so2_mg_l": "4",
                "reductive_score": "5",
                "temp_c": "21",
                "on": "2026-04-01",
            },
        )
    )["assessment"]
    assert bad["verdict"] == "faulty_risk"
    assert bad["autolysis_stage"] == "early"
    assert any("unstirred" in r for r in bad["verdict_reasons"])
    watch = cli.ok(
        *argv(
            ["lees", "assessment", "add", "LA4"],
            {
                "programme": "LP1",
                "free_so2_mg_l": "8",
                "reductive_score": "1",
                "temp_c": "13",
                "on": "2026-02-20",
            },
        )
    )["assessment"]
    assert watch["verdict"] in ("watch", "reductive_risk")
    listed = cli.ok(
        "lees", "assessment", "list", "--programme", "LP1", "--verdict", "faulty_risk"
    )["assessments"]
    assert [a["code"] for a in listed] == ["LA3"]
    voided = cli.ok(
        "lees", "assessment", "void", "LA4", "--reason", "probe miscalibrated"
    )["assessment"]
    assert voided["status"] == "void"
    cli.fails(1, "lees", "assessment", "void", "LA4", "--reason", "again")


def test_racking_accounting_and_completion(cli: Cli) -> None:
    seed(cli)
    plan(cli)
    start(cli)
    stir(cli)
    # Recovered plus loss cannot pass the lot; a fifth unaccounted
    # needs an override; racking off before the minimum too.
    cli.fails(
        2,
        *argv(
            ["lees", "racking", "partial", "LRX"],
            {
                "programme": "LP1",
                "recovered_l": "1990",
                "lees_loss_l": "50",
                "on": "2026-02-01",
            },
        ),
    )
    cli.fails(
        2,
        *argv(
            ["lees", "racking", "partial", "LRX"],
            {
                "programme": "LP1",
                "recovered_l": "1400",
                "lees_loss_l": "50",
                "on": "2026-02-01",
            },
        ),
    )
    cli.fails(
        2,
        *argv(
            ["lees", "programme", "complete", "LRX"],
            {
                "programme": "LP1",
                "recovered_l": "1920",
                "lees_loss_l": "70",
                "on": "2026-02-15",
            },
        ),
    )
    partial = cli.ok(
        *argv(
            ["lees", "racking", "partial", "LR1"],
            {
                "programme": "LP1",
                "recovered_l": "1950",
                "lees_loss_l": "40",
                "so2_added_mg_l": "10",
                "on": "2026-03-01",
            },
        )
    )
    assert partial["racking"]["kind"] == "partial"
    assert partial["racking"]["yield_loss_pct"] == 2.0
    assert partial["programme"]["status"] == "active"
    lots = {lot["code"]: lot for lot in cli.ok("lot", "list")["lots"]}
    assert lots["L26-CHA"]["volume_l"] == "1950"
    # Destination vessel occupied / too small refusals.
    cli.fails(
        1,
        *argv(
            ["lees", "programme", "complete", "LR2"],
            {
                "programme": "LP1",
                "recovered_l": "1900",
                "lees_loss_l": "45",
                "destination_vessel": "B1",
                "on": "2026-10-15",
            },
        ),
    )
    done = cli.ok(
        *argv(
            ["lees", "programme", "complete", "LR2"],
            {
                "programme": "LP1",
                "recovered_l": "1900",
                "lees_loss_l": "45",
                "destination_vessel": "T2",
                "so2_added_mg_l": "15",
                "on": "2026-10-15",
            },
        )
    )
    programme = done["programme"]
    assert programme["status"] == "completed"
    assert programme["recovered_l"] == "1900"
    assert programme["lees_loss_l"] == "45"
    assert programme["months_on_lees"] == "9.1"
    assert programme["autolysis_stage"] == "mature"
    lots = {lot["code"]: lot for lot in cli.ok("lot", "list")["lots"]}
    assert lots["L26-CHA"]["volume_l"] == "1900"
    assert lots["L26-CHA"]["vessel_code"] == "T2"
    rackings = cli.ok(
        "lees", "racking", "list", "--programme", "LP1", "--kind", "final"
    )["rackings"]
    assert [r["code"] for r in rackings] == ["LR2"]
    # Completed programme is closed to stirring and re-completion.
    cli.fails(
        1,
        *argv(
            ["lees", "stirring", "add", "LS9"],
            {
                "programme": "LP1",
                "method": "batonnage_rod",
                "minutes": "10",
                "aroma": "clean",
                "on": "2026-10-20",
            },
        ),
    )
    cli.fails(1, "lees", "programme", "abandon", "LP1", "--reason", "late")


def test_abandon_and_report(cli: Cli) -> None:
    seed(cli)
    plan(cli)
    start(cli)
    plan(cli, "LP2", lot="L26-BAR", style="barrel_fermented", planned_on="2026-01-05")
    start(cli, "LP2", lees_volume_l="10", on="2026-01-10")
    stir(
        cli,
        "LSB1",
        programme="LP2",
        method="barrel_roll",
        minutes="5",
        aroma="clean",
        on="2026-01-17",
    )
    # Pump-over in a barrel is refused.
    cli.fails(
        2,
        *argv(
            ["lees", "stirring", "add", "LSB2"],
            {
                "programme": "LP2",
                "method": "pump_over",
                "minutes": "30",
                "aroma": "clean",
                "on": "2026-01-24",
            },
        ),
    )
    abandoned = cli.ok(
        "lees",
        "programme",
        "abandon",
        "LP2",
        "--reason",
        "barrel sold with wine",
        "--on",
        "2026-02-01",
    )["programme"]
    assert abandoned["status"] == "abandoned"
    # Abandoning frees the lot for a new programme.
    again = plan(cli, "LP3", lot="L26-BAR", style="barrel_fermented")
    assert again["status"] == "planned"
    report = cli.ok("lees", "report", "--as-of", "2026-05-01")
    assert report["programmes"] == 3
    assert report["programmes_by_status"]["active"] == 1
    assert report["programmes_by_status"]["abandoned"] == 1
    assert report["programmes_by_style"]["barrel_fermented"] == 2
    assert report["live_programmes"] == 1
    assert report["overdue_stirrings"][0]["programme"] == "LP1"
    assert report["reductive_risk_list"][0]["programme"] == "LP1"
    assert report["months_on_lees_distribution"]["3_to_6"] == 1
    assert report["stirrings_by_method"]["barrel_roll"] == 1
    assert report["total_lees_loss_l"] == "0"
    shown = cli.ok("lees", "programme", "show", "LP1", "--as-of", "2026-05-01")
    assert shown["programme"]["reductive_risk"] in (
        "watch",
        "reductive_risk",
        "faulty_risk",
    )
    listed = cli.ok(
        "lees",
        "programme",
        "list",
        "--status",
        "planned",
        "--lees-kind",
        "fine",
        "--style",
        "barrel_fermented",
    )
    assert [p["code"] for p in listed["programmes"]] == ["LP3"]
