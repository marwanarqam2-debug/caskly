"""Top-working: converting established vines to a new variety.

Replanting a block costs three or four years of crop; grafting a
new variety onto the established trunk and root system -- top-
working -- costs one. This module runs that conversion as a
project with evidence at each step, because a grafting programme
that quietly took at forty percent is a replanting bill discovered
a year late.

* A project targets some or all of one planting's vines, from the
  variety already there to a different one (converting a variety
  to itself is refused), by chip bud, T-bud, cleft or whip-and-
  tongue graft. Live projects on one planting may not between
  them target more vines than the planting holds.
* Operations carry the work: cutback, grafting, sucker removal,
  training the new shoots, re-grafting failures, guard removal.
  Completing grafting operations stamps the project grafted and
  accumulates vines grafted; grafting more vines than the target
  is refused.
* Assessments count what the grafts did: vines checked, takes,
  weak unions and dead grafts, which must sum inside the checked
  count. The take rate projects established vines across the
  whole target, the shortfall is the re-graft list, and total
  operation spend over projected established vines is the true
  cost per converted vine.
* Retraining requires a latest take rate of at least seventy
  percent, or an override reason; producing requires the
  retraining year to have actually passed since grafting, or an
  override. Abandoning a project needs a reason and frees its
  vines for another attempt. Expected yield ramps from nothing in
  the grafting year to forty, eighty and a hundred percent of the
  mature per-vine yield, so the crop forecast knows the block is
  converting.
"""

from __future__ import annotations

import argparse
import sqlite3
from datetime import date
from typing import Any

from caskly.common import entity_auditor, get_planting, get_variety, on_date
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

METHODS = ("chip_bud", "t_bud", "cleft_graft", "whip_tongue")
STATUSES = ("planned", "grafted", "retraining", "producing", "abandoned")
LIVE = ("planned", "grafted", "retraining")
OPERATION_KINDS = (
    "cutback",
    "grafting",
    "sucker_removal",
    "training",
    "re_graft",
    "guard_removal",
    "other",
)
RETRAIN_MIN_TAKE_PCT = 70
REGRAFT_BELOW_PCT = 80
PRODUCING_MIN_DAYS = 270
# Share of mature yield expected by full years since grafting.
YIELD_RAMP_PCT = (0, 40, 80, 100)

_audit = entity_auditor("topwork")


def yield_ramp_pct(years_since_graft: int) -> int:
    if years_since_graft < 0:
        return 0
    return YIELD_RAMP_PCT[min(years_since_graft, len(YIELD_RAMP_PCT) - 1)]


def _money(value: str | None, field: str) -> int | None:
    if not value:
        return None
    cents = parse_money(value, field)
    if cents < 0:
        raise ValidationError(f"{field} must not be negative")
    return cents


def get_project(store: Store, ref: str) -> sqlite3.Row:
    row = store.one(
        "SELECT p.*, pl.block_id, pl.vine_count AS planting_vines,"
        " b.code AS block_code, fv.name AS from_variety,"
        " tv.name AS to_variety"
        " FROM topwork_projects p"
        " JOIN plantings pl ON pl.id = p.planting_id"
        " JOIN blocks b ON b.id = pl.block_id"
        " JOIN varieties fv ON fv.id = pl.variety_id"
        " JOIN varieties tv ON tv.id = p.to_variety_id"
        " WHERE p.code = ? COLLATE NOCASE OR p.id = ?",
        (ref, int(ref) if ref.isdigit() else -1),
    )
    if row is None:
        raise NotFoundError(f"no topwork project {ref!r}")
    return row


def get_operation(store: Store, ref: str) -> sqlite3.Row:
    row = store.one(
        "SELECT o.*, p.code AS project_code FROM topwork_operations o"
        " JOIN topwork_projects p ON p.id = o.project_id"
        " WHERE o.code = ? COLLATE NOCASE OR o.id = ?",
        (ref, int(ref) if ref.isdigit() else -1),
    )
    if row is None:
        raise NotFoundError(f"no topwork operation {ref!r}")
    return row


def _latest_assessment(store: Store, project_id: int) -> sqlite3.Row | None:
    return store.one(
        "SELECT * FROM topwork_assessments WHERE project_id = ?"
        " AND status = 'recorded'"
        " ORDER BY assessed_on DESC, id DESC LIMIT 1",
        (project_id,),
    )


def assessment_view(row: sqlite3.Row, vines_target: int) -> dict[str, Any]:
    data = row_dict(row) or {}
    checked = int(data["vines_checked"])
    takes = int(data["takes"])
    data["take_rate_pct"] = percent(takes, checked)
    data["weak_rate_pct"] = percent(int(data["weak"]), checked)
    data["dead_rate_pct"] = percent(int(data["dead"]), checked)
    projected = vines_target * takes // checked if checked else 0
    data["projected_established_vines"] = projected
    data["regraft_shortfall_vines"] = max(0, vines_target - projected)
    return data


def project_view(store: Store, row: sqlite3.Row) -> dict[str, Any]:
    data = row_dict(row) or {}
    data.pop("block_id", None)
    mature_centi = data.pop("mature_yield_centi_kg_vine")
    budget = data.pop("budget_cents")
    data["mature_yield_kg_vine"] = (
        None if mature_centi is None else format_scaled(int(mature_centi), 100)
    )
    data["budget"] = None if budget is None else format_money(int(budget))
    target = int(data["vines_target"])
    grafted = int(data["vines_grafted"])
    data["grafted_share_pct"] = percent(grafted, target)
    spend = int(
        store.scalar(
            "SELECT COALESCE(SUM(actual_cost_cents), 0)"
            " FROM topwork_operations WHERE project_id = ?"
            " AND status = 'done'",
            (int(row["id"]),),
        )
        or 0
    )
    data["spend"] = format_money(spend)
    if budget is not None:
        data["budget_remaining"] = format_money(int(budget) - spend)
    else:
        data["budget_remaining"] = None
    latest = _latest_assessment(store, int(row["id"]))
    data["latest_assessment"] = (
        None if latest is None else assessment_view(latest, target)
    )
    projected = (
        None
        if latest is None
        else int(data["latest_assessment"]["projected_established_vines"])
    )
    data["cost_per_established_vine"] = (
        format_money(spend // projected) if projected else None
    )
    grafted_on = data.get("grafted_on")
    if grafted_on and mature_centi is not None:
        years = (date.today() - parse_date(str(grafted_on))).days // 365
        ramp = yield_ramp_pct(years)
        data["years_since_graft"] = years
        data["yield_ramp_pct"] = ramp
        # centi kg/vine x vines x ramp% -> centi kg.
        expected_centi_kg = int(mature_centi) * target * ramp // 100
        data["expected_yield_kg"] = format_scaled(expected_centi_kg, 100)
    else:
        data["years_since_graft"] = None
        data["yield_ramp_pct"] = None
        data["expected_yield_kg"] = None
    ops = store.all(
        "SELECT status, COUNT(*) AS n FROM topwork_operations"
        " WHERE project_id = ? GROUP BY status",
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
    if actual is not None and data.get("vines_done"):
        data["cost_per_vine"] = format_money(int(actual) // int(data["vines_done"]))
    else:
        data["cost_per_vine"] = None
    return data


def _live_target_vines(store: Store, planting_id: int, exclude_id: int = -1) -> int:
    return int(
        store.scalar(
            "SELECT COALESCE(SUM(vines_target), 0) FROM topwork_projects"
            " WHERE planting_id = ? AND status IN ('planned',"
            " 'grafted', 'retraining') AND id != ?",
            (planting_id, exclude_id),
        )
        or 0
    )


def add_project(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    code = require_code(args.code)
    planting = get_planting(
        store,
        require_int(
            int(args.planting) if str(args.planting).isdigit() else -1,
            "planting",
            minimum=1,
        ),
    )
    if planting["status"] == "removed":
        raise TransitionError(f"planting {planting['id']} is removed")
    to_variety = get_variety(store, args.to_variety)
    if int(to_variety["id"]) == int(planting["variety_id"]):
        raise ValidationError(
            f"planting {planting['id']} is already"
            f" {planting['variety_name']}; top-working converts to a"
            " different variety"
        )
    method = require_choice(args.method, "method", METHODS)
    target = require_int(args.vines_target, "vines-target", minimum=1)
    held = int(planting["vine_count"])
    if target > held:
        raise ValidationError(
            f"vines-target {target} exceeds the planting's {held} vines"
        )
    live = _live_target_vines(store, int(planting["id"]))
    if live + target > held:
        raise TransitionError(
            f"live topwork projects already target {live} of the"
            f" planting's {held} vines"
        )
    mature = (
        None
        if not args.mature_yield_kg_vine
        else parse_scaled(
            args.mature_yield_kg_vine,
            "mature-yield-kg-vine",
            100,
            minimum=1,
            maximum=5000,
        )
    )
    budget = _money(args.budget, "budget")
    with store.write(args.actor):
        try:
            cur = store.conn.execute(
                "INSERT INTO topwork_projects (code, planting_id,"
                " to_variety_id, method, vines_target,"
                " mature_yield_centi_kg_vine, budget_cents, notes,"
                " created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    code,
                    int(planting["id"]),
                    int(to_variety["id"]),
                    method,
                    target,
                    mature,
                    budget,
                    optional_text(args.notes),
                    now_iso(),
                ),
            )
        except sqlite3.IntegrityError as exc:
            raise conflict_or_validation(
                exc, f"topwork project {code} already exists"
            ) from exc
        _audit(
            store,
            args.actor,
            "project.add",
            "topwork_projects",
            int(cur.lastrowid or 0),
            code=code,
            planting=int(planting["id"]),
            block=planting["block_code"],
            from_variety=planting["variety_name"],
            to_variety=to_variety["name"],
            vines_target=target,
        )
    return {"project": project_view(store, get_project(store, code))}


def set_status(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    row = get_project(store, args.code)
    target = require_choice(args.status, "status", STATUSES)
    current = str(row["status"])
    allowed = {
        "planned": ("abandoned",),
        "grafted": ("retraining", "abandoned"),
        "retraining": ("producing", "abandoned"),
        "producing": (),
        "abandoned": (),
    }
    if target == current:
        raise TransitionError(f"project {row['code']} is already {current}")
    if target not in allowed[current]:
        hint = (
            "; grafting operations move a planned project to grafted"
            if target == "grafted"
            else ""
        )
        raise TransitionError(
            f"project {row['code']} cannot go from {current} to" f" {target}{hint}"
        )
    override = optional_text(args.override_reason)
    if target == "retraining" and not override:
        latest = _latest_assessment(store, int(row["id"]))
        if latest is None:
            raise TransitionError(
                f"project {row['code']} has no take assessment;"
                " count the grafts before retraining, or use"
                " --override-reason"
            )
        rate = percent(int(latest["takes"]), int(latest["vines_checked"]))
        if rate < RETRAIN_MIN_TAKE_PCT:
            raise TransitionError(
                f"project {row['code']} took at {rate}%, below the"
                f" {RETRAIN_MIN_TAKE_PCT}% retraining floor;"
                " re-graft the failures first or use"
                " --override-reason"
            )
    if target == "producing" and not override:
        grafted_on = row["grafted_on"]
        days = (on_date(args) - parse_date(str(grafted_on))).days if grafted_on else 0
        if days < PRODUCING_MIN_DAYS:
            raise TransitionError(
                f"project {row['code']} was grafted {days} days ago;"
                " a converted vine needs its retraining season"
                f" ({PRODUCING_MIN_DAYS} days) before it produces,"
                " or use --override-reason"
            )
    if target == "abandoned" and not override:
        raise ValidationError("abandoning a project needs --override-reason")
    with store.write(args.actor):
        store.conn.execute(
            "UPDATE topwork_projects SET status = ?," " status_reason = ? WHERE id = ?",
            (target, override, int(row["id"])),
        )
        _audit(
            store,
            args.actor,
            "project.status",
            "topwork_projects",
            int(row["id"]),
            code=row["code"],
            from_status=current,
            to_status=target,
            override_reason=override,
        )
    return {"project": project_view(store, get_project(store, args.code))}


def list_projects(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    sql = (
        "SELECT p.*, pl.block_id, pl.vine_count AS planting_vines,"
        " b.code AS block_code, fv.name AS from_variety,"
        " tv.name AS to_variety FROM topwork_projects p"
        " JOIN plantings pl ON pl.id = p.planting_id"
        " JOIN blocks b ON b.id = pl.block_id"
        " JOIN varieties fv ON fv.id = pl.variety_id"
        " JOIN varieties tv ON tv.id = p.to_variety_id WHERE 1 = 1"
    )
    params: list[Any] = []
    if args.block:
        from caskly.common import get_block

        sql += " AND pl.block_id = ?"
        params.append(int(get_block(store, args.block)["id"]))
    if args.status:
        sql += " AND p.status = ?"
        params.append(require_choice(args.status, "status", STATUSES))
    elif not args.include_finished:
        sql += " AND p.status IN ('planned', 'grafted', 'retraining')"
    rows = store.all(sql + " ORDER BY p.id DESC", tuple(params))
    return {"projects": [project_view(store, row) for row in rows]}


def show_project(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    return {"project": project_view(store, get_project(store, args.code))}


def add_assessment(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    code = require_code(args.code)
    project = get_project(store, args.project)
    if project["status"] not in ("grafted", "retraining", "producing"):
        raise TransitionError(
            f"project {project['code']} is {project['status']};"
            " grafts are counted after grafting"
        )
    assessed_on = on_date(args)
    if project["grafted_on"] and assessed_on < parse_date(str(project["grafted_on"])):
        raise ValidationError("assessment must not predate grafting")
    checked = require_int(args.vines_checked, "vines-checked", minimum=1)
    takes = require_int(args.takes, "takes", minimum=0)
    weak = require_int(args.weak, "weak", minimum=0)
    dead = require_int(args.dead, "dead", minimum=0)
    if takes + weak + dead > checked:
        raise ValidationError("takes + weak + dead cannot exceed vines-checked")
    with store.write(args.actor):
        try:
            cur = store.conn.execute(
                "INSERT INTO topwork_assessments (code, project_id,"
                " assessed_on, vines_checked, takes, weak, dead,"
                " assessor, notes, created_at)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    code,
                    int(project["id"]),
                    assessed_on.isoformat(),
                    checked,
                    takes,
                    weak,
                    dead,
                    optional_text(args.assessor, max_len=200),
                    optional_text(args.notes),
                    now_iso(),
                ),
            )
        except sqlite3.IntegrityError as exc:
            raise conflict_or_validation(
                exc, f"topwork assessment {code} already exists"
            ) from exc
        row = store.one(
            "SELECT * FROM topwork_assessments WHERE id = ?",
            (int(cur.lastrowid or 0),),
        )
        view = assessment_view(row, int(project["vines_target"]))  # type: ignore[arg-type]
        _audit(
            store,
            args.actor,
            "assess",
            "topwork_assessments",
            int(cur.lastrowid or 0),
            code=code,
            project=project["code"],
            take_rate_pct=view["take_rate_pct"],
        )
    row = store.one(
        "SELECT * FROM topwork_assessments WHERE code = ? COLLATE NOCASE",
        (code,),
    )
    return {
        "assessment": assessment_view(row, int(project["vines_target"]))  # type: ignore[arg-type]
    }


def void_assessment(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    row = store.one(
        "SELECT a.*, p.vines_target FROM topwork_assessments a"
        " JOIN topwork_projects p ON p.id = a.project_id"
        " WHERE a.code = ? COLLATE NOCASE OR a.id = ?",
        (args.code, int(args.code) if args.code.isdigit() else -1),
    )
    if row is None:
        raise NotFoundError(f"no topwork assessment {args.code!r}")
    if row["status"] == "void":
        raise TransitionError(f"assessment {row['code']} is already void")
    reason = require_text(args.reason, "reason")
    with store.write(args.actor):
        store.conn.execute(
            "UPDATE topwork_assessments SET status = 'void',"
            " void_reason = ? WHERE id = ?",
            (reason, int(row["id"])),
        )
        _audit(
            store,
            args.actor,
            "assess.void",
            "topwork_assessments",
            int(row["id"]),
            code=row["code"],
            reason=reason,
        )
    fresh = store.one(
        "SELECT * FROM topwork_assessments WHERE id = ?", (int(row["id"]),)
    )
    return {
        "assessment": assessment_view(fresh, int(row["vines_target"]))  # type: ignore[arg-type]
    }


def list_assessments(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    sql = (
        "SELECT a.*, p.code AS project_code, p.vines_target"
        " FROM topwork_assessments a"
        " JOIN topwork_projects p ON p.id = a.project_id WHERE 1 = 1"
    )
    params: list[Any] = []
    if args.project:
        sql += " AND a.project_id = ?"
        params.append(int(get_project(store, args.project)["id"]))
    if not args.include_void:
        sql += " AND a.status = 'recorded'"
    rows = store.all(sql + " ORDER BY a.assessed_on DESC, a.id DESC", tuple(params))
    views = []
    for row in rows:
        view = assessment_view(row, int(row["vines_target"]))
        view["project_code"] = row["project_code"]
        views.append(view)
    return {"assessments": views}


def plan_operation(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    code = require_code(args.code)
    project = get_project(store, args.project)
    kind = require_choice(args.kind, "kind", OPERATION_KINDS)
    if project["status"] in ("producing", "abandoned"):
        raise TransitionError(f"project {project['code']} is {project['status']}")
    if kind in ("sucker_removal", "training", "re_graft", "guard_removal"):
        if project["status"] == "planned":
            raise TransitionError(
                f"project {project['code']} is not grafted yet;"
                f" {kind} comes after grafting"
            )
    planned_on = on_date(args)
    due_on = parse_date(args.due, "due") if args.due else None
    if due_on is not None and due_on < planned_on:
        raise ValidationError("due date must not be before the planned date")
    budget = _money(args.budget, "budget")
    with store.write(args.actor):
        try:
            cur = store.conn.execute(
                "INSERT INTO topwork_operations (code, project_id,"
                " kind, planned_on, due_on, budget_cents, contractor,"
                " notes, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    code,
                    int(project["id"]),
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
                exc, f"topwork operation {code} already exists"
            ) from exc
        _audit(
            store,
            args.actor,
            "operation.plan",
            "topwork_operations",
            int(cur.lastrowid or 0),
            code=code,
            project=project["code"],
            kind=kind,
        )
    return {"operation": operation_view(get_operation(store, code))}


def complete_operation(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    row = get_operation(store, args.code)
    if row["status"] != "planned":
        raise TransitionError(
            f"operation {row['code']} is {row['status']}, not planned"
        )
    project = get_project(store, str(row["project_code"]))
    done_on = on_date(args)
    if done_on < parse_date(str(row["planned_on"])):
        raise ValidationError("completion must not predate planning")
    actual = _money(args.actual_cost, "actual-cost")
    if actual is None:
        actual = row["budget_cents"]
    kind = str(row["kind"])
    vines_done = (
        None
        if args.vines_done is None
        else require_int(args.vines_done, "vines-done", minimum=0)
    )
    if kind == "grafting":
        if not vines_done:
            raise ValidationError("completing grafting needs --vines-done")
        already = int(project["vines_grafted"])
        if already + vines_done > int(project["vines_target"]):
            raise TransitionError(
                f"grafting {vines_done} more vines would pass the"
                f" target of {project['vines_target']}"
                f" ({already} already grafted)"
            )
    with store.write(args.actor):
        store.conn.execute(
            "UPDATE topwork_operations SET status = 'done',"
            " done_on = ?, actual_cost_cents = ?, vines_done = ?"
            " WHERE id = ?",
            (done_on.isoformat(), actual, vines_done, int(row["id"])),
        )
        if kind == "grafting":
            grafted_on = project["grafted_on"] or done_on.isoformat()
            store.conn.execute(
                "UPDATE topwork_projects SET status = 'grafted',"
                " grafted_on = ?, vines_grafted = vines_grafted + ?"
                " WHERE id = ? AND status IN ('planned', 'grafted')",
                (grafted_on, vines_done, int(project["id"])),
            )
        _audit(
            store,
            args.actor,
            "operation.done",
            "topwork_operations",
            int(row["id"]),
            code=row["code"],
            project=row["project_code"],
            kind=kind,
            vines_done=vines_done,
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
            "UPDATE topwork_operations SET status = 'cancelled',"
            " cancel_reason = ? WHERE id = ?",
            (reason, int(row["id"])),
        )
        _audit(
            store,
            args.actor,
            "operation.cancel",
            "topwork_operations",
            int(row["id"]),
            code=row["code"],
            reason=reason,
        )
    return {"operation": operation_view(get_operation(store, args.code))}


def list_operations(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    sql = (
        "SELECT o.*, p.code AS project_code FROM topwork_operations o"
        " JOIN topwork_projects p ON p.id = o.project_id WHERE 1 = 1"
    )
    params: list[Any] = []
    if args.project:
        sql += " AND o.project_id = ?"
        params.append(int(get_project(store, args.project)["id"]))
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
        "SELECT p.*, pl.block_id, pl.vine_count AS planting_vines,"
        " b.code AS block_code, fv.name AS from_variety,"
        " tv.name AS to_variety FROM topwork_projects p"
        " JOIN plantings pl ON pl.id = p.planting_id"
        " JOIN blocks b ON b.id = pl.block_id"
        " JOIN varieties fv ON fv.id = pl.variety_id"
        " JOIN varieties tv ON tv.id = p.to_variety_id"
        " WHERE p.status IN ('planned', 'grafted', 'retraining')"
        " ORDER BY p.code"
    )
    views = [project_view(store, row) for row in rows]
    by_status: dict[str, int] = {}
    vines_target = 0
    vines_grafted = 0
    projected = 0
    checked_total = 0
    takes_total = 0
    regraft: list[dict[str, Any]] = []
    unassessed: list[dict[str, Any]] = []
    for view in views:
        by_status[str(view["status"])] = by_status.get(str(view["status"]), 0) + 1
        vines_target += int(view["vines_target"])
        vines_grafted += int(view["vines_grafted"])
        latest = view["latest_assessment"]
        if latest is None:
            if view["status"] in ("grafted", "retraining"):
                unassessed.append(view)
            continue
        projected += int(latest["projected_established_vines"])
        checked_total += int(latest["vines_checked"])
        takes_total += int(latest["takes"])
        if float(latest["take_rate_pct"]) < REGRAFT_BELOW_PCT:
            regraft.append(view)
    overdue = [
        operation_view(row)
        for row in store.all(
            "SELECT o.*, p.code AS project_code"
            " FROM topwork_operations o"
            " JOIN topwork_projects p ON p.id = o.project_id"
            " WHERE o.status = 'planned' AND o.due_on IS NOT NULL"
            " AND o.due_on < ? ORDER BY o.due_on",
            (as_of.isoformat(),),
        )
    ]
    spend = store.scalar(
        "SELECT COALESCE(SUM(actual_cost_cents), 0)"
        " FROM topwork_operations WHERE status = 'done'"
    )
    return {
        "as_of": as_of.isoformat(),
        "live_projects": len(views),
        "projects_by_status": by_status,
        "vines_targeted": vines_target,
        "vines_grafted": vines_grafted,
        "projected_established_vines": projected,
        "weighted_take_rate_pct": (
            percent(takes_total, checked_total) if checked_total else None
        ),
        "regraft_needed": regraft,
        "unassessed_grafted": unassessed,
        "overdue_operations": overdue,
        "spend": format_money(int(spend or 0)),
    }


def register(sub: argparse._SubParsersAction[Any]) -> None:
    top = sub.add_parser(
        "topwork", help="field grafting and variety conversion"
    ).add_subparsers(dest="topwork_command", required=True)
    project = top.add_parser("project", help="conversion projects").add_subparsers(
        dest="project_command", required=True
    )
    p = project.add_parser("add", help="plan a variety conversion")
    p.add_argument("code")
    p.add_argument("--planting", required=True, help="planting id")
    p.add_argument("--to-variety", required=True)
    p.add_argument("--method", required=True, choices=METHODS)
    p.add_argument("--vines-target", required=True, type=int)
    p.add_argument("--mature-yield-kg-vine")
    p.add_argument("--budget", help="USD")
    p.add_argument("--notes")
    p.set_defaults(handler=add_project)
    p = project.add_parser("status", help="move a project's status")
    p.add_argument("code")
    p.add_argument("--status", required=True, choices=STATUSES)
    p.add_argument("--override-reason")
    p.add_argument("--on", help="effective YYYY-MM-DD")
    p.set_defaults(handler=set_status)
    p = project.add_parser("list", help="list conversion projects")
    p.add_argument("--block")
    p.add_argument("--status", choices=STATUSES)
    p.add_argument("--include-finished", action="store_true")
    p.set_defaults(handler=list_projects)
    p = project.add_parser("show", help="show one project")
    p.add_argument("code")
    p.set_defaults(handler=show_project)
    assess = top.add_parser("assess", help="graft take counts").add_subparsers(
        dest="assess_command", required=True
    )
    p = assess.add_parser("add", help="record a take assessment")
    p.add_argument("code")
    p.add_argument("--project", required=True)
    p.add_argument("--vines-checked", required=True, type=int)
    p.add_argument("--takes", required=True, type=int)
    p.add_argument("--weak", type=int, default=0)
    p.add_argument("--dead", type=int, default=0)
    p.add_argument("--assessor")
    p.add_argument("--on", help="assessed YYYY-MM-DD")
    p.add_argument("--notes")
    p.set_defaults(handler=add_assessment)
    p = assess.add_parser("void", help="void a mistaken assessment")
    p.add_argument("code")
    p.add_argument("--reason", required=True)
    p.set_defaults(handler=void_assessment)
    p = assess.add_parser("list", help="list assessments")
    p.add_argument("--project")
    p.add_argument("--include-void", action="store_true")
    p.set_defaults(handler=list_assessments)
    op = top.add_parser("op", help="project operations").add_subparsers(
        dest="op_command", required=True
    )
    p = op.add_parser("plan", help="plan an operation")
    p.add_argument("code")
    p.add_argument("--project", required=True)
    p.add_argument("--kind", required=True, choices=OPERATION_KINDS)
    p.add_argument("--budget", help="USD")
    p.add_argument("--due", help="due YYYY-MM-DD")
    p.add_argument("--contractor")
    p.add_argument("--on", help="planned YYYY-MM-DD")
    p.add_argument("--notes")
    p.set_defaults(handler=plan_operation)
    p = op.add_parser("done", help="complete a planned operation")
    p.add_argument("code")
    p.add_argument("--vines-done", type=int)
    p.add_argument("--actual-cost", help="USD; defaults to budget")
    p.add_argument("--on", help="completed YYYY-MM-DD")
    p.set_defaults(handler=complete_operation)
    p = op.add_parser("cancel", help="cancel a planned operation")
    p.add_argument("code")
    p.add_argument("--reason", required=True)
    p.set_defaults(handler=cancel_operation)
    p = op.add_parser("list", help="list operations")
    p.add_argument("--project")
    p.add_argument("--status", choices=("planned", "done", "cancelled"))
    p.set_defaults(handler=list_operations)
    p = top.add_parser("report", help="take rates, re-graft and spend")
    p.add_argument("--as-of")
    p.set_defaults(handler=report)
