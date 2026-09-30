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
import sqlite3
from decimal import ROUND_HALF_UP, Decimal
from typing import Any

from caskly.blending import (
    blend_warnings,
    draws_for,
    get_plan,
    plan_view,
    validate_recipe,
)
from caskly.cellar import check_vessel_accepts, get_lot
from caskly.common import litres, sync_vessel_status
from caskly.errors import (
    NotFoundError,
    TransitionError,
    conflict_or_validation,
)
from caskly.store import Store
from caskly.values import (
    div_half_up,
    format_scaled,
    now_iso,
    parse_date,
    percent,
)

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
    blend volume that had any lab data (coverage percent). The
    latest reading per source lot is fetched in one batched
    query; totals accumulate as integers and divide half-up, so
    no binary float touches a stored quantity. pH combines
    through hydrogen-ion concentration in Decimal, because pH
    itself does not average.
    """
    lot_ids = [int(row["source_lot_id"]) for row in components]
    latest: dict[int, sqlite3.Row] = {}
    if lot_ids:
        marks = ", ".join("?" for _ in lot_ids)
        for candidate in store.all(
            "SELECT * FROM lab_readings"  # noqa: S608 - marks are placeholders
            f" WHERE lot_id IN ({marks})"
            " ORDER BY taken_on DESC, id DESC",
            tuple(lot_ids),
        ):
            latest.setdefault(int(candidate["lot_id"]), candidate)
    totals: dict[str, int] = {}
    weights: dict[str, int] = {}
    hydrogen = Decimal(0)
    hydrogen_weight = 0
    covered_ml = 0
    total_ml = sum(draws.values())
    for row in components:
        reading: sqlite3.Row | None = latest.get(int(row["source_lot_id"]))
        if reading is None:
            continue
        draw = draws[int(row["id"])]
        covered_ml += draw
        for column, _name, _scale in _LAB_FIELDS:
            if reading[column] is not None:
                totals[column] = totals.get(column, 0) + draw * int(reading[column])
                weights[column] = weights.get(column, 0) + draw
        if reading["ph_x100"] is not None:
            hydrogen += draw * (
                Decimal(10) ** (Decimal(-int(reading["ph_x100"])) / 100)
            )
            hydrogen_weight += draw
    values: dict[str, int | None] = {}
    for column, _name, _scale in _LAB_FIELDS:
        values[column] = (
            div_half_up(totals[column], weights[column])
            if weights.get(column)
            else None
        )
    if hydrogen_weight:
        mean_h = hydrogen / hydrogen_weight
        ph_centi = (-100 * mean_h.log10()).quantize(Decimal(1), rounding=ROUND_HALF_UP)
        values["ph_x100"] = int(ph_centi)
    else:
        values["ph_x100"] = None
    values["temp_c_x10"] = None
    return values, percent(covered_ml, total_ml)


def _check_vessel_room(
    store: Store, vessel_id: int, lot_id: int | None, volume_ml: int
) -> sqlite3.Row:
    """Fetch the vessel and bind cellar's accepts guard to it."""
    vessel = store.one("SELECT * FROM vessels WHERE id = ?", (vessel_id,))
    if vessel is None:  # pragma: no cover - FK guards this
        raise NotFoundError(f"no vessel {vessel_id}")
    check_vessel_accepts(store, vessel, lot_id, volume_ml)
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
