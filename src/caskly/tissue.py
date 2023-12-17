"""Tissue analysis: petiole and leaf-blade nutrient status.

Soil tests say what the ground holds; tissue tests say what the
vine actually took up, which is the number that decides whether to
feed. This module records sampled tissue per block and rates every
nutrient against published sufficiency ranges for that tissue and
growth stage, so a low potassium reading at flowering is flagged
the day the lab report lands, not at pruning.

* A sample is one collection: block, optional planting, tissue
  (petiole or leaf blade), growth stage (flowering, veraison,
  pre-harvest, dormant cane), date, vines walked and petioles or
  leaves taken. Sample size is judged, not assumed: fewer than
  fifty petioles or thirty blades is flagged inadequate, because a
  handful of leaves from the row end describes the row end.
* Results are one row per nutrient per sample, stored as scaled
  integers in the nutrient's own unit (percent for the macros,
  ppm for the micros); a second result for the same nutrient is a
  conflict, not an overwrite. Values are range-checked to what a
  lab could plausibly report, so a potassium typed as 180 instead
  of 1.80 is refused rather than rated.
* Ratings come from sufficiency bands keyed by tissue and stage:
  deficient, marginal, adequate, high or excessive. Stages without
  published bands rate as unrated rather than borrowing another
  stage's numbers. Each deficient or marginal nutrient carries a
  plain recommendation (what to apply or check), and each sample
  view compares against the previous sample of the same block,
  tissue and stage so trends are visible season to season.
* Mistaken samples are voided with a reason. The report takes the
  latest live sample per block, lists every deficient nutrient
  with its recommendation, and flags samples gone stale.
"""

from __future__ import annotations

import argparse
import sqlite3
from datetime import date
from typing import Any

from caskly.common import entity_auditor, get_block, get_planting, on_date
from caskly.errors import (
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
    percent,
    require_choice,
    require_code,
    require_int,
    require_text,
)

TISSUES = ("petiole", "leaf_blade")
STAGES = ("flowering", "veraison", "pre_harvest", "dormant_cane")
# nutrient -> (unit, plausible maximum x1000). Macros are reported
# as percent of dry matter, micros as ppm.
NUTRIENTS: dict[str, tuple[str, int]] = {
    "N": ("%", 6000),
    "P": ("%", 2000),
    "K": ("%", 6000),
    "Ca": ("%", 6000),
    "Mg": ("%", 2000),
    "S": ("%", 2000),
    "Zn": ("ppm", 500_000),
    "Mn": ("ppm", 1000_000),
    "Fe": ("ppm", 1000_000),
    "B": ("ppm", 300_000),
    "Cu": ("ppm", 200_000),
    "Na": ("ppm", 5000_000),
    "Cl": ("ppm", 5000_000),
}
# Sufficiency bands (low, high) x1000 by (tissue, stage), from the
# ranges extension services publish for wine grapes. Petiole values
# run higher than blade values for K and lower for Ca/Mg, and most
# nutrients dilute between flowering and veraison, which is why the
# bands are keyed by both.
BANDS: dict[tuple[str, str], dict[str, tuple[int, int]]] = {
    ("petiole", "flowering"): {
        "N": (800, 1200),
        "P": (150, 250),
        "K": (1500, 2500),
        "Ca": (1200, 2500),
        "Mg": (300, 500),
        "S": (150, 350),
        "Zn": (30_000, 60_000),
        "Mn": (25_000, 100_000),
        "Fe": (30_000, 100_000),
        "B": (30_000, 60_000),
        "Cu": (5_000, 15_000),
    },
    ("petiole", "veraison"): {
        "N": (500, 800),
        "P": (120, 200),
        "K": (1200, 2000),
        "Ca": (1500, 3000),
        "Mg": (400, 700),
        "S": (150, 350),
        "Zn": (25_000, 50_000),
        "Mn": (25_000, 100_000),
        "Fe": (30_000, 100_000),
        "B": (30_000, 60_000),
        "Cu": (5_000, 15_000),
    },
    ("leaf_blade", "flowering"): {
        "N": (2200, 2800),
        "P": (180, 300),
        "K": (1200, 1800),
        "Ca": (1500, 2500),
        "Mg": (250, 450),
        "S": (200, 400),
        "Zn": (25_000, 50_000),
        "Mn": (30_000, 100_000),
        "Fe": (50_000, 150_000),
        "B": (30_000, 60_000),
        "Cu": (5_000, 15_000),
    },
    ("leaf_blade", "veraison"): {
        "N": (1800, 2400),
        "P": (150, 250),
        "K": (1000, 1600),
        "Ca": (2000, 3500),
        "Mg": (350, 600),
        "S": (200, 400),
        "Zn": (25_000, 50_000),
        "Mn": (30_000, 100_000),
        "Fe": (50_000, 150_000),
        "B": (30_000, 60_000),
        "Cu": (5_000, 15_000),
    },
}
RECOMMENDATIONS = {
    "N": "apply nitrogen (fertigation or foliar urea) and check cover"
    " crop competition",
    "P": "apply phosphorus; check soil pH, which locks P up when high",
    "K": "apply potassium (fertigation or foliar); watch must pH if" " correcting late",
    "Ca": "check soil calcium and pH; foliar calcium for fruit quality",
    "Mg": "apply magnesium (epsom salt foliar or soil dolomite);"
    " high K suppresses Mg uptake",
    "S": "apply sulphur; note fungicide sulphur also feeds the vine",
    "Zn": "foliar zinc before flowering next season; check soil pH",
    "Mn": "foliar manganese; high soil pH limits uptake",
    "Fe": "iron chelate fertigation; check for lime-induced chlorosis",
    "B": "foliar boron before flowering; boron has a narrow safe band",
    "Cu": "check fungicide copper inputs before adding more",
}
# Minimum collection sizes for a sample to describe a block.
MIN_UNITS = {"petiole": 50, "leaf_blade": 30}
STALE_DAYS = 400

_audit = entity_auditor("tissue")


def rating(tissue: str, stage: str, nutrient: str, value_milli: int) -> str:
    band = BANDS.get((tissue, stage), {}).get(nutrient)
    if band is None:
        return "unrated"
    low, high = band
    if value_milli * 5 < low * 4:  # below 80% of the low bound
        return "deficient"
    if value_milli < low:
        return "marginal"
    if value_milli <= high:
        return "adequate"
    if value_milli * 2 <= high * 3:  # up to 150% of the high bound
        return "high"
    return "excessive"


def get_sample(store: Store, ref: str) -> sqlite3.Row:
    row = store.one(
        "SELECT s.*, b.code AS block_code FROM tissue_samples s"
        " JOIN blocks b ON b.id = s.block_id"
        " WHERE s.code = ? COLLATE NOCASE OR s.id = ?",
        (ref, int(ref) if ref.isdigit() else -1),
    )
    if row is None:
        raise NotFoundError(f"no tissue sample {ref!r}")
    return row


def _results(store: Store, sample_id: int) -> list[sqlite3.Row]:
    return store.all(
        "SELECT * FROM tissue_results WHERE sample_id = ?" " ORDER BY nutrient",
        (sample_id,),
    )


def _previous_sample(store: Store, row: sqlite3.Row) -> sqlite3.Row | None:
    return store.one(
        "SELECT * FROM tissue_samples WHERE block_id = ?"
        " AND tissue = ? AND stage = ? AND status = 'recorded'"
        " AND id != ? AND sampled_on <= ?"
        " ORDER BY sampled_on DESC, id DESC LIMIT 1",
        (
            int(row["block_id"]),
            row["tissue"],
            row["stage"],
            int(row["id"]),
            row["sampled_on"],
        ),
    )


def sample_view(store: Store, row: sqlite3.Row) -> dict[str, Any]:
    data = row_dict(row) or {}
    tissue = str(data["tissue"])
    stage = str(data["stage"])
    units = int(data["units_taken"])
    minimum = MIN_UNITS[tissue]
    data["sample_adequate"] = units >= minimum
    data["minimum_units"] = minimum
    previous = _previous_sample(store, row)
    previous_values: dict[str, int] = {}
    if previous is not None:
        previous_values = {
            str(r["nutrient"]): int(r["value_milli"])
            for r in _results(store, int(previous["id"]))
        }
        data["previous_sample"] = previous["code"]
        data["previous_sampled_on"] = previous["sampled_on"]
    else:
        data["previous_sample"] = None
        data["previous_sampled_on"] = None
    results: list[dict[str, Any]] = []
    counts: dict[str, int] = {}
    for result in _results(store, int(row["id"])):
        nutrient = str(result["nutrient"])
        value_milli = int(result["value_milli"])
        unit = NUTRIENTS[nutrient][0]
        rate = rating(tissue, stage, nutrient, value_milli)
        counts[rate] = counts.get(rate, 0) + 1
        band = BANDS.get((tissue, stage), {}).get(nutrient)
        entry: dict[str, Any] = {
            "nutrient": nutrient,
            "value": format_scaled(value_milli, 1000),
            "unit": unit,
            "rating": rate,
            "sufficiency_low": (None if band is None else format_scaled(band[0], 1000)),
            "sufficiency_high": (
                None if band is None else format_scaled(band[1], 1000)
            ),
            "recommendation": (
                RECOMMENDATIONS.get(nutrient, "")
                if rate in ("deficient", "marginal")
                else ""
            ),
        }
        before = previous_values.get(nutrient)
        if before:
            entry["previous_value"] = format_scaled(before, 1000)
            entry["change_pct"] = (
                percent(value_milli - before, before)
                if value_milli >= before
                else -percent(before - value_milli, before)
            )
        else:
            entry["previous_value"] = None
            entry["change_pct"] = None
        results.append(entry)
    data["results"] = results
    data["ratings"] = counts
    data["deficient"] = [r["nutrient"] for r in results if r["rating"] == "deficient"]
    data["marginal"] = [r["nutrient"] for r in results if r["rating"] == "marginal"]
    return data


def add_sample(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    code = require_code(args.code)
    block = get_block(store, args.block)
    if block["status"] == "retired":
        raise TransitionError(f"block {block['code']} is retired")
    tissue = require_choice(args.tissue, "tissue", TISSUES)
    stage = require_choice(args.stage, "stage", STAGES)
    sampled_on = on_date(args)
    vines = require_int(args.vines_sampled, "vines-sampled", minimum=1)
    units = require_int(args.units_taken, "units-taken", minimum=1)
    planting_id: int | None = None
    if args.planting:
        planting = get_planting(
            store,
            require_int(
                int(args.planting) if str(args.planting).isdigit() else -1,
                "planting",
                minimum=1,
            ),
        )
        if int(planting["block_id"]) != int(block["id"]):
            raise ValidationError(
                f"planting {planting['id']} is on block"
                f" {planting['block_code']}, not {block['code']}"
            )
        planting_id = int(planting["id"])
    with store.write(args.actor):
        try:
            cur = store.conn.execute(
                "INSERT INTO tissue_samples (code, block_id,"
                " planting_id, tissue, stage, sampled_on,"
                " vines_sampled, units_taken, lab, notes, created_at)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    code,
                    int(block["id"]),
                    planting_id,
                    tissue,
                    stage,
                    sampled_on.isoformat(),
                    vines,
                    units,
                    optional_text(args.lab, max_len=200),
                    optional_text(args.notes),
                    now_iso(),
                ),
            )
        except sqlite3.IntegrityError as exc:
            raise conflict_or_validation(
                exc, f"tissue sample {code} already exists"
            ) from exc
        _audit(
            store,
            args.actor,
            "sample.add",
            "tissue_samples",
            int(cur.lastrowid or 0),
            code=code,
            block=block["code"],
            tissue=tissue,
            stage=stage,
            sample_adequate=units >= MIN_UNITS[tissue],
        )
    return {"sample": sample_view(store, get_sample(store, code))}


def add_result(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    sample = get_sample(store, args.sample)
    if sample["status"] == "void":
        raise TransitionError(f"sample {sample['code']} is void")
    nutrient = require_choice(args.nutrient, "nutrient", tuple(NUTRIENTS))
    unit, maximum = NUTRIENTS[nutrient]
    value_milli = parse_scaled(
        args.value, f"value ({unit})", 1000, minimum=0, maximum=maximum
    )
    with store.write(args.actor):
        try:
            cur = store.conn.execute(
                "INSERT INTO tissue_results (sample_id, nutrient,"
                " value_milli, created_at) VALUES (?, ?, ?, ?)",
                (int(sample["id"]), nutrient, value_milli, now_iso()),
            )
        except sqlite3.IntegrityError as exc:
            raise conflict_or_validation(
                exc,
                f"sample {sample['code']} already has a {nutrient}"
                " result; void the sample to correct it",
            ) from exc
        _audit(
            store,
            args.actor,
            "result.add",
            "tissue_results",
            int(cur.lastrowid or 0),
            sample=sample["code"],
            nutrient=nutrient,
            value=format_scaled(value_milli, 1000),
            unit=unit,
            rating=rating(
                str(sample["tissue"]),
                str(sample["stage"]),
                nutrient,
                value_milli,
            ),
        )
    return {"sample": sample_view(store, get_sample(store, args.sample))}


def void_sample(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    row = get_sample(store, args.code)
    if row["status"] == "void":
        raise TransitionError(f"sample {row['code']} is already void")
    reason = require_text(args.reason, "reason")
    with store.write(args.actor):
        store.conn.execute(
            "UPDATE tissue_samples SET status = 'void',"
            " void_reason = ? WHERE id = ?",
            (reason, int(row["id"])),
        )
        _audit(
            store,
            args.actor,
            "sample.void",
            "tissue_samples",
            int(row["id"]),
            code=row["code"],
            reason=reason,
        )
    return {"sample": sample_view(store, get_sample(store, args.code))}


def list_samples(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    sql = (
        "SELECT s.*, b.code AS block_code FROM tissue_samples s"
        " JOIN blocks b ON b.id = s.block_id WHERE 1 = 1"
    )
    params: list[Any] = []
    if args.block:
        sql += " AND s.block_id = ?"
        params.append(int(get_block(store, args.block)["id"]))
    if args.tissue:
        sql += " AND s.tissue = ?"
        params.append(require_choice(args.tissue, "tissue", TISSUES))
    if args.stage:
        sql += " AND s.stage = ?"
        params.append(require_choice(args.stage, "stage", STAGES))
    if not args.include_void:
        sql += " AND s.status = 'recorded'"
    rows = store.all(sql + " ORDER BY s.sampled_on DESC, s.id DESC", tuple(params))
    views = [sample_view(store, row) for row in rows]
    if args.deficient_only:
        views = [v for v in views if v["deficient"] or v["marginal"]]
    return {"samples": views}


def show_sample(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    return {"sample": sample_view(store, get_sample(store, args.code))}


def report(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    as_of = parse_date(args.as_of, "as-of") if args.as_of else date.today()
    blocks = store.all("SELECT * FROM blocks WHERE status != 'retired' ORDER BY code")
    latest_views: list[dict[str, Any]] = []
    deficiencies: list[dict[str, Any]] = []
    stale: list[dict[str, Any]] = []
    unsampled: list[str] = []
    inadequate: list[dict[str, Any]] = []
    for block in blocks:
        row = store.one(
            "SELECT s.*, b.code AS block_code FROM tissue_samples s"
            " JOIN blocks b ON b.id = s.block_id"
            " WHERE s.block_id = ? AND s.status = 'recorded'"
            " ORDER BY s.sampled_on DESC, s.id DESC LIMIT 1",
            (int(block["id"]),),
        )
        if row is None:
            unsampled.append(str(block["code"]))
            continue
        view = sample_view(store, row)
        latest_views.append(view)
        if not view["sample_adequate"]:
            inadequate.append(view)
        age_days = (as_of - parse_date(str(view["sampled_on"]))).days
        if age_days > STALE_DAYS:
            stale.append({**view, "age_days": age_days})
        for result in view["results"]:
            if result["rating"] in ("deficient", "marginal"):
                deficiencies.append(
                    {
                        "block_code": view["block_code"],
                        "sample": view["code"],
                        "tissue": view["tissue"],
                        "stage": view["stage"],
                        "nutrient": result["nutrient"],
                        "value": result["value"],
                        "unit": result["unit"],
                        "rating": result["rating"],
                        "recommendation": result["recommendation"],
                    }
                )
    deficient_blocks = {
        str(d["block_code"]) for d in deficiencies if d["rating"] == "deficient"
    }
    return {
        "as_of": as_of.isoformat(),
        "blocks": len(blocks),
        "blocks_sampled": len(latest_views),
        "blocks_unsampled": unsampled,
        "blocks_with_deficiency": sorted(deficient_blocks),
        "deficiencies": deficiencies,
        "inadequate_samples": inadequate,
        "stale_samples": stale,
        "latest_by_block": latest_views,
    }


def register(sub: argparse._SubParsersAction[Any]) -> None:
    tissue = sub.add_parser(
        "tissue", help="petiole and leaf-blade nutrient analysis"
    ).add_subparsers(dest="tissue_command", required=True)
    sample = tissue.add_parser("sample", help="tissue samples").add_subparsers(
        dest="sample_command", required=True
    )
    p = sample.add_parser("add", help="record a tissue sample collection")
    p.add_argument("code")
    p.add_argument("--block", required=True)
    p.add_argument("--planting", help="planting id, must sit on the block")
    p.add_argument("--tissue", required=True, choices=TISSUES)
    p.add_argument("--stage", required=True, choices=STAGES)
    p.add_argument("--vines-sampled", required=True, type=int)
    p.add_argument(
        "--units-taken",
        required=True,
        type=int,
        help="petioles or leaf blades collected",
    )
    p.add_argument("--lab")
    p.add_argument("--on", help="sampled YYYY-MM-DD")
    p.add_argument("--notes")
    p.set_defaults(handler=add_sample)
    p = sample.add_parser("void", help="void a mistaken sample")
    p.add_argument("code")
    p.add_argument("--reason", required=True)
    p.set_defaults(handler=void_sample)
    p = sample.add_parser("list", help="list tissue samples")
    p.add_argument("--block")
    p.add_argument("--tissue", choices=TISSUES)
    p.add_argument("--stage", choices=STAGES)
    p.add_argument("--deficient-only", action="store_true")
    p.add_argument("--include-void", action="store_true")
    p.set_defaults(handler=list_samples)
    p = sample.add_parser("show", help="show one sample with ratings")
    p.add_argument("code")
    p.set_defaults(handler=show_sample)
    result = tissue.add_parser("result", help="lab results").add_subparsers(
        dest="result_command", required=True
    )
    p = result.add_parser("add", help="record one nutrient result")
    p.add_argument("--sample", required=True)
    p.add_argument("--nutrient", required=True, choices=tuple(NUTRIENTS))
    p.add_argument(
        "--value",
        required=True,
        help="percent for N/P/K/Ca/Mg/S, ppm for the micros",
    )
    p.set_defaults(handler=add_result)
    p = tissue.add_parser("report", help="latest status and deficiencies")
    p.add_argument("--as-of")
    p.set_defaults(handler=report)
