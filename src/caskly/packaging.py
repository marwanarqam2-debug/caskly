"""Packaging and EPR: what every bottle puts on the market.

Extended producer responsibility turns packaging from a purchasing
detail into a declared, fee-bearing quantity: each market charges
by material weight placed on it, modulates the fee by recycled
content, and audits the declaration against what was sold. A
winery that cannot say, per format, how many grams of glass,
aluminium, paper and card ride on every bottle will guess its
fees and fail its audit. This module keeps the arithmetic exact:

* A packaging spec is one format (bottle size, case size) with a
  bill of components -- bottle, closure, label, capsule, case,
  divider, tape, pallet wrap -- each weighed in milligrams per
  bottle-equivalent, so a 900 g case of twelve is 75,000 mg a
  bottle and the per-unit total is a plain sum. Each component
  names its material, its recycled content and whether the
  material stream actually recycles it.
* Fee rates are market, year and material specific, in cents per
  kilogram, with the modulation written on the rate: at or past
  the recycled-content threshold the fee earns the bonus percent
  off; below a quarter recycled it pays the malus percent on.
  Rates are data, not code, because legislatures move them.
* A declaration places a stated number of units of one spec on
  one market over one period. Its lines snapshot weight and fee
  per material at declaration time, so a later rate change never
  rewrites a filed period. Overlapping declarations for the same
  spec and market are refused -- the same bottle cannot be
  placed twice -- and a declaration moves draft to submitted to
  paid, never backwards.
* Lightweighting is compared, not asserted: two specs of the
  same format are priced side by side at a market's rates for a
  stated volume, so a 420 g bottle against a 550 g bottle shows
  its fee saving and its recycled-content change in one view.
* The report totals kilograms and fees by market and material,
  the weighted recycled content, grams per unit, and any active
  spec a market has no rate for -- the gap that would silently
  under-declare.
"""

from __future__ import annotations

import argparse
import sqlite3
from typing import Any

from caskly.common import by_code, entity_auditor, insert_row, int_field
from caskly.errors import TransitionError, ValidationError, conflict_or_validation
from caskly.store import Store, row_dict
from caskly.values import (
    format_money,
    format_scaled,
    now_iso,
    optional_text,
    parse_date,
    parse_money,
    parse_scaled,
    percent,
    require_choice,
    require_code,
)

COMPONENTS = (
    "bottle",
    "closure",
    "label",
    "capsule",
    "case",
    "divider",
    "tape",
    "pallet-wrap",
    "other",
)
MATERIALS = (
    "glass",
    "aluminium",
    "steel",
    "cork",
    "paper",
    "cardboard",
    "plastic",
    "wood",
    "other",
)
MARKETS = ("EU", "UK", "US", "CA", "AU", "JP", "domestic")
SPEC_STATUSES = ("draft", "active", "retired")
DECLARATION_STATUSES = ("draft", "submitted", "paid")
# Below this weighted recycled share a material pays the malus.
MALUS_BELOW_DECI_PCT = 250
DEFAULT_BONUS_THRESHOLD_DECI_PCT = 500

_audit = entity_auditor("packaging")


def _check(condition: bool, message: str) -> None:
    if not condition:
        raise ValidationError(message)


def modulated_fee_cents(
    weight_mg: int,
    rate_cents_per_kg: int,
    recycled_deci_pct: int,
    *,
    bonus_pct: int,
    malus_pct: int,
    threshold_deci_pct: int = DEFAULT_BONUS_THRESHOLD_DECI_PCT,
) -> int:
    """One material line's fee, exact integer arithmetic.

    Base fee is kilograms times the rate (milligrams over a
    million), modulated by the recycled-content band, rounded
    half-up once at the end so lines reconcile to the cent.
    """
    if recycled_deci_pct >= threshold_deci_pct:
        factor = 100 - bonus_pct
    elif recycled_deci_pct < MALUS_BELOW_DECI_PCT:
        factor = 100 + malus_pct
    else:
        factor = 100
    numerator = weight_mg * rate_cents_per_kg * factor
    denominator = 1_000_000 * 100
    return (2 * numerator + denominator) // (2 * denominator)


def get_spec(store: Store, ref: str) -> sqlite3.Row:
    return by_code(store, "packaging_specs", ref, "packaging spec")


def _components(store: Store, spec_id: int) -> list[sqlite3.Row]:
    return store.all(
        "SELECT * FROM packaging_components WHERE spec_id = ?"
        " ORDER BY component, id",
        (spec_id,),
    )


def _material_totals(store: Store, spec_id: int) -> dict[str, dict[str, int]]:
    """Per-material milligrams per unit and weighted recycled share."""
    totals: dict[str, dict[str, int]] = {}
    for row in _components(store, spec_id):
        entry = totals.setdefault(
            str(row["material"]), {"mg": 0, "recycled_mg_deci": 0}
        )
        entry["mg"] += int(row["weight_mg"])
        entry["recycled_mg_deci"] += int(row["weight_mg"]) * int(
            row["recycled_deci_pct"]
        )
    for entry in totals.values():
        entry["recycled_deci_pct"] = (
            entry["recycled_mg_deci"] // entry["mg"] if entry["mg"] else 0
        )
    return totals


def spec_view(store: Store, row: sqlite3.Row) -> dict[str, Any]:
    data = row_dict(row) or {}
    totals = _material_totals(store, int(row["id"]))
    total_mg = sum(e["mg"] for e in totals.values())
    recycled = sum(e["recycled_mg_deci"] for e in totals.values())
    data["grams_per_unit"] = format_scaled(total_mg, 1000)
    data["recycled_pct"] = format_scaled(recycled // total_mg, 10) if total_mg else "0"
    data["materials"] = {
        material: {
            "grams_per_unit": format_scaled(entry["mg"], 1000),
            "recycled_pct": format_scaled(entry["recycled_deci_pct"], 10),
        }
        for material, entry in sorted(totals.items())
    }
    flags: list[str] = []
    if row["status"] == "draft" and not totals:
        flags.append("no-components")
    if total_mg and recycled // total_mg < MALUS_BELOW_DECI_PCT:
        flags.append("low-recycled-content")
    data["flags"] = flags
    return data


def add_spec(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    code = require_code(args.code)
    format_ml = int_field(args.format_ml, "format-ml", minimum=50, maximum=15000)
    per_case = int_field(
        args.bottles_per_case, "bottles-per-case", minimum=1, maximum=48
    )
    with store.write(args.actor):
        try:
            spec_id = insert_row(
                store,
                "packaging_specs",
                code=code,
                format_ml=format_ml,
                bottles_per_case=per_case,
                notes=optional_text(args.notes),
                created_at=now_iso(),
            )
        except sqlite3.IntegrityError as exc:
            raise conflict_or_validation(
                exc, f"packaging spec {code} already exists"
            ) from exc
        _audit(store, args.actor, "spec_add", "packaging_specs", spec_id, code=code)
    return {"spec": spec_view(store, get_spec(store, code))}


def add_component(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    spec = get_spec(store, args.code)
    if spec["status"] != "draft":
        raise TransitionError(
            f"spec {spec['code']} is {spec['status']}; components are"
            " set while drafting, so filed declarations keep their"
            " meaning -- draft a new spec for a new bill"
        )
    component = require_choice(args.component, "component", COMPONENTS)
    material = require_choice(args.material, "material", MATERIALS)
    weight_mg = parse_scaled(args.weight_g, "weight-g", 1000, minimum=1)
    recycled = parse_scaled(
        args.recycled_pct, "recycled-pct", 10, minimum=0, maximum=1000
    )
    with store.write(args.actor):
        insert_row(
            store,
            "packaging_components",
            spec_id=int(spec["id"]),
            component=component,
            material=material,
            weight_mg=weight_mg,
            recycled_deci_pct=recycled,
            recyclable=1 if args.recyclable else 0,
            notes=optional_text(args.notes),
            created_at=now_iso(),
        )
        _audit(
            store,
            args.actor,
            "component",
            "packaging_specs",
            int(spec["id"]),
            code=spec["code"],
            component=component,
            material=material,
            weight_g=format_scaled(weight_mg, 1000),
        )
    return {"spec": spec_view(store, get_spec(store, args.code))}


def set_spec_status(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    spec = get_spec(store, args.code)
    target = require_choice(args.to, "to", SPEC_STATUSES[1:])
    allowed = {"draft": ("active", "retired"), "active": ("retired",)}
    if target not in allowed.get(str(spec["status"]), ()):
        raise TransitionError(
            f"spec {spec['code']} is {spec['status']}; it cannot" f" become {target}"
        )
    if target == "active":
        components = _components(store, int(spec["id"]))
        _check(
            any(c["component"] == "bottle" for c in components),
            "a spec with no bottle component declares everything"
            " except the packaging that matters",
        )
        _check(
            sum(int(c["weight_mg"]) for c in components) > 0,
            "spec weighs nothing",
        )
    with store.write(args.actor):
        store.conn.execute(
            "UPDATE packaging_specs SET status = ? WHERE id = ?",
            (target, int(spec["id"])),
        )
        _audit(
            store,
            args.actor,
            "spec_status",
            "packaging_specs",
            int(spec["id"]),
            code=spec["code"],
            to=target,
        )
    return {"spec": spec_view(store, get_spec(store, args.code))}


def add_rate(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    market = require_choice(args.market, "market", MARKETS)
    material = require_choice(args.material, "material", MATERIALS)
    year = int_field(args.year, "year", minimum=2000, maximum=2100)
    fee = parse_money(args.fee_per_kg, "fee-per-kg")
    _check(fee >= 0, "fee-per-kg must not be negative")
    bonus = int_field(args.bonus_pct, "bonus-pct", minimum=0, maximum=90)
    malus = int_field(args.malus_pct, "malus-pct", minimum=0, maximum=200)
    threshold = parse_scaled(
        args.bonus_threshold_pct,
        "bonus-threshold-pct",
        10,
        minimum=0,
        maximum=1000,
    )
    with store.write(args.actor):
        try:
            rate_id = insert_row(
                store,
                "packaging_rates",
                market=market,
                year=year,
                material=material,
                fee_cents_per_kg=fee,
                bonus_pct=bonus,
                malus_pct=malus,
                threshold_deci_pct=threshold,
                created_at=now_iso(),
            )
        except sqlite3.IntegrityError as exc:
            raise conflict_or_validation(
                exc,
                f"a {market} {year} rate for {material} already"
                " exists; rates are filed data, not edited in place",
            ) from exc
        _audit(
            store,
            args.actor,
            "rate",
            "packaging_rates",
            rate_id,
            market=market,
            year=year,
            material=material,
        )
    return {
        "rate": {
            "market": market,
            "year": year,
            "material": material,
            "fee_per_kg": format_money(fee),
            "bonus_pct": bonus,
            "malus_pct": malus,
            "bonus_threshold_pct": format_scaled(threshold, 10),
        }
    }


def _price(
    store: Store, spec_id: int, market: str, year: int, units: int
) -> list[dict[str, Any]]:
    """Price one spec's materials for a market/year/volume."""
    lines: list[dict[str, Any]] = []
    for material, entry in sorted(_material_totals(store, spec_id).items()):
        rate = store.one(
            "SELECT * FROM packaging_rates WHERE market = ?"
            " AND year = ? AND material = ?",
            (market, year, material),
        )
        if rate is None:
            raise ValidationError(
                f"no {market} {year} EPR rate for {material};"
                " record the rate before declaring against it"
            )
        weight_mg = entry["mg"] * units
        fee = modulated_fee_cents(
            weight_mg,
            int(rate["fee_cents_per_kg"]),
            entry["recycled_deci_pct"],
            bonus_pct=int(rate["bonus_pct"]),
            malus_pct=int(rate["malus_pct"]),
            threshold_deci_pct=int(rate["threshold_deci_pct"]),
        )
        lines.append(
            {
                "material": material,
                "weight_kg": format_scaled(weight_mg, 1_000_000),
                "weight_mg": weight_mg,
                "recycled_pct": format_scaled(entry["recycled_deci_pct"], 10),
                "rate_per_kg": format_money(int(rate["fee_cents_per_kg"])),
                "fee": format_money(fee),
                "fee_cents": fee,
            }
        )
    return lines


def declare(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    code = require_code(args.code)
    spec = get_spec(store, args.spec)
    if spec["status"] != "active":
        raise TransitionError(
            f"spec {spec['code']} is {spec['status']}; only an"
            " active spec is placed on a market"
        )
    market = require_choice(args.market, "market", MARKETS)
    start = parse_date(args.period_start, "period-start")
    end = parse_date(args.period_end, "period-end")
    _check(end >= start, "period ends before it starts")
    _check(
        start.year == end.year,
        "a declaration sits inside one fee year; split it at"
        " the year boundary so each part prices at its own rates",
    )
    units = int_field(args.units, "units", minimum=1, maximum=100_000_000)
    overlap = store.one(
        "SELECT code FROM packaging_declarations WHERE spec_id = ?"
        " AND market = ? AND period_start <= ? AND period_end >= ?",
        (int(spec["id"]), market, end.isoformat(), start.isoformat()),
    )
    if overlap is not None:
        raise ValidationError(
            f"declaration {overlap['code']} already covers this"
            f" spec on {market} in that period; the same bottle"
            " cannot be placed twice"
        )
    lines = _price(store, int(spec["id"]), market, start.year, units)
    total_fee = sum(int(line["fee_cents"]) for line in lines)
    with store.write(args.actor):
        try:
            declaration_id = insert_row(
                store,
                "packaging_declarations",
                code=code,
                spec_id=int(spec["id"]),
                market=market,
                period_start=start.isoformat(),
                period_end=end.isoformat(),
                units=units,
                fee_cents=total_fee,
                notes=optional_text(args.notes),
                created_at=now_iso(),
            )
        except sqlite3.IntegrityError as exc:
            raise conflict_or_validation(
                exc, f"declaration {code} already exists"
            ) from exc
        for line in lines:
            insert_row(
                store,
                "packaging_declaration_lines",
                declaration_id=declaration_id,
                material=line["material"],
                weight_mg=line["weight_mg"],
                recycled_deci_pct=parse_scaled(
                    str(line["recycled_pct"]), "recycled-pct", 10
                ),
                fee_cents=line["fee_cents"],
                created_at=now_iso(),
            )
        _audit(
            store,
            args.actor,
            "declare",
            "packaging_declarations",
            declaration_id,
            code=code,
            spec=spec["code"],
            market=market,
            units=units,
            fee=format_money(total_fee),
        )
    return {"declaration": _declaration_view(store, code)}


def _declaration_view(store: Store, ref: str) -> dict[str, Any]:
    row = store.one(
        "SELECT d.*, s.code AS spec_code FROM packaging_declarations d"
        " JOIN packaging_specs s ON s.id = d.spec_id"
        " WHERE d.code = ? COLLATE NOCASE OR d.id = ?",
        (ref, int(ref) if ref.isdigit() else -1),
    )
    if row is None:
        from caskly.errors import NotFoundError

        raise NotFoundError(f"no packaging declaration {ref!r}")
    data = row_dict(row) or {}
    data["fee"] = format_money(int(data.pop("fee_cents")))
    lines = []
    for line in store.all(
        "SELECT * FROM packaging_declaration_lines"
        " WHERE declaration_id = ? ORDER BY material",
        (int(row["id"]),),
    ):
        entry = row_dict(line) or {}
        entry["weight_kg"] = format_scaled(int(entry.pop("weight_mg")), 1_000_000)
        entry["recycled_pct"] = format_scaled(int(entry.pop("recycled_deci_pct")), 10)
        entry["fee"] = format_money(int(entry.pop("fee_cents")))
        lines.append(entry)
    data["lines"] = lines
    return data


def advance_declaration(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    view = _declaration_view(store, args.code)
    target = require_choice(args.to, "to", DECLARATION_STATUSES[1:])
    order = DECLARATION_STATUSES
    if order.index(target) != order.index(str(view["status"])) + 1:
        raise TransitionError(
            f"declaration {view['code']} is {view['status']}; it"
            " moves draft -> submitted -> paid without skipping"
        )
    with store.write(args.actor):
        store.conn.execute(
            "UPDATE packaging_declarations SET status = ? WHERE id = ?",
            (target, int(view["id"])),
        )
        _audit(
            store,
            args.actor,
            "declaration_status",
            "packaging_declarations",
            int(view["id"]),
            code=view["code"],
            to=target,
        )
    return {"declaration": _declaration_view(store, args.code)}


def compare(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    market = require_choice(args.market, "market", MARKETS)
    year = int_field(args.year, "year", minimum=2000, maximum=2100)
    units = int_field(args.units, "units", minimum=1, maximum=100_000_000)
    views: dict[str, Any] = {}
    for label, ref in (("a", args.spec_a), ("b", args.spec_b)):
        spec = get_spec(store, ref)
        lines = _price(store, int(spec["id"]), market, year, units)
        view = spec_view(store, spec)
        views[label] = {
            "spec": spec["code"],
            "format_ml": int(spec["format_ml"]),
            "grams_per_unit": view["grams_per_unit"],
            "recycled_pct": view["recycled_pct"],
            "fee": format_money(sum(int(x["fee_cents"]) for x in lines)),
            "fee_cents": sum(int(x["fee_cents"]) for x in lines),
            "lines": [
                {k: v for k, v in x.items() if k not in ("weight_mg", "fee_cents")}
                for x in lines
            ],
        }
    _check(
        views["a"]["format_ml"] == views["b"]["format_ml"],
        "comparing different formats prices the wine, not the"
        " packaging; lightweighting is same-format arithmetic",
    )
    saving = int(views["a"]["fee_cents"]) - int(views["b"]["fee_cents"])
    fee_a = int(views["a"]["fee_cents"])
    for view in views.values():
        view.pop("fee_cents")
    return {
        "market": market,
        "year": year,
        "units": units,
        "a": views["a"],
        "b": views["b"],
        "saving_b_vs_a": format_money(saving),
        "saving_pct": percent(saving, fee_a),
    }


def list_specs(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    sql = "SELECT * FROM packaging_specs WHERE 1 = 1"
    params: list[Any] = []
    if args.status:
        sql += " AND status = ?"
        params.append(require_choice(args.status, "status", SPEC_STATUSES))
    rows = store.all(sql + " ORDER BY code", tuple(params))
    return {"specs": [spec_view(store, row) for row in rows]}


def show_spec(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    spec = get_spec(store, args.code)
    components = []
    for row in _components(store, int(spec["id"])):
        entry = row_dict(row) or {}
        entry["weight_g"] = format_scaled(int(entry.pop("weight_mg")), 1000)
        entry["recycled_pct"] = format_scaled(int(entry.pop("recycled_deci_pct")), 10)
        components.append(entry)
    return {"spec": spec_view(store, spec), "components": components}


def kinds(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    return {
        "components": list(COMPONENTS),
        "materials": list(MATERIALS),
        "markets": list(MARKETS),
        "spec_statuses": list(SPEC_STATUSES),
        "declaration_statuses": list(DECLARATION_STATUSES),
        "malus_below_pct": format_scaled(MALUS_BELOW_DECI_PCT, 10),
    }


def report(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    by_market: dict[str, dict[str, Any]] = {}
    for row in store.all(
        "SELECT d.market AS market, l.material AS material,"
        " SUM(l.weight_mg) AS mg, SUM(l.fee_cents) AS fee"
        " FROM packaging_declarations d"
        " JOIN packaging_declaration_lines l ON l.declaration_id = d.id"
        " GROUP BY d.market, l.material ORDER BY d.market, l.material"
    ):
        market = by_market.setdefault(
            str(row["market"]), {"materials": {}, "fee_cents": 0}
        )
        market["materials"][str(row["material"])] = {
            "weight_kg": format_scaled(int(row["mg"]), 1_000_000),
            "fee": format_money(int(row["fee"])),
        }
        market["fee_cents"] += int(row["fee"])
    for market in by_market.values():
        market["fee"] = format_money(int(market.pop("fee_cents")))
    declarations = store.all("SELECT * FROM packaging_declarations")
    units = sum(int(d["units"]) for d in declarations)
    total_mg_row = store.one(
        "SELECT COALESCE(SUM(weight_mg), 0) AS mg" " FROM packaging_declaration_lines"
    )
    total_mg = int(total_mg_row["mg"]) if total_mg_row else 0
    missing: list[str] = []
    year = (
        int_field(args.year, "year", minimum=2000, maximum=2100) if args.year else None
    )
    if year is not None and args.market:
        market_name = require_choice(args.market, "market", MARKETS)
        for spec in store.all("SELECT * FROM packaging_specs WHERE status = 'active'"):
            for material in _material_totals(store, int(spec["id"])):
                rate = store.one(
                    "SELECT id FROM packaging_rates WHERE market = ?"
                    " AND year = ? AND material = ?",
                    (market_name, year, material),
                )
                if rate is None:
                    missing.append(f"{spec['code']}:{material}")
    return {
        "declarations": len(declarations),
        **{
            s: sum(1 for d in declarations if d["status"] == s)
            for s in DECLARATION_STATUSES
        },
        "units_declared": units,
        "grams_per_unit_declared": (
            format_scaled(total_mg // units, 1000) if units else "0"
        ),
        "by_market": by_market,
        "missing_rates": sorted(missing),
    }


def register(sub: argparse._SubParsersAction[Any]) -> None:
    top = sub.add_parser(
        "packaging", help="packaging specs, EPR rates and declarations"
    ).add_subparsers(dest="packaging_command", required=True)
    p = top.add_parser("spec-add", help="draft a packaging spec for a format")
    p.add_argument("code")
    p.add_argument("--format-ml", required=True)
    p.add_argument("--bottles-per-case", default="12")
    p.add_argument("--notes")
    p.set_defaults(handler=add_spec)
    p = top.add_parser("component", help="add a weighed component to a draft spec")
    p.add_argument("code")
    p.add_argument("--component", required=True, choices=COMPONENTS)
    p.add_argument("--material", required=True, choices=MATERIALS)
    p.add_argument("--weight-g", required=True, help="grams per bottle-equivalent")
    p.add_argument("--recycled-pct", default="0")
    p.add_argument("--recyclable", action="store_true")
    p.add_argument("--notes")
    p.set_defaults(handler=add_component)
    p = top.add_parser("spec-status", help="activate or retire a spec")
    p.add_argument("code")
    p.add_argument("--to", required=True, choices=SPEC_STATUSES[1:])
    p.set_defaults(handler=set_spec_status)
    p = top.add_parser("rate", help="record a market/year/material EPR rate")
    p.add_argument("--market", required=True, choices=MARKETS)
    p.add_argument("--year", required=True)
    p.add_argument("--material", required=True, choices=MATERIALS)
    p.add_argument("--fee-per-kg", required=True)
    p.add_argument("--bonus-pct", default="10")
    p.add_argument("--malus-pct", default="20")
    p.add_argument("--bonus-threshold-pct", default="50")
    p.set_defaults(handler=add_rate)
    p = top.add_parser("declare", help="declare units placed on a market")
    p.add_argument("code")
    p.add_argument("--spec", required=True)
    p.add_argument("--market", required=True, choices=MARKETS)
    p.add_argument("--period-start", required=True)
    p.add_argument("--period-end", required=True)
    p.add_argument("--units", required=True)
    p.add_argument("--notes")
    p.set_defaults(handler=declare)
    p = top.add_parser("declaration-status", help="submit or pay a declaration")
    p.add_argument("code")
    p.add_argument("--to", required=True, choices=DECLARATION_STATUSES[1:])
    p.set_defaults(handler=advance_declaration)
    p = top.add_parser("compare", help="price two same-format specs side by side")
    p.add_argument("spec_a")
    p.add_argument("spec_b")
    p.add_argument("--market", required=True, choices=MARKETS)
    p.add_argument("--year", required=True)
    p.add_argument("--units", required=True)
    p.set_defaults(handler=compare)
    p = top.add_parser("list", help="list packaging specs")
    p.add_argument("--status", choices=SPEC_STATUSES)
    p.set_defaults(handler=list_specs)
    p = top.add_parser("show", help="one spec with its components")
    p.add_argument("code")
    p.set_defaults(handler=show_spec)
    p = top.add_parser("kinds", help="components, materials and markets")
    p.set_defaults(handler=kinds)
    p = top.add_parser("report", help="declared kilograms and fees by market")
    p.add_argument("--market", choices=MARKETS)
    p.add_argument("--year")
    p.set_defaults(handler=report)
