"""Chemical register, safety incidents and corrective actions.

Two registers share one module because they share one question: is
the estate safe to work in today?

The chemical register tracks every hazardous product on site with
its hazard class, signal word, storage location and safety data
sheet (SDS) date. SDSs go stale -- a review interval turns the
issue date into a due date, and expired sheets are flagged until a
fresh one is recorded. Storage incompatibility is enforced at
registration: acids and alkalis, and oxidisers and flammables, may
not share a location unless an override reason is recorded, because
that pairing is exactly how store-room incidents start.

Incidents run reported -> investigating -> actions_open -> closed.
A spill must name the chemical spilled; lost-time days only make
sense on an injury. Serious and critical incidents cannot skip
investigation, and no incident closes without a root cause and
with corrective actions still open. Corrective actions carry an
owner and a due date derived from severity when none is given;
completing one needs evidence, and whoever completed it cannot
verify it -- the same separation the certification module applies
to audit findings. The report totals incidents by kind and
severity, lost-time days, days since the last lost-time injury,
overdue actions and stale SDSs.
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
    now_iso,
    optional_text,
    parse_date,
    require_choice,
    require_code,
    require_int,
    require_text,
)

HAZARD_CLASSES = (
    "acid",
    "alkali",
    "oxidiser",
    "flammable",
    "toxic",
    "corrosive",
    "environmental",
    "none",
)
SIGNAL_WORDS = ("danger", "warning", "none")
CHEMICAL_STATUSES = ("active", "archived")
# Hazard pairs that must not share a storage location.
INCOMPATIBLE: tuple[frozenset[str], ...] = (
    frozenset({"acid", "alkali"}),
    frozenset({"oxidiser", "flammable"}),
    frozenset({"acid", "oxidiser"}),
)
INCIDENT_KINDS = (
    "injury",
    "near_miss",
    "spill",
    "property_damage",
    "environmental",
)
SEVERITIES = ("minor", "moderate", "serious", "critical")
INCIDENT_STATUSES = ("reported", "investigating", "actions_open", "closed")
ACTION_STATUSES = ("open", "done", "verified")
# Corrective-action due dates derived from incident severity.
ACTION_DUE_DAYS = {"critical": 7, "serious": 14, "moderate": 30, "minor": 90}
DEFAULT_SDS_REVIEW_MONTHS = 60
SDS_WARN_DAYS = 90


def _add_months(day: date, months: int) -> date:
    """Add calendar months, clamping the day to the target month."""
    month = day.month - 1 + months
    year = day.year + month // 12
    month = month % 12 + 1
    if month == 12:
        next_month = date(year + 1, 1, 1)
    else:
        next_month = date(year, month + 1, 1)
    last_day = (next_month - timedelta(days=1)).day
    return date(year, month, min(day.day, last_day))


def sds_due(chemical: sqlite3.Row) -> date:
    return _add_months(
        parse_date(str(chemical["sds_on"])),
        int(chemical["sds_review_months"]),
    )


def get_chemical(store: Store, ref: str) -> sqlite3.Row:
    """Resolve a chemical by code (case-insensitive) or numeric id."""
    row = store.one(
        "SELECT * FROM chemicals WHERE code = ? COLLATE NOCASE OR id = ?",
        (ref, int(ref) if ref.isdigit() else -1),
    )
    if row is None:
        raise NotFoundError(f"no chemical {ref!r}")
    return row


def _incompatible_with(
    store: Store, hazard: str, location: str, exclude_id: int | None = None
) -> list[sqlite3.Row]:
    partners = {
        other
        for pair in INCOMPATIBLE
        if hazard in pair
        for other in pair
        if other != hazard
    }
    if not partners:
        return []
    rows = store.all(
        "SELECT * FROM chemicals WHERE status = 'active'"
        " AND location = ? COLLATE NOCASE ORDER BY code",
        (location,),
    )
    return [
        row
        for row in rows
        if row["hazard_class"] in partners and row["id"] != exclude_id
    ]


def chemical_view(
    store: Store, chemical: sqlite3.Row, *, as_of: date | None = None
) -> dict[str, Any]:
    view = row_dict(chemical) or {}
    as_of = as_of or date.today()
    due = sds_due(chemical)
    view["sds_due_on"] = due.isoformat()
    view["sds_days_left"] = (due - as_of).days
    view["sds_expired"] = due < as_of
    clashes = (
        _incompatible_with(
            store,
            str(chemical["hazard_class"]),
            str(chemical["location"]),
            exclude_id=int(chemical["id"]),
        )
        if chemical["status"] == "active"
        else []
    )
    view["incompatible_with"] = [str(row["code"]) for row in clashes]
    warnings: list[str] = []
    if chemical["status"] == "active":
        if view["sds_expired"]:
            warnings.append(
                f"safety data sheet expired on {due.isoformat()};"
                " obtain a current SDS"
            )
        elif view["sds_days_left"] <= SDS_WARN_DAYS:
            warnings.append(
                f"safety data sheet review due in"
                f" {view['sds_days_left']} days ({due.isoformat()})"
            )
        for row in clashes:
            warnings.append(
                f"stored with incompatible {row['hazard_class']}"
                f" {row['code']} in {chemical['location']}"
            )
    view["warnings"] = warnings
    return view


def _chemical_summary(view: dict[str, Any]) -> dict[str, Any]:
    return {
        "code": view["code"],
        "name": view["name"],
        "hazard_class": view["hazard_class"],
        "signal_word": view["signal_word"],
        "location": view["location"],
        "status": view["status"],
        "sds_due_on": view["sds_due_on"],
        "sds_expired": view["sds_expired"],
        "warnings": view["warnings"],
    }


def _audit(
    store: Store,
    actor: str,
    action: str,
    entity: str,
    row: sqlite3.Row,
    **details: Any,
) -> None:
    store.audit(
        actor,
        f"safety.{action}",
        entity,
        int(row["id"]),
        {"code": row["code"], **details},
    )


def add_chemical(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    code = require_code(args.code)
    name = require_text(args.name, "name", max_len=200)
    hazard = require_choice(args.hazard, "hazard", HAZARD_CLASSES)
    signal = require_choice(args.signal, "signal", SIGNAL_WORDS)
    location = require_text(args.location, "location", max_len=200)
    sds_on = parse_date(args.sds_on, "sds-on") if args.sds_on else date.today()
    review = require_int(
        args.sds_review_months, "sds-review-months", minimum=1, maximum=240
    )
    clashes = _incompatible_with(store, hazard, location)
    override = optional_text(args.override_reason, max_len=500)
    if clashes and not override:
        names = ", ".join(f"{row['code']} ({row['hazard_class']})" for row in clashes)
        raise TransitionError(
            f"{hazard} {code} cannot be stored in {location} with"
            f" incompatible {names}; choose another location or"
            " record an --override-reason"
        )
    with store.write(args.actor):
        try:
            store.conn.execute(
                "INSERT INTO chemicals (code, name, hazard_class,"
                " signal_word, location, sds_on, sds_review_months,"
                " override_reason, notes, created_at)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    code,
                    name,
                    hazard,
                    signal,
                    location,
                    sds_on.isoformat(),
                    review,
                    override,
                    optional_text(args.notes),
                    now_iso(),
                ),
            )
        except sqlite3.IntegrityError as exc:
            raise conflict_or_validation(
                exc, f"chemical {code!r} already exists"
            ) from exc
        _audit(
            store,
            args.actor,
            "chemical.add",
            "chemicals",
            get_chemical(store, code),
            hazard_class=hazard,
            location=location,
            override=bool(override),
        )
    return {"chemical": chemical_view(store, get_chemical(store, code))}


def list_chemicals(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    sql = "SELECT * FROM chemicals WHERE 1 = 1"
    params: list[Any] = []
    if args.status:
        sql += " AND status = ?"
        params.append(require_choice(args.status, "status", CHEMICAL_STATUSES))
    if args.hazard:
        sql += " AND hazard_class = ?"
        params.append(require_choice(args.hazard, "hazard", HAZARD_CLASSES))
    if args.location:
        sql += " AND location = ? COLLATE NOCASE"
        params.append(args.location)
    rows = store.all(sql + " ORDER BY location, code", tuple(params))
    views = [_chemical_summary(chemical_view(store, row)) for row in rows]
    return {"chemicals": views, "count": len(views)}


def show_chemical(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    as_of = parse_date(args.as_of, "as-of") if args.as_of else None
    return {
        "chemical": chemical_view(store, get_chemical(store, args.code), as_of=as_of)
    }


def renew_sds(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    chemical = get_chemical(store, args.code)
    if chemical["status"] != "active":
        raise TransitionError(f"chemical {chemical['code']} is archived")
    sds_on = parse_date(args.on, "on") if args.on else date.today()
    if sds_on < parse_date(str(chemical["sds_on"])):
        raise ValidationError(
            "new SDS date must not be before the current SDS date"
            f" {chemical['sds_on']}"
        )
    with store.write(args.actor):
        store.conn.execute(
            "UPDATE chemicals SET sds_on = ? WHERE id = ?",
            (sds_on.isoformat(), int(chemical["id"])),
        )
        _audit(
            store,
            args.actor,
            "chemical.sds",
            "chemicals",
            chemical,
            sds_on=sds_on.isoformat(),
        )
    return {"chemical": chemical_view(store, get_chemical(store, args.code))}


def archive_chemical(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    chemical = get_chemical(store, args.code)
    if chemical["status"] != "active":
        raise TransitionError(f"chemical {chemical['code']} is already archived")
    open_incidents = int(
        store.scalar(
            "SELECT COUNT(*) FROM safety_incidents"
            " WHERE chemical_id = ? AND status != 'closed'",
            (int(chemical["id"]),),
        )
        or 0
    )
    if open_incidents:
        raise TransitionError(
            f"chemical {chemical['code']} has {open_incidents} open"
            " incident(s); close them before archiving"
        )
    with store.write(args.actor):
        store.conn.execute(
            "UPDATE chemicals SET status = 'archived' WHERE id = ?",
            (int(chemical["id"]),),
        )
        _audit(store, args.actor, "chemical.archive", "chemicals", chemical)
    return {"chemical": chemical_view(store, get_chemical(store, args.code))}


def get_incident(store: Store, ref: str) -> sqlite3.Row:
    row = store.one(
        "SELECT i.*, c.code AS chemical_code, b.code AS block_code"
        " FROM safety_incidents i"
        " LEFT JOIN chemicals c ON c.id = i.chemical_id"
        " LEFT JOIN blocks b ON b.id = i.block_id"
        " WHERE i.code = ? COLLATE NOCASE OR i.id = ?",
        (ref, int(ref) if ref.isdigit() else -1),
    )
    if row is None:
        raise NotFoundError(f"no safety incident {ref!r}")
    return row


def _actions(store: Store, incident_id: int) -> list[sqlite3.Row]:
    return store.all(
        "SELECT * FROM corrective_actions WHERE incident_id = ? ORDER BY id",
        (incident_id,),
    )


def _action_view(row: sqlite3.Row, as_of: date) -> dict[str, Any]:
    view = row_dict(row) or {}
    due = parse_date(str(row["due_on"]))
    view["overdue"] = row["status"] == "open" and due < as_of
    view["days_overdue"] = (as_of - due).days if view["overdue"] else 0
    return view


def incident_view(
    store: Store, incident: sqlite3.Row, *, as_of: date | None = None
) -> dict[str, Any]:
    view = row_dict(incident) or {}
    as_of = as_of or date.today()
    actions = [_action_view(row, as_of) for row in _actions(store, int(incident["id"]))]
    view["actions"] = actions
    view["open_actions"] = sum(1 for a in actions if a["status"] == "open")
    view["overdue_actions"] = sum(1 for a in actions if a["overdue"])
    occurred = parse_date(str(incident["occurred_on"]))
    view["age_days"] = max(0, (as_of - occurred).days)
    view["lost_time"] = int(incident["lost_time_days"]) > 0
    warnings: list[str] = []
    if incident["status"] != "closed":
        if view["overdue_actions"]:
            warnings.append(f"{view['overdue_actions']} corrective action(s) overdue")
        if incident["severity"] in ("serious", "critical") and view["age_days"] > 30:
            warnings.append(
                f"{incident['severity']} incident open for" f" {view['age_days']} days"
            )
    view["warnings"] = warnings
    return view


def _incident_summary(view: dict[str, Any]) -> dict[str, Any]:
    return {
        "code": view["code"],
        "occurred_on": view["occurred_on"],
        "kind": view["kind"],
        "severity": view["severity"],
        "status": view["status"],
        "location": view["location"],
        "chemical": view["chemical_code"],
        "block": view["block_code"],
        "lost_time_days": view["lost_time_days"],
        "open_actions": view["open_actions"],
        "warnings": view["warnings"],
    }


def add_incident(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    code = require_code(args.code)
    kind = require_choice(args.kind, "kind", INCIDENT_KINDS)
    severity = require_choice(args.severity, "severity", SEVERITIES)
    occurred = parse_date(args.on, "on") if args.on else date.today()
    description = require_text(args.description, "description", max_len=1000)
    lost_days = require_int(args.lost_days, "lost-days", minimum=0, maximum=3650)
    if lost_days and kind != "injury":
        raise ValidationError("lost-days only applies to injury incidents")
    chemical = get_chemical(store, args.chemical) if args.chemical else None
    if kind == "spill" and chemical is None:
        raise ValidationError("a spill incident must name --chemical")
    block = get_block(store, args.block) if args.block else None
    with store.write(args.actor):
        try:
            store.conn.execute(
                "INSERT INTO safety_incidents (code, occurred_on, kind,"
                " severity, location, block_id, chemical_id, person,"
                " description, lost_time_days, notes, created_at)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    code,
                    occurred.isoformat(),
                    kind,
                    severity,
                    optional_text(args.location, max_len=200),
                    int(block["id"]) if block else None,
                    int(chemical["id"]) if chemical else None,
                    optional_text(args.person, max_len=200),
                    description,
                    lost_days,
                    optional_text(args.notes),
                    now_iso(),
                ),
            )
        except sqlite3.IntegrityError as exc:
            raise conflict_or_validation(
                exc, f"safety incident {code!r} already exists"
            ) from exc
        _audit(
            store,
            args.actor,
            "incident.add",
            "safety_incidents",
            get_incident(store, code),
            kind=kind,
            severity=severity,
        )
    return {"incident": incident_view(store, get_incident(store, code))}


def list_incidents(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    sql = (
        "SELECT i.*, c.code AS chemical_code, b.code AS block_code"
        " FROM safety_incidents i"
        " LEFT JOIN chemicals c ON c.id = i.chemical_id"
        " LEFT JOIN blocks b ON b.id = i.block_id WHERE 1 = 1"
    )
    params: list[Any] = []
    if args.status:
        sql += " AND i.status = ?"
        params.append(require_choice(args.status, "status", INCIDENT_STATUSES))
    if args.kind:
        sql += " AND i.kind = ?"
        params.append(require_choice(args.kind, "kind", INCIDENT_KINDS))
    if args.severity:
        sql += " AND i.severity = ?"
        params.append(require_choice(args.severity, "severity", SEVERITIES))
    rows = store.all(sql + " ORDER BY i.occurred_on DESC, i.id DESC", tuple(params))
    views = [_incident_summary(incident_view(store, row)) for row in rows]
    return {"incidents": views, "count": len(views)}


def show_incident(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    as_of = parse_date(args.as_of, "as-of") if args.as_of else None
    return {
        "incident": incident_view(store, get_incident(store, args.code), as_of=as_of)
    }


def investigate_incident(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    incident = get_incident(store, args.code)
    if incident["status"] != "reported":
        raise TransitionError(
            f"incident {incident['code']} is {incident['status']};"
            " only a reported incident starts investigation"
        )
    with store.write(args.actor):
        store.conn.execute(
            "UPDATE safety_incidents SET status = 'investigating'" " WHERE id = ?",
            (int(incident["id"]),),
        )
        _audit(store, args.actor, "incident.investigate", "safety_incidents", incident)
    return {"incident": incident_view(store, get_incident(store, args.code))}


def add_action(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    incident = get_incident(store, args.code)
    if incident["status"] == "closed":
        raise TransitionError(f"incident {incident['code']} is closed")
    description = require_text(args.description, "description", max_len=1000)
    owner = require_text(args.owner, "owner", max_len=200)
    if args.due:
        due = parse_date(args.due, "due")
    else:
        base = parse_date(args.on, "on") if args.on else date.today()
        due = base + timedelta(days=ACTION_DUE_DAYS[str(incident["severity"])])
    with store.write(args.actor):
        cursor = store.conn.execute(
            "INSERT INTO corrective_actions (incident_id, description,"
            " owner, due_on, created_at) VALUES (?, ?, ?, ?, ?)",
            (int(incident["id"]), description, owner, due.isoformat(), now_iso()),
        )
        action_id = int(cursor.lastrowid or 0)
        if incident["status"] in ("reported", "investigating"):
            store.conn.execute(
                "UPDATE safety_incidents SET status = 'actions_open'" " WHERE id = ?",
                (int(incident["id"]),),
            )
        _audit(
            store,
            args.actor,
            "incident.action",
            "safety_incidents",
            incident,
            action_id=action_id,
            owner=owner,
            due_on=due.isoformat(),
        )
    return {"incident": incident_view(store, get_incident(store, args.code))}


def _get_action(store: Store, incident: sqlite3.Row, action_id: int) -> sqlite3.Row:
    row = store.one(
        "SELECT * FROM corrective_actions WHERE id = ? AND incident_id = ?",
        (action_id, int(incident["id"])),
    )
    if row is None:
        raise NotFoundError(
            f"no corrective action {action_id} on incident" f" {incident['code']!r}"
        )
    return row


def complete_action(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    incident = get_incident(store, args.code)
    action = _get_action(store, incident, args.action)
    if action["status"] != "open":
        raise TransitionError(f"corrective action {action['id']} is {action['status']}")
    evidence = require_text(args.evidence, "evidence", max_len=1000)
    on = parse_date(args.on, "on") if args.on else date.today()
    with store.write(args.actor):
        store.conn.execute(
            "UPDATE corrective_actions SET status = 'done', done_on = ?,"
            " done_by = ?, evidence = ? WHERE id = ?",
            (on.isoformat(), args.actor, evidence, int(action["id"])),
        )
        _audit(
            store,
            args.actor,
            "incident.action-done",
            "safety_incidents",
            incident,
            action_id=int(action["id"]),
        )
    return {"incident": incident_view(store, get_incident(store, args.code))}


def verify_action(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    incident = get_incident(store, args.code)
    action = _get_action(store, incident, args.action)
    if action["status"] != "done":
        raise TransitionError(
            f"corrective action {action['id']} is {action['status']};"
            " only a done action can be verified"
        )
    if action["done_by"] == args.actor:
        raise TransitionError(
            "whoever completed a corrective action cannot verify it;"
            " verification must be independent"
        )
    on = parse_date(args.on, "on") if args.on else date.today()
    with store.write(args.actor):
        store.conn.execute(
            "UPDATE corrective_actions SET status = 'verified',"
            " verified_on = ?, verified_by = ? WHERE id = ?",
            (on.isoformat(), args.actor, int(action["id"])),
        )
        _audit(
            store,
            args.actor,
            "incident.action-verify",
            "safety_incidents",
            incident,
            action_id=int(action["id"]),
        )
    return {"incident": incident_view(store, get_incident(store, args.code))}


def close_incident(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    incident = get_incident(store, args.code)
    if incident["status"] == "closed":
        raise TransitionError(f"incident {incident['code']} is already closed")
    if (
        incident["severity"] in ("serious", "critical")
        and incident["status"] == "reported"
    ):
        raise TransitionError(
            f"{incident['severity']} incident {incident['code']} must be"
            " investigated before it can close"
        )
    root_cause = require_text(args.root_cause, "root-cause", max_len=1000)
    open_actions = int(
        store.scalar(
            "SELECT COUNT(*) FROM corrective_actions"
            " WHERE incident_id = ? AND status = 'open'",
            (int(incident["id"]),),
        )
        or 0
    )
    if open_actions:
        raise TransitionError(
            f"incident {incident['code']} still has {open_actions}"
            " open corrective action(s)"
        )
    on = parse_date(args.on, "on") if args.on else date.today()
    if on < parse_date(str(incident["occurred_on"])):
        raise ValidationError("close date must not be before the incident date")
    lost_days = (
        require_int(args.lost_days, "lost-days", minimum=0, maximum=3650)
        if args.lost_days is not None
        else int(incident["lost_time_days"])
    )
    if lost_days and incident["kind"] != "injury":
        raise ValidationError("lost-days only applies to injury incidents")
    with store.write(args.actor):
        store.conn.execute(
            "UPDATE safety_incidents SET status = 'closed',"
            " root_cause = ?, closed_on = ?, lost_time_days = ?"
            " WHERE id = ?",
            (root_cause, on.isoformat(), lost_days, int(incident["id"])),
        )
        _audit(
            store,
            args.actor,
            "incident.close",
            "safety_incidents",
            incident,
            root_cause=root_cause,
        )
    return {"incident": incident_view(store, get_incident(store, args.code))}


def safety_report(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    as_of = parse_date(args.as_of, "as-of") if args.as_of else date.today()
    chemicals = [
        chemical_view(store, row, as_of=as_of)
        for row in store.all("SELECT * FROM chemicals ORDER BY code")
    ]
    active_chemicals = [c for c in chemicals if c["status"] == "active"]
    incidents = [
        incident_view(store, row, as_of=as_of)
        for row in store.all(
            "SELECT i.*, c.code AS chemical_code, b.code AS block_code"
            " FROM safety_incidents i"
            " LEFT JOIN chemicals c ON c.id = i.chemical_id"
            " LEFT JOIN blocks b ON b.id = i.block_id"
            " ORDER BY i.occurred_on, i.id"
        )
    ]
    lost_time = [
        i for i in incidents if i["kind"] == "injury" and int(i["lost_time_days"]) > 0
    ]
    last_lost = max((str(i["occurred_on"]) for i in lost_time), default=None)
    overdue = [
        {
            "incident": incident["code"],
            "action": action["id"],
            "description": action["description"],
            "owner": action["owner"],
            "due_on": action["due_on"],
            "days_overdue": action["days_overdue"],
        }
        for incident in incidents
        for action in incident["actions"]
        if action["overdue"]
    ]
    return {
        "as_of": as_of.isoformat(),
        "chemicals": len(active_chemicals),
        "sds_expired": [c["code"] for c in active_chemicals if c["sds_expired"]],
        "sds_expiring_soon": [
            c["code"]
            for c in active_chemicals
            if not c["sds_expired"] and int(c["sds_days_left"]) <= SDS_WARN_DAYS
        ],
        "incompatible_pairs": sorted(
            {
                tuple(sorted((str(c["code"]), other)))
                for c in active_chemicals
                for other in c["incompatible_with"]
            }
        ),
        "incidents": len(incidents),
        "by_kind": {
            kind: sum(1 for i in incidents if i["kind"] == kind)
            for kind in INCIDENT_KINDS
        },
        "by_severity": {
            severity: sum(1 for i in incidents if i["severity"] == severity)
            for severity in SEVERITIES
        },
        "open_incidents": [
            _incident_summary(i) for i in incidents if i["status"] != "closed"
        ],
        "lost_time_incidents": len(lost_time),
        "lost_time_days": sum(int(i["lost_time_days"]) for i in lost_time),
        "last_lost_time_on": last_lost,
        "days_since_lost_time": (
            (as_of - parse_date(last_lost)).days if last_lost else None
        ),
        "overdue_actions": overdue,
        "warnings": [
            f"{c['code']}: {warning}"
            for c in active_chemicals
            for warning in c["warnings"]
        ]
        + [f"{i['code']}: {warning}" for i in incidents for warning in i["warnings"]],
    }


def register(sub: argparse._SubParsersAction[Any]) -> None:
    chemical = sub.add_parser(
        "chemical", help="hazardous chemical register and SDS dates"
    ).add_subparsers(dest="chemical_command", required=True)
    p = chemical.add_parser("add", help="register a chemical")
    p.add_argument("code")
    p.add_argument("--name", required=True)
    p.add_argument("--hazard", choices=HAZARD_CLASSES, default="none")
    p.add_argument("--signal", choices=SIGNAL_WORDS, default="warning")
    p.add_argument("--location", required=True)
    p.add_argument("--sds-on", help="SDS issue date (default today)")
    p.add_argument("--sds-review-months", type=int, default=DEFAULT_SDS_REVIEW_MONTHS)
    p.add_argument(
        "--override-reason", help="allow incompatible storage, with a reason"
    )
    p.add_argument("--notes")
    p.set_defaults(handler=add_chemical)
    p = chemical.add_parser("list", help="list chemicals")
    p.add_argument("--status", choices=CHEMICAL_STATUSES)
    p.add_argument("--hazard", choices=HAZARD_CLASSES)
    p.add_argument("--location")
    p.set_defaults(handler=list_chemicals)
    p = chemical.add_parser("show", help="show a chemical and SDS state")
    p.add_argument("code")
    p.add_argument("--as-of")
    p.set_defaults(handler=show_chemical)
    p = chemical.add_parser("sds", help="record a fresh safety data sheet")
    p.add_argument("code")
    p.add_argument("--on", help="new SDS date (default today)")
    p.set_defaults(handler=renew_sds)
    p = chemical.add_parser("archive", help="archive a chemical")
    p.add_argument("code")
    p.set_defaults(handler=archive_chemical)

    incident = sub.add_parser(
        "incident", help="safety incidents and corrective actions"
    ).add_subparsers(dest="incident_command", required=True)
    p = incident.add_parser("add", help="report a safety incident")
    p.add_argument("code")
    p.add_argument("--kind", choices=INCIDENT_KINDS, default="near_miss")
    p.add_argument("--severity", choices=SEVERITIES, default="minor")
    p.add_argument("--on", help="incident date (default today)")
    p.add_argument("--location")
    p.add_argument("--block")
    p.add_argument("--chemical")
    p.add_argument("--person")
    p.add_argument("--description", required=True)
    p.add_argument("--lost-days", type=int, default=0)
    p.add_argument("--notes")
    p.set_defaults(handler=add_incident)
    p = incident.add_parser("list", help="list safety incidents")
    p.add_argument("--status", choices=INCIDENT_STATUSES)
    p.add_argument("--kind", choices=INCIDENT_KINDS)
    p.add_argument("--severity", choices=SEVERITIES)
    p.set_defaults(handler=list_incidents)
    p = incident.add_parser("show", help="show an incident and its actions")
    p.add_argument("code")
    p.add_argument("--as-of")
    p.set_defaults(handler=show_incident)
    p = incident.add_parser("investigate", help="start investigating")
    p.add_argument("code")
    p.set_defaults(handler=investigate_incident)
    p = incident.add_parser("action", help="add a corrective action")
    p.add_argument("code")
    p.add_argument("--description", required=True)
    p.add_argument("--owner", required=True)
    p.add_argument("--due", help="due date (default by severity)")
    p.add_argument("--on", help="base date for the derived due date")
    p.set_defaults(handler=add_action)
    p = incident.add_parser("action-done", help="complete a corrective action")
    p.add_argument("code")
    p.add_argument("--action", type=int, required=True)
    p.add_argument("--evidence", required=True)
    p.add_argument("--on")
    p.set_defaults(handler=complete_action)
    p = incident.add_parser("action-verify", help="independently verify")
    p.add_argument("code")
    p.add_argument("--action", type=int, required=True)
    p.add_argument("--on")
    p.set_defaults(handler=verify_action)
    p = incident.add_parser("close", help="close with a root cause")
    p.add_argument("code")
    p.add_argument("--root-cause", required=True)
    p.add_argument("--lost-days", type=int)
    p.add_argument("--on")
    p.set_defaults(handler=close_incident)

    safety = sub.add_parser("safety", help="estate safety overview").add_subparsers(
        dest="safety_command", required=True
    )
    p = safety.add_parser("report", help="SDS, incidents and overdue actions")
    p.add_argument("--as-of")
    p.set_defaults(handler=safety_report)
