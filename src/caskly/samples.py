"""Trade and press sample programme: bottles out, listings back.

Samples are marketing spend in glass: every bottle sent to a
distributor, retailer, critic or influencer is stock that will never
be sold, so the programme is run like a budget, not a favour jar.

* Recipients carry a channel (distributor / retail / press /
  influencer / partner) and an optional annual bottle cap. The cap
  counts approved-plus-dispatched bottles in the calendar year and
  is re-checked inside the approval and dispatch transactions, so
  two pending requests cannot both slip under it.
* A request names one finished-stock line (traceable to its bottling
  run and lot) and a bottle count. The same recipient asking for the
  same wine again inside 90 days is a duplicate unless a repeat
  reason is recorded -- re-sampling a new vintage is a different
  stock line and never blocked.
* Dispatch is the only moment stock moves: loose bottles first,
  whole cases broken for the rest, cases reserved for sales never
  touched (the shared :func:`caskly.common.draw_bottles` rule).
  Bottle cost and shipping are frozen on the request at dispatch,
  so the programme's spend is exact, not re-priced later.
* Every dispatch sets a follow-up date (21 days by default). The
  outcome -- listed, ordered, reviewed (with a score for press and
  influencer channels), rejected or no response -- can only be
  recorded after dispatch, and the report turns that into channel
  conversion, cost per listing, overdue follow-ups and cap usage.
  A recipient who never responds can be blocked; blocked recipients
  keep their history but take no new requests or approvals.
"""

from __future__ import annotations

import argparse
import sqlite3
from datetime import date, timedelta
from typing import Any

from caskly.common import draw_bottles, entity_auditor, on_date
from caskly.errors import (
    ConflictError,
    NotFoundError,
    TransitionError,
    ValidationError,
    conflict_or_validation,
)
from caskly.stock import get_stock
from caskly.store import Store, row_dict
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

CHANNELS = ("distributor", "retail", "press", "influencer", "partner")
RECIPIENT_STATUSES = ("active", "blocked")
REQUEST_STATUSES = ("requested", "approved", "dispatched", "declined", "cancelled")
OUTCOMES = ("pending", "listed", "ordered", "reviewed", "rejected", "no_response")
SCORED_CHANNELS = ("press", "influencer")
CONVERTED_OUTCOMES = ("listed", "ordered")
MAX_BOTTLES = 24
REPEAT_WINDOW_DAYS = 90
DEFAULT_FOLLOW_UP_DAYS = 21

_audit = entity_auditor("samples")


def get_recipient(store: Store, ref: str) -> sqlite3.Row:
    row = store.one(
        "SELECT * FROM sample_recipients" " WHERE code = ? COLLATE NOCASE OR id = ?",
        (ref, int(ref) if ref.isdigit() else -1),
    )
    if row is None:
        raise NotFoundError(f"no sample recipient {ref!r}")
    return row


def _request_sql() -> str:
    return (
        "SELECT r.*, p.code AS recipient_code, p.name AS recipient_name,"
        " p.channel AS channel, s.code AS stock_code,"
        " l.code AS lot_code, l.vintage AS vintage, l.style AS style"
        " FROM sample_requests r"
        " JOIN sample_recipients p ON p.id = r.recipient_id"
        " JOIN finished_stock s ON s.id = r.stock_id"
        " JOIN wine_lots l ON l.id = s.lot_id"
    )


def get_request(store: Store, ref: str) -> sqlite3.Row:
    row = store.one(
        _request_sql() + " WHERE r.code = ? COLLATE NOCASE OR r.id = ?",
        (ref, int(ref) if ref.isdigit() else -1),
    )
    if row is None:
        raise NotFoundError(f"no sample request {ref!r}")
    return row


def _committed_bottles(
    store: Store, recipient_id: int, year: int, *, exclude_id: int | None = None
) -> int:
    """Approved + dispatched bottles for a recipient in one year.

    Dispatch year wins over request year once bottles have moved;
    an approved-but-undispatched request counts in its request year
    so the cap cannot be dodged by approving in December.
    """
    sql = (
        "SELECT COALESCE(SUM(bottles), 0) FROM sample_requests"
        " WHERE recipient_id = ? AND status IN ('approved', 'dispatched')"
        " AND CAST(substr(COALESCE(dispatched_on, requested_on), 1, 4)"
        "     AS INTEGER) = ?"
    )
    params: list[Any] = [recipient_id, year]
    if exclude_id is not None:
        sql += " AND id != ?"
        params.append(exclude_id)
    return int(store.scalar(sql, tuple(params)) or 0)


def _check_cap(
    store: Store, recipient: sqlite3.Row, bottles: int, year: int, request_id: int
) -> None:
    cap = recipient["annual_cap_bottles"]
    if cap is None:
        return
    committed = _committed_bottles(
        store, int(recipient["id"]), year, exclude_id=request_id
    )
    if committed + bottles > int(cap):
        raise ConflictError(
            f"recipient {recipient['code']} cap is {cap} bottles/year;"
            f" {committed} already committed in {year},"
            f" this request needs {bottles}"
        )


def recipient_view(store: Store, row: sqlite3.Row, year: int) -> dict[str, Any]:
    data = row_dict(row) or {}
    committed = _committed_bottles(store, int(row["id"]), year)
    data["committed_bottles"] = committed
    data["cap_year"] = year
    cap = data.get("annual_cap_bottles")
    data["cap_remaining"] = None if cap is None else max(0, int(cap) - committed)
    totals = store.one(
        "SELECT COUNT(*) AS requests,"
        " COALESCE(SUM(CASE WHEN status = 'dispatched' THEN bottles"
        "               ELSE 0 END), 0) AS dispatched_bottles,"
        " COALESCE(SUM(CASE WHEN outcome IN ('listed', 'ordered')"
        "               THEN 1 ELSE 0 END), 0) AS conversions"
        " FROM sample_requests WHERE recipient_id = ?",
        (int(row["id"]),),
    )
    if totals is not None:
        data["requests"] = int(totals["requests"])
        data["dispatched_bottles"] = int(totals["dispatched_bottles"])
        data["conversions"] = int(totals["conversions"])
    return data


def request_view(row: sqlite3.Row) -> dict[str, Any]:
    data = row_dict(row) or {}
    bottle_cost = data.pop("bottle_cost_cents")
    shipping = data.pop("shipping_cents")
    data["bottle_cost"] = (
        None if bottle_cost is None else format_money(int(bottle_cost))
    )
    data["shipping"] = None if shipping is None else format_money(int(shipping))
    if bottle_cost is None:
        data["total_cost"] = None
        data["total_cost_cents"] = None
    else:
        total = int(bottle_cost) * int(data["bottles"]) + int(shipping or 0)
        data["total_cost_cents"] = total
        data["total_cost"] = format_money(total)
    return data


def add_recipient(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    code = require_code(args.code)
    name = require_text(args.name, "name")
    channel = require_choice(args.channel, "channel", CHANNELS)
    cap = (
        None
        if args.annual_cap is None
        else require_int(args.annual_cap, "annual-cap", minimum=1, maximum=10000)
    )
    with store.write(args.actor):
        try:
            cur = store.conn.execute(
                "INSERT INTO sample_recipients (code, name, channel, contact,"
                " email, annual_cap_bottles, notes, created_at)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    code,
                    name,
                    channel,
                    optional_text(args.contact, max_len=200),
                    optional_text(args.email, max_len=200),
                    cap,
                    optional_text(args.notes),
                    now_iso(),
                ),
            )
        except sqlite3.IntegrityError as exc:
            raise conflict_or_validation(
                exc, f"sample recipient {code} already exists"
            ) from exc
        _audit(
            store,
            args.actor,
            "recipient.add",
            "sample_recipients",
            int(cur.lastrowid or 0),
            code=code,
            channel=channel,
        )
    year = on_date(args).year
    return {"recipient": recipient_view(store, get_recipient(store, code), year)}


def set_recipient_status(
    store: Store, args: argparse.Namespace, status: str
) -> dict[str, Any]:
    row = get_recipient(store, args.code)
    if row["status"] == status:
        raise TransitionError(f"recipient {row['code']} is already {status}")
    reason = require_text(args.reason, "reason") if status == "blocked" else ""
    with store.write(args.actor):
        store.conn.execute(
            "UPDATE sample_recipients SET status = ?, block_reason = ?" " WHERE id = ?",
            (status, reason, int(row["id"])),
        )
        _audit(
            store,
            args.actor,
            f"recipient.{status}",
            "sample_recipients",
            int(row["id"]),
            code=row["code"],
            reason=reason,
        )
    return {
        "recipient": recipient_view(
            store, get_recipient(store, args.code), date.today().year
        )
    }


def list_recipients(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    sql = "SELECT * FROM sample_recipients WHERE 1 = 1"
    params: list[Any] = []
    if args.channel:
        sql += " AND channel = ?"
        params.append(require_choice(args.channel, "channel", CHANNELS))
    if not args.include_blocked:
        sql += " AND status = 'active'"
    year = args.year or date.today().year
    rows = store.all(sql + " ORDER BY channel, code", tuple(params))
    return {"recipients": [recipient_view(store, row, year) for row in rows]}


def show_recipient(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    year = args.year or date.today().year
    return {"recipient": recipient_view(store, get_recipient(store, args.code), year)}


def add_request(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    code = require_code(args.code)
    recipient = get_recipient(store, args.recipient)
    if recipient["status"] != "active":
        raise TransitionError(
            f"recipient {recipient['code']} is blocked: {recipient['block_reason']}"
        )
    stock = get_stock(store, args.stock)
    bottles = require_int(args.bottles, "bottles", minimum=1, maximum=MAX_BOTTLES)
    requested_on = on_date(args)
    purpose = optional_text(args.purpose, max_len=500)
    repeat_reason = optional_text(args.repeat_reason, max_len=500)
    with store.write(args.actor):
        window_start = requested_on - timedelta(days=REPEAT_WINDOW_DAYS)
        duplicate = store.one(
            "SELECT code, requested_on FROM sample_requests"
            " WHERE recipient_id = ? AND stock_id = ?"
            " AND status IN ('requested', 'approved', 'dispatched')"
            " AND requested_on >= ? ORDER BY requested_on DESC LIMIT 1",
            (int(recipient["id"]), int(stock["id"]), window_start.isoformat()),
        )
        if duplicate is not None and not repeat_reason:
            raise ConflictError(
                f"recipient {recipient['code']} already sampled stock"
                f" {stock['code']} as {duplicate['code']}"
                f" on {duplicate['requested_on']} (within"
                f" {REPEAT_WINDOW_DAYS} days); give --repeat-reason"
                " to sample it again"
            )
        try:
            cur = store.conn.execute(
                "INSERT INTO sample_requests (code, recipient_id, stock_id,"
                " bottles, purpose, repeat_reason, requested_on, notes,"
                " created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    code,
                    int(recipient["id"]),
                    int(stock["id"]),
                    bottles,
                    purpose,
                    repeat_reason,
                    requested_on.isoformat(),
                    optional_text(args.notes),
                    now_iso(),
                ),
            )
        except sqlite3.IntegrityError as exc:
            raise conflict_or_validation(
                exc, f"sample request {code} already exists"
            ) from exc
        _audit(
            store,
            args.actor,
            "request.add",
            "sample_requests",
            int(cur.lastrowid or 0),
            code=code,
            recipient=recipient["code"],
            stock=stock["code"],
            bottles=bottles,
        )
    return {"request": request_view(get_request(store, code))}


def approve_request(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    row = get_request(store, args.code)
    if row["status"] != "requested":
        raise TransitionError(
            f"request {row['code']} is {row['status']}; only a requested"
            " sample can be approved"
        )
    recipient = get_recipient(store, str(row["recipient_code"]))
    if recipient["status"] != "active":
        raise TransitionError(f"recipient {recipient['code']} is blocked")
    approved_on = on_date(args)
    if approved_on < parse_date(str(row["requested_on"])):
        raise ValidationError("approval date must not be before the request date")
    with store.write(args.actor):
        fresh = get_request(store, args.code)
        if fresh["status"] != "requested":
            raise TransitionError(f"request {row['code']} is {fresh['status']}")
        _check_cap(
            store,
            recipient,
            int(row["bottles"]),
            approved_on.year,
            int(row["id"]),
        )
        store.conn.execute(
            "UPDATE sample_requests SET status = 'approved',"
            " approved_on = ? WHERE id = ?",
            (approved_on.isoformat(), int(row["id"])),
        )
        _audit(
            store,
            args.actor,
            "request.approve",
            "sample_requests",
            int(row["id"]),
            code=row["code"],
        )
    return {"request": request_view(get_request(store, args.code))}


def close_request(
    store: Store, args: argparse.Namespace, status: str
) -> dict[str, Any]:
    row = get_request(store, args.code)
    if row["status"] not in ("requested", "approved"):
        raise TransitionError(
            f"request {row['code']} is {row['status']}; dispatched bottles"
            " cannot be un-sent"
        )
    reason = require_text(args.reason, "reason")
    with store.write(args.actor):
        store.conn.execute(
            "UPDATE sample_requests SET status = ?, close_reason = ?" " WHERE id = ?",
            (status, reason, int(row["id"])),
        )
        _audit(
            store,
            args.actor,
            f"request.{status}",
            "sample_requests",
            int(row["id"]),
            code=row["code"],
            reason=reason,
        )
    return {"request": request_view(get_request(store, args.code))}


def dispatch_request(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    row = get_request(store, args.code)
    if row["status"] != "approved":
        raise TransitionError(
            f"request {row['code']} is {row['status']}; only an approved"
            " sample can be dispatched"
        )
    recipient = get_recipient(store, str(row["recipient_code"]))
    if recipient["status"] != "active":
        raise TransitionError(f"recipient {recipient['code']} is blocked")
    dispatched_on = on_date(args)
    if dispatched_on < parse_date(str(row["approved_on"])):
        raise ValidationError("dispatch date must not be before approval")
    bottle_cost = parse_money(args.bottle_cost, "bottle-cost")
    if bottle_cost < 0:
        raise ValidationError("bottle-cost must not be negative")
    shipping = parse_money(args.shipping, "shipping") if args.shipping else 0
    if shipping < 0:
        raise ValidationError("shipping must not be negative")
    follow_up_days = require_int(
        args.follow_up_days, "follow-up-days", minimum=1, maximum=365
    )
    follow_up_due = dispatched_on + timedelta(days=follow_up_days)
    with store.write(args.actor):
        fresh = get_request(store, args.code)
        if fresh["status"] != "approved":
            raise TransitionError(f"request {row['code']} is {fresh['status']}")
        _check_cap(
            store,
            recipient,
            int(row["bottles"]),
            dispatched_on.year,
            int(row["id"]),
        )
        cases_broken = draw_bottles(
            store, int(row["stock_id"]), int(row["bottles"]), "trade samples"
        )
        store.conn.execute(
            "UPDATE sample_requests SET status = 'dispatched',"
            " dispatched_on = ?, follow_up_due = ?,"
            " bottle_cost_cents = ?, shipping_cents = ?,"
            " cases_broken = ? WHERE id = ?",
            (
                dispatched_on.isoformat(),
                follow_up_due.isoformat(),
                bottle_cost,
                shipping,
                cases_broken,
                int(row["id"]),
            ),
        )
        _audit(
            store,
            args.actor,
            "request.dispatch",
            "sample_requests",
            int(row["id"]),
            code=row["code"],
            bottles=int(row["bottles"]),
            cases_broken=cases_broken,
            total_cost=format_money(bottle_cost * int(row["bottles"]) + shipping),
        )
    return {"request": request_view(get_request(store, args.code))}


def record_outcome(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    row = get_request(store, args.code)
    if row["status"] != "dispatched":
        raise TransitionError(
            f"request {row['code']} is {row['status']}; an outcome needs"
            " dispatched bottles"
        )
    outcome = require_choice(args.outcome, "outcome", OUTCOMES[1:])
    outcome_on = on_date(args)
    if outcome_on < parse_date(str(row["dispatched_on"])):
        raise ValidationError("outcome date must not be before dispatch")
    score = args.score
    if score is not None:
        require_int(score, "score", minimum=0, maximum=100)
        if outcome != "reviewed":
            raise ValidationError("a score only belongs to a reviewed outcome")
        if row["channel"] not in SCORED_CHANNELS:
            raise ValidationError(
                f"channel {row['channel']} does not publish scores;"
                " scores are for press and influencer samples"
            )
    if outcome == "reviewed" and row["channel"] in SCORED_CHANNELS and score is None:
        raise ValidationError("a press/influencer review needs --score")
    with store.write(args.actor):
        store.conn.execute(
            "UPDATE sample_requests SET outcome = ?, outcome_on = ?,"
            " score = ?, outcome_notes = ? WHERE id = ?",
            (
                outcome,
                outcome_on.isoformat(),
                score,
                optional_text(args.notes),
                int(row["id"]),
            ),
        )
        _audit(
            store,
            args.actor,
            "request.outcome",
            "sample_requests",
            int(row["id"]),
            code=row["code"],
            outcome=outcome,
            score=score,
        )
    return {"request": request_view(get_request(store, args.code))}


def list_requests(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    sql = _request_sql() + " WHERE 1 = 1"
    params: list[Any] = []
    if args.recipient:
        sql += " AND r.recipient_id = ?"
        params.append(int(get_recipient(store, args.recipient)["id"]))
    if args.status:
        sql += " AND r.status = ?"
        params.append(require_choice(args.status, "status", REQUEST_STATUSES))
    if args.outcome:
        sql += " AND r.outcome = ?"
        params.append(require_choice(args.outcome, "outcome", OUTCOMES))
    if args.channel:
        sql += " AND p.channel = ?"
        params.append(require_choice(args.channel, "channel", CHANNELS))
    rows = store.all(sql + " ORDER BY r.requested_on DESC, r.id DESC", tuple(params))
    return {"requests": [request_view(row) for row in rows]}


def show_request(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    return {"request": request_view(get_request(store, args.code))}


def report(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    as_of = parse_date(args.as_of, "as-of") if args.as_of else date.today()
    year = args.year or as_of.year
    channels: list[dict[str, Any]] = []
    for channel in CHANNELS:
        row = store.one(
            "SELECT COUNT(*) AS dispatched,"
            " COALESCE(SUM(r.bottles), 0) AS bottles,"
            " COALESCE(SUM(r.bottle_cost_cents * r.bottles"
            "              + r.shipping_cents), 0) AS cost_cents,"
            " COALESCE(SUM(CASE WHEN r.outcome IN ('listed', 'ordered')"
            "               THEN 1 ELSE 0 END), 0) AS conversions,"
            " COALESCE(SUM(CASE WHEN r.outcome = 'reviewed'"
            "               THEN 1 ELSE 0 END), 0) AS reviews,"
            " AVG(r.score) AS avg_score"
            " FROM sample_requests r"
            " JOIN sample_recipients p ON p.id = r.recipient_id"
            " WHERE p.channel = ? AND r.status = 'dispatched'"
            " AND CAST(substr(r.dispatched_on, 1, 4) AS INTEGER) = ?",
            (channel, year),
        )
        if row is None or int(row["dispatched"]) == 0:
            continue
        dispatched = int(row["dispatched"])
        conversions = int(row["conversions"])
        cost = int(row["cost_cents"])
        channels.append(
            {
                "channel": channel,
                "dispatched_requests": dispatched,
                "bottles": int(row["bottles"]),
                "cost": format_money(cost),
                "cost_cents": cost,
                "conversions": conversions,
                "conversion_pct": percent(conversions, dispatched),
                "cost_per_conversion": (
                    format_money(cost // conversions) if conversions else None
                ),
                "reviews": int(row["reviews"]),
                "average_score": (
                    None
                    if row["avg_score"] is None
                    else round(float(row["avg_score"]), 1)
                ),
            }
        )
    overdue = store.all(
        _request_sql() + " WHERE r.status = 'dispatched' AND r.outcome = 'pending'"
        " AND r.follow_up_due < ? ORDER BY r.follow_up_due",
        (as_of.isoformat(),),
    )
    pending = store.all(
        _request_sql() + " WHERE r.status IN ('requested', 'approved')"
        " ORDER BY r.requested_on"
    )
    recipients = store.all(
        "SELECT * FROM sample_recipients WHERE status = 'active'"
        " AND annual_cap_bottles IS NOT NULL ORDER BY code"
    )
    cap_usage = []
    for recipient in recipients:
        view = recipient_view(store, recipient, year)
        cap_usage.append(
            {
                "recipient": view["code"],
                "channel": view["channel"],
                "cap": view["annual_cap_bottles"],
                "committed": view["committed_bottles"],
                "remaining": view["cap_remaining"],
            }
        )
    total_cost = sum(int(c["cost_cents"]) for c in channels)
    total_dispatched = sum(int(c["dispatched_requests"]) for c in channels)
    total_conversions = sum(int(c["conversions"]) for c in channels)
    return {
        "year": year,
        "as_of": as_of.isoformat(),
        "channels": channels,
        "dispatched_requests": total_dispatched,
        "conversions": total_conversions,
        "conversion_pct": percent(total_conversions, total_dispatched),
        "total_cost": format_money(total_cost),
        "total_cost_cents": total_cost,
        "overdue_follow_ups": [request_view(row) for row in overdue],
        "awaiting_decision_or_dispatch": [request_view(row) for row in pending],
        "cap_usage": cap_usage,
    }


def register(sub: argparse._SubParsersAction[Any]) -> None:
    samples = sub.add_parser(
        "sample", help="trade and press sample programme"
    ).add_subparsers(dest="sample_command", required=True)
    recipient = samples.add_parser(
        "recipient", help="sample recipients"
    ).add_subparsers(dest="recipient_command", required=True)
    p = recipient.add_parser("add", help="register a recipient")
    p.add_argument("code")
    p.add_argument("--name", required=True)
    p.add_argument("--channel", required=True, choices=CHANNELS)
    p.add_argument("--contact")
    p.add_argument("--email")
    p.add_argument("--annual-cap", type=int, help="bottles per calendar year")
    p.add_argument("--on", help="for cap-year reporting")
    p.add_argument("--notes")
    p.set_defaults(handler=add_recipient)
    p = recipient.add_parser("list", help="list recipients")
    p.add_argument("--channel", choices=CHANNELS)
    p.add_argument("--year", type=int)
    p.add_argument("--include-blocked", action="store_true")
    p.set_defaults(handler=list_recipients)
    p = recipient.add_parser("show", help="show one recipient")
    p.add_argument("code")
    p.add_argument("--year", type=int)
    p.set_defaults(handler=show_recipient)
    p = recipient.add_parser("block", help="block a recipient")
    p.add_argument("code")
    p.add_argument("--reason", required=True)
    p.set_defaults(handler=lambda s, a: set_recipient_status(s, a, "blocked"))
    p = recipient.add_parser("unblock", help="unblock a recipient")
    p.add_argument("code")
    p.set_defaults(handler=lambda s, a: set_recipient_status(s, a, "active"))
    request = samples.add_parser("request", help="sample requests").add_subparsers(
        dest="request_command", required=True
    )
    p = request.add_parser("add", help="request samples of a stock line")
    p.add_argument("code")
    p.add_argument("--recipient", required=True)
    p.add_argument("--stock", required=True)
    p.add_argument("--bottles", type=int, required=True)
    p.add_argument("--purpose")
    p.add_argument("--repeat-reason", help="why the same wine is sampled again")
    p.add_argument("--on", help="requested YYYY-MM-DD")
    p.add_argument("--notes")
    p.set_defaults(handler=add_request)
    p = request.add_parser("approve", help="approve a request (cap-checked)")
    p.add_argument("code")
    p.add_argument("--on", help="approved YYYY-MM-DD")
    p.set_defaults(handler=approve_request)
    p = request.add_parser("decline", help="decline a request")
    p.add_argument("code")
    p.add_argument("--reason", required=True)
    p.set_defaults(handler=lambda s, a: close_request(s, a, "declined"))
    p = request.add_parser("cancel", help="cancel before dispatch")
    p.add_argument("code")
    p.add_argument("--reason", required=True)
    p.set_defaults(handler=lambda s, a: close_request(s, a, "cancelled"))
    p = request.add_parser("dispatch", help="send the bottles (stock moves)")
    p.add_argument("code")
    p.add_argument("--bottle-cost", required=True, help="USD per bottle")
    p.add_argument("--shipping", help="USD")
    p.add_argument("--follow-up-days", type=int, default=DEFAULT_FOLLOW_UP_DAYS)
    p.add_argument("--on", help="dispatched YYYY-MM-DD")
    p.set_defaults(handler=dispatch_request)
    p = request.add_parser("outcome", help="record what came back")
    p.add_argument("code")
    p.add_argument("--outcome", required=True, choices=OUTCOMES[1:])
    p.add_argument("--score", type=int, help="press/influencer review score")
    p.add_argument("--on", help="outcome YYYY-MM-DD")
    p.add_argument("--notes")
    p.set_defaults(handler=record_outcome)
    p = request.add_parser("list", help="list requests")
    p.add_argument("--recipient")
    p.add_argument("--status", choices=REQUEST_STATUSES)
    p.add_argument("--outcome", choices=OUTCOMES)
    p.add_argument("--channel", choices=CHANNELS)
    p.set_defaults(handler=list_requests)
    p = request.add_parser("show", help="show one request")
    p.add_argument("code")
    p.set_defaults(handler=show_request)
    p = samples.add_parser("report", help="channel conversion, cost, follow-ups")
    p.add_argument("--year", type=int)
    p.add_argument("--as-of", help="for overdue follow-ups")
    p.set_defaults(handler=report)
