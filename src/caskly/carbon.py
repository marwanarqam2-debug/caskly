"""Carbon accounting: scopes, factors, offsets and targets.

Buyers and certifiers ask a winery for its footprint per bottle,
and the number is only credible if the bookkeeping holds:

* every emission entry names a factor from a fixed catalogue --
  scope (1 direct, 2 purchased energy, 3 value chain), unit and
  kg CO2e per unit -- so two entries in the same category are
  always computed the same way, and a factor change is a code
  change with a changelog, not a quiet edit;
* quantities and factors are stored scaled (x1000) and the
  product is rounded half-up to whole grams of CO2e, so totals
  are exact integers that reconcile entry by entry;
* an inventory year is open, then closed: entries land only
  while open, closing needs at least one entry and the bottles
  produced that year (the intensity denominator), and a closed
  year is frozen -- corrections belong in the next inventory,
  restated, not edited into history;
* offsets are credits with a registry serial and vintage year:
  purchased, then retired against a closed inventory, never
  retired twice and never more than purchased, and retirement
  cannot exceed the year's gross footprint -- a winery can
  report net zero, not net negative by buying paper;
* a reduction target pins a baseline closed year and a percent
  by a target year; progress compares gross footprints, so
  offsets cannot masquerade as reductions.
"""

from __future__ import annotations

import argparse
import sqlite3
from typing import Any

from caskly.common import entity_auditor, on_date
from caskly.errors import (
    ConflictError,
    NotFoundError,
    TransitionError,
    ValidationError,
    conflict_or_validation,
)
from caskly.store import Store
from caskly.values import (
    format_money,
    format_scaled,
    now_iso,
    optional_text,
    parse_money,
    parse_scaled,
    percent,
    require_choice,
    require_code,
    require_int,
    require_text,
)

SCALE = 1000  # quantities and kg-per-unit factors, x1000
GRAMS = 1000  # stored footprint unit: grams CO2e

# factor -> (scope, category, unit, kg CO2e per unit x1000)
FACTORS: dict[str, tuple[int, str, str, int]] = {
    "diesel_litre": (1, "fuel", "litre", 2680),
    "petrol_litre": (1, "fuel", "litre", 2310),
    "lpg_kg": (1, "fuel", "kg", 2990),
    "natural_gas_kwh": (1, "fuel", "kWh", 183),
    "refrigerant_kg": (1, "refrigerant", "kg", 1430000),
    "grid_electricity_kwh": (2, "electricity", "kWh", 207),
    "renewable_electricity_kwh": (2, "electricity", "kWh", 11),
    "glass_bottle": (3, "packaging", "bottle", 400),
    "aluminium_closure": (3, "packaging", "closure", 25),
    "natural_cork": (3, "packaging", "cork", 8),
    "cardboard_case": (3, "packaging", "case", 900),
    "fertiliser_kg_n": (3, "vineyard_inputs", "kg N", 6700),
    "pesticide_kg": (3, "vineyard_inputs", "kg", 12000),
    "freight_tonne_km": (3, "freight", "t-km", 104),
    "air_freight_tonne_km": (3, "freight", "t-km", 602),
    "waste_landfill_kg": (3, "waste", "kg", 467),
    "water_m3": (3, "water", "m3", 344),
}
SCOPES = (1, 2, 3)
YEAR_STATUSES = ("open", "closed")
CREDIT_STATUSES = ("purchased", "retired")

_audit = entity_auditor("carbon")


def co2e_grams(factor: str, quantity_scaled: int) -> int:
    """Grams CO2e for a scaled quantity under a catalogue factor.

    quantity (x1000) * kg-per-unit (x1000) gives micro-kg; divide
    by 1000 for grams, rounding half up so the stored integer is
    the nearest gram and entries sum exactly to the year total.
    """
    _scope, _category, _unit, kg_per_unit = FACTORS[factor]
    micro_kg = quantity_scaled * kg_per_unit
    return (micro_kg + 500) // GRAMS


def get_year(store: Store, ref: str) -> sqlite3.Row:
    row = store.one(
        "SELECT * FROM carbon_years WHERE code = ? COLLATE NOCASE OR id = ?",
        (ref, int(ref) if ref.isdigit() else -1),
    )
    if row is None:
        raise NotFoundError(f"no carbon inventory year {ref!r}")
    return row


def get_credit(store: Store, ref: str) -> sqlite3.Row:
    row = store.one(
        "SELECT * FROM carbon_credits WHERE code = ? COLLATE NOCASE OR id = ?",
        (ref, int(ref) if ref.isdigit() else -1),
    )
    if row is None:
        raise NotFoundError(f"no carbon credit {ref!r}")
    return row


def _gross_grams(store: Store, year_id: int) -> int:
    return int(
        store.scalar(
            "SELECT COALESCE(SUM(co2e_grams), 0) FROM carbon_entries"
            " WHERE year_id = ?",
            (year_id,),
        )
        or 0
    )


def _retired_grams(store: Store, year_id: int) -> int:
    return int(
        store.scalar(
            "SELECT COALESCE(SUM(retired_grams), 0) FROM carbon_credits"
            " WHERE retired_year_id = ?",
            (year_id,),
        )
        or 0
    )


def _kg(grams: int) -> str:
    return format_scaled(grams, GRAMS)


def year_view(store: Store, year: sqlite3.Row) -> dict[str, Any]:
    gross = _gross_grams(store, int(year["id"]))
    retired = _retired_grams(store, int(year["id"]))
    bottles = int(year["bottles_produced"])
    by_scope: dict[str, Any] = {}
    for scope in SCOPES:
        grams = int(
            store.scalar(
                "SELECT COALESCE(SUM(co2e_grams), 0) FROM carbon_entries"
                " WHERE year_id = ? AND scope = ?",
                (year["id"], scope),
            )
            or 0
        )
        by_scope[f"scope_{scope}"] = {
            "kg_co2e": _kg(grams),
            "grams": grams,
            "share_percent": percent(grams, gross),
        }
    return {
        "id": int(year["id"]),
        "code": year["code"],
        "year": int(year["year"]),
        "status": year["status"],
        "bottles_produced": bottles,
        "entries": int(
            store.scalar(
                "SELECT COUNT(*) FROM carbon_entries WHERE year_id = ?",
                (year["id"],),
            )
            or 0
        ),
        "gross_kg_co2e": _kg(gross),
        "gross_grams": gross,
        "retired_kg_co2e": _kg(retired),
        "net_kg_co2e": _kg(gross - retired),
        "net_grams": gross - retired,
        "kg_per_bottle": (format_scaled(gross // bottles, GRAMS) if bottles else None),
        "by_scope": by_scope,
        "closed_on": year["closed_on"],
        "notes": year["notes"],
    }


def credit_view(row: sqlite3.Row) -> dict[str, Any]:
    purchased = int(row["purchased_grams"])
    retired = int(row["retired_grams"])
    return {
        "id": int(row["id"]),
        "code": row["code"],
        "registry": row["registry"],
        "serial": row["serial"],
        "vintage_year": int(row["vintage_year"]),
        "project": row["project"],
        "status": row["status"],
        "purchased_kg_co2e": _kg(purchased),
        "retired_kg_co2e": _kg(retired),
        "available_kg_co2e": _kg(purchased - retired),
        "cost": format_money(int(row["cost_cents"])),
        "cost_cents": int(row["cost_cents"]),
        "retired_year_id": row["retired_year_id"],
        "purchased_on": row["purchased_on"],
    }


def year_add(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    code = require_code(args.code)
    year = require_int(args.year, "year", minimum=2000, maximum=2100)
    with store.write(args.actor):
        clash = store.one("SELECT code FROM carbon_years WHERE year = ?", (year,))
        if clash is not None:
            raise ConflictError(
                f"inventory year {year} already exists as {clash['code']};"
                " one inventory per calendar year"
            )
        try:
            store.conn.execute(
                "INSERT INTO carbon_years (code, year, status, notes,"
                " actor, created_at) VALUES (?, ?, 'open', ?, ?, ?)",
                (code, year, optional_text(args.notes), args.actor, now_iso()),
            )
        except sqlite3.IntegrityError as exc:
            raise conflict_or_validation(
                exc, f"carbon year {code!r} already exists"
            ) from exc
        row = get_year(store, code)
        _audit(
            store,
            args.actor,
            "year_add",
            "carbon_years",
            int(row["id"]),
            code=code,
            year=year,
        )
    return {"carbon_year": year_view(store, get_year(store, code))}


def entry_add(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    factor = require_choice(args.factor, "factor", tuple(FACTORS))
    quantity = parse_scaled(args.quantity, "quantity", SCALE, minimum=1)
    scope, category, unit, _kg_per_unit = FACTORS[factor]
    grams = co2e_grams(factor, quantity)
    on = on_date(args)
    with store.write(args.actor):
        year = get_year(store, args.year)
        if year["status"] != "open":
            raise TransitionError(
                f"inventory {year['code']} is closed; its entries are frozen"
            )
        if on.year != int(year["year"]):
            raise ValidationError(
                f"entry date {on.isoformat()} is not in inventory"
                f" year {year['year']}"
            )
        store.conn.execute(
            "INSERT INTO carbon_entries (year_id, factor, scope, category,"
            " quantity_scaled, co2e_grams, source, entered_on, actor,"
            " created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                year["id"],
                factor,
                scope,
                category,
                quantity,
                grams,
                optional_text(args.source),
                on.isoformat(),
                args.actor,
                now_iso(),
            ),
        )
        _audit(
            store,
            args.actor,
            "entry_add",
            "carbon_years",
            int(year["id"]),
            factor=factor,
            quantity=format_scaled(quantity, SCALE),
            kg_co2e=_kg(grams),
        )
    return {
        "carbon_year": year_view(store, get_year(store, args.year)),
        "entry": {
            "factor": factor,
            "scope": scope,
            "category": category,
            "quantity": format_scaled(quantity, SCALE),
            "unit": unit,
            "kg_co2e": _kg(grams),
            "entered_on": on.isoformat(),
        },
    }


def year_close(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    bottles = require_int(
        args.bottles_produced, "bottles-produced", minimum=1, maximum=100000000
    )
    on = on_date(args)
    with store.write(args.actor):
        year = get_year(store, args.code)
        if year["status"] != "open":
            raise TransitionError(
                f"inventory {year['code']} is already {year['status']}"
            )
        entries = int(
            store.scalar(
                "SELECT COUNT(*) FROM carbon_entries WHERE year_id = ?",
                (year["id"],),
            )
            or 0
        )
        if not entries:
            raise TransitionError(
                f"inventory {year['code']} has no entries; an empty"
                " footprint is not a closed inventory"
            )
        store.conn.execute(
            "UPDATE carbon_years SET status = 'closed',"
            " bottles_produced = ?, closed_on = ? WHERE id = ?",
            (bottles, on.isoformat(), year["id"]),
        )
        _audit(
            store,
            args.actor,
            "year_close",
            "carbon_years",
            int(year["id"]),
            code=year["code"],
            bottles=bottles,
            gross_kg=_kg(_gross_grams(store, int(year["id"]))),
        )
    return {"carbon_year": year_view(store, get_year(store, args.code))}


def credit_add(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    code = require_code(args.code)
    registry = require_text(args.registry, "registry")
    serial = require_text(args.serial, "serial")
    vintage = require_int(args.vintage_year, "vintage-year", minimum=2000, maximum=2100)
    kg = parse_scaled(args.kg, "kg", SCALE, minimum=1)
    cost = parse_money(args.cost, "cost")
    if cost < 0:
        raise ValidationError("cost must not be negative")
    on = on_date(args)
    with store.write(args.actor):
        clash = store.one(
            "SELECT code FROM carbon_credits WHERE registry = ?"
            " COLLATE NOCASE AND serial = ? COLLATE NOCASE",
            (registry, serial),
        )
        if clash is not None:
            raise ConflictError(
                f"credit serial {serial!r} at {registry} is already"
                f" recorded as {clash['code']}; a serial is bought once"
            )
        try:
            store.conn.execute(
                "INSERT INTO carbon_credits (code, registry, serial,"
                " vintage_year, project, status, purchased_grams,"
                " cost_cents, purchased_on, actor, created_at)"
                " VALUES (?, ?, ?, ?, ?, 'purchased', ?, ?, ?, ?, ?)",
                (
                    code,
                    registry,
                    serial,
                    vintage,
                    optional_text(args.project),
                    kg,  # scaled kg x1000 is grams
                    cost,
                    on.isoformat(),
                    args.actor,
                    now_iso(),
                ),
            )
        except sqlite3.IntegrityError as exc:
            raise conflict_or_validation(
                exc, f"carbon credit {code!r} already exists"
            ) from exc
        row = get_credit(store, code)
        _audit(
            store,
            args.actor,
            "credit_add",
            "carbon_credits",
            int(row["id"]),
            code=code,
            kg=_kg(kg),
        )
    return {"credit": credit_view(get_credit(store, code))}


def credit_retire(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    kg = parse_scaled(args.kg, "kg", SCALE, minimum=1)
    with store.write(args.actor):
        credit = get_credit(store, args.code)
        year = get_year(store, args.year)
        if year["status"] != "closed":
            raise TransitionError(
                f"inventory {year['code']} is {year['status']}; credits"
                " retire against a closed footprint"
            )
        if int(credit["vintage_year"]) > int(year["year"]):
            raise ValidationError(
                f"credit vintage {credit['vintage_year']} postdates"
                f" inventory year {year['year']}"
            )
        if credit["retired_year_id"] is not None and int(
            credit["retired_year_id"]
        ) != int(year["id"]):
            raise ConflictError(
                f"credit {credit['code']} already retires against"
                " another inventory; one credit, one year, so the"
                " retirement ledger reconciles"
            )
        available = int(credit["purchased_grams"]) - int(credit["retired_grams"])
        if kg > available:
            raise ConflictError(
                f"credit {credit['code']} has {_kg(available)} kg"
                f" available; cannot retire {_kg(kg)} kg"
            )
        gross = _gross_grams(store, int(year["id"]))
        already = _retired_grams(store, int(year["id"]))
        if already + kg > gross:
            raise ConflictError(
                f"retiring {_kg(kg)} kg would exceed the"
                f" {_kg(gross)} kg gross footprint of {year['code']}"
                f" ({_kg(already)} kg already retired); net zero is"
                " the floor"
            )
        retired_total = int(credit["retired_grams"]) + kg
        status = (
            "retired"
            if retired_total == int(credit["purchased_grams"])
            else "purchased"
        )
        store.conn.execute(
            "UPDATE carbon_credits SET retired_grams = ?, status = ?,"
            " retired_year_id = ? WHERE id = ?",
            (retired_total, status, year["id"], credit["id"]),
        )
        _audit(
            store,
            args.actor,
            "credit_retire",
            "carbon_credits",
            int(credit["id"]),
            code=credit["code"],
            year=year["code"],
            kg=_kg(kg),
        )
    return {
        "credit": credit_view(get_credit(store, args.code)),
        "carbon_year": year_view(store, get_year(store, args.year)),
    }


def target_set(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    reduction = require_int(
        args.reduction_percent, "reduction-percent", minimum=1, maximum=100
    )
    target_year = require_int(
        args.target_year, "target-year", minimum=2000, maximum=2100
    )
    with store.write(args.actor):
        baseline = get_year(store, args.baseline)
        if baseline["status"] != "closed":
            raise TransitionError(
                f"baseline {baseline['code']} is {baseline['status']};"
                " a target pins a closed baseline"
            )
        if target_year <= int(baseline["year"]):
            raise ValidationError("target year must be after the baseline year")
        existing = store.one("SELECT id FROM carbon_targets LIMIT 1")
        if existing is not None:
            store.conn.execute(
                "UPDATE carbon_targets SET baseline_year_id = ?,"
                " reduction_percent = ?, target_year = ?, actor = ?,"
                " created_at = ? WHERE id = ?",
                (
                    baseline["id"],
                    reduction,
                    target_year,
                    args.actor,
                    now_iso(),
                    existing["id"],
                ),
            )
            target_id = int(existing["id"])
        else:
            cursor = store.conn.execute(
                "INSERT INTO carbon_targets (baseline_year_id,"
                " reduction_percent, target_year, actor, created_at)"
                " VALUES (?, ?, ?, ?, ?)",
                (baseline["id"], reduction, target_year, args.actor, now_iso()),
            )
            target_id = int(cursor.lastrowid or 0)
        _audit(
            store,
            args.actor,
            "target_set",
            "carbon_targets",
            target_id,
            baseline=baseline["code"],
            reduction_percent=reduction,
            target_year=target_year,
        )
    return report(store, args)


def factors(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    rows = [
        {
            "factor": name,
            "scope": scope,
            "category": category,
            "unit": unit,
            "kg_co2e_per_unit": format_scaled(kg_per_unit, SCALE),
        }
        for name, (scope, category, unit, kg_per_unit) in FACTORS.items()
    ]
    return {"factors": rows, "count": len(rows)}


def show(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    year = get_year(store, args.code)
    entries = [
        {
            "factor": row["factor"],
            "scope": int(row["scope"]),
            "category": row["category"],
            "quantity": format_scaled(int(row["quantity_scaled"]), SCALE),
            "unit": FACTORS[str(row["factor"])][2],
            "kg_co2e": _kg(int(row["co2e_grams"])),
            "source": row["source"],
            "entered_on": row["entered_on"],
        }
        for row in store.all(
            "SELECT * FROM carbon_entries WHERE year_id = ?"
            " ORDER BY scope, category, id",
            (year["id"],),
        )
    ]
    categories: dict[str, Any] = {}
    for row in store.all(
        "SELECT category, SUM(co2e_grams) AS grams FROM carbon_entries"
        " WHERE year_id = ? GROUP BY category ORDER BY grams DESC",
        (year["id"],),
    ):
        categories[str(row["category"])] = _kg(int(row["grams"] or 0))
    return {
        "carbon_year": year_view(store, year),
        "entries": entries,
        "by_category_kg": categories,
    }


def year_list(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    sql = "SELECT * FROM carbon_years WHERE 1 = 1"
    params: list[Any] = []
    if args.status:
        sql += " AND status = ?"
        params.append(require_choice(args.status, "status", YEAR_STATUSES))
    rows = store.all(sql + " ORDER BY year", tuple(params))
    views = [year_view(store, row) for row in rows]
    return {"carbon_years": views, "count": len(views)}


def credit_list(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    sql = "SELECT * FROM carbon_credits WHERE 1 = 1"
    params: list[Any] = []
    if args.status:
        sql += " AND status = ?"
        params.append(require_choice(args.status, "status", CREDIT_STATUSES))
    rows = store.all(sql + " ORDER BY purchased_on, code", tuple(params))
    views = [credit_view(row) for row in rows]
    return {"credits": views, "count": len(views)}


def report(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    years = store.all("SELECT * FROM carbon_years ORDER BY year")
    views = [year_view(store, row) for row in years]
    closed = [v for v in views if v["status"] == "closed"]
    credits = [
        credit_view(r)
        for r in store.all("SELECT * FROM carbon_credits ORDER BY purchased_on, code")
    ]
    target_view: dict[str, Any] | None = None
    target = store.one("SELECT * FROM carbon_targets LIMIT 1")
    if target is not None:
        baseline = store.one(
            "SELECT * FROM carbon_years WHERE id = ?",
            (target["baseline_year_id"],),
        )
        if baseline is not None:
            base_gross = _gross_grams(store, int(baseline["id"]))
            goal = base_gross * (100 - int(target["reduction_percent"])) // 100
            latest = closed[-1] if closed else None
            target_view = {
                "baseline_code": baseline["code"],
                "baseline_year": int(baseline["year"]),
                "baseline_gross_kg": _kg(base_gross),
                "reduction_percent": int(target["reduction_percent"]),
                "target_year": int(target["target_year"]),
                "goal_gross_kg": _kg(goal),
                "latest_closed_code": latest["code"] if latest else None,
                "latest_gross_kg": latest["gross_kg_co2e"] if latest else None,
                "reduction_achieved_percent": (
                    percent(base_gross - int(latest["gross_grams"]), base_gross)
                    if latest
                    else None
                ),
                "on_track": (
                    bool(int(latest["gross_grams"]) <= goal) if latest else None
                ),
            }
    return {
        "years": len(views),
        "closed_years": len(closed),
        "open_years": [v["code"] for v in views if v["status"] == "open"],
        "latest_closed": closed[-1] if closed else None,
        "credits_purchased_kg": _kg(
            sum(
                int(r["purchased_grams"])
                for r in store.all("SELECT purchased_grams FROM carbon_credits")
            )
        ),
        "credits_available_kg": _kg(
            sum(
                int(r["purchased_grams"]) - int(r["retired_grams"])
                for r in store.all(
                    "SELECT purchased_grams, retired_grams FROM carbon_credits"
                )
            )
        ),
        "credits_cost": format_money(sum(c["cost_cents"] for c in credits)),
        "target": target_view,
        "history": [
            {
                "code": v["code"],
                "year": v["year"],
                "status": v["status"],
                "gross_kg_co2e": v["gross_kg_co2e"],
                "net_kg_co2e": v["net_kg_co2e"],
                "kg_per_bottle": v["kg_per_bottle"],
            }
            for v in views
        ],
    }


def register(sub: argparse._SubParsersAction[Any]) -> None:
    carbon = sub.add_parser(
        "carbon", help="carbon accounting, offsets and targets"
    ).add_subparsers(dest="carbon_command", required=True)

    p = carbon.add_parser("year-add", help="open an inventory year")
    p.add_argument("code")
    p.add_argument("--year", type=int, required=True)
    p.add_argument("--notes")
    p.set_defaults(handler=year_add)

    p = carbon.add_parser("entry-add", help="record an emission entry")
    p.add_argument("--year", required=True)
    p.add_argument("--factor", required=True, choices=tuple(FACTORS))
    p.add_argument("--quantity", required=True)
    p.add_argument("--source")
    p.add_argument("--on")
    p.set_defaults(handler=entry_add)

    p = carbon.add_parser("year-close", help="close an inventory year")
    p.add_argument("code")
    p.add_argument("--bottles-produced", type=int, required=True)
    p.add_argument("--on")
    p.set_defaults(handler=year_close)

    p = carbon.add_parser("credit-add", help="record purchased credits")
    p.add_argument("code")
    p.add_argument("--registry", required=True)
    p.add_argument("--serial", required=True)
    p.add_argument("--vintage-year", type=int, required=True)
    p.add_argument("--project")
    p.add_argument("--kg", required=True)
    p.add_argument("--cost", required=True)
    p.add_argument("--on")
    p.set_defaults(handler=credit_add)

    p = carbon.add_parser("credit-retire", help="retire credits")
    p.add_argument("code")
    p.add_argument("--year", required=True)
    p.add_argument("--kg", required=True)
    p.set_defaults(handler=credit_retire)

    p = carbon.add_parser("target-set", help="set a reduction target")
    p.add_argument("--baseline", required=True)
    p.add_argument("--reduction-percent", type=int, required=True)
    p.add_argument("--target-year", type=int, required=True)
    p.set_defaults(handler=target_set)

    p = carbon.add_parser("factors", help="the emission factor catalogue")
    p.set_defaults(handler=factors)

    p = carbon.add_parser("show", help="show one inventory year")
    p.add_argument("code")
    p.set_defaults(handler=show)

    p = carbon.add_parser("list", help="list inventory years")
    p.add_argument("--status")
    p.set_defaults(handler=year_list)

    p = carbon.add_parser("credits", help="list offset credits")
    p.add_argument("--status")
    p.set_defaults(handler=credit_list)

    p = carbon.add_parser("report", help="footprint and target summary")
    p.set_defaults(handler=report)
