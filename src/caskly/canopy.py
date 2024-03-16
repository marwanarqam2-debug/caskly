"""Canopy management: measured canopy state and timed passes.

This module is the canopy book: how dense, shaded or exposed each
block's canopy actually is, and the passes planned to change it.
It is deliberately not the fieldwork module, which logs that work
happened (a leaf-removal shift, its hours, its cost) without ever
asking what the canopy looked like before or after, and not the
vigor module, which maps spatial variation from a vegetation
index. Fieldwork asks "who worked where?", vigor asks "which
parts differ?", and canopy asks "is this canopy in balance, what
pass fixes it, was the pass inside its phenology window, and did
the fruit zone actually reach the target?" A pass here is not
done when the crew leaves; it is done when a post-pass assessment
says the target was met, or the record honestly says unverified.

* Assessments measure one block on one date at one growth stage:
  shoots per vine, leaf layer number (point-quadrat insertions),
  interior leaves and interior clusters as percentages, fruit
  exposure, canopy height and width, gaps in the canopy wall,
  optionally clusters per shoot, by point quadrat, ceptometer,
  visual estimate or destructive sampling -- each method with a
  minimum vine sample, because three vines is an anecdote, not
  an assessment. A dormant assessment is refused: there is no
  canopy to measure. Exposed plus interior clusters may not pass
  100%: a cluster cannot be both. From the measurements derive a
  density band (sparse/open/balanced/dense/overgrown off leaf
  layers), an exposure band (shaded/partial/good/full), a 0-100
  balance score with documented deductions, a verdict, and --
  when the block has a producing planting with stated spacing --
  shoots per metre of row and exposed canopy surface per
  hectare, the two numbers that make blocks comparable. One live
  assessment per block and date; voiding with a reason frees the
  slot, but an assessment a pass leans on cannot be voided from
  under it.
* Passes are the interventions: shoot thinning, leaf removal,
  hedging, crop thinning and shoot positioning, each with its
  own phenology window (shoot thinning at shoot growth or
  flowering, leaf removal at fruit set or veraison, and so on),
  its own target metric (shoots per vine, fruit exposure percent,
  canopy height, clusters per shoot, maximum gaps), and its own
  method rules (crop thinning is hand work; a machine cannot
  choose which cluster to drop). Leaf removal states a side, and
  stripping the west side at veraison needs a recorded override:
  afternoon sun on suddenly naked fruit is how sunburn happens.
  A pass may lean on a basis assessment -- same block, live,
  within 45 days before the planned date -- and then the target
  must actually improve on it: leaf removal to an exposure the
  block already has is a pass to nowhere, refused unless an
  override explains it. Area may not exceed the block, estimated
  cost derives from crew-hours times the labour rate, and past
  $2,500 the approver must differ from the planner.
* The pass state machine runs planned -> approved -> in_progress
  -> completed, with cancellation from any live state. Starting
  states the actual growth stage, which must sit inside the
  kind's window or carry an override -- the window is the whole
  point of timing canopy work. Completing states actual hours
  (actual cost derives from the rate when not stated), and may
  link a post-pass assessment from the same block taken no
  earlier than the start; attainment then derives met or missed
  against the target with the signed delta, per kind direction.
  One live pass per block and kind: two crews thinning the same
  shoots is a payroll error, not a programme.
* The report folds a season together: assessments by density and
  exposure band with average balance score, blocks whose latest
  assessment is dense, overgrown or shaded with no live pass
  against them, passes by kind and status, estimated against
  actual cost and cost per hectare by kind, attainment met,
  missed and unverified, overdue planned passes, and total
  labour hours.
"""

from __future__ import annotations

import argparse
import sqlite3
from datetime import date, timedelta
from typing import Any

from caskly.common import entity_auditor, get_block, on_date, resolve_ref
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
    require_int,
    require_text,
)

STAGES = (
    "dormant",
    "budburst",
    "shoot_growth",
    "flowering",
    "fruit_set",
    "veraison",
    "pre_harvest",
    "post_harvest",
)
ASSESSMENT_STAGES = STAGES[1:]  # dormant has no canopy to measure
METHODS = ("point_quadrat", "ceptometer", "visual", "destructive")
# Minimum vines sampled per method before the numbers mean anything.
METHOD_MIN_VINES = {
    "point_quadrat": 10,
    "ceptometer": 5,
    "visual": 20,
    "destructive": 3,
}
DENSITY_BANDS = ("sparse", "open", "balanced", "dense", "overgrown")
# Leaf-layer ceilings (centi) per density band; past the last is
# overgrown. 1.0-1.8 layers is the balanced fruiting wall.
DENSITY_CEILINGS = (80, 120, 180, 250)
EXPOSURE_BANDS = ("shaded", "partial", "good", "full")
# Fruit-exposure ceilings (deci-percent) per exposure band.
EXPOSURE_CEILINGS = (300, 500, 750)
VERDICTS = ("balanced", "needs_work", "critical")
ASSESSMENT_STATUSES = ("live", "void")
SUNBURN_EXPOSURE_DECI_PCT = 850
SUNBURN_STAGES = ("veraison", "pre_harvest")

PASS_KINDS = (
    "shoot_thinning",
    "leaf_removal",
    "hedging",
    "crop_thinning",
    "shoot_positioning",
)
SIDES = ("east", "west", "both")
PASS_STATUSES = ("planned", "approved", "in_progress", "completed", "cancelled")
LIVE_PASS_STATUSES = ("planned", "approved", "in_progress")
# Per pass kind: phenology window, allowed methods, the target
# metric with its stored scale and range, the direction attainment
# runs (leaf removal aims up at exposure, everything else aims
# down), and which basis-assessment field the target must improve.
PASS_SPECS: dict[str, dict[str, Any]] = {
    "shoot_thinning": {
        "stages": ("shoot_growth", "flowering"),
        "methods": ("hand",),
        "target_field": "target_shoots_per_vine",
        "target_unit": "shoots/vine",
        "target_scale": 10,
        "target_min": 10,
        "target_max": 600,
        "direction": "at_most",
        "basis_field": "shoots_per_vine_deci",
        "post_field": "shoots_per_vine_deci",
    },
    "leaf_removal": {
        "stages": ("fruit_set", "veraison"),
        "methods": ("hand", "machine"),
        "target_field": "target_exposure_pct",
        "target_unit": "% fruit exposed",
        "target_scale": 10,
        "target_min": 100,
        "target_max": 1000,
        "direction": "at_least",
        "basis_field": "fruit_exposure_deci_pct",
        "post_field": "fruit_exposure_deci_pct",
    },
    "hedging": {
        "stages": ("fruit_set", "veraison", "pre_harvest"),
        "methods": ("hand", "machine"),
        "target_field": "target_height_cm",
        "target_unit": "cm canopy height",
        "target_scale": 1,
        "target_min": 50,
        "target_max": 300,
        "direction": "at_most",
        "basis_field": "canopy_height_cm",
        "post_field": "canopy_height_cm",
    },
    "crop_thinning": {
        "stages": ("fruit_set", "veraison"),
        "methods": ("hand",),
        "target_field": "target_clusters_per_shoot",
        "target_unit": "clusters/shoot",
        "target_scale": 10,
        "target_min": 5,
        "target_max": 60,
        "direction": "at_most",
        "basis_field": "clusters_per_shoot_deci",
        "post_field": "clusters_per_shoot_deci",
    },
    "shoot_positioning": {
        "stages": ("shoot_growth", "flowering", "fruit_set"),
        "methods": ("hand", "machine"),
        "target_field": "target_gaps_pct",
        "target_unit": "% canopy gaps at most",
        "target_scale": 10,
        "target_min": 0,
        "target_max": 500,
        "direction": "at_most",
        "basis_field": "gaps_deci_pct",
        "post_field": "gaps_deci_pct",
    },
}
PASS_METHODS = ("hand", "machine")
BASIS_MAX_AGE_DAYS = 45
# Estimated cost past this needs an approver other than the planner.
INDEPENDENT_APPROVAL_CENTS = 250_000
CREW_MAX = 200
HOURS_MAX_DECI = 100_000

_audit = entity_auditor("canopy")


def density_band(leaf_layers_centi: int) -> str:
    """Density band from leaf layer number in centi-units."""
    for band, ceiling in zip(DENSITY_BANDS, DENSITY_CEILINGS, strict=False):
        if leaf_layers_centi < ceiling:
            return band
    return "overgrown"


def exposure_band(exposure_deci_pct: int) -> str:
    """Exposure band from fruit exposure in deci-percent."""
    for band, ceiling in zip(EXPOSURE_BANDS, EXPOSURE_CEILINGS, strict=False):
        if exposure_deci_pct < ceiling:
            return band
    return "full"


def balance_score(
    leaf_layers_centi: int,
    interior_leaves_deci_pct: int,
    exposure_deci_pct: int,
    gaps_deci_pct: int,
    stage: str,
) -> int:
    """0-100 canopy balance score with documented deductions.

    Leaf layers outside the balanced 1.00-1.80 wall, interior
    leaves past 20%, exposure under 40%, gaps past 20% each deduct
    in proportion, capped per fault; exposure past 85% from
    veraison deducts a flat sunburn-risk penalty. The score is a
    ranking device for the report, not a measurement.
    """
    score = 100
    if leaf_layers_centi < 100:
        score -= min(25, (100 - leaf_layers_centi) // 4)
    elif leaf_layers_centi > 180:
        score -= min(25, (leaf_layers_centi - 180) // 4)
    if interior_leaves_deci_pct > 200:
        score -= min(20, (interior_leaves_deci_pct - 200) // 20)
    if exposure_deci_pct < 400:
        score -= min(20, (400 - exposure_deci_pct) // 20)
    if gaps_deci_pct > 200:
        score -= min(15, (gaps_deci_pct - 200) // 25)
    if exposure_deci_pct > SUNBURN_EXPOSURE_DECI_PCT and stage in SUNBURN_STAGES:
        score -= 10
    return max(0, score)


def verdict_for(score: int) -> str:
    if score >= 75:
        return "balanced"
    if score >= 50:
        return "needs_work"
    return "critical"


def _deci_pct(value: str, field: str) -> int:
    return parse_scaled(value, field, 10, minimum=0, maximum=1000)


def _money(value: str | None, field: str) -> int | None:
    if not value:
        return None
    cents = parse_money(value, field)
    if cents < 0:
        raise ValidationError(f"{field} must not be negative")
    return cents


_ASSESSMENT_SELECT = (
    "SELECT a.*, b.code AS block_code, b.name AS block_name,"
    " b.area_m2 AS block_area_m2, b.status AS block_status"
    " FROM canopy_assessments a JOIN blocks b ON b.id = a.block_id"
)
_OPERATION_SELECT = (
    "SELECT p.*, b.code AS block_code, b.name AS block_name,"
    " b.area_m2 AS block_area_m2,"
    " ba.code AS basis_code, pa.code AS post_code"
    " FROM canopy_passes p JOIN blocks b ON b.id = p.block_id"
    " LEFT JOIN canopy_assessments ba ON ba.id = p.basis_assessment_id"
    " LEFT JOIN canopy_assessments pa ON pa.id = p.post_assessment_id"
)


def get_assessment(store: Store, ref: str) -> sqlite3.Row:
    return resolve_ref(
        store, _ASSESSMENT_SELECT, ref, "canopy assessment", key="a.code"
    )


def get_pass(store: Store, ref: str) -> sqlite3.Row:
    return resolve_ref(store, _OPERATION_SELECT, ref, "canopy pass", key="p.code")


def _spacing(store: Store, block_id: int) -> tuple[int | None, int | None]:
    """Row and vine spacing (cm) of the block's producing planting."""
    row = store.one(
        "SELECT row_spacing_cm, vine_spacing_cm FROM plantings"
        " WHERE block_id = ? AND status = 'producing'"
        " AND row_spacing_cm IS NOT NULL ORDER BY id LIMIT 1",
        (block_id,),
    )
    if row is None:
        return None, None
    vine = row["vine_spacing_cm"]
    return int(row["row_spacing_cm"]), (None if vine is None else int(vine))


def assessment_view(store: Store, row: sqlite3.Row) -> dict[str, Any]:
    data = row_dict(row) or {}
    block_area_m2 = int(data.pop("block_area_m2"))
    data.pop("block_status", None)
    shoots = int(data.pop("shoots_per_vine_deci"))
    layers = int(data.pop("leaf_layers_centi"))
    interior_leaves = int(data.pop("interior_leaves_deci_pct"))
    interior_clusters = int(data.pop("interior_clusters_deci_pct"))
    exposure = int(data.pop("fruit_exposure_deci_pct"))
    gaps = int(data.pop("gaps_deci_pct"))
    clusters = data.pop("clusters_per_shoot_deci")
    data["block_area_ha"] = format_scaled(block_area_m2, 10000)
    data["shoots_per_vine"] = format_scaled(shoots, 10)
    data["leaf_layers"] = format_scaled(layers, 100)
    data["interior_leaves_pct"] = format_scaled(interior_leaves, 10)
    data["interior_clusters_pct"] = format_scaled(interior_clusters, 10)
    data["fruit_exposure_pct"] = format_scaled(exposure, 10)
    data["gaps_pct"] = format_scaled(gaps, 10)
    data["clusters_per_shoot"] = (
        None if clusters is None else format_scaled(int(clusters), 10)
    )
    data["density_band"] = density_band(layers)
    data["exposure_band"] = exposure_band(exposure)
    score = balance_score(layers, interior_leaves, exposure, gaps, str(data["stage"]))
    data["balance_score"] = score
    data["verdict"] = verdict_for(score)
    data["sunburn_risk"] = bool(
        exposure > SUNBURN_EXPOSURE_DECI_PCT and data["stage"] in SUNBURN_STAGES
    )
    row_cm, vine_cm = _spacing(store, int(data["block_id"]))
    data["shoots_per_metre_row"] = (
        None if vine_cm is None else format_scaled(round(shoots * 100 / vine_cm), 10)
    )
    # Exposed canopy surface: both walls of every row in a hectare.
    data["canopy_surface_m2_per_ha"] = (
        None
        if row_cm is None
        else round(2 * int(data["canopy_height_cm"]) / 100 * (1_000_000 / row_cm))
    )
    data["void_reason"] = data["void_reason"] or None
    data["notes"] = data["notes"] or None
    return data


def pass_view(store: Store, row: sqlite3.Row) -> dict[str, Any]:
    data = row_dict(row) or {}
    block_area_m2 = int(data.pop("block_area_m2"))
    spec = PASS_SPECS[str(data["kind"])]
    target = int(data.pop("target_value"))
    area = int(data.pop("area_centi_ha"))
    est_hours = int(data.pop("est_hours_deci"))
    rate = int(data.pop("labour_rate_cents"))
    est_cost = int(data.pop("est_cost_cents"))
    actual_hours = data.pop("actual_hours_deci")
    actual_cost = data.pop("actual_cost_cents")
    data["block_area_ha"] = format_scaled(block_area_m2, 10000)
    data[spec["target_field"]] = format_scaled(target, spec["target_scale"])
    data["target_unit"] = spec["target_unit"]
    data["area_ha"] = format_scaled(area, 100)
    data["area_pct_of_block"] = percent(area * 100, block_area_m2)
    data["est_hours"] = format_scaled(est_hours, 10)
    data["labour_rate"] = format_money(rate)
    data["est_cost"] = format_money(est_cost)
    data["est_cost_per_ha"] = format_money(est_cost * 100 // area)
    data["est_ha_per_crew_hour"] = format_scaled(round(area * 10 / est_hours), 100)
    data["actual_hours"] = (
        None if actual_hours is None else format_scaled(int(actual_hours), 10)
    )
    data["actual_cost"] = (
        None if actual_cost is None else format_money(int(actual_cost))
    )
    data["actual_cost_per_ha"] = (
        None if actual_cost is None else format_money(int(actual_cost) * 100 // area)
    )
    data["cost_variance_pct"] = (
        None
        if actual_cost is None or est_cost == 0
        else round((int(actual_cost) - est_cost) * 100 / est_cost, 1)
    )
    data["hours_variance_pct"] = (
        None
        if actual_hours is None
        else round((int(actual_hours) - est_hours) * 100 / est_hours, 1)
    )
    planned_on = parse_date(str(data["planned_on"]))
    started_on = data["started_on"]
    data["start_variance_days"] = (
        None if not started_on else (parse_date(str(started_on)) - planned_on).days
    )
    data["overdue"] = bool(
        data["status"] in ("planned", "approved") and planned_on < date.today()
    )
    attainment: str | None = None
    delta: str | None = None
    if data["status"] == "completed":
        if data["post_assessment_id"] is None:
            attainment = "unverified"
        else:
            post = get_assessment(store, str(data["post_code"]))
            measured = post[spec["post_field"]]
            if measured is None:
                attainment = "unverified"
            else:
                measured = int(measured)
                if spec["direction"] == "at_least":
                    attainment = "met" if measured >= target else "missed"
                else:
                    attainment = "met" if measured <= target else "missed"
                delta = format_scaled(measured - target, spec["target_scale"])
    data["attainment"] = attainment
    data["attainment_delta"] = delta
    for field in ("side", "override_reason", "cancel_reason", "notes"):
        data[field] = data[field] or None
    return data


def add_assessment(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    code = require_code(args.code)
    block = get_block(store, args.block)
    if block["status"] == "retired":
        raise TransitionError(
            f"block {block['code']} is retired; its canopy is a memory"
        )
    stage = require_choice(args.stage, "stage", ASSESSMENT_STAGES)
    method = require_choice(args.method, "method", METHODS)
    assessed_on = on_date(args)
    if assessed_on > date.today():
        raise ValidationError("assessment date must not be in the future")
    vines = require_int(
        parse_scaled(args.vines_sampled, "vines-sampled", 1),
        "vines-sampled",
        minimum=1,
        maximum=100000,
    )
    if vines < METHOD_MIN_VINES[method]:
        raise ValidationError(
            f"a {method} assessment samples at least"
            f" {METHOD_MIN_VINES[method]} vines; {vines} is an anecdote"
        )
    shoots = parse_scaled(
        args.shoots_per_vine, "shoots-per-vine", 10, minimum=1, maximum=800
    )
    layers = parse_scaled(args.leaf_layers, "leaf-layers", 100, minimum=0, maximum=400)
    interior_leaves = _deci_pct(args.interior_leaves_pct, "interior-leaves-pct")
    interior_clusters = _deci_pct(args.interior_clusters_pct, "interior-clusters-pct")
    exposure = _deci_pct(args.fruit_exposure_pct, "fruit-exposure-pct")
    if exposure + interior_clusters > 1000:
        raise ValidationError(
            "fruit exposure plus interior clusters passes 100%;"
            " a cluster cannot be both exposed and interior"
        )
    gaps = _deci_pct(args.gaps_pct, "gaps-pct")
    height = require_int(
        parse_scaled(args.canopy_height_cm, "canopy-height-cm", 1),
        "canopy-height-cm",
        minimum=10,
        maximum=400,
    )
    width = require_int(
        parse_scaled(args.canopy_width_cm, "canopy-width-cm", 1),
        "canopy-width-cm",
        minimum=10,
        maximum=400,
    )
    clusters = (
        None
        if args.clusters_per_shoot is None
        else parse_scaled(
            args.clusters_per_shoot,
            "clusters-per-shoot",
            10,
            minimum=0,
            maximum=80,
        )
    )
    with store.write(args.actor):
        try:
            cur = store.conn.execute(
                "INSERT INTO canopy_assessments (code, block_id,"
                " assessed_on, stage, method, vines_sampled,"
                " shoots_per_vine_deci, leaf_layers_centi,"
                " interior_leaves_deci_pct, interior_clusters_deci_pct,"
                " fruit_exposure_deci_pct, gaps_deci_pct,"
                " canopy_height_cm, canopy_width_cm,"
                " clusters_per_shoot_deci, notes, created_at)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?,"
                " ?, ?)",
                (
                    code,
                    int(block["id"]),
                    assessed_on.isoformat(),
                    stage,
                    method,
                    vines,
                    shoots,
                    layers,
                    interior_leaves,
                    interior_clusters,
                    exposure,
                    gaps,
                    height,
                    width,
                    clusters,
                    optional_text(args.notes),
                    now_iso(),
                ),
            )
        except sqlite3.IntegrityError as exc:
            raise conflict_or_validation(
                exc,
                f"canopy assessment {code} already exists, or block"
                f" {block['code']} already has a live assessment on"
                f" {assessed_on.isoformat()}",
            ) from exc
        _audit(
            store,
            args.actor,
            "assessment.add",
            "canopy_assessments",
            int(cur.lastrowid or 0),
            code=code,
            block=block["code"],
            stage=stage,
            method=method,
            leaf_layers=format_scaled(layers, 100),
            fruit_exposure_pct=format_scaled(exposure, 10),
        )
    return {"assessment": assessment_view(store, get_assessment(store, code))}


def show_assessment(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    row = get_assessment(store, args.code)
    passes = [
        pass_view(store, item)
        for item in store.all(
            _OPERATION_SELECT + " WHERE p.basis_assessment_id = ?"
            " OR p.post_assessment_id = ? ORDER BY p.planned_on, p.id",
            (int(row["id"]), int(row["id"])),
        )
    ]
    return {"assessment": assessment_view(store, row), "passes": passes}


def list_assessments(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    clauses: list[str] = []
    params: list[Any] = []
    if not args.include_void:
        clauses.append("a.status = 'live'")
    if args.block:
        clauses.append("a.block_id = ?")
        params.append(int(get_block(store, args.block)["id"]))
    if args.stage:
        clauses.append("a.stage = ?")
        params.append(args.stage)
    if args.year:
        year = require_int(
            parse_scaled(args.year, "year", 1), "year", minimum=1900, maximum=2100
        )
        clauses.append("substr(a.assessed_on, 1, 4) = ?")
        params.append(str(year))
    where = (" WHERE " + " AND ".join(clauses)) if clauses else ""
    views = [
        assessment_view(store, row)
        for row in store.all(
            _ASSESSMENT_SELECT + where + " ORDER BY a.assessed_on, a.id",
            tuple(params),
        )
    ]
    if args.band:
        views = [v for v in views if v["density_band"] == args.band]
    if args.verdict:
        views = [v for v in views if v["verdict"] == args.verdict]
    return {"assessments": views}


def void_assessment(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    row = get_assessment(store, args.code)
    if row["status"] == "void":
        raise TransitionError(f"canopy assessment {row['code']} is already void")
    reason = require_text(args.reason, "reason")
    leaning = store.scalar(
        "SELECT COUNT(*) FROM canopy_passes"
        " WHERE basis_assessment_id = ? OR post_assessment_id = ?",
        (int(row["id"]), int(row["id"])),
    )
    if leaning:
        raise TransitionError(
            f"assessment {row['code']} carries {leaning} pass(es);"
            " it cannot be voided from under them"
        )
    with store.write(args.actor):
        store.conn.execute(
            "UPDATE canopy_assessments SET status = 'void',"
            " void_reason = ? WHERE id = ?",
            (reason, int(row["id"])),
        )
        _audit(
            store,
            args.actor,
            "assessment.void",
            "canopy_assessments",
            int(row["id"]),
            code=row["code"],
            block=row["block_code"],
            reason=reason,
        )
    return {"assessment": assessment_view(store, get_assessment(store, args.code))}


def _target_value(kind: str, args: argparse.Namespace) -> int:
    spec = PASS_SPECS[kind]
    raw = getattr(args, spec["target_field"])
    if raw is None:
        flag = spec["target_field"].replace("_", "-")
        raise ValidationError(f"a {kind} pass states --{flag} ({spec['target_unit']})")
    for other in PASS_KINDS:
        if other == kind:
            continue
        field = PASS_SPECS[other]["target_field"]
        if getattr(args, field) is not None:
            raise ValidationError(
                f"--{field.replace('_', '-')} belongs to {other},"
                f" not {kind}; drop it"
            )
    return parse_scaled(
        raw,
        spec["target_field"].replace("_", "-"),
        spec["target_scale"],
        minimum=spec["target_min"],
        maximum=spec["target_max"],
    )


def plan_pass(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    code = require_code(args.code)
    block = get_block(store, args.block)
    if block["status"] == "retired":
        raise TransitionError(f"block {block['code']} is retired; no pass will fix it")
    kind = require_choice(args.kind, "kind", PASS_KINDS)
    spec = PASS_SPECS[kind]
    planned_stage = require_choice(args.planned_stage, "planned-stage", STAGES)
    if planned_stage not in spec["stages"]:
        raise ValidationError(
            f"{kind} belongs at {' or '.join(spec['stages'])},"
            f" not {planned_stage}; the window is the point"
        )
    method = require_choice(args.method, "method", PASS_METHODS)
    if method not in spec["methods"]:
        raise ValidationError(
            f"{kind} is {'/'.join(spec['methods'])} work;"
            f" a {method} pass cannot do it"
        )
    side = ""
    if kind == "leaf_removal":
        if not args.side:
            raise ValidationError("leaf removal states --side east, west or both")
        side = require_choice(args.side, "side", SIDES)
    elif args.side:
        raise ValidationError(f"only leaf removal states a side, not {kind}")
    override = optional_text(args.override_reason, max_len=500)
    if (
        kind == "leaf_removal"
        and side in ("west", "both")
        and planned_stage == "veraison"
        and not override
    ):
        raise ValidationError(
            "stripping the west side at veraison sunburns fruit;"
            " state --override-reason or take the east side"
        )
    target = _target_value(kind, args)
    planned_on = parse_date(args.planned_on, "planned-on")
    area = parse_scaled(args.area_ha, "area-ha", 100, minimum=1, maximum=100000)
    if area * 100 > int(block["area_m2"]):
        raise ValidationError(
            f"area {format_scaled(area, 100)} ha exceeds block"
            f" {block['code']} at"
            f" {format_scaled(int(block['area_m2']), 10000)} ha"
        )
    crew = require_int(
        parse_scaled(args.crew_size, "crew-size", 1),
        "crew-size",
        minimum=1,
        maximum=CREW_MAX,
    )
    est_hours = parse_scaled(
        args.est_hours, "est-hours", 10, minimum=1, maximum=HOURS_MAX_DECI
    )
    rate = _money(args.labour_rate, "labour-rate")
    if rate is None or rate == 0:
        raise ValidationError("labour-rate must be a positive hourly rate")
    est_cost = round(est_hours * rate / 10)
    basis_id: int | None = None
    basis_code = None
    if args.basis_assessment:
        basis = get_assessment(store, args.basis_assessment)
        if int(basis["block_id"]) != int(block["id"]):
            raise ValidationError(
                f"basis assessment {basis['code']} is on block"
                f" {basis['block_code']}, not {block['code']}"
            )
        if basis["status"] != "live":
            raise TransitionError(
                f"basis assessment {basis['code']} is void; re-assess"
            )
        assessed_on = parse_date(str(basis["assessed_on"]))
        if assessed_on > planned_on:
            raise ValidationError(
                "basis assessment postdates the planned pass;"
                " measure first, then plan"
            )
        if planned_on - assessed_on > timedelta(days=BASIS_MAX_AGE_DAYS):
            raise ValidationError(
                f"basis assessment is {(planned_on - assessed_on).days}"
                f" days old at the planned date; canopy moves faster"
                f" than {BASIS_MAX_AGE_DAYS} days, re-assess"
            )
        current = basis[spec["basis_field"]]
        if current is None:
            raise ValidationError(
                f"basis assessment {basis['code']} states no"
                f" {spec['target_unit']}; it cannot justify a {kind} target"
            )
        current = int(current)
        improves = (
            target > current if spec["direction"] == "at_least" else target < current
        )
        if not improves and not override:
            raise ValidationError(
                f"target {format_scaled(target, spec['target_scale'])}"
                f" {spec['target_unit']} does not improve on the"
                f" assessed {format_scaled(current, spec['target_scale'])};"
                " a pass to nowhere needs --override-reason"
            )
        basis_id = int(basis["id"])
        basis_code = basis["code"]
    with store.write(args.actor):
        try:
            cur = store.conn.execute(
                "INSERT INTO canopy_passes (code, block_id, kind,"
                " planned_on, planned_stage, method, side,"
                " target_value, area_centi_ha, crew_size,"
                " est_hours_deci, labour_rate_cents, est_cost_cents,"
                " basis_assessment_id, planned_by, override_reason,"
                " notes, created_at)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?,"
                " ?, ?, ?)",
                (
                    code,
                    int(block["id"]),
                    kind,
                    planned_on.isoformat(),
                    planned_stage,
                    method,
                    side,
                    target,
                    area,
                    crew,
                    est_hours,
                    rate,
                    est_cost,
                    basis_id,
                    args.actor,
                    override,
                    optional_text(args.notes),
                    now_iso(),
                ),
            )
        except sqlite3.IntegrityError as exc:
            raise conflict_or_validation(
                exc,
                f"canopy pass {code} already exists, or block"
                f" {block['code']} already has a live {kind} pass",
            ) from exc
        _audit(
            store,
            args.actor,
            "pass.plan",
            "canopy_passes",
            int(cur.lastrowid or 0),
            code=code,
            block=block["code"],
            kind=kind,
            planned_stage=planned_stage,
            basis_assessment=basis_code,
            est_cost=format_money(est_cost),
        )
    return {"pass": pass_view(store, get_pass(store, code))}


def approve_pass(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    row = get_pass(store, args.code)
    if row["status"] != "planned":
        raise TransitionError(
            f"canopy pass {row['code']} is {row['status']};"
            " only a planned pass can be approved"
        )
    if (
        int(row["est_cost_cents"]) > INDEPENDENT_APPROVAL_CENTS
        and args.actor == row["planned_by"]
    ):
        raise TransitionError(
            f"estimated cost {format_money(int(row['est_cost_cents']))}"
            " passes $2,500; the approver must differ from the planner"
        )
    approved_on = on_date(args)
    with store.write(args.actor):
        store.conn.execute(
            "UPDATE canopy_passes SET status = 'approved',"
            " approved_by = ?, approved_on = ? WHERE id = ?",
            (args.actor, approved_on.isoformat(), int(row["id"])),
        )
        _audit(
            store,
            args.actor,
            "pass.approve",
            "canopy_passes",
            int(row["id"]),
            code=row["code"],
            block=row["block_code"],
            kind=row["kind"],
        )
    return {"pass": pass_view(store, get_pass(store, args.code))}


def start_pass(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    row = get_pass(store, args.code)
    if row["status"] != "approved":
        raise TransitionError(
            f"canopy pass {row['code']} is {row['status']};"
            " only an approved pass can start"
        )
    spec = PASS_SPECS[str(row["kind"])]
    actual_stage = require_choice(args.actual_stage, "actual-stage", STAGES)
    override = optional_text(args.override_reason, max_len=500)
    if actual_stage not in spec["stages"] and not override:
        raise ValidationError(
            f"{row['kind']} belongs at {' or '.join(spec['stages'])},"
            f" and the block is at {actual_stage}; state"
            " --override-reason to work outside the window"
        )
    started_on = on_date(args)
    if started_on > date.today():
        raise ValidationError("start date must not be in the future")
    merged_override = override or str(row["override_reason"])
    with store.write(args.actor):
        store.conn.execute(
            "UPDATE canopy_passes SET status = 'in_progress',"
            " started_on = ?, actual_stage = ?, override_reason = ?"
            " WHERE id = ?",
            (
                started_on.isoformat(),
                actual_stage,
                merged_override,
                int(row["id"]),
            ),
        )
        _audit(
            store,
            args.actor,
            "pass.start",
            "canopy_passes",
            int(row["id"]),
            code=row["code"],
            block=row["block_code"],
            kind=row["kind"],
            actual_stage=actual_stage,
            started_on=started_on.isoformat(),
        )
    return {"pass": pass_view(store, get_pass(store, args.code))}


def complete_pass(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    row = get_pass(store, args.code)
    if row["status"] != "in_progress":
        raise TransitionError(
            f"canopy pass {row['code']} is {row['status']};"
            " only an in-progress pass can complete"
        )
    completed_on = on_date(args)
    if completed_on > date.today():
        raise ValidationError("completion date must not be in the future")
    started_on = parse_date(str(row["started_on"]))
    if completed_on < started_on:
        raise ValidationError(
            f"pass started {started_on.isoformat()};"
            " it cannot complete before it started"
        )
    actual_hours = parse_scaled(
        args.actual_hours, "actual-hours", 10, minimum=1, maximum=HOURS_MAX_DECI
    )
    actual_cost = _money(args.actual_cost, "actual-cost")
    if actual_cost is None:
        actual_cost = round(actual_hours * int(row["labour_rate_cents"]) / 10)
    post_id: int | None = None
    post_code = None
    if args.post_assessment:
        post = get_assessment(store, args.post_assessment)
        if int(post["block_id"]) != int(row["block_id"]):
            raise ValidationError(
                f"post assessment {post['code']} is on block"
                f" {post['block_code']}, not {row['block_code']}"
            )
        if post["status"] != "live":
            raise TransitionError(f"post assessment {post['code']} is void")
        if parse_date(str(post["assessed_on"])) < started_on:
            raise ValidationError(
                "post assessment predates the pass start;"
                " it measures the old canopy, not the result"
            )
        post_id = int(post["id"])
        post_code = post["code"]
    with store.write(args.actor):
        store.conn.execute(
            "UPDATE canopy_passes SET status = 'completed',"
            " completed_on = ?, actual_hours_deci = ?,"
            " actual_cost_cents = ?, post_assessment_id = ?"
            " WHERE id = ?",
            (
                completed_on.isoformat(),
                actual_hours,
                actual_cost,
                post_id,
                int(row["id"]),
            ),
        )
        _audit(
            store,
            args.actor,
            "pass.complete",
            "canopy_passes",
            int(row["id"]),
            code=row["code"],
            block=row["block_code"],
            kind=row["kind"],
            actual_hours=format_scaled(actual_hours, 10),
            actual_cost=format_money(actual_cost),
            post_assessment=post_code,
        )
    return {"pass": pass_view(store, get_pass(store, args.code))}


def cancel_pass(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    row = get_pass(store, args.code)
    if row["status"] not in LIVE_PASS_STATUSES:
        raise TransitionError(
            f"canopy pass {row['code']} is {row['status']};"
            " only a live pass can be cancelled"
        )
    reason = require_text(args.reason, "reason")
    with store.write(args.actor):
        store.conn.execute(
            "UPDATE canopy_passes SET status = 'cancelled',"
            " cancel_reason = ? WHERE id = ?",
            (reason, int(row["id"])),
        )
        _audit(
            store,
            args.actor,
            "pass.cancel",
            "canopy_passes",
            int(row["id"]),
            code=row["code"],
            block=row["block_code"],
            kind=row["kind"],
            reason=reason,
        )
    return {"pass": pass_view(store, get_pass(store, args.code))}


def show_pass(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    row = get_pass(store, args.code)
    result: dict[str, Any] = {"pass": pass_view(store, row)}
    for label, ref in (
        ("basis_assessment", row["basis_code"]),
        ("post_assessment", row["post_code"]),
    ):
        result[label] = (
            None
            if ref is None
            else assessment_view(store, get_assessment(store, str(ref)))
        )
    return result


def list_passes(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    clauses: list[str] = []
    params: list[Any] = []
    if args.block:
        clauses.append("p.block_id = ?")
        params.append(int(get_block(store, args.block)["id"]))
    if args.kind:
        clauses.append("p.kind = ?")
        params.append(args.kind)
    if args.status:
        clauses.append("p.status = ?")
        params.append(args.status)
    if args.year:
        year = require_int(
            parse_scaled(args.year, "year", 1), "year", minimum=1900, maximum=2100
        )
        clauses.append("substr(p.planned_on, 1, 4) = ?")
        params.append(str(year))
    where = (" WHERE " + " AND ".join(clauses)) if clauses else ""
    views = [
        pass_view(store, row)
        for row in store.all(
            _OPERATION_SELECT + where + " ORDER BY p.planned_on, p.id", tuple(params)
        )
    ]
    if args.overdue:
        views = [v for v in views if v["overdue"]]
    return {"passes": views}


def show_block(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    block = get_block(store, args.block)
    latest = store.one(
        _ASSESSMENT_SELECT + " WHERE a.block_id = ? AND a.status = 'live'"
        " ORDER BY a.assessed_on DESC, a.id DESC LIMIT 1",
        (int(block["id"]),),
    )
    live = [
        pass_view(store, row)
        for row in store.all(
            _OPERATION_SELECT + " WHERE p.block_id = ? AND p.status IN"
            " ('planned', 'approved', 'in_progress')"
            " ORDER BY p.planned_on, p.id",
            (int(block["id"]),),
        )
    ]
    view = None if latest is None else assessment_view(store, latest)
    needs_attention = bool(
        view is not None
        and (
            view["density_band"] in ("dense", "overgrown")
            or view["exposure_band"] == "shaded"
        )
        and not live
    )
    return {
        "block": block["code"],
        "block_name": block["name"],
        "block_status": block["status"],
        "latest_assessment": view,
        "live_passes": live,
        "needs_attention": needs_attention,
    }


def list_kinds(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    return {
        "stages": list(STAGES),
        "methods": [
            {"method": method, "min_vines_sampled": METHOD_MIN_VINES[method]}
            for method in METHODS
        ],
        "density_bands": [
            {
                "band": band,
                "leaf_layers_below": (
                    format_scaled(DENSITY_CEILINGS[i], 100)
                    if i < len(DENSITY_CEILINGS)
                    else None
                ),
            }
            for i, band in enumerate(DENSITY_BANDS)
        ],
        "exposure_bands": [
            {
                "band": band,
                "fruit_exposure_pct_below": (
                    format_scaled(EXPOSURE_CEILINGS[i], 10)
                    if i < len(EXPOSURE_CEILINGS)
                    else None
                ),
            }
            for i, band in enumerate(EXPOSURE_BANDS)
        ],
        "pass_kinds": [
            {
                "kind": kind,
                "stages": list(PASS_SPECS[kind]["stages"]),
                "methods": list(PASS_SPECS[kind]["methods"]),
                "target": PASS_SPECS[kind]["target_field"],
                "target_unit": PASS_SPECS[kind]["target_unit"],
                "target_range": [
                    format_scaled(
                        PASS_SPECS[kind]["target_min"],
                        PASS_SPECS[kind]["target_scale"],
                    ),
                    format_scaled(
                        PASS_SPECS[kind]["target_max"],
                        PASS_SPECS[kind]["target_scale"],
                    ),
                ],
                "direction": PASS_SPECS[kind]["direction"],
            }
            for kind in PASS_KINDS
        ],
        "basis_max_age_days": BASIS_MAX_AGE_DAYS,
        "independent_approval_over": format_money(INDEPENDENT_APPROVAL_CENTS),
    }


def report(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    year: int | None = None
    if args.year:
        year = require_int(
            parse_scaled(args.year, "year", 1), "year", minimum=1900, maximum=2100
        )
    as_of = parse_date(args.as_of, "as-of") if args.as_of else date.today()
    assessments = [
        assessment_view(store, row)
        for row in store.all(
            _ASSESSMENT_SELECT
            + " WHERE a.status = 'live'"
            + (" AND substr(a.assessed_on, 1, 4) = ?" if year else "")
            + " ORDER BY a.assessed_on, a.id",
            (str(year),) if year else (),
        )
    ]
    by_density = {band: 0 for band in DENSITY_BANDS}
    by_exposure = {band: 0 for band in EXPOSURE_BANDS}
    by_verdict = {verdict: 0 for verdict in VERDICTS}
    for item in assessments:
        by_density[str(item["density_band"])] += 1
        by_exposure[str(item["exposure_band"])] += 1
        by_verdict[str(item["verdict"])] += 1
    passes = [
        pass_view(store, row)
        for row in store.all(
            _OPERATION_SELECT
            + (" WHERE substr(p.planned_on, 1, 4) = ?" if year else "")
            + " ORDER BY p.planned_on, p.id",
            (str(year),) if year else (),
        )
    ]
    # Raw sums come from the stored integers, never from parsing
    # the formatted views back into numbers.
    raw = {
        str(row["kind"]): row
        for row in store.all(
            "SELECT kind, SUM(area_centi_ha) AS area,"  # noqa: S608
            " SUM(actual_cost_cents) AS cost,"
            " SUM(actual_hours_deci) AS hours FROM canopy_passes"
            " WHERE status = 'completed'"
            + (" AND substr(planned_on, 1, 4) = ?" if year else "")
            + " GROUP BY kind",
            (str(year),) if year else (),
        )
    }
    by_kind: dict[str, dict[str, Any]] = {}
    for kind in PASS_KINDS:
        items = [p for p in passes if p["kind"] == kind]
        completed = [p for p in items if p["status"] == "completed"]
        area_centi = int(raw[kind]["area"] or 0) if kind in raw else 0
        actual_cents = int(raw[kind]["cost"] or 0) if kind in raw else 0
        by_kind[kind] = {
            "passes": len(items),
            "completed": len(completed),
            "actual_cost": format_money(actual_cents),
            "actual_cost_per_ha": (
                format_money(actual_cents * 100 // area_centi) if area_centi else None
            ),
            "attainment_met": sum(1 for p in completed if p["attainment"] == "met"),
            "attainment_missed": sum(
                1 for p in completed if p["attainment"] == "missed"
            ),
            "attainment_unverified": sum(
                1 for p in completed if p["attainment"] == "unverified"
            ),
        }
    by_status = {status: 0 for status in PASS_STATUSES}
    for item in passes:
        by_status[str(item["status"])] += 1
    # Blocks whose latest live assessment wants work and have no
    # live pass against them, whatever the report year.
    attention: list[dict[str, Any]] = []
    for block in store.all(
        "SELECT * FROM blocks WHERE status != 'retired' ORDER BY code"
    ):
        state = show_block(store, argparse.Namespace(block=str(block["code"])))
        if state["needs_attention"]:
            attention.append(
                {
                    "block": state["block"],
                    "latest_assessment": state["latest_assessment"],
                }
            )
    total_actual_hours_deci = sum(int(row["hours"] or 0) for row in raw.values())
    return {
        "as_of": as_of.isoformat(),
        "year": year,
        "assessments": len(assessments),
        "assessments_by_density_band": by_density,
        "assessments_by_exposure_band": by_exposure,
        "assessments_by_verdict": by_verdict,
        "average_balance_score": (
            round(
                sum(int(a["balance_score"]) for a in assessments) / len(assessments),
                1,
            )
            if assessments
            else None
        ),
        "sunburn_risk_assessments": [a for a in assessments if a["sunburn_risk"]],
        "blocks_needing_attention": attention,
        "passes": len(passes),
        "passes_by_status": by_status,
        "passes_by_kind": by_kind,
        "overdue_passes": [
            p
            for p in passes
            if p["status"] in ("planned", "approved")
            and parse_date(str(p["planned_on"])) < as_of
        ],
        "total_actual_labour_hours": format_scaled(total_actual_hours_deci, 10),
    }


def register(sub: argparse._SubParsersAction[Any]) -> None:
    top = sub.add_parser(
        "canopy", help="canopy assessments and timed canopy passes"
    ).add_subparsers(dest="canopy_command", required=True)
    assessment = top.add_parser("assessment", help="canopy assessments").add_subparsers(
        dest="assessment_command", required=True
    )
    p = assessment.add_parser("add", help="record a canopy assessment")
    p.add_argument("code")
    p.add_argument("--block", required=True)
    p.add_argument("--stage", required=True, choices=ASSESSMENT_STAGES)
    p.add_argument("--method", required=True, choices=METHODS)
    p.add_argument("--vines-sampled", required=True)
    p.add_argument("--shoots-per-vine", required=True)
    p.add_argument("--leaf-layers", required=True)
    p.add_argument("--interior-leaves-pct", required=True)
    p.add_argument("--interior-clusters-pct", required=True)
    p.add_argument("--fruit-exposure-pct", required=True)
    p.add_argument("--gaps-pct", required=True)
    p.add_argument("--canopy-height-cm", required=True)
    p.add_argument("--canopy-width-cm", required=True)
    p.add_argument("--clusters-per-shoot")
    p.add_argument("--on", help="assessed YYYY-MM-DD")
    p.add_argument("--notes")
    p.set_defaults(handler=add_assessment)
    p = assessment.add_parser("show", help="one assessment and its passes")
    p.add_argument("code")
    p.set_defaults(handler=show_assessment)
    p = assessment.add_parser("list", help="list canopy assessments")
    p.add_argument("--block")
    p.add_argument("--stage", choices=ASSESSMENT_STAGES)
    p.add_argument("--band", choices=DENSITY_BANDS)
    p.add_argument("--verdict", choices=VERDICTS)
    p.add_argument("--year")
    p.add_argument("--include-void", action="store_true")
    p.set_defaults(handler=list_assessments)
    p = assessment.add_parser("void", help="void a mistaken assessment")
    p.add_argument("code")
    p.add_argument("--reason", required=True)
    p.set_defaults(handler=void_assessment)
    canopy_pass = top.add_parser("pass", help="canopy passes").add_subparsers(
        dest="pass_command", required=True
    )
    p = canopy_pass.add_parser("plan", help="plan a canopy pass")
    p.add_argument("code")
    p.add_argument("--block", required=True)
    p.add_argument("--kind", required=True, choices=PASS_KINDS)
    p.add_argument("--planned-on", required=True, help="YYYY-MM-DD")
    p.add_argument("--planned-stage", required=True, choices=STAGES)
    p.add_argument("--method", required=True, choices=PASS_METHODS)
    p.add_argument("--side", choices=SIDES, help="leaf removal only")
    p.add_argument("--target-shoots-per-vine")
    p.add_argument("--target-exposure-pct")
    p.add_argument("--target-height-cm")
    p.add_argument("--target-clusters-per-shoot")
    p.add_argument("--target-gaps-pct")
    p.add_argument("--area-ha", required=True)
    p.add_argument("--crew-size", required=True)
    p.add_argument("--est-hours", required=True, help="total crew-hours")
    p.add_argument("--labour-rate", required=True, help="USD per hour")
    p.add_argument("--basis-assessment")
    p.add_argument("--override-reason")
    p.add_argument("--notes")
    p.set_defaults(handler=plan_pass)
    p = canopy_pass.add_parser("approve", help="approve a planned pass")
    p.add_argument("code")
    p.add_argument("--on", help="approved YYYY-MM-DD")
    p.set_defaults(handler=approve_pass)
    p = canopy_pass.add_parser("start", help="start an approved pass")
    p.add_argument("code")
    p.add_argument("--actual-stage", required=True, choices=STAGES)
    p.add_argument("--on", help="started YYYY-MM-DD")
    p.add_argument("--override-reason")
    p.set_defaults(handler=start_pass)
    p = canopy_pass.add_parser("complete", help="complete an in-progress pass")
    p.add_argument("code")
    p.add_argument("--actual-hours", required=True, help="total crew-hours")
    p.add_argument("--actual-cost", help="USD; derived from rate if omitted")
    p.add_argument("--post-assessment")
    p.add_argument("--on", help="completed YYYY-MM-DD")
    p.set_defaults(handler=complete_pass)
    p = canopy_pass.add_parser("cancel", help="cancel a live pass")
    p.add_argument("code")
    p.add_argument("--reason", required=True)
    p.set_defaults(handler=cancel_pass)
    p = canopy_pass.add_parser("show", help="one pass with its assessments")
    p.add_argument("code")
    p.set_defaults(handler=show_pass)
    p = canopy_pass.add_parser("list", help="list canopy passes")
    p.add_argument("--block")
    p.add_argument("--kind", choices=PASS_KINDS)
    p.add_argument("--status", choices=PASS_STATUSES)
    p.add_argument("--year")
    p.add_argument("--overdue", action="store_true")
    p.set_defaults(handler=list_passes)
    p = top.add_parser("block", help="one block's canopy state")
    p.add_argument("--block", required=True)
    p.set_defaults(handler=show_block)
    p = top.add_parser("kinds", help="bands, pass windows, targets, methods")
    p.set_defaults(handler=list_kinds)
    p = top.add_parser("report", help="canopy season summary")
    p.add_argument("--year")
    p.add_argument("--as-of")
    p.set_defaults(handler=report)
