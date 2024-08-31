"""Sulfur dioxide: molecular verdicts, dose math, gates, state."""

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
        "method": "aeration_oxidation",
        "free_mg_l": "30",
        "total_mg_l": "90",
        "ph": "3.40",
        "on": "2023-11-01",
    }
    merged.update(flags)
    return argv(["sulfur", "reading", "add", code], merged)


def read(
    cli: Cli,
    code: str,
    free: str,
    total: str = "90",
    ph: str = "3.40",
    lot: str = "L26-CHA",
    on: str = "2023-11-01",
    context: str = "tank",
    method: str = "aeration_oxidation",
) -> dict[str, Any]:
    return cli.ok(
        *reading_argv(
            code,
            lot=lot,
            free_mg_l=free,
            total_mg_l=total,
            ph=ph,
            on=on,
            context=context,
            method=method,
        )
    )


def addition_argv(code: str, **flags: str | None) -> list[str]:
    merged: dict[str, str | None] = {
        "lot": "L26-CHA",
        "form": "potassium_metabisulfite",
        "target_increase_mg_l": "10",
        "on": "2023-11-06",
    }
    merged.update(flags)
    return argv(["sulfur", "addition", "plan", code], merged)


def test_molecular_verdict_bands(cli: Cli) -> None:
    seed(cli)
    # At pH 3.31 the molecular fraction is free / 32.62, so the
    # band edges land at free 11.4/11.5 (0.35), 16.3 (0.50) and
    # 26.1/26.2 (0.80): boundaries belong to the safer band,
    # except the excessive line, which 0.80 itself still holds.
    cases = [
        ("SR1", "11.4", "0.349", "unprotected", "2023-11-01"),
        ("SR2", "11.5", "0.353", "marginal", "2023-11-02"),
        ("SR3", "16.3", "0.5", "protected", "2023-11-03"),
        ("SR4", "26.1", "0.8", "protected", "2023-11-04"),
        ("SR5", "26.2", "0.803", "excessive", "2023-11-05"),
    ]
    for code, free, molecular, verdict, on in cases:
        result = read(cli, code, free, ph="3.31", on=on)
        assert result["reading"]["molecular_mg_l"] == molecular
        assert result["reading"]["verdict"] == verdict
        assert result["state"] == verdict
    listed = cli.ok("sulfur", "reading", "list", "--lot", "L26-CHA")["readings"]
    assert [r["code"] for r in listed] == [c[0] for c in reversed(cases)]
    protected = cli.ok("sulfur", "reading", "list", "--verdict", "protected")[
        "readings"
    ]
    assert [r["code"] for r in protected] == ["SR4", "SR3"]


def test_molecular_depends_on_ph(cli: Cli) -> None:
    seed(cli)
    # The same 30 mg/L free protects at pH 3.40 and fails at 3.80:
    # free SO2 alone is not the verdict.
    low = read(cli, "SR1", "30", ph="3.40")["reading"]
    assert low["molecular_mg_l"] == "0.752"
    assert low["verdict"] == "protected"
    assert low["bound_mg_l"] == "60"
    assert low["free_percent_of_total"] == 33.3
    assert low["free_for_protected_mg_l"] == "20"
    assert low["additional_free_needed_mg_l"] == "0"
    assert low["total_ceiling_mg_l"] == "250"
    assert low["headroom_to_ceiling_mg_l"] == "160"
    assert low["over_ceiling"] is False
    high = read(cli, "SR2", "30", ph="3.80", on="2023-11-02")["reading"]
    assert high["molecular_mg_l"] == "0.304"
    assert high["verdict"] == "unprotected"
    # Reaching 0.5 molecular at pH 3.80 needs 49.4 free: 19.4 more.
    assert high["free_for_protected_mg_l"] == "49.4"
    assert high["additional_free_needed_mg_l"] == "19.4"
    by_method = cli.ok("sulfur", "reading", "list", "--method", "aeration_oxidation")[
        "readings"
    ]
    assert len(by_method) == 2


def test_reading_validation(cli: Cli) -> None:
    seed(cli)
    # Total below free is a bench error, not a wine.
    err = cli.fails(2, *reading_argv("SX1", free_mg_l="95"))
    assert "cannot exceed the whole" in err["message"]
    cli.fails(2, *reading_argv("SX2", free_mg_l="-5"))
    cli.fails(2, *reading_argv("SX3", free_mg_l="301", total_mg_l="400"))
    cli.fails(2, *reading_argv("SX4", total_mg_l="501"))
    cli.fails(2, *reading_argv("SX5", ph="2.49"))
    cli.fails(2, *reading_argv("SX6", ph="4.51"))
    err = cli.fails(2, *reading_argv("SX7", lot="NOPE"))
    assert "no wine lot" in err["message"]
    read(cli, "SR1", "30")
    err = cli.fails(1, *reading_argv("sr1", free_mg_l="35"))
    assert "already exists" in err["message"]
    # The same numbers in the same context on the same day are a
    # duplicate record, not a second measurement.
    err = cli.fails(2, *reading_argv("SR2"))
    assert "already records" in err["message"]
    # A different context that day is a genuinely different sample.
    read(cli, "SR2", "30", context="barrel", method="ripper")
    # Bottled wine belongs to bottling QC, not here.
    add_lot(cli, "L26-BOT", status="bottled")
    err = cli.fails(1, *reading_argv("SX8", lot="L26-BOT"))
    assert "bottled" in err["message"]


def test_void_reading_rederives_state(cli: Cli) -> None:
    seed(cli)
    read(cli, "SR1", "30", ph="3.40", on="2023-11-01")
    read(cli, "SR2", "10", total="70", ph="3.80", on="2023-11-02")
    lot = cli.ok("sulfur", "lot", "--lot", "L26-CHA")
    assert lot["state"] == "unprotected"
    assert lot["trend_free_mg_l"] == "-20"
    assert lot["trend_molecular_mg_l"] == "-0.651"
    result = cli.ok("sulfur", "reading", "void", "SR2", "--reason", "pH probe drifted")
    assert result["reading"]["status"] == "void"
    assert result["state"] == "protected"
    err = cli.fails(1, "sulfur", "reading", "void", "SR2", "--reason", "again")
    assert "already void" in err["message"]
    with pytest.raises(SystemExit):  # --reason is required
        cli.run("sulfur", "reading", "void", "SR1")
    listed = cli.ok("sulfur", "reading", "list", "--lot", "L26-CHA")["readings"]
    assert [r["code"] for r in listed] == ["SR1"]
    with_void = cli.ok(
        "sulfur", "reading", "list", "--lot", "L26-CHA", "--include-void"
    )["readings"]
    assert len(with_void) == 2


def test_dose_math_by_form(cli: Cli) -> None:
    seed(cli)
    read(cli, "SR1", "20", total="80", ph="3.50")
    # +10 mg/L on 2000 L is 20 g of SO2. KMBS at 57.6% needs
    # 34.73 g (rounded up to the centigram, delivering 20.004 g).
    kmbs = cli.ok(*addition_argv("SA1"))["addition"]
    assert kmbs["planned_product"] == "34.73"
    assert kmbs["product_unit"] == "g"
    assert kmbs["planned_so2_g"] == "20.004"
    assert kmbs["expected_increase_mg_l"] == "10"
    assert kmbs["baseline_code"] == "SR1"
    assert kmbs["baseline_free_mg_l"] == "20"
    assert kmbs["projected_total_mg_l"] == "90"
    assert kmbs["over_ceiling"] is False
    assert kmbs["tablets"] is None
    # Gas is pure SO2: the product mass is the SO2 mass.
    gas = cli.ok(*addition_argv("SA2", form="sulfur_dioxide_gas"))["addition"]
    assert gas["planned_product"] == "20"
    assert gas["planned_so2_g"] == "20"
    # Liquid at 10% w/v is dosed by volume: 200 ml for 20 g.
    liquid = cli.ok(*addition_argv("SA3", form="liquid_solution"))["addition"]
    assert liquid["planned_product"] == "200"
    assert liquid["product_unit"] == "ml"
    assert liquid["planned_so2_g"] == "20"
    # Tablets are whole 2 g units, rounded up: 18 tablets, 36 g,
    # honestly delivering 20.736 g rather than the 20 g aimed at.
    tablet = cli.ok(*addition_argv("SA4", form="effervescent_tablet"))["addition"]
    assert tablet["planned_product"] == "36"
    assert tablet["tablets"] == 18
    assert tablet["planned_so2_g"] == "20.736"
    assert tablet["expected_increase_mg_l"] == "10.4"
    by_form = cli.ok("sulfur", "addition", "list", "--form", "liquid_solution")
    assert [a["code"] for a in by_form["additions"]] == ["SA3"]


def test_target_free_planning(cli: Cli) -> None:
    seed(cli)
    read(cli, "SR1", "20", total="80", ph="3.50")
    # Target free 35 from a 20 baseline is a +15 increase:
    # 30 g SO2 on 2000 L, 52.09 g of KMBS.
    result = cli.ok(
        *addition_argv("SA1", target_increase_mg_l=None, target_free_mg_l="35")
    )
    addition = result["addition"]
    assert addition["target_free_mg_l"] == "35"
    assert addition["target_increase_mg_l"] == "15"
    assert addition["planned_product"] == "52.09"
    # Exactly one target must be stated.
    err = cli.fails(2, *addition_argv("SA2", target_free_mg_l="35"))
    assert "exactly one" in err["message"]
    err = cli.fails(2, *addition_argv("SA2", target_increase_mg_l=None))
    assert "exactly one" in err["message"]
    # A target at or below the baseline is no increase at all.
    err = cli.fails(
        2,
        *addition_argv("SA2", target_increase_mg_l=None, target_free_mg_l="20"),
    )
    assert "no increase" in err["message"]
    # A target free with no baseline reading cannot be sized.
    add_lot(cli, "L26-NEW")
    err = cli.fails(
        2,
        *addition_argv(
            "SA3",
            lot="L26-NEW",
            target_increase_mg_l=None,
            target_free_mg_l="35",
        ),
    )
    assert "baseline reading" in err["message"]
    # But a plain increase on an unmeasured lot plans fine, with
    # no baseline and therefore no ceiling projection.
    result = cli.ok(*addition_argv("SA3", lot="L26-NEW"))
    assert result["addition"]["baseline_code"] is None
    assert result["addition"]["projected_total_mg_l"] is None
    assert result["addition"]["over_ceiling"] is None
    # The per-addition cap and zero both bite.
    cli.fails(2, *addition_argv("SA4", target_increase_mg_l="101"))
    err = cli.fails(2, *addition_argv("SA4", target_increase_mg_l="0"))
    assert "above zero" in err["message"]
    # An empty lot has nothing to dose.
    add_lot(cli, "L26-EMPTY", volume="0")
    err = cli.fails(2, *addition_argv("SA5", lot="L26-EMPTY"))
    assert "nothing to dose" in err["message"]


def test_addition_gates(cli: Cli) -> None:
    seed(cli)
    # Excessive latest reading: more sulfur needs an override.
    read(cli, "SR1", "60", total="140", ph="3.20")
    err = cli.fails(2, *addition_argv("SA1"))
    assert "already excessive" in err["message"]
    result = cli.ok(*addition_argv("SA1", override_reason="racking loss expected"))
    assert result["addition"]["override_reason"] == "racking loss expected"
    # Ceiling by style: a red at total 190 plus 15 projects to
    # 205, past the 200 red ceiling, even though it is
    # unprotected and genuinely needs the sulfur.
    add_lot(cli, "L26-RED", style="red", volume="3000")
    read(cli, "SR2", "20", total="190", ph="3.60", lot="L26-RED")
    err = cli.fails(
        2,
        *addition_argv("SA2", lot="L26-RED", target_increase_mg_l="15"),
    )
    assert "past the 200 mg/L ceiling" in err["message"]
    result = cli.ok(
        *addition_argv(
            "SA2",
            lot="L26-RED",
            target_increase_mg_l="15",
            override_reason="export spec demands it",
        )
    )
    assert result["addition"]["projected_total_mg_l"] == "205"
    assert result["addition"]["over_ceiling"] is True
    # The same projection on a white lot sits under its 250
    # ceiling and plans without an override.
    add_lot(cli, "L26-WHT", style="white", volume="1000")
    read(cli, "SR3", "20", total="190", ph="3.60", lot="L26-WHT")
    result = cli.ok(*addition_argv("SA3", lot="L26-WHT", target_increase_mg_l="15"))
    assert result["addition"]["total_ceiling_mg_l"] == "250"
    assert result["addition"]["over_ceiling"] is False
    # Baseline readings must belong to the lot and still stand.
    err = cli.fails(2, *addition_argv("SA4", reading="SR2"))
    assert "belongs to lot" in err["message"]
    cli.ok("sulfur", "reading", "void", "SR3", "--reason", "wrong tank")
    err = cli.fails(1, *addition_argv("SA4", lot="L26-WHT", reading="SR3"))
    assert "void" in err["message"]
    # Due before planned is refused.
    cli.fails(
        2,
        *addition_argv("SA5", due="2023-11-01", override_reason="past the gate"),
    )


def test_addition_completion_and_binding(cli: Cli) -> None:
    seed(cli)
    read(cli, "SR1", "20", total="80", ph="3.50")
    cli.ok(
        *addition_argv(
            "SA1",
            target_increase_mg_l=None,
            target_free_mg_l="40",
            budget="45",
        )
    )
    # Completion cannot predate planning.
    cli.fails(2, "sulfur", "addition", "done", "SA1", "--on", "2023-11-05")
    # A result reading from before the plan cannot verify it,
    # and neither can the baseline itself.
    err = cli.fails(
        2,
        "sulfur",
        "addition",
        "done",
        "SA1",
        "--result-reading",
        "SR1",
        "--on",
        "2023-11-08",
    )
    assert "cannot verify" in err["message"] or "baseline" in err["message"]
    # Dosed for +20, free rose only 20 -> 32: 40% bound.
    read(cli, "SR2", "32", total="100", ph="3.50", on="2023-11-10")
    result = cli.ok(
        "sulfur",
        "addition",
        "done",
        "SA1",
        "--result-reading",
        "SR2",
        "--on",
        "2023-11-08",
        "--actual-cost",
        "50",
    )
    addition = result["addition"]
    assert addition["status"] == "done"
    assert addition["actual_free_increase_mg_l"] == "12"
    assert addition["binding_loss_pct"] == 40.0
    assert addition["high_binding_loss"] is False
    assert addition["target_met"] is False  # 32 free, target was 40
    assert addition["result_verdict"] == "protected"
    assert addition["variance"] == "$5.00"
    assert addition["cost_per_litre"] == "$0.02"
    # The verifying reading is the latest, so state is its verdict.
    assert result["state"] == "protected"
    err = cli.fails(1, "sulfur", "addition", "done", "SA1", "--on", "2023-11-11")
    assert "not planned" in err["message"]
    err = cli.fails(1, "sulfur", "addition", "cancel", "SA1", "--reason", "too late")
    assert "not planned" in err["message"]


def test_treated_unverified_and_cancel(cli: Cli) -> None:
    seed(cli)
    read(cli, "SR1", "15", total="70", ph="3.60")
    cli.ok(*addition_argv("SA1", target_increase_mg_l="20"))
    result = cli.ok("sulfur", "addition", "done", "SA1", "--on", "2023-11-07")
    # Dosed but unproven: no reading since the addition.
    assert result["state"] == "treated_unverified"
    assert result["addition"]["target_met"] is None
    assert result["addition"]["binding_loss_pct"] is None
    # Actual product defaults to the planned dose.
    assert (
        result["addition"]["actual_product"] == (result["addition"]["planned_product"])
    )
    lot = cli.ok("sulfur", "lot", "--lot", "L26-CHA")
    assert lot["state"] == "treated_unverified"
    assert lot["additions_done"] == 1
    assert lot["so2_added_g"] == "40.003"
    # A later reading re-derives the state from its own verdict.
    read(cli, "SR2", "30", total="110", ph="3.60", on="2023-11-12")
    lot = cli.ok("sulfur", "lot", "--lot", "L26-CHA")
    assert lot["state"] == "marginal"
    assert lot["trend_free_mg_l"] == "15"
    # Cancelling a planned addition needs a reason and sticks.
    cli.ok(*addition_argv("SA2", on="2023-11-13"))
    result = cli.ok(
        "sulfur", "addition", "cancel", "SA2", "--reason", "lot blended away"
    )
    assert result["addition"]["status"] == "cancelled"
    listed = cli.ok("sulfur", "addition", "list", "--status", "cancelled")
    assert [a["code"] for a in listed["additions"]] == ["SA2"]


def test_actual_product_rules(cli: Cli) -> None:
    seed(cli)
    read(cli, "SR1", "20", total="80", ph="3.50")
    cli.ok(*addition_argv("SA1", form="effervescent_tablet"))
    # Half a tablet is not a dose.
    err = cli.fails(
        2,
        "sulfur",
        "addition",
        "done",
        "SA1",
        "--actual-product",
        "35",
        "--on",
        "2023-11-07",
    )
    assert "whole 2 g tablets" in err["message"]
    result = cli.ok(
        "sulfur",
        "addition",
        "done",
        "SA1",
        "--actual-product",
        "40",
        "--on",
        "2023-11-07",
    )
    assert result["addition"]["actual_product"] == "40"
    assert result["addition"]["actual_so2_g"] == "23.04"
    # A short pour of liquid is recorded as poured, in ml.
    cli.ok(*addition_argv("SA2", form="liquid_solution", on="2023-11-08"))
    result = cli.ok(
        "sulfur",
        "addition",
        "done",
        "SA2",
        "--actual-product",
        "150",
        "--on",
        "2023-11-09",
    )
    assert result["addition"]["product_unit"] == "ml"
    assert result["addition"]["actual_so2_g"] == "15"


def test_lot_view_and_report(cli: Cli) -> None:
    seed(cli)
    add_lot(cli, "L26-RED", style="red", volume="3000")
    add_lot(cli, "L26-UNM", volume="500")
    read(cli, "SR1", "20", total="80", ph="3.50", on="2023-11-01")
    read(cli, "SR2", "35", total="95", ph="3.50", on="2023-11-04")
    read(cli, "SR3", "10", total="210", ph="3.80", lot="L26-RED", on="2023-11-02")
    cli.ok(
        *addition_argv(
            "SA1",
            lot="L26-RED",
            target_increase_mg_l="10",
            budget="60",
            on="2023-11-03",
            due="2023-11-05",
            override_reason="unprotected and over ceiling already",
        )
    )
    lot = cli.ok("sulfur", "lot", "--lot", "L26-CHA")
    assert lot["state"] == "protected"
    assert lot["readings_recorded"] == 2
    assert lot["total_ceiling_mg_l"] == "250"
    assert lot["trend_free_mg_l"] == "15"
    report = cli.ok("sulfur", "report", "--as-of", "2023-11-10")
    assert report["lots_considered"] == 3
    assert report["lots_by_state"]["protected"] == 1
    assert report["lots_by_state"]["unprotected"] == 1
    assert report["lots_by_state"]["unmeasured"] == 1
    assert report["volume_l_by_state"]["unprotected"] == "3000"
    assert [x["lot_code"] for x in report["unprotected_lots"]] == ["L26-RED"]
    assert [x["lot_code"] for x in report["unmeasured_lots"]] == ["L26-UNM"]
    # The red lot's total 210 already sits past its 200 ceiling.
    assert [x["lot_code"] for x in report["over_ceiling_lots"]] == ["L26-RED"]
    assert [a["code"] for a in report["overdue_additions"]] == ["SA1"]
    assert report["readings_recorded"] == 3
    # Latest frees are 35 and 10; latest moleculars 0.700 and 0.101.
    assert report["average_latest_free_mg_l"] == "22.5"
    assert report["average_latest_molecular_mg_l"] == "0.4"
    assert report["additions_done"] == 0
    assert report["so2_added_g"] == "0"
    assert report["average_binding_loss_pct"] is None
    assert report["planned_budget"] == "$60.00"
    assert report["spend"] == "$0.00"


def test_actor_required_and_audit(cli: Cli) -> None:
    seed(cli)
    code, out, _ = cli.run("--json", *reading_argv("SR1"), actor=None)
    assert code == 2
    read(cli, "SR1", "15", total="70", ph="3.60")
    cli.ok(*addition_argv("SA1"))
    audit = cli.ok("audit", "--entity", "sulfur_additions")["audit"]
    assert audit[0]["action"] == "sulfur.addition.plan"
    assert audit[0]["actor"] == "marwan"
    assert audit[0]["details"]["planned_product"] == "34.73"
    readings = cli.ok("audit", "--entity", "sulfur_readings")["audit"]
    assert readings[0]["action"] == "sulfur.reading.add"
    assert readings[0]["details"]["verdict"] == "unprotected"
