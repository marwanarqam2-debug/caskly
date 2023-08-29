"""Cellar sanitation: CIP plans, cleans, swab verification, chemicals.

Plans per equipment type carry ordered steps (chemical, minimum
concentration / contact minutes / temperature) and a frequency;
assets bind to a plan and their due date derives from the last
*passed* clean, so a failed attempt -- recorded with its reasons,
chemical still consumed -- never resets the clock. ATP/micro
swabs verify a passed clean against plan thresholds; a failed
swab, a pending swab, a later failed attempt or an overdue date
all flag the asset not cleared for use until a re-clean passes
parameters and swab. Chemical stock is drawn per received batch
(expired or insufficient batches refused) and costed pro-rata.
"""

from __future__ import annotations

import argparse
import sqlite3
from collections.abc import Callable
from datetime import date, timedelta
from typing import Any

from caskly.common import entity_auditor, litres, on_date, parse_litres
from caskly.errors import (
    InsufficientError,
    NotFoundError,
    TransitionError,
    ValidationError,
    conflict_or_validation,
)
from caskly.store import Store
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

EQUIPMENT_TYPES = (
    "tank",
    "press",
    "pump",
    "hose",
    "filler",
    "crusher",
    "barrel_rack",
    "cellar_area",
    "other",
)
PLAN_STATUSES = ("active", "retired")
STEP_KINDS = (
    "pre_rinse",
    "caustic_wash",
    "acid_wash",
    "sanitise",
    "final_rinse",
    "steam",
    "other",
)
CHEMICAL_KINDS = ("caustic", "acid", "sanitiser", "detergent", "other")
SWAB_KINDS = ("atp", "micro")
CLEAN_STATUSES = ("passed", "failed")
DUE_SOON_DAYS = 7

_audit = entity_auditor("sanitation")


_ASSET_SELECT = (
    "SELECT a.*, p.code AS plan_code, p.name AS plan_name,"
    " p.equipment_type AS plan_equipment_type,"
    " p.frequency_days AS frequency_days,"
    " p.atp_limit_rlu AS atp_limit_rlu,"
    " p.micro_limit_cfu AS micro_limit_cfu,"
    " p.requires_swab AS requires_swab, p.status AS plan_status"
    " FROM sanitation_assets a"
    " JOIN sanitation_plans p ON p.id = a.plan_id"
)


def _int_scalar(store: Store, sql: str, params: tuple[Any, ...] = ()) -> int:
    return int(store.scalar(sql, params) or 0)


def get_plan(store: Store, ref: str) -> sqlite3.Row:
    row = store.one(
        "SELECT * FROM sanitation_plans" " WHERE code = ? COLLATE NOCASE OR id = ?",
        (ref, int(ref) if ref.isdigit() else -1),
    )
    if row is None:
        raise NotFoundError(f"no sanitation plan {ref!r}")
    return row


def get_asset(store: Store, ref: str) -> sqlite3.Row:
    row = store.one(
        _ASSET_SELECT + " WHERE a.code = ? COLLATE NOCASE OR a.id = ?",
        (ref, int(ref) if ref.isdigit() else -1),
    )
    if row is None:
        raise NotFoundError(f"no sanitation asset {ref!r}")
    return row


def get_chemical(store: Store, ref: str) -> sqlite3.Row:
    row = store.one(
        "SELECT * FROM sanitation_chemicals" " WHERE code = ? COLLATE NOCASE OR id = ?",
        (ref, int(ref) if ref.isdigit() else -1),
    )
    if row is None:
        raise NotFoundError(f"no sanitation chemical {ref!r}")
    return row


def get_clean(store: Store, clean_id: int) -> sqlite3.Row:
    row = store.one(
        "SELECT c.*, a.code AS asset_code, p.code AS plan_code,"
        " ch.code AS chemical_code FROM sanitation_cleans c"
        " JOIN sanitation_assets a ON a.id = c.asset_id"
        " JOIN sanitation_plans p ON p.id = c.plan_id"
        " JOIN sanitation_chemicals ch ON ch.id = c.chemical_id"
        " WHERE c.id = ?",
        (clean_id,),
    )
    if row is None:
        raise NotFoundError(f"no sanitation clean {clean_id}")
    return row


def _steps(store: Store, plan_id: int) -> list[sqlite3.Row]:
    return store.all(
        "SELECT s.*, ch.code AS chemical_code"
        " FROM sanitation_plan_steps s"
        " LEFT JOIN sanitation_chemicals ch ON ch.id = s.chemical_id"
        " WHERE s.plan_id = ? ORDER BY s.step_no",
        (plan_id,),
    )


def _step_view(step: sqlite3.Row) -> dict[str, Any]:
    return {
        "step_no": int(step["step_no"]),
        "kind": step["kind"],
        "chemical": step["chemical_code"],
        "min_concentration_pct": format_scaled(
            int(step["min_concentration_pct_x100"]), 100
        ),
        "min_contact_minutes": int(step["min_contact_minutes"]),
        "min_temperature_c": format_scaled(int(step["min_temperature_c_x10"]), 10),
        "planned_dose_l": litres(int(step["planned_dose_ml"])),
    }


def plan_view(store: Store, plan: sqlite3.Row) -> dict[str, Any]:
    assets = _int_scalar(
        store, "SELECT COUNT(*) FROM sanitation_assets WHERE plan_id = ?", (plan["id"],)
    )
    return {
        "id": int(plan["id"]),
        "code": plan["code"],
        "name": plan["name"],
        "equipment_type": plan["equipment_type"],
        "area": plan["area"],
        "frequency_days": int(plan["frequency_days"]),
        "atp_limit_rlu": int(plan["atp_limit_rlu"]),
        "micro_limit_cfu": int(plan["micro_limit_cfu"]),
        "requires_swab": bool(plan["requires_swab"]),
        "status": plan["status"],
        "assets": assets,
        "steps": [_step_view(s) for s in _steps(store, int(plan["id"]))],
        "notes": plan["notes"],
    }


def _chemical_stock(store: Store, chemical_id: int) -> dict[str, int]:
    row = store.one(
        "SELECT (SELECT COALESCE(SUM(quantity_ml), 0)"
        " FROM sanitation_chemical_receipts WHERE chemical_id = ?) AS received,"
        " (SELECT COALESCE(SUM(chemical_used_ml), 0)"
        " FROM sanitation_cleans WHERE chemical_id = ?) AS used,"
        " (SELECT COALESCE(SUM(chemical_cost_cents), 0)"
        " FROM sanitation_cleans WHERE chemical_id = ?) AS used_cost,"
        " (SELECT COUNT(*) FROM sanitation_cleans"
        " WHERE chemical_id = ?) AS cleans",
        (chemical_id,) * 4,
    )
    if row is None:  # aggregate always returns one row
        raise ValidationError("chemical stock unavailable")
    return {
        "received_ml": int(row["received"]),
        "used_ml": int(row["used"]),
        "used_cost_cents": int(row["used_cost"]),
        "on_hand_ml": int(row["received"]) - int(row["used"]),
        "cleans": int(row["cleans"]),
    }


def chemical_view(store: Store, chemical: sqlite3.Row) -> dict[str, Any]:
    stock = _chemical_stock(store, int(chemical["id"]))
    return {
        "id": int(chemical["id"]),
        "code": chemical["code"],
        "name": chemical["name"],
        "kind": chemical["kind"],
        "received_l": litres(stock["received_ml"]),
        "used_l": litres(stock["used_ml"]),
        "on_hand_l": litres(stock["on_hand_ml"]),
        "reorder_below_l": litres(int(chemical["reorder_below_ml"])),
        "below_reorder": stock["on_hand_ml"] < int(chemical["reorder_below_ml"]),
        "usage_cost": format_money(stock["used_cost_cents"]),
        "cleans": stock["cleans"],
        "notes": chemical["notes"],
    }


def _last_passed_clean(store: Store, asset_id: int) -> sqlite3.Row | None:
    return store.one(
        "SELECT * FROM sanitation_cleans WHERE asset_id = ?"
        " AND status = 'passed' ORDER BY performed_on DESC, id DESC LIMIT 1",
        (asset_id,),
    )


def _swabs(store: Store, clean_id: int) -> list[sqlite3.Row]:
    return store.all(
        "SELECT * FROM sanitation_swabs WHERE clean_id = ? ORDER BY id", (clean_id,)
    )


def _swab_view(swab: sqlite3.Row) -> dict[str, Any]:
    return {
        "id": int(swab["id"]),
        "clean_id": int(swab["clean_id"]),
        "kind": swab["kind"],
        "reading": int(swab["reading"]),
        "limit": int(swab["limit_value"]),
        "result": swab["result"],
        "taken_on": swab["taken_on"],
        "location": swab["location"],
    }


def asset_state(store: Store, asset: sqlite3.Row, on: date) -> dict[str, Any]:
    """Derive due date and clearance for one asset as of ``on``.

    The due clock runs from the last passed clean (or from
    commissioning before the first one); failed attempts never
    move it. Clearance additionally needs the swab evidence the
    plan demands and no failure recorded since that clean.
    """
    frequency = int(asset["frequency_days"])
    last = _last_passed_clean(store, int(asset["id"]))
    flags: list[str] = []
    if last is None:
        anchor = date.fromisoformat(str(asset["commissioned_on"]))
        next_due = anchor + timedelta(days=frequency)
        flags.append("never_cleaned")
        swab_state = "none"
    else:
        anchor = date.fromisoformat(str(last["performed_on"]))
        next_due = anchor + timedelta(days=frequency)
        swabs = _swabs(store, int(last["id"]))
        if any(s["result"] == "failed" for s in swabs):
            swab_state = "failed"
            flags.append("failed_swab_reclean_required")
            failed_on = min(
                date.fromisoformat(str(s["taken_on"]))
                for s in swabs
                if s["result"] == "failed"
            )
            next_due = min(next_due, failed_on)
        elif swabs:
            swab_state = "passed"
        elif asset["requires_swab"]:
            swab_state = "awaiting"
            flags.append("awaiting_swab")
            next_due = min(next_due, anchor)
        else:
            swab_state = "not_required"
        later_failures = _int_scalar(
            store,
            "SELECT COUNT(*) FROM sanitation_cleans"
            " WHERE asset_id = ? AND status = 'failed' AND id > ?",
            (asset["id"], last["id"]),
        )
        if later_failures:
            flags.append("failed_attempt_since_last_pass")
    days_until_due = (next_due - on).days
    if days_until_due < 0:
        due_status = "overdue"
        flags.append("overdue")
    elif days_until_due == 0:
        due_status = "due"
        flags.append("due_today")
    elif days_until_due <= DUE_SOON_DAYS:
        due_status = "due_soon"
    else:
        due_status = "ok"
    cleared = (
        last is not None
        and swab_state in ("passed", "not_required")
        and due_status in ("ok", "due_soon")
        and "failed_attempt_since_last_pass" not in flags
    )
    if not cleared:
        flags.append("not_cleared_for_use")
    return {
        "last_passed_clean_on": anchor.isoformat() if last else None,
        "last_passed_clean_id": int(last["id"]) if last else None,
        "next_due_on": next_due.isoformat(),
        "days_until_due": days_until_due,
        "days_overdue": max(-days_until_due, 0),
        "due_status": due_status,
        "swab_state": swab_state,
        "cleared_for_use": cleared,
        "flags": flags,
    }


def asset_view(store: Store, asset: sqlite3.Row, on: date) -> dict[str, Any]:
    view: dict[str, Any] = {
        "id": int(asset["id"]),
        "code": asset["code"],
        "name": asset["name"],
        "equipment_type": asset["equipment_type"],
        "area": asset["area"],
        "plan": asset["plan_code"],
        "commissioned_on": asset["commissioned_on"],
        "notes": asset["notes"],
    }
    view.update(asset_state(store, asset, on))
    return view


def clean_view(store: Store, clean: sqlite3.Row) -> dict[str, Any]:
    return {
        "id": int(clean["id"]),
        "asset": clean["asset_code"],
        "plan": clean["plan_code"],
        "performed_on": clean["performed_on"],
        "operator": clean["operator"],
        "status": clean["status"],
        "passed": clean["status"] == "passed",
        "failure_reasons": [r for r in str(clean["failure_reasons"]).split("; ") if r],
        "chemical": clean["chemical_code"],
        "chemical_batch": clean["chemical_batch"],
        "chemical_used_l": litres(int(clean["chemical_used_ml"])),
        "chemical_cost": format_money(int(clean["chemical_cost_cents"])),
        "measured_concentration_pct": format_scaled(
            int(clean["measured_concentration_pct_x100"]), 100
        ),
        "measured_temperature_c": format_scaled(
            int(clean["measured_temperature_c_x10"]), 10
        ),
        "contact_minutes": int(clean["contact_minutes"]),
        "swabs": [_swab_view(s) for s in _swabs(store, int(clean["id"]))],
        "notes": clean["notes"],
    }


def plan_add(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    code = require_code(args.code)
    name = require_text(args.name, "name")
    equipment_type = require_choice(
        args.equipment_type, "equipment-type", EQUIPMENT_TYPES
    )
    frequency = require_int(
        args.frequency_days, "frequency-days", minimum=1, maximum=365
    )
    atp_limit = require_int(
        args.atp_limit_rlu, "atp-limit-rlu", minimum=1, maximum=100000
    )
    micro_limit = require_int(
        args.micro_limit_cfu, "micro-limit-cfu", minimum=0, maximum=100000
    )
    with store.write(args.actor):
        try:
            store.conn.execute(
                "INSERT INTO sanitation_plans (code, name, equipment_type,"
                " area, frequency_days, atp_limit_rlu, micro_limit_cfu,"
                " requires_swab, status, notes, actor, created_at)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'active', ?, ?, ?)",
                (
                    code,
                    name,
                    equipment_type,
                    optional_text(args.area),
                    frequency,
                    atp_limit,
                    micro_limit,
                    0 if args.no_swab else 1,
                    optional_text(args.notes),
                    args.actor,
                    now_iso(),
                ),
            )
        except sqlite3.IntegrityError as exc:
            raise conflict_or_validation(
                exc, f"sanitation plan {code!r} already exists"
            ) from exc
        plan = get_plan(store, code)
        _audit(
            store,
            args.actor,
            "plan_add",
            "sanitation_plans",
            int(plan["id"]),
            code=code,
            equipment_type=equipment_type,
            frequency_days=frequency,
        )
    return {"plan": plan_view(store, get_plan(store, code))}


def plan_status(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    status = require_choice(args.status, "status", PLAN_STATUSES)
    with store.write(args.actor):
        plan = get_plan(store, args.plan)
        if plan["status"] == status:
            raise TransitionError(f"plan {plan['code']} is already {status}")
        store.conn.execute(
            "UPDATE sanitation_plans SET status = ? WHERE id = ?", (status, plan["id"])
        )
        _audit(
            store,
            args.actor,
            "plan_status",
            "sanitation_plans",
            int(plan["id"]),
            code=plan["code"],
            status=status,
        )
    return {"plan": plan_view(store, get_plan(store, args.plan))}


def plan_list(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    rows = store.all("SELECT * FROM sanitation_plans ORDER BY code")
    if args.status:
        status = require_choice(args.status, "status", PLAN_STATUSES)
        rows = [r for r in rows if r["status"] == status]
    return {"plans": [plan_view(store, r) for r in rows], "count": len(rows)}


def step_add(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    kind = require_choice(args.kind, "kind", STEP_KINDS)
    concentration = parse_scaled(
        args.min_concentration_pct,
        "min-concentration-pct",
        100,
        minimum=0,
        maximum=10000,
    )
    contact = require_int(
        args.min_contact_minutes, "min-contact-minutes", minimum=0, maximum=1440
    )
    temperature = parse_scaled(
        args.min_temperature_c, "min-temperature-c", 10, minimum=-100, maximum=1200
    )
    dose_ml = (
        parse_litres(args.planned_dose_l, "planned-dose-l")
        if args.planned_dose_l
        else 0
    )
    if kind in ("caustic_wash", "acid_wash", "sanitise") and not args.chemical:
        raise ValidationError(f"a {kind} step needs a chemical")
    if args.chemical and concentration <= 0:
        raise ValidationError("a chemical step needs a positive min-concentration-pct")
    with store.write(args.actor):
        plan = get_plan(store, args.plan)
        if plan["status"] != "active":
            raise TransitionError(
                f"plan {plan['code']} is {plan['status']}; no new steps"
            )
        chemical_id = (
            int(get_chemical(store, args.chemical)["id"]) if args.chemical else None
        )
        step_no = _int_scalar(
            store,
            "SELECT COALESCE(MAX(step_no), 0) + 1"
            " FROM sanitation_plan_steps WHERE plan_id = ?",
            (plan["id"],),
        )
        store.conn.execute(
            "INSERT INTO sanitation_plan_steps (plan_id, step_no, kind,"
            " chemical_id, min_concentration_pct_x100,"
            " min_contact_minutes, min_temperature_c_x10,"
            " planned_dose_ml, notes, actor, created_at)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                plan["id"],
                step_no,
                kind,
                chemical_id,
                concentration,
                contact,
                temperature,
                dose_ml,
                optional_text(args.notes),
                args.actor,
                now_iso(),
            ),
        )
        _audit(
            store,
            args.actor,
            "step_add",
            "sanitation_plans",
            int(plan["id"]),
            code=plan["code"],
            step_no=step_no,
            kind=kind,
        )
    return {"plan": plan_view(store, get_plan(store, args.plan))}


def asset_add(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    code = require_code(args.code)
    name = require_text(args.name, "name")
    equipment_type = require_choice(
        args.equipment_type, "equipment-type", EQUIPMENT_TYPES
    )
    on = on_date(args)
    with store.write(args.actor):
        plan = get_plan(store, args.plan)
        if plan["status"] != "active":
            raise TransitionError(
                f"plan {plan['code']} is {plan['status']};"
                " assets bind to an active plan only"
            )
        if plan["equipment_type"] != equipment_type:
            raise ValidationError(
                f"plan {plan['code']} is for {plan['equipment_type']},"
                f" not {equipment_type}"
            )
        try:
            store.conn.execute(
                "INSERT INTO sanitation_assets (code, name, equipment_type,"
                " area, plan_id, commissioned_on, notes, actor, created_at)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    code,
                    name,
                    equipment_type,
                    optional_text(args.area) or str(plan["area"]),
                    plan["id"],
                    on.isoformat(),
                    optional_text(args.notes),
                    args.actor,
                    now_iso(),
                ),
            )
        except sqlite3.IntegrityError as exc:
            raise conflict_or_validation(
                exc, f"sanitation asset {code!r} already exists"
            ) from exc
        asset = get_asset(store, code)
        _audit(
            store,
            args.actor,
            "asset_add",
            "sanitation_assets",
            int(asset["id"]),
            code=code,
            plan=plan["code"],
        )
    return {"asset": asset_view(store, get_asset(store, code), on)}


def asset_list(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    on = on_date(args)
    rows = store.all(_ASSET_SELECT + " ORDER BY a.code")
    views = [asset_view(store, r, on) for r in rows]
    if args.uncleared:
        views = [v for v in views if not v["cleared_for_use"]]
    return {"assets": views, "count": len(views), "as_of": on.isoformat()}


def chemical_add(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    code = require_code(args.code)
    name = require_text(args.name, "name")
    kind = require_choice(args.kind, "kind", CHEMICAL_KINDS)
    reorder_ml = (
        parse_litres(args.reorder_below_l, "reorder-below-l")
        if args.reorder_below_l
        else 0
    )
    with store.write(args.actor):
        try:
            store.conn.execute(
                "INSERT INTO sanitation_chemicals (code, name, kind,"
                " reorder_below_ml, notes, actor, created_at)"
                " VALUES (?, ?, ?, ?, ?, ?, ?)",
                (
                    code,
                    name,
                    kind,
                    reorder_ml,
                    optional_text(args.notes),
                    args.actor,
                    now_iso(),
                ),
            )
        except sqlite3.IntegrityError as exc:
            raise conflict_or_validation(
                exc, f"sanitation chemical {code!r} already exists"
            ) from exc
        chemical = get_chemical(store, code)
        _audit(
            store,
            args.actor,
            "chemical_add",
            "sanitation_chemicals",
            int(chemical["id"]),
            code=code,
            kind=kind,
        )
    return {"chemical": chemical_view(store, get_chemical(store, code))}


def chemical_receive(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    batch = require_code(args.batch, "batch")
    quantity_ml = parse_litres(args.quantity_l, "quantity-l")
    if quantity_ml <= 0:
        raise ValidationError("quantity-l must be positive")
    cost_cents = parse_money(args.cost, "cost") if args.cost else 0
    if cost_cents < 0:
        raise ValidationError("cost cannot be negative")
    on = on_date(args)
    expiry = None
    if args.expiry_on:
        expiry = parse_date(args.expiry_on, "expiry-on")
        if expiry < on:
            raise ValidationError("expiry-on is before the receipt date")
    with store.write(args.actor):
        chemical = get_chemical(store, args.chemical)
        try:
            cursor = store.conn.execute(
                "INSERT INTO sanitation_chemical_receipts (chemical_id,"
                " batch, quantity_ml, cost_cents, received_on, expiry_on,"
                " supplier, notes, actor, created_at)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    chemical["id"],
                    batch,
                    quantity_ml,
                    cost_cents,
                    on.isoformat(),
                    expiry.isoformat() if expiry else None,
                    optional_text(args.supplier),
                    optional_text(args.notes),
                    args.actor,
                    now_iso(),
                ),
            )
        except sqlite3.IntegrityError as exc:
            raise conflict_or_validation(
                exc, f"batch {batch!r} of {chemical['code']} already received"
            ) from exc
        receipt_id = int(cursor.lastrowid or 0)
        _audit(
            store,
            args.actor,
            "chemical_receive",
            "sanitation_chemicals",
            int(chemical["id"]),
            code=chemical["code"],
            batch=batch,
            quantity_l=litres(quantity_ml),
        )
    return {
        "receipt": {
            "id": receipt_id,
            "chemical": chemical["code"],
            "batch": batch,
            "quantity_l": litres(quantity_ml),
            "cost": format_money(cost_cents),
            "received_on": on.isoformat(),
            "expiry_on": expiry.isoformat() if expiry else None,
        },
        "chemical": chemical_view(store, get_chemical(store, args.chemical)),
    }


def chemical_list(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    rows = store.all("SELECT * FROM sanitation_chemicals ORDER BY code")
    return {"chemicals": [chemical_view(store, r) for r in rows], "count": len(rows)}


def schedule(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    on = on_date(args)
    rows = store.all(_ASSET_SELECT + " ORDER BY a.code")
    if args.asset:
        wanted = get_asset(store, args.asset)["code"]
        rows = [r for r in rows if r["code"] == wanted]
    entries = []
    for asset in rows:
        state = asset_state(store, asset, on)
        entries.append(
            {
                "asset": asset["code"],
                "name": asset["name"],
                "equipment_type": asset["equipment_type"],
                "area": asset["area"],
                "plan": asset["plan_code"],
                "frequency_days": int(asset["frequency_days"]),
                **state,
            }
        )
    entries.sort(key=lambda e: (str(e["next_due_on"]), str(e["asset"])))
    if args.due_only:
        entries = [e for e in entries if e["due_status"] in ("overdue", "due")]
    return {"as_of": on.isoformat(), "schedule": entries, "count": len(entries)}


def _governing_minimums(
    steps: list[sqlite3.Row], chemical_id: int
) -> tuple[int, int, int]:
    """Strictest minimums among the steps using one chemical."""
    relevant = [s for s in steps if s["chemical_id"] == chemical_id]
    if not relevant:
        raise ValidationError(
            "that chemical is not used by any step of the asset's plan"
        )
    return (
        max(int(s["min_concentration_pct_x100"]) for s in relevant),
        max(int(s["min_contact_minutes"]) for s in relevant),
        max(int(s["min_temperature_c_x10"]) for s in relevant),
    )


def clean_add(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    operator = require_text(args.operator, "operator")
    batch = require_code(args.batch, "batch")
    used_ml = parse_litres(args.chemical_used_l, "chemical-used-l")
    if used_ml <= 0:
        raise ValidationError("chemical-used-l must be positive")
    concentration = parse_scaled(
        args.measured_concentration_pct,
        "measured-concentration-pct",
        100,
        minimum=0,
        maximum=10000,
    )
    temperature = parse_scaled(
        args.measured_temperature_c,
        "measured-temperature-c",
        10,
        minimum=-100,
        maximum=1200,
    )
    contact = require_int(
        args.contact_minutes, "contact-minutes", minimum=0, maximum=1440
    )
    on = on_date(args)
    with store.write(args.actor):
        asset = get_asset(store, args.asset)
        if asset["plan_status"] != "active":
            raise TransitionError(
                f"plan {asset['plan_code']} is {asset['plan_status']};"
                " no cleans book against it"
            )
        if on < date.fromisoformat(str(asset["commissioned_on"])):
            raise ValidationError(
                f"clean dated {on.isoformat()} is before {asset['code']}"
                f" was commissioned on {asset['commissioned_on']}"
            )
        chemical = get_chemical(store, args.chemical)
        steps = _steps(store, int(asset["plan_id"]))
        if not steps:
            raise TransitionError(
                f"plan {asset['plan_code']} has no steps;"
                " a clean cannot be judged against an empty plan"
            )
        min_conc, min_contact, min_temp = _governing_minimums(
            steps, int(chemical["id"])
        )
        receipt = store.one(
            "SELECT * FROM sanitation_chemical_receipts"
            " WHERE chemical_id = ? AND batch = ? COLLATE NOCASE",
            (chemical["id"], batch),
        )
        if receipt is None:
            raise NotFoundError(f"no batch {batch!r} received for {chemical['code']}")
        if receipt["expiry_on"] and str(receipt["expiry_on"]) < on.isoformat():
            raise TransitionError(
                f"batch {batch} of {chemical['code']} expired on"
                f" {receipt['expiry_on']}; it cannot be used on"
                f" {on.isoformat()}"
            )
        batch_used = _int_scalar(
            store,
            "SELECT COALESCE(SUM(chemical_used_ml), 0)"
            " FROM sanitation_cleans"
            " WHERE chemical_id = ? AND chemical_batch = ?",
            (chemical["id"], receipt["batch"]),
        )
        batch_on_hand = int(receipt["quantity_ml"]) - batch_used
        if used_ml > batch_on_hand:
            raise InsufficientError(
                f"batch {batch} of {chemical['code']} holds"
                f" {litres(batch_on_hand)} L; the clean needs"
                f" {litres(used_ml)} L"
            )
        cost_cents = used_ml * int(receipt["cost_cents"]) // int(receipt["quantity_ml"])
        reasons: list[str] = []
        if concentration < min_conc:
            reasons.append(
                f"concentration {format_scaled(concentration, 100)}%"
                f" below the {format_scaled(min_conc, 100)}% minimum"
            )
        if contact < min_contact:
            reasons.append(
                f"contact {contact} minutes below the" f" {min_contact} minute minimum"
            )
        if temperature < min_temp:
            reasons.append(
                f"temperature {format_scaled(temperature, 10)} C below"
                f" the {format_scaled(min_temp, 10)} C minimum"
            )
        status = "failed" if reasons else "passed"
        cursor = store.conn.execute(
            "INSERT INTO sanitation_cleans (asset_id, plan_id, performed_on,"
            " operator, status, failure_reasons, chemical_id,"
            " chemical_batch, chemical_used_ml, chemical_cost_cents,"
            " measured_concentration_pct_x100,"
            " measured_temperature_c_x10, contact_minutes, notes,"
            " actor, created_at)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                asset["id"],
                asset["plan_id"],
                on.isoformat(),
                operator,
                status,
                "; ".join(reasons),
                chemical["id"],
                receipt["batch"],
                used_ml,
                cost_cents,
                concentration,
                temperature,
                contact,
                optional_text(args.notes),
                args.actor,
                now_iso(),
            ),
        )
        clean_id = int(cursor.lastrowid or 0)
        _audit(
            store,
            args.actor,
            "clean_add",
            "sanitation_assets",
            int(asset["id"]),
            code=asset["code"],
            clean_id=clean_id,
            status=status,
            chemical=chemical["code"],
            batch=str(receipt["batch"]),
        )
    return {
        "clean": clean_view(store, get_clean(store, clean_id)),
        "asset": asset_view(store, get_asset(store, args.asset), on),
    }


def clean_list(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    query = (
        "SELECT c.*, a.code AS asset_code, p.code AS plan_code,"
        " ch.code AS chemical_code FROM sanitation_cleans c"
        " JOIN sanitation_assets a ON a.id = c.asset_id"
        " JOIN sanitation_plans p ON p.id = c.plan_id"
        " JOIN sanitation_chemicals ch ON ch.id = c.chemical_id"
    )
    params: list[Any] = []
    clauses: list[str] = []
    if args.asset:
        clauses.append("c.asset_id = ?")
        params.append(int(get_asset(store, args.asset)["id"]))
    if args.status:
        clauses.append("c.status = ?")
        params.append(require_choice(args.status, "status", CLEAN_STATUSES))
    if clauses:
        query += " WHERE " + " AND ".join(clauses)
    query += " ORDER BY c.performed_on, c.id"
    rows = store.all(query, tuple(params))
    return {"cleans": [clean_view(store, r) for r in rows], "count": len(rows)}


def swab_add(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    kind = require_choice(args.kind, "kind", SWAB_KINDS)
    reading = require_int(args.reading, "reading", minimum=0, maximum=1000000)
    on = on_date(args)
    with store.write(args.actor):
        clean = get_clean(store, args.clean)
        if clean["status"] != "passed":
            raise TransitionError(
                f"clean {clean['id']} on {clean['asset_code']} failed its"
                " parameters; re-clean before swabbing"
            )
        if on < date.fromisoformat(str(clean["performed_on"])):
            raise ValidationError(
                f"swab dated {on.isoformat()} is before the clean on"
                f" {clean['performed_on']}"
            )
        existing = _swabs(store, int(clean["id"]))
        if any(s["result"] == "failed" for s in existing):
            raise TransitionError(
                f"clean {clean['id']} already failed a swab;"
                " a re-clean is required, not another swab"
            )
        if any(s["kind"] == kind for s in existing):
            raise TransitionError(
                f"clean {clean['id']} already has a {kind} swab result"
            )
        asset = get_asset(store, str(clean["asset_code"]))
        limit = int(
            asset["atp_limit_rlu"] if kind == "atp" else asset["micro_limit_cfu"]
        )
        result = "passed" if reading <= limit else "failed"
        cursor = store.conn.execute(
            "INSERT INTO sanitation_swabs (clean_id, kind, reading,"
            " limit_value, result, taken_on, location, notes, actor,"
            " created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                clean["id"],
                kind,
                reading,
                limit,
                result,
                on.isoformat(),
                optional_text(args.location),
                optional_text(args.notes),
                args.actor,
                now_iso(),
            ),
        )
        swab_id = int(cursor.lastrowid or 0)
        _audit(
            store,
            args.actor,
            "swab_add",
            "sanitation_assets",
            int(asset["id"]),
            code=asset["code"],
            clean_id=int(clean["id"]),
            kind=kind,
            reading=reading,
            result=result,
        )
    swab = store.one("SELECT * FROM sanitation_swabs WHERE id = ?", (swab_id,))
    if swab is None:  # just inserted above
        raise ValidationError("swab record unavailable")
    return {
        "swab": _swab_view(swab),
        "clean": clean_view(store, get_clean(store, args.clean)),
        "asset": asset_view(store, get_asset(store, str(clean["asset_code"])), on),
    }


def report(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    on = on_date(args)
    assets = store.all(_ASSET_SELECT + " ORDER BY a.code")
    views = [asset_view(store, a, on) for a in assets]
    due = [v for v in views if v["due_status"] in ("overdue", "due")]
    uncleared = [v for v in views if not v["cleared_for_use"]]
    failed_rows = store.all(
        "SELECT c.*, a.code AS asset_code, p.code AS plan_code,"
        " ch.code AS chemical_code FROM sanitation_cleans c"
        " JOIN sanitation_assets a ON a.id = c.asset_id"
        " JOIN sanitation_plans p ON p.id = c.plan_id"
        " JOIN sanitation_chemicals ch ON ch.id = c.chemical_id"
        " WHERE c.status = 'failed' ORDER BY c.performed_on DESC, c.id DESC"
    )
    failed_swabs = store.all(
        "SELECT s.*, a.code AS asset_code FROM sanitation_swabs s"
        " JOIN sanitation_cleans c ON c.id = s.clean_id"
        " JOIN sanitation_assets a ON a.id = c.asset_id"
        " WHERE s.result = 'failed' ORDER BY s.taken_on DESC, s.id DESC"
    )
    total_cleans = _int_scalar(store, "SELECT COUNT(*) FROM sanitation_cleans")
    passed_cleans = _int_scalar(
        store, "SELECT COUNT(*) FROM sanitation_cleans WHERE status = 'passed'"
    )
    chemicals = [
        chemical_view(store, c)
        for c in store.all("SELECT * FROM sanitation_chemicals ORDER BY code")
    ]
    total_cost = sum(
        _chemical_stock(store, int(c["id"]))["used_cost_cents"]
        for c in store.all("SELECT id FROM sanitation_chemicals")
    )
    return {
        "as_of": on.isoformat(),
        "assets": len(views),
        "cleared_for_use": len(views) - len(uncleared),
        "due_or_overdue": due,
        "due_or_overdue_count": len(due),
        "overdue_count": sum(1 for v in views if v["due_status"] == "overdue"),
        "uncleared_equipment": uncleared,
        "failed_attempts": [clean_view(store, r) for r in failed_rows],
        "failed_attempt_count": len(failed_rows),
        "failed_swabs": [
            {**_swab_view(s), "asset": s["asset_code"]} for s in failed_swabs
        ],
        "total_cleans": total_cleans,
        "passed_cleans": passed_cleans,
        "pass_rate_pct": percent(passed_cleans, total_cleans),
        "chemicals": chemicals,
        "total_chemical_cost": format_money(total_cost),
    }


def register(sub: argparse._SubParsersAction[Any]) -> None:
    sanitation = sub.add_parser(
        "sanitation", help="cellar sanitation and CIP programme"
    ).add_subparsers(dest="sanitation_command", required=True)

    def add(
        name: str, help_text: str, handler: Callable[..., dict[str, Any]]
    ) -> argparse.ArgumentParser:
        parser: argparse.ArgumentParser = sanitation.add_parser(name, help=help_text)
        parser.set_defaults(handler=handler)
        return parser

    p = add("plan-add", "define a CIP plan", plan_add)
    p.add_argument("code")
    p.add_argument("--name", required=True)
    p.add_argument("--equipment-type", required=True, choices=EQUIPMENT_TYPES)
    p.add_argument("--area")
    p.add_argument("--frequency-days", type=int, required=True)
    p.add_argument("--atp-limit-rlu", type=int, default=150)
    p.add_argument("--micro-limit-cfu", type=int, default=10)
    p.add_argument("--no-swab", action="store_true")
    p.add_argument("--notes")
    p = add("plan-status", "retire or reactivate a plan", plan_status)
    p.add_argument("plan")
    p.add_argument("status", choices=PLAN_STATUSES)
    p = add("plan-list", "list CIP plans with steps", plan_list)
    p.add_argument("--status", choices=PLAN_STATUSES)
    p = add("step-add", "append a step to a plan", step_add)
    p.add_argument("plan")
    p.add_argument("--kind", required=True, choices=STEP_KINDS)
    p.add_argument("--chemical")
    p.add_argument("--min-concentration-pct", default="0")
    p.add_argument("--min-contact-minutes", type=int, default=0)
    p.add_argument("--min-temperature-c", default="0")
    p.add_argument("--planned-dose-l")
    p.add_argument("--notes")
    p = add("asset-add", "bind equipment to a plan", asset_add)
    p.add_argument("code")
    p.add_argument("--name", required=True)
    p.add_argument("--equipment-type", required=True, choices=EQUIPMENT_TYPES)
    p.add_argument("--plan", required=True)
    p.add_argument("--area")
    p.add_argument("--on", help="commissioned date")
    p.add_argument("--notes")
    p = add("asset-list", "assets with clearance state", asset_list)
    p.add_argument("--uncleared", action="store_true")
    p.add_argument("--on")
    p = add("chemical-add", "register a chemical", chemical_add)
    p.add_argument("code")
    p.add_argument("--name", required=True)
    p.add_argument("--kind", required=True, choices=CHEMICAL_KINDS)
    p.add_argument("--reorder-below-l")
    p.add_argument("--notes")
    p = add("chemical-receive", "receive a batch", chemical_receive)
    p.add_argument("chemical")
    p.add_argument("--batch", required=True)
    p.add_argument("--quantity-l", required=True)
    p.add_argument("--cost")
    p.add_argument("--supplier")
    p.add_argument("--expiry-on")
    p.add_argument("--on")
    p.add_argument("--notes")
    add("chemical-list", "stock by chemical", chemical_list)
    p = add("schedule", "due dates derived per asset", schedule)
    p.add_argument("--asset")
    p.add_argument("--due-only", action="store_true")
    p.add_argument("--on")
    p = add("clean-add", "record a clean execution", clean_add)
    p.add_argument("asset")
    p.add_argument("--operator", required=True)
    p.add_argument("--chemical", required=True)
    p.add_argument("--batch", required=True)
    p.add_argument("--chemical-used-l", required=True)
    p.add_argument("--measured-concentration-pct", required=True)
    p.add_argument("--measured-temperature-c", required=True)
    p.add_argument("--contact-minutes", type=int, required=True)
    p.add_argument("--on")
    p.add_argument("--notes")
    p = add("clean-list", "clean attempts, pass or fail", clean_list)
    p.add_argument("--asset")
    p.add_argument("--status", choices=CLEAN_STATUSES)
    p = add("swab-add", "ATP/micro verification swab", swab_add)
    p.add_argument("clean", type=int)
    p.add_argument("--kind", required=True, choices=SWAB_KINDS)
    p.add_argument("--reading", type=int, required=True)
    p.add_argument("--location")
    p.add_argument("--on")
    p.add_argument("--notes")
    p = add("report", "due cleans, failures, clearance, chemical cost", report)
    p.add_argument("--on")
