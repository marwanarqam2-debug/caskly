"""Product recalls: traceability incidents over finished stock.

A recall is opened against one finished-stock lot (one bottling
run) when a defect is found -- glass fragments, a labelling error,
microbial spoilage, an undeclared allergen, a closure failure.
Opening the recall traces the lot forward through order lines:
every customer who was shipped cases of it is an affected party,
and the cases shipped to them are the recovery target.

Containment and recovery are accounted in cases, never hand-waved:

* ``contain`` quarantines cases still on hand (never more than the
  unreserved stock) and physically removes them from saleable
  stock, so a recalled lot cannot be sold while the incident is
  open. Quarantined cases are later destroyed or, if the incident
  turns out to be a false alarm, released back.
* Customers must be notified before the recall can close, and
  recovered cases are recorded per customer, capped at what that
  customer was actually shipped.
* Closure requires every shipped case accounted for -- recovered,
  or written off as unrecoverable with a reason -- and every
  quarantined case disposed of. Costs (freight, destruction,
  refunds, testing) accumulate in a ledger so the report can state
  what the incident cost.
"""

from __future__ import annotations

import argparse
import sqlite3
from datetime import date
from typing import Any

from caskly.errors import (
    ConflictError,
    InsufficientError,
    NotFoundError,
    TransitionError,
    ValidationError,
    conflict_or_validation,
)
from caskly.stock import get_stock
from caskly.store import Store
from caskly.values import (
    format_money,
    now_iso,
    optional_text,
    parse_date,
    parse_money,
    percent,
    require_choice,
    require_code,
    require_int,
    require_text,
)

REASONS = (
    "glass_fragments",
    "microbial_spoilage",
    "labelling_error",
    "undeclared_allergen",
    "closure_failure",
    "chemical_contamination",
    "other",
)
SEVERITIES = ("class_i", "class_ii", "class_iii")
STATUSES = ("open", "contained", "closed", "cancelled")
COST_KINDS = ("freight", "destruction", "refund", "testing", "notification", "other")
DISPOSITIONS = ("destroyed", "released")


def get_recall(store: Store, ref: str) -> sqlite3.Row:
    row = store.one(
        "SELECT r.*, s.code AS stock_code, s.cases_on_hand,"
        " s.cases_reserved, s.loose_bottles, s.bottles_per_case"
        " FROM recalls r JOIN finished_stock s ON s.id = r.stock_id"
        " WHERE r.code = ? COLLATE NOCASE",
        (ref,),
    )
    if row is None:
        raise NotFoundError(f"recall {ref!r} not found")
    return row


def _affected(store: Store, stock_id: int) -> list[sqlite3.Row]:
    """Customers shipped cases of this stock, with totals."""
    return store.all(
        "SELECT c.id AS customer_id, c.code AS customer_code,"
        " c.name AS customer_name,"
        " SUM(ol.cases) AS cases_shipped,"
        " COUNT(DISTINCT o.id) AS orders"
        " FROM order_lines ol"
        " JOIN orders o ON o.id = ol.order_id"
        " JOIN customers c ON c.id = o.customer_id"
        " WHERE ol.stock_id = ?"
        " AND o.status IN ('shipped', 'delivered')"
        " GROUP BY c.id ORDER BY c.code",
        (stock_id,),
    )


def _notices(store: Store, recall_id: int) -> dict[int, sqlite3.Row]:
    rows = store.all("SELECT * FROM recall_notices WHERE recall_id = ?", (recall_id,))
    return {int(r["customer_id"]): r for r in rows}


def _recovered(store: Store, recall_id: int, customer_id: int) -> int:
    return int(
        store.scalar(
            "SELECT COALESCE(SUM(cases), 0) FROM recall_recoveries"
            " WHERE recall_id = ? AND customer_id = ?",
            (recall_id, customer_id),
        )
    )


def _totals(store: Store, row: sqlite3.Row) -> dict[str, int]:
    affected = _affected(store, int(row["stock_id"]))
    shipped = sum(int(a["cases_shipped"]) for a in affected)
    recovered = int(
        store.scalar(
            "SELECT COALESCE(SUM(cases), 0) FROM recall_recoveries"
            " WHERE recall_id = ?",
            (row["id"],),
        )
    )
    written_off = int(
        store.scalar(
            "SELECT COALESCE(SUM(cases), 0) FROM recall_writeoffs"
            " WHERE recall_id = ?",
            (row["id"],),
        )
    )
    costs = int(
        store.scalar(
            "SELECT COALESCE(SUM(amount_cents), 0) FROM recall_costs"
            " WHERE recall_id = ?",
            (row["id"],),
        )
    )
    return {
        "shipped": shipped,
        "recovered": recovered,
        "written_off": written_off,
        "outstanding": shipped - recovered - written_off,
        "costs_cents": costs,
        "customers": len(affected),
    }


def recall_view(store: Store, row: sqlite3.Row) -> dict[str, Any]:
    totals = _totals(store, row)
    notices = _notices(store, int(row["id"]))
    affected = []
    for party in _affected(store, int(row["stock_id"])):
        recovered = _recovered(store, int(row["id"]), int(party["customer_id"]))
        notice = notices.get(int(party["customer_id"]))
        affected.append(
            {
                "customer": party["customer_code"],
                "customer_name": party["customer_name"],
                "orders": int(party["orders"]),
                "cases_shipped": int(party["cases_shipped"]),
                "cases_recovered": recovered,
                "notified_on": notice["notified_on"] if notice else None,
                "acknowledged_on": (notice["acknowledged_on"] if notice else None),
            }
        )
    costs = store.all(
        "SELECT * FROM recall_costs WHERE recall_id = ? ORDER BY id",
        (row["id"],),
    )
    return {
        "code": row["code"],
        "stock": row["stock_code"],
        "reason": row["reason"],
        "severity": row["severity"],
        "status": row["status"],
        "opened_on": row["opened_on"],
        "closed_on": row["closed_on"],
        "description": row["description"],
        "regulator_ref": row["regulator_ref"],
        "cases_on_hand": int(row["cases_on_hand"]),
        "cases_reserved": int(row["cases_reserved"]),
        "cases_quarantined": int(row["cases_quarantined"]),
        "quarantine_disposition": row["quarantine_disposition"],
        "cases_shipped": totals["shipped"],
        "cases_recovered": totals["recovered"],
        "cases_written_off": totals["written_off"],
        "cases_outstanding": totals["outstanding"],
        "recovery_percent": percent(totals["recovered"], totals["shipped"]),
        "customers_affected": totals["customers"],
        "customers_notified": len(notices),
        "costs": format_money(totals["costs_cents"]),
        "costs_cents": totals["costs_cents"],
        "cancel_reason": row["cancel_reason"],
        "notes": row["notes"],
        "affected": affected,
        "cost_ledger": [
            {
                "kind": c["kind"],
                "amount": format_money(int(c["amount_cents"])),
                "amount_cents": int(c["amount_cents"]),
                "incurred_on": c["incurred_on"],
                "reference": c["reference"],
                "actor": c["actor"],
            }
            for c in costs
        ],
    }


def _audit(store: Store, actor: str, action: str, row: sqlite3.Row, **d: Any) -> None:
    store.audit(actor, f"recall.{action}", "recalls", int(row["id"]), d)


def _on(args: argparse.Namespace) -> date:
    return parse_date(args.on, "on") if getattr(args, "on", None) else date.today()


def _require_live(row: sqlite3.Row, what: str) -> None:
    if row["status"] in ("closed", "cancelled"):
        raise TransitionError(
            f"recall {row['code']} is {row['status']}; {what} is not allowed"
        )


def recall_open(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    code = require_code(args.code)
    reason = require_choice(args.reason, "reason", REASONS)
    severity = require_choice(args.severity, "severity", SEVERITIES)
    description = require_text(args.description, "description", max_len=1000)
    opened = _on(args)
    with store.write(args.actor):
        stock = get_stock(store, args.stock)
        clash = store.one(
            "SELECT code FROM recalls WHERE stock_id = ?"
            " AND status IN ('open', 'contained')",
            (stock["id"],),
        )
        if clash is not None:
            raise ConflictError(
                f"stock {stock['code']} already has live recall" f" {clash['code']}"
            )
        try:
            store.conn.execute(
                "INSERT INTO recalls (code, stock_id, reason, severity,"
                " opened_on, description, regulator_ref, notes,"
                " created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    code,
                    stock["id"],
                    reason,
                    severity,
                    opened.isoformat(),
                    description,
                    optional_text(args.regulator_ref, max_len=200),
                    optional_text(args.notes),
                    now_iso(),
                ),
            )
        except sqlite3.IntegrityError as exc:
            raise conflict_or_validation(
                exc, f"recall {code!r} already exists"
            ) from exc
        recall = get_recall(store, code)
        _audit(
            store,
            args.actor,
            "open",
            recall,
            code=code,
            stock=stock["code"],
            reason=reason,
            severity=severity,
        )
    return {"recall": recall_view(store, get_recall(store, code))}


def recall_contain(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    cases = require_int(args.cases, "cases", minimum=1)
    with store.write(args.actor):
        recall = get_recall(store, args.code)
        _require_live(recall, "containment")
        if recall["quarantine_disposition"]:
            raise TransitionError(
                f"recall {recall['code']} quarantine was already"
                f" {recall['quarantine_disposition']}"
            )
        available = int(recall["cases_on_hand"]) - int(recall["cases_reserved"])
        if cases > available:
            raise InsufficientError(
                f"only {available} unreserved case(s) of"
                f" {recall['stock_code']} are on hand to quarantine"
            )
        store.conn.execute(
            "UPDATE finished_stock SET cases_on_hand = cases_on_hand - ?"
            " WHERE id = ?",
            (cases, recall["stock_id"]),
        )
        store.conn.execute(
            "UPDATE recalls SET status = 'contained',"
            " cases_quarantined = cases_quarantined + ? WHERE id = ?",
            (cases, recall["id"]),
        )
        _audit(store, args.actor, "contain", recall, cases=cases)
    return {"recall": recall_view(store, get_recall(store, args.code))}


def _customer_party(
    store: Store, recall: sqlite3.Row, customer_ref: str
) -> sqlite3.Row:
    for party in _affected(store, int(recall["stock_id"])):
        if str(party["customer_code"]).lower() == customer_ref.lower():
            return party
    raise ValidationError(
        f"customer {customer_ref!r} was not shipped any"
        f" {recall['stock_code']}; they are not an affected party"
    )


def recall_notify(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    notified = _on(args)
    with store.write(args.actor):
        recall = get_recall(store, args.code)
        _require_live(recall, "notification")
        if notified < date.fromisoformat(recall["opened_on"]):
            raise ValidationError("notification date is before the recall opened")
        if args.all:
            parties = _affected(store, int(recall["stock_id"]))
            if not parties:
                raise TransitionError(
                    f"recall {recall['code']} has no shipped customers" " to notify"
                )
        else:
            if not args.customer:
                raise ValidationError("--customer or --all is required")
            parties = [_customer_party(store, recall, args.customer)]
        notices = _notices(store, int(recall["id"]))
        sent = []
        for party in parties:
            if int(party["customer_id"]) in notices:
                if not args.all:
                    raise ConflictError(
                        f"customer {party['customer_code']} was already"
                        f" notified on"
                        f" {notices[int(party['customer_id'])]['notified_on']}"
                    )
                continue
            store.conn.execute(
                "INSERT INTO recall_notices (recall_id, customer_id,"
                " notified_on, method, actor, created_at)"
                " VALUES (?, ?, ?, ?, ?, ?)",
                (
                    recall["id"],
                    party["customer_id"],
                    notified.isoformat(),
                    optional_text(args.method, max_len=100) or "email",
                    args.actor,
                    now_iso(),
                ),
            )
            sent.append(str(party["customer_code"]))
        _audit(store, args.actor, "notify", recall, customers=sent)
    view = recall_view(store, get_recall(store, args.code))
    return {"recall": view, "notified_now": sent}


def recall_acknowledge(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    acked = _on(args)
    with store.write(args.actor):
        recall = get_recall(store, args.code)
        _require_live(recall, "acknowledgement")
        party = _customer_party(store, recall, args.customer)
        notice = _notices(store, int(recall["id"])).get(int(party["customer_id"]))
        if notice is None:
            raise TransitionError(
                f"customer {party['customer_code']} has not been notified"
                " yet; notify before recording an acknowledgement"
            )
        if notice["acknowledged_on"]:
            raise ConflictError(
                f"customer {party['customer_code']} already acknowledged"
                f" on {notice['acknowledged_on']}"
            )
        if acked < date.fromisoformat(notice["notified_on"]):
            raise ValidationError("acknowledgement date is before the notification")
        store.conn.execute(
            "UPDATE recall_notices SET acknowledged_on = ? WHERE id = ?",
            (acked.isoformat(), notice["id"]),
        )
        _audit(
            store, args.actor, "acknowledge", recall, customer=party["customer_code"]
        )
    return {"recall": recall_view(store, get_recall(store, args.code))}


def recall_recover(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    cases = require_int(args.cases, "cases", minimum=1)
    recovered_on = _on(args)
    with store.write(args.actor):
        recall = get_recall(store, args.code)
        _require_live(recall, "recovery")
        party = _customer_party(store, recall, args.customer)
        if int(party["customer_id"]) not in _notices(store, int(recall["id"])):
            raise TransitionError(
                f"customer {party['customer_code']} has not been notified;"
                " recoveries follow notification"
            )
        already = _recovered(store, int(recall["id"]), int(party["customer_id"]))
        written = int(
            store.scalar(
                "SELECT COALESCE(SUM(cases), 0) FROM recall_writeoffs"
                " WHERE recall_id = ? AND customer_id = ?",
                (recall["id"], party["customer_id"]),
            )
        )
        shipped = int(party["cases_shipped"])
        if already + written + cases > shipped:
            raise InsufficientError(
                f"customer {party['customer_code']} was shipped {shipped}"
                f" case(s); {already} recovered and {written} written"
                f" off already, so {cases} more cannot be recovered"
            )
        if recovered_on < date.fromisoformat(recall["opened_on"]):
            raise ValidationError("recovery date is before the recall opened")
        store.conn.execute(
            "INSERT INTO recall_recoveries (recall_id, customer_id,"
            " cases, recovered_on, condition, actor, created_at)"
            " VALUES (?, ?, ?, ?, ?, ?, ?)",
            (
                recall["id"],
                party["customer_id"],
                cases,
                recovered_on.isoformat(),
                optional_text(args.condition, max_len=200),
                args.actor,
                now_iso(),
            ),
        )
        _audit(
            store,
            args.actor,
            "recover",
            recall,
            customer=party["customer_code"],
            cases=cases,
        )
    return {"recall": recall_view(store, get_recall(store, args.code))}


def recall_writeoff(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    cases = require_int(args.cases, "cases", minimum=1)
    reason = require_text(args.reason, "reason", max_len=1000)
    with store.write(args.actor):
        recall = get_recall(store, args.code)
        _require_live(recall, "write-off")
        party = _customer_party(store, recall, args.customer)
        if int(party["customer_id"]) not in _notices(store, int(recall["id"])):
            raise TransitionError(
                f"customer {party['customer_code']} has not been notified;"
                " unrecoverable cases are written off after notification"
            )
        already = _recovered(store, int(recall["id"]), int(party["customer_id"]))
        written = int(
            store.scalar(
                "SELECT COALESCE(SUM(cases), 0) FROM recall_writeoffs"
                " WHERE recall_id = ? AND customer_id = ?",
                (recall["id"], party["customer_id"]),
            )
        )
        shipped = int(party["cases_shipped"])
        if already + written + cases > shipped:
            raise InsufficientError(
                f"customer {party['customer_code']} was shipped {shipped}"
                f" case(s); only {shipped - already - written} remain"
                " unaccounted for"
            )
        store.conn.execute(
            "INSERT INTO recall_writeoffs (recall_id, customer_id, cases,"
            " reason, actor, created_at) VALUES (?, ?, ?, ?, ?, ?)",
            (
                recall["id"],
                party["customer_id"],
                cases,
                reason,
                args.actor,
                now_iso(),
            ),
        )
        _audit(
            store,
            args.actor,
            "writeoff",
            recall,
            customer=party["customer_code"],
            cases=cases,
            reason=reason,
        )
    return {"recall": recall_view(store, get_recall(store, args.code))}


def recall_dispose(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    disposition = require_choice(args.disposition, "disposition", DISPOSITIONS)
    with store.write(args.actor):
        recall = get_recall(store, args.code)
        _require_live(recall, "disposal")
        quarantined = int(recall["cases_quarantined"])
        if quarantined == 0:
            raise TransitionError(
                f"recall {recall['code']} has no quarantined cases" " to dispose of"
            )
        if recall["quarantine_disposition"]:
            raise TransitionError(
                f"quarantined cases were already" f" {recall['quarantine_disposition']}"
            )
        if disposition == "released" and recall["severity"] == "class_i":
            raise TransitionError(
                "class I recalls are a health hazard; quarantined cases"
                " must be destroyed, never released back to stock"
            )
        if disposition == "released":
            store.conn.execute(
                "UPDATE finished_stock"
                " SET cases_on_hand = cases_on_hand + ? WHERE id = ?",
                (quarantined, recall["stock_id"]),
            )
        store.conn.execute(
            "UPDATE recalls SET quarantine_disposition = ? WHERE id = ?",
            (disposition, recall["id"]),
        )
        _audit(
            store,
            args.actor,
            "dispose",
            recall,
            disposition=disposition,
            cases=quarantined,
        )
    return {"recall": recall_view(store, get_recall(store, args.code))}


def recall_cost(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    kind = require_choice(args.kind, "kind", COST_KINDS)
    amount = parse_money(args.amount, "amount")
    if amount <= 0:
        raise ValidationError("amount must be positive")
    incurred = _on(args)
    with store.write(args.actor):
        recall = get_recall(store, args.code)
        _require_live(recall, "cost recording")
        store.conn.execute(
            "INSERT INTO recall_costs (recall_id, kind, amount_cents,"
            " incurred_on, reference, actor, created_at)"
            " VALUES (?, ?, ?, ?, ?, ?, ?)",
            (
                recall["id"],
                kind,
                amount,
                incurred.isoformat(),
                optional_text(args.ref, max_len=200),
                args.actor,
                now_iso(),
            ),
        )
        _audit(store, args.actor, "cost", recall, kind=kind, amount_cents=amount)
    return {"recall": recall_view(store, get_recall(store, args.code))}


def recall_close(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    closed = _on(args)
    with store.write(args.actor):
        recall = get_recall(store, args.code)
        _require_live(recall, "closure")
        if closed < date.fromisoformat(recall["opened_on"]):
            raise ValidationError("closure date is before the recall opened")
        totals = _totals(store, recall)
        notices = _notices(store, int(recall["id"]))
        unnotified = [
            str(p["customer_code"])
            for p in _affected(store, int(recall["stock_id"]))
            if int(p["customer_id"]) not in notices
        ]
        if unnotified:
            raise TransitionError(
                "cannot close: customer(s) not yet notified: " + ", ".join(unnotified)
            )
        if totals["outstanding"] > 0:
            raise TransitionError(
                f"cannot close: {totals['outstanding']} shipped case(s)"
                " are neither recovered nor written off"
            )
        if (
            int(recall["cases_quarantined"]) > 0
            and not recall["quarantine_disposition"]
        ):
            raise TransitionError(
                "cannot close: quarantined cases have no disposition;"
                " destroy or release them first"
            )
        store.conn.execute(
            "UPDATE recalls SET status = 'closed', closed_on = ?" " WHERE id = ?",
            (closed.isoformat(), recall["id"]),
        )
        _audit(
            store,
            args.actor,
            "close",
            recall,
            recovered=totals["recovered"],
            written_off=totals["written_off"],
            costs_cents=totals["costs_cents"],
        )
    return {"recall": recall_view(store, get_recall(store, args.code))}


def recall_cancel(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    reason = require_text(args.reason, "reason", max_len=1000)
    with store.write(args.actor):
        recall = get_recall(store, args.code)
        _require_live(recall, "cancellation")
        totals = _totals(store, recall)
        if totals["recovered"] or totals["written_off"]:
            raise TransitionError(
                f"recall {recall['code']} already has recoveries or"
                " write-offs; close it properly instead of cancelling"
            )
        quarantined = int(recall["cases_quarantined"])
        if quarantined and not recall["quarantine_disposition"]:
            # False alarm: put the stock back where it was.
            store.conn.execute(
                "UPDATE finished_stock"
                " SET cases_on_hand = cases_on_hand + ? WHERE id = ?",
                (quarantined, recall["stock_id"]),
            )
            store.conn.execute(
                "UPDATE recalls SET quarantine_disposition = 'released'"
                " WHERE id = ?",
                (recall["id"],),
            )
        store.conn.execute(
            "UPDATE recalls SET status = 'cancelled', cancel_reason = ?"
            " WHERE id = ?",
            (reason, recall["id"]),
        )
        _audit(
            store,
            args.actor,
            "cancel",
            recall,
            reason=reason,
            released_cases=quarantined,
        )
    return {"recall": recall_view(store, get_recall(store, args.code))}


def recall_show(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    return {"recall": recall_view(store, get_recall(store, args.code))}


def recall_list(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    sql = (
        "SELECT r.*, s.code AS stock_code, s.cases_on_hand,"
        " s.cases_reserved, s.loose_bottles, s.bottles_per_case"
        " FROM recalls r JOIN finished_stock s ON s.id = r.stock_id"
        " WHERE 1 = 1"
    )
    params: list[Any] = []
    if args.status:
        sql += " AND r.status = ?"
        params.append(require_choice(args.status, "status", STATUSES))
    if args.severity:
        sql += " AND r.severity = ?"
        params.append(require_choice(args.severity, "severity", SEVERITIES))
    rows = store.all(sql + " ORDER BY r.opened_on, r.code", tuple(params))
    views = []
    for row in rows:
        view = recall_view(store, row)
        views.append(
            {
                key: view[key]
                for key in (
                    "code",
                    "stock",
                    "reason",
                    "severity",
                    "status",
                    "opened_on",
                    "cases_shipped",
                    "cases_recovered",
                    "cases_outstanding",
                    "recovery_percent",
                    "costs",
                )
            }
        )
    return {"recalls": views, "count": len(views)}


def recall_report(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    rows = store.all(
        "SELECT r.*, s.code AS stock_code, s.cases_on_hand,"
        " s.cases_reserved, s.loose_bottles, s.bottles_per_case"
        " FROM recalls r JOIN finished_stock s ON s.id = r.stock_id"
        " ORDER BY r.opened_on, r.code"
    )
    by_status: dict[str, int] = {}
    by_severity: dict[str, dict[str, Any]] = {}
    shipped = recovered = written = costs = 0
    live: list[dict[str, Any]] = []
    for row in rows:
        by_status[str(row["status"])] = by_status.get(str(row["status"]), 0) + 1
        totals = _totals(store, row)
        bucket = by_severity.setdefault(
            str(row["severity"]), {"recalls": 0, "costs_cents": 0}
        )
        bucket["recalls"] += 1
        bucket["costs_cents"] += totals["costs_cents"]
        shipped += totals["shipped"]
        recovered += totals["recovered"]
        written += totals["written_off"]
        costs += totals["costs_cents"]
        if row["status"] in ("open", "contained"):
            view = recall_view(store, row)
            live.append(
                {
                    "code": view["code"],
                    "stock": view["stock"],
                    "severity": view["severity"],
                    "status": view["status"],
                    "opened_on": view["opened_on"],
                    "cases_outstanding": view["cases_outstanding"],
                    "customers_notified": view["customers_notified"],
                    "customers_affected": view["customers_affected"],
                }
            )
    for bucket in by_severity.values():
        bucket["costs"] = format_money(bucket["costs_cents"])
    return {
        "recalls": len(rows),
        "by_status": by_status,
        "by_severity": by_severity,
        "cases_shipped": shipped,
        "cases_recovered": recovered,
        "cases_written_off": written,
        "cases_outstanding": shipped - recovered - written,
        "recovery_percent": percent(recovered, shipped),
        "total_costs": format_money(costs),
        "total_costs_cents": costs,
        "live": live,
    }


def register(sub: argparse._SubParsersAction[Any]) -> None:
    rec = sub.add_parser(
        "recall", help="product recall incidents and recovery"
    ).add_subparsers(dest="recall_command", required=True)

    p = rec.add_parser("open", help="open a recall against a stock lot")
    p.add_argument("code")
    p.add_argument("--stock", required=True)
    p.add_argument("--reason", required=True, choices=REASONS)
    p.add_argument("--severity", default="class_ii", choices=SEVERITIES)
    p.add_argument("--description", required=True)
    p.add_argument("--regulator-ref")
    p.add_argument("--on")
    p.add_argument("--notes")
    p.set_defaults(handler=recall_open)

    p = rec.add_parser("contain", help="quarantine on-hand cases")
    p.add_argument("code")
    p.add_argument("--cases", required=True, type=int)
    p.set_defaults(handler=recall_contain)

    p = rec.add_parser("notify", help="notify affected customers")
    p.add_argument("code")
    p.add_argument("--customer")
    p.add_argument("--all", action="store_true")
    p.add_argument("--method")
    p.add_argument("--on")
    p.set_defaults(handler=recall_notify)

    p = rec.add_parser("acknowledge", help="record a customer acknowledgement")
    p.add_argument("code")
    p.add_argument("--customer", required=True)
    p.add_argument("--on")
    p.set_defaults(handler=recall_acknowledge)

    p = rec.add_parser("recover", help="record cases recovered from a customer")
    p.add_argument("code")
    p.add_argument("--customer", required=True)
    p.add_argument("--cases", required=True, type=int)
    p.add_argument("--condition")
    p.add_argument("--on")
    p.set_defaults(handler=recall_recover)

    p = rec.add_parser("writeoff", help="write off unrecoverable cases")
    p.add_argument("code")
    p.add_argument("--customer", required=True)
    p.add_argument("--cases", required=True, type=int)
    p.add_argument("--reason", required=True)
    p.set_defaults(handler=recall_writeoff)

    p = rec.add_parser("dispose", help="destroy or release quarantined cases")
    p.add_argument("code")
    p.add_argument("--disposition", required=True, choices=DISPOSITIONS)
    p.set_defaults(handler=recall_dispose)

    p = rec.add_parser("cost", help="record a recall cost")
    p.add_argument("code")
    p.add_argument("--kind", required=True, choices=COST_KINDS)
    p.add_argument("--amount", required=True)
    p.add_argument("--ref")
    p.add_argument("--on")
    p.set_defaults(handler=recall_cost)

    p = rec.add_parser("close", help="close a fully accounted recall")
    p.add_argument("code")
    p.add_argument("--on")
    p.set_defaults(handler=recall_close)

    p = rec.add_parser("cancel", help="cancel a false-alarm recall")
    p.add_argument("code")
    p.add_argument("--reason", required=True)
    p.set_defaults(handler=recall_cancel)

    p = rec.add_parser("show", help="show a recall and affected customers")
    p.add_argument("code")
    p.set_defaults(handler=recall_show)

    p = rec.add_parser("list", help="list recalls")
    p.add_argument("--status")
    p.add_argument("--severity")
    p.set_defaults(handler=recall_list)

    p = rec.add_parser("report", help="recovery and cost totals")
    p.set_defaults(handler=recall_report)
