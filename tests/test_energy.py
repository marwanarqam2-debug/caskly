"""Energy: assets, tariffs, readings, loads, cycles, generator runs."""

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
    cli.ok("init")
    cli.ok(
        *argv(
            ["energy", "asset", "add", "SOL1"],
            {
                "name": "Roof Solar",
                "kind": "solar",
                "capacity_kw": "80",
                "installed_on": "2023-06-01",
                "location": "cellar roof",
            },
        )
    )
    cli.ok(
        *argv(
            ["energy", "asset", "add", "BAT1"],
            {
                "name": "Cellar Battery",
                "kind": "battery",
                "capacity_kw": "50",
                "capacity_kwh": "200",
                "max_charge_kw": "40",
                "max_discharge_kw": "45",
            },
        )
    )
    cli.ok(
        *argv(
            ["energy", "asset", "add", "GEN1"],
            {
                "name": "Backup Generator",
                "kind": "generator",
                "capacity_kw": "100",
                "fuel": "diesel",
            },
        )
    )
    cli.ok(
        *argv(
            ["energy", "asset", "add", "GRID1"],
            {"name": "Grid Connection", "kind": "grid", "capacity_kw": "200"},
        )
    )
    cli.ok(
        *argv(
            ["energy", "tariff", "add", "TAR1"],
            {
                "name": "Estate Tariff",
                "effective_from": "2023-01-01",
                "base_rate_cents_per_kwh": "20",
                "tier_threshold_kwh": "1000",
                "tier_rate_cents_per_kwh": "30",
                "export_rate_cents_per_kwh": "8",
                "demand_rate_cents_per_kw": "500",
            },
        )
    )


def reading(cli: Cli, code: str = "ER1", **flags: str | None) -> dict[str, Any]:
    merged: dict[str, str | None] = {
        "tariff": "TAR1",
        "period_start": "2023-09-01",
        "period_end": "2023-09-30",
        "generated_kwh": "6000",
        "consumed_kwh": "8000",
        "exported_kwh": "1000",
        "imported_kwh": "3500",
        "battery_charged_kwh": "800",
        "battery_discharged_kwh": "700",
        "peak_demand_kw": "90",
    }
    merged.update(flags)
    return cli.ok(*argv(["energy", "reading", "add", code], merged))["reading"]


def reading_fails(
    cli: Cli, expected: int = 2, code: str = "ERX", **flags: str | None
) -> dict[str, Any]:
    merged: dict[str, str | None] = {
        "tariff": "TAR1",
        "period_start": "2023-09-01",
        "period_end": "2023-09-30",
        "generated_kwh": "6000",
        "consumed_kwh": "8000",
        "exported_kwh": "1000",
        "imported_kwh": "3500",
        "battery_charged_kwh": "800",
        "battery_discharged_kwh": "700",
        "peak_demand_kw": "90",
    }
    merged.update(flags)
    return cli.fails(expected, *argv(["energy", "reading", "add", code], merged))


def test_asset_kind_rules_and_lifecycle(cli: Cli) -> None:
    seed(cli)
    listed = cli.ok("energy", "asset", "list")
    assert listed["generation_capacity_kw"] == "180"
    assert listed["battery_capacity_kwh"] == "200"
    # Battery without storage size, solar claiming storage,
    # generator without fuel, fuel on solar.
    cli.fails(
        2,
        *argv(
            ["energy", "asset", "add", "BATX"],
            {"name": "Bad Battery", "kind": "battery", "capacity_kw": "10"},
        ),
    )
    cli.fails(
        2,
        *argv(
            ["energy", "asset", "add", "SOLX"],
            {
                "name": "Bad Solar",
                "kind": "solar",
                "capacity_kw": "10",
                "capacity_kwh": "50",
            },
        ),
    )
    cli.fails(
        2,
        *argv(
            ["energy", "asset", "add", "GENX"],
            {"name": "Bad Generator", "kind": "generator", "capacity_kw": "10"},
        ),
    )
    cli.fails(
        2,
        *argv(
            ["energy", "asset", "add", "SOLY"],
            {
                "name": "Fuel Solar",
                "kind": "solar",
                "capacity_kw": "10",
                "fuel": "diesel",
            },
        ),
    )
    cli.fails(
        2,
        *argv(
            ["energy", "asset", "add", "BATY"],
            {
                "name": "Overrated Battery",
                "kind": "battery",
                "capacity_kw": "10",
                "capacity_kwh": "50",
                "max_charge_kw": "20",
                "max_discharge_kw": "10",
            },
        ),
    )
    maintained = cli.ok("energy", "asset", "maintain", "SOL1")["asset"]
    assert maintained["status"] == "maintenance"
    cli.fails(1, "energy", "asset", "maintain", "SOL1")
    back = cli.ok("energy", "asset", "reactivate", "SOL1")["asset"]
    assert back["status"] == "active"
    retired = cli.ok("energy", "asset", "retire", "GEN1", "--reason", "replaced")[
        "asset"
    ]
    assert retired["status"] == "retired"
    cli.fails(1, "energy", "asset", "reactivate", "GEN1")
    kinds = cli.ok("energy", "kinds")
    assert "refrigeration" in kinds["load_categories"]
    assert kinds["balance_tolerance_pct"] == 10


def test_tariff_rules(cli: Cli) -> None:
    seed(cli)
    # Half a tier, export above import without the flag.
    cli.fails(
        2,
        *argv(
            ["energy", "tariff", "add", "TARX"],
            {
                "name": "Half Tier",
                "effective_from": "2023-01-01",
                "base_rate_cents_per_kwh": "20",
                "tier_threshold_kwh": "1000",
                "export_rate_cents_per_kwh": "8",
                "demand_rate_cents_per_kw": "500",
            },
        ),
    )
    cli.fails(
        2,
        *argv(
            ["energy", "tariff", "add", "TARY"],
            {
                "name": "Generous Export",
                "effective_from": "2023-01-01",
                "base_rate_cents_per_kwh": "20",
                "export_rate_cents_per_kwh": "25",
                "demand_rate_cents_per_kw": "500",
            },
        ),
    )
    flat = cli.ok(
        *argv(
            ["energy", "tariff", "add", "TAR2"],
            {
                "name": "Flat Tariff",
                "effective_from": "2023-01-01",
                "base_rate_cents_per_kwh": "25.5",
                "export_rate_cents_per_kwh": "10",
                "demand_rate_cents_per_kw": "0",
            },
        )
    )["tariff"]
    assert flat["base_rate_cents_per_kwh"] == "25.5"
    assert flat["tier_threshold_kwh"] is None
    listed = cli.ok("energy", "tariff", "list")["tariffs"]
    assert [t["code"] for t in listed] == ["TAR1", "TAR2"]


def test_reading_balance_cost_and_overlap(cli: Cli) -> None:
    seed(cli)
    view = reading(cli)
    # Supply 6000+3500+700=10200; demand 8000+1000+800=9800.
    assert view["supply_kwh"] == "10200"
    assert view["demand_kwh"] == "9800"
    assert view["self_sufficiency_pct"] == 56.3  # 4500/8000 = 56.25%, half-up
    assert view["self_consumption_pct"] == 83.3
    # Import 3500 kWh: 1000 at 20c + 2500 at 30c = $950.
    assert view["import_cost_cents"] == 95000
    assert view["tier_import_kwh"] == "2500"
    # Export 1000 at 8c = $80; demand 90 kW at $5 = $450.
    assert view["export_credit_cents"] == 8000
    assert view["demand_charge_cents"] == 45000
    assert view["net_cost_cents"] == 132000
    # All-grid: 1000*20 + 7000*30 = $2300 + $450 demand.
    assert view["all_grid_cost_cents"] == 275000
    assert view["saving_cents"] == 143000
    # Overlapping live reading refused.
    err = reading_fails(
        cli, expected=1, period_start="2023-09-15", period_end="2023-10-15"
    )
    assert err["error"] == "illegal_transition"
    # Export past generation plus discharge.
    reading_fails(
        cli,
        period_start="2023-10-01",
        period_end="2023-10-31",
        exported_kwh="9000",
    )
    # Wildly unbalanced without override; with override it records.
    reading_fails(
        cli,
        period_start="2023-10-01",
        period_end="2023-10-31",
        consumed_kwh="1000",
    )
    odd = reading(
        cli,
        "ER2",
        period_start="2023-10-01",
        period_end="2023-10-31",
        consumed_kwh="1000",
        override_reason="submeter offline, estimated",
    )
    assert odd["balance_pct"] > 10
    # Period too long, reversed, tariff not yet effective.
    reading_fails(cli, period_start="2023-01-01", period_end="2023-06-30")
    reading_fails(cli, period_start="2023-11-10", period_end="2023-11-01")
    listed = cli.ok("energy", "reading", "list", "--year", "2023")["readings"]
    assert [r["code"] for r in listed] == ["ER1", "ER2"]
    voided = cli.ok("energy", "reading", "void", "ER2", "--reason", "meter replaced")[
        "reading"
    ]
    assert voided["status"] == "void"
    cli.fails(1, "energy", "reading", "void", "ER2", "--reason", "again")
    # Voiding frees the period.
    again = reading(cli, "ER3", period_start="2023-10-01", period_end="2023-10-31")
    assert again["status"] == "recorded"


def test_load_allocations(cli: Cli) -> None:
    seed(cli)
    reading(cli)
    fridge = cli.ok(
        *argv(
            ["energy", "load", "add", "EL1"],
            {"reading": "ER1", "category": "refrigeration", "kwh": "3200"},
        )
    )
    assert fridge["reading"]["allocated_kwh"] == "3200"
    assert fridge["reading"]["allocated_pct"] == 40.0
    cli.ok(
        *argv(
            ["energy", "load", "add", "EL2"],
            {
                "reading": "ER1",
                "category": "fermentation_cooling",
                "kwh": "2400",
            },
        )
    )
    # Same category twice conflicts; over-allocation refused.
    cli.fails(
        1,
        *argv(
            ["energy", "load", "add", "EL3"],
            {"reading": "ER1", "category": "refrigeration", "kwh": "10"},
        ),
    )
    cli.fails(
        2,
        *argv(
            ["energy", "load", "add", "EL3"],
            {"reading": "ER1", "category": "pumps", "kwh": "3000"},
        ),
    )
    shown = cli.ok("energy", "reading", "show", "ER1")
    assert [load["category"] for load in shown["loads"]] == [
        "refrigeration",
        "fermentation_cooling",
    ]
    assert shown["reading"]["unallocated_kwh"] == "2400"
    voided = cli.ok("energy", "load", "void", "EL2", "--reason", "double counted")[
        "load"
    ]
    assert voided["status"] == "void"
    cli.fails(1, "energy", "load", "void", "EL2", "--reason", "again")
    listed = cli.ok(
        "energy",
        "load",
        "list",
        "--reading",
        "ER1",
        "--category",
        "refrigeration",
    )["loads"]
    assert [load["code"] for load in listed] == ["EL1"]


def test_battery_cycles(cli: Cli) -> None:
    seed(cli)
    # 160 kWh in, 140 out of a 200 kWh battery: SoC +10 points.
    view = cli.ok(
        *argv(
            ["energy", "cycle", "add", "EC1"],
            {
                "asset": "BAT1",
                "charged_kwh": "160",
                "discharged_kwh": "140",
                "soc_start_pct": "20",
                "soc_end_pct": "30",
                "on": "2023-09-15",
            },
        )
    )["cycle"]
    assert view["round_trip_efficiency_pct"] == 87.5
    assert view["equivalent_full_cycles"] == "0.7"
    assert view["efficiency_below_floor"] is False
    # More out than in; SoC movement that energy cannot explain;
    # non-battery asset; duplicate day.
    cli.fails(
        2,
        *argv(
            ["energy", "cycle", "add", "ECX"],
            {
                "asset": "BAT1",
                "charged_kwh": "100",
                "discharged_kwh": "120",
                "soc_start_pct": "20",
                "soc_end_pct": "10",
                "on": "2023-09-16",
            },
        ),
    )
    cli.fails(
        2,
        *argv(
            ["energy", "cycle", "add", "ECX"],
            {
                "asset": "BAT1",
                "charged_kwh": "100",
                "discharged_kwh": "90",
                "soc_start_pct": "20",
                "soc_end_pct": "90",
                "on": "2023-09-16",
            },
        ),
    )
    cli.fails(
        2,
        *argv(
            ["energy", "cycle", "add", "ECX"],
            {
                "asset": "SOL1",
                "charged_kwh": "100",
                "discharged_kwh": "90",
                "soc_start_pct": "20",
                "soc_end_pct": "25",
                "on": "2023-09-16",
            },
        ),
    )
    cli.fails(
        1,
        *argv(
            ["energy", "cycle", "add", "EC2"],
            {
                "asset": "BAT1",
                "charged_kwh": "160",
                "discharged_kwh": "140",
                "soc_start_pct": "20",
                "soc_end_pct": "30",
                "on": "2023-09-15",
            },
        ),
    )
    low = cli.ok(
        *argv(
            ["energy", "cycle", "add", "EC3"],
            {
                "asset": "BAT1",
                "charged_kwh": "200",
                "discharged_kwh": "80",
                "soc_start_pct": "10",
                "soc_end_pct": "70",
                "on": "2023-09-17",
            },
        )
    )["cycle"]
    assert low["efficiency_below_floor"] is True
    shown = cli.ok("energy", "asset", "show", "BAT1")
    assert shown["battery"]["charged_kwh"] == "360"
    assert shown["battery"]["discharged_kwh"] == "220"
    assert shown["battery"]["equivalent_full_cycles"] == "1.1"
    voided = cli.ok("energy", "cycle", "void", "EC3", "--reason", "telemetry glitch")[
        "cycle"
    ]
    assert voided["status"] == "void"
    listed = cli.ok("energy", "cycle", "list", "--asset", "BAT1")["cycles"]
    assert [c["code"] for c in listed] == ["EC1"]


def test_generator_runs_and_report(cli: Cli) -> None:
    seed(cli)
    reading(cli)
    cli.ok(
        *argv(
            ["energy", "load", "add", "EL1"],
            {"reading": "ER1", "category": "refrigeration", "kwh": "3200"},
        )
    )
    cli.ok(
        *argv(
            ["energy", "cycle", "add", "EC1"],
            {
                "asset": "BAT1",
                "charged_kwh": "160",
                "discharged_kwh": "140",
                "soc_start_pct": "20",
                "soc_end_pct": "30",
                "on": "2023-09-15",
            },
        )
    )
    view = cli.ok(
        *argv(
            ["energy", "run", "add", "EG1"],
            {
                "asset": "GEN1",
                "reason": "outage",
                "hours": "4",
                "fuel_l": "120",
                "generated_kwh": "320",
                "on": "2023-09-10",
            },
        )
    )["run"]
    assert view["kwh_per_litre"] == "2.67"
    assert view["average_kw"] == "80"
    # Past the nameplate, energy without fuel, non-generator.
    cli.fails(
        2,
        *argv(
            ["energy", "run", "add", "EGX"],
            {
                "asset": "GEN1",
                "reason": "test",
                "hours": "1",
                "fuel_l": "40",
                "generated_kwh": "150",
                "on": "2023-09-11",
            },
        ),
    )
    cli.fails(
        2,
        *argv(
            ["energy", "run", "add", "EGX"],
            {
                "asset": "GEN1",
                "reason": "test",
                "hours": "1",
                "fuel_l": "0",
                "generated_kwh": "50",
                "on": "2023-09-11",
            },
        ),
    )
    cli.fails(
        2,
        *argv(
            ["energy", "run", "add", "EGX"],
            {
                "asset": "SOL1",
                "reason": "test",
                "hours": "1",
                "fuel_l": "10",
                "generated_kwh": "50",
                "on": "2023-09-11",
            },
        ),
    )
    shown = cli.ok("energy", "asset", "show", "GEN1")
    assert shown["generator"]["fuel_l"] == "120"
    voided = cli.ok("energy", "run", "void", "EG1", "--reason", "logged twice")["run"]
    assert voided["status"] == "void"
    cli.ok(
        *argv(
            ["energy", "run", "add", "EG2"],
            {
                "asset": "GEN1",
                "reason": "peak_shaving",
                "hours": "2",
                "fuel_l": "60",
                "generated_kwh": "160",
                "on": "2023-09-20",
            },
        )
    )
    report = cli.ok("energy", "report", "--year", "2023")
    assert report["readings"] == 1
    assert report["generated_kwh"] == "6000"
    assert report["self_sufficiency_pct"] == 56.3  # 4500/8000 = 56.25%, half-up
    assert report["net_cost_cents"] == 132000
    assert report["saving_cents"] == 143000
    assert report["peak_demand_kw"] == "90"
    assert report["refrigeration_pct_of_consumed"] == 40.0
    assert report["battery_round_trip_efficiency_pct"] == 87.5
    assert report["generator_runs_by_reason"]["peak_shaving"] == 1
    assert report["generator_fuel_l"] == "60"
    assert report["active_assets_by_kind"]["solar"] == 1
    listed = cli.ok(
        "energy",
        "run",
        "list",
        "--asset",
        "GEN1",
        "--reason",
        "peak_shaving",
    )["runs"]
    assert [r["code"] for r in listed] == ["EG2"]
