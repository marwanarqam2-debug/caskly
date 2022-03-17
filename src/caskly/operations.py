"""Equipment, maintenance records and staff tasks.

Equipment carries a service interval; recording a service (directly
or by completing a linked maintenance task) moves the next-due
date. The operations report answers the two questions a manager
asks each morning: what servicing is due or overdue, and which
open tasks have passed their due date.

Retired equipment is terminal and refuses new tasks; equipment
with open tasks cannot be retired until they are finished or
cancelled, so work never points at a machine that is gone.
"""

from __future__ import annotations

import argparse
import sqlite3
from datetime import date, timedelta
from typing import Any

from caskly.common import get_block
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
    require_choice,
    require_code,
    require_int,
    require_text,
)

EQUIPMENT_KINDS = (
    "tractor",
    "sprayer",
    "harvester",
    "press",
    "pump",
    "forklift",
    "other",
)
EQUIPMENT_STATUSES = ("active", "maintenance", "retired")
MAINTENANCE_KINDS = ("service", "repair", "inspection")
TASK_KINDS = ("vineyard", "cellar", "maintenance", "harvest", "other")
TASK_PRIORITIES = ("low", "normal", "high", "urgent")
TASK_STATUSES = ("open", "in_progress", "done", "cancelled")


def get_equipment(store: Store, ref: str) -> sqlite3.Row:
    row = store.one(
        "SELECT * FROM equipment WHERE code = ? COLLATE NOCASE OR id = ?",
        (ref, int(ref) if ref.isdigit() else -1),
    )
    if row is None:
        raise NotFoundError(f"no equipment {ref!r}")
    return row


def next_service_due(row: sqlite3.Row) -> str | None:
    if row["last_serviced_on"] is None or row["service_interval_days"] is None:
        return None
    last = date.fromisoformat(str(row["last_serviced_on"]))
    return (last + timedelta(days=int(row["service_interval_days"]))).isoformat()


def equipment_view(row: sqlite3.Row, *, as_of: date | None = None) -> dict[str, Any]:
    data = row_dict(row) or {}
    hours = data.pop("meter_hours_x10", None)
    data["meter_hours"] = None if hours is None else format_scaled(int(hours), 10)
    due = next_service_due(row)
    data["next_service_due"] = due
    if as_of is not None:
        data["service_overdue"] = (
            due is not None
            and row["status"] != "retired"
            and date.fromisoformat(due) < as_of
        )
        data["service_due_soon"] = (
            due is not None
            and row["status"] != "retired"
            and as_of <= date.fromisoformat(due) <= as_of + timedelta(days=14)
        )
    return data


def add_equipment(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    code = require_code(args.code)
    interval = (
        None
        if args.service_interval_days is None
        else require_int(
            args.service_interval_days,
            "service-interval-days",
            minimum=1,
            maximum=3650,
        )
    )
    acquired = (
        None
        if args.acquired_on is None
        else parse_date(args.acquired_on, "acquired-on").isoformat()
    )
    last_serviced = (
        None
        if args.last_serviced_on is None
        else parse_date(args.last_serviced_on, "last-serviced-on").isoformat()
    )
    if acquired and last_serviced and last_serviced < acquired:
        raise ValidationError("last-serviced-on precedes acquired-on")
    hours = (
        None
        if args.meter_hours is None
        else parse_scaled(args.meter_hours, "meter-hours", 10, minimum=0)
    )
    with store.write(args.actor):
        try:
            cur = store.conn.execute(
                "INSERT INTO equipment (code, name, kind, acquired_on,"
                " service_interval_days, last_serviced_on,"
                " meter_hours_x10, notes, created_at)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    code,
                    require_text(args.name, "name"),
                    require_choice(args.kind, "kind", EQUIPMENT_KINDS),
                    acquired,
                    interval,
                    last_serviced,
                    hours,
                    optional_text(args.notes),
                    now_iso(),
                ),
            )
        except sqlite3.IntegrityError as exc:
            raise conflict_or_validation(
                exc, f"equipment {code!r} already exists"
            ) from exc
        equipment_id = int(cur.lastrowid or 0)
        store.audit(
            args.actor,
            "equipment.add",
            "equipment",
            equipment_id,
            {"code": code, "kind": args.kind},
        )
    return {"equipment": equipment_view(get_equipment(store, code))}


def list_equipment(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    as_of = date.today() if args.as_of is None else parse_date(args.as_of, "as-of")
    sql = "SELECT * FROM equipment WHERE 1 = 1"
    params: list[Any] = []
    if args.kind:
        sql += " AND kind = ?"
        params.append(require_choice(args.kind, "kind", EQUIPMENT_KINDS))
    if args.status:
        sql += " AND status = ?"
        params.append(require_choice(args.status, "status", EQUIPMENT_STATUSES))
    rows = store.all(sql + " ORDER BY code", tuple(params))
    return {"equipment": [equipment_view(row, as_of=as_of) for row in rows]}


def show_equipment(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    equipment = get_equipment(store, args.code)
    records = store.all(
        "SELECT * FROM maintenance_records WHERE equipment_id = ?"
        " ORDER BY on_date DESC, id DESC",
        (equipment["id"],),
    )
    tasks = store.all(
        "SELECT * FROM tasks WHERE equipment_id = ? ORDER BY id DESC",
        (equipment["id"],),
    )
    total_cost = sum(int(row["cost_cents"]) for row in records)
    return {
        "equipment": equipment_view(equipment, as_of=date.today()),
        "maintenance": [maintenance_view(row) for row in records],
        "maintenance_cost_total": format_money(total_cost),
        "tasks": [task_view(row) for row in tasks],
    }


def set_equipment_status(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    equipment = get_equipment(store, args.code)
    target = require_choice(args.status, "status", EQUIPMENT_STATUSES)
    if equipment["status"] == "retired":
        raise TransitionError(
            f"equipment {equipment['code']} is retired; that is final"
        )
    if target == equipment["status"]:
        raise TransitionError(f"equipment {equipment['code']} is already {target}")
    with store.write(args.actor):
        if target == "retired":
            open_tasks = int(
                store.scalar(
                    "SELECT COUNT(*) FROM tasks WHERE equipment_id = ?"
                    " AND status IN ('open', 'in_progress')",
                    (equipment["id"],),
                )
                or 0
            )
            if open_tasks:
                raise TransitionError(
                    f"equipment {equipment['code']} has {open_tasks} open"
                    " task(s); finish or cancel them before retiring it"
                )
        store.conn.execute(
            "UPDATE equipment SET status = ? WHERE id = ?",
            (target, equipment["id"]),
        )
        store.audit(
            args.actor,
            "equipment.status",
            "equipment",
            int(equipment["id"]),
            {"code": equipment["code"], "to": target},
        )
    return {"equipment": equipment_view(get_equipment(store, args.code))}


def maintenance_view(row: sqlite3.Row) -> dict[str, Any]:
    data = row_dict(row) or {}
    data["cost"] = format_money(int(data.pop("cost_cents")))
    hours = data.pop("meter_hours_x10", None)
    data["meter_hours"] = None if hours is None else format_scaled(int(hours), 10)
    return data


def _record_maintenance(
    store: Store,
    equipment: sqlite3.Row,
    *,
    kind: str,
    on_date: str,
    cost_cents: int,
    meter_hours_x10: int | None,
    technician: str,
    notes: str,
) -> int:
    """Insert a maintenance row; caller holds the write transaction."""
    if (
        meter_hours_x10 is not None
        and equipment["meter_hours_x10"] is not None
        and meter_hours_x10 < int(equipment["meter_hours_x10"])
    ):
        raise ValidationError(
            "meter-hours is below the last recorded reading "
            f"({format_scaled(int(equipment['meter_hours_x10']), 10)})"
        )
    cur = store.conn.execute(
        "INSERT INTO maintenance_records (equipment_id, kind, on_date,"
        " cost_cents, meter_hours_x10, technician, notes, created_at)"
        " VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
        (
            equipment["id"],
            kind,
            on_date,
            cost_cents,
            meter_hours_x10,
            technician,
            notes,
            now_iso(),
        ),
    )
    updates: list[str] = []
    params: list[Any] = []
    if kind in ("service", "inspection") and (
        equipment["last_serviced_on"] is None
        or on_date > str(equipment["last_serviced_on"])
    ):
        updates.append("last_serviced_on = ?")
        params.append(on_date)
    if meter_hours_x10 is not None:
        updates.append("meter_hours_x10 = ?")
        params.append(meter_hours_x10)
    if updates:
        store.conn.execute(
            f"UPDATE equipment SET {', '.join(updates)} WHERE id = ?",  # noqa: S608
            (*params, equipment["id"]),
        )
    return int(cur.lastrowid or 0)


def add_maintenance(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    equipment = get_equipment(store, args.equipment)
    if equipment["status"] == "retired":
        raise TransitionError(f"equipment {equipment['code']} is retired")
    kind = require_choice(args.kind, "kind", MAINTENANCE_KINDS)
    on_date = parse_date(args.on, "on").isoformat()
    cost = parse_money(args.cost, "cost") if args.cost else 0
    if cost < 0:
        raise ValidationError("cost must not be negative")
    hours = (
        None
        if args.meter_hours is None
        else parse_scaled(args.meter_hours, "meter-hours", 10, minimum=0)
    )
    with store.write(args.actor):
        record_id = _record_maintenance(
            store,
            equipment,
            kind=kind,
            on_date=on_date,
            cost_cents=cost,
            meter_hours_x10=hours,
            technician=optional_text(args.technician),
            notes=optional_text(args.notes),
        )
        store.audit(
            args.actor,
            "equipment.maintenance",
            "equipment",
            int(equipment["id"]),
            {"code": equipment["code"], "kind": kind, "on": on_date},
        )
    row = store.one(
        "SELECT m.*, e.code AS equipment_code FROM maintenance_records m"
        " JOIN equipment e ON e.id = m.equipment_id WHERE m.id = ?",
        (record_id,),
    )
    if row is None:  # pragma: no cover - just inserted
        raise NotFoundError("maintenance record vanished")
    return {
        "maintenance": maintenance_view(row),
        "equipment": equipment_view(get_equipment(store, args.equipment)),
    }


def task_view(row: sqlite3.Row, *, as_of: date | None = None) -> dict[str, Any]:
    data = row_dict(row) or {}
    estimate = data.pop("estimate_minutes", None)
    data["estimate_hours"] = (
        None if estimate is None else format_scaled(int(estimate) * 10 // 6, 100)
    )
    if as_of is not None:
        data["overdue"] = (
            row["status"] in ("open", "in_progress")
            and row["due_on"] is not None
            and date.fromisoformat(str(row["due_on"])) < as_of
        )
    return data


def get_task(store: Store, task_id: int) -> sqlite3.Row:
    row = store.one(
        "SELECT t.*, b.code AS block_code, e.code AS equipment_code"
        " FROM tasks t"
        " LEFT JOIN blocks b ON b.id = t.block_id"
        " LEFT JOIN equipment e ON e.id = t.equipment_id"
        " WHERE t.id = ?",
        (task_id,),
    )
    if row is None:
        raise NotFoundError(f"no task {task_id}")
    return row


def add_task(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    kind = require_choice(args.kind, "kind", TASK_KINDS)
    block_id = get_block(store, args.block)["id"] if args.block else None
    equipment = get_equipment(store, args.equipment) if args.equipment else None
    if equipment is not None and equipment["status"] == "retired":
        raise TransitionError(f"equipment {equipment['code']} is retired; no new tasks")
    if kind == "maintenance" and equipment is None:
        raise ValidationError("a maintenance task needs --equipment")
    due_on = (
        None if args.due_on is None else parse_date(args.due_on, "due-on").isoformat()
    )
    estimate_minutes: int | None = None
    if args.estimate_hours is not None:
        estimate_minutes = (
            parse_scaled(args.estimate_hours, "estimate-hours", 100, minimum=1)
            * 60
            // 100
        )
    with store.write(args.actor):
        cur = store.conn.execute(
            "INSERT INTO tasks (title, kind, block_id, equipment_id,"
            " assignee, priority, due_on, estimate_minutes, notes,"
            " created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                require_text(args.title, "title"),
                kind,
                block_id,
                None if equipment is None else equipment["id"],
                optional_text(args.assignee),
                require_choice(args.priority, "priority", TASK_PRIORITIES),
                due_on,
                estimate_minutes,
                optional_text(args.notes),
                now_iso(),
            ),
        )
        task_id = int(cur.lastrowid or 0)
        store.audit(
            args.actor,
            "task.add",
            "task",
            task_id,
            {"title": args.title, "kind": kind},
        )
    return {"task": task_view(get_task(store, task_id))}


def list_tasks(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    as_of = date.today() if args.as_of is None else parse_date(args.as_of, "as-of")
    sql = (
        "SELECT t.*, b.code AS block_code, e.code AS equipment_code"
        " FROM tasks t"
        " LEFT JOIN blocks b ON b.id = t.block_id"
        " LEFT JOIN equipment e ON e.id = t.equipment_id WHERE 1 = 1"
    )
    params: list[Any] = []
    if args.status:
        sql += " AND t.status = ?"
        params.append(require_choice(args.status, "status", TASK_STATUSES))
    if args.kind:
        sql += " AND t.kind = ?"
        params.append(require_choice(args.kind, "kind", TASK_KINDS))
    if args.assignee:
        sql += " AND t.assignee = ? COLLATE NOCASE"
        params.append(args.assignee)
    if args.overdue:
        sql += (
            " AND t.status IN ('open', 'in_progress')"
            " AND t.due_on IS NOT NULL AND t.due_on < ?"
        )
        params.append(as_of.isoformat())
    rows = store.all(
        sql + " ORDER BY CASE t.priority WHEN 'urgent' THEN 0 WHEN 'high'"
        " THEN 1 WHEN 'normal' THEN 2 ELSE 3 END,"
        " t.due_on IS NULL, t.due_on, t.id",
        tuple(params),
    )
    return {"tasks": [task_view(row, as_of=as_of) for row in rows]}


def _task_transition(
    store: Store, args: argparse.Namespace, target: str
) -> dict[str, Any]:
    task = get_task(store, args.id)
    allowed = {
        "in_progress": ("open",),
        "done": ("open", "in_progress"),
        "cancelled": ("open", "in_progress"),
    }
    if task["status"] not in allowed[target]:
        raise TransitionError(
            f"task {args.id} is {task['status']}; it cannot become {target}"
        )
    completed_on = None
    if target == "done":
        completed_on = (
            date.today().isoformat()
            if getattr(args, "on", None) is None
            else parse_date(args.on, "on").isoformat()
        )
    with store.write(args.actor):
        store.conn.execute(
            "UPDATE tasks SET status = ?, completed_on = ? WHERE id = ?",
            (target, completed_on, args.id),
        )
        maintenance_id: int | None = None
        if (
            target == "done"
            and getattr(args, "record_service", False)
            and task["equipment_id"] is not None
        ):
            equipment = get_equipment(store, str(task["equipment_id"]))
            cost = parse_money(args.cost, "cost") if args.cost else 0
            if cost < 0:
                raise ValidationError("cost must not be negative")
            maintenance_id = _record_maintenance(
                store,
                equipment,
                kind="service",
                on_date=str(completed_on),
                cost_cents=cost,
                meter_hours_x10=None,
                technician=optional_text(getattr(args, "technician", None)),
                notes=f"via task {args.id}: {task['title']}",
            )
        store.audit(
            args.actor,
            f"task.{target}",
            "task",
            args.id,
            {"title": task["title"], "maintenance_id": maintenance_id},
        )
    return {"task": task_view(get_task(store, args.id))}


def start_task(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    return _task_transition(store, args, "in_progress")


def complete_task(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    return _task_transition(store, args, "done")


def cancel_task(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    return _task_transition(store, args, "cancelled")


def operations_report(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    as_of = date.today() if args.as_of is None else parse_date(args.as_of, "as-of")
    equipment = store.all(
        "SELECT * FROM equipment WHERE status != 'retired' ORDER BY code"
    )
    views = [equipment_view(row, as_of=as_of) for row in equipment]
    tasks = store.all(
        "SELECT t.*, b.code AS block_code, e.code AS equipment_code"
        " FROM tasks t"
        " LEFT JOIN blocks b ON b.id = t.block_id"
        " LEFT JOIN equipment e ON e.id = t.equipment_id"
        " WHERE t.status IN ('open', 'in_progress')"
        " ORDER BY t.due_on IS NULL, t.due_on, t.id"
    )
    task_views = [task_view(row, as_of=as_of) for row in tasks]
    by_status = {
        status: int(
            store.scalar("SELECT COUNT(*) FROM tasks WHERE status = ?", (status,)) or 0
        )
        for status in TASK_STATUSES
    }
    return {
        "as_of": as_of.isoformat(),
        "service_overdue": [v for v in views if v["service_overdue"]],
        "service_due_soon": [v for v in views if v["service_due_soon"]],
        "equipment_in_maintenance": [v for v in views if v["status"] == "maintenance"],
        "open_tasks": task_views,
        "overdue_tasks": [t for t in task_views if t["overdue"]],
        "tasks_by_status": by_status,
    }


def register(sub: argparse._SubParsersAction[Any]) -> None:
    equipment = sub.add_parser(
        "equipment", help="equipment and maintenance"
    ).add_subparsers(dest="equipment_command", required=True)
    p = equipment.add_parser("add", help="register equipment")
    p.add_argument("code")
    p.add_argument("--name", required=True)
    p.add_argument("--kind", choices=EQUIPMENT_KINDS, default="other")
    p.add_argument("--acquired-on")
    p.add_argument("--service-interval-days", type=int)
    p.add_argument("--last-serviced-on")
    p.add_argument("--meter-hours")
    p.add_argument("--notes")
    p.set_defaults(handler=add_equipment)
    p = equipment.add_parser("list", help="list equipment")
    p.add_argument("--kind", choices=EQUIPMENT_KINDS)
    p.add_argument("--status", choices=EQUIPMENT_STATUSES)
    p.add_argument("--as-of")
    p.set_defaults(handler=list_equipment)
    p = equipment.add_parser("show", help="equipment, maintenance and tasks")
    p.add_argument("code")
    p.set_defaults(handler=show_equipment)
    p = equipment.add_parser("status", help="change equipment status")
    p.add_argument("code")
    p.add_argument("status", choices=EQUIPMENT_STATUSES)
    p.set_defaults(handler=set_equipment_status)
    p = equipment.add_parser("maintenance", help="record maintenance")
    p.add_argument("equipment")
    p.add_argument("--kind", choices=MAINTENANCE_KINDS, default="service")
    p.add_argument("--on", required=True, help="YYYY-MM-DD")
    p.add_argument("--cost", help="USD, e.g. 250.00")
    p.add_argument("--meter-hours")
    p.add_argument("--technician")
    p.add_argument("--notes")
    p.set_defaults(handler=add_maintenance)

    task = sub.add_parser("task", help="staff tasks").add_subparsers(
        dest="task_command", required=True
    )
    p = task.add_parser("add", help="create a task")
    p.add_argument("title")
    p.add_argument("--kind", choices=TASK_KINDS, default="other")
    p.add_argument("--block")
    p.add_argument("--equipment")
    p.add_argument("--assignee")
    p.add_argument("--priority", choices=TASK_PRIORITIES, default="normal")
    p.add_argument("--due-on")
    p.add_argument("--estimate-hours")
    p.add_argument("--notes")
    p.set_defaults(handler=add_task)
    p = task.add_parser("list", help="list tasks by priority and due date")
    p.add_argument("--status", choices=TASK_STATUSES)
    p.add_argument("--kind", choices=TASK_KINDS)
    p.add_argument("--assignee")
    p.add_argument("--overdue", action="store_true")
    p.add_argument("--as-of")
    p.set_defaults(handler=list_tasks)
    p = task.add_parser("start", help="start an open task")
    p.add_argument("id", type=int)
    p.set_defaults(handler=start_task)
    p = task.add_parser("complete", help="complete a task")
    p.add_argument("id", type=int)
    p.add_argument("--on", help="completion date YYYY-MM-DD")
    p.add_argument(
        "--record-service",
        action="store_true",
        help="also record a service on the linked equipment",
    )
    p.add_argument("--cost", help="service cost USD, with --record-service")
    p.add_argument("--technician")
    p.set_defaults(handler=complete_task)
    p = task.add_parser("cancel", help="cancel an open task")
    p.add_argument("id", type=int)
    p.set_defaults(handler=cancel_task)

    p = sub.add_parser("ops", help="overdue servicing and open/overdue tasks")
    p.add_argument("--as-of")
    p.set_defaults(handler=operations_report)
