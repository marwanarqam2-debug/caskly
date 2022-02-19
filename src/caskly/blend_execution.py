"""Blend execution: moving wine and the weighted lab estimate.

Kept apart from :mod:`caskly.blending` (plans and recipes) because
execution is the one place a blend touches real cellar volumes:
sources are decremented, the destination is credited or created,
vessels emptied by the draw are freed, and a volume-weighted lab
estimate is recorded on the destination from each source's latest
reading. pH is combined through hydrogen-ion concentration, not
averaged, because pH is logarithmic. All guards are re-checked
inside the write transaction -- the cellar may have moved since
approval.
"""

from __future__ import annotations

import argparse
import math
import sqlite3
from typing import Any

from caskly.blending import (
    blend_warnings,
    draws_for,
    get_plan,
    plan_view,
    validate_recipe,
)
from caskly.cellar import get_lot
from caskly.common import litres, sync_vessel_status
from caskly.errors import (
    InsufficientError,
    NotFoundError,
    TransitionError,
    conflict_or_validation,
)
from caskly.store import Store
from caskly.values import format_scaled, now_iso, parse_date, percent

# Lab fields carried into the weighted estimate: column -> view name.
_LAB_FIELDS = (
    ("brix_x10", "brix", 10),
    ("ta_x100", "ta_g_l", 100),
    ("va_x100", "va_g_l", 100),
    ("free_so2_mg_l", "free_so2_mg_l", 1),
    ("total_so2_mg_l", "total_so2_mg_l", 1),
    ("alcohol_x10", "alcohol_pct", 10),
)


def _weighted_lab(
    store: Store, components: list[sqlite3.Row], draws: dict[int, int]
) -> tuple[dict[str, int | None], float]:
    """Volume-weighted lab estimate from each source's latest reading.

    Returns the lab_readings column values plus the share of the
    blend volume that had any lab data (coverage percent).
    """
    totals: dict[str, float] = {}
    weights: dict[str, int] = {}
    covered_ml = 0
    total_ml = sum(draws.values())
    for row in components:
        reading = store.one(
            "SELECT * FROM lab_readings WHERE lot_id = ?"
            " ORDER BY taken_on DESC, id DESC LIMIT 1",
            (row["source_lot_id"],),
        )
        if reading is None:
            continue
        draw = draws[int(row["id"])]
        covered_ml += draw
        for column, _name, _scale in _LAB_FIELDS:
            if reading[column] is not None:
                totals[column] = totals.get(column, 0.0) + draw * int(reading[column])
                weights[column] = weights.get(column, 0) + draw
        if reading["ph_x100"] is not None:
            # Combine through [H+]: pH itself does not average.
            totals["ph_x100"] = totals.get("ph_x100", 0.0) + draw * 10 ** (
                -int(reading["ph_x100"]) / 100
            )
            weights["ph_x100"] = weights.get("ph_x100", 0) + draw
    values: dict[str, int | None] = {}
    for column, _name, _scale in _LAB_FIELDS:
        values[column] = (
            round(totals[column] / weights[column]) if weights.get(column) else None
        )
    values["ph_x100"] = (
        round(-100 * math.log10(totals["ph_x100"] / weights["ph_x100"]))
        if weights.get("ph_x100")
        else None
    )
    values["temp_c_x10"] = None
    return values, percent(covered_ml, total_ml)


def _check_vessel_room(
    store: Store, vessel_id: int, lot_id: int | None, volume_ml: int
) -> sqlite3.Row:
    vessel = store.one("SELECT * FROM vessels WHERE id = ?", (vessel_id,))
    if vessel is None:  # pragma: no cover - FK guards this
        raise NotFoundError(f"no vessel {vessel_id}")
    if vessel["status"] in ("cleaning", "maintenance", "retired"):
        raise TransitionError(
            f"vessel {vessel['code']} is {vessel['status']}; " "it cannot receive wine"
        )
    occupant = store.one(
        "SELECT id, code FROM wine_lots WHERE vessel_id = ?"
        " AND volume_ml > 0 AND status NOT IN ('bottled', 'archived')"
        " ORDER BY id LIMIT 1",
        (vessel_id,),
    )
    if occupant is not None and int(occupant["id"]) != lot_id:
        raise TransitionError(
            f"vessel {vessel['code']} already holds lot {occupant['code']}"
        )
    if volume_ml > int(vessel["capacity_ml"]):
        raise InsufficientError(
            f"{litres(volume_ml)} L does not fit vessel {vessel['code']} "
            f"(capacity {litres(int(vessel['capacity_ml']))} L)"
        )
    return vessel


def execute_plan(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    plan = get_plan(store, args.code)
    if plan["status"] != "approved":
        raise TransitionError(
            f"blend {plan['code']} is {plan['status']}; only an approved "
            "plan can be executed"
        )
    executed_on = parse_date(args.on, "on").isoformat() if args.on else now_iso()[:10]
    target_ml = int(plan["target_volume_ml"])
    with store.write(args.actor):
        # Re-read inside the write transaction: the cellar may have
        # moved since approval, and the guards must see current state.
        fresh = get_plan(store, args.code)
        if fresh["status"] != "approved":
            raise TransitionError(
                f"blend {plan['code']} is {fresh['status']}; only an "
                "approved plan can be executed"
            )
        components = validate_recipe(store, fresh, check_volume=True)
        draws = draws_for(components, target_ml)
        lab_values, coverage = _weighted_lab(store, components, draws)

        if fresh["destination_lot_id"] is not None:
            destination = get_lot(store, str(fresh["destination_lot_code"]))
            new_volume = int(destination["volume_ml"]) + target_ml
            if destination["vessel_id"] is not None:
                _check_vessel_room(
                    store,
                    int(destination["vessel_id"]),
                    int(destination["id"]),
                    new_volume,
                )
            store.conn.execute(
                "UPDATE wine_lots SET volume_ml = ? WHERE id = ?",
                (new_volume, destination["id"]),
            )
            destination_id = int(destination["id"])
            destination_code = str(destination["code"])
            destination_vessel = destination["vessel_id"]
        else:
            if fresh["destination_vessel_id"] is not None:
                _check_vessel_room(
                    store, int(fresh["destination_vessel_id"]), None, target_ml
                )
            try:
                cur = store.conn.execute(
                    "INSERT INTO wine_lots (code, name, vintage, variety_id,"
                    " style, status, volume_ml, vessel_id, started_on,"
                    " notes, created_at)"
                    " VALUES (?, ?, ?, NULL, ?, ?, ?, ?, ?, ?, ?)",
                    (
                        fresh["new_lot_code"],
                        fresh["new_lot_name"] or fresh["name"],
                        fresh["new_lot_vintage"],
                        fresh["new_lot_style"],
                        fresh["new_lot_status"],
                        target_ml,
                        fresh["destination_vessel_id"],
                        executed_on,
                        f"Created by blend {fresh['code']}",
                        now_iso(),
                    ),
                )
            except sqlite3.IntegrityError as exc:
                raise conflict_or_validation(
                    exc,
                    f"lot {fresh['new_lot_code']!r} already exists; "
                    "the blend destination code was taken",
                ) from exc
            destination_id = int(cur.lastrowid or 0)
            destination_code = str(fresh["new_lot_code"])
            destination_vessel = fresh["destination_vessel_id"]

        for row in components:
            draw = draws[int(row["id"])]
            store.conn.execute(
                "UPDATE wine_lots SET volume_ml = volume_ml - ? WHERE id = ?",
                (draw, row["source_lot_id"]),
            )
            store.conn.execute(
                "UPDATE blend_components SET drawn_ml = ? WHERE id = ?",
                (draw, row["id"]),
            )
            sync_vessel_status(
                store,
                None
                if row["source_vessel_id"] is None
                else int(row["source_vessel_id"]),
            )
        sync_vessel_status(
            store,
            None if destination_vessel is None else int(destination_vessel),
        )

        lab_view: dict[str, Any] = {}
        if any(value is not None for value in lab_values.values()):
            store.conn.execute(
                "INSERT INTO lab_readings (lot_id, taken_on, brix_x10,"
                " ph_x100, ta_x100, va_x100, free_so2_mg_l,"
                " total_so2_mg_l, alcohol_x10, temp_c_x10, notes,"
                " created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    destination_id,
                    executed_on,
                    lab_values["brix_x10"],
                    lab_values["ph_x100"],
                    lab_values["ta_x100"],
                    lab_values["va_x100"],
                    lab_values["free_so2_mg_l"],
                    lab_values["total_so2_mg_l"],
                    lab_values["alcohol_x10"],
                    None,
                    f"Volume-weighted estimate from blend {fresh['code']} "
                    f"components ({coverage}% lab coverage); "
                    "confirm with a fresh reading",
                    now_iso(),
                ),
            )
            for column, name, scale in _LAB_FIELDS:
                value = lab_values[column]
                lab_view[name] = None if value is None else format_scaled(value, scale)
            ph_value = lab_values["ph_x100"]
            lab_view["ph"] = None if ph_value is None else format_scaled(ph_value, 100)

        store.conn.execute(
            "UPDATE blend_plans SET status = 'executed', executed_on = ?,"
            " destination_lot_id = ? WHERE id = ?",
            (executed_on, destination_id, fresh["id"]),
        )
        store.audit(
            args.actor,
            "blending.execute",
            "blend_plan",
            int(fresh["id"]),
            {
                "code": fresh["code"],
                "destination_lot": destination_code,
                "volume_l": litres(target_ml),
                "lab_coverage_pct": coverage,
            },
        )
    return {
        "blend": plan_view(store, get_plan(store, args.code)),
        "destination_lot": destination_code,
        "weighted_lab_estimate": lab_view,
        "lab_coverage_pct": coverage,
        "warnings": blend_warnings(components),
    }
