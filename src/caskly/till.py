"""Cellar-door till sessions: float, tender ledger and cash-up.

A session opens at one location with a counted float; only one
session per location may be open, because two drawers sharing a
float can never be reconciled. Every movement is a ledger entry:
sales by tender (cash, card, gift card), refunds, petty-cash
payouts and pay-ins. A gift-card sale really redeems the card and
a gift-card refund really credits it back, under the same rules
as the giftcard commands, so the till and the liability ledger
cannot drift apart.

Cash rules keep the drawer honest: cash refunds and payouts can
never exceed the cash physically in the drawer (float plus cash
sales and pay-ins, minus cash already out). Closing counts the
drawer, derives the expected cash from the ledger, and records
the variance; a variance beyond a small tolerance needs a written
explanation before the session may close, and a closed session
takes no further entries. A sale may carry itemised lines
(item, quantity, unit price) which must sum exactly to the
sale amount, and the day report aggregates every entry taken
on one date across locations by tender.
"""

from __future__ import annotations

import argparse
import sqlite3
from datetime import date
from typing import Any

from caskly import giftcards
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
    now_iso,
    optional_text,
    parse_date,
    parse_money,
    require_choice,
    require_code,
    require_text,
)

LOCATIONS = ("cellar_door", "tasting_room", "market", "event")
TENDERS = ("cash", "card", "giftcard")
ENTRY_KINDS = ("sale", "refund", "payout", "payin")
# Cash-up differences up to this need no explanation.
VARIANCE_TOLERANCE_CENTS = 500


def get_session(store: Store, ref: str) -> sqlite3.Row:
    row = store.one(
        "SELECT * FROM till_sessions WHERE code = ? COLLATE NOCASE",
        (ref,),
    )
    if row is None:
        raise NotFoundError(f"till session {ref!r} not found")
    return row


def _entries(store: Store, session_id: int) -> list[sqlite3.Row]:
    return store.all(
        "SELECT e.*, g.code AS giftcard_code FROM till_entries e"
        " LEFT JOIN gift_cards g ON g.id = e.giftcard_id"
        " WHERE e.session_id = ? ORDER BY e.id",
        (session_id,),
    )


def _totals(store: Store, session: sqlite3.Row) -> dict[str, Any]:
    entries = _entries(store, int(session["id"]))

    def total(kind: str, tender: str | None = None) -> int:
        return sum(
            int(e["amount_cents"])
            for e in entries
            if e["kind"] == kind and (tender is None or e["tender"] == tender)
        )

    sales = {tender: total("sale", tender) for tender in TENDERS}
    refunds = {tender: total("refund", tender) for tender in TENDERS}
    payouts = total("payout")
    payins = total("payin")
    expected_cash = (
        int(session["float_cents"]) + sales["cash"] - refunds["cash"] - payouts + payins
    )
    return {
        "sales": sales,
        "refunds": refunds,
        "payouts_cents": payouts,
        "payins_cents": payins,
        "expected_cash_cents": expected_cash,
        "entry_count": len(entries),
    }


def session_view(store: Store, row: sqlite3.Row) -> dict[str, Any]:
    totals = _totals(store, row)
    counted = row["counted_cash_cents"]
    variance = row["variance_cents"]
    warnings: list[str] = []
    if row["status"] == "open":
        warnings.append("session still open; cash not yet counted")
    if variance is not None and abs(int(variance)) > VARIANCE_TOLERANCE_CENTS:
        warnings.append(
            f"cash variance {format_money(int(variance))} beyond"
            f" {format_money(VARIANCE_TOLERANCE_CENTS)} tolerance"
        )
    return {
        "code": row["code"],
        "location": row["location"],
        "status": row["status"],
        "opened_on": row["opened_on"],
        "closed_on": row["closed_on"],
        "float": format_money(int(row["float_cents"])),
        "float_cents": int(row["float_cents"]),
        "sales_by_tender": {
            tender: format_money(cents) for tender, cents in totals["sales"].items()
        },
        "sales_cents": sum(totals["sales"].values()),
        "refunds_by_tender": {
            tender: format_money(cents) for tender, cents in totals["refunds"].items()
        },
        "refunds_cents": sum(totals["refunds"].values()),
        "payouts": format_money(totals["payouts_cents"]),
        "payins": format_money(totals["payins_cents"]),
        "expected_cash": format_money(totals["expected_cash_cents"]),
        "expected_cash_cents": totals["expected_cash_cents"],
        "counted_cash": (None if counted is None else format_money(int(counted))),
        "variance": (None if variance is None else format_money(int(variance))),
        "variance_cents": variance,
        "variance_note": row["variance_note"],
        "notes": row["notes"],
        "warnings": warnings,
        "entries": [
            {
                "id": int(e["id"]),
                "kind": e["kind"],
                "tender": e["tender"],
                "amount": format_money(int(e["amount_cents"])),
                "amount_cents": int(e["amount_cents"]),
                "giftcard": e["giftcard_code"],
                "reference": e["reference"],
                "note": e["note"],
                "actor": e["actor"],
                "on": e["created_on"],
                "lines": _lines(store, int(e["id"])),
            }
            for e in _entries(store, int(row["id"]))
        ],
    }


def _lines(store: Store, entry_id: int) -> list[dict[str, Any]]:
    return [
        {
            "item": r["item"],
            "quantity": int(r["quantity"]),
            "unit_price": format_money(int(r["unit_price_cents"])),
            "line_total": format_money(int(r["line_total_cents"])),
            "line_total_cents": int(r["line_total_cents"]),
        }
        for r in store.all(
            "SELECT * FROM till_sale_lines WHERE entry_id = ? ORDER BY id",
            (entry_id,),
        )
    ]


def _parse_lines(
    raw_lines: list[str] | None, amount: int
) -> list[tuple[str, int, int]]:
    """Parse ``item:quantity:unit-price`` lines; must sum to amount."""
    lines: list[tuple[str, int, int]] = []
    for raw in raw_lines or []:
        parts = raw.rsplit(":", 2)
        if len(parts) != 3:
            raise ValidationError(
                f"line {raw!r} must look like item:quantity:unit-price"
            )
        item = require_text(parts[0], "line item")
        try:
            quantity = int(parts[1])
        except ValueError:
            raise ValidationError(
                f"line {raw!r} quantity must be a whole number"
            ) from None
        if quantity < 1:
            raise ValidationError(f"line {raw!r} quantity must be at least 1")
        unit = parse_money(parts[2], "line unit price")
        if unit < 0:
            raise ValidationError("line unit price must not be negative")
        lines.append((item, quantity, unit))
    if lines:
        total = sum(qty * unit for _, qty, unit in lines)
        if total != amount:
            raise ValidationError(
                f"sale lines sum to {format_money(total)}, not the"
                f" sale amount {format_money(amount)}"
            )
    return lines


def _summary(view: dict[str, Any]) -> dict[str, Any]:
    return {
        key: view[key]
        for key in (
            "code",
            "location",
            "status",
            "opened_on",
            "closed_on",
            "sales_cents",
            "expected_cash",
            "counted_cash",
            "variance",
            "warnings",
        )
    }


def _audit(
    store: Store, actor: str, action: str, row: sqlite3.Row, **details: Any
) -> None:
    store.audit(
        actor,
        f"till.{action}",
        "till_sessions",
        int(row["id"]),
        {"code": row["code"], **details},
    )


def _on(args: argparse.Namespace) -> date:
    return parse_date(args.on, "on") if getattr(args, "on", None) else date.today()


def open_session(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    code = require_code(args.code)
    location = require_choice(args.location, "location", LOCATIONS)
    float_cents = parse_money(args.float_amount, "float")
    if float_cents < 0:
        raise ValidationError("float must not be negative")
    on = _on(args)
    with store.write(args.actor):
        clash = store.one(
            "SELECT code FROM till_sessions" " WHERE location = ? AND status = 'open'",
            (location,),
        )
        if clash is not None:
            raise TransitionError(
                f"till session {clash['code']} is already open at"
                f" {location}; close it before opening another"
            )
        try:
            store.conn.execute(
                "INSERT INTO till_sessions (code, location,"
                " float_cents, opened_on, notes, actor, created_at)"
                " VALUES (?, ?, ?, ?, ?, ?, ?)",
                (
                    code,
                    location,
                    float_cents,
                    on.isoformat(),
                    optional_text(args.notes),
                    args.actor,
                    now_iso(),
                ),
            )
        except sqlite3.IntegrityError as exc:
            raise conflict_or_validation(
                exc, f"till session {code!r} already exists"
            ) from exc
        _audit(
            store,
            args.actor,
            "open",
            get_session(store, code),
            location=location,
            float_cents=float_cents,
        )
    return {"session": session_view(store, get_session(store, code))}


def _require_open(row: sqlite3.Row, what: str) -> None:
    if row["status"] != "open":
        raise TransitionError(
            f"till session {row['code']} is closed; {what} is not"
            " allowed -- open a new session"
        )


def _record_entry(
    store: Store,
    session: sqlite3.Row,
    kind: str,
    tender: str,
    amount: int,
    on: date,
    actor: str,
    giftcard_id: int | None = None,
    reference: str = "",
    note: str = "",
) -> int:
    cursor = store.conn.execute(
        "INSERT INTO till_entries (session_id, kind, tender,"
        " amount_cents, giftcard_id, reference, note, actor,"
        " created_on, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?,"
        " ?, ?)",
        (
            session["id"],
            kind,
            tender,
            amount,
            giftcard_id,
            reference,
            note,
            actor,
            on.isoformat(),
            now_iso(),
        ),
    )
    return int(cursor.lastrowid or 0)


def _cash_in_drawer(store: Store, session: sqlite3.Row) -> int:
    return int(_totals(store, session)["expected_cash_cents"])


def _entry(store: Store, args: argparse.Namespace, kind: str) -> dict[str, Any]:
    amount = parse_money(args.amount, "amount")
    if amount <= 0:
        raise ValidationError("amount must be positive")
    on = _on(args)
    if kind in ("payout", "payin"):
        tender = "cash"
    else:
        tender = require_choice(args.tender, "tender", TENDERS)
    raw_lines = getattr(args, "line", None)
    if raw_lines and kind != "sale":
        raise ValidationError("--line only applies to sales")
    lines = _parse_lines(raw_lines, amount) if kind == "sale" else []
    with store.write(args.actor):
        session = get_session(store, args.code)
        _require_open(session, kind)
        if on < date.fromisoformat(session["opened_on"]):
            raise ValidationError(
                f"{kind} date {on.isoformat()} is before the session"
                f" opened ({session['opened_on']})"
            )
        if kind in ("refund", "payout") and tender == "cash":
            drawer = _cash_in_drawer(store, session)
            if amount > drawer:
                raise InsufficientError(
                    f"drawer holds {format_money(drawer)} cash;"
                    f" cannot pay out {format_money(amount)}"
                )
        if kind == "refund" and tender in ("card", "giftcard"):
            totals = _totals(store, session)
            net = totals["sales"][tender] - totals["refunds"][tender]
            if amount > net:
                raise ValidationError(
                    f"{tender} refunds in this session cannot exceed"
                    f" its {tender} sales ({format_money(net)} net)"
                )
        giftcard_id = None
        if tender == "giftcard":
            if not args.giftcard:
                raise ValidationError("--giftcard is required for giftcard tender")
            card = giftcards.get_card(store, args.giftcard)
            giftcard_id = int(card["id"])
            if kind == "sale":
                giftcards.redeem_amount(
                    store,
                    card,
                    amount,
                    on,
                    args.actor,
                    reference=f"till {session['code']}",
                )
            else:
                giftcards.refund_amount(
                    store,
                    card,
                    amount,
                    on,
                    args.actor,
                    reference=f"till {session['code']}",
                )
        elif getattr(args, "giftcard", None):
            raise ValidationError("--giftcard only applies to giftcard tender")
        entry_id = _record_entry(
            store,
            session,
            kind,
            tender,
            amount,
            on,
            args.actor,
            giftcard_id=giftcard_id,
            reference=optional_text(getattr(args, "ref", None), max_len=200),
            note=optional_text(getattr(args, "note", None)),
        )
        for item, quantity, unit in lines:
            store.conn.execute(
                "INSERT INTO till_sale_lines (entry_id, item, quantity,"
                " unit_price_cents, line_total_cents)"
                " VALUES (?, ?, ?, ?, ?)",
                (entry_id, item, quantity, unit, quantity * unit),
            )
        _audit(
            store,
            args.actor,
            kind,
            session,
            tender=tender,
            amount_cents=amount,
        )
    return {"session": session_view(store, get_session(store, args.code))}


def sale(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    return _entry(store, args, "sale")


def refund(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    return _entry(store, args, "refund")


def payout(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    return _entry(store, args, "payout")


def payin(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    return _entry(store, args, "payin")


def close_session(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    counted = parse_money(args.counted, "counted")
    if counted < 0:
        raise ValidationError("counted must not be negative")
    on = _on(args)
    with store.write(args.actor):
        session = get_session(store, args.code)
        _require_open(session, "closing")
        expected = _cash_in_drawer(store, session)
        variance = counted - expected
        note = optional_text(args.variance_note)
        if abs(variance) > VARIANCE_TOLERANCE_CENTS and not note:
            raise ValidationError(
                f"counted {format_money(counted)} against expected"
                f" {format_money(expected)} is a"
                f" {format_money(variance)} variance; explain it"
                " with --variance-note"
            )
        store.conn.execute(
            "UPDATE till_sessions SET status = 'closed',"
            " closed_on = ?, counted_cash_cents = ?,"
            " variance_cents = ?, variance_note = ? WHERE id = ?",
            (on.isoformat(), counted, variance, note, session["id"]),
        )
        _audit(
            store,
            args.actor,
            "close",
            session,
            counted_cents=counted,
            expected_cents=expected,
            variance_cents=variance,
        )
    return {"session": session_view(store, get_session(store, args.code))}


def show_session(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    return {"session": session_view(store, get_session(store, args.code))}


def list_sessions(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    sql = "SELECT * FROM till_sessions WHERE 1 = 1"
    params: list[Any] = []
    if args.location:
        sql += " AND location = ?"
        params.append(require_choice(args.location, "location", LOCATIONS))
    if args.status:
        sql += " AND status = ?"
        params.append(require_choice(args.status, "status", ("open", "closed")))
    rows = store.all(sql + " ORDER BY opened_on, code", tuple(params))
    views = [_summary(session_view(store, row)) for row in rows]
    return {"sessions": views, "count": len(views)}


def till_report(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    rows = store.all("SELECT * FROM till_sessions ORDER BY opened_on, code")
    views = [session_view(store, row) for row in rows]
    by_location: dict[str, dict[str, Any]] = {}
    for view in views:
        bucket = by_location.setdefault(
            view["location"],
            {"sessions": 0, "sales_cents": 0, "variance_cents": 0},
        )
        bucket["sessions"] += 1
        bucket["sales_cents"] += int(view["sales_cents"])
        bucket["variance_cents"] += int(view["variance_cents"] or 0)
    for bucket in by_location.values():
        bucket["sales"] = format_money(bucket["sales_cents"])
        bucket["variance"] = format_money(bucket["variance_cents"])
    open_sessions = [v["code"] for v in views if v["status"] == "open"]
    return {
        "sessions": [_summary(view) for view in views],
        "session_count": len(views),
        "open_sessions": open_sessions,
        "by_location": by_location,
        "total_sales": format_money(sum(int(v["sales_cents"]) for v in views)),
        "total_refunds": format_money(sum(int(v["refunds_cents"]) for v in views)),
        "total_variance": format_money(
            sum(int(v["variance_cents"] or 0) for v in views)
        ),
    }


def till_day(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    """One day's takings across every location, by tender."""
    on = _on(args)
    rows = store.all(
        "SELECT e.*, s.code AS session_code, s.location"
        " FROM till_entries e JOIN till_sessions s ON s.id = e.session_id"
        " WHERE e.created_on = ? ORDER BY s.location, e.id",
        (on.isoformat(),),
    )

    def total(kind: str, tender: str | None = None) -> int:
        return sum(
            int(r["amount_cents"])
            for r in rows
            if r["kind"] == kind and (tender is None or r["tender"] == tender)
        )

    items: dict[str, dict[str, int]] = {}
    for r in store.all(
        "SELECT l.item, SUM(l.quantity) AS qty,"
        " SUM(l.line_total_cents) AS cents FROM till_sale_lines l"
        " JOIN till_entries e ON e.id = l.entry_id"
        " WHERE e.created_on = ? GROUP BY l.item ORDER BY cents DESC",
        (on.isoformat(),),
    ):
        items[str(r["item"])] = {
            "quantity": int(r["qty"]),
            "total_cents": int(r["cents"]),
        }
    sales = {t: total("sale", t) for t in TENDERS}
    refunds = {t: total("refund", t) for t in TENDERS}
    return {
        "on": on.isoformat(),
        "entries": len(rows),
        "sessions": sorted({str(r["session_code"]) for r in rows}),
        "sales_by_tender": {t: format_money(c) for t, c in sales.items()},
        "sales_cents": sum(sales.values()),
        "refunds_by_tender": {t: format_money(c) for t, c in refunds.items()},
        "refunds_cents": sum(refunds.values()),
        "net_takings": format_money(sum(sales.values()) - sum(refunds.values())),
        "payouts": format_money(total("payout")),
        "payins": format_money(total("payin")),
        "items_sold": items,
    }


def register(sub: argparse._SubParsersAction[Any]) -> None:
    till = sub.add_parser(
        "till", help="cellar-door till sessions and cash-up"
    ).add_subparsers(dest="till_command", required=True)

    p = till.add_parser("open", help="open a session with a float")
    p.add_argument("code")
    p.add_argument("--location", default="cellar_door", choices=LOCATIONS)
    p.add_argument("--float", dest="float_amount", required=True)
    p.add_argument("--on")
    p.add_argument("--notes")
    p.set_defaults(handler=open_session)

    for name, handler, help_text in (
        ("sale", sale, "record a sale by tender"),
        ("refund", refund, "record a refund by tender"),
    ):
        p = till.add_parser(name, help=help_text)
        p.add_argument("code")
        p.add_argument("--amount", required=True)
        p.add_argument("--tender", default="cash", choices=TENDERS)
        p.add_argument("--giftcard", help="card code for giftcard tender")
        if name == "sale":
            p.add_argument(
                "--line",
                action="append",
                help="itemised line item:quantity:unit-price (repeatable)",
            )
        p.add_argument("--on")
        p.add_argument("--ref")
        p.add_argument("--note")
        p.set_defaults(handler=handler)

    for name, handler, help_text in (
        ("payout", payout, "petty-cash payout from the drawer"),
        ("payin", payin, "cash paid into the drawer"),
    ):
        p = till.add_parser(name, help=help_text)
        p.add_argument("code")
        p.add_argument("--amount", required=True)
        p.add_argument("--on")
        p.add_argument("--ref")
        p.add_argument("--note")
        p.set_defaults(handler=handler)

    p = till.add_parser("close", help="count the drawer and close")
    p.add_argument("code")
    p.add_argument("--counted", required=True)
    p.add_argument("--on")
    p.add_argument("--variance-note")
    p.set_defaults(handler=close_session)

    p = till.add_parser("show", help="show a session and its entries")
    p.add_argument("code")
    p.set_defaults(handler=show_session)

    p = till.add_parser("list", help="list sessions")
    p.add_argument("--location", choices=LOCATIONS)
    p.add_argument("--status", choices=("open", "closed"))
    p.set_defaults(handler=list_sessions)

    p = till.add_parser("report", help="sales and variance by location")
    p.set_defaults(handler=till_report)

    p = till.add_parser("day", help="one day's takings by tender")
    p.add_argument("--on")
    p.set_defaults(handler=till_day)
