"""Inter-row cover crops: stands, biomass, nitrogen credit.

Bare inter-rows lose soil and bake in summer; a sown cover holds
the slope, feeds the soil and competes with weeds -- if it actually
establishes. This module tracks whether it did.

* A stand is one sowing on one block: species mix, purpose
  (erosion control, nitrogen, weed suppression, soil structure,
  pollinator forage, compaction relief), sown area, seed rate and
  seed cost. The sown area may not exceed the block, and the areas
  of all live stands on a block may not exceed it either, so the
  same hectare is never cover-cropped twice on paper. Total seed
  and seed cost per hectare are derived, never typed.
* An assessment is a walked sample: ground-cover percent, dry
  biomass in tonnes per hectare, legume share of that biomass,
  sward height and weed share. From the latest assessment the
  stand derives a nitrogen credit -- legume dry matter at about
  3.5% nitrogen, half of it available to the vines in the first
  season after termination -- so a fertiliser plan can subtract a
  measured number instead of a hopeful one.
* Establishment is evidence-gated: a stand may only be marked
  established once an assessment shows at least half the ground
  covered. Termination records method and date and likewise wants
  a final assessment, or an explicit override reason, because the
  nitrogen credit is only as real as the last biomass sample.
* Operations (mowing, rolling/crimping, grazing, incorporation,
  spray-out, reseeding, irrigation) are planned with a budget and
  due date and completed with an actual cost; completing a mow or
  roll moves a live stand to mown, and reseeding a failed stand
  brings it back to sown. The report lists poor-cover and weedy
  stands, overdue operations, area by purpose and total credit.
"""

from __future__ import annotations

import argparse
import sqlite3
from datetime import date
from typing import Any

from caskly.common import entity_auditor, get_block, on_date
from caskly.errors import (
    NotFoundError,
    TransitionError,
    ValidationError,
    conflict_or_validation,
)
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

PURPOSES = (
    "erosion_control",
    "nitrogen",
    "weed_suppression",
    "soil_structure",
    "pollinator",
    "compaction_relief",
)
STATUSES = ("sown", "established", "mown", "terminated", "failed")
LIVE = ("sown", "established", "mown")
TERMINATION_METHODS = (
    "incorporation",
    "mow_and_mulch",
    "roll_crimp",
    "spray_out",
    "grazing",
    "frost_kill",
)
OPERATION_KINDS = (
    "mow",
    "roll_crimp",
    "graze",
    "incorporate",
    "spray_out",
    "reseed",
    "irrigate",
    "other",
)
# Ground cover a stand must show before it counts as established,
# and below which a live stand is reported as poor.
ESTABLISH_COVER_PCT = 50
POOR_COVER_PCT = 40
WEEDY_PCT = 30
# Legume dry matter is roughly 3.5% nitrogen by weight; about half
# mineralises in time for the following season's vines.
LEGUME_N_PERMILLE = 35
N_AVAILABILITY_PCT = 50

_audit = entity_auditor("covercrop")


def nitrogen_credit_kg_ha(biomass_centi_t_ha: int, legume_pct: int) -> int:
    """Available nitrogen credit in whole kg/ha, exact integers.

    biomass (centi t/ha) -> kg/ha is x10; the legume share of it at
    35 permille nitrogen, half available: kg x pct x 35 x 50 /
    (100 x 1000 x 100), rounded to the nearest kilogram.
    """
    numerator = biomass_centi_t_ha * 10 * legume_pct * LEGUME_N_PERMILLE
    numerator *= N_AVAILABILITY_PCT
    return (numerator + 5_000_000) // 10_000_000


def cover_rating(ground_cover_pct: int) -> str:
    if ground_cover_pct >= 80:
        return "dense"
    if ground_cover_pct >= 50:
        return "adequate"
    if ground_cover_pct >= 25:
        return "thin"
    return "failed_cover"


def _money(value: str | None, field: str) -> int | None:
    if not value:
        return None
    cents = parse_money(value, field)
    if cents < 0:
        raise ValidationError(f"{field} must not be negative")
    return cents


def get_stand(store: Store, ref: str) -> sqlite3.Row:
    row = store.one(
        "SELECT s.*, b.code AS block_code, b.area_m2 AS block_area_m2"
        " FROM covercrop_stands s JOIN blocks b ON b.id = s.block_id"
        " WHERE s.code = ? COLLATE NOCASE OR s.id = ?",
        (ref, int(ref) if ref.isdigit() else -1),
    )
    if row is None:
        raise NotFoundError(f"no cover crop stand {ref!r}")
    return row


def get_operation(store: Store, ref: str) -> sqlite3.Row:
    row = store.one(
        "SELECT o.*, s.code AS stand_code FROM covercrop_operations o"
        " JOIN covercrop_stands s ON s.id = o.stand_id"
        " WHERE o.code = ? COLLATE NOCASE OR o.id = ?",
        (ref, int(ref) if ref.isdigit() else -1),
    )
    if row is None:
        raise NotFoundError(f"no cover crop operation {ref!r}")
    return row


def _latest_assessment(store: Store, stand_id: int) -> sqlite3.Row | None:
    return store.one(
        "SELECT * FROM covercrop_assessments WHERE stand_id = ?"
        " AND status = 'recorded'"
        " ORDER BY assessed_on DESC, id DESC LIMIT 1",
        (stand_id,),
    )


def assessment_view(row: sqlite3.Row, area_centi_ha: int) -> dict[str, Any]:
    data = row_dict(row) or {}
    biomass = int(data.pop("biomass_centi_t_ha"))
    legume_pct = int(data["legume_pct"])
    data["biomass_t_ha"] = format_scaled(biomass, 100)
    data["cover_rating"] = cover_rating(int(data["ground_cover_pct"]))
    credit_ha = nitrogen_credit_kg_ha(biomass, legume_pct)
    data["nitrogen_credit_kg_ha"] = credit_ha
    # kg/ha over centi-hectares, rounded to whole kilograms.
    data["nitrogen_credit_kg"] = (credit_ha * area_centi_ha + 50) // 100
    data["total_biomass_t"] = format_scaled(biomass * area_centi_ha // 100, 100)
    return data


def stand_view(store: Store, row: sqlite3.Row) -> dict[str, Any]:
    data = row_dict(row) or {}
    data.pop("block_area_m2", None)
    area_centi_ha = int(data.pop("area_centi_ha"))
    seed_rate_centi = int(data.pop("seed_rate_centi_kg_ha"))
    seed_cost = data.pop("seed_cost_cents")
    data["area_ha"] = format_scaled(area_centi_ha, 100)
    data["seed_rate_kg_ha"] = format_scaled(seed_rate_centi, 100)
    # centi kg/ha x centi ha -> kg x10^4; report kg to one decimal.
    seed_deci_kg = seed_rate_centi * area_centi_ha // 1000
    data["total_seed_kg"] = format_scaled(seed_deci_kg, 10)
    data["seed_cost"] = None if seed_cost is None else format_money(int(seed_cost))
    if seed_cost is not None and area_centi_ha:
        per_ha = int(seed_cost) * 100 // area_centi_ha
        data["seed_cost_per_ha"] = format_money(per_ha)
    else:
        data["seed_cost_per_ha"] = None
    sown_on = parse_date(str(data["sown_on"]))
    ended = data.get("terminated_on")
    end = parse_date(str(ended)) if ended else date.today()
    data["days_standing"] = max(0, (end - sown_on).days)
    latest = _latest_assessment(store, int(row["id"]))
    data["latest_assessment"] = (
        None if latest is None else assessment_view(latest, area_centi_ha)
    )
    ops = store.all(
        "SELECT status, COUNT(*) AS n FROM covercrop_operations"
        " WHERE stand_id = ? GROUP BY status",
        (int(row["id"]),),
    )
    counts = {str(o["status"]): int(o["n"]) for o in ops}
    data["operations_planned"] = counts.get("planned", 0)
    data["operations_done"] = counts.get("done", 0)
    return data


def operation_view(row: sqlite3.Row) -> dict[str, Any]:
    data = row_dict(row) or {}
    budget = data.pop("budget_cents")
    actual = data.pop("actual_cost_cents")
    data["budget"] = None if budget is None else format_money(int(budget))
    data["actual_cost"] = None if actual is None else format_money(int(actual))
    data["variance"] = (
        format_money(int(actual) - int(budget))
        if budget is not None and actual is not None
        else None
    )
    return data


def _live_area_centi_ha(store: Store, block_id: int, exclude_id: int = -1) -> int:
    return int(
        store.scalar(
            "SELECT COALESCE(SUM(area_centi_ha), 0) FROM covercrop_stands"
            " WHERE block_id = ? AND status IN ('sown', 'established',"
            " 'mown') AND id != ?",
            (block_id, exclude_id),
        )
        or 0
    )


def add_stand(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    code = require_code(args.code)
    block = get_block(store, args.block)
    if block["status"] == "retired":
        raise TransitionError(f"block {block['code']} is retired")
    purpose = require_choice(args.purpose, "purpose", PURPOSES)
    mix = require_text(args.species_mix, "species-mix", max_len=300)
    sown_on = on_date(args)
    area_centi_ha = parse_scaled(args.area_ha, "area-ha", 100, minimum=1)
    # One centi-hectare is 100 m2.
    if area_centi_ha * 100 > int(block["area_m2"]):
        raise ValidationError(
            f"area-ha {args.area_ha} exceeds block {block['code']}"
            f" ({format_scaled(int(block['area_m2']) // 100, 100)} ha)"
        )
    live = _live_area_centi_ha(store, int(block["id"]))
    if (live + area_centi_ha) * 100 > int(block["area_m2"]):
        raise TransitionError(
            f"live cover crop stands already cover"
            f" {format_scaled(live, 100)} ha of block {block['code']};"
            " terminate or fail one before sowing more"
        )
    seed_rate = parse_scaled(
        args.seed_rate_kg_ha, "seed-rate-kg-ha", 100, minimum=1, maximum=50000
    )
    seed_cost = _money(args.seed_cost, "seed-cost")
    with store.write(args.actor):
        try:
            cur = store.conn.execute(
                "INSERT INTO covercrop_stands (code, block_id,"
                " species_mix, purpose, area_centi_ha, sown_on,"
                " seed_rate_centi_kg_ha, seed_cost_cents, notes,"
                " created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    code,
                    int(block["id"]),
                    mix,
                    purpose,
                    area_centi_ha,
                    sown_on.isoformat(),
                    seed_rate,
                    seed_cost,
                    optional_text(args.notes),
                    now_iso(),
                ),
            )
        except sqlite3.IntegrityError as exc:
            raise conflict_or_validation(
                exc, f"cover crop stand {code} already exists"
            ) from exc
        _audit(
            store,
            args.actor,
            "stand.add",
            "covercrop_stands",
            int(cur.lastrowid or 0),
            code=code,
            block=block["code"],
            purpose=purpose,
            area_ha=format_scaled(area_centi_ha, 100),
        )
    return {"stand": stand_view(store, get_stand(store, code))}


def set_status(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    row = get_stand(store, args.code)
    target = require_choice(args.status, "status", STATUSES)
    current = str(row["status"])
    allowed = {
        "sown": ("established", "mown", "terminated", "failed"),
        "established": ("mown", "terminated", "failed"),
        "mown": ("established", "terminated", "failed"),
        "terminated": (),
        "failed": ("sown",),
    }
    if target == current:
        raise TransitionError(f"stand {row['code']} is already {current}")
    if target not in allowed[current]:
        raise TransitionError(
            f"stand {row['code']} cannot go from {current} to {target}"
        )
    override = optional_text(args.override_reason)
    method = ""
    terminated_on: str | None = None
    if target == "established":
        latest = _latest_assessment(store, int(row["id"]))
        cover = None if latest is None else int(latest["ground_cover_pct"])
        if cover is None or cover < ESTABLISH_COVER_PCT:
            shown = "no assessment" if cover is None else f"{cover}% cover"
            raise TransitionError(
                f"stand {row['code']} has {shown}; establishment needs"
                f" an assessment at {ESTABLISH_COVER_PCT}% ground"
                " cover or better"
            )
    if target == "terminated":
        if not args.method:
            raise ValidationError("terminating a stand needs --method")
        method = require_choice(args.method, "method", TERMINATION_METHODS)
        when = on_date(args)
        if when < parse_date(str(row["sown_on"])):
            raise ValidationError("termination must not predate sowing")
        terminated_on = when.isoformat()
        if _latest_assessment(store, int(row["id"])) is None and not override:
            raise TransitionError(
                f"stand {row['code']} has no biomass assessment; the"
                " nitrogen credit would be a guess -- assess it first"
                " or terminate with --override-reason"
            )
    if target == "failed" and not override:
        raise ValidationError("marking a stand failed needs --override-reason")
    if target == "sown":  # reseeding a failed stand
        live = _live_area_centi_ha(store, int(row["block_id"]), int(row["id"]))
        if (live + int(row["area_centi_ha"])) * 100 > int(row["block_area_m2"]):
            raise TransitionError(
                "live stands already cover the block; cannot reseed"
                f" {row['code']} on top of them"
            )
    with store.write(args.actor):
        store.conn.execute(
            "UPDATE covercrop_stands SET status = ?,"
            " terminated_on = ?, termination_method = ?,"
            " status_reason = ? WHERE id = ?",
            (
                target,
                terminated_on if target == "terminated" else None,
                method,
                override,
                int(row["id"]),
            ),
        )
        _audit(
            store,
            args.actor,
            "stand.status",
            "covercrop_stands",
            int(row["id"]),
            code=row["code"],
            from_status=current,
            to_status=target,
            method=method,
            override_reason=override,
        )
    return {"stand": stand_view(store, get_stand(store, args.code))}


def list_stands(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    sql = (
        "SELECT s.*, b.code AS block_code, b.area_m2 AS block_area_m2"
        " FROM covercrop_stands s JOIN blocks b ON b.id = s.block_id"
        " WHERE 1 = 1"
    )
    params: list[Any] = []
    if args.block:
        sql += " AND s.block_id = ?"
        params.append(int(get_block(store, args.block)["id"]))
    if args.purpose:
        sql += " AND s.purpose = ?"
        params.append(require_choice(args.purpose, "purpose", PURPOSES))
    if args.status:
        sql += " AND s.status = ?"
        params.append(require_choice(args.status, "status", STATUSES))
    elif not args.include_finished:
        sql += " AND s.status IN ('sown', 'established', 'mown')"
    rows = store.all(sql + " ORDER BY s.sown_on DESC, s.id DESC", tuple(params))
    return {"stands": [stand_view(store, row) for row in rows]}


def show_stand(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    return {"stand": stand_view(store, get_stand(store, args.code))}


def add_assessment(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    code = require_code(args.code)
    stand = get_stand(store, args.stand)
    if stand["status"] in ("terminated", "failed"):
        raise TransitionError(
            f"stand {stand['code']} is {stand['status']}; it cannot" " be assessed"
        )
    assessed_on = on_date(args)
    if assessed_on < parse_date(str(stand["sown_on"])):
        raise ValidationError("assessment must not predate sowing")
    cover = require_int(
        args.ground_cover_pct, "ground-cover-pct", minimum=0, maximum=100
    )
    biomass = parse_scaled(
        args.biomass_t_ha, "biomass-t-ha", 100, minimum=0, maximum=3000
    )
    legume = require_int(args.legume_pct, "legume-pct", minimum=0, maximum=100)
    weed = require_int(args.weed_pct, "weed-pct", minimum=0, maximum=100)
    if legume + weed > 100:
        raise ValidationError(
            "legume-pct and weed-pct are shares of the same biomass"
            " and cannot sum past 100"
        )
    height = (
        None
        if args.height_cm is None
        else require_int(args.height_cm, "height-cm", minimum=0, maximum=400)
    )
    with store.write(args.actor):
        try:
            cur = store.conn.execute(
                "INSERT INTO covercrop_assessments (code, stand_id,"
                " assessed_on, ground_cover_pct, biomass_centi_t_ha,"
                " legume_pct, weed_pct, height_cm, assessor, notes,"
                " created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    code,
                    int(stand["id"]),
                    assessed_on.isoformat(),
                    cover,
                    biomass,
                    legume,
                    weed,
                    height,
                    optional_text(args.assessor, max_len=200),
                    optional_text(args.notes),
                    now_iso(),
                ),
            )
        except sqlite3.IntegrityError as exc:
            raise conflict_or_validation(
                exc, f"cover crop assessment {code} already exists"
            ) from exc
        row = store.one(
            "SELECT * FROM covercrop_assessments WHERE id = ?",
            (int(cur.lastrowid or 0),),
        )
        view = assessment_view(row, int(stand["area_centi_ha"]))  # type: ignore[arg-type]
        _audit(
            store,
            args.actor,
            "assess",
            "covercrop_assessments",
            int(cur.lastrowid or 0),
            code=code,
            stand=stand["code"],
            ground_cover_pct=cover,
            nitrogen_credit_kg_ha=view["nitrogen_credit_kg_ha"],
        )
    row = store.one(
        "SELECT * FROM covercrop_assessments WHERE code = ? COLLATE NOCASE",
        (code,),
    )
    return {
        "assessment": assessment_view(row, int(stand["area_centi_ha"]))  # type: ignore[arg-type]
    }


def void_assessment(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    row = store.one(
        "SELECT a.*, s.area_centi_ha FROM covercrop_assessments a"
        " JOIN covercrop_stands s ON s.id = a.stand_id"
        " WHERE a.code = ? COLLATE NOCASE OR a.id = ?",
        (args.code, int(args.code) if args.code.isdigit() else -1),
    )
    if row is None:
        raise NotFoundError(f"no cover crop assessment {args.code!r}")
    if row["status"] == "void":
        raise TransitionError(f"assessment {row['code']} is already void")
    reason = require_text(args.reason, "reason")
    with store.write(args.actor):
        store.conn.execute(
            "UPDATE covercrop_assessments SET status = 'void',"
            " void_reason = ? WHERE id = ?",
            (reason, int(row["id"])),
        )
        _audit(
            store,
            args.actor,
            "assess.void",
            "covercrop_assessments",
            int(row["id"]),
            code=row["code"],
            reason=reason,
        )
    fresh = store.one(
        "SELECT * FROM covercrop_assessments WHERE id = ?", (int(row["id"]),)
    )
    return {
        "assessment": assessment_view(fresh, int(row["area_centi_ha"]))  # type: ignore[arg-type]
    }


def list_assessments(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    sql = (
        "SELECT a.*, s.code AS stand_code, s.area_centi_ha"
        " FROM covercrop_assessments a"
        " JOIN covercrop_stands s ON s.id = a.stand_id WHERE 1 = 1"
    )
    params: list[Any] = []
    if args.stand:
        sql += " AND a.stand_id = ?"
        params.append(int(get_stand(store, args.stand)["id"]))
    if not args.include_void:
        sql += " AND a.status = 'recorded'"
    rows = store.all(sql + " ORDER BY a.assessed_on DESC, a.id DESC", tuple(params))
    views = []
    for row in rows:
        view = assessment_view(row, int(row["area_centi_ha"]))
        view["stand_code"] = row["stand_code"]
        views.append(view)
    return {"assessments": views}


def plan_operation(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    code = require_code(args.code)
    stand = get_stand(store, args.stand)
    kind = require_choice(args.kind, "kind", OPERATION_KINDS)
    if stand["status"] == "terminated":
        raise TransitionError(f"stand {stand['code']} is terminated")
    if stand["status"] == "failed" and kind != "reseed":
        raise TransitionError(
            f"stand {stand['code']} has failed; only reseeding applies"
        )
    if kind == "reseed" and stand["status"] != "failed":
        raise TransitionError(
            f"stand {stand['code']} is {stand['status']}, not failed;"
            " reseeding is for failed stands"
        )
    planned_on = on_date(args)
    due_on = parse_date(args.due, "due") if args.due else None
    if due_on is not None and due_on < planned_on:
        raise ValidationError("due date must not be before the planned date")
    budget = _money(args.budget, "budget")
    with store.write(args.actor):
        try:
            cur = store.conn.execute(
                "INSERT INTO covercrop_operations (code, stand_id, kind,"
                " planned_on, due_on, budget_cents, contractor, notes,"
                " created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    code,
                    int(stand["id"]),
                    kind,
                    planned_on.isoformat(),
                    due_on.isoformat() if due_on else None,
                    budget,
                    optional_text(args.contractor, max_len=200),
                    optional_text(args.notes),
                    now_iso(),
                ),
            )
        except sqlite3.IntegrityError as exc:
            raise conflict_or_validation(
                exc, f"cover crop operation {code} already exists"
            ) from exc
        _audit(
            store,
            args.actor,
            "operation.plan",
            "covercrop_operations",
            int(cur.lastrowid or 0),
            code=code,
            stand=stand["code"],
            kind=kind,
        )
    return {"operation": operation_view(get_operation(store, code))}


def complete_operation(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    row = get_operation(store, args.code)
    if row["status"] != "planned":
        raise TransitionError(
            f"operation {row['code']} is {row['status']}, not planned"
        )
    stand = get_stand(store, str(row["stand_code"]))
    done_on = on_date(args)
    if done_on < parse_date(str(row["planned_on"])):
        raise ValidationError("completion must not predate planning")
    actual = _money(args.actual_cost, "actual-cost")
    if actual is None:
        actual = row["budget_cents"]
    kind = str(row["kind"])
    with store.write(args.actor):
        store.conn.execute(
            "UPDATE covercrop_operations SET status = 'done',"
            " done_on = ?, actual_cost_cents = ? WHERE id = ?",
            (done_on.isoformat(), actual, int(row["id"])),
        )
        # The operation moves the stand it was done to.
        if kind in ("mow", "roll_crimp", "graze") and stand["status"] in LIVE:
            store.conn.execute(
                "UPDATE covercrop_stands SET status = 'mown' WHERE id = ?",
                (int(stand["id"]),),
            )
        elif kind in ("incorporate", "spray_out") and stand["status"] in LIVE:
            method = "incorporation" if kind == "incorporate" else "spray_out"
            store.conn.execute(
                "UPDATE covercrop_stands SET status = 'terminated',"
                " terminated_on = ?, termination_method = ? WHERE id = ?",
                (done_on.isoformat(), method, int(stand["id"])),
            )
        elif kind == "reseed" and stand["status"] == "failed":
            store.conn.execute(
                "UPDATE covercrop_stands SET status = 'sown',"
                " sown_on = ?, status_reason = '' WHERE id = ?",
                (done_on.isoformat(), int(stand["id"])),
            )
        _audit(
            store,
            args.actor,
            "operation.done",
            "covercrop_operations",
            int(row["id"]),
            code=row["code"],
            stand=row["stand_code"],
            kind=kind,
            actual_cost_cents=actual,
        )
    return {"operation": operation_view(get_operation(store, args.code))}


def cancel_operation(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    row = get_operation(store, args.code)
    if row["status"] != "planned":
        raise TransitionError(
            f"operation {row['code']} is {row['status']}, not planned"
        )
    reason = require_text(args.reason, "reason")
    with store.write(args.actor):
        store.conn.execute(
            "UPDATE covercrop_operations SET status = 'cancelled',"
            " cancel_reason = ? WHERE id = ?",
            (reason, int(row["id"])),
        )
        _audit(
            store,
            args.actor,
            "operation.cancel",
            "covercrop_operations",
            int(row["id"]),
            code=row["code"],
            reason=reason,
        )
    return {"operation": operation_view(get_operation(store, args.code))}


def list_operations(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    sql = (
        "SELECT o.*, s.code AS stand_code FROM covercrop_operations o"
        " JOIN covercrop_stands s ON s.id = o.stand_id WHERE 1 = 1"
    )
    params: list[Any] = []
    if args.stand:
        sql += " AND o.stand_id = ?"
        params.append(int(get_stand(store, args.stand)["id"]))
    if args.status:
        sql += " AND o.status = ?"
        params.append(
            require_choice(args.status, "status", ("planned", "done", "cancelled"))
        )
    rows = store.all(sql + " ORDER BY o.planned_on DESC, o.id DESC", tuple(params))
    return {"operations": [operation_view(row) for row in rows]}


def report(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    as_of = parse_date(args.as_of, "as-of") if args.as_of else date.today()
    rows = store.all(
        "SELECT s.*, b.code AS block_code, b.area_m2 AS block_area_m2"
        " FROM covercrop_stands s JOIN blocks b ON b.id = s.block_id"
        " WHERE s.status IN ('sown', 'established', 'mown')"
        " ORDER BY s.code"
    )
    views = [stand_view(store, row) for row in rows]
    area_by_purpose: dict[str, int] = {}
    total_area = 0
    total_credit_kg = 0
    cover_sum = 0
    assessed = 0
    poor: list[dict[str, Any]] = []
    weedy: list[dict[str, Any]] = []
    unassessed: list[dict[str, Any]] = []
    for view in views:
        area = int(parse_scaled(str(view["area_ha"]), "area", 100))
        total_area += area
        purpose = str(view["purpose"])
        area_by_purpose[purpose] = area_by_purpose.get(purpose, 0) + area
        latest = view["latest_assessment"]
        if latest is None:
            unassessed.append(view)
            continue
        assessed += 1
        cover_sum += int(latest["ground_cover_pct"])
        total_credit_kg += int(latest["nitrogen_credit_kg"])
        if int(latest["ground_cover_pct"]) < POOR_COVER_PCT:
            poor.append(view)
        if int(latest["weed_pct"]) > WEEDY_PCT:
            weedy.append(view)
    overdue = [
        operation_view(row)
        for row in store.all(
            "SELECT o.*, s.code AS stand_code FROM covercrop_operations o"
            " JOIN covercrop_stands s ON s.id = o.stand_id"
            " WHERE o.status = 'planned' AND o.due_on IS NOT NULL"
            " AND o.due_on < ? ORDER BY o.due_on",
            (as_of.isoformat(),),
        )
    ]
    seed_spend = store.scalar(
        "SELECT COALESCE(SUM(seed_cost_cents), 0) FROM covercrop_stands"
        " WHERE status IN ('sown', 'established', 'mown')"
    )
    operation_spend = store.scalar(
        "SELECT COALESCE(SUM(actual_cost_cents), 0)"
        " FROM covercrop_operations WHERE status = 'done'"
    )
    return {
        "as_of": as_of.isoformat(),
        "live_stands": len(views),
        "live_area_ha": format_scaled(total_area, 100),
        "area_ha_by_purpose": {
            purpose: format_scaled(area, 100)
            for purpose, area in sorted(area_by_purpose.items())
        },
        "assessed_stands": assessed,
        "assessed_share_pct": percent(assessed, len(views)),
        "average_ground_cover_pct": (
            round(cover_sum / assessed, 1) if assessed else None
        ),
        "total_nitrogen_credit_kg": total_credit_kg,
        "poor_cover_stands": poor,
        "weedy_stands": weedy,
        "unassessed_stands": unassessed,
        "overdue_operations": overdue,
        "seed_spend": format_money(int(seed_spend or 0)),
        "operation_spend": format_money(int(operation_spend or 0)),
    }


def register(sub: argparse._SubParsersAction[Any]) -> None:
    cover = sub.add_parser(
        "covercrop", help="inter-row cover crop stands and nitrogen credit"
    ).add_subparsers(dest="covercrop_command", required=True)
    stand = cover.add_parser("stand", help="cover crop stands").add_subparsers(
        dest="stand_command", required=True
    )
    p = stand.add_parser("add", help="record a sown cover crop stand")
    p.add_argument("code")
    p.add_argument("--block", required=True)
    p.add_argument("--species-mix", required=True)
    p.add_argument("--purpose", required=True, choices=PURPOSES)
    p.add_argument("--area-ha", required=True)
    p.add_argument("--seed-rate-kg-ha", required=True)
    p.add_argument("--seed-cost", help="USD total for the stand")
    p.add_argument("--on", help="sown YYYY-MM-DD")
    p.add_argument("--notes")
    p.set_defaults(handler=add_stand)
    p = stand.add_parser("status", help="move a stand's status")
    p.add_argument("code")
    p.add_argument("--status", required=True, choices=STATUSES)
    p.add_argument("--method", choices=TERMINATION_METHODS)
    p.add_argument("--override-reason", help="terminate unassessed, or why it failed")
    p.add_argument("--on", help="termination YYYY-MM-DD")
    p.set_defaults(handler=set_status)
    p = stand.add_parser("list", help="list cover crop stands")
    p.add_argument("--block")
    p.add_argument("--purpose", choices=PURPOSES)
    p.add_argument("--status", choices=STATUSES)
    p.add_argument("--include-finished", action="store_true")
    p.set_defaults(handler=list_stands)
    p = stand.add_parser("show", help="show one stand")
    p.add_argument("code")
    p.set_defaults(handler=show_stand)
    assess = cover.add_parser("assess", help="biomass assessments").add_subparsers(
        dest="assess_command", required=True
    )
    p = assess.add_parser("add", help="record a biomass assessment")
    p.add_argument("code")
    p.add_argument("--stand", required=True)
    p.add_argument("--ground-cover-pct", required=True, type=int)
    p.add_argument("--biomass-t-ha", required=True, help="dry matter")
    p.add_argument("--legume-pct", required=True, type=int)
    p.add_argument("--weed-pct", type=int, default=0)
    p.add_argument("--height-cm", type=int)
    p.add_argument("--assessor")
    p.add_argument("--on", help="assessed YYYY-MM-DD")
    p.add_argument("--notes")
    p.set_defaults(handler=add_assessment)
    p = assess.add_parser("void", help="void a mistaken assessment")
    p.add_argument("code")
    p.add_argument("--reason", required=True)
    p.set_defaults(handler=void_assessment)
    p = assess.add_parser("list", help="list assessments")
    p.add_argument("--stand")
    p.add_argument("--include-void", action="store_true")
    p.set_defaults(handler=list_assessments)
    op = cover.add_parser("op", help="stand operations").add_subparsers(
        dest="op_command", required=True
    )
    p = op.add_parser("plan", help="plan an operation on a stand")
    p.add_argument("code")
    p.add_argument("--stand", required=True)
    p.add_argument("--kind", required=True, choices=OPERATION_KINDS)
    p.add_argument("--budget", help="USD")
    p.add_argument("--due", help="due YYYY-MM-DD")
    p.add_argument("--contractor")
    p.add_argument("--on", help="planned YYYY-MM-DD")
    p.add_argument("--notes")
    p.set_defaults(handler=plan_operation)
    p = op.add_parser("done", help="complete a planned operation")
    p.add_argument("code")
    p.add_argument("--actual-cost", help="USD; defaults to budget")
    p.add_argument("--on", help="completed YYYY-MM-DD")
    p.set_defaults(handler=complete_operation)
    p = op.add_parser("cancel", help="cancel a planned operation")
    p.add_argument("code")
    p.add_argument("--reason", required=True)
    p.set_defaults(handler=cancel_operation)
    p = op.add_parser("list", help="list operations")
    p.add_argument("--stand")
    p.add_argument("--status", choices=("planned", "done", "cancelled"))
    p.set_defaults(handler=list_operations)
    p = cover.add_parser("report", help="cover, credit and overdue report")
    p.add_argument("--as-of")
    p.set_defaults(handler=report)
