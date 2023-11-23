"""Trellis infrastructure: systems, inspections and repairs.

A trellis is capital that quietly rots: posts lean, wires sag,
anchors pull, and the failure only becomes visible at harvest when
a loaded row comes down. This module is the asset register and the
evidence layer for that infrastructure.

* A system is one trellis installation on one block: kind (VSP,
  GDC, lyre, pergola, bush, Scott Henry, Smart-Dyson), rows covered,
  row length, posts, wires per row and wire material, installed
  date, expected life and installed cost. Derived figures are never
  typed: total wire length (rows x row length x wires), posts per
  row, age, remaining life, replacement year and cost per row all
  come from the recorded facts. A system whose age passes its
  expected life is flagged overdue for replacement, not silently
  kept.
* Inspections are transect checks of one system: posts checked and
  failed, wire spans checked and sagging, anchors checked and
  failed. Failure rates and a condition grade (sound / fair / poor
  / critical) are derived from those counts; failed can never
  exceed checked. An inspection that finds failures says the system
  needs repair, and repairs can cite the inspection that found the
  work -- but only an inspection of the same system.
* Repairs are planned work with a quantity and unit cost, so the
  budget is derived (quantity x unit cost), completed with an
  actual cost, or cancelled with a reason. Completing a repair
  that replaces posts or wires is recorded against the system; a
  retired system takes no new inspections or repairs.
* The report lists systems by latest condition, overdue
  replacements, systems with no inspection in the last year,
  outstanding failed posts from the latest inspection of each
  system, and planned versus spent repair money.
"""

from __future__ import annotations

import argparse
import sqlite3
from datetime import date, timedelta
from typing import Any

from caskly.common import entity_auditor, get_block, on_date
from caskly.errors import (
    ConflictError,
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

SYSTEM_KINDS = (
    "vsp",
    "gdc",
    "lyre",
    "pergola",
    "bush",
    "scott_henry",
    "smart_dyson",
    "other",
)
WIRE_MATERIALS = ("stainless", "galvanised", "corten", "plastic", "other")
REPAIR_KINDS = (
    "post_replace",
    "wire_replace",
    "wire_tension",
    "anchor_reset",
    "clip_replace",
    "end_assembly",
    "other",
)
# (minimum worst failure percent, condition), worst-first.
CONDITION_BANDS = (
    (15.0, "critical"),
    (7.0, "poor"),
    (2.0, "fair"),
    (0.0, "sound"),
)
INSPECTION_STALE_DAYS = 365

_audit = entity_auditor("trellis")


def condition(worst_failure_pct: float) -> str:
    for minimum, label in CONDITION_BANDS:
        if worst_failure_pct >= minimum:
            return label
    return "sound"  # pragma: no cover - bands end at 0


def _money(value: str | None, field: str) -> int | None:
    if not value:
        return None
    cents = parse_money(value, field)
    if cents < 0:
        raise ValidationError(f"{field} must not be negative")
    return cents


def get_system(store: Store, ref: str) -> sqlite3.Row:
    row = store.one(
        "SELECT t.*, b.code AS block_code FROM trellis_systems t"
        " JOIN blocks b ON b.id = t.block_id"
        " WHERE t.code = ? COLLATE NOCASE OR t.id = ?",
        (ref, int(ref) if ref.isdigit() else -1),
    )
    if row is None:
        raise NotFoundError(f"no trellis system {ref!r}")
    return row


def get_inspection(store: Store, ref: str) -> sqlite3.Row:
    row = store.one(
        "SELECT i.*, t.code AS system_code FROM trellis_inspections i"
        " JOIN trellis_systems t ON t.id = i.system_id"
        " WHERE i.code = ? COLLATE NOCASE OR i.id = ?",
        (ref, int(ref) if ref.isdigit() else -1),
    )
    if row is None:
        raise NotFoundError(f"no trellis inspection {ref!r}")
    return row


def get_repair(store: Store, ref: str) -> sqlite3.Row:
    row = store.one(
        "SELECT r.*, t.code AS system_code FROM trellis_repairs r"
        " JOIN trellis_systems t ON t.id = r.system_id"
        " WHERE r.code = ? COLLATE NOCASE OR r.id = ?",
        (ref, int(ref) if ref.isdigit() else -1),
    )
    if row is None:
        raise NotFoundError(f"no trellis repair {ref!r}")
    return row


def _latest_inspection(store: Store, system_id: int) -> sqlite3.Row | None:
    return store.one(
        "SELECT i.*, t.code AS system_code FROM trellis_inspections i"
        " JOIN trellis_systems t ON t.id = i.system_id"
        " WHERE i.system_id = ? AND i.status = 'recorded'"
        " ORDER BY i.inspected_on DESC, i.id DESC LIMIT 1",
        (system_id,),
    )


def inspection_view(row: sqlite3.Row) -> dict[str, Any]:
    data = row_dict(row) or {}
    rates = {
        "post_failure_pct": percent(
            int(data["posts_failed"]), int(data["posts_checked"])
        ),
        "wire_sag_pct": percent(int(data["wires_sagging"]), int(data["wires_checked"])),
        "anchor_failure_pct": percent(
            int(data["anchors_failed"]), int(data["anchors_checked"])
        ),
    }
    data.update(rates)
    worst = max(rates.values())
    data["worst_failure_pct"] = worst
    data["condition"] = condition(worst)
    data["failures_total"] = (
        int(data["posts_failed"])
        + int(data["wires_sagging"])
        + int(data["anchors_failed"])
    )
    data["needs_repair"] = data["failures_total"] > 0
    return data


def system_view(store: Store, row: sqlite3.Row, as_of: date) -> dict[str, Any]:
    data = row_dict(row) or {}
    cost = data.pop("cost_cents")
    data["cost"] = None if cost is None else format_money(int(cost))
    rows = int(data["rows_covered"])
    row_length_cm = int(data.pop("row_length_cm"))
    data["row_length_m"] = format_scaled(row_length_cm, 100)
    wires = int(data["wires_per_row"])
    wire_cm = rows * row_length_cm * wires
    data["total_wire_km"] = format_scaled(wire_cm, 100000)
    data["posts_per_row"] = round(int(data["posts_total"]) / rows, 2)
    data["cost_per_row"] = None if cost is None else format_money(int(cost) // rows)
    installed = parse_date(str(data["installed_on"]))
    age_days = (as_of - installed).days
    data["age_years"] = round(age_days / 365.25, 1)
    life = data.get("expected_life_years")
    if life:
        due = installed + timedelta(days=int(life) * 365)
        data["replacement_due_on"] = due.isoformat()
        data["replacement_overdue"] = bool(data["status"] == "active" and due < as_of)
        data["remaining_life_years"] = round((due - as_of).days / 365.25, 1)
    else:
        data["replacement_due_on"] = None
        data["replacement_overdue"] = False
        data["remaining_life_years"] = None
    latest = _latest_inspection(store, int(row["id"]))
    if latest is None:
        data["latest_inspection"] = None
        data["condition"] = None
        data["inspection_stale"] = data["status"] == "active"
    else:
        view = inspection_view(latest)
        data["latest_inspection"] = {
            "code": view["code"],
            "inspected_on": view["inspected_on"],
            "condition": view["condition"],
            "failures_total": view["failures_total"],
        }
        data["condition"] = view["condition"]
        stale_from = parse_date(str(view["inspected_on"])) + timedelta(
            days=INSPECTION_STALE_DAYS
        )
        data["inspection_stale"] = bool(
            data["status"] == "active" and stale_from < as_of
        )
    planned = store.scalar(
        "SELECT COALESCE(SUM(quantity * unit_cost_cents), 0)"
        " FROM trellis_repairs WHERE system_id = ? AND status = 'planned'",
        (int(row["id"]),),
    )
    spent = store.scalar(
        "SELECT COALESCE(SUM(actual_cost_cents), 0) FROM trellis_repairs"
        " WHERE system_id = ? AND status = 'done'",
        (int(row["id"]),),
    )
    data["planned_repair_budget"] = format_money(int(planned or 0))
    data["repair_spend"] = format_money(int(spent or 0))
    return data


def repair_view(row: sqlite3.Row) -> dict[str, Any]:
    data = row_dict(row) or {}
    unit = data.pop("unit_cost_cents")
    actual = data.pop("actual_cost_cents")
    data["unit_cost"] = format_money(int(unit))
    data["budget"] = format_money(int(unit) * int(data["quantity"]))
    data["actual_cost"] = None if actual is None else format_money(int(actual))
    if actual is not None:
        data["variance"] = format_money(int(actual) - int(unit) * int(data["quantity"]))
    else:
        data["variance"] = None
    return data


def add_system(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    code = require_code(args.code)
    block = get_block(store, args.block)
    if block["status"] == "retired":
        raise TransitionError(f"block {block['code']} is retired")
    kind = require_choice(args.kind, "kind", SYSTEM_KINDS)
    material = require_choice(args.wire_material, "wire-material", WIRE_MATERIALS)
    rows = require_int(args.rows, "rows", minimum=1, maximum=100000)
    posts = require_int(args.posts, "posts", minimum=0, maximum=10000000)
    wires = require_int(args.wires_per_row, "wires-per-row", minimum=0, maximum=50)
    if kind == "bush" and wires:
        raise ValidationError("a bush-vine system has no wires; --wires-per-row 0")
    if kind != "bush" and wires == 0:
        raise ValidationError(f"a {kind} system needs at least one wire per row")
    row_length_cm = parse_scaled(args.row_length_m, "row-length-m", 100, minimum=100)
    life = (
        None
        if args.expected_life_years is None
        else require_int(
            args.expected_life_years, "expected-life-years", minimum=1, maximum=100
        )
    )
    installed_on = on_date(args)
    cost = _money(args.cost, "cost")
    with store.write(args.actor):
        try:
            cur = store.conn.execute(
                "INSERT INTO trellis_systems (code, block_id, kind,"
                " rows_covered, row_length_cm, posts_total, wires_per_row,"
                " wire_material, installed_on, expected_life_years,"
                " cost_cents, notes, created_at)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    code,
                    int(block["id"]),
                    kind,
                    rows,
                    row_length_cm,
                    posts,
                    wires,
                    material,
                    installed_on.isoformat(),
                    life,
                    cost,
                    optional_text(args.notes),
                    now_iso(),
                ),
            )
        except sqlite3.IntegrityError as exc:
            raise conflict_or_validation(
                exc, f"trellis system {code} already exists"
            ) from exc
        _audit(
            store,
            args.actor,
            "system.add",
            "trellis_systems",
            int(cur.lastrowid or 0),
            code=code,
            block=block["code"],
            kind=kind,
            rows=rows,
        )
    return {"system": system_view(store, get_system(store, code), installed_on)}


def retire_system(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    row = get_system(store, args.code)
    if row["status"] != "active":
        raise TransitionError(f"trellis system {row['code']} is already retired")
    planned = store.one(
        "SELECT code FROM trellis_repairs WHERE system_id = ?"
        " AND status = 'planned' ORDER BY id LIMIT 1",
        (int(row["id"]),),
    )
    if planned is not None:
        raise TransitionError(
            f"repair {planned['code']} is still planned on {row['code']};"
            " complete or cancel it before retiring the system"
        )
    reason = require_text(args.reason, "reason")
    with store.write(args.actor):
        store.conn.execute(
            "UPDATE trellis_systems SET status = 'retired',"
            " retire_reason = ? WHERE id = ?",
            (reason, int(row["id"])),
        )
        _audit(
            store,
            args.actor,
            "system.retire",
            "trellis_systems",
            int(row["id"]),
            code=row["code"],
            reason=reason,
        )
    return {"system": system_view(store, get_system(store, args.code), date.today())}


def list_systems(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    as_of = parse_date(args.as_of, "as-of") if args.as_of else date.today()
    sql = (
        "SELECT t.*, b.code AS block_code FROM trellis_systems t"
        " JOIN blocks b ON b.id = t.block_id WHERE 1 = 1"
    )
    params: list[Any] = []
    if args.block:
        sql += " AND t.block_id = ?"
        params.append(int(get_block(store, args.block)["id"]))
    if args.kind:
        sql += " AND t.kind = ?"
        params.append(require_choice(args.kind, "kind", SYSTEM_KINDS))
    if not args.include_retired:
        sql += " AND t.status = 'active'"
    rows = store.all(sql + " ORDER BY t.code", tuple(params))
    views = [system_view(store, row, as_of) for row in rows]
    if args.condition:
        wanted = require_choice(
            args.condition, "condition", ("sound", "fair", "poor", "critical")
        )
        views = [v for v in views if v["condition"] == wanted]
    return {"systems": views}


def show_system(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    as_of = parse_date(args.as_of, "as-of") if args.as_of else date.today()
    return {"system": system_view(store, get_system(store, args.code), as_of)}


def _checked_pair(checked: int, failed: int, label: str) -> tuple[int, int]:
    checked = require_int(checked, f"{label}-checked", minimum=0, maximum=10000000)
    failed = require_int(failed, f"{label}-failed", minimum=0, maximum=10000000)
    if failed > checked:
        raise ValidationError(
            f"{label} failed ({failed}) cannot exceed checked ({checked})"
        )
    return checked, failed


def add_inspection(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    code = require_code(args.code)
    system = get_system(store, args.system)
    if system["status"] != "active":
        raise TransitionError(f"trellis system {system['code']} is retired")
    inspected_on = on_date(args)
    if inspected_on < parse_date(str(system["installed_on"])):
        raise ValidationError("inspection must not predate installation")
    posts_checked, posts_failed = _checked_pair(
        args.posts_checked, args.posts_failed, "posts"
    )
    wires_checked, wires_sagging = _checked_pair(
        args.wires_checked, args.wires_sagging, "wires"
    )
    anchors_checked, anchors_failed = _checked_pair(
        args.anchors_checked, args.anchors_failed, "anchors"
    )
    if posts_checked + wires_checked + anchors_checked == 0:
        raise ValidationError("an inspection must check something")
    if int(system["wires_per_row"]) == 0 and wires_checked:
        raise ValidationError(f"system {system['code']} has no wires to check")
    with store.write(args.actor):
        try:
            cur = store.conn.execute(
                "INSERT INTO trellis_inspections (code, system_id,"
                " inspected_on, posts_checked, posts_failed, wires_checked,"
                " wires_sagging, anchors_checked, anchors_failed, inspector,"
                " notes, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    code,
                    int(system["id"]),
                    inspected_on.isoformat(),
                    posts_checked,
                    posts_failed,
                    wires_checked,
                    wires_sagging,
                    anchors_checked,
                    anchors_failed,
                    optional_text(args.inspector, max_len=200),
                    optional_text(args.notes),
                    now_iso(),
                ),
            )
        except sqlite3.IntegrityError as exc:
            raise conflict_or_validation(
                exc, f"trellis inspection {code} already exists"
            ) from exc
        view = inspection_view(get_inspection(store, code))
        _audit(
            store,
            args.actor,
            "inspect",
            "trellis_inspections",
            int(cur.lastrowid or 0),
            code=code,
            system=system["code"],
            condition=view["condition"],
            failures_total=view["failures_total"],
        )
    return {"inspection": inspection_view(get_inspection(store, code))}


def void_inspection(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    row = get_inspection(store, args.code)
    if row["status"] == "void":
        raise TransitionError(f"inspection {row['code']} is already void")
    cited = store.one(
        "SELECT code FROM trellis_repairs WHERE inspection_id = ?"
        " AND status != 'cancelled' ORDER BY id LIMIT 1",
        (int(row["id"]),),
    )
    if cited is not None:
        raise ConflictError(
            f"repair {cited['code']} cites inspection {row['code']};"
            " cancel the repair before voiding its evidence"
        )
    reason = require_text(args.reason, "reason")
    with store.write(args.actor):
        store.conn.execute(
            "UPDATE trellis_inspections SET status = 'void',"
            " void_reason = ? WHERE id = ?",
            (reason, int(row["id"])),
        )
        _audit(
            store,
            args.actor,
            "inspect.void",
            "trellis_inspections",
            int(row["id"]),
            code=row["code"],
            reason=reason,
        )
    return {"inspection": inspection_view(get_inspection(store, args.code))}


def list_inspections(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    sql = (
        "SELECT i.*, t.code AS system_code FROM trellis_inspections i"
        " JOIN trellis_systems t ON t.id = i.system_id WHERE 1 = 1"
    )
    params: list[Any] = []
    if args.system:
        sql += " AND i.system_id = ?"
        params.append(int(get_system(store, args.system)["id"]))
    if not args.include_void:
        sql += " AND i.status = 'recorded'"
    rows = store.all(sql + " ORDER BY i.inspected_on DESC, i.id DESC", tuple(params))
    views = [inspection_view(row) for row in rows]
    if args.min_condition:
        order = ("sound", "fair", "poor", "critical")
        floor = order.index(require_choice(args.min_condition, "min-condition", order))
        views = [v for v in views if order.index(str(v["condition"])) >= floor]
    return {"inspections": views}


def plan_repair(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    code = require_code(args.code)
    system = get_system(store, args.system)
    if system["status"] != "active":
        raise TransitionError(f"trellis system {system['code']} is retired")
    kind = require_choice(args.kind, "kind", REPAIR_KINDS)
    if kind in ("wire_replace", "wire_tension") and not int(system["wires_per_row"]):
        raise ValidationError(f"system {system['code']} has no wires to repair")
    quantity = require_int(args.quantity, "quantity", minimum=1, maximum=10000000)
    unit_cost = _money(args.unit_cost, "unit-cost")
    if unit_cost is None:
        raise ValidationError("unit-cost is required")
    planned_on = on_date(args)
    due_on = parse_date(args.due, "due") if args.due else None
    if due_on is not None and due_on < planned_on:
        raise ValidationError("due date must not be before the planned date")
    inspection_id = None
    if args.inspection:
        inspection = get_inspection(store, args.inspection)
        if int(inspection["system_id"]) != int(system["id"]):
            raise ValidationError(
                f"inspection {inspection['code']} belongs to system"
                f" {inspection['system_code']}, not {system['code']}"
            )
        if inspection["status"] == "void":
            raise ValidationError(
                f"inspection {inspection['code']} is void and cannot"
                " justify a repair"
            )
        inspection_id = int(inspection["id"])
    with store.write(args.actor):
        try:
            cur = store.conn.execute(
                "INSERT INTO trellis_repairs (code, system_id, inspection_id,"
                " kind, quantity, unit_cost_cents, planned_on, due_on,"
                " contractor, notes, created_at)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    code,
                    int(system["id"]),
                    inspection_id,
                    kind,
                    quantity,
                    unit_cost,
                    planned_on.isoformat(),
                    due_on.isoformat() if due_on else None,
                    optional_text(args.contractor, max_len=200),
                    optional_text(args.notes),
                    now_iso(),
                ),
            )
        except sqlite3.IntegrityError as exc:
            raise conflict_or_validation(
                exc, f"trellis repair {code} already exists"
            ) from exc
        _audit(
            store,
            args.actor,
            "repair.plan",
            "trellis_repairs",
            int(cur.lastrowid or 0),
            code=code,
            system=system["code"],
            kind=kind,
            quantity=quantity,
        )
    return {"repair": repair_view(get_repair(store, code))}


def complete_repair(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    row = get_repair(store, args.code)
    if row["status"] != "planned":
        raise TransitionError(f"repair {row['code']} is {row['status']}, not planned")
    done_on = on_date(args)
    if done_on < parse_date(str(row["planned_on"])):
        raise ValidationError("completion must not predate planning")
    actual = _money(args.actual_cost, "actual-cost")
    if actual is None:
        actual = int(row["quantity"]) * int(row["unit_cost_cents"])
    with store.write(args.actor):
        store.conn.execute(
            "UPDATE trellis_repairs SET status = 'done', done_on = ?,"
            " actual_cost_cents = ? WHERE id = ?",
            (done_on.isoformat(), actual, int(row["id"])),
        )
        _audit(
            store,
            args.actor,
            "repair.done",
            "trellis_repairs",
            int(row["id"]),
            code=row["code"],
            actual_cost_cents=actual,
        )
    return {"repair": repair_view(get_repair(store, args.code))}


def cancel_repair(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    row = get_repair(store, args.code)
    if row["status"] != "planned":
        raise TransitionError(f"repair {row['code']} is {row['status']}, not planned")
    reason = require_text(args.reason, "reason")
    with store.write(args.actor):
        store.conn.execute(
            "UPDATE trellis_repairs SET status = 'cancelled',"
            " cancel_reason = ? WHERE id = ?",
            (reason, int(row["id"])),
        )
        _audit(
            store,
            args.actor,
            "repair.cancel",
            "trellis_repairs",
            int(row["id"]),
            code=row["code"],
            reason=reason,
        )
    return {"repair": repair_view(get_repair(store, args.code))}


def list_repairs(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    sql = (
        "SELECT r.*, t.code AS system_code FROM trellis_repairs r"
        " JOIN trellis_systems t ON t.id = r.system_id WHERE 1 = 1"
    )
    params: list[Any] = []
    if args.system:
        sql += " AND r.system_id = ?"
        params.append(int(get_system(store, args.system)["id"]))
    if args.status:
        sql += " AND r.status = ?"
        params.append(
            require_choice(args.status, "status", ("planned", "done", "cancelled"))
        )
    rows = store.all(sql + " ORDER BY r.planned_on DESC, r.id DESC", tuple(params))
    return {"repairs": [repair_view(row) for row in rows]}


def report(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    as_of = parse_date(args.as_of, "as-of") if args.as_of else date.today()
    rows = store.all(
        "SELECT t.*, b.code AS block_code FROM trellis_systems t"
        " JOIN blocks b ON b.id = t.block_id WHERE t.status = 'active'"
        " ORDER BY t.code"
    )
    views = [system_view(store, row, as_of) for row in rows]
    by_condition: dict[str, int] = {}
    for view in views:
        key = str(view["condition"] or "uninspected")
        by_condition[key] = by_condition.get(key, 0) + 1
    outstanding_posts = 0
    outstanding_wires = 0
    for row in rows:
        latest = _latest_inspection(store, int(row["id"]))
        if latest is not None:
            outstanding_posts += int(latest["posts_failed"])
            outstanding_wires += int(latest["wires_sagging"])
    overdue_repairs = [
        repair_view(row)
        for row in store.all(
            "SELECT r.*, t.code AS system_code FROM trellis_repairs r"
            " JOIN trellis_systems t ON t.id = r.system_id"
            " WHERE r.status = 'planned' AND r.due_on IS NOT NULL"
            " AND r.due_on < ? ORDER BY r.due_on",
            (as_of.isoformat(),),
        )
    ]
    planned_budget = store.scalar(
        "SELECT COALESCE(SUM(quantity * unit_cost_cents), 0)"
        " FROM trellis_repairs WHERE status = 'planned'"
    )
    spent = store.scalar(
        "SELECT COALESCE(SUM(actual_cost_cents), 0) FROM trellis_repairs"
        " WHERE status = 'done'"
    )
    return {
        "as_of": as_of.isoformat(),
        "active_systems": len(views),
        "systems_by_condition": by_condition,
        "poor_or_critical": [
            v for v in views if v["condition"] in ("poor", "critical")
        ],
        "replacement_overdue": [v for v in views if v["replacement_overdue"]],
        "inspection_stale": [v for v in views if v["inspection_stale"]],
        "outstanding_failed_posts": outstanding_posts,
        "outstanding_sagging_wires": outstanding_wires,
        "overdue_repairs": overdue_repairs,
        "planned_repair_budget": format_money(int(planned_budget or 0)),
        "repair_spend": format_money(int(spent or 0)),
        "total_wire_km": format_scaled(
            sum(
                int(row["rows_covered"])
                * int(row["row_length_cm"])
                * int(row["wires_per_row"])
                for row in rows
            ),
            100000,
        ),
    }


def register(sub: argparse._SubParsersAction[Any]) -> None:
    trellis = sub.add_parser(
        "trellis", help="trellis systems, inspections and repairs"
    ).add_subparsers(dest="trellis_command", required=True)
    system = trellis.add_parser("system", help="trellis systems").add_subparsers(
        dest="system_command", required=True
    )
    p = system.add_parser("add", help="register a trellis system")
    p.add_argument("code")
    p.add_argument("--block", required=True)
    p.add_argument("--kind", required=True, choices=SYSTEM_KINDS)
    p.add_argument("--rows", type=int, required=True)
    p.add_argument("--row-length-m", required=True)
    p.add_argument("--posts", type=int, required=True)
    p.add_argument("--wires-per-row", type=int, required=True)
    p.add_argument("--wire-material", default="galvanised", choices=WIRE_MATERIALS)
    p.add_argument("--expected-life-years", type=int)
    p.add_argument("--cost", help="installed cost USD")
    p.add_argument("--on", help="installed YYYY-MM-DD")
    p.add_argument("--notes")
    p.set_defaults(handler=add_system)
    p = system.add_parser("list", help="list trellis systems")
    p.add_argument("--block")
    p.add_argument("--kind", choices=SYSTEM_KINDS)
    p.add_argument("--condition", choices=("sound", "fair", "poor", "critical"))
    p.add_argument("--include-retired", action="store_true")
    p.add_argument("--as-of")
    p.set_defaults(handler=list_systems)
    p = system.add_parser("show", help="show one trellis system")
    p.add_argument("code")
    p.add_argument("--as-of")
    p.set_defaults(handler=show_system)
    p = system.add_parser("retire", help="retire a trellis system")
    p.add_argument("code")
    p.add_argument("--reason", required=True)
    p.set_defaults(handler=retire_system)
    inspect = trellis.add_parser(
        "inspect", help="condition inspections"
    ).add_subparsers(dest="inspect_command", required=True)
    p = inspect.add_parser("add", help="record an inspection")
    p.add_argument("code")
    p.add_argument("--system", required=True)
    p.add_argument("--posts-checked", type=int, default=0)
    p.add_argument("--posts-failed", type=int, default=0)
    p.add_argument("--wires-checked", type=int, default=0)
    p.add_argument("--wires-sagging", type=int, default=0)
    p.add_argument("--anchors-checked", type=int, default=0)
    p.add_argument("--anchors-failed", type=int, default=0)
    p.add_argument("--inspector")
    p.add_argument("--on", help="inspected YYYY-MM-DD")
    p.add_argument("--notes")
    p.set_defaults(handler=add_inspection)
    p = inspect.add_parser("void", help="void a mistaken inspection")
    p.add_argument("code")
    p.add_argument("--reason", required=True)
    p.set_defaults(handler=void_inspection)
    p = inspect.add_parser("list", help="list inspections")
    p.add_argument("--system")
    p.add_argument("--min-condition", choices=("sound", "fair", "poor", "critical"))
    p.add_argument("--include-void", action="store_true")
    p.set_defaults(handler=list_inspections)
    repair = trellis.add_parser("repair", help="repair work").add_subparsers(
        dest="repair_command", required=True
    )
    p = repair.add_parser("plan", help="plan a repair")
    p.add_argument("code")
    p.add_argument("--system", required=True)
    p.add_argument("--kind", required=True, choices=REPAIR_KINDS)
    p.add_argument("--quantity", type=int, required=True)
    p.add_argument("--unit-cost", required=True, help="USD per unit")
    p.add_argument("--inspection", help="inspection that found the work")
    p.add_argument("--due", help="due YYYY-MM-DD")
    p.add_argument("--contractor")
    p.add_argument("--on", help="planned YYYY-MM-DD")
    p.add_argument("--notes")
    p.set_defaults(handler=plan_repair)
    p = repair.add_parser("done", help="complete a planned repair")
    p.add_argument("code")
    p.add_argument("--actual-cost", help="USD; defaults to budget")
    p.add_argument("--on", help="completed YYYY-MM-DD")
    p.set_defaults(handler=complete_repair)
    p = repair.add_parser("cancel", help="cancel a planned repair")
    p.add_argument("code")
    p.add_argument("--reason", required=True)
    p.set_defaults(handler=cancel_repair)
    p = repair.add_parser("list", help="list repairs")
    p.add_argument("--system")
    p.add_argument("--status", choices=("planned", "done", "cancelled"))
    p.set_defaults(handler=list_repairs)
    p = trellis.add_parser("report", help="condition, overdue and spend report")
    p.add_argument("--as-of")
    p.set_defaults(handler=report)
