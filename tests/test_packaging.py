"""Packaging EPR: spec bills, modulated fees, declarations, lightweighting."""

from __future__ import annotations

from typing import Any

import pytest
from helpers import Cli

from caskly.packaging import modulated_fee_cents


@pytest.fixture()
def cli(tmp_path: Any, capsys: pytest.CaptureFixture[str]) -> Cli:
    c = Cli(tmp_path / "caskly.db", capsys)
    c.ok("init")
    return c


def spec(cli: Cli, code: str, bottle_g: str, recycled: str) -> None:
    cli.ok("packaging", "spec-add", code, "--format-ml", "750")
    cli.ok(
        "packaging",
        "component",
        code,
        "--component",
        "bottle",
        "--material",
        "glass",
        "--weight-g",
        bottle_g,
        "--recycled-pct",
        recycled,
        "--recyclable",
    )
    cli.ok(
        "packaging",
        "component",
        code,
        "--component",
        "closure",
        "--material",
        "aluminium",
        "--weight-g",
        "5",
        "--recycled-pct",
        "60",
        "--recyclable",
    )
    cli.ok(
        "packaging",
        "component",
        code,
        "--component",
        "case",
        "--material",
        "cardboard",
        "--weight-g",
        "75",
        "--recycled-pct",
        "80",
        "--recyclable",
    )
    cli.ok("packaging", "spec-status", code, "--to", "active")


def rates(cli: Cli) -> None:
    for material, fee in (
        ("glass", "0.20"),
        ("aluminium", "1.50"),
        ("cardboard", "0.30"),
    ):
        cli.ok(
            "packaging",
            "rate",
            "--market",
            "EU",
            "--year",
            "2026",
            "--material",
            material,
            "--fee-per-kg",
            fee,
        )


def test_modulated_fee_arithmetic() -> None:
    # 100 kg glass at 20c/kg: base $20.00.
    assert modulated_fee_cents(100_000_000, 20, 300, bonus_pct=10, malus_pct=20) == 2000
    # 60% recycled earns the 10% bonus.
    assert modulated_fee_cents(100_000_000, 20, 600, bonus_pct=10, malus_pct=20) == 1800
    # 10% recycled pays the 20% malus.
    assert modulated_fee_cents(100_000_000, 20, 100, bonus_pct=10, malus_pct=20) == 2400


def test_spec_lifecycle_and_declaration(cli: Cli) -> None:
    cli.ok("packaging", "spec-add", "STD750", "--format-ml", "750")
    # No bottle yet: cannot activate.
    cli.fails(2, "packaging", "spec-status", "STD750", "--to", "active")
    cli.ok(
        "packaging",
        "component",
        "STD750",
        "--component",
        "bottle",
        "--material",
        "glass",
        "--weight-g",
        "550",
        "--recycled-pct",
        "60",
        "--recyclable",
    )
    cli.ok(
        "packaging",
        "component",
        "STD750",
        "--component",
        "case",
        "--material",
        "cardboard",
        "--weight-g",
        "75",
        "--recycled-pct",
        "80",
        "--recyclable",
    )
    out = cli.ok("packaging", "spec-status", "STD750", "--to", "active")
    assert out["spec"]["grams_per_unit"] == "625"
    # Components freeze once active.
    cli.fails(
        1,
        "packaging",
        "component",
        "STD750",
        "--component",
        "label",
        "--material",
        "paper",
        "--weight-g",
        "2",
    )
    # Declaring before rates exist names the missing rate.
    cli.fails(
        2,
        "packaging",
        "declare",
        "EU26Q1",
        "--spec",
        "STD750",
        "--market",
        "EU",
        "--period-start",
        "2026-01-01",
        "--period-end",
        "2026-03-31",
        "--units",
        "10000",
    )
    rates(cli)
    out = cli.ok(
        "packaging",
        "declare",
        "EU26Q1",
        "--spec",
        "STD750",
        "--market",
        "EU",
        "--period-start",
        "2026-01-01",
        "--period-end",
        "2026-03-31",
        "--units",
        "10000",
    )
    declaration = out["declaration"]
    # Glass: 5500 kg * $0.20, 60% recycled -> 10% bonus = $990.
    # Cardboard: 750 kg * $0.30, 80% recycled -> bonus = $202.50.
    assert declaration["fee"] == "$1,192.50"
    lines = {line["material"]: line for line in declaration["lines"]}
    assert lines["glass"]["weight_kg"] == "5500"
    assert lines["glass"]["fee"] == "$990.00"
    # Overlapping declaration for same spec/market is refused.
    cli.fails(
        2,
        "packaging",
        "declare",
        "EU26Q1B",
        "--spec",
        "STD750",
        "--market",
        "EU",
        "--period-start",
        "2026-03-01",
        "--period-end",
        "2026-06-30",
        "--units",
        "100",
    )
    # Cross-year periods split at the boundary.
    cli.fails(
        2,
        "packaging",
        "declare",
        "EU26X",
        "--spec",
        "STD750",
        "--market",
        "EU",
        "--period-start",
        "2026-12-01",
        "--period-end",
        "2027-01-31",
        "--units",
        "100",
    )
    # draft -> submitted -> paid, no skipping.
    cli.fails(1, "packaging", "declaration-status", "EU26Q1", "--to", "paid")
    cli.ok("packaging", "declaration-status", "EU26Q1", "--to", "submitted")
    out = cli.ok("packaging", "declaration-status", "EU26Q1", "--to", "paid")
    assert out["declaration"]["status"] == "paid"


def test_lightweighting_compare_and_report(cli: Cli) -> None:
    spec(cli, "HEAVY", "550", "20")
    spec(cli, "LIGHT", "420", "65")
    rates(cli)
    out = cli.ok(
        "packaging",
        "compare",
        "HEAVY",
        "LIGHT",
        "--market",
        "EU",
        "--year",
        "2026",
        "--units",
        "100000",
    )
    assert out["a"]["grams_per_unit"] == "630"
    assert out["b"]["grams_per_unit"] == "500"
    # Heavy glass pays malus (20% recycled); light earns bonus.
    assert out["saving_pct"] > 30
    # Duplicate rate is filed data, not an edit.
    cli.fails(
        1,
        "packaging",
        "rate",
        "--market",
        "EU",
        "--year",
        "2026",
        "--material",
        "glass",
        "--fee-per-kg",
        "0.25",
    )
    cli.ok(
        "packaging",
        "declare",
        "EU26",
        "--spec",
        "LIGHT",
        "--market",
        "EU",
        "--period-start",
        "2026-01-01",
        "--period-end",
        "2026-12-31",
        "--units",
        "100000",
    )
    report = cli.ok("packaging", "report", "--market", "UK", "--year", "2026")
    assert report["units_declared"] == 100000
    assert report["grams_per_unit_declared"] == "500"
    assert report["by_market"]["EU"]["materials"]["glass"]["weight_kg"] == "42000"
    # UK has no rates: active specs flag every material.
    assert "LIGHT:glass" in report["missing_rates"]
    kinds = cli.ok("packaging", "kinds")
    assert "glass" in kinds["materials"]
    listed = cli.ok("packaging", "list", "--status", "active")
    assert {s["code"] for s in listed["specs"]} == {"HEAVY", "LIGHT"}
    shown = cli.ok("packaging", "show", "LIGHT")
    assert len(shown["components"]) == 3
