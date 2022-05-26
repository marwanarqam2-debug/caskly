"""Crop estimation: forecasting yield before the pickers arrive.

An estimate is built from a field sample -- vines walked, bunches per
vine counted, average bunch weight from a weighed sample -- and
scaled to the whole planting (or block): kilograms per vine, total
tonnes and tonnes per hectare. The sampled share of the vines drives
a confidence band, so a forecast from twelve vines is visibly weaker
than one from two hundred.

Estimates move draft -> confirmed -> superseded (confirming a newer
estimate for the same scope and season supersedes the old one, so
there is always at most one live forecast per scope), or void with a
reason. The season report puts the confirmed forecast beside the
actual harvested weight from harvest picks, with the variance, so
next year's sampling can be calibrated against what really came in.
"""

from __future__ import annotations

import argparse
import sqlite3
from typing import Any

from caskly.common import get_block, get_planting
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

METHODS = ("bunch_count", "berry_sample", "lag_phase", "historical")
STATUSES = ("draft", "confirmed", "superseded", "void")


def _scope_vines(store: Store, row: sqlite3.Row) -> tuple[int, int]:
    """(live vines, area m2) the estimate scales over."""
    if row["planting_id"] is not None:
        planting = get_planting(store, int(row["planting_id"]))
        block = get_block(store, str(row["block_code"]))
        live = int(
            store.scalar(
                "SELECT COALESCE(SUM(vine_count), 0) FROM plantings"
                " WHERE block_id = ? AND status != 'removed'",
                (row["block_id"],),
            )
            or 0
        )
        vines = int(planting["vine_count"])
        area = int(block["area_m2"])
        if live > 0:
            area = max(1, round(area * vines / live))
        return vines, area
    vines = int(
        store.scalar(
            "SELECT COALESCE(SUM(vine_count), 0) FROM plantings"
            " WHERE block_id = ? AND status != 'removed'",
            (row["block_id"],),
        )
        or 0
    )
    block = get_block(store, str(row["block_code"]))
    return vines, int(block["area_m2"])


def _forecast_grams(store: Store, row: sqlite3.Row) -> int:
    vines, _area = _scope_vines(store, row)
    # bunches/vine (x10) * bunch grams * vines / 10, in grams.
    return round(
        int(row["bunches_per_vine_x10"]) * int(row["bunch_weight_grams"]) * vines / 10
    )


def _actual_grams(store: Store, row: sqlite3.Row) -> int:
    sql = (
        "SELECT COALESCE(SUM(kg_grams), 0) FROM harvest_picks"
        " WHERE block_id = ? AND substr(picked_on, 1, 4) = ?"
        " AND status != 'rejected'"
    )
    params: list[Any] = [row["block_id"], str(row["season"])]
    if row["planting_id"] is not None:
        sql += " AND planting_id = ?"
        params.append(row["planting_id"])
    return int(store.scalar(sql, tuple(params)) or 0)


def estimate_view(store: Store, row: sqlite3.Row) -> dict[str, Any]:
    data = row_dict(row) or {}
    vines, area_m2 = _scope_vines(store, row)
    forecast_g = _forecast_grams(store, row)
    actual_g = _actual_grams(store, row)
    sampled = int(data.pop("vines_sampled"))
    bunches_x10 = int(data.pop("bunches_per_vine_x10"))
    bunch_g = int(data.pop("bunch_weight_grams"))
    data["vines_sampled"] = sampled
    data["bunches_per_vine"] = format_scaled(bunches_x10, 10)
    data["bunch_weight_grams"] = bunch_g
    data["scope_vines"] = vines
    data["sample_pct"] = percent(sampled, vines)
    data["confidence"] = (
        "high"
        if percent(sampled, vines) >= 3
        else "medium"
        if percent(sampled, vines) >= 1
        else "low"
    )
    data["kg_per_vine"] = format_scaled(round(bunches_x10 * bunch_g / 100), 100)
    data["forecast_kg"] = format_scaled(forecast_g, 1000)
    data["forecast_tonnes"] = format_scaled(round(forecast_g / 1000), 1000)
    data["forecast_t_per_ha"] = (
        format_scaled(round(forecast_g * 10 / area_m2), 1000) if area_m2 else None
    )
    target = data.pop("target_t_per_ha_x100")
    data["target_t_per_ha"] = (
        None if target is None else format_scaled(int(target), 100)
    )
    if target is not None and area_m2:
        target_g = int(target) * area_m2  # t/ha x100 over m2 -> grams
        data["vs_target_pct"] = percent(forecast_g, target_g)
    else:
        data["vs_target_pct"] = None
    data["actual_kg"] = format_scaled(actual_g, 1000) if actual_g else None
    data["variance_pct"] = (
        round((actual_g - forecast_g) * 100 / forecast_g, 1)
        if actual_g and forecast_g
        else None
    )
    warnings: list[str] = []
    if data["confidence"] == "low":
        warnings.append(
            "sample covers under 1% of vines; walk more rows before"
            " committing pickers or tank space"
        )
    if data["vs_target_pct"] is not None and data["vs_target_pct"] > 120:
        warnings.append(
            "forecast is over 120% of target yield; consider crop"
            " thinning for quality"
        )
    if data["variance_pct"] is not None and abs(data["variance_pct"]) > 25:
        warnings.append("actual harvest is over 25% away from this forecast")
    data["warnings"] = warnings
    return data


def get_estimate(store: Store, ref: str) -> sqlite3.Row:
    row = store.one(
        "SELECT e.*, b.code AS block_code, v.name AS variety_name"
        " FROM crop_estimates e JOIN blocks b ON b.id = e.block_id"
        " LEFT JOIN plantings p ON p.id = e.planting_id"
        " LEFT JOIN varieties v ON v.id = p.variety_id"
        " WHERE e.code = ? COLLATE NOCASE OR e.id = ?",
        (ref, int(ref) if ref.isdigit() else -1),
    )
    if row is None:
        raise NotFoundError(f"no crop estimate {ref!r}")
    return row


def add_estimate(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    code = require_code(args.code)
    block = get_block(store, args.block)
    if block["status"] == "retired":
        raise TransitionError(f"block {block['code']} is retired")
    season = require_int(args.season, "season", minimum=1900, maximum=2100)
    on_date = parse_date(args.on, "on")
    if on_date.year != season:
        raise ValidationError(f"estimate date {on_date} is not in season {season}")
    method = require_choice(args.method, "method", METHODS)
    planting = None
    if args.planting is not None:
        planting = get_planting(store, args.planting)
        if int(planting["block_id"]) != int(block["id"]):
            raise ValidationError(
                f"planting {args.planting} is in block"
                f" {planting['block_code']}, not {block['code']}"
            )
        if planting["status"] == "removed":
            raise TransitionError(f"planting {args.planting} has been removed")
    scope_vines = (
        int(planting["vine_count"])
        if planting is not None
        else int(
            store.scalar(
                "SELECT COALESCE(SUM(vine_count), 0) FROM plantings"
                " WHERE block_id = ? AND status != 'removed'",
                (block["id"],),
            )
            or 0
        )
    )
    if scope_vines <= 0:
        raise ValidationError(f"block {block['code']} has no live vines to estimate")
    sampled = require_int(args.vines_sampled, "vines-sampled", minimum=1)
    if sampled > scope_vines:
        raise ValidationError(
            f"vines-sampled {sampled} exceeds the {scope_vines} vines in scope"
        )
    bunches_x10 = parse_scaled(
        args.bunches_per_vine, "bunches-per-vine", 10, minimum=0, maximum=1000
    )
    bunch_g = require_int(
        args.bunch_weight_g, "bunch-weight-g", minimum=1, maximum=5000
    )
    target_x100 = (
        None
        if args.target_t_per_ha is None
        else parse_scaled(args.target_t_per_ha, "target-t-per-ha", 100, minimum=1)
    )
    with store.write(args.actor):
        try:
            cur = store.conn.execute(
                "INSERT INTO crop_estimates (code, block_id, planting_id,"
                " season, estimated_on, method, vines_sampled,"
                " bunches_per_vine_x10, bunch_weight_grams,"
                " target_t_per_ha_x100, notes, created_at)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    code,
                    block["id"],
                    None if planting is None else planting["id"],
                    season,
                    on_date.isoformat(),
                    method,
                    sampled,
                    bunches_x10,
                    bunch_g,
                    target_x100,
                    optional_text(args.notes),
                    now_iso(),
                ),
            )
        except sqlite3.IntegrityError as exc:
            raise conflict_or_validation(
                exc, f"crop estimate {code} already exists"
            ) from exc
        store.audit(
            args.actor,
            "estimate.add",
            "crop_estimates",
            int(cur.lastrowid or 0),
            {"code": code, "block": block["code"], "season": season},
        )
    return {"estimate": estimate_view(store, get_estimate(store, code))}


def confirm_estimate(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    est = get_estimate(store, args.code)
    if est["status"] != "draft":
        raise TransitionError(f"estimate {est['code']} is {est['status']}, not draft")
    with store.write(args.actor):
        superseded = store.all(
            "SELECT id, code FROM crop_estimates WHERE block_id = ?"
            " AND season = ? AND status = 'confirmed'"
            " AND COALESCE(planting_id, -1) = COALESCE(?, -1)",
            (est["block_id"], est["season"], est["planting_id"]),
        )
        for old in superseded:
            store.conn.execute(
                "UPDATE crop_estimates SET status = 'superseded' WHERE id = ?",
                (old["id"],),
            )
            store.audit(
                args.actor,
                "estimate.supersede",
                "crop_estimates",
                int(old["id"]),
                {"code": old["code"], "by": est["code"]},
            )
        store.conn.execute(
            "UPDATE crop_estimates SET status = 'confirmed' WHERE id = ?",
            (est["id"],),
        )
        store.audit(
            args.actor,
            "estimate.confirm",
            "crop_estimates",
            int(est["id"]),
            {"code": est["code"]},
        )
    return {"estimate": estimate_view(store, get_estimate(store, args.code))}


def void_estimate(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    est = get_estimate(store, args.code)
    if est["status"] == "void":
        raise TransitionError(f"estimate {est['code']} is already void")
    reason = require_text(args.reason, "reason")
    with store.write(args.actor):
        store.conn.execute(
            "UPDATE crop_estimates SET status = 'void', void_reason = ?"
            " WHERE id = ?",
            (reason, est["id"]),
        )
        store.audit(
            args.actor,
            "estimate.void",
            "crop_estimates",
            int(est["id"]),
            {"code": est["code"], "reason": reason},
        )
    return {"estimate": estimate_view(store, get_estimate(store, args.code))}


def list_estimates(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    sql = (
        "SELECT e.*, b.code AS block_code, v.name AS variety_name"
        " FROM crop_estimates e JOIN blocks b ON b.id = e.block_id"
        " LEFT JOIN plantings p ON p.id = e.planting_id"
        " LEFT JOIN varieties v ON v.id = p.variety_id WHERE 1 = 1"
    )
    params: list[Any] = []
    if args.block:
        sql += " AND e.block_id = ?"
        params.append(get_block(store, args.block)["id"])
    if args.season:
        sql += " AND e.season = ?"
        params.append(args.season)
    if args.status:
        sql += " AND e.status = ?"
        params.append(require_choice(args.status, "status", STATUSES))
    elif not args.include_void:
        sql += " AND e.status != 'void'"
    rows = store.all(
        sql + " ORDER BY e.season DESC, e.estimated_on DESC, e.id DESC", tuple(params)
    )
    return {"estimates": [estimate_view(store, row) for row in rows]}


def show_estimate(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    return {"estimate": estimate_view(store, get_estimate(store, args.code))}


def report(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    season = require_int(args.season, "season", minimum=1900, maximum=2100)
    rows = store.all(
        "SELECT e.*, b.code AS block_code, v.name AS variety_name"
        " FROM crop_estimates e JOIN blocks b ON b.id = e.block_id"
        " LEFT JOIN plantings p ON p.id = e.planting_id"
        " LEFT JOIN varieties v ON v.id = p.variety_id"
        " WHERE e.season = ? AND e.status = 'confirmed'"
        " ORDER BY b.code, e.planting_id",
        (season,),
    )
    views = [estimate_view(store, row) for row in rows]
    forecast_g = sum(_forecast_grams(store, row) for row in rows)
    actual_g = sum(_actual_grams(store, row) for row in rows)
    unestimated = store.all(
        "SELECT b.code FROM blocks b WHERE b.status != 'retired'"
        " AND EXISTS (SELECT 1 FROM plantings p WHERE p.block_id = b.id"
        "   AND p.status != 'removed')"
        " AND NOT EXISTS (SELECT 1 FROM crop_estimates e"
        "   WHERE e.block_id = b.id AND e.season = ?"
        "   AND e.status = 'confirmed') ORDER BY b.code",
        (season,),
    )
    return {
        "season": season,
        "confirmed": views,
        "forecast_tonnes": format_scaled(round(forecast_g / 1000), 1000),
        "actual_tonnes": format_scaled(round(actual_g / 1000), 1000),
        "variance_pct": (
            round((actual_g - forecast_g) * 100 / forecast_g, 1)
            if actual_g and forecast_g
            else None
        ),
        "blocks_without_confirmed_estimate": [str(r["code"]) for r in unestimated],
    }


def register(sub: argparse._SubParsersAction[Any]) -> None:
    est = sub.add_parser("estimate", help="crop yield estimation").add_subparsers(
        dest="estimate_command", required=True
    )
    p = est.add_parser("add", help="record a sampled yield estimate")
    p.add_argument("code")
    p.add_argument("--block", required=True)
    p.add_argument("--planting", type=int)
    p.add_argument("--season", type=int, required=True)
    p.add_argument("--on", required=True, help="YYYY-MM-DD")
    p.add_argument("--method", choices=METHODS, default="bunch_count")
    p.add_argument("--vines-sampled", type=int, required=True)
    p.add_argument("--bunches-per-vine", required=True)
    p.add_argument("--bunch-weight-g", type=int, required=True)
    p.add_argument("--target-t-per-ha")
    p.add_argument("--notes")
    p.set_defaults(handler=add_estimate)
    p = est.add_parser("confirm", help="confirm (supersedes prior confirmed)")
    p.add_argument("code")
    p.set_defaults(handler=confirm_estimate)
    p = est.add_parser("void", help="void a mistaken estimate")
    p.add_argument("code")
    p.add_argument("--reason", required=True)
    p.set_defaults(handler=void_estimate)
    p = est.add_parser("list", help="list estimates")
    p.add_argument("--block")
    p.add_argument("--season", type=int)
    p.add_argument("--status", choices=STATUSES)
    p.add_argument("--include-void", action="store_true")
    p.set_defaults(handler=list_estimates)
    p = est.add_parser("show", help="show one estimate")
    p.add_argument("code")
    p.set_defaults(handler=show_estimate)
    p = est.add_parser("report", help="confirmed forecast vs actual harvest")
    p.add_argument("--season", type=int, required=True)
    p.set_defaults(handler=report)
