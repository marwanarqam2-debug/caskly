"""Staff register, qualifications, training records and competency.

Much of the work on a wine estate is gated by a current ticket:
spraying needs a chemical-handling certificate, the forklift needs
its licence, confined-space entry into a tank needs its permit, and
the cellar door needs responsible-service training. This module
keeps the people, the qualification types they can hold, and the
training records that evidence them, with rules that keep the
register honest:

* a qualification type carries its own validity period (or is a
  lifetime award) and a warning window before expiry;
* recording a fresh completion for the same person and type
  supersedes the previous current record, so exactly one record
  per person and type is ever live;
* expiry is derived from the completion date, never asserted;
* a record can be verified once, and never by the person it
  belongs to;
* revoking a record (a lapsed assessment, a withdrawn certificate)
  does not revive the record it superseded -- the person must
  retrain, because the older evidence was already replaced;
* people who have left keep their history but accept no new
  records, and the competency check answers plainly whether a
  named person may do gated work on a named date.
"""

from __future__ import annotations

import argparse
import sqlite3
from datetime import date, timedelta
from typing import Any

from caskly.errors import (
    NotFoundError,
    TransitionError,
    ValidationError,
    conflict_or_validation,
)
from caskly.store import Store
from caskly.values import (
    now_iso,
    optional_text,
    parse_date,
    percent,
    require_choice,
    require_code,
    require_int,
    require_text,
)

ROLES = ("vineyard", "cellar", "laboratory", "visitor", "administration", "manager")
EMPLOYMENT_KINDS = ("permanent", "seasonal", "casual", "contractor")
STAFF_STATUSES = ("active", "left")
CATEGORIES = (
    "spray_operator",
    "chemical_handling",
    "forklift",
    "tractor",
    "chainsaw",
    "confined_space",
    "working_at_height",
    "first_aid",
    "food_safety",
    "responsible_service",
    "electrical",
    "other",
)
RECORD_STATUSES = ("current", "superseded", "revoked")
DEFAULT_WARNING_DAYS = 60


def get_staff(store: Store, ref: str) -> sqlite3.Row:
    row = store.one("SELECT * FROM staff_members WHERE code = ? COLLATE NOCASE", (ref,))
    if row is None:
        raise NotFoundError(f"staff member {ref!r} not found")
    return row


def get_qualification(store: Store, ref: str) -> sqlite3.Row:
    row = store.one(
        "SELECT * FROM qualification_types WHERE code = ? COLLATE NOCASE",
        (ref,),
    )
    if row is None:
        raise NotFoundError(f"qualification {ref!r} not found")
    return row


def _get_record(store: Store, record_id: int) -> sqlite3.Row:
    row = store.one(
        "SELECT r.*, s.code AS staff_code, s.name AS staff_name,"
        " q.code AS qualification_code, q.name AS qualification_name,"
        " q.category AS category, q.warning_days AS warning_days"
        " FROM training_records r"
        " JOIN staff_members s ON s.id = r.staff_id"
        " JOIN qualification_types q ON q.id = r.qualification_id"
        " WHERE r.id = ?",
        (record_id,),
    )
    if row is None:
        raise NotFoundError(f"training record {record_id} not found")
    return row


def _record_state(row: sqlite3.Row, as_of: date) -> str:
    """Derived state of a record on a date, beyond its stored status."""
    if row["status"] != "current":
        return str(row["status"])
    if row["expires_on"] is None:
        return "current"
    expires = date.fromisoformat(row["expires_on"])
    if as_of > expires:
        return "expired"
    if (expires - as_of).days <= int(row["warning_days"]):
        return "expiring"
    return "current"


def _record_view(row: sqlite3.Row, as_of: date) -> dict[str, Any]:
    expires = row["expires_on"]
    days_left = None
    if expires is not None:
        days_left = (date.fromisoformat(expires) - as_of).days
    return {
        "id": int(row["id"]),
        "staff": row["staff_code"],
        "staff_name": row["staff_name"],
        "qualification": row["qualification_code"],
        "qualification_name": row["qualification_name"],
        "category": row["category"],
        "status": row["status"],
        "state": _record_state(row, as_of),
        "completed_on": row["completed_on"],
        "expires_on": expires,
        "days_left": days_left,
        "provider": row["provider"],
        "certificate_no": row["certificate_no"],
        "score_percent": (
            None if row["score_percent"] is None else int(row["score_percent"])
        ),
        "verified_by": row["verified_by"],
        "verified_on": row["verified_on"],
        "revoked_reason": row["revoked_reason"],
    }


def _current_record(
    store: Store, staff_id: int, qualification_id: int
) -> sqlite3.Row | None:
    return store.one(
        "SELECT r.*, s.code AS staff_code, s.name AS staff_name,"
        " q.code AS qualification_code, q.name AS qualification_name,"
        " q.category AS category, q.warning_days AS warning_days"
        " FROM training_records r"
        " JOIN staff_members s ON s.id = r.staff_id"
        " JOIN qualification_types q ON q.id = r.qualification_id"
        " WHERE r.staff_id = ? AND r.qualification_id = ?"
        " AND r.status = 'current'",
        (staff_id, qualification_id),
    )


def _staff_view(store: Store, row: sqlite3.Row, as_of: date) -> dict[str, Any]:
    records = store.all(
        "SELECT r.*, s.code AS staff_code, s.name AS staff_name,"
        " q.code AS qualification_code, q.name AS qualification_name,"
        " q.category AS category, q.warning_days AS warning_days"
        " FROM training_records r"
        " JOIN staff_members s ON s.id = r.staff_id"
        " JOIN qualification_types q ON q.id = r.qualification_id"
        " WHERE r.staff_id = ? AND r.status = 'current'"
        " ORDER BY q.code",
        (row["id"],),
    )
    views = [_record_view(record, as_of) for record in records]
    return {
        "code": row["code"],
        "name": row["name"],
        "role": row["role"],
        "employment": row["employment"],
        "status": row["status"],
        "started_on": row["started_on"],
        "left_on": row["left_on"],
        "qualifications": views,
        "current_qualifications": sum(
            1 for v in views if v["state"] in ("current", "expiring")
        ),
        "expired_qualifications": sum(1 for v in views if v["state"] == "expired"),
        "notes": row["notes"],
    }


def _qualification_view(store: Store, row: sqlite3.Row) -> dict[str, Any]:
    holders = int(
        store.scalar(
            "SELECT COUNT(*) FROM training_records"
            " WHERE qualification_id = ? AND status = 'current'",
            (row["id"],),
        )
    )
    return {
        "code": row["code"],
        "name": row["name"],
        "category": row["category"],
        "validity_days": int(row["validity_days"]),
        "lifetime": int(row["validity_days"]) == 0,
        "warning_days": int(row["warning_days"]),
        "required_for": row["required_for"],
        "current_holders": holders,
        "notes": row["notes"],
    }


def _audit(
    store: Store, actor: str, action: str, entity: str, row_id: int, **d: Any
) -> None:
    store.audit(actor, f"training.{action}", entity, row_id, d)


def _as_of(args: argparse.Namespace) -> date:
    return (
        parse_date(args.as_of, "as-of")
        if getattr(args, "as_of", None)
        else date.today()
    )


def staff_add(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    code = require_code(args.code)
    name = require_text(args.name, "name")
    role = require_choice(args.role, "role", ROLES)
    employment = require_choice(args.employment, "employment", EMPLOYMENT_KINDS)
    started = parse_date(args.started, "started") if args.started else date.today()
    with store.write(args.actor):
        clash = store.one(
            "SELECT code FROM staff_members WHERE name = ? COLLATE NOCASE"
            " AND status = 'active'",
            (name,),
        )
        if clash is not None:
            raise ValidationError(
                f"active staff member {clash['code']} already has the"
                f" name {name!r}; check for a duplicate register entry"
            )
        try:
            store.conn.execute(
                "INSERT INTO staff_members (code, name, role, employment,"
                " started_on, notes, created_at)"
                " VALUES (?, ?, ?, ?, ?, ?, ?)",
                (
                    code,
                    name,
                    role,
                    employment,
                    started.isoformat(),
                    optional_text(args.notes),
                    now_iso(),
                ),
            )
        except sqlite3.IntegrityError as exc:
            raise conflict_or_validation(
                exc, f"staff member {code!r} already exists"
            ) from exc
        member = get_staff(store, code)
        _audit(
            store,
            args.actor,
            "staff_add",
            "staff_members",
            int(member["id"]),
            code=code,
            role=role,
        )
    return {"staff": _staff_view(store, get_staff(store, code), date.today())}


def staff_leave(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    on = parse_date(args.on, "on") if args.on else date.today()
    with store.write(args.actor):
        member = get_staff(store, args.code)
        if member["status"] == "left":
            raise TransitionError(f"staff member {member['code']} has already left")
        if on < date.fromisoformat(member["started_on"]):
            raise ValidationError(
                "leaving date is before the start date" f" {member['started_on']}"
            )
        store.conn.execute(
            "UPDATE staff_members SET status = 'left', left_on = ? WHERE id = ?",
            (on.isoformat(), member["id"]),
        )
        _audit(
            store,
            args.actor,
            "staff_leave",
            "staff_members",
            int(member["id"]),
            code=member["code"],
            left_on=on.isoformat(),
        )
    return {"staff": _staff_view(store, get_staff(store, args.code), on)}


def staff_show(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    return {"staff": _staff_view(store, get_staff(store, args.code), _as_of(args))}


def staff_list(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    as_of = _as_of(args)
    sql = "SELECT * FROM staff_members WHERE 1 = 1"
    params: list[Any] = []
    if args.role:
        sql += " AND role = ?"
        params.append(require_choice(args.role, "role", ROLES))
    if args.status:
        sql += " AND status = ?"
        params.append(require_choice(args.status, "status", STAFF_STATUSES))
    if args.employment:
        sql += " AND employment = ?"
        params.append(require_choice(args.employment, "employment", EMPLOYMENT_KINDS))
    rows = store.all(sql + " ORDER BY code", tuple(params))
    views = [_staff_view(store, row, as_of) for row in rows]
    return {"staff": views, "count": len(views)}


def qualification_add(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    code = require_code(args.code)
    name = require_text(args.name, "name")
    category = require_choice(args.category, "category", CATEGORIES)
    validity = require_int(
        args.validity_days, "validity-days", minimum=0, maximum=36500
    )
    warning = require_int(args.warning_days, "warning-days", minimum=0, maximum=730)
    if validity and warning >= validity:
        raise ValidationError(
            "warning-days must be shorter than validity-days, otherwise"
            " the qualification is expiring from the day it is issued"
        )
    required_for = ""
    if args.required_for:
        required_for = require_choice(args.required_for, "required-for", ROLES)
    with store.write(args.actor):
        try:
            store.conn.execute(
                "INSERT INTO qualification_types (code, name, category,"
                " validity_days, warning_days, required_for, notes,"
                " created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    code,
                    name,
                    category,
                    validity,
                    warning,
                    required_for,
                    optional_text(args.notes),
                    now_iso(),
                ),
            )
        except sqlite3.IntegrityError as exc:
            raise conflict_or_validation(
                exc, f"qualification {code!r} already exists"
            ) from exc
        qual = get_qualification(store, code)
        _audit(
            store,
            args.actor,
            "qualification_add",
            "qualification_types",
            int(qual["id"]),
            code=code,
            category=category,
        )
    return {"qualification": _qualification_view(store, get_qualification(store, code))}


def qualification_list(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    sql = "SELECT * FROM qualification_types WHERE 1 = 1"
    params: list[Any] = []
    if args.category:
        sql += " AND category = ?"
        params.append(require_choice(args.category, "category", CATEGORIES))
    if args.required_for:
        sql += " AND required_for = ?"
        params.append(require_choice(args.required_for, "required-for", ROLES))
    rows = store.all(sql + " ORDER BY code", tuple(params))
    views = [_qualification_view(store, row) for row in rows]
    return {"qualifications": views, "count": len(views)}


def record_add(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    completed = (
        parse_date(args.completed, "completed") if args.completed else date.today()
    )
    provider = require_text(args.provider, "provider")
    certificate = optional_text(args.certificate_no, max_len=100)
    score = None
    if args.score_percent is not None:
        score = require_int(args.score_percent, "score-percent", minimum=0, maximum=100)
    with store.write(args.actor):
        member = get_staff(store, args.staff)
        qual = get_qualification(store, args.qualification)
        if member["status"] == "left":
            raise TransitionError(
                f"staff member {member['code']} left on {member['left_on']};"
                " no new training can be recorded for them"
            )
        if completed < date.fromisoformat(member["started_on"]):
            raise ValidationError(
                "completion date is before the staff member started on"
                f" {member['started_on']}"
            )
        if certificate:
            clash = store.one(
                "SELECT id FROM training_records"
                " WHERE certificate_no = ? COLLATE NOCASE",
                (certificate,),
            )
            if clash is not None:
                raise ValidationError(
                    f"certificate {certificate!r} is already recorded"
                    f" on training record {clash['id']}"
                )
        previous = _current_record(store, int(member["id"]), int(qual["id"]))
        if previous is not None and completed < date.fromisoformat(
            previous["completed_on"]
        ):
            raise ValidationError(
                "completion date is before the current record's"
                f" {previous['completed_on']}; a renewal cannot predate"
                " the record it replaces"
            )
        validity = int(qual["validity_days"])
        expires = None if validity == 0 else completed + timedelta(days=validity)
        if previous is not None:
            store.conn.execute(
                "UPDATE training_records SET status = 'superseded'" " WHERE id = ?",
                (previous["id"],),
            )
        cursor = store.conn.execute(
            "INSERT INTO training_records (staff_id, qualification_id,"
            " completed_on, expires_on, provider, certificate_no,"
            " score_percent, actor, created_at)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                member["id"],
                qual["id"],
                completed.isoformat(),
                None if expires is None else expires.isoformat(),
                provider,
                certificate,
                score,
                args.actor,
                now_iso(),
            ),
        )
        record_id = int(cursor.lastrowid or 0)
        _audit(
            store,
            args.actor,
            "record_add",
            "training_records",
            record_id,
            staff=member["code"],
            qualification=qual["code"],
            superseded=None if previous is None else int(previous["id"]),
        )
    return {"record": _record_view(_get_record(store, record_id), completed)}


def record_verify(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    verified_by = require_text(args.verified_by, "verified-by", max_len=100)
    on = parse_date(args.on, "on") if args.on else date.today()
    with store.write(args.actor):
        record = _get_record(store, args.record_id)
        if record["status"] == "revoked":
            raise TransitionError("a revoked record cannot be verified")
        if record["verified_by"]:
            raise TransitionError(
                f"record {args.record_id} was already verified by"
                f" {record['verified_by']} on {record['verified_on']}"
            )
        if verified_by.casefold() in (
            str(record["staff_code"]).casefold(),
            str(record["staff_name"]).casefold(),
        ):
            raise ValidationError(
                "a training record cannot be verified by the person it" " belongs to"
            )
        if on < date.fromisoformat(record["completed_on"]):
            raise ValidationError(
                "verification date is before the completion date"
                f" {record['completed_on']}"
            )
        store.conn.execute(
            "UPDATE training_records SET verified_by = ?, verified_on = ?"
            " WHERE id = ?",
            (verified_by, on.isoformat(), args.record_id),
        )
        _audit(
            store,
            args.actor,
            "record_verify",
            "training_records",
            args.record_id,
            verified_by=verified_by,
        )
    return {"record": _record_view(_get_record(store, args.record_id), on)}


def record_revoke(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    reason = require_text(args.reason, "reason")
    with store.write(args.actor):
        record = _get_record(store, args.record_id)
        if record["status"] != "current":
            raise TransitionError(
                f"only a current record can be revoked; record"
                f" {args.record_id} is {record['status']}"
            )
        store.conn.execute(
            "UPDATE training_records SET status = 'revoked',"
            " revoked_reason = ? WHERE id = ?",
            (reason, args.record_id),
        )
        _audit(
            store,
            args.actor,
            "record_revoke",
            "training_records",
            args.record_id,
            staff=record["staff_code"],
            qualification=record["qualification_code"],
        )
    return {"record": _record_view(_get_record(store, args.record_id), date.today())}


def record_list(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    as_of = _as_of(args)
    sql = (
        "SELECT r.*, s.code AS staff_code, s.name AS staff_name,"
        " q.code AS qualification_code, q.name AS qualification_name,"
        " q.category AS category, q.warning_days AS warning_days"
        " FROM training_records r"
        " JOIN staff_members s ON s.id = r.staff_id"
        " JOIN qualification_types q ON q.id = r.qualification_id"
        " WHERE 1 = 1"
    )
    params: list[Any] = []
    if args.staff:
        sql += " AND r.staff_id = ?"
        params.append(get_staff(store, args.staff)["id"])
    if args.qualification:
        sql += " AND r.qualification_id = ?"
        params.append(get_qualification(store, args.qualification)["id"])
    if args.status:
        sql += " AND r.status = ?"
        params.append(require_choice(args.status, "status", RECORD_STATUSES))
    rows = store.all(sql + " ORDER BY r.completed_on, r.id", tuple(params))
    views = [_record_view(row, as_of) for row in rows]
    if args.state:
        views = [v for v in views if v["state"] == args.state]
    return {"records": views, "count": len(views)}


def competency_check(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    """Answer whether a person may do gated work on a date.

    This is a read, so it answers with data rather than an error:
    ``qualified`` is the verdict and ``reason`` says why not, which
    is what a roster planner needs for a whole crew at once.
    """
    as_of = _as_of(args)
    member = get_staff(store, args.staff)
    qual = get_qualification(store, args.qualification)
    record = _current_record(store, int(member["id"]), int(qual["id"]))
    qualified = False
    if member["status"] == "left":
        reason = f"{member['code']} left on {member['left_on']}"
    elif record is None:
        reason = f"{member['code']} holds no current {qual['code']} record"
    else:
        state = _record_state(record, as_of)
        if state == "expired":
            reason = f"{qual['code']} expired on {record['expires_on']}"
        elif as_of < date.fromisoformat(record["completed_on"]):
            reason = (
                f"{qual['code']} was not completed until" f" {record['completed_on']}"
            )
        else:
            qualified = True
            reason = (
                "lifetime qualification"
                if record["expires_on"] is None
                else f"current until {record['expires_on']}"
            )
            if state == "expiring":
                reason += " (inside the renewal warning window)"
    return {
        "staff": member["code"],
        "qualification": qual["code"],
        "as_of": as_of.isoformat(),
        "qualified": qualified,
        "reason": reason,
        "record": None if record is None else _record_view(record, as_of),
    }


def expiring_list(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    as_of = _as_of(args)
    within = require_int(args.within_days, "within-days", minimum=0, maximum=3650)
    horizon = as_of + timedelta(days=within)
    rows = store.all(
        "SELECT r.*, s.code AS staff_code, s.name AS staff_name,"
        " q.code AS qualification_code, q.name AS qualification_name,"
        " q.category AS category, q.warning_days AS warning_days"
        " FROM training_records r"
        " JOIN staff_members s ON s.id = r.staff_id"
        " JOIN qualification_types q ON q.id = r.qualification_id"
        " WHERE r.status = 'current' AND s.status = 'active'"
        " AND r.expires_on IS NOT NULL AND r.expires_on <= ?"
        " ORDER BY r.expires_on, s.code",
        (horizon.isoformat(),),
    )
    views = [_record_view(row, as_of) for row in rows]
    return {
        "as_of": as_of.isoformat(),
        "within_days": within,
        "records": views,
        "count": len(views),
        "already_expired": sum(1 for v in views if v["state"] == "expired"),
    }


def training_report(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    as_of = _as_of(args)
    staff = store.all("SELECT * FROM staff_members ORDER BY code")
    active = [row for row in staff if row["status"] == "active"]
    views = [_staff_view(store, row, as_of) for row in active]
    current_records = [record for view in views for record in view["qualifications"]]
    by_category: dict[str, dict[str, int]] = {}
    for record in current_records:
        bucket = by_category.setdefault(
            str(record["category"]),
            {"holders": 0, "current": 0, "expiring": 0, "expired": 0},
        )
        bucket["holders"] += 1
        state = str(record["state"])
        if state in bucket:
            bucket[state] += 1
    # Role requirements: a qualification marked required_for a role
    # should be held, current, by every active person in that role.
    gaps: list[dict[str, Any]] = []
    required = store.all(
        "SELECT * FROM qualification_types WHERE required_for != ''" " ORDER BY code"
    )
    for qual in required:
        for member in active:
            if member["role"] != qual["required_for"]:
                continue
            record = _current_record(store, int(member["id"]), int(qual["id"]))
            if record is None:
                gaps.append(
                    {
                        "staff": member["code"],
                        "qualification": qual["code"],
                        "problem": "not held",
                    }
                )
            elif _record_state(record, as_of) == "expired":
                gaps.append(
                    {
                        "staff": member["code"],
                        "qualification": qual["code"],
                        "problem": f"expired {record['expires_on']}",
                    }
                )
    unverified = int(
        store.scalar(
            "SELECT COUNT(*) FROM training_records"
            " WHERE status = 'current' AND verified_by = ''"
        )
    )
    total_current = len(current_records)
    in_date = sum(1 for r in current_records if r["state"] in ("current", "expiring"))
    return {
        "as_of": as_of.isoformat(),
        "staff": len(staff),
        "active_staff": len(active),
        "qualifications": int(store.scalar("SELECT COUNT(*) FROM qualification_types")),
        "current_records": total_current,
        "in_date": in_date,
        "expired": total_current - in_date,
        "expiring": sum(1 for r in current_records if r["state"] == "expiring"),
        "compliance_percent": percent(in_date, total_current),
        "unverified_records": unverified,
        "by_category": by_category,
        "requirement_gaps": gaps,
        "gap_count": len(gaps),
    }


def register(sub: argparse._SubParsersAction[Any]) -> None:
    train = sub.add_parser(
        "training", help="staff qualifications and competency"
    ).add_subparsers(dest="training_command", required=True)

    p = train.add_parser("staff-add", help="register a staff member")
    p.add_argument("code")
    p.add_argument("--name", required=True)
    p.add_argument("--role", required=True, choices=ROLES)
    p.add_argument("--employment", default="permanent", choices=EMPLOYMENT_KINDS)
    p.add_argument("--started")
    p.add_argument("--notes")
    p.set_defaults(handler=staff_add)

    p = train.add_parser("staff-leave", help="mark a staff member as left")
    p.add_argument("code")
    p.add_argument("--on")
    p.set_defaults(handler=staff_leave)

    p = train.add_parser("staff-show", help="show a staff member")
    p.add_argument("code")
    p.add_argument("--as-of")
    p.set_defaults(handler=staff_show)

    p = train.add_parser("staff", help="list staff members")
    p.add_argument("--role")
    p.add_argument("--status")
    p.add_argument("--employment")
    p.add_argument("--as-of")
    p.set_defaults(handler=staff_list)

    p = train.add_parser("qualification-add", help="define a qualification type")
    p.add_argument("code")
    p.add_argument("--name", required=True)
    p.add_argument("--category", required=True, choices=CATEGORIES)
    p.add_argument("--validity-days", type=int, required=True)
    p.add_argument("--warning-days", type=int, default=DEFAULT_WARNING_DAYS)
    p.add_argument("--required-for")
    p.add_argument("--notes")
    p.set_defaults(handler=qualification_add)

    p = train.add_parser("qualifications", help="list qualification types")
    p.add_argument("--category")
    p.add_argument("--required-for")
    p.set_defaults(handler=qualification_list)

    p = train.add_parser("record-add", help="record a training completion")
    p.add_argument("staff")
    p.add_argument("qualification")
    p.add_argument("--provider", required=True)
    p.add_argument("--completed")
    p.add_argument("--certificate-no")
    p.add_argument("--score-percent", type=int)
    p.set_defaults(handler=record_add)

    p = train.add_parser("record-verify", help="verify a training record")
    p.add_argument("record_id", type=int)
    p.add_argument("--verified-by", required=True)
    p.add_argument("--on")
    p.set_defaults(handler=record_verify)

    p = train.add_parser("record-revoke", help="revoke a current record")
    p.add_argument("record_id", type=int)
    p.add_argument("--reason", required=True)
    p.set_defaults(handler=record_revoke)

    p = train.add_parser("records", help="list training records")
    p.add_argument("--staff")
    p.add_argument("--qualification")
    p.add_argument("--status")
    p.add_argument("--state")
    p.add_argument("--as-of")
    p.set_defaults(handler=record_list)

    p = train.add_parser("check", help="may this person do gated work?")
    p.add_argument("staff")
    p.add_argument("qualification")
    p.add_argument("--as-of")
    p.set_defaults(handler=competency_check)

    p = train.add_parser("expiring", help="records expiring within a window")
    p.add_argument("--within-days", type=int, default=90)
    p.add_argument("--as-of")
    p.set_defaults(handler=expiring_list)

    p = train.add_parser("report", help="competency compliance totals")
    p.add_argument("--as-of")
    p.set_defaults(handler=training_report)
