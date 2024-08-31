"""Yeast: strain catalogue, inoculation protocol, YAN, stuck ferments."""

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
    cli.ok(
        *argv(
            ["lot", "add", "L26-CAB"],
            {
                "name": "North Cabernet",
                "vintage": "2023",
                "style": "red",
                "variety": "Cabernet Sauvignon",
                "status": "fermenting",
                "volume_l": "2000",
                "vessel": "T1",
                "started_on": "2023-09-20",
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
                "status": "must",
                "volume_l": "1000",
                "started_on": "2023-09-22",
            },
        )
    )


def add_strain(cli: Cli, code: str = "EC1118", **flags: str | None) -> dict[str, Any]:
    merged: dict[str, str | None] = {
        "name": "EC-1118",
        "species": "saccharomyces_cerevisiae",
        "form": "active_dry",
        "temp_min_c": "10",
        "temp_max_c": "30",
        "alcohol_tolerance_pct": "18",
        "nitrogen_demand": "low",
        "so2_tolerance_mg_l": "50",
        "killer_factor": "killer",
        "dose_min_g_hl": "20",
        "dose_max_g_hl": "30",
        "flocculation": "high",
    }
    merged.update(flags)
    return cli.ok(*argv(["yeast", "strain", "add", code], merged))["strain"]


def strain_fails(cli: Cli, code: str = "YSX", **flags: str | None) -> dict[str, Any]:
    merged: dict[str, str | None] = {
        "name": "Bad Strain",
        "species": "saccharomyces_cerevisiae",
        "form": "active_dry",
        "temp_min_c": "10",
        "temp_max_c": "30",
        "alcohol_tolerance_pct": "18",
        "nitrogen_demand": "low",
        "so2_tolerance_mg_l": "50",
        "killer_factor": "killer",
        "dose_min_g_hl": "20",
        "dose_max_g_hl": "30",
        "flocculation": "high",
    }
    merged.update(flags)
    return cli.fails(2, *argv(["yeast", "strain", "add", code], merged))


def plan(cli: Cli, code: str = "YI1", **flags: str | None) -> dict[str, Any]:
    merged: dict[str, str | None] = {
        "lot": "L26-CAB",
        "kind": "cultured",
        "role": "primary",
        "planned_on": "2023-09-20",
        "strain": "EC1118",
        "dose_g_hl": "25",
        "must_temp_c": "22",
        "must_brix": "24",
        "must_so2_mg_l": "30",
    }
    merged.update(flags)
    return cli.ok(*argv(["yeast", "inoculation", "plan", code], merged))["inoculation"]


def plan_fails(cli: Cli, code: str = "YIX", **flags: str | None) -> dict[str, Any]:
    merged: dict[str, str | None] = {
        "lot": "L26-CAB",
        "kind": "cultured",
        "role": "primary",
        "planned_on": "2023-09-20",
        "strain": "EC1118",
        "dose_g_hl": "25",
        "must_temp_c": "22",
        "must_brix": "24",
        "must_so2_mg_l": "30",
    }
    merged.update(flags)
    return cli.fails(2, *argv(["yeast", "inoculation", "plan", code], merged))


def rehydrate(cli: Cli, code: str = "YI1", **flags: str | None) -> dict[str, Any]:
    merged: dict[str, str | None] = {
        "water_temp_c": "38",
        "minutes": "20",
        "protectant": "goferm",
        "acclimatisation_steps": "2",
        "on": "2023-09-20",
    }
    merged.update(flags)
    return cli.ok(*argv(["yeast", "inoculation", "rehydrate", code], merged))[
        "inoculation"
    ]


def test_strain_catalogue_and_biology_caps(cli: Cli) -> None:
    seed(cli)
    view = add_strain(cli)
    assert view["status"] == "active"
    assert view["temp_min_c"] == "10"
    strain_fails(cli, species="torulaspora_delbrueckii", alcohol_tolerance_pct="16")
    strain_fails(cli, temp_min_c="30", temp_max_c="30")
    strain_fails(cli, dose_min_g_hl="40", dose_max_g_hl="30")
    toru = add_strain(
        cli,
        "TORU",
        name="Torulaspora",
        species="torulaspora_delbrueckii",
        alcohol_tolerance_pct="9",
        nitrogen_demand="medium",
    )
    assert toru["species"] == "torulaspora_delbrueckii"
    listed = cli.ok("yeast", "strain", "list", "--demand", "medium")["strains"]
    assert [s["code"] for s in listed] == ["TORU"]


def test_strain_retire_blocks_pitch(cli: Cli) -> None:
    seed(cli)
    add_strain(cli)
    retired = cli.ok(
        "yeast", "strain", "retire", "EC1118", "--reason", "supplier dropped it"
    )["strain"]
    assert retired["status"] == "retired"
    cli.fails(1, "yeast", "strain", "retire", "EC1118", "--reason", "again")
    cli.fails(
        1,
        *argv(
            ["yeast", "inoculation", "plan", "YI1"],
            {
                "lot": "L26-CAB",
                "kind": "cultured",
                "role": "primary",
                "planned_on": "2023-09-20",
                "strain": "EC1118",
                "dose_g_hl": "25",
            },
        ),
    )


def test_inoculation_full_protocol(cli: Cli) -> None:
    seed(cli)
    add_strain(cli)
    view = plan(cli)
    assert view["status"] == "planned"
    assert view["total_grams"] == "500"  # 25 g/hL over 20 hL
    cli.fails(1, "yeast", "inoculation", "pitch", "YI1", "--on", "2023-09-20")
    view = rehydrate(cli)
    assert view["status"] == "rehydrated"
    view = cli.ok(
        "yeast",
        "inoculation",
        "pitch",
        "YI1",
        "--viability-pct",
        "95",
        "--on",
        "2023-09-20",
    )["inoculation"]
    assert view["status"] == "inoculated"
    assert view["viability_pct"] == "95"
    cli.fails(
        2,
        "yeast",
        "inoculation",
        "establish",
        "YI1",
        "--current-brix",
        "24",
        "--on",
        "2023-09-22",
    )
    view = cli.ok(
        "yeast",
        "inoculation",
        "establish",
        "YI1",
        "--current-brix",
        "21.5",
        "--on",
        "2023-09-22",
    )["inoculation"]
    assert view["status"] == "established"
    shown = cli.ok("yeast", "strain", "show", "EC1118")
    assert len(shown["inoculations"]) == 1


def test_rehydration_physics(cli: Cli) -> None:
    seed(cli)
    add_strain(cli)
    plan(cli, must_temp_c="12")
    cli.fails(
        2,
        *argv(
            ["yeast", "inoculation", "rehydrate", "YI1"],
            {
                "water_temp_c": "45",
                "minutes": "20",
                "protectant": "goferm",
                "acclimatisation_steps": "2",
            },
        ),
    )
    cli.fails(
        2,
        *argv(
            ["yeast", "inoculation", "rehydrate", "YI1"],
            {
                "water_temp_c": "38",
                "minutes": "45",
                "protectant": "goferm",
                "acclimatisation_steps": "2",
            },
        ),
    )
    cli.fails(
        2,
        *argv(
            ["yeast", "inoculation", "rehydrate", "YI1"],
            {
                "water_temp_c": "38",
                "minutes": "20",
                "protectant": "none",
                "acclimatisation_steps": "2",
            },
        ),
    )
    assert rehydrate(cli)["protectant"] == "goferm"


def test_pitch_limits_and_override(cli: Cli) -> None:
    seed(cli)
    add_strain(cli)
    plan(cli, must_temp_c="34")
    rehydrate(cli)
    cli.fails(2, "yeast", "inoculation", "pitch", "YI1", "--on", "2023-09-20")
    view = cli.ok(
        "yeast",
        "inoculation",
        "pitch",
        "YI1",
        "--on",
        "2023-09-20",
        "--override-reason",
        "tank cooling on, falling fast",
    )["inoculation"]
    assert view["status"] == "inoculated"


def test_pitch_so2_and_low_brix(cli: Cli) -> None:
    seed(cli)
    add_strain(cli)
    plan(cli, must_so2_mg_l="80")
    rehydrate(cli)
    cli.fails(2, "yeast", "inoculation", "pitch", "YI1", "--on", "2023-09-20")
    cli.ok("yeast", "inoculation", "fail", "YI1", "--reason", "SO2 too high")
    plan(cli, "YI2", must_brix="8")
    rehydrate(cli, "YI2")
    cli.fails(2, "yeast", "inoculation", "pitch", "YI2", "--on", "2023-09-20")


def test_plan_dose_range_and_wild_rules(cli: Cli) -> None:
    seed(cli)
    add_strain(cli)
    plan_fails(cli, dose_g_hl="10")
    view = plan(cli, dose_g_hl="10", override_reason="low-dose trial")
    assert view["dose_g_hl"] == "10"
    plan_fails(cli, "YI2", lot="L26-CHA", kind="wild")
    wild = plan(cli, "YI3", lot="L26-CHA", kind="wild", strain=None, dose_g_hl=None)
    assert wild["strain_code"] is None
    cli.fails(
        1,
        *argv(
            ["yeast", "inoculation", "rehydrate", "YI3"],
            {
                "water_temp_c": "38",
                "minutes": "20",
                "protectant": "none",
                "acclimatisation_steps": "0",
            },
        ),
    )
    pitched = cli.ok("yeast", "inoculation", "pitch", "YI3", "--on", "2023-09-22")[
        "inoculation"
    ]
    assert pitched["status"] == "inoculated"


def test_one_live_primary_and_cancel(cli: Cli) -> None:
    seed(cli)
    add_strain(cli)
    plan(cli)
    cli.fails(
        1,
        *argv(
            ["yeast", "inoculation", "plan", "YI2"],
            {
                "lot": "L26-CAB",
                "kind": "cultured",
                "role": "primary",
                "planned_on": "2023-09-21",
                "strain": "EC1118",
                "dose_g_hl": "25",
            },
        ),
    )
    cli.ok("yeast", "inoculation", "cancel", "YI1", "--reason", "must delayed")
    plan(cli, "YI3")
    listed = cli.ok(
        "yeast",
        "inoculation",
        "list",
        "--lot",
        "L26-CAB",
        "--status",
        "planned",
    )["inoculations"]
    assert [i["code"] for i in listed] == ["YI3"]


def test_sequential_inoculation_pattern(cli: Cli) -> None:
    seed(cli)
    add_strain(cli)
    add_strain(
        cli,
        "TORU",
        name="Torulaspora",
        species="torulaspora_delbrueckii",
        alcohol_tolerance_pct="9",
        nitrogen_demand="medium",
        form="liquid",
    )
    plan_fails(cli, role="sequential")  # no primary yet
    plan(cli, strain="TORU")
    cli.fails(
        1,
        *argv(
            ["yeast", "inoculation", "rehydrate", "YI1"],
            {
                "water_temp_c": "38",
                "minutes": "20",
                "protectant": "none",
                "acclimatisation_steps": "0",
            },
        ),
    )
    cli.ok("yeast", "inoculation", "pitch", "YI1", "--on", "2023-09-20")
    plan_fails(cli, "YI2", role="sequential", strain="TORU")
    seq = plan(cli, "YI3", role="sequential", planned_on="2023-09-23")
    assert seq["role"] == "sequential"


def test_yan_assessment_verdicts(cli: Cli) -> None:
    seed(cli)
    add_strain(cli)  # low demand
    plan(cli)
    view = cli.ok(
        "yeast",
        "yan",
        "add",
        "YA1",
        "--lot",
        "L26-CAB",
        "--yan-mg-l",
        "120",
        "--brix",
        "22",
        "--on",
        "2023-09-20",
    )["yan_assessment"]
    # low demand: 242 * 0.8 = 193 required
    assert view["demand_class"] == "low"
    assert view["required_yan_mg_l"] == 193
    assert view["deficit_mg_l"] == 73
    assert view["verdict"] == "deficient"
    view = cli.ok(
        "yeast",
        "yan",
        "add",
        "YA2",
        "--lot",
        "L26-CHA",
        "--yan-mg-l",
        "260",
        "--brix",
        "22",
        "--demand-class",
        "medium",
        "--on",
        "2023-09-22",
    )["yan_assessment"]
    assert view["required_yan_mg_l"] == 242
    assert view["verdict"] == "adequate"
    assert view["deficit_mg_l"] == 0
    cli.fails(
        2,
        "yeast",
        "yan",
        "add",
        "YA3",
        "--lot",
        "L26-CHA",
        "--yan-mg-l",
        "100",
        "--brix",
        "22",
        "--on",
        "2023-09-23",
    )
    listed = cli.ok("yeast", "yan", "list", "--verdict", "deficient")["yan_assessments"]
    assert [a["code"] for a in listed] == ["YA1"]
    cli.ok("yeast", "yan", "void", "YA1", "--reason", "lab rerun")
    cli.fails(1, "yeast", "yan", "void", "YA1", "--reason", "again")


def add_nutrient(cli: Cli, code: str = "YN1", **flags: str | None) -> dict[str, Any]:
    merged: dict[str, str | None] = {
        "lot": "L26-CAB",
        "product": "dap",
        "dose_g_hl": "25",
        "timing": "one_third_depletion",
        "brix_at_addition": "16",
        "on": "2023-09-23",
    }
    merged.update(flags)
    return cli.ok(*argv(["yeast", "nutrient", "add", code], merged))["addition"]


def test_nutrient_contribution_and_cap(cli: Cli) -> None:
    seed(cli)
    add_strain(cli)
    plan(cli)
    cli.ok(
        "yeast",
        "yan",
        "add",
        "YA1",
        "--lot",
        "L26-CAB",
        "--yan-mg-l",
        "120",
        "--brix",
        "24",
        "--demand-class",
        "medium",
        "--on",
        "2023-09-20",
    )
    view = add_nutrient(cli)
    assert view["yan_contribution_mg_l"] == "52.5"
    assert view["total_grams"] == "500"
    assert view["lot_nutrition"]["inorganic_headroom_g_hl"] == "71"
    cli.fails(
        2,
        *argv(
            ["yeast", "nutrient", "add", "YN2"],
            {
                "lot": "L26-CAB",
                "product": "ammonium_sulfate",
                "dose_g_hl": "80",
                "timing": "half_depletion",
                "on": "2023-09-25",
            },
        ),
    )
    hulls = add_nutrient(
        cli,
        "YN3",
        product="yeast_hulls",
        dose_g_hl="30",
        timing="late",
        brix_at_addition="4",
    )
    assert hulls["yan_contribution_mg_l"] == "0"


def test_nutrient_late_inorganic_refused(cli: Cli) -> None:
    seed(cli)
    cli.ok(
        "yeast",
        "yan",
        "add",
        "YA1",
        "--lot",
        "L26-CAB",
        "--yan-mg-l",
        "120",
        "--brix",
        "24",
        "--demand-class",
        "medium",
        "--on",
        "2023-09-20",
    )
    cli.fails(
        2,
        *argv(
            ["yeast", "nutrient", "add", "YN1"],
            {
                "lot": "L26-CAB",
                "product": "dap",
                "dose_g_hl": "20",
                "timing": "late",
                "on": "2023-09-28",
            },
        ),
    )
    cli.fails(
        2,
        *argv(
            ["yeast", "nutrient", "add", "YN2"],
            {
                "lot": "L26-CAB",
                "product": "dap",
                "dose_g_hl": "20",
                "timing": "half_depletion",
                "brix_at_addition": "6",
                "on": "2023-09-28",
            },
        ),
    )
    view = add_nutrient(
        cli,
        "YN3",
        timing="late",
        brix_at_addition="6",
        override_reason="restart feed, winemaker decision",
    )
    assert view["timing"] == "late"
    cli.ok("yeast", "nutrient", "void", "YN3", "--reason", "wrong lot")
    listed = cli.ok("yeast", "nutrient", "list", "--lot", "L26-CAB")["additions"]
    assert listed == []


def test_lot_nutrition_state_and_overfeed(cli: Cli) -> None:
    seed(cli)
    cli.ok(
        "yeast",
        "yan",
        "add",
        "YA1",
        "--lot",
        "L26-CAB",
        "--yan-mg-l",
        "230",
        "--brix",
        "22",
        "--demand-class",
        "medium",
        "--on",
        "2023-09-20",
    )
    # deficit is 12 mg/L; 25 g/hL DAP contributes 52.5 -> overfed
    add_nutrient(cli, brix_at_addition="18")
    state = cli.ok("yeast", "lot", "--lot", "L26-CAB")
    assert state["nutrition"]["overfed"] is True
    assert state["nutrition"]["assessed_deficit_mg_l"] == 12
    assert len(state["additions"]) == 1


def diagnose(cli: Cli, code: str = "YV1", **flags: str | None) -> dict[str, Any]:
    merged: dict[str, str | None] = {
        "lot": "L26-CAB",
        "cause": "alcohol_toxicity",
        "residual_sugar_g_l": "28",
        "current_alcohol_pct": "13.5",
        "current_brix": "4.2",
        "va_g_l": "0.9",
        "on": "2023-10-05",
    }
    merged.update(flags)
    return cli.ok(*argv(["yeast", "intervention", "diagnose", code], merged))[
        "intervention"
    ]


def test_intervention_full_restart_protocol(cli: Cli) -> None:
    seed(cli)
    add_strain(cli)
    view = diagnose(cli)
    assert view["status"] == "diagnosed"
    cli.fails(
        2,
        "yeast",
        "intervention",
        "treat",
        "YV1",
        "--treatment-plan",
        "detox and restart",
    )
    view = cli.ok(
        "yeast",
        "intervention",
        "treat",
        "YV1",
        "--treatment-plan",
        "hulls, rack, pied de cuve",
        "--detox-hulls-g-hl",
        "30",
        "--on",
        "2023-10-06",
    )["intervention"]
    assert view["status"] == "treating"
    cli.fails(
        2,
        "yeast",
        "intervention",
        "restart",
        "YV1",
        "--restart-strain",
        "EC1118",
        "--pied-de-cuve-pct",
        "3",
    )
    view = cli.ok(
        "yeast",
        "intervention",
        "restart",
        "YV1",
        "--restart-strain",
        "EC1118",
        "--pied-de-cuve-pct",
        "7",
        "--on",
        "2023-10-08",
    )["intervention"]
    assert view["status"] == "restarted"
    assert view["restart_tolerance_pct"] == "18"
    cli.fails(
        2,
        "yeast",
        "intervention",
        "resolve",
        "YV1",
        "--final-residual-g-l",
        "9",
    )
    view = cli.ok(
        "yeast",
        "intervention",
        "resolve",
        "YV1",
        "--final-residual-g-l",
        "2.5",
        "--on",
        "2023-10-20",
    )["intervention"]
    assert view["status"] == "resolved"


def test_intervention_guards(cli: Cli) -> None:
    seed(cli)
    add_strain(
        cli,
        "WEAK",
        name="Weak",
        alcohol_tolerance_pct="14",
        nitrogen_demand="high",
    )
    cli.fails(
        2,
        *argv(
            ["yeast", "intervention", "diagnose", "YVX"],
            {
                "lot": "L26-CAB",
                "cause": "unknown",
                "residual_sugar_g_l": "3",
                "current_alcohol_pct": "13",
            },
        ),
    )
    diagnose(cli, cause="nitrogen_deficiency", va_g_l="0.4")
    cli.fails(
        1,
        *argv(
            ["yeast", "intervention", "diagnose", "YV2"],
            {
                "lot": "L26-CAB",
                "cause": "unknown",
                "residual_sugar_g_l": "20",
                "current_alcohol_pct": "12",
            },
        ),
    )
    cli.ok(
        "yeast",
        "intervention",
        "treat",
        "YV1",
        "--treatment-plan",
        "feed and warm",
    )
    cli.fails(
        2,
        "yeast",
        "intervention",
        "restart",
        "YV1",
        "--restart-strain",
        "WEAK",
        "--pied-de-cuve-pct",
        "7",
    )
    abandoned = cli.ok(
        "yeast",
        "intervention",
        "abandon",
        "YV1",
        "--reason",
        "blended away",
    )["intervention"]
    assert abandoned["status"] == "abandoned"
    listed = cli.ok("yeast", "intervention", "list", "--status", "abandoned")[
        "interventions"
    ]
    assert [i["code"] for i in listed] == ["YV1"]


def test_kinds(cli: Cli) -> None:
    seed(cli)
    kinds = cli.ok("yeast", "kinds")
    assert kinds["inorganic_cap_g_hl"] == "96"
    dap = [p for p in kinds["products"] if p["product"] == "dap"][0]
    assert dap["yan_mg_l_per_g_hl"] == "2.1"
    example = [
        e
        for e in kinds["required_yan_examples"]
        if e["brix"] == "22" and e["demand_class"] == "medium"
    ][0]
    assert example["required_yan_mg_l"] == 242


def test_report_aggregates(cli: Cli) -> None:
    seed(cli)
    add_strain(cli)
    plan(cli)
    rehydrate(cli)
    cli.ok("yeast", "inoculation", "pitch", "YI1", "--on", "2023-09-20")
    cli.ok(
        "yeast",
        "yan",
        "add",
        "YA1",
        "--lot",
        "L26-CAB",
        "--yan-mg-l",
        "120",
        "--brix",
        "24",
        "--demand-class",
        "medium",
        "--on",
        "2023-09-20",
    )
    add_nutrient(cli)
    diagnose(cli)
    report = cli.ok("yeast", "report", "--year", "2023")
    assert report["strains_active"] == 1
    assert report["inoculations_by_status"]["inoculated"] == 1
    assert report["fermenting_lots_without_inoculation"] == []
    assert report["yan_by_verdict"]["deficient"] == 1
    assert report["additions_by_product"]["dap"]["additions"] == 1
    assert report["interventions_by_cause"]["alcohol_toxicity"] == 1
    assert report["restart_success_pct"] is None


def test_report_uncovered_fermenting_lot(cli: Cli) -> None:
    seed(cli)
    report = cli.ok("yeast", "report")
    codes = [lot["code"] for lot in report["fermenting_lots_without_inoculation"]]
    assert codes == ["L26-CAB"]


def test_audit_rows_written(cli: Cli) -> None:
    seed(cli)
    add_strain(cli)
    plan(cli)
    entries = cli.ok("audit", "--entity", "yeast_strains")["audit"]
    assert entries[0]["action"] == "yeast.strain.add"
    entries = cli.ok("audit", "--entity", "yeast_inoculations")["audit"]
    assert entries[0]["action"] == "yeast.inoculation.plan"


def test_pied_de_cuve_and_state_guards(cli: Cli) -> None:
    seed(cli)
    add_strain(cli)
    view = plan(cli, kind="pied_de_cuve", role="restart", must_brix="4")
    assert view["kind"] == "pied_de_cuve"
    cli.fails(
        1,
        *argv(
            ["yeast", "inoculation", "rehydrate", "YI1"],
            {
                "water_temp_c": "38",
                "minutes": "20",
                "protectant": "none",
                "acclimatisation_steps": "0",
            },
        ),
    )
    cli.ok("yeast", "inoculation", "pitch", "YI1", "--on", "2023-09-21")
    cli.fails(1, "yeast", "inoculation", "cancel", "YI1", "--reason", "no")
    failed = cli.ok("yeast", "inoculation", "fail", "YI1", "--reason", "starter died")[
        "inoculation"
    ]
    assert failed["status"] == "failed"
    shown = cli.ok("yeast", "inoculation", "show", "YI1")["inoculation"]
    assert shown["fail_reason"] == "starter died"
    listed = cli.ok("yeast", "inoculation", "list", "--role", "restart")["inoculations"]
    assert [i["code"] for i in listed] == ["YI1"]


def test_resolve_with_override_and_show(cli: Cli) -> None:
    seed(cli)
    add_strain(cli)
    diagnose(cli, cause="fructose", va_g_l="0.5")
    cli.ok(
        "yeast",
        "intervention",
        "treat",
        "YV1",
        "--treatment-plan",
        "warm and rouse",
    )
    cli.ok(
        "yeast",
        "intervention",
        "restart",
        "YV1",
        "--restart-strain",
        "EC1118",
        "--pied-de-cuve-pct",
        "12",
        "--override-reason",
        "big starter already built",
        "--on",
        "2023-10-08",
    )
    view = cli.ok(
        "yeast",
        "intervention",
        "resolve",
        "YV1",
        "--final-residual-g-l",
        "8",
        "--override-reason",
        "sold as medium-sweet",
        "--on",
        "2023-10-20",
    )["intervention"]
    assert view["status"] == "resolved"
    shown = cli.ok("yeast", "intervention", "show", "YV1")["intervention"]
    assert shown["final_residual_g_l"] == "8"
