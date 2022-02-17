"""Fermentation monitoring: lab, additions, MLF, SO2 maths."""

from __future__ import annotations

from helpers import Cli
from test_cellar import accepted_pick, seed_cellar


def fermenting_lot(cli: Cli) -> None:
    seed_cellar(cli)
    pick_id = accepted_pick(cli)
    cli.ok(
        "crush",
        "add",
        "--lot",
        "L26-CAB",
        "--pick",
        str(pick_id),
        "--kg",
        "4000",
        "--juice-l",
        "2800",
        "--on",
        "2026-09-20",
    )
    cli.ok("lot", "status", "L26-CAB", "fermenting")


def reading(cli: Cli, on: str, brix: str, **extra: str) -> dict:
    argv = ["lab", "add", "--lot", "L26-CAB", "--on", on, "--brix", brix]
    for key, value in extra.items():
        argv += [f"--{key.replace('_', '-')}", value]
    return cli.ok(*argv)


def test_lab_reading_validation_and_warnings(cli: Cli) -> None:
    fermenting_lot(cli)
    result = reading(
        cli,
        "2026-09-21",
        "24.5",
        ph="3.55",
        ta="6.2",
        va="0.85",
        free_so2="40",
        total_so2="35",
    )
    assert result["reading"]["brix"] == "24.5"
    assert result["reading"]["va_g_l"] == "0.85"
    assert any("volatile acidity" in w for w in result["warnings"])
    assert any("free SO2 exceeds" in w for w in result["warnings"])
    # No measurement at all is unusable input.
    err = cli.fails(2, "lab", "add", "--lot", "L26-CAB", "--on", "2026-09-22")
    assert err["error"] == "validation_error"
    # Before the lot started.
    err = cli.fails(
        2,
        "lab",
        "add",
        "--lot",
        "L26-CAB",
        "--on",
        "2026-09-01",
        "--brix",
        "24",
    )
    assert err["error"] == "validation_error"
    rows = cli.ok("lab", "list", "--lot", "L26-CAB")["readings"]
    assert len(rows) == 1
    latest = cli.ok("lab", "latest", "--lot", "L26-CAB")["latest"]
    assert latest[0]["reading"]["taken_on"] == "2026-09-21"


def test_active_then_dry_ferment(cli: Cli) -> None:
    fermenting_lot(cli)
    reading(cli, "2026-09-21", "24.5", ph="3.55", temp_c="24")
    reading(cli, "2026-09-25", "14.0")
    report = cli.ok("ferment", "--lot", "L26-CAB")["ferments"][0]
    assert report["assessment"] == "active"
    assert report["brix_drop"] == "10.5"
    assert report["estimated_alcohol_pct"] == 5.78
    assert report["brix_drop_per_day"] == 2.625
    reading(
        cli,
        "2026-10-02",
        "0.2",
        ph="3.65",
        free_so2="30",
        total_so2="80",
        alcohol="13.5",
    )
    report = cli.ok("ferment", "--lot", "L26-CAB")["ferments"][0]
    assert report["assessment"] == "dry"
    # 30 mg/L free at pH 3.65 -> molecular ~0.43 mg/L: below target.
    assert report["molecular_so2_mg_l"] == 0.427
    assert "below" in report["so2_protection"]


def test_stuck_ferment_detection(cli: Cli) -> None:
    fermenting_lot(cli)
    reading(cli, "2026-09-21", "24.5")
    reading(cli, "2026-09-28", "8.0")
    reading(cli, "2026-10-02", "7.9")
    report = cli.ok("ferment", "--lot", "L26-CAB")["ferments"][0]
    assert report["assessment"].startswith("stuck")


def test_so2_dose_calculator(cli: Cli) -> None:
    fermenting_lot(cli)
    reading(cli, "2026-10-02", "0.2", ph="3.4", free_so2="10")
    dose = cli.ok("lab", "so2", "--lot", "L26-CAB", "--target-free", "35")
    assert dose["current_free_so2_mg_l"] == 10
    assert dose["deficit_mg_l"] == 25
    # 25 mg/L * 2800 L = 70 g SO2; / 0.57 = 122.81 g KMS.
    assert dose["kms_to_add_g"] == 122.81
    assert dose["molecular_at_target_mg_l"] == 0.877
    # Already at target: nothing to add.
    dose = cli.ok("lab", "so2", "--lot", "L26-CAB", "--target-free", "5")
    assert dose["kms_to_add_g"] == 0


def test_additions_amount_and_dose_rate(cli: Cli) -> None:
    fermenting_lot(cli)
    yeast = cli.ok(
        "addition",
        "add",
        "--lot",
        "L26-CAB",
        "--kind",
        "yeast",
        "--product",
        "EC-1118",
        "--dose-g-per-hl",
        "25",
        "--on",
        "2026-09-21",
    )["addition"]
    # 25 g/hL over 28 hL = 700 g.
    assert yeast["amount_g"] == "700"
    assert yeast["dose_note"] == "25 g/hL"
    nutrient = cli.ok(
        "addition",
        "add",
        "--lot",
        "L26-CAB",
        "--kind",
        "nutrient",
        "--product",
        "DAP",
        "--amount-g",
        "560.5",
    )["addition"]
    assert nutrient["amount_g"] == "560.5"
    err = cli.fails(
        2,
        "addition",
        "add",
        "--lot",
        "L26-CAB",
        "--kind",
        "acid",
        "--product",
        "tartaric",
    )
    assert err["error"] == "validation_error"
    err = cli.fails(
        2,
        "addition",
        "add",
        "--lot",
        "L26-CAB",
        "--kind",
        "acid",
        "--product",
        "tartaric",
        "--amount-g",
        "10",
        "--dose-g-per-hl",
        "5",
    )
    assert err["error"] == "validation_error"
    listing = cli.ok("addition", "list", "--lot", "L26-CAB")
    assert listing["totals_g_by_kind"] == {"nutrient": "560.5", "yeast": "700"}


def test_malolactic_lifecycle(cli: Cli) -> None:
    fermenting_lot(cli)
    assert (
        cli.fails(1, "mlf", "set", "--lot", "L26-CAB", "complete")["error"]
        == "illegal_transition"
    )
    started = cli.ok(
        "mlf",
        "set",
        "--lot",
        "L26-CAB",
        "in_progress",
        "--strain",
        "VP41",
        "--on",
        "2026-10-05",
    )["malolactic"]
    assert started["status"] == "in_progress"
    assert started["strain"] == "VP41"
    cli.ok("mlf", "set", "--lot", "L26-CAB", "blocked", "--notes", "cold cellar")
    cli.ok("mlf", "set", "--lot", "L26-CAB", "in_progress")
    done = cli.ok("mlf", "set", "--lot", "L26-CAB", "complete", "--on", "2026-11-20")[
        "malolactic"
    ]
    assert done["completed_on"] == "2026-11-20"
    assert done["started_on"] == "2026-10-05"
    report = cli.ok("ferment", "--lot", "L26-CAB")["ferments"][0]
    assert report["malolactic"]["status"] == "complete"
    assert report["assessment"] == "no Brix readings yet"
