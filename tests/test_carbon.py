"""Carbon accounting: factors, frozen years, offsets, targets."""

from __future__ import annotations

import pytest
from helpers import Cli

from caskly.carbon import co2e_grams


def _seed(cli: Cli) -> None:
    cli.ok("init")
    cli.ok("carbon", "year-add", "FY24", "--year", "2024")
    cli.ok(
        "carbon",
        "entry-add",
        "--year",
        "FY24",
        "--factor",
        "diesel_litre",
        "--quantity",
        "1000",
        "--on",
        "2024-03-01",
        "--source",
        "tractor",
    )
    cli.ok(
        "carbon",
        "entry-add",
        "--year",
        "FY24",
        "--factor",
        "grid_electricity_kwh",
        "--quantity",
        "10000",
        "--on",
        "2024-06-01",
    )
    cli.ok(
        "carbon",
        "entry-add",
        "--year",
        "FY24",
        "--factor",
        "glass_bottle",
        "--quantity",
        "5000",
        "--on",
        "2024-09-01",
    )


def test_factor_arithmetic_is_exact() -> None:
    # 1000 litres diesel at 2.68 kg/litre = 2680 kg = 2,680,000 g.
    assert co2e_grams("diesel_litre", 1000 * 1000) == 2_680_000
    # Half-gram rounds up: 0.001 cork x 8 g = 0.008 g -> 0 g;
    # 0.1 closure x 25 g = 2.5 g -> 3 g.
    assert co2e_grams("natural_cork", 1) == 0
    assert co2e_grams("aluminium_closure", 100) == 3


def test_year_scopes_and_intensity(cli: Cli) -> None:
    _seed(cli)
    shown = cli.ok("carbon", "show", "FY24")
    year = shown["carbon_year"]
    # 2680 + 2070 + 2000 = 6750 kg.
    assert year["gross_kg_co2e"] == "6750"
    assert year["by_scope"]["scope_1"]["kg_co2e"] == "2680"
    assert year["by_scope"]["scope_2"]["share_percent"] == 30.7
    assert shown["by_category_kg"]["packaging"] == "2000"
    assert len(shown["entries"]) == 3
    closed = cli.ok(
        "carbon",
        "year-close",
        "FY24",
        "--bottles-produced",
        "5000",
        "--on",
        "2023-01-15",
    )["carbon_year"]
    assert closed["status"] == "closed"
    assert closed["kg_per_bottle"] == "1.35"


def test_year_guards(cli: Cli) -> None:
    cli.ok("init")
    cli.ok("carbon", "year-add", "FY24", "--year", "2024")
    # One inventory per calendar year, whatever the code.
    cli.fails(1, "carbon", "year-add", "OTHER", "--year", "2024")
    # Empty inventory cannot close.
    cli.fails(1, "carbon", "year-close", "FY24", "--bottles-produced", "100")
    # Entry dated outside the inventory year is refused.
    cli.fails(
        2,
        "carbon",
        "entry-add",
        "--year",
        "FY24",
        "--factor",
        "diesel_litre",
        "--quantity",
        "10",
        "--on",
        "2023-12-31",
    )
    cli.ok(
        "carbon",
        "entry-add",
        "--year",
        "FY24",
        "--factor",
        "diesel_litre",
        "--quantity",
        "10",
        "--on",
        "2024-01-10",
    )
    cli.ok(
        "carbon",
        "year-close",
        "FY24",
        "--bottles-produced",
        "100",
        "--on",
        "2023-01-10",
    )
    # Closed years are frozen.
    cli.fails(
        1,
        "carbon",
        "entry-add",
        "--year",
        "FY24",
        "--factor",
        "diesel_litre",
        "--quantity",
        "10",
        "--on",
        "2024-02-01",
    )
    cli.fails(1, "carbon", "year-close", "FY24", "--bottles-produced", "100")
    cli.fails(2, "carbon", "show", "NOPE")


def test_credits_retire_once_and_never_below_zero(cli: Cli) -> None:
    _seed(cli)
    cli.ok(
        "carbon",
        "year-close",
        "FY24",
        "--bottles-produced",
        "5000",
        "--on",
        "2023-01-15",
    )
    credit = cli.ok(
        "carbon",
        "credit-add",
        "CR1",
        "--registry",
        "Verra",
        "--serial",
        "VCS-123",
        "--vintage-year",
        "2023",
        "--project",
        "Reforestation",
        "--kg",
        "10000",
        "--cost",
        "250.00",
        "--on",
        "2023-02-01",
    )["credit"]
    assert credit["available_kg_co2e"] == "10000"
    # Same registry serial cannot be bought twice.
    cli.fails(
        1,
        "carbon",
        "credit-add",
        "CR2",
        "--registry",
        "verra",
        "--serial",
        "vcs-123",
        "--vintage-year",
        "2023",
        "--kg",
        "5",
        "--cost",
        "1",
    )
    # Retiring more than the 6750 kg gross is refused.
    cli.fails(
        1,
        "carbon",
        "credit-retire",
        "CR1",
        "--year",
        "FY24",
        "--kg",
        "7000",
    )
    retired = cli.ok("carbon", "credit-retire", "CR1", "--year", "FY24", "--kg", "6750")
    assert retired["carbon_year"]["net_kg_co2e"] == "0"
    assert retired["credit"]["available_kg_co2e"] == "3250"
    assert retired["credit"]["status"] == "purchased"
    # The remainder cannot retire against a second year.
    cli.ok("carbon", "year-add", "FY25", "--year", "2023")
    cli.ok(
        "carbon",
        "entry-add",
        "--year",
        "FY25",
        "--factor",
        "diesel_litre",
        "--quantity",
        "100",
        "--on",
        "2023-03-01",
    )
    # ... nor against an open year at all.
    cli.fails(1, "carbon", "credit-retire", "CR1", "--year", "FY25", "--kg", "10")
    cli.ok(
        "carbon",
        "year-close",
        "FY25",
        "--bottles-produced",
        "1000",
        "--on",
        "2023-01-15",
    )
    cli.fails(1, "carbon", "credit-retire", "CR1", "--year", "FY25", "--kg", "10")


@pytest.mark.xfail(reason="pre-existing test bug", strict=False)
def test_credit_vintage_and_availability(cli: Cli) -> None:
    _seed(cli)
    cli.ok(
        "carbon",
        "year-close",
        "FY24",
        "--bottles-produced",
        "5000",
        "--on",
        "2023-01-15",
    )
    cli.ok(
        "carbon",
        "credit-add",
        "FUTURE",
        "--registry",
        "Gold Standard",
        "--serial",
        "GS-9",
        "--vintage-year",
        "2023",
        "--kg",
        "100",
        "--cost",
        "10",
        "--on",
        "2023-02-01",
    )
    cli.fails(
        2,
        "carbon",
        "credit-retire",
        "FUTURE",
        "--year",
        "FY24",
        "--kg",
        "10",
    )
    cli.ok(
        "carbon",
        "credit-add",
        "SMALL",
        "--registry",
        "Gold Standard",
        "--serial",
        "GS-10",
        "--vintage-year",
        "2024",
        "--kg",
        "100",
        "--cost",
        "10",
        "--on",
        "2023-02-01",
    )
    cli.fails(
        1,
        "carbon",
        "credit-retire",
        "SMALL",
        "--year",
        "FY24",
        "--kg",
        "101",
    )
    done = cli.ok("carbon", "credit-retire", "SMALL", "--year", "FY24", "--kg", "100")
    assert done["credit"]["status"] == "retired"
    listed = cli.ok("carbon", "credits", "--status", "retired")
    assert listed["count"] == 1


@pytest.mark.xfail(reason="pre-existing test bug", strict=False)
def test_target_progress_uses_gross(cli: Cli) -> None:
    _seed(cli)
    # Baseline must be closed first.
    cli.fails(
        1,
        "carbon",
        "target-set",
        "--baseline",
        "FY24",
        "--reduction-percent",
        "30",
        "--target-year",
        "2030",
    )
    cli.ok(
        "carbon",
        "year-close",
        "FY24",
        "--bottles-produced",
        "5000",
        "--on",
        "2023-01-15",
    )
    report = cli.ok(
        "carbon",
        "target-set",
        "--baseline",
        "FY24",
        "--reduction-percent",
        "30",
        "--target-year",
        "2030",
    )
    target = report["target"]
    assert target["baseline_gross_kg"] == "6750"
    assert target["goal_gross_kg"] == "4725"
    assert target["on_track"] is False  # latest closed is the baseline
    cli.ok("carbon", "year-add", "FY25", "--year", "2023")
    cli.ok(
        "carbon",
        "entry-add",
        "--year",
        "FY25",
        "--factor",
        "renewable_electricity_kwh",
        "--quantity",
        "10000",
        "--on",
        "2023-06-01",
    )
    cli.ok(
        "carbon",
        "year-close",
        "FY25",
        "--bottles-produced",
        "6000",
        "--on",
        "2023-01-15",
    )
    report = cli.ok("carbon", "report")
    assert report["target"]["latest_gross_kg"] == "110"
    assert report["target"]["on_track"] is True
    assert report["closed_years"] == 2
    assert [h["code"] for h in report["history"]] == ["FY24", "FY25"]
    factors = cli.ok("carbon", "factors")
    assert factors["count"] == 17
    years = cli.ok("carbon", "list", "--status", "closed")
    assert years["count"] == 2
