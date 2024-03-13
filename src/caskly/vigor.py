"""Precision viticulture: vigor scans, management zones, prescriptions.

This module is the spatial book: where in a block the canopy is
strong or weak, and what the estate does differently because of
that. It is deliberately not the crop module, which forecasts a
block's yield from bunch counts walked in the field, and not the
trials module, which tests treatments on replicate plots to learn
whether they work. Crop asks "how much fruit is coming?", trials
ask "does this treatment work?", and vigor asks "which parts of
this block are not like the rest, and what rate does each part
get?" A zone's estimated yield here is a planning figure attached
to a patch of ground, not a crop forecast, and a prescription is
an operational instruction to the spreader, not an experiment.

* Vigor scans are one block, one date, one vegetation index:
  NDVI, NDRE and EVI stored in milli-units over -1.000..1.000,
  leaf area index (LAI) in centi-units over 0.00..8.00. A scan
  states mean, minimum and maximum index across the block --
  min <= mean <= max is enforced, because a mean outside its own
  range is a transcription error, not a measurement -- plus the
  coefficient of variation, from which a uniformity band derives
  (uniform under 10%, moderate under 20%, variable under 35%,
  highly variable at or past it). The mean also derives a vigor
  class (weak / moderate / strong / excessive) against per-index
  thresholds, because 0.45 is a strong NDRE and a weak NDVI and
  the number alone does not say which. Source matters: satellite
  and drone scans state cloud cover, proximal sensors and manual
  surveys may not (there is no sky between a sensor on the tractor
  and the canopy), and a satellite scan over 30% cloud is refused
  as unusable unless an override reason is recorded -- a third of
  the block hidden under cloud is not a vigor map, it is a guess
  with a colour scale. A dormant scan is refused outright: with
  no canopy there is nothing for an index to measure. One live
  scan per block, date and index; voiding with a reason frees
  the slot for the corrected flight.
* Management zones carve a scan into low, medium and high vigor
  ground. A zone states its share of the block and its mean
  index, which must sit inside the scan's own min..max and in
  the right order against its siblings -- a "low" zone greener
  than the "medium" zone is mislabelled, whatever the GIS said.
  Shares of a scan's live zones may not exceed 100%, one live
  zone per class per scan (void the wrong one, then re-add), and
  a scan is fully zoned only when the shares sum to exactly
  100%: 97% zoned means 3% of the block gets no instruction,
  which is precisely the ground that gets double-dosed or missed.
  Zone area in hectares derives from block area times share, and
  an optional estimated yield per hectare lets the harvest plan
  rank the zones.
* Variable-rate prescriptions turn a fully zoned scan (all three
  classes, shares summing to 100%) into per-zone rates for one
  input: nitrogen, potassium, irrigation, compost, cover-crop
  seed or leaf-removal intensity, each with its own unit and cap.
  Direction is the agronomy. Compensatory inputs feed the weak
  ground more, so their rates must be non-increasing with vigor
  (low >= medium >= high); leaf removal is a quality input taken
  hardest where the canopy is densest, so it must be
  non-decreasing. Equal rates everywhere are refused: that is a
  flat rate wearing a prescription's clothes, and it should be
  recorded as the flat operation it is. The planned total
  quantity derives from rate times zone area, and when it passes
  a per-kind threshold approval must come from someone other
  than the planner -- large quantities of fertiliser or water do
  not get self-approved. Applying records the actual total and
  derives the variance, flagged beyond 15%, because a spreader
  that delivered a fifth more than prescribed is a calibration
  problem the next prescription should know about. One live
  (planned or approved) prescription per scan and input kind;
  applied and cancelled are terminal.
* The harvest plan ranks a scan's zones by mean index ascending
  as the suggested pick order -- low-vigor ground ripens first,
  high-vigor ground hangs longest -- with each zone's area,
  estimated yield and expected tonnes, so differential picking
  is planned from the same map that drove the inputs.
* The report folds a season together: scans by source, index,
  uniformity band and vigor class, fully zoned against partial,
  prescriptions by status and input kind with planned against
  applied quantities and variance flags, blocks never scanned,
  blocks whose latest scan is highly variable and still needs
  zoning, and the latest scan of every block.
"""

from __future__ import annotations

import argparse
import sqlite3
from datetime import date
from typing import Any

from caskly.common import entity_auditor, get_block, on_date, resolve_ref
from caskly.errors import TransitionError, ValidationError, conflict_or_validation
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

SOURCES = ("satellite", "drone", "proximal_sensor", "manual_survey")
SKY_SOURCES = ("satellite", "drone")
INDEX_KINDS = ("ndvi", "ndre", "evi", "lai")
# Stored scale and valid range per index. NDVI, NDRE and EVI are
# dimensionless ratios in milli-units; LAI is leaf area per ground
# area in centi-units, so 2.50 means two and a half layers of leaf.
INDEX_SCALE = {"ndvi": 1000, "ndre": 1000, "evi": 1000, "lai": 100}
INDEX_RANGE = {
    "ndvi": (-1000, 1000),
    "ndre": (-1000, 1000),
    "evi": (-1000, 1000),
    "lai": (0, 800),
}
# Vigor-class thresholds on the mean, in stored units: below the
# first is weak, below the second moderate, below the third
# strong, at or past it excessive. NDRE saturates lower than NDVI
# because red-edge reflectance keeps responding in dense canopy
# where NDVI has already flattened; EVI sits between them; LAI
# past about 3.5 is shade, not productive leaf.
VIGOR_THRESHOLDS = {
    "ndvi": (300, 550, 750),
    "ndre": (150, 300, 450),
    "evi": (200, 400, 600),
    "lai": (100, 200, 350),
}
VIGOR_CLASSES = ("weak", "moderate", "strong", "excessive")
UNIFORMITY_BANDS = ("uniform", "moderate", "variable", "highly_variable")
# Coefficient-of-variation ceilings in centi-percent per band.
UNIFORMITY_CEILINGS = (1000, 2000, 3500)
CV_MAX_CENTI_PCT = 20000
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
SCAN_STATUSES = ("live", "void")
# A satellite scene more than 30% cloud (centi-percent) hides too
# much of the block to zone from without a recorded override.
SATELLITE_CLOUD_MAX_CENTI_PCT = 3000
RESOLUTION_MIN_CM = 1
RESOLUTION_MAX_CM = 5000

ZONE_CLASSES = ("low", "medium", "high")
ZONE_STATUSES = ("live", "void")
SHARE_MAX_CENTI_PCT = 10000
YIELD_MAX_CENTI_T_HA = 4000

INPUT_KINDS = (
    "nitrogen",
    "potassium",
    "irrigation",
    "compost",
    "cover_crop_seed",
    "leaf_removal",
)
# Per input kind: rate unit and stored scale, the rate cap in
# stored units, the direction rates must run against vigor, the
# unit the derived total quantity is stated in, the factor from
# (rate x zone centi-hectares) to milli-units of that total unit,
# and the planned-total threshold (milli-units) past which the
# approver must differ from the planner.
#
# Compensatory inputs feed weak ground hardest (non-increasing
# with vigor); leaf removal is taken hardest from dense canopy
# (non-decreasing). Totals: nitrogen/potassium/seed in kg
# (deci-kg/ha x centi-ha = milli-kg), compost in tonnes
# (centi-t/ha x centi-ha / 10 = milli-t), irrigation in kilolitres
# (1 mm over 1 ha is 10 kL, so deci-mm x centi-ha x 10 =
# milli-kL), leaf removal in hectare-equivalents of canopy
# removed (deci-percent x centi-ha / 100 = milli-ha).
INPUT_SPECS: dict[str, dict[str, Any]] = {
    "nitrogen": {
        "rate_unit": "kg N/ha",
        "rate_scale": 10,
        "rate_cap": 1500,
        "direction": "compensatory",
        "total_unit": "kg",
        "milli_factor": (1, 1),
        "approval_threshold_milli": 500_000,
    },
    "potassium": {
        "rate_unit": "kg K2O/ha",
        "rate_scale": 10,
        "rate_cap": 2000,
        "direction": "compensatory",
        "total_unit": "kg",
        "milli_factor": (1, 1),
        "approval_threshold_milli": 600_000,
    },
    "irrigation": {
        "rate_unit": "mm",
        "rate_scale": 10,
        "rate_cap": 1000,
        "direction": "compensatory",
        "total_unit": "kL",
        "milli_factor": (10, 1),
        "approval_threshold_milli": 2_000_000,
    },
    "compost": {
        "rate_unit": "t/ha",
        "rate_scale": 100,
        "rate_cap": 4000,
        "direction": "compensatory",
        "total_unit": "t",
        "milli_factor": (1, 10),
        "approval_threshold_milli": 50_000,
    },
    "cover_crop_seed": {
        "rate_unit": "kg/ha",
        "rate_scale": 10,
        "rate_cap": 1500,
        "direction": "compensatory",
        "total_unit": "kg",
        "milli_factor": (1, 1),
        "approval_threshold_milli": 500_000,
    },
    "leaf_removal": {
        "rate_unit": "% of leaves",
        "rate_scale": 10,
        "rate_cap": 800,
        "direction": "quality",
        "total_unit": "ha-equivalent",
        "milli_factor": (1, 100),
        "approval_threshold_milli": 5_000,
    },
}
PRESCRIPTION_STATUSES = ("planned", "approved", "applied", "cancelled")
# Applied-vs-planned variance beyond this (deci-percent) is flagged.
VARIANCE_FLAG_DECI_PCT = 150

_audit = entity_auditor("vigor")


def vigor_class(index_kind: str, mean: int) -> str:
    """Vigor class of a mean index value against its thresholds."""
    weak, moderate, strong = VIGOR_THRESHOLDS[index_kind]
    if mean < weak:
        return "weak"
    if mean < moderate:
        return "moderate"
    if mean < strong:
        return "strong"
    return "excessive"


def uniformity_band(cv_centi_pct: int) -> str:
    """Uniformity band from coefficient of variation (centi-%)."""
    for ceiling, band in zip(UNIFORMITY_CEILINGS, UNIFORMITY_BANDS, strict=False):
        if cv_centi_pct < ceiling:
            return band
    return "highly_variable"


def _index_value(value: str, field: str, index_kind: str) -> int:
    low, high = INDEX_RANGE[index_kind]
    return parse_scaled(
        value, field, INDEX_SCALE[index_kind], minimum=low, maximum=high
    )


def _format_index(index_kind: str, value: int) -> str:
    return format_scaled(value, INDEX_SCALE[index_kind])


def _zone_area_centi_ha(block_area_m2: int, share_centi_pct: int) -> int:
    """Zone area in centi-hectares from block area and share."""
    return round(block_area_m2 * share_centi_pct / 1_000_000)


_SCAN_SELECT = (
    "SELECT s.*, b.code AS block_code, b.name AS block_name,"
    " b.area_m2 AS block_area_m2, b.status AS block_status"
    " FROM vigor_scans s JOIN blocks b ON b.id = s.block_id"
)
_ZONE_SELECT = (
    "SELECT z.*, s.code AS scan_code, s.index_kind AS index_kind,"
    " s.scanned_on AS scanned_on, s.status AS scan_status,"
    " b.code AS block_code, b.area_m2 AS block_area_m2"
    " FROM vigor_zones z JOIN vigor_scans s ON s.id = z.scan_id"
    " JOIN blocks b ON b.id = s.block_id"
)
_PRESCRIPTION_SELECT = (
    "SELECT p.*, s.code AS scan_code, s.index_kind AS index_kind,"
    " s.scanned_on AS scanned_on, s.status AS scan_status,"
    " b.code AS block_code, b.area_m2 AS block_area_m2"
    " FROM vigor_prescriptions p"
    " JOIN vigor_scans s ON s.id = p.scan_id"
    " JOIN blocks b ON b.id = s.block_id"
)


def get_scan(store: Store, ref: str) -> sqlite3.Row:
    return resolve_ref(store, _SCAN_SELECT, ref, "vigor scan", key="s.code")


def get_zone(store: Store, ref: str) -> sqlite3.Row:
    return resolve_ref(store, _ZONE_SELECT, ref, "vigor zone", key="z.code")


def get_prescription(store: Store, ref: str) -> sqlite3.Row:
    return resolve_ref(
        store, _PRESCRIPTION_SELECT, ref, "vigor prescription", key="p.code"
    )


def _live_zones(store: Store, scan_id: int) -> list[sqlite3.Row]:
    return store.all(
        _ZONE_SELECT + " WHERE z.scan_id = ? AND z.status = 'live'"
        " ORDER BY CASE z.zone_class WHEN 'low' THEN 0"
        " WHEN 'medium' THEN 1 ELSE 2 END",
        (scan_id,),
    )


def _zoning(store: Store, scan_id: int) -> tuple[int, bool, int]:
    """Live-zone share total, fully-zoned flag, live zone count."""
    row = store.one(
        "SELECT COUNT(*) AS zones,"
        " COALESCE(SUM(share_centi_pct), 0) AS share"
        " FROM vigor_zones WHERE scan_id = ? AND status = 'live'",
        (scan_id,),
    )
    share = 0 if row is None else int(row["share"] or 0)
    zones = 0 if row is None else int(row["zones"] or 0)
    return share, share == SHARE_MAX_CENTI_PCT, zones


def scan_view(store: Store, row: sqlite3.Row) -> dict[str, Any]:
    data = row_dict(row) or {}
    index_kind = str(data["index_kind"])
    block_area_m2 = int(data.pop("block_area_m2"))
    data.pop("block_status", None)
    mean = int(data.pop("mean_index"))
    minimum = int(data.pop("min_index"))
    maximum = int(data.pop("max_index"))
    cv = int(data.pop("cv_centi_pct"))
    cloud = data.pop("cloud_cover_centi_pct")
    data["mean_index"] = _format_index(index_kind, mean)
    data["min_index"] = _format_index(index_kind, minimum)
    data["max_index"] = _format_index(index_kind, maximum)
    data["index_spread"] = _format_index(index_kind, maximum - minimum)
    data["vigor_class"] = vigor_class(index_kind, mean)
    data["cv_pct"] = format_scaled(cv, 100)
    data["uniformity"] = uniformity_band(cv)
    data["cloud_cover_pct"] = None if cloud is None else format_scaled(int(cloud), 100)
    data["block_area_ha"] = format_scaled(block_area_m2, 10000)
    share, fully, zones = _zoning(store, int(data["id"]))
    data["zones"] = zones
    data["zoned_share_pct"] = format_scaled(share, 100)
    data["fully_zoned"] = fully
    data["override_reason"] = data["override_reason"] or None
    data["void_reason"] = data["void_reason"] or None
    return data


def zone_view(row: sqlite3.Row) -> dict[str, Any]:
    data = row_dict(row) or {}
    index_kind = str(data["index_kind"])
    block_area_m2 = int(data.pop("block_area_m2"))
    share = int(data.pop("share_centi_pct"))
    mean = int(data.pop("mean_index"))
    yield_centi = data.pop("yield_centi_t_ha")
    area_centi = _zone_area_centi_ha(block_area_m2, share)
    data["share_pct"] = format_scaled(share, 100)
    data["mean_index"] = _format_index(index_kind, mean)
    data["vigor_class"] = vigor_class(index_kind, mean)
    data["area_ha"] = format_scaled(area_centi, 100)
    data["yield_t_ha"] = (
        None if yield_centi is None else format_scaled(int(yield_centi), 100)
    )
    # centi-t/ha x centi-ha / 10 = milli-tonnes expected.
    data["expected_tonnes"] = (
        None
        if yield_centi is None
        else format_scaled(int(yield_centi) * area_centi // 10, 1000)
    )
    data["void_reason"] = data["void_reason"] or None
    return data


def _planned_total_milli(
    input_kind: str, rates: dict[str, int], areas_centi_ha: dict[str, int]
) -> int:
    factor: tuple[int, int] = INPUT_SPECS[input_kind]["milli_factor"]
    total = sum(rates[cls] * areas_centi_ha[cls] for cls in ZONE_CLASSES)
    return total * factor[0] // factor[1]


def prescription_view(store: Store, row: sqlite3.Row) -> dict[str, Any]:
    data = row_dict(row) or {}
    input_kind = str(data["input_kind"])
    spec = INPUT_SPECS[input_kind]
    block_area_m2 = int(data.pop("block_area_m2"))
    rates = {cls: int(data.pop(f"rate_{cls}")) for cls in ZONE_CLASSES}
    planned_milli = int(data.pop("planned_total_milli"))
    actual_milli = data.pop("actual_total_milli")
    zones = {
        str(zone["zone_class"]): zone
        for zone in _live_zones(store, int(data["scan_id"]))
    }
    areas = {
        cls: (
            _zone_area_centi_ha(block_area_m2, int(zones[cls]["share_centi_pct"]))
            if cls in zones
            else 0
        )
        for cls in ZONE_CLASSES
    }
    data["rate_unit"] = spec["rate_unit"]
    data["direction"] = spec["direction"]
    data["rates"] = {
        cls: format_scaled(rates[cls], int(spec["rate_scale"])) for cls in ZONE_CLASSES
    }
    data["zone_areas_ha"] = {
        cls: format_scaled(areas[cls], 100) for cls in ZONE_CLASSES
    }
    data["total_unit"] = spec["total_unit"]
    data["planned_total"] = format_scaled(planned_milli, 1000)
    data["actual_total"] = (
        None if actual_milli is None else format_scaled(int(actual_milli), 1000)
    )
    data["approval_threshold"] = format_scaled(
        int(spec["approval_threshold_milli"]), 1000
    )
    data["needs_second_approver"] = planned_milli > int(
        spec["approval_threshold_milli"]
    )
    if actual_milli is None or planned_milli == 0:
        data["variance_pct"] = None
        data["variance_flagged"] = False
    else:
        variance_deci = round(
            (int(actual_milli) - planned_milli) * 1000 / planned_milli
        )
        data["variance_pct"] = format_scaled(variance_deci, 10)
        data["variance_flagged"] = abs(variance_deci) > VARIANCE_FLAG_DECI_PCT
    data["approved_by"] = data["approved_by"] or None
    data["cancel_reason"] = data["cancel_reason"] or None
    return data


def add_scan(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    code = require_code(args.code)
    block = get_block(store, args.block)
    if block["status"] == "retired":
        raise TransitionError(
            f"block {block['code']} is retired; there is no canopy" " left to scan"
        )
    source = require_choice(args.source, "source", SOURCES)
    index_kind = require_choice(args.index, "index", INDEX_KINDS)
    stage = require_choice(args.stage, "stage", STAGES)
    if stage == "dormant":
        raise ValidationError(
            "a dormant block has no canopy; a vigor index over bare"
            " cordons measures the soil and the cover crop, not the"
            " vines -- scan after budburst"
        )
    scanned_on = on_date(args)
    if scanned_on > date.today():
        raise ValidationError(
            "a vigor scan records a flight that happened; it cannot"
            " be dated in the future"
        )
    mean = _index_value(args.mean, "mean", index_kind)
    minimum = _index_value(args.min, "min", index_kind)
    maximum = _index_value(args.max, "max", index_kind)
    if not minimum <= mean <= maximum:
        raise ValidationError(
            f"mean {index_kind} {_format_index(index_kind, mean)} sits"
            f" outside its own range"
            f" {_format_index(index_kind, minimum)}.."
            f"{_format_index(index_kind, maximum)}; recheck the"
            " scan summary"
        )
    cv = parse_scaled(args.cv_pct, "cv-pct", 100, minimum=0, maximum=CV_MAX_CENTI_PCT)
    resolution = require_int(
        parse_scaled(args.resolution_cm, "resolution-cm", 1),
        "resolution-cm",
        minimum=RESOLUTION_MIN_CM,
        maximum=RESOLUTION_MAX_CM,
    )
    cloud: int | None = None
    if source in SKY_SOURCES:
        if args.cloud_cover_pct is None:
            raise ValidationError(
                f"a {source} scan must state --cloud-cover-pct; how"
                " much of the block was hidden decides whether the"
                " map can be trusted"
            )
        cloud = parse_scaled(
            args.cloud_cover_pct, "cloud-cover-pct", 100, minimum=0, maximum=10000
        )
    elif args.cloud_cover_pct is not None:
        raise ValidationError(
            f"a {source} scan has no sky between sensor and canopy;"
            " drop --cloud-cover-pct"
        )
    override = optional_text(args.override_reason, max_len=500)
    if (
        source == "satellite"
        and cloud is not None
        and cloud > SATELLITE_CLOUD_MAX_CENTI_PCT
        and not override
    ):
        raise ValidationError(
            f"satellite cloud cover {format_scaled(cloud, 100)}% hides"
            f" more than {format_scaled(SATELLITE_CLOUD_MAX_CENTI_PCT, 100)}%"
            " of the block; the scene is unusable for zoning unless"
            " --override-reason records why it is used anyway"
        )
    duplicate = store.one(
        "SELECT code FROM vigor_scans WHERE block_id = ?"
        " AND scanned_on = ? AND index_kind = ? AND status = 'live'",
        (int(block["id"]), scanned_on.isoformat(), index_kind),
    )
    if duplicate is not None:
        raise ValidationError(
            f"scan {duplicate['code']} already records block"
            f" {block['code']} on {scanned_on.isoformat()} for"
            f" {index_kind}; one live scan per block, date and index"
            " -- void it to replace it"
        )
    with store.write(args.actor):
        try:
            cur = store.conn.execute(
                "INSERT INTO vigor_scans (code, block_id, scanned_on,"
                " source, index_kind, stage, mean_index, min_index,"
                " max_index, cv_centi_pct, resolution_cm,"
                " cloud_cover_centi_pct, override_reason, notes,"
                " created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?,"
                " ?, ?, ?, ?, ?)",
                (
                    code,
                    int(block["id"]),
                    scanned_on.isoformat(),
                    source,
                    index_kind,
                    stage,
                    mean,
                    minimum,
                    maximum,
                    cv,
                    resolution,
                    cloud,
                    override,
                    optional_text(args.notes),
                    now_iso(),
                ),
            )
        except sqlite3.IntegrityError as exc:
            raise conflict_or_validation(
                exc, f"vigor scan {code} already exists"
            ) from exc
        _audit(
            store,
            args.actor,
            "scan.add",
            "vigor_scans",
            int(cur.lastrowid or 0),
            code=code,
            block=block["code"],
            scanned_on=scanned_on.isoformat(),
            source=source,
            index_kind=index_kind,
            stage=stage,
            mean_index=_format_index(index_kind, mean),
            vigor_class=vigor_class(index_kind, mean),
            uniformity=uniformity_band(cv),
            cloud_cover_pct=(None if cloud is None else format_scaled(cloud, 100)),
            override_reason=override or None,
        )
    return {"scan": scan_view(store, get_scan(store, code))}


def void_scan(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    row = get_scan(store, args.code)
    if row["status"] == "void":
        raise TransitionError(f"vigor scan {row['code']} is already void")
    zones = int(
        store.scalar(
            "SELECT COUNT(*) FROM vigor_zones WHERE scan_id = ?" " AND status = 'live'",
            (int(row["id"]),),
        )
        or 0
    )
    prescriptions = int(
        store.scalar(
            "SELECT COUNT(*) FROM vigor_prescriptions"
            " WHERE scan_id = ? AND status != 'cancelled'",
            (int(row["id"]),),
        )
        or 0
    )
    if zones or prescriptions:
        raise TransitionError(
            f"vigor scan {row['code']} still carries {zones} live"
            f" zone(s) and {prescriptions} prescription(s); void or"
            " cancel those first, or the map's bookkeeping orphans"
        )
    reason = require_text(args.reason, "reason")
    with store.write(args.actor):
        store.conn.execute(
            "UPDATE vigor_scans SET status = 'void', void_reason = ?" " WHERE id = ?",
            (reason, int(row["id"])),
        )
        _audit(
            store,
            args.actor,
            "scan.void",
            "vigor_scans",
            int(row["id"]),
            code=row["code"],
            block=row["block_code"],
            reason=reason,
        )
    return {"scan": scan_view(store, get_scan(store, args.code))}


def show_scan(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    row = get_scan(store, args.code)
    view = scan_view(store, row)
    view["zone_list"] = [zone_view(zone) for zone in _live_zones(store, int(row["id"]))]
    view["prescriptions"] = [
        prescription_view(store, item)
        for item in store.all(
            _PRESCRIPTION_SELECT + " WHERE p.scan_id = ?"
            " ORDER BY p.planned_on, p.id",
            (int(row["id"]),),
        )
    ]
    return {"scan": view}


def list_scans(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    sql = _SCAN_SELECT + " WHERE 1 = 1"
    params: list[Any] = []
    if args.block:
        sql += " AND s.block_id = ?"
        params.append(int(get_block(store, args.block)["id"]))
    if args.source:
        sql += " AND s.source = ?"
        params.append(require_choice(args.source, "source", SOURCES))
    if args.index:
        sql += " AND s.index_kind = ?"
        params.append(require_choice(args.index, "index", INDEX_KINDS))
    if args.stage:
        sql += " AND s.stage = ?"
        params.append(require_choice(args.stage, "stage", STAGES))
    if args.status:
        sql += " AND s.status = ?"
        params.append(require_choice(args.status, "status", SCAN_STATUSES))
    if args.year:
        year = require_int(
            parse_scaled(args.year, "year", 1), "year", minimum=1900, maximum=2100
        )
        sql += " AND substr(s.scanned_on, 1, 4) = ?"
        params.append(str(year))
    if not args.include_void and not args.status:
        sql += " AND s.status = 'live'"
    rows = store.all(sql + " ORDER BY s.scanned_on DESC, s.id DESC", tuple(params))
    scans = [scan_view(store, row) for row in rows]
    if args.uniformity:
        band = require_choice(args.uniformity, "uniformity", UNIFORMITY_BANDS)
        scans = [item for item in scans if item["uniformity"] == band]
    if args.vigor_class:
        klass = require_choice(args.vigor_class, "vigor-class", VIGOR_CLASSES)
        scans = [item for item in scans if item["vigor_class"] == klass]
    if args.fully_zoned:
        scans = [item for item in scans if item["fully_zoned"]]
    return {"scans": scans}


def add_zone(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    code = require_code(args.code)
    scan = get_scan(store, args.scan)
    if scan["status"] == "void":
        raise TransitionError(
            f"vigor scan {scan['code']} is void; zones are carved" " from a live map"
        )
    zone_class = require_choice(args.zone_class, "class", ZONE_CLASSES)
    index_kind = str(scan["index_kind"])
    share = parse_scaled(
        args.share_pct, "share-pct", 100, minimum=1, maximum=SHARE_MAX_CENTI_PCT
    )
    mean = _index_value(args.mean, "mean", index_kind)
    if not int(scan["min_index"]) <= mean <= int(scan["max_index"]):
        raise ValidationError(
            f"zone mean {index_kind} {_format_index(index_kind, mean)}"
            f" sits outside scan {scan['code']}'s range"
            f" {_format_index(index_kind, int(scan['min_index']))}.."
            f"{_format_index(index_kind, int(scan['max_index']))}; a"
            " zone cannot be greener or weaker than every pixel in"
            " the scan it was carved from"
        )
    yield_centi: int | None = None
    if args.yield_t_ha is not None:
        yield_centi = parse_scaled(
            args.yield_t_ha,
            "yield-t-ha",
            100,
            minimum=0,
            maximum=YIELD_MAX_CENTI_T_HA,
        )
    siblings = _live_zones(store, int(scan["id"]))
    for sibling in siblings:
        if str(sibling["zone_class"]) == zone_class:
            raise ValidationError(
                f"scan {scan['code']} already has a live {zone_class}"
                f" zone ({sibling['code']}); one live zone per class"
                " per scan -- void it before re-adding"
            )
    rank = {cls: position for position, cls in enumerate(ZONE_CLASSES)}
    for sibling in siblings:
        sibling_mean = int(sibling["mean_index"])
        sibling_class = str(sibling["zone_class"])
        if rank[zone_class] < rank[sibling_class] and mean >= sibling_mean:
            raise ValidationError(
                f"{zone_class} zone mean"
                f" {_format_index(index_kind, mean)} is not below the"
                f" {sibling_class} zone's"
                f" {_format_index(index_kind, sibling_mean)} on scan"
                f" {scan['code']}; zone means must run low < medium"
                " < high or the classes are mislabelled"
            )
        if rank[zone_class] > rank[sibling_class] and mean <= sibling_mean:
            raise ValidationError(
                f"{zone_class} zone mean"
                f" {_format_index(index_kind, mean)} is not above the"
                f" {sibling_class} zone's"
                f" {_format_index(index_kind, sibling_mean)} on scan"
                f" {scan['code']}; zone means must run low < medium"
                " < high or the classes are mislabelled"
            )
    zoned_share, _, _ = _zoning(store, int(scan["id"]))
    if zoned_share + share > SHARE_MAX_CENTI_PCT:
        raise ValidationError(
            f"scan {scan['code']} is already"
            f" {format_scaled(zoned_share, 100)}% zoned; adding"
            f" {format_scaled(share, 100)}% takes it past 100% of"
            " the block"
        )
    with store.write(args.actor):
        try:
            cur = store.conn.execute(
                "INSERT INTO vigor_zones (code, scan_id, zone_class,"
                " share_centi_pct, mean_index, yield_centi_t_ha,"
                " notes, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    code,
                    int(scan["id"]),
                    zone_class,
                    share,
                    mean,
                    yield_centi,
                    optional_text(args.notes),
                    now_iso(),
                ),
            )
        except sqlite3.IntegrityError as exc:
            raise conflict_or_validation(
                exc, f"vigor zone {code} already exists"
            ) from exc
        _audit(
            store,
            args.actor,
            "zone.add",
            "vigor_zones",
            int(cur.lastrowid or 0),
            code=code,
            scan=scan["code"],
            block=scan["block_code"],
            zone_class=zone_class,
            share_pct=format_scaled(share, 100),
            mean_index=_format_index(index_kind, mean),
            area_ha=format_scaled(
                _zone_area_centi_ha(int(scan["block_area_m2"]), share), 100
            ),
        )
    return {
        "zone": zone_view(get_zone(store, code)),
        "scan": scan_view(store, get_scan(store, str(scan["code"]))),
    }


def void_zone(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    row = get_zone(store, args.code)
    if row["status"] == "void":
        raise TransitionError(f"vigor zone {row['code']} is already void")
    live = int(
        store.scalar(
            "SELECT COUNT(*) FROM vigor_prescriptions"
            " WHERE scan_id = ? AND status IN ('planned', 'approved')",
            (int(row["scan_id"]),),
        )
        or 0
    )
    if live:
        raise TransitionError(
            f"scan {row['scan_code']} has {live} live prescription(s)"
            " written against its zones; cancel those before"
            " voiding a zone out from under them"
        )
    reason = require_text(args.reason, "reason")
    with store.write(args.actor):
        store.conn.execute(
            "UPDATE vigor_zones SET status = 'void', void_reason = ?" " WHERE id = ?",
            (reason, int(row["id"])),
        )
        _audit(
            store,
            args.actor,
            "zone.void",
            "vigor_zones",
            int(row["id"]),
            code=row["code"],
            scan=row["scan_code"],
            zone_class=row["zone_class"],
            reason=reason,
        )
    return {"zone": zone_view(get_zone(store, args.code))}


def show_zone(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    return {"zone": zone_view(get_zone(store, args.code))}


def list_zones(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    sql = _ZONE_SELECT + " WHERE 1 = 1"
    params: list[Any] = []
    if args.scan:
        sql += " AND z.scan_id = ?"
        params.append(int(get_scan(store, args.scan)["id"]))
    if args.block:
        sql += " AND s.block_id = ?"
        params.append(int(get_block(store, args.block)["id"]))
    if args.zone_class:
        sql += " AND z.zone_class = ?"
        params.append(require_choice(args.zone_class, "class", ZONE_CLASSES))
    if not args.include_void:
        sql += " AND z.status = 'live'"
    rows = store.all(
        sql + " ORDER BY s.scanned_on DESC, z.scan_id,"
        " CASE z.zone_class WHEN 'low' THEN 0"
        " WHEN 'medium' THEN 1 ELSE 2 END",
        tuple(params),
    )
    return {"zones": [zone_view(row) for row in rows]}


def plan_prescription(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    code = require_code(args.code)
    scan = get_scan(store, args.scan)
    if scan["status"] == "void":
        raise TransitionError(
            f"vigor scan {scan['code']} is void; a prescription"
            " cannot be written against a discarded map"
        )
    input_kind = require_choice(args.input, "input", INPUT_KINDS)
    spec = INPUT_SPECS[input_kind]
    zones = {
        str(zone["zone_class"]): zone for zone in _live_zones(store, int(scan["id"]))
    }
    share, fully, _ = _zoning(store, int(scan["id"]))
    missing = [cls for cls in ZONE_CLASSES if cls not in zones]
    if missing or not fully:
        detail = (
            f"missing the {', '.join(missing)} zone"
            if missing
            else f"only {format_scaled(share, 100)}% zoned"
        )
        raise ValidationError(
            f"scan {scan['code']} is not fully zoned ({detail}); a"
            " variable-rate prescription needs low, medium and high"
            " zones summing to 100%, or the unzoned ground gets no"
            " instruction"
        )
    planned_on = parse_date(args.planned_on, "planned-on")
    if planned_on < parse_date(str(scan["scanned_on"])):
        raise ValidationError(
            f"planned date {planned_on.isoformat()} predates scan"
            f" {scan['code']} ({scan['scanned_on']}); rates cannot be"
            " prescribed from a map that did not exist yet"
        )
    rates = {
        "low": parse_scaled(
            args.rate_low,
            "rate-low",
            int(spec["rate_scale"]),
            minimum=0,
            maximum=int(spec["rate_cap"]),
        ),
        "medium": parse_scaled(
            args.rate_medium,
            "rate-medium",
            int(spec["rate_scale"]),
            minimum=0,
            maximum=int(spec["rate_cap"]),
        ),
        "high": parse_scaled(
            args.rate_high,
            "rate-high",
            int(spec["rate_scale"]),
            minimum=0,
            maximum=int(spec["rate_cap"]),
        ),
    }
    if rates["low"] == rates["medium"] == rates["high"]:
        raise ValidationError(
            f"all three zones get"
            f" {format_scaled(rates['low'], int(spec['rate_scale']))}"
            f" {spec['rate_unit']}; equal rates are a flat rate, not"
            " a variable-rate prescription"
        )
    if spec["direction"] == "compensatory" and not (
        rates["low"] >= rates["medium"] >= rates["high"]
    ):
        raise ValidationError(
            f"{input_kind} is compensatory: the weak ground gets the"
            " most, so rates must run low >= medium >= high, not"
            f" {format_scaled(rates['low'], int(spec['rate_scale']))} /"
            f" {format_scaled(rates['medium'], int(spec['rate_scale']))} /"
            f" {format_scaled(rates['high'], int(spec['rate_scale']))}"
            f" {spec['rate_unit']}"
        )
    if spec["direction"] == "quality" and not (
        rates["low"] <= rates["medium"] <= rates["high"]
    ):
        raise ValidationError(
            f"{input_kind} is a quality input taken hardest where"
            " the canopy is densest, so rates must run"
            " low <= medium <= high, not"
            f" {format_scaled(rates['low'], int(spec['rate_scale']))} /"
            f" {format_scaled(rates['medium'], int(spec['rate_scale']))} /"
            f" {format_scaled(rates['high'], int(spec['rate_scale']))}"
            f" {spec['rate_unit']}"
        )
    live = store.one(
        "SELECT code FROM vigor_prescriptions WHERE scan_id = ?"
        " AND input_kind = ? AND status IN ('planned', 'approved')",
        (int(scan["id"]), input_kind),
    )
    if live is not None:
        raise ValidationError(
            f"prescription {live['code']} is already live for"
            f" {input_kind} on scan {scan['code']}; one live"
            " prescription per scan and input kind -- cancel it"
            " before planning another"
        )
    areas = {
        cls: _zone_area_centi_ha(
            int(scan["block_area_m2"]), int(zones[cls]["share_centi_pct"])
        )
        for cls in ZONE_CLASSES
    }
    planned_milli = _planned_total_milli(input_kind, rates, areas)
    planner = require_text(args.actor, "actor (--actor)")
    with store.write(args.actor):
        try:
            cur = store.conn.execute(
                "INSERT INTO vigor_prescriptions (code, scan_id,"
                " input_kind, rate_low, rate_medium, rate_high,"
                " planned_on, planned_by, planned_total_milli,"
                " notes, created_at)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    code,
                    int(scan["id"]),
                    input_kind,
                    rates["low"],
                    rates["medium"],
                    rates["high"],
                    planned_on.isoformat(),
                    planner,
                    planned_milli,
                    optional_text(args.notes),
                    now_iso(),
                ),
            )
        except sqlite3.IntegrityError as exc:
            raise conflict_or_validation(
                exc, f"vigor prescription {code} already exists"
            ) from exc
        _audit(
            store,
            args.actor,
            "prescription.plan",
            "vigor_prescriptions",
            int(cur.lastrowid or 0),
            code=code,
            scan=scan["code"],
            block=scan["block_code"],
            input_kind=input_kind,
            rates={
                cls: format_scaled(rates[cls], int(spec["rate_scale"]))
                for cls in ZONE_CLASSES
            },
            planned_on=planned_on.isoformat(),
            planned_total=format_scaled(planned_milli, 1000),
            total_unit=spec["total_unit"],
            needs_second_approver=planned_milli > int(spec["approval_threshold_milli"]),
        )
    return {"prescription": prescription_view(store, get_prescription(store, code))}


def approve_prescription(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    row = get_prescription(store, args.code)
    if row["status"] != "planned":
        raise TransitionError(
            f"vigor prescription {row['code']} is {row['status']},"
            " not planned; only a planned prescription can be"
            " approved"
        )
    spec = INPUT_SPECS[str(row["input_kind"])]
    approver = require_text(args.actor, "actor (--actor)")
    if int(row["planned_total_milli"]) > int(
        spec["approval_threshold_milli"]
    ) and approver == str(row["planned_by"]):
        raise ValidationError(
            f"prescription {row['code']} plans"
            f" {format_scaled(int(row['planned_total_milli']), 1000)}"
            f" {spec['total_unit']} of {row['input_kind']}, past the"
            f" {format_scaled(int(spec['approval_threshold_milli']), 1000)}"
            f" {spec['total_unit']} threshold; {approver} planned it"
            " and cannot also approve it"
        )
    approved_on = on_date(args)
    if approved_on < parse_date(str(row["planned_on"])):
        raise ValidationError(
            f"approval date {approved_on.isoformat()} predates the"
            f" planned date {row['planned_on']}"
        )
    with store.write(args.actor):
        store.conn.execute(
            "UPDATE vigor_prescriptions SET status = 'approved',"
            " approved_by = ?, approved_on = ? WHERE id = ?",
            (approver, approved_on.isoformat(), int(row["id"])),
        )
        _audit(
            store,
            args.actor,
            "prescription.approve",
            "vigor_prescriptions",
            int(row["id"]),
            code=row["code"],
            scan=row["scan_code"],
            input_kind=row["input_kind"],
            planned_by=row["planned_by"],
            approved_by=approver,
            approved_on=approved_on.isoformat(),
        )
    return {
        "prescription": prescription_view(store, get_prescription(store, args.code))
    }


def apply_prescription(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    row = get_prescription(store, args.code)
    if row["status"] != "approved":
        raise TransitionError(
            f"vigor prescription {row['code']} is {row['status']},"
            " not approved; unapproved rates do not go on the"
            " spreader"
        )
    spec = INPUT_SPECS[str(row["input_kind"])]
    applied_on = on_date(args)
    if applied_on > date.today():
        raise ValidationError("application date must not be in the future")
    if applied_on < parse_date(str(row["scanned_on"])):
        raise ValidationError(
            f"application date {applied_on.isoformat()} predates scan"
            f" {row['scan_code']} ({row['scanned_on']})"
        )
    actual_milli = parse_scaled(args.actual_total, "actual-total", 1000, minimum=0)
    planned_milli = int(row["planned_total_milli"])
    variance_deci = (
        round((actual_milli - planned_milli) * 1000 / planned_milli)
        if planned_milli
        else 0
    )
    with store.write(args.actor):
        store.conn.execute(
            "UPDATE vigor_prescriptions SET status = 'applied',"
            " applied_on = ?, actual_total_milli = ? WHERE id = ?",
            (applied_on.isoformat(), actual_milli, int(row["id"])),
        )
        _audit(
            store,
            args.actor,
            "prescription.apply",
            "vigor_prescriptions",
            int(row["id"]),
            code=row["code"],
            scan=row["scan_code"],
            input_kind=row["input_kind"],
            applied_on=applied_on.isoformat(),
            planned_total=format_scaled(planned_milli, 1000),
            actual_total=format_scaled(actual_milli, 1000),
            total_unit=spec["total_unit"],
            variance_pct=format_scaled(variance_deci, 10),
            variance_flagged=abs(variance_deci) > VARIANCE_FLAG_DECI_PCT,
        )
    return {
        "prescription": prescription_view(store, get_prescription(store, args.code))
    }


def cancel_prescription(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    row = get_prescription(store, args.code)
    if row["status"] not in ("planned", "approved"):
        raise TransitionError(
            f"vigor prescription {row['code']} is {row['status']};"
            " applied and cancelled prescriptions are terminal"
        )
    reason = require_text(args.reason, "reason")
    with store.write(args.actor):
        store.conn.execute(
            "UPDATE vigor_prescriptions SET status = 'cancelled',"
            " cancel_reason = ? WHERE id = ?",
            (reason, int(row["id"])),
        )
        _audit(
            store,
            args.actor,
            "prescription.cancel",
            "vigor_prescriptions",
            int(row["id"]),
            code=row["code"],
            scan=row["scan_code"],
            input_kind=row["input_kind"],
            reason=reason,
        )
    return {
        "prescription": prescription_view(store, get_prescription(store, args.code))
    }


def show_prescription(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    return {
        "prescription": prescription_view(store, get_prescription(store, args.code))
    }


def list_prescriptions(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    sql = _PRESCRIPTION_SELECT + " WHERE 1 = 1"
    params: list[Any] = []
    if args.scan:
        sql += " AND p.scan_id = ?"
        params.append(int(get_scan(store, args.scan)["id"]))
    if args.block:
        sql += " AND s.block_id = ?"
        params.append(int(get_block(store, args.block)["id"]))
    if args.input:
        sql += " AND p.input_kind = ?"
        params.append(require_choice(args.input, "input", INPUT_KINDS))
    if args.status:
        sql += " AND p.status = ?"
        params.append(require_choice(args.status, "status", PRESCRIPTION_STATUSES))
    rows = store.all(sql + " ORDER BY p.planned_on DESC, p.id DESC", tuple(params))
    items = [prescription_view(store, row) for row in rows]
    if args.variance_flagged:
        items = [item for item in items if item["variance_flagged"]]
    return {"prescriptions": items}


def harvest_plan(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    scan = get_scan(store, args.scan)
    if scan["status"] == "void":
        raise TransitionError(
            f"vigor scan {scan['code']} is void; no pick order is"
            " planned from a discarded map"
        )
    zones = _live_zones(store, int(scan["id"]))
    if not zones:
        raise ValidationError(
            f"scan {scan['code']} has no live zones; zone it before"
            " planning a differential pick"
        )
    # Low-vigor ground ripens first, high-vigor hangs longest, so
    # the suggested order runs mean index ascending.
    ranked = sorted(zones, key=lambda zone: int(zone["mean_index"]))
    picks: list[dict[str, Any]] = []
    total_milli_tonnes = 0
    estimated = 0
    for position, zone in enumerate(ranked, start=1):
        view = zone_view(zone)
        view["pick_order"] = position
        view["rationale"] = (
            "lowest vigor ripens first"
            if position == 1 and len(ranked) > 1
            else "highest vigor hangs longest"
            if position == len(ranked) and len(ranked) > 1
            else "mid vigor picks between the extremes"
        )
        if zone["yield_centi_t_ha"] is not None:
            area = _zone_area_centi_ha(
                int(scan["block_area_m2"]), int(zone["share_centi_pct"])
            )
            total_milli_tonnes += int(zone["yield_centi_t_ha"]) * area // 10
            estimated += 1
        picks.append(view)
    share, fully, _ = _zoning(store, int(scan["id"]))
    return {
        "scan": scan_view(store, scan),
        "fully_zoned": fully,
        "zoned_share_pct": format_scaled(share, 100),
        "picks": picks,
        "zones_with_yield_estimate": estimated,
        "expected_tonnes": (
            format_scaled(total_milli_tonnes, 1000) if estimated else None
        ),
    }


def list_kinds(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    return {
        "sources": [
            {"source": source, "states_cloud_cover": source in SKY_SOURCES}
            for source in SOURCES
        ],
        "satellite_cloud_max_pct": format_scaled(SATELLITE_CLOUD_MAX_CENTI_PCT, 100),
        "indexes": [
            {
                "index_kind": kind,
                "range": [
                    _format_index(kind, INDEX_RANGE[kind][0]),
                    _format_index(kind, INDEX_RANGE[kind][1]),
                ],
                "vigor_thresholds": {
                    "weak_below": _format_index(kind, VIGOR_THRESHOLDS[kind][0]),
                    "moderate_below": _format_index(kind, VIGOR_THRESHOLDS[kind][1]),
                    "strong_below": _format_index(kind, VIGOR_THRESHOLDS[kind][2]),
                    "excessive_from": _format_index(kind, VIGOR_THRESHOLDS[kind][2]),
                },
            }
            for kind in INDEX_KINDS
        ],
        "uniformity_bands": [
            {"band": "uniform", "cv_pct_below": "10"},
            {"band": "moderate", "cv_pct_below": "20"},
            {"band": "variable", "cv_pct_below": "35"},
            {"band": "highly_variable", "cv_pct_below": None},
        ],
        "zone_classes": list(ZONE_CLASSES),
        "input_kinds": [
            {
                "input_kind": kind,
                "rate_unit": INPUT_SPECS[kind]["rate_unit"],
                "rate_cap": format_scaled(
                    int(INPUT_SPECS[kind]["rate_cap"]),
                    int(INPUT_SPECS[kind]["rate_scale"]),
                ),
                "direction": INPUT_SPECS[kind]["direction"],
                "total_unit": INPUT_SPECS[kind]["total_unit"],
                "approval_threshold": format_scaled(
                    int(INPUT_SPECS[kind]["approval_threshold_milli"]), 1000
                ),
            }
            for kind in INPUT_KINDS
        ],
        "variance_flag_pct": format_scaled(VARIANCE_FLAG_DECI_PCT, 10),
    }


def report(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    year: int | None = None
    if args.year:
        year = require_int(
            parse_scaled(args.year, "year", 1), "year", minimum=1900, maximum=2100
        )
    scan_sql = _SCAN_SELECT + " WHERE s.status = 'live'"
    params: list[Any] = []
    if year is not None:
        scan_sql += " AND substr(s.scanned_on, 1, 4) = ?"
        params.append(str(year))
    scans = [
        scan_view(store, row)
        for row in store.all(scan_sql + " ORDER BY s.scanned_on, s.id", tuple(params))
    ]
    by_source = {source: 0 for source in SOURCES}
    by_index = {kind: 0 for kind in INDEX_KINDS}
    by_uniformity = {band: 0 for band in UNIFORMITY_BANDS}
    by_class = {klass: 0 for klass in VIGOR_CLASSES}
    for item in scans:
        by_source[str(item["source"])] += 1
        by_index[str(item["index_kind"])] += 1
        by_uniformity[str(item["uniformity"])] += 1
        by_class[str(item["vigor_class"])] += 1
    prescription_sql = _PRESCRIPTION_SELECT + " WHERE s.status = 'live'"
    prescription_params: list[Any] = []
    if year is not None:
        prescription_sql += " AND substr(p.planned_on, 1, 4) = ?"
        prescription_params.append(str(year))
    prescriptions = [
        prescription_view(store, row)
        for row in store.all(
            prescription_sql + " ORDER BY p.planned_on, p.id",
            tuple(prescription_params),
        )
    ]
    by_status = {status: 0 for status in PRESCRIPTION_STATUSES}
    by_input = {kind: 0 for kind in INPUT_KINDS}
    planned_milli_by_kind = {kind: 0 for kind in INPUT_KINDS}
    applied_milli_by_kind = {kind: 0 for kind in INPUT_KINDS}
    for item in prescriptions:
        by_status[str(item["status"])] += 1
        by_input[str(item["input_kind"])] += 1
        if item["status"] in ("planned", "approved", "applied"):
            planned_milli_by_kind[str(item["input_kind"])] += round(
                float(str(item["planned_total"])) * 1000
            )
        if item["status"] == "applied" and item["actual_total"] is not None:
            applied_milli_by_kind[str(item["input_kind"])] += round(
                float(str(item["actual_total"])) * 1000
            )
    blocks = store.all("SELECT * FROM blocks WHERE status != 'retired' ORDER BY code")
    latest: list[dict[str, Any]] = []
    never_scanned: list[str] = []
    highly_variable: list[dict[str, Any]] = []
    for block in blocks:
        row = store.one(
            _SCAN_SELECT + " WHERE s.block_id = ? AND s.status = 'live'"
            " ORDER BY s.scanned_on DESC, s.id DESC LIMIT 1",
            (int(block["id"]),),
        )
        if row is None:
            never_scanned.append(str(block["code"]))
            continue
        view = scan_view(store, row)
        latest.append(
            {
                "block": block["code"],
                "scan": view["code"],
                "scanned_on": view["scanned_on"],
                "index_kind": view["index_kind"],
                "mean_index": view["mean_index"],
                "vigor_class": view["vigor_class"],
                "uniformity": view["uniformity"],
                "fully_zoned": view["fully_zoned"],
            }
        )
        if view["uniformity"] == "highly_variable" and not view["fully_zoned"]:
            highly_variable.append(
                {
                    "block": block["code"],
                    "scan": view["code"],
                    "cv_pct": view["cv_pct"],
                    "zoned_share_pct": view["zoned_share_pct"],
                }
            )
    return {
        "year": year,
        "scans": len(scans),
        "scans_by_source": by_source,
        "scans_by_index": by_index,
        "scans_by_uniformity": by_uniformity,
        "scans_by_vigor_class": by_class,
        "fully_zoned_scans": sum(1 for item in scans if item["fully_zoned"]),
        "partially_zoned_scans": sum(
            1 for item in scans if not item["fully_zoned"] and int(item["zones"]) > 0
        ),
        "unzoned_scans": sum(1 for item in scans if int(item["zones"]) == 0),
        "zoned_pct_of_scans": percent(
            sum(1 for item in scans if item["fully_zoned"]), len(scans)
        ),
        "prescriptions": len(prescriptions),
        "prescriptions_by_status": by_status,
        "prescriptions_by_input": by_input,
        "planned_totals": {
            kind: {
                "total": format_scaled(planned_milli_by_kind[kind], 1000),
                "unit": INPUT_SPECS[kind]["total_unit"],
            }
            for kind in INPUT_KINDS
        },
        "applied_totals": {
            kind: {
                "total": format_scaled(applied_milli_by_kind[kind], 1000),
                "unit": INPUT_SPECS[kind]["total_unit"],
            }
            for kind in INPUT_KINDS
        },
        "variance_flagged": [
            item for item in prescriptions if item["variance_flagged"]
        ],
        "blocks_never_scanned": never_scanned,
        "highly_variable_needing_zoning": highly_variable,
        "latest_scan_per_block": latest,
    }


def register(sub: argparse._SubParsersAction[Any]) -> None:
    top = sub.add_parser(
        "vigor",
        help="vigor scans, management zones and variable-rate prescriptions",
    ).add_subparsers(dest="vigor_command", required=True)
    scan = top.add_parser("scan", help="vigor scans").add_subparsers(
        dest="scan_command", required=True
    )
    p = scan.add_parser("add", help="record a vigor scan")
    p.add_argument("code")
    p.add_argument("--block", required=True)
    p.add_argument("--source", required=True, choices=SOURCES)
    p.add_argument("--index", required=True, choices=INDEX_KINDS)
    p.add_argument("--stage", required=True, choices=STAGES)
    p.add_argument("--mean", required=True, help="mean index across the block")
    p.add_argument("--min", required=True, help="minimum index")
    p.add_argument("--max", required=True, help="maximum index")
    p.add_argument("--cv-pct", required=True, help="coefficient of variation, %")
    p.add_argument("--resolution-cm", required=True, help="ground resolution, cm/px")
    p.add_argument("--cloud-cover-pct", help="satellite/drone only, %")
    p.add_argument("--override-reason", help="for a cloudy satellite scene")
    p.add_argument("--on", help="scanned YYYY-MM-DD")
    p.add_argument("--notes")
    p.set_defaults(handler=add_scan)
    p = scan.add_parser("show", help="one scan, its zones and prescriptions")
    p.add_argument("code")
    p.set_defaults(handler=show_scan)
    p = scan.add_parser("list", help="list vigor scans")
    p.add_argument("--block")
    p.add_argument("--source", choices=SOURCES)
    p.add_argument("--index", choices=INDEX_KINDS)
    p.add_argument("--stage", choices=STAGES)
    p.add_argument("--status", choices=SCAN_STATUSES)
    p.add_argument("--uniformity", choices=UNIFORMITY_BANDS)
    p.add_argument("--vigor-class", choices=VIGOR_CLASSES)
    p.add_argument("--year")
    p.add_argument("--fully-zoned", action="store_true")
    p.add_argument("--include-void", action="store_true")
    p.set_defaults(handler=list_scans)
    p = scan.add_parser("void", help="void a mistaken scan")
    p.add_argument("code")
    p.add_argument("--reason", required=True)
    p.set_defaults(handler=void_scan)
    zone = top.add_parser("zone", help="management zones").add_subparsers(
        dest="zone_command", required=True
    )
    p = zone.add_parser("add", help="carve a management zone from a scan")
    p.add_argument("code")
    p.add_argument("--scan", required=True)
    p.add_argument("--class", required=True, choices=ZONE_CLASSES, dest="zone_class")
    p.add_argument("--share-pct", required=True, help="share of the block, %")
    p.add_argument("--mean", required=True, help="mean index within the zone")
    p.add_argument("--yield-t-ha", help="estimated yield, t/ha")
    p.add_argument("--notes")
    p.set_defaults(handler=add_zone)
    p = zone.add_parser("show", help="one management zone")
    p.add_argument("code")
    p.set_defaults(handler=show_zone)
    p = zone.add_parser("list", help="list management zones")
    p.add_argument("--scan")
    p.add_argument("--block")
    p.add_argument("--class", choices=ZONE_CLASSES, dest="zone_class")
    p.add_argument("--include-void", action="store_true")
    p.set_defaults(handler=list_zones)
    p = zone.add_parser("void", help="void a mistaken zone")
    p.add_argument("code")
    p.add_argument("--reason", required=True)
    p.set_defaults(handler=void_zone)
    prescription = top.add_parser(
        "prescription", help="variable-rate prescriptions"
    ).add_subparsers(dest="prescription_command", required=True)
    p = prescription.add_parser("plan", help="plan per-zone rates from a scan")
    p.add_argument("code")
    p.add_argument("--scan", required=True)
    p.add_argument("--input", required=True, choices=INPUT_KINDS)
    p.add_argument("--rate-low", required=True)
    p.add_argument("--rate-medium", required=True)
    p.add_argument("--rate-high", required=True)
    p.add_argument("--planned-on", required=True, help="YYYY-MM-DD")
    p.add_argument("--notes")
    p.set_defaults(handler=plan_prescription)
    p = prescription.add_parser("approve", help="approve a planned prescription")
    p.add_argument("code")
    p.add_argument("--on", help="approved YYYY-MM-DD")
    p.set_defaults(handler=approve_prescription)
    p = prescription.add_parser("apply", help="record an application")
    p.add_argument("code")
    p.add_argument(
        "--actual-total", required=True, help="actual total quantity applied"
    )
    p.add_argument("--on", help="applied YYYY-MM-DD")
    p.set_defaults(handler=apply_prescription)
    p = prescription.add_parser("cancel", help="cancel a live prescription")
    p.add_argument("code")
    p.add_argument("--reason", required=True)
    p.set_defaults(handler=cancel_prescription)
    p = prescription.add_parser("show", help="one prescription")
    p.add_argument("code")
    p.set_defaults(handler=show_prescription)
    p = prescription.add_parser("list", help="list prescriptions")
    p.add_argument("--scan")
    p.add_argument("--block")
    p.add_argument("--input", choices=INPUT_KINDS)
    p.add_argument("--status", choices=PRESCRIPTION_STATUSES)
    p.add_argument("--variance-flagged", action="store_true")
    p.set_defaults(handler=list_prescriptions)
    p = top.add_parser(
        "harvest-plan", help="zones ranked into a differential pick order"
    )
    p.add_argument("--scan", required=True)
    p.set_defaults(handler=harvest_plan)
    p = top.add_parser("kinds", help="index bands, input kinds, caps, direction")
    p.set_defaults(handler=list_kinds)
    p = top.add_parser("report", help="vigor season summary")
    p.add_argument("--year")
    p.set_defaults(handler=report)
