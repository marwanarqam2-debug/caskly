"""Compliance returns: excise/production declarations per period.

A return covers a period (monthly, quarterly, annual or custom) and
is *computed* from the records Caskly already holds -- completed
bottling runs and their losses, trade orders and club shipments
dispatched in the period, and bottles opened for tastings -- so the
declaration can never drift from the cellar books. The computed
snapshot is frozen into lines; the filer may record a manually
declared volume per category (what was actually submitted to the
authority) and any variance beyond 5% must be explicitly
acknowledged before filing.

Returns move draft -> filed -> accepted/rejected; a rejected return
can be reopened to draft, and its period stops blocking a fresh
return. Two live returns may never cover overlapping periods, so a
litre cannot be declared twice. Duty is estimated on dispatched
volume (trade + club) at the return's rate per litre, in cents.
"""

from __future__ import annotations

import argparse
import sqlite3
from typing import Any

from caskly.common import litres, parse_litres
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
    now_iso,
    optional_text,
    parse_date,
    parse_money,
    percent,
    require_choice,
    require_code,
)

KINDS = ("monthly", "quarterly", "annual", "custom")
STATUSES = ("draft", "filed", "accepted", "rejected")
CATEGORIES = (
    "bottled",
    "bottling_loss",
    "trade_dispatch",
    "club_dispatch",
    "tasting_pour",
)
DISPATCH_CATEGORIES = ("trade_dispatch", "club_dispatch")
VARIANCE_LIMIT_PCT = 5.0

# Plausible period lengths per kind, in days (inclusive).
_KIND_DAYS = {
    "monthly": (28, 31),
    "quarterly": (89, 92),
    "annual": (365, 366),
    "custom": (1, 3660),
}

_CATEGORY_SQL: dict[str, str] = {
    "bottled": """
        SELECT COALESCE(SUM(actual_bottles * bottle_ml), 0) AS ml,
               COALESCE(SUM(actual_bottles), 0) AS bottles,
               COALESCE(SUM(actual_bottles / bottles_per_case), 0) AS cases,
               COUNT(*) AS sources
        FROM bottling_runs
        WHERE status = 'completed' AND completed_on BETWEEN ? AND ?
    """,
    "bottling_loss": """
        SELECT COALESCE(SUM(loss_ml), 0) AS ml, 0 AS bottles,
               0 AS cases, COUNT(*) AS sources
        FROM bottling_runs
        WHERE status = 'completed' AND completed_on BETWEEN ? AND ?
          AND loss_ml > 0
    """,
    "trade_dispatch": """
        SELECT COALESCE(SUM(l.cases * s.bottles_per_case * s.bottle_ml), 0)
                   AS ml,
               COALESCE(SUM(l.cases * s.bottles_per_case), 0) AS bottles,
               COALESCE(SUM(l.cases), 0) AS cases,
               COUNT(DISTINCT o.id) AS sources
        FROM orders o
        JOIN order_lines l ON l.order_id = o.id
        JOIN finished_stock s ON s.id = l.stock_id
        WHERE o.status IN ('shipped', 'delivered')
          AND o.shipped_on BETWEEN ? AND ?
    """,
    "club_dispatch": """
        SELECT COALESCE(SUM(l.cases * s.bottles_per_case * s.bottle_ml), 0)
                   AS ml,
               COALESCE(SUM(l.cases * s.bottles_per_case), 0) AS bottles,
               COALESCE(SUM(l.cases), 0) AS cases,
               COUNT(DISTINCT sh.id) AS sources
        FROM club_shipments sh
        JOIN club_shipment_lines l ON l.shipment_id = sh.id
        JOIN finished_stock s ON s.id = l.stock_id
        WHERE sh.status = 'shipped' AND sh.shipped_on BETWEEN ? AND ?
    """,
    "tasting_pour": """
        SELECT COALESCE(SUM(w.bottles_opened * s.bottle_ml), 0) AS ml,
               COALESCE(SUM(w.bottles_opened), 0) AS bottles,
               0 AS cases, COUNT(DISTINCT t.id) AS sources
        FROM tastings t
        JOIN tasting_wines w ON w.tasting_id = t.id
        JOIN finished_stock s ON s.id = w.stock_id
        WHERE t.status != 'cancelled' AND t.on_date BETWEEN ? AND ?
    """,
}


def get_return(store: Store, ref: str) -> sqlite3.Row:
    row = store.one(
        "SELECT * FROM compliance_returns" " WHERE code = ? COLLATE NOCASE OR id = ?",
        (ref, int(ref) if ref.isdigit() else -1),
    )
    if row is None:
        raise NotFoundError(f"no compliance return {ref!r}")
    return row


def _lines(store: Store, return_id: int) -> list[sqlite3.Row]:
    return store.all(
        "SELECT * FROM compliance_lines WHERE return_id = ?" " ORDER BY category",
        (return_id,),
    )


def line_view(row: sqlite3.Row) -> dict[str, Any]:
    data = row_dict(row) or {}
    computed_ml = int(data.pop("computed_ml"))
    declared_ml = data.pop("declared_ml")
    data["computed_litres"] = litres(computed_ml)
    data["declared_litres"] = None if declared_ml is None else litres(int(declared_ml))
    if declared_ml is None:
        data["variance_pct"] = None
    elif computed_ml == 0:
        data["variance_pct"] = 100.0 if int(declared_ml) else 0.0
    else:
        data["variance_pct"] = percent(int(declared_ml) - computed_ml, computed_ml)
    data.pop("id", None)
    data.pop("return_id", None)
    data.pop("created_at", None)
    return data


def return_view(store: Store, row: sqlite3.Row) -> dict[str, Any]:
    data = row_dict(row) or {}
    rate = int(data.pop("duty_rate_cents_per_litre"))
    data["duty_rate_per_litre"] = format_money(rate)
    lines = [line_view(line) for line in _lines(store, int(row["id"]))]
    data["lines"] = lines
    dispatched_ml = sum(
        int(line["computed_ml"])
        for line in _lines(store, int(row["id"]))
        if line["category"] in DISPATCH_CATEGORIES
    )
    data["dispatched_litres"] = litres(dispatched_ml)
    # Duty in cents, rounded half-up from millilitres x cents/litre.
    duty_cents = (dispatched_ml * rate + 500) // 1000
    data["duty_estimate"] = format_money(duty_cents)
    data["computed"] = bool(lines)
    return data


def add_return(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    code = require_code(args.code)
    kind = require_choice(args.kind, "kind", KINDS)
    start = parse_date(args.period_from, "from")
    end = parse_date(args.period_to, "to")
    if end < start:
        raise ValidationError("period end is before its start")
    days = (end - start).days + 1
    low, high = _KIND_DAYS[kind]
    if not low <= days <= high:
        raise ValidationError(
            f"a {kind} return covers {low}-{high} days; this period"
            f" is {days} days (use --kind custom for odd periods)"
        )
    rate = 0 if args.duty_rate is None else parse_money(args.duty_rate, "duty-rate")
    if rate < 0:
        raise ValidationError("duty-rate cannot be negative")
    with store.write(args.actor):
        overlap = store.one(
            "SELECT code FROM compliance_returns WHERE status != 'rejected'"
            " AND period_start <= ? AND period_end >= ? LIMIT 1",
            (end.isoformat(), start.isoformat()),
        )
        if overlap is not None:
            raise ConflictError(
                f"period overlaps live return {overlap['code']};"
                " a litre cannot be declared twice"
            )
        try:
            cur = store.conn.execute(
                "INSERT INTO compliance_returns (code, kind, period_start,"
                " period_end, duty_rate_cents_per_litre, notes, created_at)"
                " VALUES (?, ?, ?, ?, ?, ?, ?)",
                (
                    code,
                    kind,
                    start.isoformat(),
                    end.isoformat(),
                    rate,
                    optional_text(args.notes),
                    now_iso(),
                ),
            )
        except sqlite3.IntegrityError as exc:
            raise conflict_or_validation(
                exc, f"compliance return {code} already exists"
            ) from exc
        store.audit(
            args.actor,
            "compliance.add",
            "compliance_return",
            int(cur.lastrowid or 0),
            {
                "code": code,
                "kind": kind,
                "from": start.isoformat(),
                "to": end.isoformat(),
            },
        )
    return {"return": return_view(store, get_return(store, code))}


def compute_return(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    ret = get_return(store, args.code)
    if ret["status"] != "draft":
        raise TransitionError(
            f"return {ret['code']} is {ret['status']}; only a draft"
            " can be (re)computed"
        )
    period = (ret["period_start"], ret["period_end"])
    with store.write(args.actor):
        # Declared volumes survive a recompute: they record what the
        # filer intends to submit, independent of the books.
        declared = {
            line["category"]: line["declared_ml"]
            for line in _lines(store, int(ret["id"]))
        }
        store.conn.execute(
            "DELETE FROM compliance_lines WHERE return_id = ?", (ret["id"],)
        )
        totals: dict[str, int] = {}
        for category in CATEGORIES:
            row = store.one(_CATEGORY_SQL[category], period)
            if row is None:  # aggregate always returns one row
                continue
            totals[category] = int(row["ml"])
            store.conn.execute(
                "INSERT INTO compliance_lines (return_id, category,"
                " computed_ml, declared_ml, bottles, cases, sources,"
                " created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    ret["id"],
                    category,
                    int(row["ml"]),
                    declared.get(category),
                    int(row["bottles"]),
                    int(row["cases"]),
                    int(row["sources"]),
                    now_iso(),
                ),
            )
        store.audit(
            args.actor,
            "compliance.compute",
            "compliance_return",
            int(ret["id"]),
            {"code": ret["code"], "computed_ml": totals},
        )
    return {"return": return_view(store, get_return(store, args.code))}


def declare_line(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    ret = get_return(store, args.code)
    if ret["status"] != "draft":
        raise TransitionError(
            f"return {ret['code']} is {ret['status']}; declared volumes"
            " can only change on a draft"
        )
    category = require_choice(args.category, "category", CATEGORIES)
    declared_ml = parse_litres(args.litres, "litres")
    with store.write(args.actor):
        cur = store.conn.execute(
            "UPDATE compliance_lines SET declared_ml = ?"
            " WHERE return_id = ? AND category = ?",
            (declared_ml, ret["id"], category),
        )
        if cur.rowcount == 0:
            raise ValidationError(
                f"return {ret['code']} has no {category} line yet;"
                " run 'compliance compute' first"
            )
        store.audit(
            args.actor,
            "compliance.declare",
            "compliance_return",
            int(ret["id"]),
            {"code": ret["code"], "category": category, "declared_ml": declared_ml},
        )
    return {"return": return_view(store, get_return(store, args.code))}


def file_return(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    ret = get_return(store, args.code)
    if ret["status"] != "draft":
        raise TransitionError(
            f"return {ret['code']} is {ret['status']}; only a draft" " can be filed"
        )
    filed_on = parse_date(args.on, "on").isoformat() if args.on else None
    if filed_on is not None and filed_on < ret["period_end"]:
        raise ValidationError(
            "a return cannot be filed before its period ends" f" ({ret['period_end']})"
        )
    lines = _lines(store, int(ret["id"]))
    if not lines:
        raise ValidationError(
            f"return {ret['code']} has not been computed;"
            " run 'compliance compute' first"
        )
    offenders = []
    for line in lines:
        view = line_view(line)
        variance = view["variance_pct"]
        if variance is not None and abs(float(variance)) > VARIANCE_LIMIT_PCT:
            offenders.append(f"{line['category']} {variance:+.1f}%")
    if offenders and not args.acknowledge_variance:
        raise ConflictError(
            "declared volumes differ from the books by more than"
            f" {VARIANCE_LIMIT_PCT:.0f}% ({'; '.join(offenders)});"
            " re-run with --acknowledge-variance to file anyway"
        )
    with store.write(args.actor):
        store.conn.execute(
            "UPDATE compliance_returns SET status = 'filed',"
            " filed_on = COALESCE(?, date('now')), reference = ?"
            " WHERE id = ?",
            (filed_on, optional_text(args.reference), ret["id"]),
        )
        store.audit(
            args.actor,
            "compliance.file",
            "compliance_return",
            int(ret["id"]),
            {
                "code": ret["code"],
                "reference": args.reference or "",
                "variance_acknowledged": bool(offenders),
            },
        )
    return {"return": return_view(store, get_return(store, args.code))}


def decide_return(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    ret = get_return(store, args.code)
    target = require_choice(args.status, "status", STATUSES)
    allowed = {
        "accepted": ("filed",),
        "rejected": ("filed",),
        "draft": ("rejected",),
    }
    if target not in allowed or ret["status"] not in allowed[target]:
        raise TransitionError(
            f"return {ret['code']} is {ret['status']}; it cannot" f" become {target}"
        )
    with store.write(args.actor):
        if target == "draft":
            # Reopening must not collide with a replacement return
            # filed for the same period in the meantime.
            overlap = store.one(
                "SELECT code FROM compliance_returns WHERE id != ?"
                " AND status != 'rejected'"
                " AND period_start <= ? AND period_end >= ? LIMIT 1",
                (ret["id"], ret["period_end"], ret["period_start"]),
            )
            if overlap is not None:
                raise ConflictError(
                    f"period is now covered by live return"
                    f" {overlap['code']}; this one stays rejected"
                )
            store.conn.execute(
                "UPDATE compliance_returns SET status = 'draft',"
                " filed_on = NULL, reference = '' WHERE id = ?",
                (ret["id"],),
            )
        else:
            store.conn.execute(
                "UPDATE compliance_returns SET status = ? WHERE id = ?",
                (target, ret["id"]),
            )
        store.audit(
            args.actor,
            "compliance.decide",
            "compliance_return",
            int(ret["id"]),
            {"code": ret["code"], "to": target},
        )
    return {"return": return_view(store, get_return(store, args.code))}


def list_returns(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    sql = "SELECT * FROM compliance_returns WHERE 1 = 1"
    params: list[Any] = []
    if args.status:
        sql += " AND status = ?"
        params.append(require_choice(args.status, "status", STATUSES))
    if args.year:
        sql += " AND substr(period_start, 1, 4) = ?"
        params.append(str(args.year))
    rows = store.all(sql + " ORDER BY period_start, code", tuple(params))
    return {"returns": [return_view(store, row) for row in rows]}


def show_return(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    return {"return": return_view(store, get_return(store, args.code))}


def summary(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    year = None if args.year is None else str(args.year)
    by_status = {
        status: int(
            store.scalar(
                "SELECT COUNT(*) FROM compliance_returns r WHERE"
                " (? IS NULL OR substr(r.period_start, 1, 4) = ?)"
                " AND r.status = ?",
                (year, year, status),
            )
            or 0
        )
        for status in STATUSES
    }
    category_rows = store.all(
        "SELECT l.category AS category, SUM(l.computed_ml) AS ml,"
        " SUM(l.bottles) AS bottles, SUM(l.cases) AS cases"
        " FROM compliance_lines l"
        " JOIN compliance_returns r ON r.id = l.return_id WHERE"
        " (? IS NULL OR substr(r.period_start, 1, 4) = ?)"
        " AND r.status IN ('filed', 'accepted')"
        " GROUP BY l.category ORDER BY l.category",
        (year, year),
    )
    duty_rows = store.all(
        "SELECT r.duty_rate_cents_per_litre AS rate,"
        " SUM(l.computed_ml) AS ml FROM compliance_lines l"
        " JOIN compliance_returns r ON r.id = l.return_id WHERE"
        " (? IS NULL OR substr(r.period_start, 1, 4) = ?)"
        " AND r.status IN ('filed', 'accepted')"
        " AND l.category IN ('trade_dispatch', 'club_dispatch')"
        " GROUP BY r.id, r.duty_rate_cents_per_litre",
        (year, year),
    )
    duty_cents = sum(
        (int(row["ml"]) * int(row["rate"]) + 500) // 1000 for row in duty_rows
    )
    return {
        "year": args.year,
        "returns_by_status": by_status,
        "filed_categories": [
            {
                "category": row["category"],
                "litres": litres(int(row["ml"] or 0)),
                "bottles": int(row["bottles"] or 0),
                "cases": int(row["cases"] or 0),
            }
            for row in category_rows
        ],
        "duty_estimate_filed": format_money(duty_cents),
    }


def register(sub: argparse._SubParsersAction[Any]) -> None:
    comp = sub.add_parser(
        "compliance", help="compliance/excise returns"
    ).add_subparsers(dest="compliance_command", required=True)
    p = comp.add_parser("add", help="open a return for a period")
    p.add_argument("code")
    p.add_argument("--kind", choices=KINDS, default="monthly")
    p.add_argument(
        "--from", dest="period_from", required=True, help="period start YYYY-MM-DD"
    )
    p.add_argument(
        "--to", dest="period_to", required=True, help="period end YYYY-MM-DD"
    )
    p.add_argument("--duty-rate", help="duty per dispatched litre, USD")
    p.add_argument("--notes")
    p.set_defaults(handler=add_return)
    p = comp.add_parser("compute", help="snapshot volumes from the books")
    p.add_argument("code")
    p.set_defaults(handler=compute_return)
    p = comp.add_parser("declare", help="record a declared volume")
    p.add_argument("code")
    p.add_argument("--category", choices=CATEGORIES, required=True)
    p.add_argument("--litres", required=True)
    p.set_defaults(handler=declare_line)
    p = comp.add_parser("file", help="file a computed draft")
    p.add_argument("code")
    p.add_argument("--on", help="filing date YYYY-MM-DD")
    p.add_argument("--reference", help="authority reference")
    p.add_argument(
        "--acknowledge-variance",
        action="store_true",
        help="file despite >5% declared variance",
    )
    p.set_defaults(handler=file_return)
    p = comp.add_parser("decide", help="accept/reject/reopen a return")
    p.add_argument("code")
    p.add_argument("status", choices=("accepted", "rejected", "draft"))
    p.set_defaults(handler=decide_return)
    p = comp.add_parser("list", help="list returns")
    p.add_argument("--status", choices=STATUSES)
    p.add_argument("--year", type=int)
    p.set_defaults(handler=list_returns)
    p = comp.add_parser("show", help="show one return")
    p.add_argument("code")
    p.set_defaults(handler=show_return)
    p = comp.add_parser("summary", help="filed volumes and duty")
    p.add_argument("--year", type=int)
    p.set_defaults(handler=summary)
