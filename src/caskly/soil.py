"""Soil analysis and nutrition planning.

A lab result per block -- pH, organic matter, N/P/K/Ca/Mg in ppm,
electrical conductivity, texture and sampling depth -- is rated
against documented vineyard bands (low / adequate / high) so a
deficiency is a query, not a memory. From the latest analysis the
module derives an indicative amendment plan: lime to lift pH toward
6.5, and phosphorus/potassium to lift soil levels to target, scaled
by sampling depth (1 ppm in the top 20 cm is roughly 2.6 kg/ha).
These are planning estimates to discuss with an agronomist, and the
plan says so; they are never presented as a prescription.

One live analysis per block/date/depth: a retest at a different
depth is a different sample, an identical repeat is a duplicate.
Mistaken records are voided with a reason. The report shows the
latest analysis per block, its deficiencies, and samples gone stale.
"""

from __future__ import annotations

import argparse
import sqlite3
from typing import Any

from caskly.common import get_block
from caskly.errors import (
    ConflictError,
    NotFoundError,
    TransitionError,
    ValidationError,
    conflict_or_validation,
)
from caskly.store import Store, row_dict
from caskly.values import (
    format_scaled,
    now_iso,
    optional_text,
    parse_date,
    parse_scaled,
    require_choice,
    require_code,
    require_int,
    require_text,
)

TEXTURES = ("sand", "loamy_sand", "sandy_loam", "loam", "clay_loam", "clay", "silt")
STATUSES = ("recorded", "void")

# (field, low_below, high_above, unit) rating bands for ppm nutrients.
BANDS = (
    ("nitrogen_ppm", 10, 25),
    ("phosphorus_ppm", 15, 40),
    ("potassium_ppm", 80, 200),
    ("calcium_ppm", 1000, 2500),
    ("magnesium_ppm", 100, 300),
)
TARGETS = {"phosphorus_ppm": 25, "potassium_ppm": 150}


def _rating(value: int | None, low: int, high: int) -> str | None:
    if value is None:
        return None
    if value < low:
        return "low"
    if value > high:
        return "high"
    return "adequate"


def _ph_band(ph_x100: int) -> str:
    if ph_x100 < 550:
        return "strongly_acidic"
    if ph_x100 < 600:
        return "acidic"
    if ph_x100 <= 700:
        return "ideal"
    if ph_x100 <= 780:
        return "alkaline"
    return "strongly_alkaline"


def lime_t_per_ha_x100(row: sqlite3.Row) -> int:
    """Indicative lime (t/ha x100) to lift pH toward 6.5.

    Roughly 2 t/ha of ground limestone per pH unit in a 20 cm
    topsoil, scaled by the sampled depth; zero at or above 6.5.
    """
    deficit_x100 = 650 - int(row["ph_x100"])
    if deficit_x100 <= 0:
        return 0
    return round(deficit_x100 * 2 * int(row["depth_cm"]) / 20)


def nutrient_kg_per_ha(row: sqlite3.Row, field: str) -> int:
    """Indicative kg/ha to lift a nutrient to its target level."""
    value = row[field]
    if value is None or int(value) >= TARGETS[field]:
        return 0
    deficit_ppm = TARGETS[field] - int(value)
    # 1 ppm over 20 cm of soil is about 2.6 kg/ha.
    return round(deficit_ppm * 2.6 * int(row["depth_cm"]) / 20)


def soil_view(row: sqlite3.Row) -> dict[str, Any]:
    data = row_dict(row) or {}
    ph_x100 = int(data.pop("ph_x100"))
    data["ph"] = format_scaled(ph_x100, 100)
    data["ph_band"] = _ph_band(ph_x100)
    om = data.pop("organic_matter_x10")
    data["organic_matter_pct"] = None if om is None else format_scaled(int(om), 10)
    data["organic_matter_rating"] = (
        None
        if om is None
        else "low"
        if int(om) < 15
        else "high"
        if int(om) > 30
        else "adequate"
    )
    ec = data.pop("ec_x100")
    data["ec_ds_m"] = None if ec is None else format_scaled(int(ec), 100)
    ratings: dict[str, str | None] = {}
    deficiencies: list[str] = []
    for field, low, high in BANDS:
        rating = _rating(data.get(field), low, high)
        ratings[field.removesuffix("_ppm")] = rating
        if rating == "low":
            deficiencies.append(field.removesuffix("_ppm"))
    data["ratings"] = ratings
    data["deficiencies"] = deficiencies
    data["lime_t_per_ha"] = format_scaled(lime_t_per_ha_x100(row), 100)
    warnings: list[str] = []
    if ph_x100 < 550:
        warnings.append("strongly acidic soil; aluminium toxicity risk, lime first")
    if ec is not None and int(ec) > 400:
        warnings.append("EC above 4 dS/m: saline soil, leaching/drainage review")
    elif ec is not None and int(ec) > 200:
        warnings.append("EC above 2 dS/m: watch salt-sensitive rootstocks")
    if data["organic_matter_rating"] == "low":
        warnings.append("low organic matter; cover crop or compost programme")
    data["warnings"] = warnings
    return data


def get_soil(store: Store, ref: str) -> sqlite3.Row:
    row = store.one(
        "SELECT s.*, b.code AS block_code FROM soil_analyses s"
        " JOIN blocks b ON b.id = s.block_id"
        " WHERE s.code = ? COLLATE NOCASE OR s.id = ?",
        (ref, int(ref) if ref.isdigit() else -1),
    )
    if row is None:
        raise NotFoundError(f"no soil analysis {ref!r}")
    return row


def _optional_ppm(value: int | None, field: str, maximum: int) -> int | None:
    if value is None:
        return None
    return require_int(value, field, minimum=0, maximum=maximum)


def add_soil(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    code = require_code(args.code)
    block = get_block(store, args.block)
    if block["status"] == "retired":
        raise TransitionError(f"block {block['code']} is retired")
    sampled_on = parse_date(args.on, "on")
    depth = require_int(args.depth_cm, "depth-cm", minimum=5, maximum=200)
    ph_x100 = parse_scaled(args.ph, "ph", 100, minimum=300, maximum=1000)
    om_x10 = (
        None
        if args.organic_matter is None
        else parse_scaled(
            args.organic_matter, "organic-matter", 10, minimum=0, maximum=300
        )
    )
    ec_x100 = (
        None
        if args.ec is None
        else parse_scaled(args.ec, "ec", 100, minimum=0, maximum=2000)
    )
    texture = (
        ""
        if args.texture is None
        else require_choice(args.texture, "texture", TEXTURES)
    )
    nutrients = {
        "nitrogen_ppm": _optional_ppm(args.nitrogen_ppm, "nitrogen-ppm", 1000),
        "phosphorus_ppm": _optional_ppm(args.phosphorus_ppm, "phosphorus-ppm", 1000),
        "potassium_ppm": _optional_ppm(args.potassium_ppm, "potassium-ppm", 5000),
        "calcium_ppm": _optional_ppm(args.calcium_ppm, "calcium-ppm", 20000),
        "magnesium_ppm": _optional_ppm(args.magnesium_ppm, "magnesium-ppm", 5000),
    }
    with store.write(args.actor):
        duplicate = store.one(
            "SELECT code FROM soil_analyses WHERE block_id = ?"
            " AND sampled_on = ? AND depth_cm = ? AND status = 'recorded'"
            " LIMIT 1",
            (block["id"], sampled_on.isoformat(), depth),
        )
        if duplicate is not None:
            raise ConflictError(
                f"block {block['code']} already has a {depth} cm sample on"
                f" {sampled_on} recorded as {duplicate['code']}"
            )
        try:
            cur = store.conn.execute(
                "INSERT INTO soil_analyses (code, block_id, sampled_on,"
                " depth_cm, ph_x100, organic_matter_x10, nitrogen_ppm,"
                " phosphorus_ppm, potassium_ppm, calcium_ppm,"
                " magnesium_ppm, ec_x100, texture, lab, notes, created_at)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    code,
                    block["id"],
                    sampled_on.isoformat(),
                    depth,
                    ph_x100,
                    om_x10,
                    nutrients["nitrogen_ppm"],
                    nutrients["phosphorus_ppm"],
                    nutrients["potassium_ppm"],
                    nutrients["calcium_ppm"],
                    nutrients["magnesium_ppm"],
                    ec_x100,
                    texture,
                    optional_text(args.lab, max_len=200),
                    optional_text(args.notes),
                    now_iso(),
                ),
            )
        except sqlite3.IntegrityError as exc:
            raise conflict_or_validation(
                exc, f"soil analysis {code} already exists"
            ) from exc
        store.audit(
            args.actor,
            "soil.add",
            "soil_analyses",
            int(cur.lastrowid or 0),
            {"code": code, "block": block["code"], "ph": format_scaled(ph_x100, 100)},
        )
    return {"soil": soil_view(get_soil(store, code))}


def void_soil(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    row = get_soil(store, args.code)
    if row["status"] == "void":
        raise TransitionError(f"soil analysis {row['code']} is already void")
    reason = require_text(args.reason, "reason")
    with store.write(args.actor):
        store.conn.execute(
            "UPDATE soil_analyses SET status = 'void', void_reason = ?" " WHERE id = ?",
            (reason, row["id"]),
        )
        store.audit(
            args.actor,
            "soil.void",
            "soil_analyses",
            int(row["id"]),
            {"code": row["code"], "reason": reason},
        )
    return {"soil": soil_view(get_soil(store, args.code))}


def list_soil(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    sql = (
        "SELECT s.*, b.code AS block_code FROM soil_analyses s"
        " JOIN blocks b ON b.id = s.block_id WHERE 1 = 1"
    )
    params: list[Any] = []
    if args.block:
        sql += " AND s.block_id = ?"
        params.append(get_block(store, args.block)["id"])
    if not args.include_void:
        sql += " AND s.status = 'recorded'"
    rows = store.all(sql + " ORDER BY s.sampled_on DESC, s.id DESC", tuple(params))
    return {"soil": [soil_view(row) for row in rows]}


def show_soil(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    return {"soil": soil_view(get_soil(store, args.code))}


def _latest_per_block(store: Store) -> list[sqlite3.Row]:
    return store.all(
        "SELECT s.*, b.code AS block_code FROM soil_analyses s"
        " JOIN blocks b ON b.id = s.block_id"
        " WHERE s.status = 'recorded' AND s.id = ("
        "   SELECT s2.id FROM soil_analyses s2"
        "   WHERE s2.block_id = s.block_id AND s2.status = 'recorded'"
        "   ORDER BY s2.sampled_on DESC, s2.id DESC LIMIT 1)"
        " ORDER BY b.code"
    )


def plan(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    row: sqlite3.Row | None
    if args.code:
        row = get_soil(store, args.code)
        if row["status"] == "void":
            raise TransitionError(f"soil analysis {row['code']} is void")
    elif not args.block:
        raise ValidationError("give an analysis code or --block")
    else:
        block = get_block(store, args.block)
        row = store.one(
            "SELECT s.*, b.code AS block_code FROM soil_analyses s"
            " JOIN blocks b ON b.id = s.block_id"
            " WHERE s.block_id = ? AND s.status = 'recorded'"
            " ORDER BY s.sampled_on DESC, s.id DESC LIMIT 1",
            (block["id"],),
        )
        if row is None:
            raise NotFoundError(
                f"block {block['code']} has no soil analysis to plan from"
            )
    view = soil_view(row)
    nitrogen = view["ratings"]["nitrogen"]
    nitrogen_kg = {"low": 50, "adequate": 25, "high": 0}.get(str(nitrogen), 0)
    return {
        "block_code": view["block_code"],
        "analysis": view["code"],
        "sampled_on": view["sampled_on"],
        "ph": view["ph"],
        "ph_band": view["ph_band"],
        "deficiencies": view["deficiencies"],
        "lime_t_per_ha": view["lime_t_per_ha"],
        "phosphorus_kg_per_ha": nutrient_kg_per_ha(row, "phosphorus_ppm"),
        "potassium_kg_per_ha": nutrient_kg_per_ha(row, "potassium_ppm"),
        "nitrogen_kg_per_ha": nitrogen_kg,
        "warnings": view["warnings"]
        + ["indicative planning figures only; confirm with an agronomist"],
    }


def report(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    as_of = parse_date(args.as_of, "as-of") if args.as_of else None
    latest = []
    for row in _latest_per_block(store):
        view = soil_view(row)
        if as_of is not None:
            age_days = (as_of - parse_date(str(row["sampled_on"]))).days
            view["age_days"] = age_days
            view["stale"] = age_days > 730
        latest.append(view)
    unsampled = store.all(
        "SELECT b.code FROM blocks b WHERE b.status != 'retired'"
        " AND NOT EXISTS (SELECT 1 FROM soil_analyses s"
        "   WHERE s.block_id = b.id AND s.status = 'recorded')"
        " ORDER BY b.code"
    )
    return {
        "latest_per_block": latest,
        "blocks_without_analysis": [str(r["code"]) for r in unsampled],
        "blocks_with_deficiencies": [
            v["block_code"] for v in latest if v["deficiencies"]
        ],
    }


def register(sub: argparse._SubParsersAction[Any]) -> None:
    soil = sub.add_parser("soil", help="soil analysis and nutrition").add_subparsers(
        dest="soil_command", required=True
    )
    p = soil.add_parser("add", help="record a lab soil analysis")
    p.add_argument("code")
    p.add_argument("--block", required=True)
    p.add_argument("--on", required=True, help="sampled YYYY-MM-DD")
    p.add_argument("--depth-cm", type=int, default=20)
    p.add_argument("--ph", required=True)
    p.add_argument("--organic-matter", help="percent")
    p.add_argument("--nitrogen-ppm", type=int)
    p.add_argument("--phosphorus-ppm", type=int)
    p.add_argument("--potassium-ppm", type=int)
    p.add_argument("--calcium-ppm", type=int)
    p.add_argument("--magnesium-ppm", type=int)
    p.add_argument("--ec", help="dS/m")
    p.add_argument("--texture", choices=TEXTURES)
    p.add_argument("--lab")
    p.add_argument("--notes")
    p.set_defaults(handler=add_soil)
    p = soil.add_parser("void", help="void a mistaken analysis")
    p.add_argument("code")
    p.add_argument("--reason", required=True)
    p.set_defaults(handler=void_soil)
    p = soil.add_parser("list", help="list analyses")
    p.add_argument("--block")
    p.add_argument("--include-void", action="store_true")
    p.set_defaults(handler=list_soil)
    p = soil.add_parser("show", help="show one analysis")
    p.add_argument("code")
    p.set_defaults(handler=show_soil)
    p = soil.add_parser("plan", help="indicative lime/nutrient plan")
    p.add_argument("code", nargs="?")
    p.add_argument("--block")
    p.set_defaults(handler=plan)
    p = soil.add_parser("report", help="latest per block, deficiencies, stale")
    p.add_argument("--as-of", help="for sample age/staleness")
    p.set_defaults(handler=report)
