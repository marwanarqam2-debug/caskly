"""Certification schemes, audits and corrective actions.

An estate sells on claims -- organic, biodynamic, sustainable,
appellation, food safety -- and every claim is audited. A
certification records the scheme, the certifier, its scope (the
whole estate or one block), the certificate number and its validity
window. Audits against it are scheduled, started and completed;
findings raised during an audit carry a severity, the clause they
breach, an owner and a due date derived from the severity (critical
a week, major a month, minor a quarter), and move through
open -> in progress -> resolved -> verified, where verification must
come from someone other than whoever resolved it and resolution
needs evidence, not just a claim.

The rules that matter are enforced, not documented: an audit cannot
be completed as a pass while critical findings stand, a certificate
cannot be issued off a failed or stale audit or with critical or
major findings still open, and a suspended certificate cannot be
reinstated until its critical findings are verified closed. The
report shows days to expiry, overdue corrective actions, open
findings by severity and when the next surveillance audit falls due.
"""

from __future__ import annotations

import argparse
import sqlite3
from datetime import date, timedelta
from typing import Any

from caskly.common import get_block
from caskly.errors import (
    ConflictError,
    NotFoundError,
    TransitionError,
    ValidationError,
)
from caskly.store import Store, row_dict
from caskly.values import (
    now_iso,
    optional_text,
    parse_date,
    require_code,
    require_text,
)

SCHEMES = (
    "organic",
    "biodynamic",
    "sustainable",
    "appellation",
    "food_safety",
    "other",
)
CERT_STATUSES = (
    "applied",
    "auditing",
    "certified",
    "suspended",
    "lapsed",
    "withdrawn",
)
AUDIT_KINDS = ("initial", "surveillance", "recertification", "unannounced")
AUDIT_STATUSES = ("scheduled", "in_progress", "completed", "cancelled")
OUTCOMES = ("pass", "pass_with_findings", "fail")
SEVERITIES = ("critical", "major", "minor", "observation")
FINDING_STATUSES = ("open", "in_progress", "resolved", "verified")
DUE_DAYS = {"critical": 7, "major": 30, "minor": 90, "observation": 180}
AUDIT_FRESH_DAYS = 180
SURVEILLANCE_DAYS = 365
EXPIRY_WARNING_DAYS = 90


def _get_cert(store: Store, ref: str) -> sqlite3.Row:
    row = store.one(
        "SELECT c.*, b.code AS block_code FROM certifications c"
        " LEFT JOIN blocks b ON b.id = c.block_id"
        " WHERE c.code = ? COLLATE NOCASE OR c.id = ?",
        (ref, int(ref) if ref.isdigit() else -1),
    )
    if row is None:
        raise NotFoundError(f"no certification {ref!r}")
    return row


def _get_audit(store: Store, audit_id: int) -> sqlite3.Row:
    row = store.one(
        "SELECT a.*, c.code AS cert_code, c.scheme FROM cert_audits a"
        " JOIN certifications c ON c.id = a.certification_id WHERE a.id = ?",
        (audit_id,),
    )
    if row is None:
        raise NotFoundError(f"no audit {audit_id}")
    return row


def _get_finding(store: Store, finding_id: int) -> sqlite3.Row:
    row = store.one(
        "SELECT f.*, c.code AS cert_code FROM audit_findings f"
        " JOIN cert_audits a ON a.id = f.audit_id"
        " JOIN certifications c ON c.id = a.certification_id WHERE f.id = ?",
        (finding_id,),
    )
    if row is None:
        raise NotFoundError(f"no finding {finding_id}")
    return row


def _findings(store: Store, audit_id: int) -> list[sqlite3.Row]:
    return store.all(
        "SELECT * FROM audit_findings WHERE audit_id = ?"
        " ORDER BY CASE severity WHEN 'critical' THEN 0 WHEN 'major' THEN 1"
        " WHEN 'minor' THEN 2 ELSE 3 END, id",
        (audit_id,),
    )


def _open_findings(
    store: Store, cert_id: int, severities: tuple[str, ...] | None = None
) -> list[sqlite3.Row]:
    sql = (
        "SELECT f.* FROM audit_findings f"
        " JOIN cert_audits a ON a.id = f.audit_id"
        " WHERE a.certification_id = ? AND f.status != 'verified'"
    )
    params: list[Any] = [cert_id]
    if severities:
        marks = ", ".join("?" for _ in severities)
        sql += f" AND f.severity IN ({marks})"
        params.extend(severities)
    return store.all(sql + " ORDER BY f.due_on, f.id", tuple(params))


def _finding_view(row: sqlite3.Row, as_of: date) -> dict[str, Any]:
    view = row_dict(row) or {}
    due = parse_date(str(row["due_on"])) if row["due_on"] else None
    view["overdue"] = bool(
        due and row["status"] not in ("resolved", "verified") and due < as_of
    )
    view["days_overdue"] = (as_of - due).days if view["overdue"] and due else 0
    return view


def _audit_view(store: Store, audit: sqlite3.Row, as_of: date) -> dict[str, Any]:
    view = row_dict(audit) or {}
    findings = [_finding_view(f, as_of) for f in _findings(store, int(audit["id"]))]
    view["findings"] = findings
    view["finding_counts"] = {
        severity: sum(1 for f in findings if f["severity"] == severity)
        for severity in SEVERITIES
    }
    view["open_count"] = sum(1 for f in findings if f["status"] != "verified")
    return view


def _cert_view(store: Store, cert: sqlite3.Row, as_of: date) -> dict[str, Any]:
    view = row_dict(cert) or {}
    expires = parse_date(str(cert["expires_on"])) if cert["expires_on"] else None
    view["days_to_expiry"] = (expires - as_of).days if expires else None
    view["expired"] = bool(
        expires and expires < as_of and cert["status"] == "certified"
    )
    open_findings = _open_findings(store, int(cert["id"]))
    view["open_findings"] = len(open_findings)
    view["open_by_severity"] = {
        severity: sum(1 for f in open_findings if f["severity"] == severity)
        for severity in SEVERITIES
    }
    view["overdue_findings"] = sum(
        1
        for f in open_findings
        if f["due_on"]
        and f["status"] not in ("resolved", "verified")
        and parse_date(str(f["due_on"])) < as_of
    )
    audits = store.all(
        "SELECT * FROM cert_audits WHERE certification_id = ?"
        " ORDER BY scheduled_on DESC, id DESC",
        (cert["id"],),
    )
    view["audits"] = [_audit_view(store, a, as_of) for a in audits]
    last_completed = next(
        (a for a in audits if a["status"] == "completed" and a["completed_on"]),
        None,
    )
    view["next_surveillance_due"] = (
        (
            parse_date(str(last_completed["completed_on"]))
            + timedelta(days=SURVEILLANCE_DAYS)
        ).isoformat()
        if last_completed is not None and cert["status"] == "certified"
        else None
    )
    warnings: list[str] = []
    if view["expired"]:
        warnings.append("certificate has expired but is still marked certified")
    elif (
        expires
        and cert["status"] == "certified"
        and (expires - as_of).days <= EXPIRY_WARNING_DAYS
    ):
        warnings.append(f"certificate expires in {(expires - as_of).days} days")
    if view["overdue_findings"]:
        warnings.append(f"{view['overdue_findings']} corrective action(s) overdue")
    view["warnings"] = warnings
    return view


def add_cert(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    code = require_code(args.code)
    if args.scheme not in SCHEMES:
        raise ValidationError(f"scheme must be one of {SCHEMES}")
    certifier = require_text(args.certifier, "certifier", max_len=200)
    block = get_block(store, args.block) if args.block else None
    with store.write(args.actor):
        if (
            store.one(
                "SELECT id FROM certifications WHERE code = ? COLLATE NOCASE", (code,)
            )
            is not None
        ):
            raise ConflictError(f"certification {code!r} already exists")
        cur = store.conn.execute(
            "INSERT INTO certifications (code, scheme, certifier, block_id,"
            " notes, created_at) VALUES (?, ?, ?, ?, ?, ?)",
            (
                code,
                args.scheme,
                certifier,
                int(block["id"]) if block is not None else None,
                optional_text(args.notes),
                now_iso(),
            ),
        )
        cert_id = int(cur.lastrowid or 0)
        store.audit(args.actor, "cert.add", "certifications", cert_id, {"code": code})
    return {"certification": _cert_view(store, _get_cert(store, code), date.today())}


def add_audit(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    cert = _get_cert(store, args.cert)
    if cert["status"] in ("withdrawn", "lapsed"):
        raise TransitionError(
            f"certification {cert['code']} is {cert['status']}; no new audits"
        )
    if args.kind not in AUDIT_KINDS:
        raise ValidationError(f"kind must be one of {AUDIT_KINDS}")
    scheduled = parse_date(args.on, "on")
    auditor = require_text(args.auditor, "auditor", max_len=100)
    with store.write(args.actor):
        clash = store.one(
            "SELECT id FROM cert_audits WHERE certification_id = ?"
            " AND status IN ('scheduled', 'in_progress')",
            (cert["id"],),
        )
        if clash is not None:
            raise ConflictError(
                f"certification {cert['code']} already has live audit"
                f" {clash['id']}; finish or cancel it first"
            )
        cur = store.conn.execute(
            "INSERT INTO cert_audits (certification_id, kind, scheduled_on,"
            " auditor, notes, created_at) VALUES (?, ?, ?, ?, ?, ?)",
            (
                cert["id"],
                args.kind,
                scheduled.isoformat(),
                auditor,
                optional_text(args.notes),
                now_iso(),
            ),
        )
        audit_id = int(cur.lastrowid or 0)
        if cert["status"] == "applied":
            store.conn.execute(
                "UPDATE certifications SET status = 'auditing' WHERE id = ?",
                (cert["id"],),
            )
        store.audit(
            args.actor,
            "cert.audit.add",
            "cert_audits",
            audit_id,
            {"cert": cert["code"], "kind": args.kind},
        )
    return {"audit": _audit_view(store, _get_audit(store, audit_id), date.today())}


def _audit_transition(
    store: Store, args: argparse.Namespace, target: str
) -> dict[str, Any]:
    audit = _get_audit(store, args.audit_id)
    allowed = {
        "in_progress": ("scheduled",),
        "cancelled": ("scheduled",),
        "completed": ("in_progress",),
    }[target]
    if audit["status"] not in allowed:
        raise TransitionError(
            f"audit {audit['id']} is {audit['status']}; it cannot become {target}"
        )
    completed_on = None
    outcome = None
    if target == "completed":
        completed_on = parse_date(args.on, "on") if args.on else date.today()
        if completed_on < parse_date(str(audit["scheduled_on"])):
            raise ValidationError("completion is before the scheduled date")
        findings = _findings(store, int(audit["id"]))
        open_critical = [
            f
            for f in findings
            if f["severity"] == "critical" and f["status"] != "verified"
        ]
        substantive = [
            f for f in findings if f["severity"] in ("critical", "major", "minor")
        ]
        derived = (
            "fail" if open_critical else "pass_with_findings" if substantive else "pass"
        )
        outcome = args.outcome or derived
        if outcome not in OUTCOMES:
            raise ValidationError(f"outcome must be one of {OUTCOMES}")
        if outcome != derived and not args.allow_outcome_override:
            raise ConflictError(
                f"findings imply outcome {derived!r}, not {outcome!r};"
                " pass --allow-outcome-override if the auditor ruled otherwise"
            )
        if open_critical and outcome != "fail":
            raise ConflictError(
                "an audit with open critical findings cannot pass," " override or not"
            )
    with store.write(args.actor):
        store.conn.execute(
            "UPDATE cert_audits SET status = ?, completed_on = ?, outcome = ?"
            " WHERE id = ?",
            (
                target,
                completed_on.isoformat() if completed_on else audit["completed_on"],
                outcome or audit["outcome"],
                audit["id"],
            ),
        )
        store.audit(
            args.actor,
            f"cert.audit.{target}",
            "cert_audits",
            int(audit["id"]),
            {"outcome": outcome} if outcome else {},
        )
    return {"audit": _audit_view(store, _get_audit(store, args.audit_id), date.today())}


def add_finding(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    audit = _get_audit(store, args.audit_id)
    if audit["status"] != "in_progress":
        raise TransitionError(
            f"audit {audit['id']} is {audit['status']};"
            " findings are raised while it is in progress"
        )
    if args.severity not in SEVERITIES:
        raise ValidationError(f"severity must be one of {SEVERITIES}")
    description = require_text(args.description, "description", max_len=1000)
    clause = optional_text(args.clause, max_len=100)
    owner = optional_text(args.owner, max_len=100)
    raised = parse_date(args.on, "on") if args.on else date.today()
    due = (
        parse_date(args.due_on, "due-on")
        if args.due_on
        else raised + timedelta(days=DUE_DAYS[args.severity])
    )
    if due < raised:
        raise ValidationError("due-on is before the finding was raised")
    with store.write(args.actor):
        cur = store.conn.execute(
            "INSERT INTO audit_findings (audit_id, severity, clause,"
            " description, owner, raised_on, due_on, notes, created_at)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                audit["id"],
                args.severity,
                clause,
                description,
                owner,
                raised.isoformat(),
                due.isoformat(),
                optional_text(args.notes),
                now_iso(),
            ),
        )
        finding_id = int(cur.lastrowid or 0)
        store.audit(
            args.actor,
            "cert.finding.add",
            "audit_findings",
            finding_id,
            {"audit": int(audit["id"]), "severity": args.severity},
        )
    return {"finding": _finding_view(_get_finding(store, finding_id), date.today())}


def _finding_transition(
    store: Store, args: argparse.Namespace, target: str
) -> dict[str, Any]:
    finding = _get_finding(store, args.finding_id)
    allowed = {
        "in_progress": ("open",),
        "resolved": ("open", "in_progress"),
        "verified": ("resolved",),
    }[target]
    if finding["status"] not in allowed:
        raise TransitionError(
            f"finding {finding['id']} is {finding['status']};"
            f" it cannot become {target}"
        )
    evidence = ""
    if target == "resolved":
        evidence = require_text(args.evidence, "evidence", max_len=1000)
    if target == "verified" and finding["resolved_by"] == args.actor:
        raise ConflictError(
            "the person who resolved a finding cannot verify it;"
            " verification needs a second pair of eyes"
        )
    on = parse_date(args.on, "on") if getattr(args, "on", None) else date.today()
    with store.write(args.actor):
        if target == "resolved":
            store.conn.execute(
                "UPDATE audit_findings SET status = ?, evidence = ?,"
                " resolved_on = ?, resolved_by = ? WHERE id = ?",
                (target, evidence, on.isoformat(), args.actor, finding["id"]),
            )
        elif target == "verified":
            store.conn.execute(
                "UPDATE audit_findings SET status = ?, verified_on = ?,"
                " verified_by = ? WHERE id = ?",
                (target, on.isoformat(), args.actor, finding["id"]),
            )
        else:
            store.conn.execute(
                "UPDATE audit_findings SET status = ? WHERE id = ?",
                (target, finding["id"]),
            )
        store.audit(
            args.actor,
            f"cert.finding.{target}",
            "audit_findings",
            int(finding["id"]),
        )
    return {
        "finding": _finding_view(_get_finding(store, args.finding_id), date.today())
    }


def issue_cert(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    cert = _get_cert(store, args.cert)
    if cert["status"] not in ("applied", "auditing", "lapsed"):
        raise TransitionError(
            f"certification {cert['code']} is {cert['status']};"
            " it cannot be issued from there"
        )
    issued = parse_date(args.issued_on, "issued-on")
    expires = parse_date(args.expires_on, "expires-on")
    if expires <= issued:
        raise ValidationError("expires-on must be after issued-on")
    certificate_no = require_text(args.certificate_no, "certificate-no", max_len=100)
    audit = store.one(
        "SELECT * FROM cert_audits WHERE certification_id = ?"
        " AND status = 'completed' ORDER BY completed_on DESC, id DESC LIMIT 1",
        (cert["id"],),
    )
    if audit is None:
        raise ConflictError(
            f"certification {cert['code']} has no completed audit to issue from"
        )
    if audit["outcome"] == "fail":
        raise ConflictError(
            f"latest audit {audit['id']} failed; a certificate cannot be"
            " issued from it"
        )
    age = (issued - parse_date(str(audit["completed_on"]))).days
    if age < 0 or age > AUDIT_FRESH_DAYS:
        raise ConflictError(
            f"latest audit completed {audit['completed_on']}, {age} days"
            f" before issue; audits older than {AUDIT_FRESH_DAYS} days"
            " are stale for issuing"
        )
    blockers = _open_findings(store, int(cert["id"]), ("critical", "major"))
    if blockers:
        raise ConflictError(
            f"{len(blockers)} critical/major finding(s) are not verified"
            " closed; resolve and verify them before issuing"
        )
    with store.write(args.actor):
        store.conn.execute(
            "UPDATE certifications SET status = 'certified', issued_on = ?,"
            " expires_on = ?, certificate_no = ? WHERE id = ?",
            (issued.isoformat(), expires.isoformat(), certificate_no, cert["id"]),
        )
        store.audit(
            args.actor,
            "cert.issue",
            "certifications",
            int(cert["id"]),
            {"certificate_no": certificate_no},
        )
    return {
        "certification": _cert_view(store, _get_cert(store, args.cert), date.today())
    }


def _cert_transition(
    store: Store, args: argparse.Namespace, target: str
) -> dict[str, Any]:
    cert = _get_cert(store, args.cert)
    allowed = {
        "suspended": ("certified",),
        "certified": ("suspended",),
        "withdrawn": ("applied", "auditing", "certified", "suspended", "lapsed"),
        "lapsed": ("certified", "suspended"),
    }[target]
    if cert["status"] not in allowed:
        raise TransitionError(
            f"certification {cert['code']} is {cert['status']};"
            f" it cannot become {target}"
        )
    if target == "certified":  # reinstate from suspension
        blockers = _open_findings(store, int(cert["id"]), ("critical",))
        if blockers:
            raise ConflictError(
                f"{len(blockers)} critical finding(s) are not verified"
                " closed; reinstatement waits for them"
            )
    reason = optional_text(getattr(args, "reason", None), max_len=500)
    if target in ("suspended", "withdrawn") and not reason:
        raise ValidationError(f"--reason is required to mark {target}")
    with store.write(args.actor):
        store.conn.execute(
            "UPDATE certifications SET status = ? WHERE id = ?",
            (target, cert["id"]),
        )
        store.audit(
            args.actor,
            f"cert.{target}",
            "certifications",
            int(cert["id"]),
            {"reason": reason} if reason else {},
        )
    return {
        "certification": _cert_view(store, _get_cert(store, args.cert), date.today())
    }


def list_certs(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    as_of = parse_date(args.as_of, "as-of") if args.as_of else date.today()
    sql = (
        "SELECT c.*, b.code AS block_code FROM certifications c"
        " LEFT JOIN blocks b ON b.id = c.block_id WHERE 1 = 1"
    )
    params: list[Any] = []
    if args.status:
        if args.status not in CERT_STATUSES:
            raise ValidationError(f"status must be one of {CERT_STATUSES}")
        sql += " AND c.status = ?"
        params.append(args.status)
    if args.scheme:
        if args.scheme not in SCHEMES:
            raise ValidationError(f"scheme must be one of {SCHEMES}")
        sql += " AND c.scheme = ?"
        params.append(args.scheme)
    rows = store.all(sql + " ORDER BY c.code", tuple(params))
    return {"certifications": [_cert_view(store, r, as_of) for r in rows]}


def show_cert(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    as_of = parse_date(args.as_of, "as-of") if args.as_of else date.today()
    return {"certification": _cert_view(store, _get_cert(store, args.cert), as_of)}


def list_findings(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    as_of = parse_date(args.as_of, "as-of") if args.as_of else date.today()
    sql = (
        "SELECT f.*, c.code AS cert_code FROM audit_findings f"
        " JOIN cert_audits a ON a.id = f.audit_id"
        " JOIN certifications c ON c.id = a.certification_id WHERE 1 = 1"
    )
    params: list[Any] = []
    if args.cert:
        sql += " AND c.id = ?"
        params.append(_get_cert(store, args.cert)["id"])
    if args.status:
        if args.status not in FINDING_STATUSES:
            raise ValidationError(f"status must be one of {FINDING_STATUSES}")
        sql += " AND f.status = ?"
        params.append(args.status)
    if args.severity:
        if args.severity not in SEVERITIES:
            raise ValidationError(f"severity must be one of {SEVERITIES}")
        sql += " AND f.severity = ?"
        params.append(args.severity)
    rows = store.all(sql + " ORDER BY f.due_on, f.id", tuple(params))
    findings = [_finding_view(r, as_of) for r in rows]
    if args.overdue:
        findings = [f for f in findings if f["overdue"]]
    return {"findings": findings}


def report(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    as_of = parse_date(args.as_of, "as-of") if args.as_of else date.today()
    certs = store.all(
        "SELECT c.*, b.code AS block_code FROM certifications c"
        " LEFT JOIN blocks b ON b.id = c.block_id ORDER BY c.code"
    )
    entries = [_cert_view(store, c, as_of) for c in certs]
    overdue = list_findings(
        store,
        argparse.Namespace(
            as_of=as_of.isoformat(),
            cert=None,
            status=None,
            severity=None,
            overdue=True,
        ),
    )["findings"]
    return {
        "as_of": as_of.isoformat(),
        "certifications": [
            {
                "code": e["code"],
                "scheme": e["scheme"],
                "status": e["status"],
                "block_code": e["block_code"],
                "days_to_expiry": e["days_to_expiry"],
                "expired": e["expired"],
                "open_findings": e["open_findings"],
                "open_by_severity": e["open_by_severity"],
                "overdue_findings": e["overdue_findings"],
                "next_surveillance_due": e["next_surveillance_due"],
                "warnings": e["warnings"],
            }
            for e in entries
        ],
        "certified": sum(1 for e in entries if e["status"] == "certified"),
        "expiring_soon": [
            e["code"]
            for e in entries
            if e["status"] == "certified"
            and e["days_to_expiry"] is not None
            and 0 <= int(e["days_to_expiry"]) <= EXPIRY_WARNING_DAYS
        ],
        "expired_but_marked_certified": [e["code"] for e in entries if e["expired"]],
        "overdue_actions": overdue,
        "total_open_findings": sum(int(e["open_findings"]) for e in entries),
    }


def register(sub: argparse._SubParsersAction[Any]) -> None:
    cert = sub.add_parser(
        "cert", help="certification, audits and corrective actions"
    ).add_subparsers(dest="cert_command", required=True)
    p = cert.add_parser("add", help="apply for a certification")
    p.add_argument("code")
    p.add_argument("--scheme", required=True, choices=SCHEMES)
    p.add_argument("--certifier", required=True)
    p.add_argument("--block", help="scope to one block (default whole estate)")
    p.add_argument("--notes")
    p.set_defaults(handler=add_cert)
    p = cert.add_parser("list", help="list certifications")
    p.add_argument("--status", choices=CERT_STATUSES)
    p.add_argument("--scheme", choices=SCHEMES)
    p.add_argument("--as-of")
    p.set_defaults(handler=list_certs)
    p = cert.add_parser("show", help="show a certification with its audits")
    p.add_argument("cert")
    p.add_argument("--as-of")
    p.set_defaults(handler=show_cert)
    p = cert.add_parser("audit", help="schedule an audit")
    p.add_argument("cert")
    p.add_argument("--kind", default="initial", choices=AUDIT_KINDS)
    p.add_argument("--on", required=True, help="scheduled YYYY-MM-DD")
    p.add_argument("--auditor", required=True)
    p.add_argument("--notes")
    p.set_defaults(handler=add_audit)
    p = cert.add_parser("start", help="start a scheduled audit")
    p.add_argument("audit_id", type=int)
    p.set_defaults(handler=lambda s, a: _audit_transition(s, a, "in_progress"))
    p = cert.add_parser("complete", help="complete an audit with an outcome")
    p.add_argument("audit_id", type=int)
    p.add_argument("--on", help="completion date (default today)")
    p.add_argument("--outcome", choices=OUTCOMES)
    p.add_argument("--allow-outcome-override", action="store_true")
    p.set_defaults(handler=lambda s, a: _audit_transition(s, a, "completed"))
    p = cert.add_parser("cancel-audit", help="cancel a scheduled audit")
    p.add_argument("audit_id", type=int)
    p.set_defaults(handler=lambda s, a: _audit_transition(s, a, "cancelled"))
    p = cert.add_parser("finding", help="raise a finding on a live audit")
    p.add_argument("audit_id", type=int)
    p.add_argument("--severity", required=True, choices=SEVERITIES)
    p.add_argument("--description", required=True)
    p.add_argument("--clause")
    p.add_argument("--owner")
    p.add_argument("--on", help="raised date (default today)")
    p.add_argument("--due-on", help="default derived from severity")
    p.add_argument("--notes")
    p.set_defaults(handler=add_finding)
    p = cert.add_parser("progress", help="mark a finding in progress")
    p.add_argument("finding_id", type=int)
    p.set_defaults(handler=lambda s, a: _finding_transition(s, a, "in_progress"))
    p = cert.add_parser("resolve", help="resolve a finding with evidence")
    p.add_argument("finding_id", type=int)
    p.add_argument("--evidence", required=True)
    p.add_argument("--on")
    p.set_defaults(handler=lambda s, a: _finding_transition(s, a, "resolved"))
    p = cert.add_parser("verify", help="verify a resolved finding (not the resolver)")
    p.add_argument("finding_id", type=int)
    p.add_argument("--on")
    p.set_defaults(handler=lambda s, a: _finding_transition(s, a, "verified"))
    p = cert.add_parser("findings", help="list findings")
    p.add_argument("--cert")
    p.add_argument("--status", choices=FINDING_STATUSES)
    p.add_argument("--severity", choices=SEVERITIES)
    p.add_argument("--overdue", action="store_true")
    p.add_argument("--as-of")
    p.set_defaults(handler=list_findings)
    p = cert.add_parser("issue", help="issue the certificate from a fresh audit")
    p.add_argument("cert")
    p.add_argument("--issued-on", required=True)
    p.add_argument("--expires-on", required=True)
    p.add_argument("--certificate-no", required=True)
    p.set_defaults(handler=issue_cert)
    for name, target in (
        ("suspend", "suspended"),
        ("reinstate", "certified"),
        ("lapse", "lapsed"),
        ("withdraw", "withdrawn"),
    ):
        p = cert.add_parser(name, help=f"mark a certification {target}")
        p.add_argument("cert")
        p.add_argument("--reason")
        p.set_defaults(handler=lambda s, a, t=target: _cert_transition(s, a, t))
    p = cert.add_parser("report", help="expiry, overdue actions and readiness")
    p.add_argument("--as-of")
    p.set_defaults(handler=report)
