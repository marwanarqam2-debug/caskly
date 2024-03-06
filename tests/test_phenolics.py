"""Phenolics: colour bands, hue/browning, fining gates, lifecycle."""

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
            ["lot", "add", "L26-CAB"],
            {
                "name": "North Cabernet",
                "vintage": "2026",
                "style": "red",
                "variety": "Cabernet Sauvignon",
                "status": "ageing",
                "volume_l": "2000",
                "vessel": "T1",
                "started_on": "2026-09-20",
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
                "vintage": "2026",
                "style": style,
                "status": status,
                "volume_l": volume,
            },
        )
    )["lot"]


def reading_argv(code: str, **flags: str | None) -> list[str]:
    merged: dict[str, str | None] = {
        "lot": "L26-CAB",
        "context": "ageing",
        "method": "spectrophotometry",
        "a420": "1.2",
        "a520": "2.4",
        "a620": "0.6",
        "on": "2026-11-01",
    }
    merged.update(flags)
    return argv(["phenolics", "reading", "add", code], merged)


def read(cli: Cli, code: str, **flags: str | None) -> dict[str, Any]:
    return cli.ok(*reading_argv(code, **flags))


def treatment_argv(code: str, **flags: str | None) -> list[str]:
    merged: dict[str, str | None] = {
        "lot": "L26-CAB",
        "agent": "pvpp",
        "purpose": "browning_removal",
        "dose_g_per_hl": "20",
        "on": "2026-11-06",
    }
    merged.update(flags)
    return argv(["phenolics", "treatment", "plan", code], merged)


def plan(cli: Cli, code: str, *extra: str, **flags: str | None) -> dict[str, Any]:
    return cli.ok(*treatment_argv(code, **flags), *extra)["treatment"]


def test_balanced_reading_derives_colour_fields(cli: Cli) -> None:
    seed(cli)
    result = read(
        cli,
        "PR1",
        anthocyanins_mg_l="450",
        total_phenolics_mg_l="3200",
        tannin_g_l="2.5",
        polymeric_pigment_pct="35",
    )
    reading = result["reading"]
    assert result["state"] == "balanced"
    assert reading["assessment"] == "balanced"
    assert reading["colour_intensity"] == "4.2"
    assert reading["hue"] == "0.5"
    assert reading["intensity_band"] == ["3", "7"]
    assert reading["intensity_position"] == "in_band"
    assert reading["intensity_delta_to_band"] == "0"
    assert reading["yellow_share_pct"] == 28.6
    assert reading["red_share_pct"] == 57.1
    assert reading["blue_share_pct"] == 14.3
    assert reading["vessel_code"] == "T1"
    assert reading["tannin_verdict"] == "balanced"
    assert reading["tannin_band_g_l"] == ["1.5", "3.5"]
    assert reading["colour_stability"] == "developing"
    assert reading["browning"] is False
    assert reading["oxidation_suspect"] is False


def test_assessment_bands_and_boundaries_red(cli: Cli) -> None:
    seed(cli)
    result = read(cli, "PR1", a420="0.9", a520="1.8", a620="0.3")
    assert result["reading"]["assessment"] == "balanced"
    # Intensity 2.999 is pale, 7.001 is deep for a red.
    pale = read(cli, "PR2", a420="0.899", a520="1.8", a620="0.3", on="2026-11-02")
    assert pale["reading"]["colour_intensity"] == "2.999"
    assert pale["reading"]["assessment"] == "pale"
    assert pale["state"] == "pale"
    deep = read(cli, "PR3", a420="2.0", a520="3.0", a620="2.001", on="2026-11-03")
    assert deep["reading"]["colour_intensity"] == "7.001"
    assert deep["reading"]["assessment"] == "deep"
    edge = read(cli, "PR4", a420="2.0", a520="3.0", a620="2.0", on="2026-11-04")
    assert edge["reading"]["assessment"] == "balanced"


def test_intensity_delta_to_band_is_signed(cli: Cli) -> None:
    seed(cli)
    pale = read(cli, "PR1", a420="0.6", a520="1.2", a620="0.2")["reading"]
    assert pale["intensity_delta_to_band"] == "1"
    deep = read(cli, "PR2", a420="2.4", a520="3.0", a620="2.1", on="2026-11-02")[
        "reading"
    ]
    assert deep["colour_intensity"] == "7.5"
    assert deep["intensity_delta_to_band"] == "-0.5"


def test_style_bands_differ(cli: Cli) -> None:
    seed(cli)
    # Intensity 1.2: pale red, balanced rose, deep white.
    add_lot(cli, "L26-ROSE", style="rose")
    add_lot(cli, "L26-CHA", style="white")
    rose = read(cli, "PR1", lot="L26-ROSE", a420="0.4", a520="0.7", a620="0.1")
    assert rose["reading"]["assessment"] == "balanced"
    assert rose["reading"]["intensity_band"] == ["0.5", "2"]
    white = read(cli, "PR2", lot="L26-CHA", a420="0.4", a520="0.7", a620="0.1")
    assert white["reading"]["assessment"] == "deep"
    red = read(cli, "PR3", a420="0.4", a520="0.7", a620="0.1")
    assert red["reading"]["assessment"] == "pale"
    add_lot(cli, "L26-SPK", style="sparkling")
    spk = read(cli, "PR4", lot="L26-SPK", a420="0.15", a520="0.05", a620="0.02")
    assert spk["reading"]["assessment"] == "balanced"
    add_lot(cli, "L26-FORT", style="fortified")
    fort = read(cli, "PR5", lot="L26-FORT", a420="1.0", a520="1.8", a620="0.4")
    assert fort["reading"]["assessment"] == "balanced"
    add_lot(cli, "L26-DES", style="dessert")
    des = read(cli, "PR6", lot="L26-DES", a420="0.1", a520="0.05", a620="0.01")
    assert des["reading"]["assessment"] == "pale"


def test_hue_math_and_zero_a520(cli: Cli) -> None:
    seed(cli)
    add_lot(cli, "L26-CHA", style="white")
    reading = read(cli, "PR1", lot="L26-CHA", a420="0.3", a520="0", a620="0.05")[
        "reading"
    ]
    assert reading["colour_intensity"] == "0.35"
    assert reading["hue"] is None
    assert reading["assessment"] == "balanced"
    assert reading["browning"] is False
    # Hue rounds to milli: 1.0 / 3.0 = 0.333.
    reading = read(cli, "PR2", a420="1.0", a520="3.0", a620="0.5")["reading"]
    assert reading["hue"] == "0.333"


def test_tannin_verdict_bands(cli: Cli) -> None:
    seed(cli)
    cases = [
        ("PR1", "1.49", "soft"),
        ("PR2", "1.5", "balanced"),
        ("PR3", "3.5", "balanced"),
        ("PR4", "3.51", "harsh"),
    ]
    for index, (code, tannin, verdict) in enumerate(cases):
        reading = read(cli, code, tannin_g_l=tannin, on=f"2026-11-{index + 1:02d}")[
            "reading"
        ]
        assert reading["tannin_verdict"] == verdict
    add_lot(cli, "L26-CHA", style="white")
    white = read(
        cli,
        "PR5",
        lot="L26-CHA",
        a420="0.25",
        a520="0.05",
        a620="0.02",
        tannin_g_l="0.4",
    )["reading"]
    assert white["tannin_verdict"] == "not_applicable"
    assert white["tannin_band_g_l"] is None
    none = read(cli, "PR6", on="2026-11-06")["reading"]
    assert none["tannin_verdict"] is None


def test_browning_and_oxidation_flags(cli: Cli) -> None:
    seed(cli)
    # Hue 1.2 on a red is past the 0.85 ceiling: browning, and
    # anthocyanins at 100 mg/L make oxidation the suspect.
    reading = read(
        cli,
        "PR1",
        a420="1.8",
        a520="1.5",
        a620="0.4",
        anthocyanins_mg_l="100",
    )["reading"]
    assert reading["hue"] == "1.2"
    assert reading["browning"] is True
    assert reading["oxidation_suspect"] is True
    # Same hue with pigment intact is age, not air.
    reading = read(
        cli,
        "PR2",
        a420="1.8",
        a520="1.5",
        a620="0.4",
        anthocyanins_mg_l="300",
        on="2026-11-02",
    )["reading"]
    assert reading["browning"] is True
    assert reading["oxidation_suspect"] is False
    # Without anthocyanins the oxidation call cannot be made.
    reading = read(cli, "PR3", a420="1.8", a520="1.5", a620="0.4", on="2026-11-03")[
        "reading"
    ]
    assert reading["oxidation_suspect"] is False
    # Hue exactly at the ceiling is not browning yet.
    reading = read(cli, "PR4", a420="1.7", a520="2.0", a620="0.5", on="2026-11-04")[
        "reading"
    ]
    assert reading["hue"] == "0.85"
    assert reading["browning"] is False


def test_polymeric_colour_stability(cli: Cli) -> None:
    seed(cli)
    cases = [
        ("PR1", "10", "fragile"),
        ("PR2", "25", "developing"),
        ("PR3", "40", "stable"),
    ]
    for index, (code, pct, stability) in enumerate(cases):
        reading = read(
            cli,
            code,
            polymeric_pigment_pct=pct,
            on=f"2026-11-{index + 1:02d}",
        )["reading"]
        assert reading["colour_stability"] == stability


def test_reading_sanity_bounds(cli: Cli) -> None:
    seed(cli)
    for flags in (
        {"a420": "3.001"},
        {"a520": "-0.1"},
        {"a620": "1.2345"},
        {"anthocyanins_mg_l": "2001"},
        {"total_phenolics_mg_l": "6001"},
        {"tannin_g_l": "10.01"},
        {"polymeric_pigment_pct": "100.1"},
        {"a420": "0", "a520": "0", "a620": "0"},
    ):
        err = cli.fails(2, *reading_argv("PRX", **flags))
        assert err["error"] == "validation_error"


def test_reading_internal_contradictions(cli: Cli) -> None:
    seed(cli)
    # Tannin 2.5 g/L is 2500 mg/L, past total phenolics 2000.
    err = cli.fails(
        2,
        *reading_argv("PR1", tannin_g_l="2.5", total_phenolics_mg_l="2000"),
    )
    assert "part cannot" in err["message"]
    # Within the 100 mg/L assay tolerance it is accepted.
    read(cli, "PR1", tannin_g_l="2.5", total_phenolics_mg_l="2450")
    # Serious anthocyanins cannot sit with no A520.
    err = cli.fails(
        2,
        *reading_argv("PR2", a520="0.005", anthocyanins_mg_l="450", on="2026-11-02"),
    )
    assert "520" in err["message"]
    err = cli.fails(
        2,
        *reading_argv(
            "PR2",
            anthocyanins_mg_l="0",
            polymeric_pigment_pct="20",
            on="2026-11-02",
        ),
    )
    assert "polymeric" in err["message"]


def test_exact_duplicate_reading_refused(cli: Cli) -> None:
    seed(cli)
    read(cli, "PR1", tannin_g_l="2.5")
    err = cli.fails(2, *reading_argv("PR2", tannin_g_l="2.5"))
    assert "PR1" in err["message"]
    # A different method the same day is a genuine second look.
    read(cli, "PR2", tannin_g_l="2.5", method="hplc")


def test_duplicate_code_conflicts(cli: Cli) -> None:
    seed(cli)
    read(cli, "PR1")
    err = cli.fails(1, *reading_argv("pr1", a420="1.3"))
    assert err["error"] == "conflict"


def test_void_reading_rederives_state(cli: Cli) -> None:
    seed(cli)
    read(cli, "PR1", a420="0.6", a520="1.2", a620="0.2")
    read(cli, "PR2", on="2026-11-02")
    result = cli.ok("phenolics", "reading", "void", "PR2", "--reason", "sample swapped")
    assert result["reading"]["status"] == "void"
    assert result["state"] == "pale"
    listed = cli.ok("phenolics", "reading", "list", "--lot", "L26-CAB")["readings"]
    assert [item["code"] for item in listed] == ["PR1"]
    listed = cli.ok(
        "phenolics", "reading", "list", "--lot", "L26-CAB", "--include-void"
    )["readings"]
    assert len(listed) == 2


def test_void_twice_is_transition_error(cli: Cli) -> None:
    seed(cli)
    read(cli, "PR1")
    cli.ok("phenolics", "reading", "void", "PR1", "--reason", "bad sample")
    err = cli.fails(1, "phenolics", "reading", "void", "PR1", "--reason", "again")
    assert err["error"] == "illegal_transition"


def test_reading_list_filters(cli: Cli) -> None:
    seed(cli)
    read(cli, "PR1", a420="0.6", a520="1.2", a620="0.2")
    read(cli, "PR2", on="2026-11-02", method="hplc", context="pre_blend")
    pale = cli.ok("phenolics", "reading", "list", "--assessment", "pale")["readings"]
    assert [item["code"] for item in pale] == ["PR1"]
    hplc = cli.ok("phenolics", "reading", "list", "--method", "hplc")["readings"]
    assert [item["code"] for item in hplc] == ["PR2"]
    pre = cli.ok("phenolics", "reading", "list", "--context", "pre_blend")["readings"]
    assert [item["code"] for item in pre] == ["PR2"]


def test_bottled_and_archived_lots_refused(cli: Cli) -> None:
    seed(cli)
    add_lot(cli, "L26-BOT", status="bottled", style="red")
    err = cli.fails(1, *reading_argv("PR1", lot="L26-BOT"))
    assert err["error"] == "illegal_transition"
    err = cli.fails(1, *treatment_argv("PT1", lot="L26-BOT"))
    assert err["error"] == "illegal_transition"
    add_lot(cli, "L26-ARC", status="archived", style="red")
    cli.fails(1, *reading_argv("PR1", lot="L26-ARC"))


def test_unknown_lot_is_not_found(cli: Cli) -> None:
    seed(cli)
    err = cli.fails(2, *reading_argv("PR1", lot="NOPE"))
    assert err["error"] == "not_found"


def test_agents_listing(cli: Cli) -> None:
    seed(cli)
    agents = cli.ok("phenolics", "agents")["agents"]
    by_name = {item["agent"]: item for item in agents}
    assert len(agents) == 8
    assert by_name["pvpp"]["max_single_dose_g_per_hl"] == "80"
    assert by_name["pvpp"]["direction"] == "reduce"
    assert by_name["oenological_tannin"]["direction"] == "add"
    assert by_name["gum_arabic"]["direction"] == "stabilise"
    assert by_name["activated_carbon"]["override_always_required"] is True
    assert by_name["egg_white"]["fining_residue_declaration_required"] is True
    assert "egg" in by_name["egg_white"]["allergen_note"]
    assert by_name["isinglass"]["bench_trial_above_g_per_hl"] == "5"


def test_dose_math_from_volume(cli: Cli) -> None:
    seed(cli)
    read(cli, "PR1", tannin_g_l="2.5")
    treatment = plan(cli, "PT1", budget="40", contractor="Cellar Hands Ltd")
    # 20 g/hL on 2000 L is 400 g.
    assert treatment["planned_product_g"] == "400"
    assert treatment["planned_dose_g_per_l"] == "0.2"
    assert treatment["dose_g_per_hl"] == "20"
    assert treatment["agent_cap_g_per_hl"] == "80"
    assert treatment["direction"] == "reduce"
    assert treatment["baseline_code"] == "PR1"
    assert treatment["baseline_colour_intensity"] == "4.2"
    assert treatment["status"] == "planned"
    assert treatment["large_dose"] is False
    assert treatment["over_cap"] is False
    assert treatment["contractor"] == "Cellar Hands Ltd"
    # Rounding is up to the centigram: 10.01 g/hL on 1000 L is
    # 100.1 g exactly; 3.33 g/hL on 2000 L is 66.6 g.
    add_lot(cli, "L26-OTH", style="red")
    other = plan(cli, "PT2", lot="L26-OTH", dose_g_per_hl="10.01")
    assert other["planned_product_g"] == "100.1"
    third = plan(cli, "PT3", dose_g_per_hl="3.33")
    assert third["planned_product_g"] == "66.6"


def test_purpose_must_match_agent(cli: Cli) -> None:
    seed(cli)
    read(cli, "PR1")
    err = cli.fails(2, *treatment_argv("PT1", purpose="tannin_addition"))
    assert "cannot serve" in err["message"]
    err = cli.fails(
        2,
        *treatment_argv("PT1", agent="gum_arabic", purpose="colour_reduction"),
    )
    assert "mouthfeel" in err["message"]


def test_carbon_always_needs_override(cli: Cli) -> None:
    seed(cli)
    read(cli, "PR1")
    err = cli.fails(
        2,
        *treatment_argv("PT1", agent="activated_carbon", purpose="colour_reduction"),
    )
    assert "override" in err["message"]
    treatment = plan(
        cli,
        "PT1",
        agent="activated_carbon",
        purpose="colour_reduction",
        override_reason="smoke taint trial lot",
    )
    assert treatment["override_reason"] == "smoke taint trial lot"


def test_over_cap_needs_override_and_absolute_cap_refuses(cli: Cli) -> None:
    seed(cli)
    read(cli, "PR1")
    # 90 g/hL PVPP is over the 80 cap and large, so it needs both
    # a bench trial and an override.
    err = cli.fails(
        2,
        *treatment_argv(
            "PT1",
            dose_g_per_hl="90",
            bench_trial_on="2026-11-05",
            bench_trial_intensity="3.5",
        ),
    )
    assert "capped at 80" in err["message"]
    treatment = plan(
        cli,
        "PT1",
        dose_g_per_hl="90",
        bench_trial_on="2026-11-05",
        bench_trial_intensity="3.5",
        override_reason="severe browning, split dose rejected",
    )
    assert treatment["over_cap"] is True
    # Past twice the cap no override saves it.
    cli.fails(
        2,
        *treatment_argv(
            "PT2",
            dose_g_per_hl="160.01",
            bench_trial_on="2026-11-05",
            bench_trial_intensity="3.5",
            override_reason="desperate",
        ),
    )


def test_allergen_agents_need_declaration(cli: Cli) -> None:
    seed(cli)
    read(cli, "PR1", tannin_g_l="4.0")
    err = cli.fails(
        2,
        *treatment_argv(
            "PT1",
            agent="egg_white",
            purpose="tannin_softening",
            dose_g_per_hl="10",
        ),
    )
    assert "allergen" in err["message"]
    treatment = plan(
        cli,
        "PT1",
        "--allergen-declared",
        agent="egg_white",
        purpose="tannin_softening",
        dose_g_per_hl="10",
    )
    assert treatment["allergen_declared"] is True
    assert treatment["fining_residue_declaration_required"] is True
    assert "egg" in treatment["allergen_note"]
    err = cli.fails(
        2,
        *treatment_argv("PT2", agent="casein", dose_g_per_hl="20"),
    )
    assert "milk" in err["message"]
    treatment = plan(
        cli, "PT2", "--allergen-declared", agent="casein", dose_g_per_hl="20"
    )
    assert treatment["planned_product_g"] == "400"


def test_tannin_addition_white_needs_override(cli: Cli) -> None:
    seed(cli)
    add_lot(cli, "L26-CHA", style="white")
    read(cli, "PR1", lot="L26-CHA", a420="0.25", a520="0.05", a620="0.02")
    err = cli.fails(
        2,
        *treatment_argv(
            "PT1",
            lot="L26-CHA",
            agent="oenological_tannin",
            purpose="tannin_addition",
            dose_g_per_hl="10",
        ),
    )
    assert "override" in err["message"]
    plan(
        cli,
        "PT1",
        lot="L26-CHA",
        agent="oenological_tannin",
        purpose="tannin_addition",
        dose_g_per_hl="10",
        override_reason="skin-contact white, structure wanted",
    )
    # On the red it is ordinary work.
    read(cli, "PR2", tannin_g_l="1.2", on="2026-11-02")
    treatment = plan(
        cli,
        "PT2",
        agent="oenological_tannin",
        purpose="tannin_addition",
        dose_g_per_hl="10",
    )
    assert treatment["direction"] == "add"
    assert treatment["planned_product_g"] == "200"


def test_gelatin_on_red_needs_bench_or_override(cli: Cli) -> None:
    seed(cli)
    read(cli, "PR1", tannin_g_l="4.0")
    err = cli.fails(
        2,
        *treatment_argv(
            "PT1",
            agent="gelatin",
            purpose="tannin_softening",
            dose_g_per_hl="10",
        ),
    )
    assert "gelatin" in err["message"]
    treatment = plan(
        cli,
        "PT1",
        agent="gelatin",
        purpose="tannin_softening",
        dose_g_per_hl="10",
        bench_trial_on="2026-11-05",
        bench_trial_intensity="3.9",
    )
    assert treatment["bench_trial_required"] is True
    # On a white, small gelatin is unremarkable.
    add_lot(cli, "L26-CHA", style="white")
    read(cli, "PR2", lot="L26-CHA", a420="0.25", a520="0.05", a620="0.02")
    plan(
        cli,
        "PT2",
        lot="L26-CHA",
        agent="gelatin",
        purpose="clarification",
        dose_g_per_hl="5",
    )


def test_stripping_pale_or_adding_to_harsh_needs_override(cli: Cli) -> None:
    seed(cli)
    read(cli, "PR1", a420="0.6", a520="1.2", a620="0.2", tannin_g_l="1.0")
    err = cli.fails(2, *treatment_argv("PT1", purpose="colour_reduction"))
    assert "pale" in err["message"]
    plan(cli, "PT1", purpose="colour_reduction", override_reason="pink tinge")
    add_lot(cli, "L26-HARSH", style="red")
    read(cli, "PR2", lot="L26-HARSH", tannin_g_l="4.2")
    err = cli.fails(
        2,
        *treatment_argv(
            "PT2",
            lot="L26-HARSH",
            agent="oenological_tannin",
            purpose="tannin_addition",
            dose_g_per_hl="10",
        ),
    )
    assert "harsh" in err["message"]


def test_large_dose_needs_bench_trial(cli: Cli) -> None:
    seed(cli)
    read(cli, "PR1")
    err = cli.fails(2, *treatment_argv("PT1", dose_g_per_hl="50"))
    assert "bench trial" in err["message"]
    treatment = plan(
        cli,
        "PT1",
        dose_g_per_hl="50",
        bench_trial_on="2026-11-05",
        bench_trial_intensity="3.8",
    )
    assert treatment["large_dose"] is True
    assert treatment["bench_trial_colour_intensity"] == "3.8"
    assert treatment["planned_product_g"] == "1000"
    # Exactly half the cap is not large.
    treatment = plan(cli, "PT2", dose_g_per_hl="40")
    assert treatment["large_dose"] is False


def test_bench_trial_must_move_the_right_way(cli: Cli) -> None:
    seed(cli)
    read(cli, "PR1", tannin_g_l="1.2")
    err = cli.fails(
        2,
        *treatment_argv(
            "PT1",
            dose_g_per_hl="50",
            bench_trial_on="2026-11-05",
            bench_trial_intensity="4.3",
        ),
    )
    assert "did not fall" in err["message"]
    # Tannin addition judged on bench tannin.
    err = cli.fails(
        2,
        *treatment_argv(
            "PT1",
            agent="oenological_tannin",
            purpose="tannin_addition",
            dose_g_per_hl="30",
            bench_trial_on="2026-11-05",
            bench_trial_tannin_g_l="1.1",
        ),
    )
    assert "did not rise" in err["message"]
    plan(
        cli,
        "PT1",
        agent="oenological_tannin",
        purpose="tannin_addition",
        dose_g_per_hl="30",
        bench_trial_on="2026-11-05",
        bench_trial_tannin_g_l="1.8",
    )


def test_bench_trial_pairing_and_date(cli: Cli) -> None:
    seed(cli)
    read(cli, "PR1")
    cli.fails(
        2,
        *treatment_argv("PT1", dose_g_per_hl="50", bench_trial_on="2026-11-05"),
    )
    cli.fails(
        2,
        *treatment_argv("PT1", bench_trial_intensity="3.8"),
    )
    cli.fails(
        2,
        *treatment_argv(
            "PT1",
            dose_g_per_hl="50",
            bench_trial_on="2026-11-07",
            bench_trial_intensity="3.8",
        ),
    )


def test_large_dose_needs_baseline(cli: Cli) -> None:
    seed(cli)
    err = cli.fails(
        2,
        *treatment_argv(
            "PT1",
            dose_g_per_hl="50",
            bench_trial_on="2026-11-05",
            bench_trial_intensity="3.8",
        ),
    )
    assert "baseline" in err["message"]
    # A small dose without any reading is allowed, unverifiable.
    treatment = plan(cli, "PT1")
    assert treatment["baseline_code"] is None


def test_baseline_anchor_rules(cli: Cli) -> None:
    seed(cli)
    add_lot(cli, "L26-OTH", style="red")
    read(cli, "PR1")
    read(cli, "PR2", lot="L26-OTH")
    err = cli.fails(2, *treatment_argv("PT1", reading="PR2"))
    assert "belongs to lot" in err["message"]
    cli.ok("phenolics", "reading", "void", "PR1", "--reason", "bad")
    err = cli.fails(1, *treatment_argv("PT1", reading="PR1"))
    assert err["error"] == "illegal_transition"


def test_empty_lot_and_due_and_zero_dose(cli: Cli) -> None:
    seed(cli)
    add_lot(cli, "L26-EMPTY", volume="0", style="red")
    err = cli.fails(2, *treatment_argv("PT1", lot="L26-EMPTY"))
    assert "holds no wine" in err["message"]
    read(cli, "PR1")
    cli.fails(2, *treatment_argv("PT1", due="2026-11-01"))
    cli.fails(2, *treatment_argv("PT1", dose_g_per_hl="0"))


def test_approve_then_done_happy_path(cli: Cli) -> None:
    seed(cli)
    read(cli, "PR1", tannin_g_l="2.5")
    plan(cli, "PT1", budget="40")
    approved = cli.ok("phenolics", "treatment", "approve", "PT1", "--on", "2026-11-06")[
        "treatment"
    ]
    assert approved["status"] == "approved"
    assert approved["approved_by"] == "marwan"
    read(
        cli,
        "PR2",
        a420="1.0",
        a520="2.2",
        a620="0.4",
        tannin_g_l="2.3",
        on="2026-11-12",
    )
    result = cli.ok(
        "phenolics",
        "treatment",
        "done",
        "PT1",
        "--result-reading",
        "PR2",
        "--actual-cost",
        "38.50",
        "--on",
        "2026-11-12",
    )
    treatment = result["treatment"]
    assert treatment["status"] == "done"
    assert treatment["colour_intensity_delta"] == "-0.6"
    assert treatment["colour_intensity_delta_pct"] == -14.3
    assert treatment["tannin_delta_g_l"] == "-0.2"
    assert treatment["direction_met"] is True
    assert treatment["variance_flag"] is False
    assert treatment["actual_product_g"] == "400"
    assert treatment["variance"] == "-$1.50"
    assert result["state"] == "balanced"


def test_done_before_approve_and_approve_twice_refused(cli: Cli) -> None:
    seed(cli)
    read(cli, "PR1")
    plan(cli, "PT1")
    err = cli.fails(1, "phenolics", "treatment", "done", "PT1")
    assert "not approved" in err["message"]
    cli.ok("phenolics", "treatment", "approve", "PT1", "--on", "2026-11-06")
    err = cli.fails(1, "phenolics", "treatment", "approve", "PT1", "--on", "2026-11-07")
    assert err["error"] == "illegal_transition"
    plan(cli, "PT2")
    cli.fails(2, "phenolics", "treatment", "approve", "PT2", "--on", "2026-11-01")


def test_large_dose_needs_second_approver(cli: Cli) -> None:
    seed(cli)
    read(cli, "PR1")
    plan(
        cli,
        "PT1",
        dose_g_per_hl="50",
        bench_trial_on="2026-11-05",
        bench_trial_intensity="3.8",
    )
    err = cli.fails(1, "phenolics", "treatment", "approve", "PT1", "--on", "2026-11-06")
    assert "someone other" in err["message"]
    approved = cli.ok(
        "phenolics",
        "treatment",
        "approve",
        "PT1",
        "--on",
        "2026-11-06",
        actor="winemaker",
    )["treatment"]
    assert approved["approved_by"] == "winemaker"


def test_cancel_from_planned_and_approved(cli: Cli) -> None:
    seed(cli)
    read(cli, "PR1")
    plan(cli, "PT1")
    cancelled = cli.ok(
        "phenolics", "treatment", "cancel", "PT1", "--reason", "blend instead"
    )["treatment"]
    assert cancelled["status"] == "cancelled"
    plan(cli, "PT2")
    cli.ok("phenolics", "treatment", "approve", "PT2", "--on", "2026-11-06")
    cancelled = cli.ok(
        "phenolics", "treatment", "cancel", "PT2", "--reason", "tank moved"
    )["treatment"]
    assert cancelled["status"] == "cancelled"
    err = cli.fails(1, "phenolics", "treatment", "cancel", "PT2", "--reason", "again")
    assert err["error"] == "illegal_transition"


def test_result_reading_rules(cli: Cli) -> None:
    seed(cli)
    add_lot(cli, "L26-OTH", style="red")
    read(cli, "PR1", on="2026-11-01")
    read(cli, "PR0", a420="1.1", on="2026-10-20")
    read(cli, "PRX", lot="L26-OTH", on="2026-11-10")
    plan(cli, "PT1", reading="PR1")
    cli.ok("phenolics", "treatment", "approve", "PT1", "--on", "2026-11-06")
    for result in ("PR1", "PR0", "PRX"):
        cli.fails(
            2,
            "phenolics",
            "treatment",
            "done",
            "PT1",
            "--result-reading",
            result,
            "--on",
            "2026-11-12",
        )


def test_done_without_result_is_unverified(cli: Cli) -> None:
    seed(cli)
    read(cli, "PR1")
    plan(cli, "PT1")
    cli.ok("phenolics", "treatment", "approve", "PT1", "--on", "2026-11-06")
    result = cli.ok("phenolics", "treatment", "done", "PT1", "--on", "2026-11-08")
    assert result["state"] == "treated_unverified"
    assert result["treatment"]["colour_intensity_delta"] is None
    assert result["treatment"]["variance_flag"] is None
    settled = read(cli, "PR2", a420="1.0", a520="2.2", a620="0.4", on="2026-11-15")
    assert settled["state"] == "balanced"


def test_variance_flag_wrong_way_and_barely_moved(cli: Cli) -> None:
    seed(cli)
    read(cli, "PR1")
    plan(cli, "PT1")
    cli.ok("phenolics", "treatment", "approve", "PT1", "--on", "2026-11-06")
    read(cli, "PR2", a420="1.25", a520="2.5", a620="0.65", on="2026-11-12")
    treatment = cli.ok(
        "phenolics",
        "treatment",
        "done",
        "PT1",
        "--result-reading",
        "PR2",
        "--on",
        "2026-11-12",
    )["treatment"]
    assert treatment["direction_met"] is False
    assert treatment["variance_flag"] is True
    # Fell by a whisper (4.2 -> 4.15) is flagged too.
    plan(cli, "PT2", on="2026-11-13", reading="PR1")
    cli.ok("phenolics", "treatment", "approve", "PT2", "--on", "2026-11-13")
    read(cli, "PR3", a420="1.18", a520="2.38", a620="0.59", on="2026-11-18")
    treatment = cli.ok(
        "phenolics",
        "treatment",
        "done",
        "PT2",
        "--result-reading",
        "PR3",
        "--on",
        "2026-11-18",
    )["treatment"]
    assert treatment["direction_met"] is True
    assert treatment["variance_flag"] is True


def test_tannin_addition_verified_by_tannin_delta(cli: Cli) -> None:
    seed(cli)
    read(cli, "PR1", tannin_g_l="1.2")
    plan(
        cli,
        "PT1",
        agent="oenological_tannin",
        purpose="tannin_addition",
        dose_g_per_hl="15",
    )
    cli.ok("phenolics", "treatment", "approve", "PT1", "--on", "2026-11-06")
    read(cli, "PR2", tannin_g_l="1.7", on="2026-11-12")
    treatment = cli.ok(
        "phenolics",
        "treatment",
        "done",
        "PT1",
        "--result-reading",
        "PR2",
        "--on",
        "2026-11-12",
    )["treatment"]
    assert treatment["tannin_delta_g_l"] == "0.5"
    assert treatment["direction_met"] is True
    assert treatment["variance_flag"] is False


def test_actual_product_and_cost_defaults(cli: Cli) -> None:
    seed(cli)
    read(cli, "PR1")
    plan(cli, "PT1", budget="40")
    cli.ok("phenolics", "treatment", "approve", "PT1", "--on", "2026-11-06")
    treatment = cli.ok(
        "phenolics",
        "treatment",
        "done",
        "PT1",
        "--actual-product-g",
        "390",
        "--on",
        "2026-11-08",
    )["treatment"]
    assert treatment["actual_product_g"] == "390"
    assert treatment["actual_cost"] == "$40.00"
    assert treatment["variance"] == "$0.00"


def test_treatment_list_filters(cli: Cli) -> None:
    seed(cli)
    read(cli, "PR1", tannin_g_l="2.5")
    plan(cli, "PT1")
    plan(
        cli,
        "PT2",
        agent="isinglass",
        purpose="clarification",
        dose_g_per_hl="3",
    )
    isinglass = cli.ok("phenolics", "treatment", "list", "--agent", "isinglass")[
        "treatments"
    ]
    assert [item["code"] for item in isinglass] == ["PT2"]
    planned = cli.ok("phenolics", "treatment", "list", "--status", "planned")[
        "treatments"
    ]
    assert len(planned) == 2
    browning = cli.ok(
        "phenolics", "treatment", "list", "--purpose", "browning_removal"
    )["treatments"]
    assert [item["code"] for item in browning] == ["PT1"]
    by_lot = cli.ok("phenolics", "treatment", "list", "--lot", "L26-CAB")["treatments"]
    assert len(by_lot) == 2


def test_lot_view_aggregates(cli: Cli) -> None:
    seed(cli)
    read(cli, "PR1", tannin_g_l="2.5")
    plan(cli, "PT1", budget="40")
    cli.ok("phenolics", "treatment", "approve", "PT1", "--on", "2026-11-06")
    read(cli, "PR2", a420="1.0", a520="2.2", a620="0.4", on="2026-11-12")
    cli.ok(
        "phenolics",
        "treatment",
        "done",
        "PT1",
        "--result-reading",
        "PR2",
        "--actual-cost",
        "50",
        "--on",
        "2026-11-12",
    )
    plan(cli, "PT2", budget="10", on="2026-11-13")
    view = cli.ok("phenolics", "lot", "--lot", "L26-CAB")
    assert view["state"] == "balanced"
    assert view["trend_colour_intensity"] == "-0.6"
    assert view["trend_hue"] == "-0.045"
    assert view["readings_recorded"] == 2
    assert view["treatments_done"] == 1
    assert view["treatments_planned"] == 1
    assert view["variance_flagged"] == 0
    assert view["spend"] == "$50.00"
    assert view["planned_budget"] == "$10.00"
    assert view["browning"] is False


def test_unmeasured_lot_view(cli: Cli) -> None:
    seed(cli)
    view = cli.ok("phenolics", "lot", "--lot", "L26-CAB")
    assert view["state"] == "unmeasured"
    assert view["latest_reading"] is None
    assert view["tannin_verdict"] is None
    assert view["intensity_band"] == ["3", "7"]


def test_report_rollup(cli: Cli) -> None:
    seed(cli)
    read(cli, "PR1", a420="0.6", a520="1.2", a620="0.2", tannin_g_l="1.0")
    add_lot(cli, "L26-BROWN", style="red")
    read(
        cli,
        "PR2",
        lot="L26-BROWN",
        a420="1.8",
        a520="1.5",
        a620="0.4",
        anthocyanins_mg_l="100",
        tannin_g_l="4.0",
    )
    add_lot(cli, "L26-NEW", style="red")
    plan(cli, "PT1", budget="40", due="2026-11-10")
    plan(cli, "PT2", dose_g_per_hl="10", due="2026-11-20")
    report = cli.ok("phenolics", "report", "--as-of", "2026-11-15")
    assert report["lots_considered"] == 3
    assert report["lots_by_state"]["pale"] == 1
    assert report["lots_by_state"]["balanced"] == 1
    assert report["lots_by_state"]["unmeasured"] == 1
    assert [item["lot_code"] for item in report["pale_lots"]] == ["L26-CAB"]
    assert [item["lot_code"] for item in report["harsh_lots"]] == ["L26-BROWN"]
    assert [item["lot_code"] for item in report["browning_lots"]] == ["L26-BROWN"]
    assert [item["lot_code"] for item in report["oxidation_suspect_lots"]] == [
        "L26-BROWN"
    ]
    assert [item["lot_code"] for item in report["unmeasured_lots"]] == ["L26-NEW"]
    assert [item["code"] for item in report["overdue_treatments"]] == ["PT1"]
    assert [item["code"] for item in report["due_within_7_days"]] == ["PT2"]
    assert len(report["pending_treatments"]) == 2
    # Latest intensities 2.0 and 3.7 average 2.85.
    assert report["average_latest_colour_intensity"] == "2.85"
    assert report["readings_recorded"] == 2
    assert report["planned_budget"] == "$40.00"
    assert report["volume_l_by_state"]["pale"] == "2000"


def test_report_history_and_variance(cli: Cli) -> None:
    seed(cli)
    read(cli, "PR1")
    plan(cli, "PT1", budget="40")
    cli.ok("phenolics", "treatment", "approve", "PT1", "--on", "2026-11-06")
    read(cli, "PR2", a420="1.25", a520="2.5", a620="0.65", on="2026-11-12")
    cli.ok(
        "phenolics",
        "treatment",
        "done",
        "PT1",
        "--result-reading",
        "PR2",
        "--actual-cost",
        "45",
        "--on",
        "2026-11-12",
    )
    report = cli.ok("phenolics", "report", "--as-of", "2026-11-15")
    assert report["treatments_done"] == 1
    history = report["treatment_history"]
    assert history[0]["code"] == "PT1"
    assert history[0]["colour_intensity_delta"] == "0.2"
    assert [item["code"] for item in report["variance_flagged_treatments"]] == ["PT1"]
    assert report["spend"] == "$45.00"


def test_mutation_requires_actor(cli: Cli) -> None:
    seed(cli)
    err = cli.fails(2, *reading_argv("PR1"), actor=None)
    assert err["error"] == "validation_error"
    assert cli.ok("phenolics", "agents", actor=None)["agents"]


def test_audit_trail(cli: Cli) -> None:
    seed(cli)
    read(cli, "PR1")
    plan(cli, "PT1")
    cli.ok("phenolics", "treatment", "approve", "PT1", "--on", "2026-11-06")
    audit = cli.ok("audit", "--entity", "phenolics_treatments")["audit"]
    actions = [entry["action"] for entry in audit]
    assert actions == [
        "phenolics.treatment.approve",
        "phenolics.treatment.plan",
    ]
