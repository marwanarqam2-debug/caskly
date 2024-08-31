"""Microbial: verdict bands, modifiers, treatment gates, lifecycle."""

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


def argv_for(code: str, *switches: str, **flags: str | None) -> list[str]:
    merged: dict[str, str | None] = {
        "lot": "L26-CHA",
        "organism": "brettanomyces",
        "method": "pcr",
        "context": "ageing",
        "cfu_per_ml": "50",
        "on": "2023-11-01",
    }
    merged.update(flags)
    return argv(["microbial", "test", "add", code], merged) + list(switches)


def record(cli: Cli, code: str, *switches: str, **flags: str | None) -> dict[str, Any]:
    return cli.ok(*argv_for(code, *switches, **flags))


def treatment_argv(code: str, **flags: str | None) -> list[str]:
    merged: dict[str, str | None] = {
        "lot": "L26-CHA",
        "kind": "chitosan",
        "organism": "brettanomyces",
        "dose_g_hl": "5",
        "on": "2023-11-06",
    }
    merged.update(flags)
    return argv(["microbial", "treatment", "plan", code], merged)


def plan(cli: Cli, code: str, **flags: str | None) -> dict[str, Any]:
    return cli.ok(*treatment_argv(code, **flags))["treatment"]


def test_low_brett_test_derives_fields(cli: Cli) -> None:
    seed(cli)
    result = record(cli, "MT1", ethylphenol_ug_l="120", ethylguaiacol_ug_l="60")
    test = result["test"]
    assert result["state"] == "watch"
    assert test["verdict"] == "low"
    assert test["base_verdict"] == "low"
    assert test["detected"] is True
    assert test["result_kind"] == "count"
    assert test["organism_class"] == "yeast"
    assert test["established_above_cfu_per_ml"] == 100
    assert test["spoilage_above_cfu_per_ml"] == 1000
    assert test["volatile_phenols_ug_l"] == 180
    assert test["phenolic_taint"] is False
    assert test["escalations"] == []
    assert test["vessel_code"] == "T1"


def test_brett_verdict_bands(cli: Cli) -> None:
    seed(cli)
    cases = [
        ("MT1", "0", "not_detected", "clean"),
        ("MT2", "1", "low", "watch"),
        ("MT3", "100", "low", "watch"),
        ("MT4", "101", "established", "established"),
        ("MT5", "1000", "established", "established"),
        ("MT6", "1001", "spoilage_risk", "spoilage_risk"),
    ]
    for index, (code, cfu, verdict, state) in enumerate(cases):
        result = record(cli, code, cfu_per_ml=cfu, on=f"2023-11-{index + 1:02d}")
        assert result["test"]["verdict"] == verdict
        assert result["state"] == state


def test_verdict_bands_differ_per_organism(cli: Cli) -> None:
    seed(cli)
    cases = [
        ("MT1", "acetobacter", "101", "established"),
        ("MT2", "lactobacillus", "1000", "low"),
        ("MT3", "lactobacillus", "1001", "established"),
        ("MT4", "pediococcus", "100001", "spoilage_risk"),
        ("MT5", "oenococcus", "100000", "low"),
        ("MT6", "oenococcus", "100001", "established"),
        ("MT7", "oenococcus", "1000001", "spoilage_risk"),
        ("MT8", "saccharomyces", "10001", "spoilage_risk"),
        ("MT9", "zygosaccharomyces", "1", "established"),
        ("MT10", "zygosaccharomyces", "101", "spoilage_risk"),
        ("MT11", "other", "101", "established"),
    ]
    for index, (code, organism, cfu, verdict) in enumerate(cases):
        result = record(
            cli,
            code,
            organism=organism,
            cfu_per_ml=cfu,
            on=f"2023-11-{index + 1:02d}",
        )
        assert result["test"]["verdict"] == verdict


def test_saccharomyces_fermenting_is_the_workforce(cli: Cli) -> None:
    seed(cli)
    add_lot(cli, "L26-FER", status="fermenting")
    result = record(
        cli,
        "MT1",
        lot="L26-FER",
        organism="saccharomyces",
        context="fermenting",
        cfu_per_ml="50000000",
        residual_sugar_g_l="120",
    )
    assert result["test"]["verdict"] == "low"
    assert result["test"]["sugar_risk"] is False
    assert result["state"] == "watch"


def test_qualitative_results(cli: Cli) -> None:
    seed(cli)
    result = cli.ok(
        *argv_for("MT1", "--detected", method="microscopy", cfu_per_ml=None)
    )
    assert result["test"]["verdict"] == "established"
    assert result["test"]["result_kind"] == "qualitative"
    result = cli.ok(
        *argv_for(
            "MT2",
            "--not-detected",
            method="atp_swab",
            cfu_per_ml=None,
            on="2023-11-02",
        )
    )
    assert result["test"]["verdict"] == "not_detected"
    assert result["state"] == "clean"


def test_contradictory_results_refused(cli: Cli) -> None:
    seed(cli)
    err = cli.fails(2, *argv_for("MT1", "--detected", cfu_per_ml="0"))
    assert "contradicts" in err["message"]
    err = cli.fails(2, *argv_for("MT1", "--not-detected", cfu_per_ml="50"))
    assert "contradicts" in err["message"]
    cli.fails(2, *argv_for("MT1", "--detected", "--not-detected", cfu_per_ml=None))
    err = cli.fails(2, *argv_for("MT1", cfu_per_ml=None))
    assert "needs a result" in err["message"]
    # Consistent flag plus count is accepted.
    record(cli, "MT1", "--detected")
    record(cli, "MT2", "--not-detected", cfu_per_ml="0", on="2023-11-02")


def test_atp_swab_gives_no_count(cli: Cli) -> None:
    seed(cli)
    err = cli.fails(2, *argv_for("MT1", method="atp_swab"))
    assert "relative light units" in err["message"]


def test_sugar_escalates_refermenters(cli: Cli) -> None:
    seed(cli)
    # Saccharomyces low at 50 cfu/mL, but 13 g/L sugar remains.
    result = record(
        cli,
        "MT1",
        organism="saccharomyces",
        residual_sugar_g_l="13",
    )
    assert result["test"]["base_verdict"] == "low"
    assert result["test"]["verdict"] == "established"
    assert result["test"]["escalations"] == ["residual_sugar"]
    assert result["test"]["sugar_risk"] is True
    # Any Zygosaccharomyces detection in a sweet wine is
    # straight to spoilage risk.
    result = record(
        cli,
        "MT2",
        organism="zygosaccharomyces",
        cfu_per_ml="1",
        residual_sugar_g_l="13",
        on="2023-11-02",
    )
    assert result["test"]["verdict"] == "spoilage_risk"
    # Dry wine (2.0 g/L is not above the line) does not escalate.
    result = record(
        cli,
        "MT3",
        organism="zygosaccharomyces",
        cfu_per_ml="1",
        residual_sugar_g_l="2",
        on="2023-11-03",
    )
    assert result["test"]["verdict"] == "established"
    # Sugar does not escalate Brett: it is not a refermenter.
    result = record(cli, "MT4", residual_sugar_g_l="13", on="2023-11-04")
    assert result["test"]["verdict"] == "low"


def test_phenol_taint_flags_regardless_of_count(cli: Cli) -> None:
    seed(cli)
    result = record(
        cli,
        "MT1",
        cfu_per_ml="0",
        ethylphenol_ug_l="300",
        ethylguaiacol_ug_l="100",
    )
    test = result["test"]
    assert test["base_verdict"] == "not_detected"
    assert test["volatile_phenols_ug_l"] == 400
    assert test["phenolic_taint"] is True
    assert test["verdict"] == "established"
    assert test["escalations"] == ["volatile_phenols"]
    assert result["state"] == "established"
    # Just under the threshold is not taint.
    result = record(
        cli,
        "MT2",
        cfu_per_ml="0",
        ethylphenol_ug_l="399",
        on="2023-11-02",
    )
    assert result["test"]["phenolic_taint"] is False
    assert result["test"]["verdict"] == "not_detected"


def test_acetic_acid_escalates_acetobacter(cli: Cli) -> None:
    seed(cli)
    result = record(cli, "MT1", organism="acetobacter", acetic_acid_g_l="0.90")
    assert result["test"]["base_verdict"] == "low"
    assert result["test"]["verdict"] == "established"
    assert result["test"]["acetic_working"] is True
    assert result["test"]["escalations"] == ["acetic_acid"]
    result = record(
        cli,
        "MT2",
        organism="acetobacter",
        acetic_acid_g_l="0.89",
        on="2023-11-02",
    )
    assert result["test"]["verdict"] == "low"


def test_test_sanity_bounds(cli: Cli) -> None:
    seed(cli)
    for flags in (
        {"cfu_per_ml": "-1"},
        {"cfu_per_ml": "1000000001"},
        {"cfu_per_ml": "1.5"},
        {"ethylphenol_ug_l": "10001"},
        {"ethylguaiacol_ug_l": "-5"},
        {"acetic_acid_g_l": "3.001"},
        {"residual_sugar_g_l": "400.1"},
    ):
        err = cli.fails(2, *argv_for("MTX", **flags))
        assert err["error"] == "validation_error"


def test_exact_duplicate_test_refused(cli: Cli) -> None:
    seed(cli)
    record(cli, "MT1")
    err = cli.fails(2, *argv_for("MT2"))
    assert "MT1" in err["message"]
    # A different method the same day is a genuine second look.
    record(cli, "MT2", method="culture_plate")


def test_duplicate_code_conflicts(cli: Cli) -> None:
    seed(cli)
    record(cli, "MT1")
    err = cli.fails(1, *argv_for("mt1", cfu_per_ml="60"))
    assert err["error"] == "conflict"


def test_void_test_rederives_state(cli: Cli) -> None:
    seed(cli)
    record(cli, "MT1", cfu_per_ml="5000")
    record(cli, "MT2", cfu_per_ml="0", on="2023-11-02")
    result = cli.ok("microbial", "test", "void", "MT2", "--reason", "sample swapped")
    assert result["test"]["status"] == "void"
    assert result["state"] == "spoilage_risk"
    listed = cli.ok("microbial", "test", "list", "--lot", "L26-CHA")["tests"]
    assert [item["code"] for item in listed] == ["MT1"]
    listed = cli.ok("microbial", "test", "list", "--lot", "L26-CHA", "--include-void")[
        "tests"
    ]
    assert len(listed) == 2
    err = cli.fails(1, "microbial", "test", "void", "MT2", "--reason", "again")
    assert err["error"] == "illegal_transition"


def test_bottled_context_rule(cli: Cli) -> None:
    seed(cli)
    add_lot(cli, "L26-BOT", status="bottled")
    err = cli.fails(1, *argv_for("MT1", lot="L26-BOT"))
    assert err["error"] == "illegal_transition"
    assert "bottled_check" in err["message"]
    result = record(cli, "MT1", lot="L26-BOT", context="bottled_check")
    assert result["test"]["verdict"] == "low"
    # The bottled context on unbottled wine is equally fictional.
    err = cli.fails(1, *argv_for("MT2", context="bottled_check"))
    assert err["error"] == "illegal_transition"
    add_lot(cli, "L26-ARC", status="archived")
    err = cli.fails(1, *argv_for("MT3", lot="L26-ARC", context="bottled_check"))
    assert err["error"] == "illegal_transition"


def test_unknown_lot_is_not_found(cli: Cli) -> None:
    seed(cli)
    err = cli.fails(2, *argv_for("MT1", lot="NOPE"))
    assert err["error"] == "not_found"


def test_test_list_filters(cli: Cli) -> None:
    seed(cli)
    record(cli, "MT1", cfu_per_ml="5000")
    record(
        cli,
        "MT2",
        organism="acetobacter",
        method="culture_plate",
        context="pre_blend",
        cfu_per_ml="0",
        on="2023-11-02",
    )
    spoilage = cli.ok("microbial", "test", "list", "--verdict", "spoilage_risk")[
        "tests"
    ]
    assert [item["code"] for item in spoilage] == ["MT1"]
    plate = cli.ok("microbial", "test", "list", "--method", "culture_plate")["tests"]
    assert [item["code"] for item in plate] == ["MT2"]
    pre = cli.ok("microbial", "test", "list", "--context", "pre_blend")["tests"]
    assert [item["code"] for item in pre] == ["MT2"]
    aceto = cli.ok("microbial", "test", "list", "--organism", "acetobacter")["tests"]
    assert [item["code"] for item in aceto] == ["MT2"]


def test_treatments_catalog(cli: Cli) -> None:
    seed(cli)
    catalog = cli.ok("microbial", "treatments", actor=None)
    kinds = {item["kind"]: item for item in catalog["treatments"]}
    assert len(kinds) == 7
    assert kinds["sterile_filtration"]["pore_max_um_yeast"] == "0.45"
    assert kinds["sterile_filtration"]["pore_max_um_bacteria"] == "0.65"
    assert kinds["chitosan"]["dose_cap_g_hl"] == "10"
    assert kinds["dmdc"]["dose_cap_mg_l"] == 200
    assert kinds["lysozyme"]["dose_cap_g_hl"] == "50"
    organisms = {item["organism"]: item for item in catalog["organisms"]}
    assert len(organisms) == 8
    assert organisms["brettanomyces"]["spoilage_above_cfu_per_ml"] == 1000
    assert organisms["oenococcus"]["organism_class"] == "bacteria"


def test_chitosan_dose_and_happy_path(cli: Cli) -> None:
    seed(cli)
    record(cli, "MT1", cfu_per_ml="500")
    treatment = plan(cli, "MX1", budget="40")
    # 5 g/hL on 2000 L (20 hL) is 100 g.
    assert treatment["planned_product_g"] == "100"
    assert treatment["dose_g_hl"] == "5"
    assert treatment["baseline_code"] == "MT1"
    assert treatment["baseline_verdict"] == "established"
    assert treatment["blind"] is False
    assert treatment["second_approver_required"] is False
    assert treatment["status"] == "planned"


def test_chitosan_cap_and_target_gates(cli: Cli) -> None:
    seed(cli)
    record(cli, "MT1", cfu_per_ml="500")
    err = cli.fails(2, *treatment_argv("MX1", dose_g_hl="10.01"))
    assert "exceeds the 10 g/hL cap" in err["message"]
    treatment = plan(cli, "MX1", dose_g_hl="12", override_reason="heavy Brett load")
    assert treatment["planned_product_g"] == "240"
    assert treatment["override_reason"] == "heavy Brett load"
    # Past the absolute ceiling even an override cannot go.
    cli.fails(
        2,
        *treatment_argv("MX2", dose_g_hl="20.01", override_reason="more is more"),
    )
    # Chitosan against a non-Brett target is off-label.
    record(cli, "MT2", organism="saccharomyces", cfu_per_ml="500")
    err = cli.fails(2, *treatment_argv("MX3", organism="saccharomyces"))
    assert "Brett-focused" in err["message"]
    plan(
        cli,
        "MX3",
        organism="saccharomyces",
        override_reason="house protocol for refermenters",
    )


def test_sterile_filtration_pore_rules(cli: Cli) -> None:
    seed(cli)
    record(cli, "MT1", cfu_per_ml="500")
    treatment = plan(
        cli,
        "MX1",
        kind="sterile_filtration",
        dose_g_hl=None,
        pore_um="0.45",
    )
    assert treatment["pore_um"] == "0.45"
    assert treatment["pore_max_um"] == "0.45"
    assert treatment["planned_product_g"] is None
    # 0.65 um cannot claim yeast removal without an override.
    err = cli.fails(
        2,
        *treatment_argv(
            "MX2", kind="sterile_filtration", dose_g_hl=None, pore_um="0.65"
        ),
    )
    assert "cannot claim brettanomyces removal" in err["message"]
    plan(
        cli,
        "MX2",
        kind="sterile_filtration",
        dose_g_hl=None,
        pore_um="0.65",
        override_reason="prefiltration step before 0.45 um",
    )
    # Bacteria may claim removal at 0.65 um.
    record(cli, "MT2", organism="acetobacter", cfu_per_ml="500")
    treatment = plan(
        cli,
        "MX3",
        kind="sterile_filtration",
        organism="acetobacter",
        dose_g_hl=None,
        pore_um="0.65",
    )
    assert treatment["pore_max_um"] == "0.65"
    # An unidentified target meets the strict yeast line.
    record(cli, "MT3", organism="other", cfu_per_ml="500")
    cli.fails(
        2,
        *treatment_argv(
            "MX4",
            kind="sterile_filtration",
            organism="other",
            dose_g_hl=None,
            pore_um="0.65",
        ),
    )
    # Pore bounds refuse nonsense outright.
    cli.fails(
        2,
        *treatment_argv(
            "MX5", kind="sterile_filtration", dose_g_hl=None, pore_um="1.01"
        ),
    )


def test_dmdc_rules(cli: Cli) -> None:
    seed(cli)
    add_lot(cli, "L26-RDY", status="ready")
    record(cli, "MT1", lot="L26-RDY", context="pre_bottling", cfu_per_ml="50")
    treatment = plan(
        cli,
        "MX1",
        lot="L26-RDY",
        kind="dmdc",
        dose_g_hl=None,
        dose_mg_l="150",
    )
    # 150 mg/L on 1000 L is 150 g.
    assert treatment["planned_product_g"] == "150"
    assert treatment["dose_mg_l"] == 150
    # The 200 mg/L ceiling is hard: no override buys past it.
    cli.fails(
        2,
        *treatment_argv(
            "MX2",
            lot="L26-RDY",
            kind="dmdc",
            dose_g_hl=None,
            dose_mg_l="201",
            override_reason="extra safety",
        ),
    )
    # DMDC on ageing wine is refused; fermenting likewise.
    record(cli, "MT2", cfu_per_ml="50")
    err = cli.fails(
        1,
        *treatment_argv("MX3", kind="dmdc", dose_g_hl=None, dose_mg_l="150"),
    )
    assert err["error"] == "illegal_transition"
    add_lot(cli, "L26-FER", status="fermenting")
    record(cli, "MT3", lot="L26-FER", context="fermenting", cfu_per_ml="50")
    cli.fails(
        1,
        *treatment_argv(
            "MX4",
            lot="L26-FER",
            kind="dmdc",
            dose_g_hl=None,
            dose_mg_l="150",
        ),
    )


def test_lysozyme_rules(cli: Cli) -> None:
    seed(cli)
    record(cli, "MT1", organism="lactobacillus", cfu_per_ml="5000")
    treatment = plan(
        cli, "MX1", kind="lysozyme", organism="lactobacillus", dose_g_hl="25"
    )
    # 25 g/hL on 2000 L is 500 g.
    assert treatment["planned_product_g"] == "500"
    err = cli.fails(
        2,
        *treatment_argv(
            "MX2", kind="lysozyme", organism="lactobacillus", dose_g_hl="50.01"
        ),
    )
    assert "exceeds the 50 g/hL cap" in err["message"]
    # Lysozyme does nothing to yeast or Acetobacter: hard refusal.
    record(cli, "MT2", cfu_per_ml="500")
    err = cli.fails(2, *treatment_argv("MX3", kind="lysozyme"))
    assert "lactic bacteria only" in err["message"]
    record(cli, "MT3", organism="acetobacter", cfu_per_ml="500")
    cli.fails(
        2,
        *treatment_argv(
            "MX4", kind="lysozyme", organism="acetobacter", override_reason="try"
        ),
    )


def test_so2_shock_molecular_derivation_and_gate(cli: Cli) -> None:
    seed(cli)
    record(cli, "MT1", cfu_per_ml="500")
    treatment = plan(
        cli,
        "MX1",
        kind="so2_shock",
        dose_g_hl=None,
        target_free_so2_mg_l="50",
        ph="3.60",
    )
    # 50 / (1 + 10 ** 1.79) = 0.798 mg/L molecular.
    assert treatment["molecular_so2_mg_l"] == "0.798"
    assert treatment["molecular_floor_met"] is True
    # 20 mg/L free at pH 3.80 is 0.203 molecular: not a shock.
    err = cli.fails(
        2,
        *treatment_argv(
            "MX2",
            kind="so2_shock",
            dose_g_hl=None,
            target_free_so2_mg_l="20",
            ph="3.80",
        ),
    )
    assert "not a shock" in err["message"]
    plan(
        cli,
        "MX2",
        kind="so2_shock",
        dose_g_hl=None,
        target_free_so2_mg_l="20",
        ph="3.80",
        override_reason="gentle nudge before blending",
    )
    # pH is required: without it molecular SO2 is unknowable.
    err = cli.fails(
        2,
        *treatment_argv(
            "MX3", kind="so2_shock", dose_g_hl=None, target_free_so2_mg_l="50"
        ),
    )
    assert "--ph" in err["message"]


def test_heat_flash_and_uv_rules(cli: Cli) -> None:
    seed(cli)
    record(cli, "MT1", cfu_per_ml="500")
    treatment = plan(
        cli,
        "MX1",
        kind="heat_flash",
        dose_g_hl=None,
        temp_c="72",
        seconds="30",
    )
    assert treatment["temp_c"] == "72"
    assert treatment["duration_seconds"] == 30
    err = cli.fails(
        2,
        *treatment_argv(
            "MX2", kind="heat_flash", dose_g_hl=None, temp_c="55", seconds="30"
        ),
    )
    assert "outside the 60-85 C working window" in err["message"]
    plan(
        cli,
        "MX2",
        kind="heat_flash",
        dose_g_hl=None,
        temp_c="88",
        seconds="5",
        override_reason="fortified base wine, heat tolerant",
    )
    cli.fails(
        2,
        *treatment_argv(
            "MX3", kind="heat_flash", dose_g_hl=None, temp_c="96", seconds="5"
        ),
    )
    treatment = plan(
        cli, "MX4", kind="uv_treatment", dose_g_hl=None, uv_dose_mj_cm2="250"
    )
    assert treatment["uv_dose_mj_cm2"] == "250"
    err = cli.fails(
        2,
        *treatment_argv(
            "MX5", kind="uv_treatment", dose_g_hl=None, uv_dose_mj_cm2="401"
        ),
    )
    assert "exceeds the 400 mJ/cm2 cap" in err["message"]
    plan(
        cli,
        "MX5",
        kind="uv_treatment",
        dose_g_hl=None,
        uv_dose_mj_cm2="450",
        override_reason="turbid wine, dose compensation",
    )


def test_treatment_parameter_ownership(cli: Cli) -> None:
    seed(cli)
    record(cli, "MT1", cfu_per_ml="500")
    err = cli.fails(2, *treatment_argv("MX1", pore_um="0.45"))
    assert "does not belong" in err["message"]
    err = cli.fails(2, *treatment_argv("MX1", dose_g_hl=None))
    assert "needs --dose-g-hl" in err["message"]


def test_blind_treatment_gate(cli: Cli) -> None:
    seed(cli)
    # No test at all for the organism.
    err = cli.fails(2, *treatment_argv("MX1"))
    assert "would be blind" in err["message"]
    treatment = plan(cli, "MX1", override_reason="neighbour barrel Brett-positive")
    assert treatment["blind"] is True
    assert treatment["baseline_code"] is None
    # A clean latest test is blind prophylaxis too.
    record(cli, "MT1", cfu_per_ml="0")
    err = cli.fails(2, *treatment_argv("MX2"))
    assert "not_detected" in err["message"]
    plan(cli, "MX2", override_reason="sweet wine, bottling Friday")


def test_bottled_and_empty_lots_cannot_be_treated(cli: Cli) -> None:
    seed(cli)
    add_lot(cli, "L26-BOT", status="bottled")
    record(cli, "MT1", lot="L26-BOT", context="bottled_check", cfu_per_ml="500")
    err = cli.fails(1, *treatment_argv("MX1", lot="L26-BOT"))
    assert err["error"] == "illegal_transition"
    add_lot(cli, "L26-EMPTY", status="ageing", volume="0")
    record(cli, "MT2", lot="L26-EMPTY", cfu_per_ml="500")
    err = cli.fails(2, *treatment_argv("MX2", lot="L26-EMPTY"))
    assert "holds no wine" in err["message"]


def test_spoilage_treatment_needs_second_approver(cli: Cli) -> None:
    seed(cli)
    record(cli, "MT1", cfu_per_ml="5000")
    treatment = plan(cli, "MX1")
    assert treatment["second_approver_required"] is True
    err = cli.fails(1, "microbial", "treatment", "approve", "MX1", "--on", "2023-11-06")
    assert "someone other" in err["message"]
    approved = cli.ok(
        "microbial",
        "treatment",
        "approve",
        "MX1",
        "--on",
        "2023-11-06",
        actor="winemaker",
    )["treatment"]
    assert approved["approved_by"] == "winemaker"


def test_lifecycle_wrong_state_refusals(cli: Cli) -> None:
    seed(cli)
    record(cli, "MT1", cfu_per_ml="500")
    plan(cli, "MX1")
    err = cli.fails(1, "microbial", "treatment", "done", "MX1")
    assert "not approved" in err["message"]
    cli.fails(2, "microbial", "treatment", "approve", "MX1", "--on", "2023-11-01")
    cli.ok("microbial", "treatment", "approve", "MX1", "--on", "2023-11-06")
    err = cli.fails(1, "microbial", "treatment", "approve", "MX1", "--on", "2023-11-07")
    assert err["error"] == "illegal_transition"
    cli.fails(2, "microbial", "treatment", "done", "MX1", "--on", "2023-11-05")
    cli.ok("microbial", "treatment", "done", "MX1", "--on", "2023-11-08")
    err = cli.fails(
        1, "microbial", "treatment", "cancel", "MX1", "--reason", "too late"
    )
    assert err["error"] == "illegal_transition"


def test_cancel_from_planned_and_approved(cli: Cli) -> None:
    seed(cli)
    record(cli, "MT1", cfu_per_ml="500")
    plan(cli, "MX1")
    cancelled = cli.ok(
        "microbial", "treatment", "cancel", "MX1", "--reason", "blend instead"
    )["treatment"]
    assert cancelled["status"] == "cancelled"
    plan(cli, "MX2")
    cli.ok("microbial", "treatment", "approve", "MX2", "--on", "2023-11-06")
    cancelled = cli.ok(
        "microbial", "treatment", "cancel", "MX2", "--reason", "tank moved"
    )["treatment"]
    assert cancelled["status"] == "cancelled"


def test_done_with_verifying_retest_clears(cli: Cli) -> None:
    seed(cli)
    record(cli, "MT1", cfu_per_ml="5000")
    plan(cli, "MX1", budget="40")
    cli.ok(
        "microbial",
        "treatment",
        "approve",
        "MX1",
        "--on",
        "2023-11-06",
        actor="winemaker",
    )
    record(cli, "MT2", cfu_per_ml="0", on="2023-11-12")
    result = cli.ok(
        "microbial",
        "treatment",
        "done",
        "MX1",
        "--result-test",
        "MT2",
        "--actual-cost",
        "38.50",
        "--on",
        "2023-11-12",
    )
    treatment = result["treatment"]
    assert treatment["status"] == "done"
    assert treatment["cleared"] is True
    # log10(5000 / 1) to the detection floor.
    assert treatment["log10_reduction"] == 3.7
    assert treatment["verdict_improved"] is True
    assert treatment["actual_product_g"] == "100"
    assert treatment["variance"] == "-$1.50"
    assert result["state"] == "clean"


def test_partial_log_reduction(cli: Cli) -> None:
    seed(cli)
    record(cli, "MT1", cfu_per_ml="5000")
    plan(cli, "MX1")
    cli.ok(
        "microbial",
        "treatment",
        "approve",
        "MX1",
        "--on",
        "2023-11-06",
        actor="winemaker",
    )
    record(cli, "MT2", cfu_per_ml="50", on="2023-11-12")
    treatment = cli.ok(
        "microbial",
        "treatment",
        "done",
        "MX1",
        "--result-test",
        "MT2",
        "--on",
        "2023-11-12",
    )["treatment"]
    assert treatment["log10_reduction"] == 2.0
    assert treatment["cleared"] is False
    assert treatment["result_verdict"] == "low"


def test_result_test_rules(cli: Cli) -> None:
    seed(cli)
    add_lot(cli, "L26-OTH", status="ageing")
    record(cli, "MT1", cfu_per_ml="500", on="2023-11-01")
    record(cli, "MT0", cfu_per_ml="600", on="2023-10-20")
    record(cli, "MTX", lot="L26-OTH", cfu_per_ml="0", on="2023-11-10")
    record(cli, "MTA", organism="acetobacter", cfu_per_ml="0", on="2023-11-10")
    plan(cli, "MX1")
    cli.ok("microbial", "treatment", "approve", "MX1", "--on", "2023-11-06")
    for result_code in ("MT1", "MT0", "MTX", "MTA"):
        cli.fails(
            2,
            "microbial",
            "treatment",
            "done",
            "MX1",
            "--result-test",
            result_code,
            "--on",
            "2023-11-12",
        )
    record(cli, "MT2", cfu_per_ml="0", on="2023-11-10")
    cli.ok("microbial", "test", "void", "MT2", "--reason", "contaminated plate")
    err = cli.fails(
        1,
        "microbial",
        "treatment",
        "done",
        "MX1",
        "--result-test",
        "MT2",
        "--on",
        "2023-11-12",
    )
    assert err["error"] == "illegal_transition"


def test_done_without_retest_is_treated_unverified(cli: Cli) -> None:
    seed(cli)
    record(cli, "MT1", cfu_per_ml="500")
    plan(cli, "MX1", budget="40")
    cli.ok("microbial", "treatment", "approve", "MX1", "--on", "2023-11-06")
    result = cli.ok("microbial", "treatment", "done", "MX1", "--on", "2023-11-08")
    assert result["state"] == "treated_unverified"
    assert result["treatment"]["cleared"] is None
    assert result["treatment"]["actual_cost"] == "$40.00"
    # A fresh retest settles the state again.
    settled = record(cli, "MT2", cfu_per_ml="0", on="2023-11-15")
    assert settled["state"] == "clean"


def test_actual_product_override(cli: Cli) -> None:
    seed(cli)
    record(cli, "MT1", cfu_per_ml="500")
    plan(cli, "MX1")
    cli.ok("microbial", "treatment", "approve", "MX1", "--on", "2023-11-06")
    treatment = cli.ok(
        "microbial",
        "treatment",
        "done",
        "MX1",
        "--actual-product-g",
        "95",
        "--on",
        "2023-11-08",
    )["treatment"]
    assert treatment["actual_product_g"] == "95"


def test_due_before_planned_refused(cli: Cli) -> None:
    seed(cli)
    record(cli, "MT1", cfu_per_ml="500")
    cli.fails(2, *treatment_argv("MX1", due="2023-11-01"))


def test_treatment_list_filters(cli: Cli) -> None:
    seed(cli)
    record(cli, "MT1", cfu_per_ml="500")
    record(cli, "MT2", organism="lactobacillus", cfu_per_ml="5000")
    plan(cli, "MX1")
    plan(cli, "MX2", kind="lysozyme", organism="lactobacillus", dose_g_hl="25")
    lysozyme = cli.ok("microbial", "treatment", "list", "--kind", "lysozyme")[
        "treatments"
    ]
    assert [item["code"] for item in lysozyme] == ["MX2"]
    planned = cli.ok("microbial", "treatment", "list", "--status", "planned")[
        "treatments"
    ]
    assert len(planned) == 2
    brett = cli.ok("microbial", "treatment", "list", "--organism", "brettanomyces")[
        "treatments"
    ]
    assert [item["code"] for item in brett] == ["MX1"]
    lot = cli.ok("microbial", "treatment", "list", "--lot", "L26-CHA")["treatments"]
    assert len(lot) == 2


def test_lot_view_aggregates(cli: Cli) -> None:
    seed(cli)
    record(cli, "MT1", cfu_per_ml="5000")
    record(cli, "MT2", organism="acetobacter", cfu_per_ml="0")
    plan(cli, "MX1", budget="40")
    cli.ok(
        "microbial",
        "treatment",
        "approve",
        "MX1",
        "--on",
        "2023-11-06",
        actor="winemaker",
    )
    record(cli, "MT3", cfu_per_ml="0", on="2023-11-12")
    cli.ok(
        "microbial",
        "treatment",
        "done",
        "MX1",
        "--result-test",
        "MT3",
        "--actual-cost",
        "30",
        "--on",
        "2023-11-12",
    )
    view = cli.ok("microbial", "lot", "--lot", "L26-CHA")
    assert view["state"] == "clean"
    assert view["organisms_measured"] == 2
    assert view["tests_recorded"] == 3
    assert view["treatments_done"] == 1
    assert view["cleared_treatments"] == 1
    assert view["spend"] == "$30.00"
    by_organism = {item["organism"]: item for item in view["organisms"]}
    assert len(by_organism) == 8
    assert by_organism["brettanomyces"]["state"] == "clean"
    assert by_organism["oenococcus"]["state"] == "unmeasured"


def test_lot_state_is_worst_organism(cli: Cli) -> None:
    seed(cli)
    record(cli, "MT1", cfu_per_ml="0")
    record(cli, "MT2", organism="acetobacter", cfu_per_ml="50")
    view = cli.ok("microbial", "lot", "--lot", "L26-CHA")
    assert view["state"] == "watch"
    assert view["worst_organism"] == "acetobacter"
    record(cli, "MT3", organism="lactobacillus", cfu_per_ml="5000")
    view = cli.ok("microbial", "lot", "--lot", "L26-CHA")
    assert view["state"] == "established"
    assert view["worst_verdict"] == "established"


def test_unmeasured_lot_view(cli: Cli) -> None:
    seed(cli)
    view = cli.ok("microbial", "lot", "--lot", "L26-CHA")
    assert view["state"] == "unmeasured"
    assert view["latest_test"] is None
    assert view["organisms_measured"] == 0


def test_report_rollup(cli: Cli) -> None:
    seed(cli)
    record(cli, "MT1", cfu_per_ml="5000", ethylphenol_ug_l="500")
    add_lot(cli, "L26-CLN", status="ageing")
    record(cli, "MT2", lot="L26-CLN", cfu_per_ml="0")
    add_lot(cli, "L26-NEW", status="ready")
    add_lot(cli, "L26-MUST", status="must")
    plan(cli, "MX1", budget="40", due="2023-11-10")
    plan(cli, "MX2", due="2023-11-20")
    report = cli.ok("microbial", "report", "--as-of", "2023-11-15")
    assert report["lots_considered"] == 4
    assert report["lots_by_state"]["spoilage_risk"] == 1
    assert report["lots_by_state"]["clean"] == 1
    assert report["lots_by_state"]["unmeasured"] == 2
    assert report["volume_l_by_state"]["spoilage_risk"] == "2000"
    assert report["verdict_counts"]["spoilage_risk"] == 1
    assert report["verdict_counts"]["not_detected"] == 1
    assert [item["lot_code"] for item in report["spoilage_risk_lots"]] == ["L26-CHA"]
    assert [item["lot_code"] for item in report["phenolic_taint_lots"]] == ["L26-CHA"]
    # Unmeasured ageing/ready lots are named; the must lot is not.
    assert [item["lot_code"] for item in report["unmeasured_ageing_ready_lots"]] == [
        "L26-NEW"
    ]
    assert [item["code"] for item in report["overdue_treatments"]] == ["MX1"]
    assert [item["code"] for item in report["due_within_7_days"]] == ["MX2"]
    assert len(report["pending_treatments"]) == 2
    assert report["tests_recorded"] == 2
    assert report["planned_budget"] == "$40.00"


def test_report_history_and_spend(cli: Cli) -> None:
    seed(cli)
    record(cli, "MT1", cfu_per_ml="5000")
    plan(cli, "MX1", budget="40")
    cli.ok(
        "microbial",
        "treatment",
        "approve",
        "MX1",
        "--on",
        "2023-11-06",
        actor="winemaker",
    )
    record(cli, "MT2", cfu_per_ml="0", on="2023-11-12")
    cli.ok(
        "microbial",
        "treatment",
        "done",
        "MX1",
        "--result-test",
        "MT2",
        "--actual-cost",
        "30",
        "--on",
        "2023-11-12",
    )
    report = cli.ok("microbial", "report", "--as-of", "2023-11-15")
    assert report["treatments_done"] == 1
    assert report["treatment_history"][0]["code"] == "MX1"
    assert [item["code"] for item in report["cleared_treatments"]] == ["MX1"]
    assert report["spend"] == "$30.00"
    assert report["lots_by_state"]["clean"] == 1


def test_mutation_requires_actor(cli: Cli) -> None:
    seed(cli)
    err = cli.fails(2, *argv_for("MT1"), actor=None)
    assert err["error"] == "validation_error"
    record(cli, "MT1", cfu_per_ml="500")
    err = cli.fails(2, *treatment_argv("MX1"), actor=None)
    assert err["error"] == "validation_error"
    # Reads work without an actor.
    assert cli.ok("microbial", "treatments", actor=None)["treatments"]


def test_audit_trail(cli: Cli) -> None:
    seed(cli)
    record(cli, "MT1", cfu_per_ml="500")
    plan(cli, "MX1")
    cli.ok("microbial", "treatment", "approve", "MX1", "--on", "2023-11-06")
    audit = cli.ok("audit", "--entity", "microbial_treatments")["audit"]
    actions = [entry["action"] for entry in audit]
    assert actions == [
        "microbial.treatment.approve",
        "microbial.treatment.plan",
    ]
    audit = cli.ok("audit", "--entity", "microbial_tests")["audit"]
    assert [entry["action"] for entry in audit] == ["microbial.test.add"]
