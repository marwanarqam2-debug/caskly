"""Wine shows and competitions: entries, sample bottles and medals.

A show is a dated competition with an entry deadline, a judging
date, a per-entry fee and a fixed number of sample bottles every
entry must ship. Entries point at finished stock, so the wine being
judged is traceable to its bottling run and lot. Entering is gated
on the deadline and on the show still being open; one live entry per
stock line per class stops the same wine being entered twice in one
class (entering it in a second class is legitimate and allowed).

Shipping the samples is where stock moves: bottles come out of loose
bottles first and whole cases are broken open for the rest, never
touching cases reserved for sales. A fee must be paid in full (or
explicitly waived with a reason) before samples ship, because shows
do not judge unpaid entries. Withdrawing is free before shipping
and impossible after it -- the bottles are gone.

Judging records a score out of 100 once the judging date has
arrived; the medal is derived from the show's own thresholds
(gold/silver/bronze, configurable per show) rather than typed in, so
a medal can never disagree with its score. A trophy can only be
awarded to a gold-medal entry. The report totals fees paid and
outstanding, medal counts and strike rate, best scores, and the
shows whose deadlines are approaching with unpaid or unshipped
entries still open.
"""

from __future__ import annotations

import argparse
import sqlite3
from datetime import date
from typing import Any

from caskly.errors import (
    InsufficientError,
    NotFoundError,
    TransitionError,
    ValidationError,
    conflict_or_validation,
)
from caskly.stock import get_stock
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

SHOW_STATUSES = ("open", "closed", "judged", "cancelled")
ENTRY_STATUSES = ("entered", "shipped", "judged", "withdrawn")
MEDALS = ("gold", "silver", "bronze", "none")
# A deadline this close with open entries is worth flagging.
DEADLINE_WARN_DAYS = 14


def medal_for(score_x10: int, show: sqlite3.Row) -> str:
    """Derive the medal from a score and the show's thresholds."""
    if score_x10 >= int(show["gold_x10"]):
        return "gold"
    if score_x10 >= int(show["silver_x10"]):
        return "silver"
    if score_x10 >= int(show["bronze_x10"]):
        return "bronze"
    return "none"


def get_show(store: Store, ref: str) -> sqlite3.Row:
    """Resolve a show by code (case-insensitive) or numeric id."""
    row = store.one(
        "SELECT * FROM wine_shows WHERE code = ? COLLATE NOCASE OR id = ?",
        (ref, int(ref) if ref.isdigit() else -1),
    )
    if row is None:
        raise NotFoundError(f"no wine show {ref!r}")
    return row


def _entries(store: Store, show_id: int) -> list[sqlite3.Row]:
    return store.all(
        "SELECT e.*, s.code AS stock_code, l.code AS lot_code,"
        " l.vintage AS lot_vintage, l.style AS lot_style"
        " FROM show_entries e"
        " JOIN finished_stock s ON s.id = e.stock_id"
        " JOIN wine_lots l ON l.id = s.lot_id"
        " WHERE e.show_id = ? ORDER BY e.id",
        (show_id,),
    )


def _entry_view(row: sqlite3.Row, show: sqlite3.Row) -> dict[str, Any]:
    view = row_dict(row) or {}
    fee = int(view["fee_cents"])
    paid = int(view["fee_paid_cents"])
    view["fee"] = format_money(fee)
    view["fee_paid"] = format_money(paid)
    view["fee_outstanding_cents"] = max(0, fee - paid)
    view["fee_outstanding"] = format_money(max(0, fee - paid))
    view["fee_waived"] = bool(view["fee_waived"])
    view["trophy"] = bool(view["trophy"])
    if view["score_x10"] is not None:
        view["score"] = format_scaled(int(view["score_x10"]), 10)
        view["medal"] = medal_for(int(view["score_x10"]), show)
    else:
        view["score"] = None
        view["medal"] = None
    return view


def show_view(
    store: Store, show: sqlite3.Row, *, as_of: date | None = None
) -> dict[str, Any]:
    view = row_dict(show) or {}
    as_of = as_of or date.today()
    entries = [_entry_view(row, show) for row in _entries(store, int(show["id"]))]
    live = [e for e in entries if e["status"] != "withdrawn"]
    judged = [e for e in entries if e["status"] == "judged"]
    view["entry_fee"] = format_money(int(show["entry_fee_cents"]))
    for medal in ("gold", "silver", "bronze"):
        view[f"{medal}_x10"] = int(show[f"{medal}_x10"])
        view[f"{medal}_threshold"] = format_scaled(int(show[f"{medal}_x10"]), 10)
    view["entries"] = entries
    view["entry_count"] = len(live)
    view["shipped_count"] = sum(1 for e in live if e["status"] in ("shipped", "judged"))
    view["judged_count"] = len(judged)
    view["medals"] = {
        medal: sum(1 for e in judged if e["medal"] == medal)
        for medal in ("gold", "silver", "bronze", "none")
    }
    view["trophies"] = sum(1 for e in judged if e["trophy"])
    view["fees_cents"] = sum(int(e["fee_cents"]) for e in live)
    view["fees_paid_cents"] = sum(int(e["fee_paid_cents"]) for e in live)
    view["fees_outstanding_cents"] = sum(
        int(e["fee_outstanding_cents"]) for e in live if not e["fee_waived"]
    )
    view["fees"] = format_money(view["fees_cents"])
    view["fees_outstanding"] = format_money(view["fees_outstanding_cents"])
    deadline = parse_date(str(show["entry_deadline"]))
    view["days_to_deadline"] = (deadline - as_of).days
    warnings: list[str] = []
    if show["status"] == "open":
        if view["days_to_deadline"] < 0:
            warnings.append(
                f"entry deadline {show['entry_deadline']} has passed"
                " but the show is still open"
            )
        elif view["days_to_deadline"] <= DEADLINE_WARN_DAYS:
            unshipped = sum(1 for e in live if e["status"] == "entered")
            if unshipped:
                warnings.append(
                    f"entry deadline in {view['days_to_deadline']} days"
                    f" with {unshipped} entr"
                    f"{'y' if unshipped == 1 else 'ies'} not yet shipped"
                )
        unpaid = [
            e
            for e in live
            if int(e["fee_outstanding_cents"]) > 0 and not e["fee_waived"]
        ]
        if unpaid:
            warnings.append(
                f"{len(unpaid)} entr{'y' if len(unpaid) == 1 else 'ies'}"
                f" with {view['fees_outstanding']} of fees outstanding;"
                " samples cannot ship until paid or waived"
            )
    view["warnings"] = warnings
    return view


def _summary(view: dict[str, Any]) -> dict[str, Any]:
    return {
        "code": view["code"],
        "name": view["name"],
        "region": view["region"],
        "status": view["status"],
        "entry_deadline": view["entry_deadline"],
        "judging_on": view["judging_on"],
        "entry_fee": view["entry_fee"],
        "bottles_required": view["bottles_required"],
        "entry_count": view["entry_count"],
        "judged_count": view["judged_count"],
        "medals": view["medals"],
        "fees_outstanding": view["fees_outstanding"],
        "warnings": view["warnings"],
    }


def _audit(
    store: Store, actor: str, action: str, show: sqlite3.Row, **details: Any
) -> None:
    store.audit(
        actor,
        f"show.{action}",
        "wine_shows",
        int(show["id"]),
        {"code": show["code"], **details},
    )


def _threshold(value: str | None, field: str, default: int) -> int:
    if value is None:
        return default
    return parse_scaled(value, field, 10, minimum=0, maximum=1000)


def add_show(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    code = require_code(args.code)
    name = require_text(args.name, "name", max_len=200)
    deadline = parse_date(args.entry_deadline, "entry-deadline")
    judging = parse_date(args.judging_on, "judging-on")
    if judging < deadline:
        raise ValidationError("judging-on must not be before the entry deadline")
    results = parse_date(args.results_on, "results-on") if args.results_on else None
    if results is not None and results < judging:
        raise ValidationError("results-on must not be before judging-on")
    fee_cents = parse_money(args.entry_fee, "entry-fee") if args.entry_fee else 0
    if fee_cents < 0:
        raise ValidationError("entry-fee must not be negative")
    bottles = require_int(args.bottles, "bottles", minimum=1, maximum=48)
    gold = _threshold(args.gold, "gold", 950)
    silver = _threshold(args.silver, "silver", 900)
    bronze = _threshold(args.bronze, "bronze", 850)
    if not gold > silver > bronze:
        raise ValidationError(
            "medal thresholds must descend: gold above silver above bronze"
        )
    with store.write(args.actor):
        try:
            store.conn.execute(
                "INSERT INTO wine_shows (code, name, region,"
                " entry_deadline, judging_on, results_on,"
                " entry_fee_cents, bottles_required, gold_x10,"
                " silver_x10, bronze_x10, notes, created_at)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    code,
                    name,
                    optional_text(args.region, max_len=200),
                    deadline.isoformat(),
                    judging.isoformat(),
                    results.isoformat() if results else None,
                    fee_cents,
                    bottles,
                    gold,
                    silver,
                    bronze,
                    optional_text(args.notes),
                    now_iso(),
                ),
            )
        except sqlite3.IntegrityError as exc:
            raise conflict_or_validation(
                exc, f"wine show {code!r} already exists"
            ) from exc
        _audit(store, args.actor, "add", get_show(store, code), name=name)
    return {"show": show_view(store, get_show(store, code))}


def list_shows(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    sql = "SELECT * FROM wine_shows WHERE 1 = 1"
    params: list[Any] = []
    if args.status:
        sql += " AND status = ?"
        params.append(require_choice(args.status, "status", SHOW_STATUSES))
    rows = store.all(sql + " ORDER BY entry_deadline, code", tuple(params))
    views = [_summary(show_view(store, row)) for row in rows]
    return {"shows": views, "count": len(views)}


def show_show(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    as_of = parse_date(args.as_of, "as-of") if args.as_of else None
    return {"show": show_view(store, get_show(store, args.code), as_of=as_of)}


def _get_entry(store: Store, show: sqlite3.Row, entry_id: int) -> sqlite3.Row:
    row = store.one(
        "SELECT e.*, s.code AS stock_code, l.code AS lot_code,"
        " l.vintage AS lot_vintage, l.style AS lot_style"
        " FROM show_entries e"
        " JOIN finished_stock s ON s.id = e.stock_id"
        " JOIN wine_lots l ON l.id = s.lot_id"
        " WHERE e.id = ? AND e.show_id = ?",
        (entry_id, int(show["id"])),
    )
    if row is None:
        raise NotFoundError(f"no entry {entry_id} in show {show['code']!r}")
    return row


def enter_show(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    show = get_show(store, args.code)
    if show["status"] != "open":
        raise TransitionError(
            f"show {show['code']} is {show['status']}; entries are closed"
        )
    on = parse_date(args.on, "on") if args.on else date.today()
    if on > parse_date(str(show["entry_deadline"])):
        raise TransitionError(
            f"entry deadline {show['entry_deadline']} has passed;"
            f" {show['code']} no longer accepts entries"
        )
    stock = get_stock(store, args.stock)
    class_name = require_text(args.class_name, "class", max_len=200)
    duplicate = store.one(
        "SELECT id FROM show_entries WHERE show_id = ? AND stock_id = ?"
        " AND class_name = ? COLLATE NOCASE AND status != 'withdrawn'",
        (int(show["id"]), int(stock["id"]), class_name),
    )
    if duplicate is not None:
        raise TransitionError(
            f"stock {stock['code']} is already entered in class"
            f" {class_name!r} at {show['code']} (entry {duplicate[0]})"
        )
    with store.write(args.actor):
        cursor = store.conn.execute(
            "INSERT INTO show_entries (show_id, stock_id, class_name,"
            " entered_on, fee_cents, notes, created_at)"
            " VALUES (?, ?, ?, ?, ?, ?, ?)",
            (
                int(show["id"]),
                int(stock["id"]),
                class_name,
                on.isoformat(),
                int(show["entry_fee_cents"]),
                optional_text(args.notes),
                now_iso(),
            ),
        )
        entry_id = int(cursor.lastrowid or 0)
        _audit(
            store,
            args.actor,
            "enter",
            show,
            entry=entry_id,
            stock=stock["code"],
            class_name=class_name,
        )
    entry = _entry_view(_get_entry(store, show, entry_id), show)
    return {"show": show["code"], "entry": entry}


def pay_fee(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    show = get_show(store, args.code)
    entry = _get_entry(store, show, args.entry)
    if entry["status"] == "withdrawn":
        raise TransitionError(f"entry {entry['id']} is withdrawn")
    if entry["fee_waived"]:
        raise TransitionError(f"entry {entry['id']} fee was waived")
    amount = parse_money(args.amount, "amount")
    if amount <= 0:
        raise ValidationError("amount must be positive")
    outstanding = int(entry["fee_cents"]) - int(entry["fee_paid_cents"])
    if outstanding <= 0:
        raise TransitionError(f"entry {entry['id']} fee is already paid")
    if amount > outstanding:
        raise ValidationError(
            f"amount {format_money(amount)} exceeds the outstanding"
            f" fee {format_money(outstanding)}"
        )
    with store.write(args.actor):
        store.conn.execute(
            "UPDATE show_entries SET fee_paid_cents = fee_paid_cents + ?"
            " WHERE id = ?",
            (amount, int(entry["id"])),
        )
        _audit(
            store,
            args.actor,
            "pay",
            show,
            entry=int(entry["id"]),
            amount_cents=amount,
        )
    return {
        "show": show["code"],
        "entry": _entry_view(_get_entry(store, show, int(entry["id"])), show),
    }


def waive_fee(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    show = get_show(store, args.code)
    entry = _get_entry(store, show, args.entry)
    if entry["status"] == "withdrawn":
        raise TransitionError(f"entry {entry['id']} is withdrawn")
    if int(entry["fee_paid_cents"]) > 0:
        raise TransitionError(
            f"entry {entry['id']} already has fee payments;"
            " a waiver cannot rewrite them"
        )
    reason = require_text(args.reason, "reason", max_len=500)
    with store.write(args.actor):
        store.conn.execute(
            "UPDATE show_entries SET fee_waived = 1, waive_reason = ?" " WHERE id = ?",
            (reason, int(entry["id"])),
        )
        _audit(store, args.actor, "waive", show, entry=int(entry["id"]), reason=reason)
    return {
        "show": show["code"],
        "entry": _entry_view(_get_entry(store, show, int(entry["id"])), show),
    }


def ship_entry(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    show = get_show(store, args.code)
    entry = _get_entry(store, show, args.entry)
    if entry["status"] != "entered":
        raise TransitionError(
            f"entry {entry['id']} is {entry['status']};" " only an entered entry ships"
        )
    outstanding = int(entry["fee_cents"]) - int(entry["fee_paid_cents"])
    if outstanding > 0 and not entry["fee_waived"]:
        raise TransitionError(
            f"entry {entry['id']} still owes {format_money(outstanding)}"
            " of its fee; pay or waive it before shipping samples"
        )
    on = parse_date(args.on, "on") if args.on else date.today()
    if on < parse_date(str(entry["entered_on"])):
        raise ValidationError("ship date must not be before the entry date")
    bottles = int(show["bottles_required"])
    with store.write(args.actor):
        stock = store.one(
            "SELECT * FROM finished_stock WHERE id = ?",
            (int(entry["stock_id"]),),
        )
        if stock is None:  # pragma: no cover - FK guarantees the line
            raise NotFoundError("entry stock line is missing")
        per_case = int(stock["bottles_per_case"])
        loose = int(stock["loose_bottles"])
        available_cases = int(stock["cases_on_hand"]) - int(stock["cases_reserved"])
        available_bottles = loose + available_cases * per_case
        if bottles > available_bottles:
            raise InsufficientError(
                f"stock {stock['code']} has {available_bottles} bottles"
                f" available ({loose} loose, {available_cases} unreserved"
                f" cases); {bottles} sample bottles are required"
            )
        from_loose = min(loose, bottles)
        rest = bottles - from_loose
        cases_broken = -(-rest // per_case) if rest else 0
        new_loose = loose - from_loose + cases_broken * per_case - rest
        store.conn.execute(
            "UPDATE finished_stock SET loose_bottles = ?,"
            " cases_on_hand = cases_on_hand - ? WHERE id = ?",
            (new_loose, cases_broken, int(stock["id"])),
        )
        store.conn.execute(
            "UPDATE show_entries SET status = 'shipped', shipped_on = ?,"
            " bottles_sent = ? WHERE id = ?",
            (on.isoformat(), bottles, int(entry["id"])),
        )
        _audit(
            store,
            args.actor,
            "ship",
            show,
            entry=int(entry["id"]),
            bottles=bottles,
            cases_broken=cases_broken,
        )
    return {
        "show": show["code"],
        "entry": _entry_view(_get_entry(store, show, int(entry["id"])), show),
    }


def withdraw_entry(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    show = get_show(store, args.code)
    entry = _get_entry(store, show, args.entry)
    if entry["status"] != "entered":
        raise TransitionError(
            f"entry {entry['id']} is {entry['status']};"
            " only an unshipped entry can be withdrawn"
        )
    reason = optional_text(args.reason, max_len=500)
    with store.write(args.actor):
        store.conn.execute(
            "UPDATE show_entries SET status = 'withdrawn',"
            " withdraw_reason = ? WHERE id = ?",
            (reason, int(entry["id"])),
        )
        _audit(
            store, args.actor, "withdraw", show, entry=int(entry["id"]), reason=reason
        )
    return {
        "show": show["code"],
        "entry": _entry_view(_get_entry(store, show, int(entry["id"])), show),
    }


def judge_entry(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    show = get_show(store, args.code)
    entry = _get_entry(store, show, args.entry)
    if entry["status"] != "shipped":
        raise TransitionError(
            f"entry {entry['id']} is {entry['status']};"
            " only a shipped entry can be judged"
        )
    on = parse_date(args.on, "on") if args.on else date.today()
    if on < parse_date(str(show["judging_on"])):
        raise TransitionError(
            f"show {show['code']} is judged on {show['judging_on']};"
            " results cannot be recorded before then"
        )
    score_x10 = parse_scaled(args.score, "score", 10, minimum=0, maximum=1000)
    medal = medal_for(score_x10, show)
    if args.trophy and medal != "gold":
        raise ValidationError(
            f"a trophy needs a gold medal; score"
            f" {format_scaled(score_x10, 10)} earns {medal}"
        )
    with store.write(args.actor):
        store.conn.execute(
            "UPDATE show_entries SET status = 'judged', judged_on = ?,"
            " score_x10 = ?, trophy = ?, judge_notes = ? WHERE id = ?",
            (
                on.isoformat(),
                score_x10,
                1 if args.trophy else 0,
                optional_text(args.notes),
                int(entry["id"]),
            ),
        )
        remaining = int(
            store.scalar(
                "SELECT COUNT(*) FROM show_entries WHERE show_id = ?"
                " AND status = 'shipped'",
                (int(show["id"]),),
            )
            or 0
        )
        if remaining == 0:
            store.conn.execute(
                "UPDATE wine_shows SET status = 'judged' WHERE id = ?",
                (int(show["id"]),),
            )
        _audit(
            store,
            args.actor,
            "judge",
            show,
            entry=int(entry["id"]),
            score=format_scaled(score_x10, 10),
            medal=medal,
            trophy=bool(args.trophy),
        )
    return {
        "show": show["code"],
        "entry": _entry_view(_get_entry(store, show, int(entry["id"])), show),
    }


def close_show(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    show = get_show(store, args.code)
    if show["status"] != "open":
        raise TransitionError(f"show {show['code']} is already {show['status']}")
    with store.write(args.actor):
        store.conn.execute(
            "UPDATE wine_shows SET status = 'closed' WHERE id = ?",
            (int(show["id"]),),
        )
        _audit(store, args.actor, "close", show)
    return {"show": show_view(store, get_show(store, args.code))}


def cancel_show(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    show = get_show(store, args.code)
    if show["status"] == "judged":
        raise TransitionError(
            f"show {show['code']} has been judged and cannot be cancelled"
        )
    if show["status"] == "cancelled":
        raise TransitionError(f"show {show['code']} is already cancelled")
    shipped = int(
        store.scalar(
            "SELECT COUNT(*) FROM show_entries WHERE show_id = ?"
            " AND status IN ('shipped', 'judged')",
            (int(show["id"]),),
        )
        or 0
    )
    if shipped:
        raise TransitionError(
            f"show {show['code']} has {shipped} shipped entr"
            f"{'y' if shipped == 1 else 'ies'}; samples are already gone"
        )
    reason = require_text(args.reason, "reason", max_len=500)
    with store.write(args.actor):
        store.conn.execute(
            "UPDATE wine_shows SET status = 'cancelled',"
            " cancel_reason = ? WHERE id = ?",
            (reason, int(show["id"])),
        )
        _audit(store, args.actor, "cancel", show, reason=reason)
    return {"show": show_view(store, get_show(store, args.code))}


def shows_report(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    as_of = parse_date(args.as_of, "as-of") if args.as_of else date.today()
    rows = store.all("SELECT * FROM wine_shows ORDER BY entry_deadline, code")
    views = [show_view(store, row, as_of=as_of) for row in rows]
    judged_entries: list[dict[str, Any]] = []
    for view in views:
        for entry in view["entries"]:
            if entry["status"] == "judged":
                judged_entries.append({**entry, "show": view["code"]})
    medals = {
        medal: sum(1 for e in judged_entries if e["medal"] == medal)
        for medal in ("gold", "silver", "bronze", "none")
    }
    medal_count = medals["gold"] + medals["silver"] + medals["bronze"]
    best = sorted(
        judged_entries,
        key=lambda e: int(e["score_x10"] or 0),
        reverse=True,
    )[:10]
    upcoming = [
        {
            "code": view["code"],
            "name": view["name"],
            "entry_deadline": view["entry_deadline"],
            "days_to_deadline": view["days_to_deadline"],
            "entry_count": view["entry_count"],
            "fees_outstanding": view["fees_outstanding"],
        }
        for view in views
        if view["status"] == "open" and int(view["days_to_deadline"]) >= 0
    ]
    return {
        "as_of": as_of.isoformat(),
        "shows": [_summary(view) for view in views],
        "show_count": len(views),
        "entries": sum(int(view["entry_count"]) for view in views),
        "judged": len(judged_entries),
        "medals": medals,
        "trophies": sum(1 for e in judged_entries if e["trophy"]),
        "medal_rate_pct": percent(medal_count, len(judged_entries)),
        "gold_rate_pct": percent(medals["gold"], len(judged_entries)),
        "fees_cents": sum(int(view["fees_cents"]) for view in views),
        "fees_paid_cents": sum(int(view["fees_paid_cents"]) for view in views),
        "fees_outstanding_cents": sum(
            int(view["fees_outstanding_cents"]) for view in views
        ),
        "fees": format_money(sum(int(view["fees_cents"]) for view in views)),
        "fees_outstanding": format_money(
            sum(int(view["fees_outstanding_cents"]) for view in views)
        ),
        "best_scores": [
            {
                "show": entry["show"],
                "stock_code": entry["stock_code"],
                "lot_code": entry["lot_code"],
                "vintage": entry["lot_vintage"],
                "class_name": entry["class_name"],
                "score": entry["score"],
                "medal": entry["medal"],
                "trophy": entry["trophy"],
            }
            for entry in best
        ],
        "upcoming_deadlines": upcoming,
        "warnings": [
            f"{view['code']}: {warning}"
            for view in views
            for warning in view["warnings"]
        ],
    }


def register(sub: argparse._SubParsersAction[Any]) -> None:
    show = sub.add_parser("show", help="wine shows, entries and medals").add_subparsers(
        dest="show_command", required=True
    )
    p = show.add_parser("add", help="register a wine show")
    p.add_argument("code")
    p.add_argument("--name", required=True)
    p.add_argument("--region")
    p.add_argument("--entry-deadline", required=True)
    p.add_argument("--judging-on", required=True)
    p.add_argument("--results-on")
    p.add_argument("--entry-fee", help="fee per entry, e.g. 85")
    p.add_argument(
        "--bottles", type=int, default=4, help="sample bottles required per entry"
    )
    p.add_argument("--gold", help="gold threshold (default 95)")
    p.add_argument("--silver", help="silver threshold (default 90)")
    p.add_argument("--bronze", help="bronze threshold (default 85)")
    p.add_argument("--notes")
    p.set_defaults(handler=add_show)
    p = show.add_parser("list", help="list wine shows")
    p.add_argument("--status", choices=SHOW_STATUSES)
    p.set_defaults(handler=list_shows)
    p = show.add_parser("show", help="show a show and its entries")
    p.add_argument("code")
    p.add_argument("--as-of")
    p.set_defaults(handler=show_show)
    p = show.add_parser("enter", help="enter finished stock in a class")
    p.add_argument("code")
    p.add_argument("--stock", required=True)
    p.add_argument("--class", dest="class_name", required=True)
    p.add_argument("--on", help="entry date (default today)")
    p.add_argument("--notes")
    p.set_defaults(handler=enter_show)
    p = show.add_parser("pay", help="pay (part of) an entry fee")
    p.add_argument("code")
    p.add_argument("--entry", type=int, required=True)
    p.add_argument("--amount", required=True)
    p.set_defaults(handler=pay_fee)
    p = show.add_parser("waive", help="waive an entry fee with a reason")
    p.add_argument("code")
    p.add_argument("--entry", type=int, required=True)
    p.add_argument("--reason", required=True)
    p.set_defaults(handler=waive_fee)
    p = show.add_parser("ship", help="ship sample bottles for an entry")
    p.add_argument("code")
    p.add_argument("--entry", type=int, required=True)
    p.add_argument("--on", help="ship date (default today)")
    p.set_defaults(handler=ship_entry)
    p = show.add_parser("withdraw", help="withdraw an unshipped entry")
    p.add_argument("code")
    p.add_argument("--entry", type=int, required=True)
    p.add_argument("--reason")
    p.set_defaults(handler=withdraw_entry)
    p = show.add_parser("judge", help="record a judging score and medal")
    p.add_argument("code")
    p.add_argument("--entry", type=int, required=True)
    p.add_argument("--score", required=True, help="score out of 100")
    p.add_argument("--trophy", action="store_true")
    p.add_argument("--on", help="judging date (default today)")
    p.add_argument("--notes")
    p.set_defaults(handler=judge_entry)
    p = show.add_parser("close", help="close a show to new entries")
    p.add_argument("code")
    p.set_defaults(handler=close_show)
    p = show.add_parser("cancel", help="cancel a show before shipping")
    p.add_argument("code")
    p.add_argument("--reason", required=True)
    p.set_defaults(handler=cancel_show)
    p = show.add_parser("report", help="medals, fees and deadlines")
    p.add_argument("--as-of")
    p.set_defaults(handler=shows_report)
