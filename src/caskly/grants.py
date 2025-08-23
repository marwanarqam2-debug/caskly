"""Grants: public money with a rate, a ceiling and an audit trail.

A winery grant is not income, it is a contract, and its rules bind
at every step:

* The programme is the contract. Each programme (vineyard
  restructuring, sustainability, export promotion, innovation, rural
  development) caps the intervention rate, caps the grant itself,
  and names the cost categories it will pay for at all -- a
  marketing line on a restructuring grant is not a rounding error,
  it is ineligible.
* The application is arithmetic before it is prose: budget lines in
  eligible categories only, the amount requested no more than the
  rate applied to the eligible budget and no more than the ceiling,
  submitted by the programme deadline.
* Spend is only eligible inside the window: incurred after approval
  (retrospective spend is the classic clawback), against a budgeted
  category, evidenced by an invoice reference used once. Spending
  past a budget line is allowed; claiming past it is not.
* Claims draw the rate on eligible spend not yet claimed, never
  past the approved amount. A final claim closes the project:
  completion by the deadline, most of the eligible budget actually
  spent, and the retention clock starts -- records and the funded
  assets stay for the retention years, or the money comes back.
* Clawback is recorded against what was actually paid, never more.
"""

from __future__ import annotations

import argparse
import sqlite3
from datetime import date
from typing import Any

from caskly.common import by_code, entity_auditor, insert_row, on_date
from caskly.errors import TransitionError, ValidationError, conflict_or_validation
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
    require_text,
)

STATUSES = (
    "draft",
    "submitted",
    "approved",
    "rejected",
    "claiming",
    "closed",
    "withdrawn",
    "clawback",
)
CATEGORIES = (
    "planting",
    "equipment",
    "construction",
    "labour",
    "consultancy",
    "marketing",
    "training",
    "certification",
)
# programme -> (max rate deci-%, ceiling cents, eligible categories,
#               default retention years)
PROGRAMMES: dict[str, tuple[int, int, tuple[str, ...], int]] = {
    "restructuring": (
        500,
        25_000_000,
        ("planting", "equipment", "construction", "labour"),
        5,
    ),
    "sustainability": (
        600,
        15_000_000,
        ("equipment", "construction", "consultancy", "certification"),
        5,
    ),
    "export-promotion": (
        500,
        5_000_000,
        ("marketing", "training", "consultancy"),
        3,
    ),
    "innovation": (
        700,
        20_000_000,
        ("equipment", "labour", "consultancy", "certification"),
        5,
    ),
    "rural-development": (
        650,
        30_000_000,
        ("planting", "equipment", "construction", "training", "labour"),
        7,
    ),
}
MIN_BUDGET_CENTS = 100_000  # a grant under $1,000 is not worth the audit
MAX_PROJECT_YEARS = 5
FINAL_SPEND_PCT = 80  # share of eligible budget a final claim needs spent
DEADLINE_WARN_DAYS = 90
CLAIM_STALE_DAYS = 180

_audit = entity_auditor("grants")
_fmt = format_scaled


def _check(condition: bool, message: str) -> None:
    if not condition:
        raise ValidationError(message)


def _money(value: str, field: str) -> int:
    cents = parse_money(value, field)
    _check(cents > 0, f"{field} must be positive")
    return cents


def _status(row: sqlite3.Row, allowed: tuple[str, ...], what: str) -> None:
    if row["status"] not in allowed:
        raise TransitionError(f"grant {row['code']} is {row['status']}; {what}")


def get_grant(store: Store, ref: str) -> sqlite3.Row:
    return by_code(store, "grant_applications", ref, "grant")


def _lines(store: Store, grant_id: int) -> list[sqlite3.Row]:
    return store.all(
        "SELECT * FROM grant_budget_lines WHERE grant_id = ? ORDER BY id",
        (grant_id,),
    )


def _spend(store: Store, grant_id: int) -> list[sqlite3.Row]:
    return store.all(
        "SELECT * FROM grant_spend WHERE grant_id = ? ORDER BY spent_on, id",
        (grant_id,),
    )


def _claims(store: Store, grant_id: int) -> list[sqlite3.Row]:
    return store.all(
        "SELECT * FROM grant_claims WHERE grant_id = ? ORDER BY claimed_on, id",
        (grant_id,),
    )


def eligible_budget_cents(lines: list[sqlite3.Row]) -> int:
    return sum(int(line["planned_cents"]) for line in lines)


def claimable_spend_cents(lines: list[sqlite3.Row], spend: list[sqlite3.Row]) -> int:
    """Eligible spend, capped per category at its budget line: the
    funder pays the rate on the budget it approved, not on whatever
    the project eventually cost."""
    planned = {str(line["category"]): int(line["planned_cents"]) for line in lines}
    spent: dict[str, int] = {}
    for item in spend:
        if item["eligible"]:
            spent[str(item["category"])] = spent.get(str(item["category"]), 0) + int(
                item["amount_cents"]
            )
    return sum(min(amount, planned.get(cat, 0)) for cat, amount in spent.items())


def rate_amount_cents(rate_deci_pct: int, base_cents: int) -> int:
    """The intervention rate applied to a base, floored to the cent."""
    return base_cents * rate_deci_pct // 1000


def _totals(
    store: Store, row: sqlite3.Row
) -> tuple[list[sqlite3.Row], list[sqlite3.Row], list[sqlite3.Row], dict[str, int]]:
    lines, spend, claims = (
        _lines(store, int(row["id"])),
        _spend(store, int(row["id"])),
        _claims(store, int(row["id"])),
    )
    budget = eligible_budget_cents(lines)
    claimable = claimable_spend_cents(lines, spend)
    claimed = sum(int(c["amount_cents"]) for c in claims)
    paid = sum(int(c["paid_cents"] or 0) for c in claims)
    approved = int(row["approved_cents"] or 0)
    totals = {
        "budget": budget,
        "spent": sum(int(s["amount_cents"]) for s in spend),
        "claimable_spend": claimable,
        "claimed": claimed,
        "paid": paid,
        "approved": approved,
        # What a claim today could still draw: rate on unclaimed
        # claimable spend, bounded by the approved amount.
        "drawable": max(
            min(
                rate_amount_cents(int(row["rate_deci_pct"]), claimable) - claimed,
                approved - claimed,
            ),
            0,
        )
        if approved
        else 0,
    }
    return lines, spend, claims, totals


def grant_flags(row: sqlite3.Row, totals: dict[str, int], today: date) -> list[str]:
    flags: list[str] = []
    status = str(row["status"])
    if status in ("approved", "claiming") and row["complete_by"]:
        days_left = (parse_date(str(row["complete_by"])) - today).days
        if days_left < 0:
            flags.append("past-completion-deadline")
        elif days_left <= DEADLINE_WARN_DAYS and totals["budget"]:
            if totals["claimable_spend"] * 100 < totals["budget"] * 50:
                flags.append("deadline-near-spend-low")
    if status == "draft" and row["deadline"]:
        if (parse_date(str(row["deadline"])) - today).days < 0:
            flags.append("deadline-missed")
    if status == "closed" and row["retention_until"]:
        if today <= parse_date(str(row["retention_until"])):
            flags.append("in-retention")
    return flags


def grant_view(
    store: Store, row: sqlite3.Row, as_of: date | None = None
) -> dict[str, Any]:
    today = as_of or date.today()
    lines, spend, claims, totals = _totals(store, row)
    data = row_dict(row) or {}
    for field in list(data):
        if field.endswith("_cents"):
            value = data.pop(field)
            data[field[: -len("_cents")]] = (
                None if value is None else format_money(int(value))
            )
    data["rate_pct"] = _fmt(int(row["rate_deci_pct"]), 10)
    del data["rate_deci_pct"]
    data["budget_lines"] = [
        {
            "category": line["category"],
            "planned": format_money(int(line["planned_cents"])),
            "spent": format_money(
                sum(
                    int(s["amount_cents"])
                    for s in spend
                    if s["category"] == line["category"]
                )
            ),
            "notes": line["notes"],
        }
        for line in lines
    ]
    data["eligible_budget"] = format_money(totals["budget"])
    data["spent"] = format_money(totals["spent"])
    data["claimable_spend"] = format_money(totals["claimable_spend"])
    data["claimed"] = format_money(totals["claimed"])
    data["paid"] = format_money(totals["paid"])
    data["drawable"] = format_money(totals["drawable"])
    data["spend_items"] = len(spend)
    data["claims"] = len(claims)
    data["flags"] = grant_flags(row, totals, today)
    return data


def _save(
    store: Store,
    args: argparse.Namespace,
    row: sqlite3.Row,
    action: str,
    as_of: date | None = None,
    audit: dict[str, Any] | None = None,
    **columns: Any,
) -> dict[str, Any]:
    """Update grant columns and audit, in one write; return the view.

    Column names are module literals at every call site, validated
    as plain identifiers before interpolation, as insert_row does;
    the values stay parameterised.
    """
    if not all(name.isidentifier() for name in columns):
        raise ValueError(f"unsafe column names {sorted(columns)!r}")
    assignments = ", ".join(f"{name} = ?" for name in columns)
    with store.write(args.actor):
        store.conn.execute(
            f"UPDATE grant_applications SET {assignments} WHERE id = ?",  # noqa: S608
            (*columns.values(), int(row["id"])),
        )
        _audit(
            store,
            args.actor,
            action,
            "grant_applications",
            int(row["id"]),
            code=row["code"],
            **(audit or {}),
        )
    return {"grant": grant_view(store, get_grant(store, str(row["code"])), as_of)}


def apply(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    code = require_code(args.code)
    programme = require_choice(args.programme, "programme", tuple(PROGRAMMES))
    max_rate, ceiling, _eligible, retention_years = PROGRAMMES[programme]
    rate = parse_scaled(args.rate_pct, "rate-pct", 10, minimum=1, maximum=1000)
    _check(
        rate <= max_rate,
        f"{programme} pays at most {_fmt(max_rate, 10)}%; "
        f"{_fmt(rate, 10)}% is past the programme rate",
    )
    requested = _money(args.requested, "requested")
    _check(
        requested <= ceiling,
        f"requested {format_money(requested)} is past the {programme} "
        f"ceiling {format_money(ceiling)}",
    )
    deadline = parse_date(args.deadline, "deadline")
    created_on = on_date(args)
    _check(deadline >= created_on, "the deadline is already past")
    with store.write(args.actor):
        try:
            grant_id = insert_row(
                store,
                "grant_applications",
                code=code,
                programme=programme,
                funder=require_text(args.funder, "funder"),
                title=require_text(args.title, "title"),
                rate_deci_pct=rate,
                requested_cents=requested,
                deadline=deadline.isoformat(),
                retention_years=retention_years,
                notes=optional_text(args.notes),
                created_at=now_iso(),
            )
        except sqlite3.IntegrityError as exc:
            raise conflict_or_validation(exc, f"grant {code} already exists") from exc
        _audit(
            store,
            args.actor,
            "grant.apply",
            "grant_applications",
            grant_id,
            code=code,
            programme=programme,
            requested=format_money(requested),
        )
    return {"grant": grant_view(store, get_grant(store, code), created_on)}


def budget(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    row = get_grant(store, args.code)
    _status(row, ("draft",), "the budget is set while drafting")
    category = require_choice(args.category, "category", CATEGORIES)
    eligible = PROGRAMMES[str(row["programme"])][2]
    _check(
        category in eligible,
        f"{row['programme']} does not pay for {category}; "
        f"eligible: {', '.join(eligible)}",
    )
    planned = _money(args.planned, "planned")
    with store.write(args.actor):
        try:
            insert_row(
                store,
                "grant_budget_lines",
                grant_id=int(row["id"]),
                category=category,
                planned_cents=planned,
                notes=optional_text(args.notes),
                created_at=now_iso(),
            )
        except sqlite3.IntegrityError as exc:
            raise conflict_or_validation(
                exc, f"grant {row['code']} already budgets {category}"
            ) from exc
        _audit(
            store,
            args.actor,
            "grant.budget",
            "grant_applications",
            int(row["id"]),
            code=row["code"],
            category=category,
            planned=format_money(planned),
        )
    return {"grant": grant_view(store, get_grant(store, args.code))}


def submit(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    row = get_grant(store, args.code)
    _status(row, ("draft",), "only a draft can be submitted")
    submitted_on = on_date(args)
    _check(
        submitted_on <= parse_date(str(row["deadline"])),
        f"submitted {submitted_on} past the {row['deadline']} deadline",
    )
    lines, _spend_rows, _claim_rows, totals = _totals(store, row)
    _check(bool(lines), "no budget lines; an application budgets its project")
    _check(
        totals["budget"] >= MIN_BUDGET_CENTS,
        f"eligible budget {format_money(totals['budget'])} is under the "
        f"{format_money(MIN_BUDGET_CENTS)} minimum",
    )
    max_request = rate_amount_cents(int(row["rate_deci_pct"]), totals["budget"])
    _check(
        int(row["requested_cents"]) <= max_request,
        f"requested {format_money(int(row['requested_cents']))} is past "
        f"{_fmt(int(row['rate_deci_pct']), 10)}% of the eligible budget "
        f"({format_money(max_request)})",
    )
    return _save(
        store,
        args,
        row,
        "grant.submit",
        submitted_on,
        status="submitted",
        submitted_on=submitted_on.isoformat(),
    )


def decide(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    row = get_grant(store, args.code)
    _status(row, ("submitted",), "only a submitted application is decided")
    decided_on = on_date(args)
    _check(
        decided_on >= parse_date(str(row["submitted_on"])),
        "a decision cannot predate the submission",
    )
    if args.outcome == "rejected":
        return _save(
            store,
            args,
            row,
            "grant.reject",
            decided_on,
            audit={"reason": require_text(args.reason, "reason")},
            status="rejected",
            decided_on=decided_on.isoformat(),
            decision_reason=require_text(args.reason, "reason"),
        )
    _check(args.approved is not None, "approval declares --approved")
    _check(args.complete_by is not None, "approval declares --complete-by")
    approved = _money(args.approved, "approved")
    _check(
        approved <= int(row["requested_cents"]),
        f"approved {format_money(approved)} is past the requested "
        f"{format_money(int(row['requested_cents']))}",
    )
    complete_by = parse_date(args.complete_by, "complete-by")
    _check(complete_by > decided_on, "completion must follow approval")
    _check(
        (complete_by - decided_on).days <= MAX_PROJECT_YEARS * 366,
        f"a project runs at most {MAX_PROJECT_YEARS} years",
    )
    return _save(
        store,
        args,
        row,
        "grant.approve",
        decided_on,
        audit={"approved": format_money(approved)},
        status="approved",
        decided_on=decided_on.isoformat(),
        approved_cents=approved,
        complete_by=complete_by.isoformat(),
        decision_reason=optional_text(args.reason) or None,
    )


def spend(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    row = get_grant(store, args.code)
    _status(row, ("approved", "claiming"), "spend follows approval")
    category = require_choice(args.category, "category", CATEGORIES)
    budgeted = {str(line["category"]) for line in _lines(store, int(row["id"]))}
    _check(
        category in budgeted,
        f"{category} has no budget line; unbudgeted spend is not eligible",
    )
    amount = _money(args.amount, "amount")
    spent_on = on_date(args)
    override = optional_text(args.override)
    approved_on = parse_date(str(row["decided_on"]))
    eligible = spent_on >= approved_on
    _check(
        eligible or bool(override),
        f"spent {spent_on} before approval {approved_on}: retrospective "
        "spend is ineligible -- record an --override to keep it on file",
    )
    _check(
        spent_on <= parse_date(str(row["complete_by"])) or bool(override),
        f"spent {spent_on} past the {row['complete_by']} completion "
        "deadline -- record an --override",
    )
    if spent_on > parse_date(str(row["complete_by"])):
        eligible = False
    invoice = require_text(args.invoice, "invoice")
    with store.write(args.actor):
        try:
            insert_row(
                store,
                "grant_spend",
                grant_id=int(row["id"]),
                category=category,
                amount_cents=amount,
                spent_on=spent_on.isoformat(),
                invoice_ref=invoice,
                supplier=optional_text(args.supplier),
                eligible=1 if eligible else 0,
                override_reason=override or None,
                notes=optional_text(args.notes),
                created_at=now_iso(),
            )
        except sqlite3.IntegrityError as exc:
            raise conflict_or_validation(
                exc, f"invoice {invoice} is already recorded on {row['code']}"
            ) from exc
        _audit(
            store,
            args.actor,
            "grant.spend",
            "grant_applications",
            int(row["id"]),
            code=row["code"],
            category=category,
            amount=format_money(amount),
            eligible=bool(eligible),
        )
    return {"grant": grant_view(store, get_grant(store, args.code), spent_on)}


def claim(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    row = get_grant(store, args.code)
    _status(row, ("approved", "claiming"), "claims follow approval")
    claimed_on = on_date(args)
    override = optional_text(args.override)
    _lines_rows, _spend_rows, _claim_rows, totals = _totals(store, row)
    amount = _money(args.amount, "amount")
    _check(
        amount <= totals["drawable"],
        f"claim {format_money(amount)} is past the drawable "
        f"{format_money(totals['drawable'])}: the rate on eligible "
        "spend not yet claimed, bounded by the approved amount",
    )
    final = bool(args.final)
    columns: dict[str, Any] = {"status": "claiming"}
    if final:
        _check(
            totals["claimable_spend"] * 100 >= totals["budget"] * FINAL_SPEND_PCT
            or bool(override),
            f"eligible spend is under {FINAL_SPEND_PCT}% of the budget; "
            "a final claim closes a delivered project -- record an --override",
        )
        _check(
            claimed_on <= parse_date(str(row["complete_by"])) or bool(override),
            f"final claim {claimed_on} past the {row['complete_by']} "
            "deadline -- record an --override",
        )
        retention_until = date(
            claimed_on.year + int(row["retention_years"]),
            claimed_on.month,
            min(claimed_on.day, 28),
        )
        columns = {
            "status": "closed",
            "closed_on": claimed_on.isoformat(),
            "retention_until": retention_until.isoformat(),
            "override_reason": override or row["override_reason"],
        }
    with store.write(args.actor):
        insert_row(
            store,
            "grant_claims",
            grant_id=int(row["id"]),
            amount_cents=amount,
            claimed_on=claimed_on.isoformat(),
            final=1 if final else 0,
            progress_note=require_text(args.progress, "progress"),
            override_reason=override or None,
            created_at=now_iso(),
        )
        assignments = ", ".join(f"{name} = ?" for name in columns)
        store.conn.execute(
            f"UPDATE grant_applications SET {assignments} WHERE id = ?",  # noqa: S608
            (*columns.values(), int(row["id"])),
        )
        _audit(
            store,
            args.actor,
            "grant.claim",
            "grant_applications",
            int(row["id"]),
            code=row["code"],
            amount=format_money(amount),
            final=final,
        )
    return {"grant": grant_view(store, get_grant(store, args.code), claimed_on)}


def pay(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    row = get_grant(store, args.code)
    _status(
        row,
        ("claiming", "closed"),
        "payment follows a claim",
    )
    paid_on = on_date(args)
    amount = _money(args.amount, "amount")
    claims = _claims(store, int(row["id"]))
    unpaid = [c for c in claims if int(c["paid_cents"] or 0) < int(c["amount_cents"])]
    _check(bool(unpaid), "no unpaid claim on this grant")
    outstanding = sum(
        int(c["amount_cents"]) - int(c["paid_cents"] or 0) for c in unpaid
    )
    _check(
        amount <= outstanding,
        f"payment {format_money(amount)} is past the outstanding "
        f"{format_money(outstanding)}",
    )
    # Oldest claim first: funders settle in the order claimed.
    remaining = amount
    with store.write(args.actor):
        for item in unpaid:
            if remaining <= 0:
                break
            due = int(item["amount_cents"]) - int(item["paid_cents"] or 0)
            take = min(due, remaining)
            store.conn.execute(
                "UPDATE grant_claims SET paid_cents = ?, paid_on = ? WHERE id = ?",
                (int(item["paid_cents"] or 0) + take, paid_on.isoformat(), item["id"]),
            )
            remaining -= take
        _audit(
            store,
            args.actor,
            "grant.pay",
            "grant_applications",
            int(row["id"]),
            code=row["code"],
            amount=format_money(amount),
        )
    return {"grant": grant_view(store, get_grant(store, args.code), paid_on)}


def clawback(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    row = get_grant(store, args.code)
    _status(row, ("claiming", "closed"), "clawback follows payment")
    _l, _s, _c, totals = _totals(store, row)
    amount = _money(args.amount, "amount")
    already = int(row["clawback_cents"] or 0)
    _check(
        already + amount <= totals["paid"],
        f"clawback {format_money(already + amount)} is past the "
        f"{format_money(totals['paid'])} actually paid",
    )
    reason = require_text(args.reason, "reason")
    return _save(
        store,
        args,
        row,
        "grant.clawback",
        on_date(args),
        audit={"amount": format_money(amount), "reason": reason},
        status="clawback",
        clawback_cents=already + amount,
        decision_reason=reason,
    )


def withdraw(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    row = get_grant(store, args.code)
    _status(row, ("draft", "submitted"), "only an undecided grant withdraws")
    reason = require_text(args.reason, "reason")
    return _save(
        store,
        args,
        row,
        "grant.withdraw",
        on_date(args),
        audit={"reason": reason},
        status="withdrawn",
        decision_reason=reason,
    )


def list_grants(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    sql = "SELECT * FROM grant_applications WHERE 1 = 1"
    params: list[Any] = []
    for value, column, choices in (
        (args.status, "status", STATUSES),
        (args.programme, "programme", tuple(PROGRAMMES)),
    ):
        if value:
            sql += f" AND {column} = ?"
            params.append(require_choice(value, column, choices))
    as_of = parse_date(args.as_of, "as-of") if args.as_of else date.today()
    rows = store.all(sql + " ORDER BY deadline, id", tuple(params))
    return {"grants": [grant_view(store, row, as_of) for row in rows]}


def kinds(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    return {
        "programmes": {
            name: {
                "max_rate_pct": _fmt(max_rate, 10),
                "ceiling": format_money(ceiling),
                "eligible_categories": list(eligible),
                "retention_years": retention,
            }
            for name, (max_rate, ceiling, eligible, retention) in PROGRAMMES.items()
        },
        "categories": list(CATEGORIES),
        "min_budget": format_money(MIN_BUDGET_CENTS),
        "final_spend_pct": FINAL_SPEND_PCT,
    }


def report(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    as_of = parse_date(args.as_of, "as-of") if args.as_of else date.today()
    rows = store.all("SELECT * FROM grant_applications ORDER BY deadline, id")
    views = [grant_view(store, row, as_of) for row in rows]
    totals = [_totals(store, row)[3] for row in rows]
    return {
        "as_of": as_of.isoformat(),
        "grants": len(views),
        **{s: sum(1 for v in views if v["status"] == s) for s in STATUSES},
        "by_programme": {
            p: sum(1 for v in views if v["programme"] == p) for p in PROGRAMMES
        },
        "requested": format_money(sum(int(r["requested_cents"]) for r in rows)),
        "approved": format_money(sum(t["approved"] for t in totals)),
        "claimed": format_money(sum(t["claimed"] for t in totals)),
        "paid": format_money(sum(t["paid"] for t in totals)),
        "drawable": format_money(sum(t["drawable"] for t in totals)),
        "clawback": format_money(sum(int(r["clawback_cents"] or 0) for r in rows)),
        "flagged": [v for v in views if v["flags"]],
    }


def register(sub: argparse._SubParsersAction[Any]) -> None:
    top = sub.add_parser(
        "grants", help="grants: programme rates, eligible spend, claims"
    ).add_subparsers(dest="grants_command", required=True)
    p = top.add_parser("apply", help="open a grant application")
    p.add_argument("code")
    p.add_argument("--programme", required=True, choices=tuple(PROGRAMMES))
    p.add_argument("--funder", required=True)
    p.add_argument("--title", required=True)
    p.add_argument("--rate-pct", required=True)
    p.add_argument("--requested", required=True)
    p.add_argument("--deadline", required=True)
    p.add_argument("--on", help="opened YYYY-MM-DD")
    p.add_argument("--notes")
    p.set_defaults(handler=apply)
    p = top.add_parser("budget", help="add an eligible budget line")
    p.add_argument("code")
    p.add_argument("--category", required=True, choices=CATEGORIES)
    p.add_argument("--planned", required=True)
    p.add_argument("--notes")
    p.set_defaults(handler=budget)
    p = top.add_parser("submit", help="submit against the deadline")
    p.add_argument("code")
    p.add_argument("--on", help="submitted YYYY-MM-DD")
    p.set_defaults(handler=submit)
    p = top.add_parser("decide", help="record the funder decision")
    p.add_argument("code")
    p.add_argument("--outcome", required=True, choices=("approved", "rejected"))
    p.add_argument("--approved", help="approved amount")
    p.add_argument("--complete-by", help="completion deadline")
    p.add_argument("--reason")
    p.add_argument("--on", help="decided YYYY-MM-DD")
    p.set_defaults(handler=decide)
    p = top.add_parser("spend", help="record eligible spend")
    p.add_argument("code")
    p.add_argument("--category", required=True, choices=CATEGORIES)
    p.add_argument("--amount", required=True)
    p.add_argument("--invoice", required=True)
    p.add_argument("--supplier")
    p.add_argument("--override", help="recorded reason for crossing a rule")
    p.add_argument("--on", help="spent YYYY-MM-DD")
    p.add_argument("--notes")
    p.set_defaults(handler=spend)
    p = top.add_parser("claim", help="draw the rate on eligible spend")
    p.add_argument("code")
    p.add_argument("--amount", required=True)
    p.add_argument("--progress", required=True)
    p.add_argument("--final", action="store_true", help="close the project")
    p.add_argument("--override", help="recorded reason for crossing a rule")
    p.add_argument("--on", help="claimed YYYY-MM-DD")
    p.set_defaults(handler=claim)
    p = top.add_parser("pay", help="record funder payment")
    p.add_argument("code")
    p.add_argument("--amount", required=True)
    p.add_argument("--on", help="paid YYYY-MM-DD")
    p.set_defaults(handler=pay)
    p = top.add_parser("clawback", help="record money taken back")
    p.add_argument("code")
    p.add_argument("--amount", required=True)
    p.add_argument("--reason", required=True)
    p.add_argument("--on", help="clawed back YYYY-MM-DD")
    p.set_defaults(handler=clawback)
    p = top.add_parser("withdraw", help="withdraw an undecided grant")
    p.add_argument("code")
    p.add_argument("--reason", required=True)
    p.add_argument("--on", help="withdrawn YYYY-MM-DD")
    p.set_defaults(handler=withdraw)
    p = top.add_parser("list", help="list grants")
    p.add_argument("--status", choices=STATUSES)
    p.add_argument("--programme", choices=tuple(PROGRAMMES))
    p.add_argument("--as-of")
    p.set_defaults(handler=list_grants)
    p = top.add_parser("kinds", help="programmes, rates and ceilings")
    p.set_defaults(handler=kinds)
    p = top.add_parser("report", help="grants across programmes")
    p.add_argument("--as-of")
    p.set_defaults(handler=report)
