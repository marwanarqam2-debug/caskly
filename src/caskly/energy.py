"""Winery energy book: generation, storage, loads and tariff cost.

This module is the energy book: what the estate generates, stores,
consumes, imports and exports, what the refrigeration that keeps
ferments cold actually draws, and what all of it costs against the
grid tariff. It is deliberately not the carbon module, which
accounts emissions, nor machinery, which maintains equipment.
Carbon asks "what did our energy emit?"; energy asks "where did
the kilowatt-hours come from, where did they go, do the two sides
balance, and what did the balance cost?" A utility bill answers
only the last of those, a month late.

* Assets are the plant: solar arrays, batteries, generators, wind
  turbines, hydro and the grid connection itself, each with the
  capacities its kind actually has. A battery states its storage
  capacity and charge and discharge limits; a generator states its
  fuel; a solar array states neither, and claiming a battery
  capacity for one is refused rather than stored as decoration.
  Assets move active -> maintenance -> active and retire for good;
  a retired battery takes no cycles and a retired generator no runs.
* Tariffs price the grid honestly: a base import rate, a tier
  threshold past which a second rate applies, an export rate and a
  demand charge per kilowatt of peak. Rates are deci-cents per
  kilowatt-hour so a 25.5-cent tariff is exact integer arithmetic,
  and every reading prices itself against the tariff it names --
  the tier split, the export credit, the demand charge, the net
  cost and the saving against buying every consumed kilowatt-hour
  from the grid all derive, none is typed in.
* Period readings are the meter book: generated, consumed,
  exported, imported, battery charged and discharged, and peak
  demand, in deci-kilowatt-hours. The physics is enforced, not
  hoped for: export cannot pass generation plus battery discharge,
  and supply (generation + import + discharge) must meet demand
  (consumption + export + charge) within a tenth, or an override
  explains the unmetered load. Live readings may not overlap --
  two readings claiming the same days double-count the estate --
  and a period runs at most a quarter. Self-sufficiency (the share
  of consumption not imported) and self-consumption (the share of
  generation not exported) derive from the same figures.
* Load allocations break a reading's consumption into the winery's
  real draws -- refrigeration, fermentation cooling, cellar HVAC,
  pumps, lighting, office, vineyard -- and their sum may not pass
  the consumption they explain. The unallocated remainder is
  stated, so a reading that allocates a tenth of its load looks
  exactly as unexplained as it is.
* Battery cycles record charge, discharge and state of charge at
  both ends. Round-trip efficiency derives and cannot pass 100% --
  a battery that returns more than it took is a meter error -- and
  the state-of-charge movement must roughly match the net energy
  against the asset's capacity, or an override explains the
  recalibration. Throughput accumulates into equivalent full
  cycles, the number that ages a battery.
* Generator runs record hours, fuel and energy made, with the
  reason -- outage, peak shaving, test, harvest load -- and derive
  kilowatt-hours per litre; a run claiming more energy than the
  generator's rating times its hours is refused.
* The report folds a year together: generation, consumption,
  import, export, self-sufficiency, net cost and saving, peak
  demand, load mix with refrigeration's share called out, battery
  efficiency and equivalent full cycles, and generator fuel and
  runtime by reason.
"""

from __future__ import annotations

import argparse
import sqlite3
from datetime import date
from typing import Any

from caskly.common import entity_auditor, on_date, resolve_ref
from caskly.errors import (
    TransitionError,
    ValidationError,
    conflict_or_validation,
)
from caskly.store import Store, row_dict
from caskly.values import (
    format_money,
    format_scaled,
    now_iso,
    optional_text,
    parse_date,
    parse_scaled,
    percent,
    require_choice,
    require_code,
    require_int,
    require_text,
)

ASSET_KINDS = ("solar", "battery", "generator", "grid", "wind", "hydro")
GENERATING_KINDS = ("solar", "generator", "wind", "hydro")
FUELS = ("diesel", "petrol", "gas", "biodiesel")
ASSET_STATUSES = ("active", "maintenance", "retired")
MAX_PERIOD_DAYS = 92
BALANCE_TOLERANCE_PCT = 10

LOAD_CATEGORIES = (
    "refrigeration",
    "fermentation_cooling",
    "cellar_hvac",
    "pumps",
    "lighting",
    "office",
    "vineyard",
    "other",
)
READING_STATUSES = ("recorded", "void")
LOAD_STATUSES = ("recorded", "void")

CYCLE_STATUSES = ("recorded", "void")
SOC_TOLERANCE_POINTS = 15
EFFICIENCY_FLOOR_PCT = 50

RUN_REASONS = ("outage", "peak_shaving", "test", "harvest_load", "other")
RUN_STATUSES = ("recorded", "void")

_audit = entity_auditor("energy")


def _int_field(value: str, field: str, *, minimum: int, maximum: int) -> int:
    return require_int(
        parse_scaled(value, field, 1), field, minimum=minimum, maximum=maximum
    )


def _kwh(value: str, field: str) -> int:
    """Kilowatt-hours as deci-kWh integers."""
    return parse_scaled(value, field, 10, minimum=0, maximum=100_000_000)


def _kw(value: str, field: str) -> int:
    return parse_scaled(value, field, 10, minimum=0, maximum=1_000_000)


def tariff_cost_cents(
    *,
    imported_deci_kwh: int,
    exported_deci_kwh: int,
    consumed_deci_kwh: int,
    peak_deci_kw: int,
    base_rate_deci_cents: int,
    tier_threshold_deci_kwh: int | None,
    tier_rate_deci_cents: int | None,
    export_rate_deci_cents: int,
    demand_rate_cents_per_kw: int,
) -> dict[str, Any]:
    """Price one period against a tariff, all integer arithmetic.

    Energy is deci-kWh and rates deci-cents per kWh, so a product
    is centi-cents; divide by 100 with rounding at the end, once.
    The tier split prices the first threshold of imports at the
    base rate and the rest at the tier rate.
    """
    if tier_threshold_deci_kwh is not None and tier_rate_deci_cents is not None:
        base_part = min(imported_deci_kwh, tier_threshold_deci_kwh)
        tier_part = imported_deci_kwh - base_part
    else:
        base_part, tier_part = imported_deci_kwh, 0
        tier_rate_deci_cents = base_rate_deci_cents
    import_centi = base_part * base_rate_deci_cents + tier_part * tier_rate_deci_cents
    export_centi = exported_deci_kwh * export_rate_deci_cents
    demand_cents = round(peak_deci_kw * demand_rate_cents_per_kw / 10)
    import_cents = round(import_centi / 100)
    export_cents = round(export_centi / 100)
    net_cents = import_cents - export_cents + demand_cents
    # Counterfactual: every consumed kWh bought at the tariff,
    # same tier shape and demand charge.
    if tier_threshold_deci_kwh is not None:
        cf_base = min(consumed_deci_kwh, tier_threshold_deci_kwh)
        cf_tier = consumed_deci_kwh - cf_base
    else:
        cf_base, cf_tier = consumed_deci_kwh, 0
    counterfactual = (
        round((cf_base * base_rate_deci_cents + cf_tier * tier_rate_deci_cents) / 100)
        + demand_cents
    )
    return {
        "import_cost_cents": import_cents,
        "export_credit_cents": export_cents,
        "demand_charge_cents": demand_cents,
        "net_cost_cents": net_cents,
        "all_grid_cost_cents": counterfactual,
        "saving_cents": counterfactual - net_cents,
        "tier_import_kwh": format_scaled(tier_part, 10),
    }


_ASSET_SELECT = "SELECT * FROM energy_assets"
_TARIFF_SELECT = "SELECT * FROM energy_tariffs"
_READING_SELECT = (
    "SELECT r.*, t.code AS tariff_code, t.name AS tariff_name,"
    " t.base_rate_deci_cents AS tariff_base_rate,"
    " t.tier_threshold_deci_kwh AS tariff_tier_threshold,"
    " t.tier_rate_deci_cents AS tariff_tier_rate,"
    " t.export_rate_deci_cents AS tariff_export_rate,"
    " t.demand_rate_cents_per_kw AS tariff_demand_rate"
    " FROM energy_readings r"
    " JOIN energy_tariffs t ON t.id = r.tariff_id"
)
_LOAD_SELECT = (
    "SELECT l.*, r.code AS reading_code FROM energy_loads l"
    " JOIN energy_readings r ON r.id = l.reading_id"
)
_CYCLE_SELECT = (
    "SELECT c.*, a.code AS asset_code,"
    " a.capacity_deci_kwh AS asset_capacity_deci_kwh"
    " FROM energy_battery_cycles c"
    " JOIN energy_assets a ON a.id = c.asset_id"
)
_RUN_SELECT = (
    "SELECT g.*, a.code AS asset_code, a.fuel AS asset_fuel,"
    " a.capacity_deci_kw AS asset_capacity_deci_kw"
    " FROM energy_generator_runs g"
    " JOIN energy_assets a ON a.id = g.asset_id"
)


def get_asset(store: Store, ref: str) -> sqlite3.Row:
    return resolve_ref(store, _ASSET_SELECT, ref, "energy asset")


def get_tariff(store: Store, ref: str) -> sqlite3.Row:
    return resolve_ref(store, _TARIFF_SELECT, ref, "energy tariff")


def get_reading(store: Store, ref: str) -> sqlite3.Row:
    return resolve_ref(store, _READING_SELECT, ref, "energy reading", key="r.code")


def get_load(store: Store, ref: str) -> sqlite3.Row:
    return resolve_ref(store, _LOAD_SELECT, ref, "energy load", key="l.code")


def get_cycle(store: Store, ref: str) -> sqlite3.Row:
    return resolve_ref(store, _CYCLE_SELECT, ref, "battery cycle", key="c.code")


def get_run(store: Store, ref: str) -> sqlite3.Row:
    return resolve_ref(store, _RUN_SELECT, ref, "generator run", key="g.code")


def asset_view(row: sqlite3.Row) -> dict[str, Any]:
    data = row_dict(row) or {}
    capacity_kw = data.pop("capacity_deci_kw")
    data["capacity_kw"] = format_scaled(int(capacity_kw), 10)
    capacity_kwh = data.pop("capacity_deci_kwh")
    data["capacity_kwh"] = (
        None if capacity_kwh is None else format_scaled(int(capacity_kwh), 10)
    )
    for source, target in (
        ("max_charge_deci_kw", "max_charge_kw"),
        ("max_discharge_deci_kw", "max_discharge_kw"),
    ):
        value = data.pop(source)
        data[target] = None if value is None else format_scaled(int(value), 10)
    for field in ("fuel", "location", "retire_reason", "notes"):
        data[field] = data[field] or None
    return data


def tariff_view(row: sqlite3.Row) -> dict[str, Any]:
    data = row_dict(row) or {}
    base = data.pop("base_rate_deci_cents")
    data["base_rate_cents_per_kwh"] = format_scaled(int(base), 10)
    threshold = data.pop("tier_threshold_deci_kwh")
    data["tier_threshold_kwh"] = (
        None if threshold is None else format_scaled(int(threshold), 10)
    )
    tier_rate = data.pop("tier_rate_deci_cents")
    data["tier_rate_cents_per_kwh"] = (
        None if tier_rate is None else format_scaled(int(tier_rate), 10)
    )
    export_rate = data.pop("export_rate_deci_cents")
    data["export_rate_cents_per_kwh"] = format_scaled(int(export_rate), 10)
    data["notes"] = data["notes"] or None
    return data


def reading_view(store: Store, row: sqlite3.Row) -> dict[str, Any]:
    data = row_dict(row) or {}
    tariff = {
        "base_rate_deci_cents": int(data.pop("tariff_base_rate")),
        "tier_threshold_deci_kwh": data.pop("tariff_tier_threshold"),
        "tier_rate_deci_cents": data.pop("tariff_tier_rate"),
        "export_rate_deci_cents": int(data.pop("tariff_export_rate")),
        "demand_rate_cents_per_kw": int(data.pop("tariff_demand_rate")),
    }
    figures: dict[str, int] = {}
    for field in (
        "generated",
        "consumed",
        "exported",
        "imported",
        "battery_charged",
        "battery_discharged",
    ):
        value = int(data.pop(f"{field}_deci_kwh"))
        figures[field] = value
        data[f"{field}_kwh"] = format_scaled(value, 10)
    peak = int(data.pop("peak_deci_kw"))
    data["peak_demand_kw"] = format_scaled(peak, 10)
    supply = figures["generated"] + figures["imported"] + figures["battery_discharged"]
    demand = figures["consumed"] + figures["exported"] + figures["battery_charged"]
    data["supply_kwh"] = format_scaled(supply, 10)
    data["demand_kwh"] = format_scaled(demand, 10)
    data["balance_kwh"] = format_scaled(supply - demand, 10)
    data["balance_pct"] = (
        percent(abs(supply - demand), max(supply, demand))
        if max(supply, demand)
        else 0.0
    )
    data["self_sufficiency_pct"] = (
        percent(
            max(0, figures["consumed"] - figures["imported"]),
            figures["consumed"],
        )
        if figures["consumed"]
        else None
    )
    data["self_consumption_pct"] = (
        percent(
            max(0, figures["generated"] - figures["exported"]),
            figures["generated"],
        )
        if figures["generated"]
        else None
    )
    cost = tariff_cost_cents(
        imported_deci_kwh=figures["imported"],
        exported_deci_kwh=figures["exported"],
        consumed_deci_kwh=figures["consumed"],
        peak_deci_kw=peak,
        base_rate_deci_cents=tariff["base_rate_deci_cents"],
        tier_threshold_deci_kwh=(
            None
            if tariff["tier_threshold_deci_kwh"] is None
            else int(tariff["tier_threshold_deci_kwh"])
        ),
        tier_rate_deci_cents=(
            None
            if tariff["tier_rate_deci_cents"] is None
            else int(tariff["tier_rate_deci_cents"])
        ),
        export_rate_deci_cents=tariff["export_rate_deci_cents"],
        demand_rate_cents_per_kw=tariff["demand_rate_cents_per_kw"],
    )
    data.update(cost)
    data["net_cost"] = format_money(int(cost["net_cost_cents"]))
    data["saving"] = format_money(int(cost["saving_cents"]))
    start = parse_date(str(data["period_start"]))
    end = parse_date(str(data["period_end"]))
    data["period_days"] = (end - start).days + 1
    allocated = int(
        store.scalar(
            "SELECT COALESCE(SUM(kwh_deci), 0) FROM energy_loads"
            " WHERE reading_id = ? AND status = 'recorded'",
            (int(data["id"]),),
        )
        or 0
    )
    data["allocated_kwh"] = format_scaled(allocated, 10)
    data["unallocated_kwh"] = format_scaled(max(0, figures["consumed"] - allocated), 10)
    data["allocated_pct"] = (
        percent(allocated, figures["consumed"]) if figures["consumed"] else None
    )
    for field in ("override_reason", "void_reason", "notes"):
        data[field] = data[field] or None
    return data


def load_view(row: sqlite3.Row) -> dict[str, Any]:
    data = row_dict(row) or {}
    value = int(data.pop("kwh_deci"))
    data["kwh"] = format_scaled(value, 10)
    for field in ("void_reason", "notes"):
        data[field] = data[field] or None
    return data


def cycle_view(row: sqlite3.Row) -> dict[str, Any]:
    data = row_dict(row) or {}
    capacity = data.pop("asset_capacity_deci_kwh")
    charged = int(data.pop("charged_deci_kwh"))
    discharged = int(data.pop("discharged_deci_kwh"))
    data["charged_kwh"] = format_scaled(charged, 10)
    data["discharged_kwh"] = format_scaled(discharged, 10)
    data["round_trip_efficiency_pct"] = (
        percent(discharged, charged) if charged else None
    )
    data["efficiency_below_floor"] = bool(
        charged and discharged * 100 < charged * EFFICIENCY_FLOOR_PCT
    )
    for source, target in (
        ("soc_start_deci_pct", "soc_start_pct"),
        ("soc_end_deci_pct", "soc_end_pct"),
    ):
        data[target] = format_scaled(int(data.pop(source)), 10)
    data["equivalent_full_cycles"] = (
        format_scaled(round(discharged * 100 / int(capacity)), 100)
        if capacity
        else None
    )
    for field in ("override_reason", "void_reason", "notes"):
        data[field] = data[field] or None
    return data


def run_view(row: sqlite3.Row) -> dict[str, Any]:
    data = row_dict(row) or {}
    data.pop("asset_capacity_deci_kw", None)
    hours = int(data.pop("hours_deci"))
    fuel = int(data.pop("fuel_deci_l"))
    generated = int(data.pop("generated_deci_kwh"))
    data["hours"] = format_scaled(hours, 10)
    data["fuel_l"] = format_scaled(fuel, 10)
    data["generated_kwh"] = format_scaled(generated, 10)
    data["kwh_per_litre"] = (
        format_scaled(round(generated * 100 / fuel), 100) if fuel else None
    )
    data["average_kw"] = (
        format_scaled(round(generated * 10 / hours), 10) if hours else None
    )
    for field in ("void_reason", "notes"):
        data[field] = data[field] or None
    return data


def add_asset(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    code = require_code(args.code)
    name = require_text(args.name, "name")
    kind = require_choice(args.kind, "kind", ASSET_KINDS)
    capacity_kw = _kw(args.capacity_kw, "capacity-kw")
    if capacity_kw <= 0:
        raise ValidationError("capacity-kw must be positive")
    capacity_kwh = (
        None if args.capacity_kwh is None else _kwh(args.capacity_kwh, "capacity-kwh")
    )
    max_charge = (
        None if args.max_charge_kw is None else _kw(args.max_charge_kw, "max-charge-kw")
    )
    max_discharge = (
        None
        if args.max_discharge_kw is None
        else _kw(args.max_discharge_kw, "max-discharge-kw")
    )
    fuel = args.fuel
    if kind == "battery":
        if capacity_kwh is None or capacity_kwh <= 0:
            raise ValidationError(
                "a battery states --capacity-kwh; storage without a"
                " size cannot be cycled or aged"
            )
        if max_charge is None or max_discharge is None:
            raise ValidationError(
                "a battery states --max-charge-kw and"
                " --max-discharge-kw, its charge and discharge limits"
            )
        if max_charge > capacity_kw or max_discharge > capacity_kw:
            raise ValidationError(
                "charge and discharge limits cannot pass the"
                " battery's rated capacity-kw"
            )
        if fuel:
            raise ValidationError("a battery burns no fuel; drop --fuel")
    else:
        if (
            capacity_kwh is not None
            or max_charge is not None
            or max_discharge is not None
        ):
            raise ValidationError(
                f"a {kind} asset has no storage capacity or charge"
                " limits; those belong to a battery"
            )
    if kind == "generator":
        if not fuel:
            raise ValidationError("a generator states --fuel")
        fuel = require_choice(fuel, "fuel", FUELS)
    elif fuel:
        raise ValidationError(f"a {kind} asset burns no fuel; drop --fuel")
    installed_on = (
        None
        if args.installed_on is None
        else parse_date(args.installed_on, "installed-on")
    )
    with store.write(args.actor):
        try:
            cur = store.conn.execute(
                "INSERT INTO energy_assets (code, name, kind,"
                " capacity_deci_kw, capacity_deci_kwh,"
                " max_charge_deci_kw, max_discharge_deci_kw, fuel,"
                " installed_on, location, notes, created_at)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    code,
                    name,
                    kind,
                    capacity_kw,
                    capacity_kwh,
                    max_charge,
                    max_discharge,
                    fuel or "",
                    None if installed_on is None else installed_on.isoformat(),
                    optional_text(args.location, max_len=200),
                    optional_text(args.notes),
                    now_iso(),
                ),
            )
        except sqlite3.IntegrityError as exc:
            raise conflict_or_validation(
                exc, f"energy asset {code} already exists"
            ) from exc
        _audit(
            store,
            args.actor,
            "asset.add",
            "energy_assets",
            int(cur.lastrowid or 0),
            code=code,
            kind=kind,
            capacity_kw=format_scaled(capacity_kw, 10),
        )
    return {"asset": asset_view(get_asset(store, code))}


def _move_asset(
    store: Store, args: argparse.Namespace, *, to_status: str
) -> dict[str, Any]:
    row = get_asset(store, args.code)
    allowed = {
        "maintenance": ("active",),
        "active": ("maintenance",),
        "retired": ("active", "maintenance"),
    }[to_status]
    if row["status"] not in allowed:
        raise TransitionError(
            f"energy asset {row['code']} is {row['status']}; it"
            f" cannot move to {to_status} from there"
        )
    reason = ""
    if to_status == "retired":
        reason = require_text(args.reason, "reason", max_len=500)
    with store.write(args.actor):
        store.conn.execute(
            "UPDATE energy_assets SET status = ?, retire_reason = ?" " WHERE id = ?",
            (to_status, reason, int(row["id"])),
        )
        _audit(
            store,
            args.actor,
            f"asset.{to_status}",
            "energy_assets",
            int(row["id"]),
            code=row["code"],
            kind=row["kind"],
            reason=reason or None,
        )
    return {"asset": asset_view(get_asset(store, args.code))}


def maintain_asset(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    return _move_asset(store, args, to_status="maintenance")


def reactivate_asset(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    return _move_asset(store, args, to_status="active")


def retire_asset(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    return _move_asset(store, args, to_status="retired")


def show_asset(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    row = get_asset(store, args.code)
    result: dict[str, Any] = {"asset": asset_view(row)}
    if row["kind"] == "battery":
        cycles = [
            cycle_view(item)
            for item in store.all(
                _CYCLE_SELECT + " WHERE c.asset_id = ?"
                " AND c.status = 'recorded' ORDER BY c.cycled_on, c.id",
                (int(row["id"]),),
            )
        ]
        discharged = sum(
            parse_scaled(str(c["discharged_kwh"]), "kwh", 10) for c in cycles
        )
        charged = sum(parse_scaled(str(c["charged_kwh"]), "kwh", 10) for c in cycles)
        capacity = int(row["capacity_deci_kwh"] or 0)
        result["cycles"] = cycles
        result["battery"] = {
            "charged_kwh": format_scaled(charged, 10),
            "discharged_kwh": format_scaled(discharged, 10),
            "round_trip_efficiency_pct": (
                percent(discharged, charged) if charged else None
            ),
            "equivalent_full_cycles": (
                format_scaled(round(discharged * 100 / capacity), 100)
                if capacity
                else None
            ),
        }
    if row["kind"] == "generator":
        runs = [
            run_view(item)
            for item in store.all(
                _RUN_SELECT + " WHERE g.asset_id = ?"
                " AND g.status = 'recorded' ORDER BY g.ran_on, g.id",
                (int(row["id"]),),
            )
        ]
        result["runs"] = runs
        result["generator"] = {
            "runs": len(runs),
            "hours": format_scaled(
                sum(parse_scaled(str(r["hours"]), "hours", 10) for r in runs), 10
            ),
            "fuel_l": format_scaled(
                sum(parse_scaled(str(r["fuel_l"]), "fuel", 10) for r in runs), 10
            ),
            "generated_kwh": format_scaled(
                sum(parse_scaled(str(r["generated_kwh"]), "kwh", 10) for r in runs),
                10,
            ),
        }
    return result


def list_assets(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    clauses: list[str] = []
    params: list[Any] = []
    if args.kind:
        clauses.append("kind = ?")
        params.append(args.kind)
    if args.status:
        clauses.append("status = ?")
        params.append(args.status)
    where = (" WHERE " + " AND ".join(clauses)) if clauses else ""
    assets = [
        asset_view(row)
        for row in store.all(
            _ASSET_SELECT + where + " ORDER BY code",  # noqa: S608
            tuple(params),
        )
    ]
    return {
        "assets": assets,
        "generation_capacity_kw": format_scaled(
            sum(
                parse_scaled(str(a["capacity_kw"]), "kw", 10)
                for a in assets
                if a["kind"] in GENERATING_KINDS and a["status"] == "active"
            ),
            10,
        ),
        "battery_capacity_kwh": format_scaled(
            sum(
                parse_scaled(str(a["capacity_kwh"]), "kwh", 10)
                for a in assets
                if a["kind"] == "battery"
                and a["status"] == "active"
                and a["capacity_kwh"] is not None
            ),
            10,
        ),
    }


def add_tariff(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    code = require_code(args.code)
    name = require_text(args.name, "name")
    effective_from = parse_date(args.effective_from, "effective-from")
    base_rate = parse_scaled(
        args.base_rate_cents_per_kwh,
        "base-rate-cents-per-kwh",
        10,
        minimum=0,
        maximum=100000,
    )
    threshold = (
        None
        if args.tier_threshold_kwh is None
        else _kwh(args.tier_threshold_kwh, "tier-threshold-kwh")
    )
    tier_rate = (
        None
        if args.tier_rate_cents_per_kwh is None
        else parse_scaled(
            args.tier_rate_cents_per_kwh,
            "tier-rate-cents-per-kwh",
            10,
            minimum=0,
            maximum=100000,
        )
    )
    if (threshold is None) != (tier_rate is None):
        raise ValidationError(
            "a tier states both --tier-threshold-kwh and"
            " --tier-rate-cents-per-kwh, or neither"
        )
    if threshold is not None and threshold <= 0:
        raise ValidationError("tier-threshold-kwh must be positive")
    export_rate = parse_scaled(
        args.export_rate_cents_per_kwh,
        "export-rate-cents-per-kwh",
        10,
        minimum=0,
        maximum=100000,
    )
    if export_rate > base_rate and not args.allow_export_above_import:
        raise ValidationError(
            "export paid above the import base rate is unusual"
            " enough to state --allow-export-above-import"
        )
    demand_rate = _int_field(
        args.demand_rate_cents_per_kw,
        "demand-rate-cents-per-kw",
        minimum=0,
        maximum=1000000,
    )
    with store.write(args.actor):
        try:
            cur = store.conn.execute(
                "INSERT INTO energy_tariffs (code, name,"
                " effective_from, base_rate_deci_cents,"
                " tier_threshold_deci_kwh, tier_rate_deci_cents,"
                " export_rate_deci_cents, demand_rate_cents_per_kw,"
                " notes, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    code,
                    name,
                    effective_from.isoformat(),
                    base_rate,
                    threshold,
                    tier_rate,
                    export_rate,
                    demand_rate,
                    optional_text(args.notes),
                    now_iso(),
                ),
            )
        except sqlite3.IntegrityError as exc:
            raise conflict_or_validation(
                exc, f"energy tariff {code} already exists"
            ) from exc
        _audit(
            store,
            args.actor,
            "tariff.add",
            "energy_tariffs",
            int(cur.lastrowid or 0),
            code=code,
            effective_from=effective_from.isoformat(),
        )
    return {"tariff": tariff_view(get_tariff(store, code))}


def list_tariffs(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    return {
        "tariffs": [
            tariff_view(row)
            for row in store.all(_TARIFF_SELECT + " ORDER BY effective_from, code")
        ]
    }


def add_reading(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    code = require_code(args.code)
    tariff = get_tariff(store, args.tariff)
    start = parse_date(args.period_start, "period-start")
    end = parse_date(args.period_end, "period-end")
    if end < start:
        raise ValidationError("period-end sits before period-start")
    if (end - start).days + 1 > MAX_PERIOD_DAYS:
        raise ValidationError(
            f"a reading period runs at most {MAX_PERIOD_DAYS} days;"
            " longer spans hide the season inside the average"
        )
    if end > date.today():
        raise ValidationError("a reading period cannot end in the future")
    if parse_date(str(tariff["effective_from"])) > end:
        raise ValidationError(
            f"tariff {tariff['code']} takes effect"
            f" {tariff['effective_from']}, after this period ends"
        )
    generated = _kwh(args.generated_kwh, "generated-kwh")
    consumed = _kwh(args.consumed_kwh, "consumed-kwh")
    exported = _kwh(args.exported_kwh, "exported-kwh")
    imported = _kwh(args.imported_kwh, "imported-kwh")
    charged = _kwh(args.battery_charged_kwh or "0", "battery-charged-kwh")
    discharged = _kwh(args.battery_discharged_kwh or "0", "battery-discharged-kwh")
    peak = _kw(args.peak_demand_kw or "0", "peak-demand-kw")
    if exported > generated + discharged:
        raise ValidationError(
            f"exported {format_scaled(exported, 10)} kWh passes"
            f" generation plus battery discharge"
            f" ({format_scaled(generated + discharged, 10)} kWh);"
            " the estate cannot export energy it never had"
        )
    if discharged > 0 or charged > 0:
        battery = store.one(
            "SELECT id FROM energy_assets WHERE kind = 'battery'"
            " AND status != 'retired' LIMIT 1"
        )
        if battery is None:
            raise ValidationError(
                "the reading moves battery energy but no live"
                " battery asset exists to move it"
            )
    supply = generated + imported + discharged
    demand = consumed + exported + charged
    override = optional_text(args.override_reason, max_len=500)
    imbalance = abs(supply - demand)
    if imbalance * 100 > max(supply, demand) * BALANCE_TOLERANCE_PCT and not override:
        raise ValidationError(
            f"supply {format_scaled(supply, 10)} kWh and demand"
            f" {format_scaled(demand, 10)} kWh differ by"
            f" {percent(imbalance, max(supply, demand))}%, past the"
            " 10% balance tolerance; state --override-reason for"
            " the unmetered load or fix the meters"
        )
    overlap = store.one(
        "SELECT code FROM energy_readings WHERE status = 'recorded'"
        " AND period_start <= ? AND period_end >= ? LIMIT 1",
        (end.isoformat(), start.isoformat()),
    )
    if overlap is not None:
        raise TransitionError(
            f"reading {overlap['code']} already covers part of"
            f" {start.isoformat()} to {end.isoformat()}; overlapping"
            " readings double-count the estate"
        )
    with store.write(args.actor):
        try:
            cur = store.conn.execute(
                "INSERT INTO energy_readings (code, tariff_id,"
                " period_start, period_end, generated_deci_kwh,"
                " consumed_deci_kwh, exported_deci_kwh,"
                " imported_deci_kwh, battery_charged_deci_kwh,"
                " battery_discharged_deci_kwh, peak_deci_kw,"
                " override_reason, notes, created_at)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    code,
                    int(tariff["id"]),
                    start.isoformat(),
                    end.isoformat(),
                    generated,
                    consumed,
                    exported,
                    imported,
                    charged,
                    discharged,
                    peak,
                    override,
                    optional_text(args.notes),
                    now_iso(),
                ),
            )
        except sqlite3.IntegrityError as exc:
            raise conflict_or_validation(
                exc, f"energy reading {code} already exists"
            ) from exc
        _audit(
            store,
            args.actor,
            "reading.add",
            "energy_readings",
            int(cur.lastrowid or 0),
            code=code,
            tariff=tariff["code"],
            period_start=start.isoformat(),
            period_end=end.isoformat(),
            consumed_kwh=format_scaled(consumed, 10),
        )
    return {"reading": reading_view(store, get_reading(store, code))}


def void_reading(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    row = get_reading(store, args.code)
    if row["status"] == "void":
        raise TransitionError(f"energy reading {row['code']} is already void")
    reason = require_text(args.reason, "reason", max_len=500)
    with store.write(args.actor):
        store.conn.execute(
            "UPDATE energy_readings SET status = 'void',"
            " void_reason = ? WHERE id = ?",
            (reason, int(row["id"])),
        )
        _audit(
            store,
            args.actor,
            "reading.void",
            "energy_readings",
            int(row["id"]),
            code=row["code"],
            reason=reason,
        )
    return {"reading": reading_view(store, get_reading(store, args.code))}


def show_reading(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    row = get_reading(store, args.code)
    loads = [
        load_view(item)
        for item in store.all(
            _LOAD_SELECT + " WHERE l.reading_id = ?"
            " AND l.status = 'recorded' ORDER BY l.kwh_deci DESC, l.id",
            (int(row["id"]),),
        )
    ]
    return {"reading": reading_view(store, row), "loads": loads}


def list_readings(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    clauses: list[str] = []
    params: list[Any] = []
    if not args.include_void:
        clauses.append("r.status = 'recorded'")
    if args.year:
        year = _int_field(args.year, "year", minimum=1900, maximum=2100)
        clauses.append("substr(r.period_start, 1, 4) = ?")
        params.append(str(year))
    where = (" WHERE " + " AND ".join(clauses)) if clauses else ""
    return {
        "readings": [
            reading_view(store, row)
            for row in store.all(
                _READING_SELECT + where + " ORDER BY r.period_start, r.id",  # noqa: S608
                tuple(params),
            )
        ]
    }


def add_load(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    code = require_code(args.code)
    reading = get_reading(store, args.reading)
    if reading["status"] != "recorded":
        raise TransitionError(
            f"energy reading {reading['code']} is {reading['status']};"
            " loads allocate a live reading"
        )
    category = require_choice(args.category, "category", LOAD_CATEGORIES)
    kwh = _kwh(args.kwh, "kwh")
    if kwh <= 0:
        raise ValidationError("kwh must be positive")
    allocated = int(
        store.scalar(
            "SELECT COALESCE(SUM(kwh_deci), 0) FROM energy_loads"
            " WHERE reading_id = ? AND status = 'recorded'",
            (int(reading["id"]),),
        )
        or 0
    )
    consumed = int(reading["consumed_deci_kwh"])
    if allocated + kwh > consumed:
        raise ValidationError(
            f"allocating {format_scaled(kwh, 10)} kWh to {category}"
            f" takes allocated load to"
            f" {format_scaled(allocated + kwh, 10)} kWh, past the"
            f" {format_scaled(consumed, 10)} kWh the reading"
            " consumed; loads explain consumption, they do not"
            " invent it"
        )
    with store.write(args.actor):
        try:
            cur = store.conn.execute(
                "INSERT INTO energy_loads (code, reading_id,"
                " category, kwh_deci, notes, created_at)"
                " VALUES (?, ?, ?, ?, ?, ?)",
                (
                    code,
                    int(reading["id"]),
                    category,
                    kwh,
                    optional_text(args.notes),
                    now_iso(),
                ),
            )
        except sqlite3.IntegrityError as exc:
            raise conflict_or_validation(
                exc,
                f"energy load {code} already exists, or reading"
                f" {reading['code']} already allocates {category}",
            ) from exc
        _audit(
            store,
            args.actor,
            "load.add",
            "energy_loads",
            int(cur.lastrowid or 0),
            code=code,
            reading=reading["code"],
            category=category,
            kwh=format_scaled(kwh, 10),
        )
    return {
        "load": load_view(get_load(store, code)),
        "reading": reading_view(store, get_reading(store, str(reading["code"]))),
    }


def void_load(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    row = get_load(store, args.code)
    if row["status"] == "void":
        raise TransitionError(f"energy load {row['code']} is already void")
    reason = require_text(args.reason, "reason", max_len=500)
    with store.write(args.actor):
        store.conn.execute(
            "UPDATE energy_loads SET status = 'void'," " void_reason = ? WHERE id = ?",
            (reason, int(row["id"])),
        )
        _audit(
            store,
            args.actor,
            "load.void",
            "energy_loads",
            int(row["id"]),
            code=row["code"],
            reading=row["reading_code"],
            reason=reason,
        )
    return {"load": load_view(get_load(store, args.code))}


def list_loads(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    clauses: list[str] = []
    params: list[Any] = []
    if not args.include_void:
        clauses.append("l.status = 'recorded'")
    if args.reading:
        clauses.append("l.reading_id = ?")
        params.append(int(get_reading(store, args.reading)["id"]))
    if args.category:
        clauses.append("l.category = ?")
        params.append(args.category)
    where = (" WHERE " + " AND ".join(clauses)) if clauses else ""
    return {
        "loads": [
            load_view(row)
            for row in store.all(
                _LOAD_SELECT + where + " ORDER BY l.id",  # noqa: S608
                tuple(params),
            )
        ]
    }


def add_cycle(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    code = require_code(args.code)
    asset = get_asset(store, args.asset)
    if asset["kind"] != "battery":
        raise ValidationError(
            f"asset {asset['code']} is a {asset['kind']}; only a" " battery cycles"
        )
    if asset["status"] == "retired":
        raise TransitionError(f"battery {asset['code']} is retired; it takes no cycles")
    cycled_on = on_date(args)
    if cycled_on > date.today():
        raise ValidationError("cycle date must not be in the future")
    charged = _kwh(args.charged_kwh, "charged-kwh")
    discharged = _kwh(args.discharged_kwh, "discharged-kwh")
    if charged <= 0:
        raise ValidationError("charged-kwh must be positive")
    if discharged > charged:
        raise ValidationError(
            f"discharged {format_scaled(discharged, 10)} kWh passes"
            f" charged {format_scaled(charged, 10)} kWh; a battery"
            " returning more than it took is a meter error"
        )
    capacity = int(asset["capacity_deci_kwh"] or 0)
    if charged > capacity * 3:
        raise ValidationError(
            f"charged {format_scaled(charged, 10)} kWh in one cycle"
            f" record is over three times the battery's"
            f" {format_scaled(capacity, 10)} kWh capacity; split"
            " the record by day"
        )
    soc_start = parse_scaled(
        args.soc_start_pct, "soc-start-pct", 10, minimum=0, maximum=1000
    )
    soc_end = parse_scaled(args.soc_end_pct, "soc-end-pct", 10, minimum=0, maximum=1000)
    override = optional_text(args.override_reason, max_len=500)
    if capacity:
        expected_deci_pct = round((charged - discharged) * 1000 / capacity)
        actual_deci_pct = soc_end - soc_start
        if (
            abs(actual_deci_pct - expected_deci_pct) > SOC_TOLERANCE_POINTS * 10
            and not override
        ):
            raise ValidationError(
                f"state of charge moved"
                f" {format_scaled(actual_deci_pct, 10)} points but"
                f" net energy against the"
                f" {format_scaled(capacity, 10)} kWh capacity"
                f" expects {format_scaled(expected_deci_pct, 10)}"
                " points; state --override-reason for a"
                " recalibration or fix the figures"
            )
    with store.write(args.actor):
        try:
            cur = store.conn.execute(
                "INSERT INTO energy_battery_cycles (code, asset_id,"
                " cycled_on, charged_deci_kwh, discharged_deci_kwh,"
                " soc_start_deci_pct, soc_end_deci_pct,"
                " override_reason, notes, created_at)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    code,
                    int(asset["id"]),
                    cycled_on.isoformat(),
                    charged,
                    discharged,
                    soc_start,
                    soc_end,
                    override,
                    optional_text(args.notes),
                    now_iso(),
                ),
            )
        except sqlite3.IntegrityError as exc:
            raise conflict_or_validation(
                exc,
                f"battery cycle {code} already exists, or battery"
                f" {asset['code']} already has a live cycle on"
                f" {cycled_on.isoformat()}",
            ) from exc
        _audit(
            store,
            args.actor,
            "cycle.add",
            "energy_battery_cycles",
            int(cur.lastrowid or 0),
            code=code,
            asset=asset["code"],
            charged_kwh=format_scaled(charged, 10),
            discharged_kwh=format_scaled(discharged, 10),
        )
    return {"cycle": cycle_view(get_cycle(store, code))}


def void_cycle(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    row = get_cycle(store, args.code)
    if row["status"] == "void":
        raise TransitionError(f"battery cycle {row['code']} is already void")
    reason = require_text(args.reason, "reason", max_len=500)
    with store.write(args.actor):
        store.conn.execute(
            "UPDATE energy_battery_cycles SET status = 'void',"
            " void_reason = ? WHERE id = ?",
            (reason, int(row["id"])),
        )
        _audit(
            store,
            args.actor,
            "cycle.void",
            "energy_battery_cycles",
            int(row["id"]),
            code=row["code"],
            asset=row["asset_code"],
            reason=reason,
        )
    return {"cycle": cycle_view(get_cycle(store, args.code))}


def list_cycles(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    clauses: list[str] = []
    params: list[Any] = []
    if not args.include_void:
        clauses.append("c.status = 'recorded'")
    if args.asset:
        clauses.append("c.asset_id = ?")
        params.append(int(get_asset(store, args.asset)["id"]))
    where = (" WHERE " + " AND ".join(clauses)) if clauses else ""
    return {
        "cycles": [
            cycle_view(row)
            for row in store.all(
                _CYCLE_SELECT + where + " ORDER BY c.cycled_on, c.id",  # noqa: S608
                tuple(params),
            )
        ]
    }


def add_run(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    code = require_code(args.code)
    asset = get_asset(store, args.asset)
    if asset["kind"] != "generator":
        raise ValidationError(
            f"asset {asset['code']} is a {asset['kind']}; only a"
            " generator runs on fuel"
        )
    if asset["status"] == "retired":
        raise TransitionError(f"generator {asset['code']} is retired; it takes no runs")
    ran_on = on_date(args)
    if ran_on > date.today():
        raise ValidationError("run date must not be in the future")
    reason = require_choice(args.reason, "reason", RUN_REASONS)
    hours = parse_scaled(args.hours, "hours", 10, minimum=1, maximum=240)
    fuel = parse_scaled(args.fuel_l, "fuel-l", 10, minimum=0, maximum=1000000)
    generated = _kwh(args.generated_kwh, "generated-kwh")
    if generated > 0 and fuel <= 0:
        raise ValidationError(
            "a generator that made energy burned fuel; state the" " litres it burned"
        )
    capacity_kw = int(asset["capacity_deci_kw"])
    # deci-kW x deci-hours = centi-kWh; generated is deci-kWh.
    if generated * 10 > capacity_kw * hours:
        raise ValidationError(
            f"generated {format_scaled(generated, 10)} kWh in"
            f" {format_scaled(hours, 10)} hours passes the"
            f" {format_scaled(capacity_kw, 10)} kW rating of"
            f" {asset['code']}; the nameplate is not a suggestion"
        )
    with store.write(args.actor):
        try:
            cur = store.conn.execute(
                "INSERT INTO energy_generator_runs (code, asset_id,"
                " ran_on, reason, hours_deci, fuel_deci_l,"
                " generated_deci_kwh, notes, created_at)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    code,
                    int(asset["id"]),
                    ran_on.isoformat(),
                    reason,
                    hours,
                    fuel,
                    generated,
                    optional_text(args.notes),
                    now_iso(),
                ),
            )
        except sqlite3.IntegrityError as exc:
            raise conflict_or_validation(
                exc, f"generator run {code} already exists"
            ) from exc
        _audit(
            store,
            args.actor,
            "run.add",
            "energy_generator_runs",
            int(cur.lastrowid or 0),
            code=code,
            asset=asset["code"],
            reason=reason,
            generated_kwh=format_scaled(generated, 10),
        )
    return {"run": run_view(get_run(store, code))}


def void_run(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    row = get_run(store, args.code)
    if row["status"] == "void":
        raise TransitionError(f"generator run {row['code']} is already void")
    reason = require_text(args.reason, "reason", max_len=500)
    with store.write(args.actor):
        store.conn.execute(
            "UPDATE energy_generator_runs SET status = 'void',"
            " void_reason = ? WHERE id = ?",
            (reason, int(row["id"])),
        )
        _audit(
            store,
            args.actor,
            "run.void",
            "energy_generator_runs",
            int(row["id"]),
            code=row["code"],
            asset=row["asset_code"],
            reason=reason,
        )
    return {"run": run_view(get_run(store, args.code))}


def list_runs(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    clauses: list[str] = []
    params: list[Any] = []
    if not args.include_void:
        clauses.append("g.status = 'recorded'")
    if args.asset:
        clauses.append("g.asset_id = ?")
        params.append(int(get_asset(store, args.asset)["id"]))
    if args.reason:
        clauses.append("g.reason = ?")
        params.append(args.reason)
    where = (" WHERE " + " AND ".join(clauses)) if clauses else ""
    return {
        "runs": [
            run_view(row)
            for row in store.all(
                _RUN_SELECT + where + " ORDER BY g.ran_on, g.id",  # noqa: S608
                tuple(params),
            )
        ]
    }


def list_kinds(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    return {
        "asset_kinds": list(ASSET_KINDS),
        "generating_kinds": list(GENERATING_KINDS),
        "fuels": list(FUELS),
        "load_categories": list(LOAD_CATEGORIES),
        "run_reasons": list(RUN_REASONS),
        "max_period_days": MAX_PERIOD_DAYS,
        "balance_tolerance_pct": BALANCE_TOLERANCE_PCT,
        "soc_tolerance_points": SOC_TOLERANCE_POINTS,
        "efficiency_floor_pct": EFFICIENCY_FLOOR_PCT,
    }


def report(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    year: int | None = None
    if args.year:
        year = _int_field(args.year, "year", minimum=1900, maximum=2100)
    readings = [
        reading_view(store, row)
        for row in store.all(
            _READING_SELECT
            + " WHERE r.status = 'recorded'"
            + (" AND substr(r.period_start, 1, 4) = ?" if year else "")
            + " ORDER BY r.period_start, r.id",
            (str(year),) if year else (),
        )
    ]

    def total(field: str) -> int:
        return sum(parse_scaled(str(r[field]), field, 10) for r in readings)

    generated = total("generated_kwh")
    consumed = total("consumed_kwh")
    exported = total("exported_kwh")
    imported = total("imported_kwh")
    charged = total("battery_charged_kwh")
    discharged = total("battery_discharged_kwh")
    net_cents = sum(int(r["net_cost_cents"]) for r in readings)
    saving_cents = sum(int(r["saving_cents"]) for r in readings)
    peak = max(
        (parse_scaled(str(r["peak_demand_kw"]), "kw", 10) for r in readings),
        default=0,
    )
    load_rows = store.all(
        "SELECT l.category AS category, SUM(l.kwh_deci) AS total"  # noqa: S608
        " FROM energy_loads l JOIN energy_readings r"
        " ON r.id = l.reading_id"
        " WHERE l.status = 'recorded' AND r.status = 'recorded'"
        + (" AND substr(r.period_start, 1, 4) = ?" if year else "")
        + " GROUP BY l.category",
        (str(year),) if year else (),
    )
    load_totals = {str(row["category"]): int(row["total"] or 0) for row in load_rows}
    allocated = sum(load_totals.values())
    by_category = {
        category: {
            "kwh": format_scaled(load_totals.get(category, 0), 10),
            "pct_of_consumed": (
                percent(load_totals.get(category, 0), consumed) if consumed else None
            ),
        }
        for category in LOAD_CATEGORIES
    }
    cycles = [
        cycle_view(row)
        for row in store.all(
            _CYCLE_SELECT
            + " WHERE c.status = 'recorded'"
            + (" AND substr(c.cycled_on, 1, 4) = ?" if year else "")
            + " ORDER BY c.cycled_on, c.id",
            (str(year),) if year else (),
        )
    ]
    cycle_charged = sum(parse_scaled(str(c["charged_kwh"]), "kwh", 10) for c in cycles)
    cycle_discharged = sum(
        parse_scaled(str(c["discharged_kwh"]), "kwh", 10) for c in cycles
    )
    runs = [
        run_view(row)
        for row in store.all(
            _RUN_SELECT
            + " WHERE g.status = 'recorded'"
            + (" AND substr(g.ran_on, 1, 4) = ?" if year else "")
            + " ORDER BY g.ran_on, g.id",
            (str(year),) if year else (),
        )
    ]
    by_reason = {reason: 0 for reason in RUN_REASONS}
    for run in runs:
        by_reason[str(run["reason"])] += 1
    assets = [asset_view(row) for row in store.all(_ASSET_SELECT + " ORDER BY code")]
    by_kind = {kind: 0 for kind in ASSET_KINDS}
    for asset in assets:
        if asset["status"] == "active":
            by_kind[str(asset["kind"])] += 1
    return {
        "year": year,
        "readings": len(readings),
        "generated_kwh": format_scaled(generated, 10),
        "consumed_kwh": format_scaled(consumed, 10),
        "exported_kwh": format_scaled(exported, 10),
        "imported_kwh": format_scaled(imported, 10),
        "battery_charged_kwh": format_scaled(charged, 10),
        "battery_discharged_kwh": format_scaled(discharged, 10),
        "self_sufficiency_pct": (
            percent(max(0, consumed - imported), consumed) if consumed else None
        ),
        "self_consumption_pct": (
            percent(max(0, generated - exported), generated) if generated else None
        ),
        "peak_demand_kw": format_scaled(peak, 10),
        "net_cost_cents": net_cents,
        "net_cost": format_money(net_cents),
        "saving_cents": saving_cents,
        "saving": format_money(saving_cents),
        "allocated_kwh": format_scaled(allocated, 10),
        "allocated_pct": percent(allocated, consumed) if consumed else None,
        "loads_by_category": by_category,
        "refrigeration_pct_of_consumed": by_category["refrigeration"][
            "pct_of_consumed"
        ],
        "battery_cycles": len(cycles),
        "battery_round_trip_efficiency_pct": (
            percent(cycle_discharged, cycle_charged) if cycle_charged else None
        ),
        "generator_runs": len(runs),
        "generator_runs_by_reason": by_reason,
        "generator_fuel_l": format_scaled(
            sum(parse_scaled(str(r["fuel_l"]), "fuel", 10) for r in runs), 10
        ),
        "generator_hours": format_scaled(
            sum(parse_scaled(str(r["hours"]), "hours", 10) for r in runs), 10
        ),
        "active_assets_by_kind": by_kind,
    }


def register(sub: argparse._SubParsersAction[Any]) -> None:
    top = sub.add_parser(
        "energy", help="generation, storage, loads and tariff cost"
    ).add_subparsers(dest="energy_command", required=True)
    asset = top.add_parser("asset", help="energy assets").add_subparsers(
        dest="asset_command", required=True
    )
    p = asset.add_parser("add", help="catalogue an energy asset")
    p.add_argument("code")
    p.add_argument("--name", required=True)
    p.add_argument("--kind", required=True, choices=ASSET_KINDS)
    p.add_argument("--capacity-kw", required=True)
    p.add_argument("--capacity-kwh", help="battery only")
    p.add_argument("--max-charge-kw", help="battery only")
    p.add_argument("--max-discharge-kw", help="battery only")
    p.add_argument("--fuel", choices=FUELS, help="generator only")
    p.add_argument("--installed-on", help="YYYY-MM-DD")
    p.add_argument("--location")
    p.add_argument("--notes")
    p.set_defaults(handler=add_asset)
    p = asset.add_parser("show", help="one asset with cycles or runs")
    p.add_argument("code")
    p.set_defaults(handler=show_asset)
    p = asset.add_parser("list", help="list energy assets")
    p.add_argument("--kind", choices=ASSET_KINDS)
    p.add_argument("--status", choices=ASSET_STATUSES)
    p.set_defaults(handler=list_assets)
    p = asset.add_parser("maintain", help="take an asset into maintenance")
    p.add_argument("code")
    p.set_defaults(handler=maintain_asset)
    p = asset.add_parser("reactivate", help="return an asset to service")
    p.add_argument("code")
    p.set_defaults(handler=reactivate_asset)
    p = asset.add_parser("retire", help="retire an asset for good")
    p.add_argument("code")
    p.add_argument("--reason", required=True)
    p.set_defaults(handler=retire_asset)
    tariff = top.add_parser("tariff", help="grid tariffs").add_subparsers(
        dest="tariff_command", required=True
    )
    p = tariff.add_parser("add", help="state a grid tariff")
    p.add_argument("code")
    p.add_argument("--name", required=True)
    p.add_argument("--effective-from", required=True, help="YYYY-MM-DD")
    p.add_argument("--base-rate-cents-per-kwh", required=True)
    p.add_argument("--tier-threshold-kwh")
    p.add_argument("--tier-rate-cents-per-kwh")
    p.add_argument("--export-rate-cents-per-kwh", required=True)
    p.add_argument("--demand-rate-cents-per-kw", required=True)
    p.add_argument("--allow-export-above-import", action="store_true")
    p.add_argument("--notes")
    p.set_defaults(handler=add_tariff)
    p = tariff.add_parser("list", help="list tariffs")
    p.set_defaults(handler=list_tariffs)
    reading = top.add_parser("reading", help="period meter readings").add_subparsers(
        dest="reading_command", required=True
    )
    p = reading.add_parser("add", help="record a period reading")
    p.add_argument("code")
    p.add_argument("--tariff", required=True)
    p.add_argument("--period-start", required=True, help="YYYY-MM-DD")
    p.add_argument("--period-end", required=True, help="YYYY-MM-DD")
    p.add_argument("--generated-kwh", required=True)
    p.add_argument("--consumed-kwh", required=True)
    p.add_argument("--exported-kwh", required=True)
    p.add_argument("--imported-kwh", required=True)
    p.add_argument("--battery-charged-kwh")
    p.add_argument("--battery-discharged-kwh")
    p.add_argument("--peak-demand-kw")
    p.add_argument("--override-reason")
    p.add_argument("--notes")
    p.set_defaults(handler=add_reading)
    p = reading.add_parser("show", help="one reading with its loads")
    p.add_argument("code")
    p.set_defaults(handler=show_reading)
    p = reading.add_parser("list", help="list readings")
    p.add_argument("--year")
    p.add_argument("--include-void", action="store_true")
    p.set_defaults(handler=list_readings)
    p = reading.add_parser("void", help="void a mistaken reading")
    p.add_argument("code")
    p.add_argument("--reason", required=True)
    p.set_defaults(handler=void_reading)
    load = top.add_parser("load", help="load allocations").add_subparsers(
        dest="load_command", required=True
    )
    p = load.add_parser("add", help="allocate consumption to a load")
    p.add_argument("code")
    p.add_argument("--reading", required=True)
    p.add_argument("--category", required=True, choices=LOAD_CATEGORIES)
    p.add_argument("--kwh", required=True)
    p.add_argument("--notes")
    p.set_defaults(handler=add_load)
    p = load.add_parser("list", help="list load allocations")
    p.add_argument("--reading")
    p.add_argument("--category", choices=LOAD_CATEGORIES)
    p.add_argument("--include-void", action="store_true")
    p.set_defaults(handler=list_loads)
    p = load.add_parser("void", help="void a mistaken allocation")
    p.add_argument("code")
    p.add_argument("--reason", required=True)
    p.set_defaults(handler=void_load)
    cycle = top.add_parser("cycle", help="battery cycles").add_subparsers(
        dest="cycle_command", required=True
    )
    p = cycle.add_parser("add", help="record a battery cycle")
    p.add_argument("code")
    p.add_argument("--asset", required=True)
    p.add_argument("--charged-kwh", required=True)
    p.add_argument("--discharged-kwh", required=True)
    p.add_argument("--soc-start-pct", required=True)
    p.add_argument("--soc-end-pct", required=True)
    p.add_argument("--override-reason")
    p.add_argument("--on", help="cycled YYYY-MM-DD")
    p.add_argument("--notes")
    p.set_defaults(handler=add_cycle)
    p = cycle.add_parser("list", help="list battery cycles")
    p.add_argument("--asset")
    p.add_argument("--include-void", action="store_true")
    p.set_defaults(handler=list_cycles)
    p = cycle.add_parser("void", help="void a mistaken cycle")
    p.add_argument("code")
    p.add_argument("--reason", required=True)
    p.set_defaults(handler=void_cycle)
    run = top.add_parser("run", help="generator runs").add_subparsers(
        dest="run_command", required=True
    )
    p = run.add_parser("add", help="record a generator run")
    p.add_argument("code")
    p.add_argument("--asset", required=True)
    p.add_argument("--reason", required=True, choices=RUN_REASONS)
    p.add_argument("--hours", required=True)
    p.add_argument("--fuel-l", required=True)
    p.add_argument("--generated-kwh", required=True)
    p.add_argument("--on", help="ran YYYY-MM-DD")
    p.add_argument("--notes")
    p.set_defaults(handler=add_run)
    p = run.add_parser("list", help="list generator runs")
    p.add_argument("--asset")
    p.add_argument("--reason", choices=RUN_REASONS)
    p.add_argument("--include-void", action="store_true")
    p.set_defaults(handler=list_runs)
    p = run.add_parser("void", help="void a mistaken run")
    p.add_argument("code")
    p.add_argument("--reason", required=True)
    p.set_defaults(handler=void_run)
    p = top.add_parser("kinds", help="asset kinds, loads and tolerances")
    p.set_defaults(handler=list_kinds)
    p = top.add_parser("report", help="energy summary")
    p.add_argument("--year")
    p.set_defaults(handler=report)
