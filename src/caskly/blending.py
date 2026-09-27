"""Blending: trial recipes, approval and execution against real lots.

A blend plan draws measured shares of existing cellar lots into a
destination lot (an existing lot to credit, or a new lot created on
execution; see :mod:`caskly.blend_execution`). Component percentages
must sum to 100 within a small tolerance before approval, draws are
normalised to the target volume so millilitres conserve exactly, no
component may draw more than its source holds (checked at approval
and again at execution), and executed/cancelled plans are immutable.
``blend trial`` scales a recipe to any volume without touching the
cellar, flagging components that could not supply their share.
"""

from __future__ import annotations

import argparse
import sqlite3
from typing import Any

from caskly.cellar import LOT_STYLES, get_lot, get_vessel
from caskly.common import litres, parse_litres, resolve_ref
from caskly.errors import (
    InsufficientError,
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
    parse_scaled,
    require_choice,
    require_code,
    require_int,
    require_text,
)

BLEND_STATUSES = ("draft", "approved", "executed", "cancelled")
SOURCE_STATUSES = ("fermenting", "ageing", "ready")
DESTINATION_STATUSES = ("ageing", "ready")
# Percentages are stored x100; a recipe may be approved when the sum
# is within 0.50 points of 100 (rounding in the trial bench notes).
PERCENT_TOLERANCE_X100 = 50
FULL_PERCENT_X100 = 10000


def get_plan(store: Store, ref: str) -> sqlite3.Row:
    """Resolve a blend plan by code (case-insensitive) or numeric id."""
    return resolve_ref(
        store,
        "SELECT b.*, d.code AS destination_lot_code, v.code AS"
        " destination_vessel_code FROM blend_plans b LEFT JOIN wine_lots d ON"
        " d.id = b.destination_lot_id LEFT JOIN vessels v ON v.id ="
        " b.destination_vessel_id",
        ref,
        "blend plan",
        key="b.code",
    )


def components_of(store: Store, plan_id: int) -> list[sqlite3.Row]:
    return store.all(
        "SELECT c.*, l.code AS source_code, l.name AS source_name,"
        " l.vintage AS source_vintage, l.style AS source_style,"
        " l.status AS source_status, l.volume_ml AS source_volume_ml,"
        " l.vessel_id AS source_vessel_id FROM blend_components c"
        " JOIN wine_lots l ON l.id = c.source_lot_id"
        " WHERE c.plan_id = ? ORDER BY c.percent_x100 DESC, c.id",
        (plan_id,),
    )


def draws_for(components: list[sqlite3.Row], target_ml: int) -> dict[int, int]:
    """Normalised per-component draws summing exactly to ``target_ml``."""
    total_pct = sum(int(row["percent_x100"]) for row in components)
    draws: dict[int, int] = {}
    for row in components:
        draws[int(row["id"])] = (
            target_ml * int(row["percent_x100"]) // total_pct if total_pct else 0
        )
    remainder = target_ml - sum(draws.values())
    if components and remainder:
        largest = max(components, key=lambda row: int(row["percent_x100"]))
        draws[int(largest["id"])] += remainder
    return draws


def plan_view(store: Store, plan: sqlite3.Row) -> dict[str, Any]:
    data = row_dict(plan) or {}
    target_ml = int(data.pop("target_volume_ml"))
    data["target_l"] = litres(target_ml)
    components = components_of(store, int(plan["id"]))
    draws = draws_for(components, target_ml)
    views: list[dict[str, Any]] = []
    for row in components:
        view = row_dict(row) or {}
        view["percent"] = format_scaled(int(view.pop("percent_x100")), 100)
        drawn = view.pop("drawn_ml")
        view["drawn_l"] = None if drawn is None else litres(int(drawn))
        view["planned_draw_l"] = litres(draws[int(row["id"])])
        view["source_volume_l"] = litres(int(view.pop("source_volume_ml")))
        views.append(view)
    data["components"] = views
    total_pct = sum(int(row["percent_x100"]) for row in components)
    data["percent_total"] = format_scaled(total_pct, 100)
    data["percent_ok"] = abs(total_pct - FULL_PERCENT_X100) <= PERCENT_TOLERANCE_X100
    return data


def _require_draft(plan: sqlite3.Row, action: str) -> None:
    if plan["status"] != "draft":
        raise TransitionError(
            f"blend {plan['code']} is {plan['status']}; {action} needs a "
            "draft plan (executed and cancelled blends are immutable)"
        )


def validate_recipe(
    store: Store, plan: sqlite3.Row, *, check_volume: bool
) -> list[sqlite3.Row]:
    """Shared approval/execution guards; returns the components."""
    components = components_of(store, int(plan["id"]))
    if len(components) < 2:
        raise ValidationError(
            f"blend {plan['code']} needs at least two components, "
            f"has {len(components)}"
        )
    total_pct = sum(int(row["percent_x100"]) for row in components)
    if abs(total_pct - FULL_PERCENT_X100) > PERCENT_TOLERANCE_X100:
        raise ValidationError(
            f"blend {plan['code']} percentages sum to "
            f"{format_scaled(total_pct, 100)}, not 100 "
            f"(tolerance {format_scaled(PERCENT_TOLERANCE_X100, 100)})"
        )
    draws = draws_for(components, int(plan["target_volume_ml"]))
    for row in components:
        if row["source_status"] not in SOURCE_STATUSES:
            raise TransitionError(
                f"source lot {row['source_code']} is {row['source_status']}; "
                "blending needs a fermenting, ageing or ready lot"
            )
        if check_volume and draws[int(row["id"])] > int(row["source_volume_ml"]):
            raise InsufficientError(
                f"blend {plan['code']} draws {litres(draws[int(row['id'])])} L "
                f"from lot {row['source_code']}, which holds only "
                f"{litres(int(row['source_volume_ml']))} L"
            )
    return components


def blend_warnings(components: list[sqlite3.Row]) -> list[str]:
    warnings: list[str] = []
    vintages = {int(row["source_vintage"]) for row in components}
    if len(vintages) > 1:
        warnings.append(
            "components span vintages "
            + ", ".join(str(year) for year in sorted(vintages))
            + "; check labelling rules for the blend vintage"
        )
    styles = {str(row["source_style"]) for row in components}
    if len(styles) > 1:
        warnings.append("components mix styles: " + ", ".join(sorted(styles)))
    return warnings


def add_plan(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    code = require_code(args.code)
    target_ml = parse_litres(args.target_l, "target-l")
    if target_ml <= 0:
        raise ValidationError("target-l must be positive")
    if bool(args.dest_lot) == bool(args.new_lot):
        raise ValidationError(
            "pass exactly one of --dest-lot LOT (credit an existing lot) "
            "or --new-lot CODE (create the blend lot on execution)"
        )
    destination = get_lot(store, args.dest_lot) if args.dest_lot else None
    if destination is not None and destination["status"] in (
        "bottled",
        "archived",
    ):
        raise TransitionError(
            f"destination lot {destination['code']} is "
            f"{destination['status']}; it cannot receive a blend"
        )
    new_code = require_code(args.new_lot, "new-lot") if args.new_lot else None
    if new_code is not None:
        existing = store.one(
            "SELECT code FROM wine_lots WHERE code = ? COLLATE NOCASE",
            (new_code,),
        )
        if existing is not None:
            raise ValidationError(
                f"lot {new_code!r} already exists; use --dest-lot to credit it"
            )
        if args.vintage is None:
            raise ValidationError("--vintage is required with --new-lot")
    vessel = get_vessel(store, args.vessel) if args.vessel else None
    if vessel is not None and destination is not None:
        raise ValidationError(
            "--vessel only applies to a new blend lot; an existing "
            "destination keeps its own vessel"
        )
    with store.write(args.actor):
        try:
            cur = store.conn.execute(
                "INSERT INTO blend_plans (code, name, target_volume_ml,"
                " destination_lot_id, new_lot_code, new_lot_name,"
                " new_lot_vintage, new_lot_style, new_lot_status,"
                " destination_vessel_id, notes, created_at)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    code,
                    require_text(args.name, "name"),
                    target_ml,
                    None if destination is None else destination["id"],
                    new_code,
                    optional_text(args.dest_name),
                    (
                        None
                        if args.vintage is None
                        else require_int(
                            args.vintage, "vintage", minimum=1900, maximum=2100
                        )
                    ),
                    (
                        None
                        if new_code is None
                        else require_choice(args.style, "style", LOT_STYLES)
                    ),
                    (
                        None
                        if new_code is None
                        else require_choice(
                            args.dest_status, "dest-status", DESTINATION_STATUSES
                        )
                    ),
                    None if vessel is None else vessel["id"],
                    optional_text(args.notes),
                    now_iso(),
                ),
            )
        except sqlite3.IntegrityError as exc:
            raise conflict_or_validation(
                exc, f"blend plan {code!r} already exists"
            ) from exc
        plan_id = int(cur.lastrowid or 0)
        store.audit(
            args.actor,
            "blending.plan_add",
            "blend_plan",
            plan_id,
            {"code": code, "target_l": litres(target_ml)},
        )
    return {"blend": plan_view(store, get_plan(store, code))}


def list_plans(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    sql = (
        "SELECT b.*, d.code AS destination_lot_code,"
        " v.code AS destination_vessel_code FROM blend_plans b"
        " LEFT JOIN wine_lots d ON d.id = b.destination_lot_id"
        " LEFT JOIN vessels v ON v.id = b.destination_vessel_id WHERE 1 = 1"
    )
    params: list[Any] = []
    if args.status:
        sql += " AND b.status = ?"
        params.append(require_choice(args.status, "status", BLEND_STATUSES))
    rows = store.all(sql + " ORDER BY b.id DESC", tuple(params))
    return {"blends": [plan_view(store, row) for row in rows]}


def show_plan(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    plan = get_plan(store, args.code)
    return {
        "blend": plan_view(store, plan),
        "warnings": blend_warnings(components_of(store, int(plan["id"]))),
    }


def add_component(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    plan = get_plan(store, args.code)
    _require_draft(plan, "adding components")
    lot = get_lot(store, args.lot)
    if lot["status"] not in SOURCE_STATUSES:
        raise TransitionError(
            f"lot {lot['code']} is {lot['status']}; blending needs a "
            "fermenting, ageing or ready lot"
        )
    if plan["destination_lot_id"] is not None and int(
        plan["destination_lot_id"]
    ) == int(lot["id"]):
        raise ValidationError(
            f"lot {lot['code']} is the destination; it cannot also be " "a component"
        )
    if (
        plan["new_lot_code"]
        and str(plan["new_lot_code"]).lower() == str(lot["code"]).lower()
    ):
        raise ValidationError("the new blend lot cannot be its own component")
    percent_x100 = parse_scaled(
        args.percent, "percent", 100, minimum=1, maximum=FULL_PERCENT_X100
    )
    with store.write(args.actor):
        try:
            store.conn.execute(
                "INSERT INTO blend_components (plan_id, source_lot_id,"
                " percent_x100, created_at) VALUES (?, ?, ?, ?)",
                (plan["id"], lot["id"], percent_x100, now_iso()),
            )
        except sqlite3.IntegrityError as exc:
            raise conflict_or_validation(
                exc,
                f"lot {lot['code']} is already a component of blend "
                f"{plan['code']}; remove it before re-adding",
            ) from exc
        store.audit(
            args.actor,
            "blending.component_add",
            "blend_plan",
            int(plan["id"]),
            {
                "code": plan["code"],
                "lot": lot["code"],
                "percent": format_scaled(percent_x100, 100),
            },
        )
    return {"blend": plan_view(store, get_plan(store, args.code))}


def remove_component(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    plan = get_plan(store, args.code)
    _require_draft(plan, "removing components")
    lot = get_lot(store, args.lot)
    with store.write(args.actor):
        cur = store.conn.execute(
            "DELETE FROM blend_components WHERE plan_id = ?" " AND source_lot_id = ?",
            (plan["id"], lot["id"]),
        )
        if cur.rowcount == 0:
            raise NotFoundError(
                f"lot {lot['code']} is not a component of blend {plan['code']}"
            )
        store.audit(
            args.actor,
            "blending.component_remove",
            "blend_plan",
            int(plan["id"]),
            {"code": plan["code"], "lot": lot["code"]},
        )
    return {"blend": plan_view(store, get_plan(store, args.code))}


def approve_plan(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    plan = get_plan(store, args.code)
    _require_draft(plan, "approval")
    with store.write(args.actor):
        # Re-read and re-validate under the write lock: a source
        # lot may have moved since the plan was drafted, and the
        # approval must judge the cellar as it stands now.
        fresh = get_plan(store, args.code)
        _require_draft(fresh, "approval")
        components = validate_recipe(store, fresh, check_volume=True)
        store.conn.execute(
            "UPDATE blend_plans SET status = 'approved' WHERE id = ?",
            (plan["id"],),
        )
        store.audit(
            args.actor,
            "blending.approve",
            "blend_plan",
            int(plan["id"]),
            {"code": plan["code"]},
        )
    return {
        "blend": plan_view(store, get_plan(store, args.code)),
        "warnings": blend_warnings(components),
    }


def cancel_plan(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    plan = get_plan(store, args.code)
    if plan["status"] not in ("draft", "approved"):
        raise TransitionError(
            f"blend {plan['code']} is {plan['status']}; only draft or "
            "approved plans can be cancelled"
        )
    with store.write(args.actor):
        store.conn.execute(
            "UPDATE blend_plans SET status = 'cancelled' WHERE id = ?",
            (plan["id"],),
        )
        store.audit(
            args.actor,
            "blending.cancel",
            "blend_plan",
            int(plan["id"]),
            {"code": plan["code"]},
        )
    return {"blend": plan_view(store, get_plan(store, args.code))}


def trial_blend(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    """Scale a recipe to a trial volume; read-only, flags shortfalls."""
    plan = get_plan(store, args.code)
    if plan["status"] == "cancelled":
        raise TransitionError(f"blend {plan['code']} is cancelled")
    volume_ml = parse_litres(args.volume_l, "volume-l")
    if volume_ml <= 0:
        raise ValidationError("volume-l must be positive")
    components = components_of(store, int(plan["id"]))
    if not components:
        raise ValidationError(f"blend {plan['code']} has no components yet")
    draws = draws_for(components, volume_ml)
    rows: list[dict[str, Any]] = []
    feasible = True
    for row in components:
        draw = draws[int(row["id"])]
        available = int(row["source_volume_ml"])
        enough = draw <= available
        feasible = feasible and enough
        rows.append(
            {
                "source_code": row["source_code"],
                "percent": format_scaled(int(row["percent_x100"]), 100),
                "volume_l": litres(draw),
                "available_l": litres(available),
                "enough": enough,
                "shortfall_l": litres(max(0, draw - available)),
            }
        )
    total_pct = sum(int(row["percent_x100"]) for row in components)
    return {
        "blend_code": plan["code"],
        "trial_volume_l": litres(volume_ml),
        "percent_total": format_scaled(total_pct, 100),
        "percent_ok": abs(total_pct - FULL_PERCENT_X100) <= PERCENT_TOLERANCE_X100,
        "feasible": feasible,
        "components": rows,
        "warnings": blend_warnings(components),
    }


def register(sub: argparse._SubParsersAction[Any]) -> None:
    blend = sub.add_parser("blend", help="blend plans").add_subparsers(
        dest="blend_command", required=True
    )
    p = blend.add_parser("add", help="draft a blend plan")
    p.add_argument("code")
    p.add_argument("--name", required=True)
    p.add_argument("--target-l", required=True)
    p.add_argument("--dest-lot", help="existing lot to credit")
    p.add_argument("--new-lot", help="code for the lot created on execution")
    p.add_argument("--dest-name", help="name for the new blend lot")
    p.add_argument("--vintage", type=int, help="vintage of the new blend lot")
    p.add_argument("--style", choices=LOT_STYLES, default="red")
    p.add_argument("--dest-status", choices=DESTINATION_STATUSES, default="ageing")
    p.add_argument("--vessel", help="vessel for the new blend lot")
    p.add_argument("--notes")
    p.set_defaults(handler=add_plan)
    p = blend.add_parser("list", help="list blend plans")
    p.add_argument("--status", choices=BLEND_STATUSES)
    p.set_defaults(handler=list_plans)
    p = blend.add_parser("show", help="show a blend plan")
    p.add_argument("code")
    p.set_defaults(handler=show_plan)
    p = blend.add_parser("component", help="add a component lot (draft only)")
    p.add_argument("code")
    p.add_argument("--lot", required=True)
    p.add_argument("--percent", required=True, help="share, e.g. 62.5")
    p.set_defaults(handler=add_component)
    p = blend.add_parser("remove", help="remove a component (draft only)")
    p.add_argument("code")
    p.add_argument("--lot", required=True)
    p.set_defaults(handler=remove_component)
    p = blend.add_parser("approve", help="approve a draft blend")
    p.add_argument("code")
    p.set_defaults(handler=approve_plan)
    p = blend.add_parser("execute", help="execute an approved blend")
    p.add_argument("code")
    p.add_argument("--on", help="YYYY-MM-DD")
    from caskly.blend_execution import execute_plan

    p.set_defaults(handler=execute_plan)
    p = blend.add_parser("cancel", help="cancel a draft/approved blend")
    p.add_argument("code")
    p.set_defaults(handler=cancel_plan)
    p = blend.add_parser("trial", help="scale the recipe to a trial volume")
    p.add_argument("code")
    p.add_argument("--volume-l", required=True)
    p.set_defaults(handler=trial_blend)
