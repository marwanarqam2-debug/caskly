"""Client cellarage: storing customers' wine for a monthly fee.

Members and collectors leave cases in the estate cellar for years.
The wine is theirs, the space and the duty of care are the estate's,
and the fee clock runs per case per month. This module keeps that
bargain exact:

* a storage account names the owner, the monthly fee per case, an
  insured-value cap per case and a grace period for late fees;
* deposits record wine, vintage, cases, bottles per case and the
  declared value per case -- a deposit whose declared value exceeds
  the account's insured cap is refused until cover is raised,
  because storing uninsured wine is how friendships end;
* withdrawals are capped at cases on hand for that deposit, and a
  deposit empties to a closed state rather than going negative;
* fees accrue by whole calendar months from each deposit's arrival,
  on the cases still stored, less fees already billed: billing is
  idempotent, so running it twice in a month charges once;
* fee payments are a ledger against the account; arrears past the
  grace period flag the account and block withdrawals until settled
  (an explicit override reason is recorded for the cellar door
  exception every estate eventually makes);
* closing an account requires no cases on hand and no balance owed;
* the report carries cases and insured value stored, fee income
  billed and collected, arrears by account and the oldest wine.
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

STATUSES = ("active", "closed")
DEPOSIT_STATUSES = ("stored", "empty")


def _on(args: argparse.Namespace) -> date:
    return parse_date(args.on, "on") if getattr(args, "on", None) else date.today()


def get_account(store: Store, ref: str) -> sqlite3.Row:
    row = store.one(
        "SELECT * FROM cellarage_accounts WHERE code = ? COLLATE NOCASE" " OR id = ?",
        (ref, int(ref) if ref.isdigit() else -1),
    )
    if row is None:
        raise NotFoundError(f"no cellarage account {ref!r}")
    return row


def _months_between(start: date, end: date) -> int:
    """Whole calendar months from start to end (never negative)."""
    months = (end.year - start.year) * 12 + (end.month - start.month)
    if end.day < start.day:
        months -= 1
    return max(0, months)


def _cases_on_hand(store: Store, account_id: int) -> int:
    return int(
        store.scalar(
            "SELECT COALESCE(SUM(cases_on_hand), 0) FROM cellarage_deposits"
            " WHERE account_id = ?",
            (account_id,),
        )
        or 0
    )


def _billed_cents(store: Store, account_id: int) -> int:
    return int(
        store.scalar(
            "SELECT COALESCE(SUM(amount_cents), 0) FROM cellarage_fees"
            " WHERE account_id = ?",
            (account_id,),
        )
        or 0
    )


def _paid_cents(store: Store, account_id: int) -> int:
    return int(
        store.scalar(
            "SELECT COALESCE(SUM(amount_cents), 0) FROM cellarage_payments"
            " WHERE account_id = ?",
            (account_id,),
        )
        or 0
    )


def _accrued_cents(store: Store, account: sqlite3.Row, on: date) -> int:
    """Fees earned to ``on``: whole months x cases on hand x rate.

    Cases withdrawn stop accruing from their withdrawal because the
    deposit's on-hand count is what is multiplied; billing snapshots
    the difference so a later withdrawal never un-bills a month.
    """
    total = 0
    rows = store.all(
        "SELECT * FROM cellarage_deposits WHERE account_id = ?",
        (account["id"],),
    )
    for row in rows:
        months = _months_between(date.fromisoformat(str(row["deposited_on"])), on)
        total += months * int(row["cases_on_hand"]) * int(account["fee_per_case_cents"])
    return total


def _oldest_unpaid_due(store: Store, account_id: int) -> str | None:
    row = store.one(
        "SELECT MIN(billed_on) AS due FROM cellarage_fees WHERE account_id = ?",
        (account_id,),
    )
    return str(row["due"]) if row is not None and row["due"] else None


def account_view(store: Store, account: sqlite3.Row, on: date) -> dict[str, Any]:
    billed = _billed_cents(store, int(account["id"]))
    paid = _paid_cents(store, int(account["id"]))
    balance = billed - paid
    accrued = _accrued_cents(store, account, on)
    insured = int(
        store.scalar(
            "SELECT COALESCE(SUM(cases_on_hand * declared_value_cents), 0)"
            " FROM cellarage_deposits WHERE account_id = ?",
            (account["id"],),
        )
        or 0
    )
    deposits = int(
        store.scalar(
            "SELECT COUNT(*) FROM cellarage_deposits WHERE account_id = ?"
            " AND cases_on_hand > 0",
            (account["id"],),
        )
        or 0
    )
    in_arrears = False
    if balance > 0:
        due = _oldest_unpaid_due(store, int(account["id"]))
        if due:
            age = (on - date.fromisoformat(due)).days
            in_arrears = age > int(account["grace_days"])
    return {
        "id": int(account["id"]),
        "code": account["code"],
        "owner": account["owner"],
        "status": account["status"],
        "fee_per_case_month": format_money(int(account["fee_per_case_cents"])),
        "insured_cap_per_case": format_money(int(account["insured_cap_cents"])),
        "grace_days": int(account["grace_days"]),
        "cases_on_hand": _cases_on_hand(store, int(account["id"])),
        "live_deposits": deposits,
        "insured_value_stored": format_money(insured),
        "fees_accrued_unbilled": format_money(max(0, accrued - billed)),
        "fees_billed": format_money(billed),
        "fees_paid": format_money(paid),
        "balance_owed": format_money(balance),
        "in_arrears": in_arrears,
        "opened_on": account["opened_on"],
        "closed_on": account["closed_on"],
        "notes": account["notes"],
    }


def _require_active(account: sqlite3.Row) -> None:
    if account["status"] != "active":
        raise TransitionError(f"account {account['code']} is closed")


def account_add(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    code = require_code(args.code)
    owner = require_text(args.owner, "owner")
    fee = parse_money(args.fee_per_case, "fee-per-case")
    if fee <= 0:
        raise ValidationError("fee-per-case must be positive")
    cap = parse_money(args.insured_cap, "insured-cap")
    if cap <= 0:
        raise ValidationError("insured-cap must be positive")
    grace = require_int(args.grace_days, "grace-days", minimum=0, maximum=365)
    opened = parse_date(args.opened, "opened") if args.opened else date.today()
    with store.write(args.actor):
        try:
            store.conn.execute(
                "INSERT INTO cellarage_accounts (code, owner,"
                " fee_per_case_cents, insured_cap_cents, grace_days,"
                " status, opened_on, notes, actor, created_at)"
                " VALUES (?, ?, ?, ?, ?, 'active', ?, ?, ?, ?)",
                (
                    code,
                    owner,
                    fee,
                    cap,
                    grace,
                    opened.isoformat(),
                    optional_text(args.notes),
                    args.actor,
                    now_iso(),
                ),
            )
        except sqlite3.IntegrityError as exc:
            raise conflict_or_validation(
                exc, f"cellarage account {code!r} already exists"
            ) from exc
        account = get_account(store, code)
        store.audit(
            args.actor,
            "cellarage_add",
            "cellarage_accounts",
            int(account["id"]),
            {"code": code, "owner": owner},
        )
    return {"account": account_view(store, get_account(store, code), opened)}


def account_deposit(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    on = _on(args)
    wine = require_text(args.wine, "wine")
    vintage = require_int(args.vintage, "vintage", minimum=1900, maximum=2100)
    cases = require_int(args.cases, "cases", minimum=1, maximum=100000)
    bottles = require_int(
        args.bottles_per_case, "bottles-per-case", minimum=1, maximum=48
    )
    declared = parse_money(args.declared_value, "declared-value")
    if declared < 0:
        raise ValidationError("declared-value cannot be negative")
    with store.write(args.actor):
        account = get_account(store, args.code)
        _require_active(account)
        if declared > int(account["insured_cap_cents"]):
            raise ValidationError(
                f"declared value {format_money(declared)} per case exceeds"
                f" the insured cap {format_money(int(account['insured_cap_cents']))}"
                f" on {account['code']}; raise cover before depositing"
            )
        cursor = store.conn.execute(
            "INSERT INTO cellarage_deposits (account_id, wine, vintage,"
            " cases_deposited, cases_on_hand, bottles_per_case,"
            " declared_value_cents, deposited_on, status, notes, actor,"
            " created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'stored', ?, ?, ?)",
            (
                account["id"],
                wine,
                vintage,
                cases,
                cases,
                bottles,
                declared,
                on.isoformat(),
                optional_text(args.notes),
                args.actor,
                now_iso(),
            ),
        )
        deposit_id = int(cursor.lastrowid or 0)
        store.audit(
            args.actor,
            "cellarage_deposit",
            "cellarage_accounts",
            int(account["id"]),
            {
                "code": account["code"],
                "deposit_id": deposit_id,
                "wine": wine,
                "cases": cases,
            },
        )
    view = account_view(store, get_account(store, args.code), on)
    view["deposit_id"] = deposit_id
    return {"account": view}


def account_withdraw(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    on = _on(args)
    cases = require_int(args.cases, "cases", minimum=1, maximum=100000)
    override = optional_text(args.override_reason)
    with store.write(args.actor):
        account = get_account(store, args.code)
        _require_active(account)
        view = account_view(store, account, on)
        if view["in_arrears"] and not override:
            raise TransitionError(
                f"account {account['code']} owes {view['balance_owed']}"
                f" past its {account['grace_days']}-day grace period;"
                " settle fees or pass --override-reason"
            )
        deposit = store.one(
            "SELECT * FROM cellarage_deposits WHERE id = ? AND account_id = ?",
            (args.deposit, account["id"]),
        )
        if deposit is None:
            raise NotFoundError(
                f"no deposit {args.deposit} on account {account['code']}"
            )
        if cases > int(deposit["cases_on_hand"]):
            raise InsufficientError(
                f"deposit {args.deposit} holds {deposit['cases_on_hand']}"
                f" case(s); cannot withdraw {cases}"
            )
        if on.isoformat() < deposit["deposited_on"]:
            raise ValidationError("withdrawal date is before the deposit date")
        remaining = int(deposit["cases_on_hand"]) - cases
        store.conn.execute(
            "UPDATE cellarage_deposits SET cases_on_hand = ?, status = ?"
            " WHERE id = ?",
            (remaining, "empty" if remaining == 0 else "stored", deposit["id"]),
        )
        store.conn.execute(
            "INSERT INTO cellarage_withdrawals (deposit_id, cases,"
            " withdrawn_on, override_reason, actor, created_at)"
            " VALUES (?, ?, ?, ?, ?, ?)",
            (deposit["id"], cases, on.isoformat(), override, args.actor, now_iso()),
        )
        store.audit(
            args.actor,
            "cellarage_withdraw",
            "cellarage_accounts",
            int(account["id"]),
            {
                "code": account["code"],
                "deposit_id": int(deposit["id"]),
                "cases": cases,
                "override_reason": override,
            },
        )
    view = account_view(store, get_account(store, args.code), on)
    view["cases_withdrawn"] = cases
    return {"account": view}


def account_bill(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    """Bill accrued-but-unbilled fees; idempotent within a month."""
    on = _on(args)
    with store.write(args.actor):
        account = get_account(store, args.code)
        _require_active(account)
        accrued = _accrued_cents(store, account, on)
        billed = _billed_cents(store, int(account["id"]))
        due = accrued - billed
        if due <= 0:
            raise TransitionError(
                f"account {account['code']} has no unbilled accrued fees"
                f" as of {on.isoformat()}"
            )
        store.conn.execute(
            "INSERT INTO cellarage_fees (account_id, billed_on,"
            " amount_cents, actor, created_at) VALUES (?, ?, ?, ?, ?)",
            (account["id"], on.isoformat(), due, args.actor, now_iso()),
        )
        store.audit(
            args.actor,
            "cellarage_bill",
            "cellarage_accounts",
            int(account["id"]),
            {"code": account["code"], "amount_cents": due, "on": on.isoformat()},
        )
    view = account_view(store, get_account(store, args.code), on)
    view["billed_now"] = format_money(due)
    return {"account": view}


def account_pay(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    on = _on(args)
    amount = parse_money(args.amount, "amount")
    if amount <= 0:
        raise ValidationError("amount must be positive")
    with store.write(args.actor):
        account = get_account(store, args.code)
        balance = _billed_cents(store, int(account["id"])) - _paid_cents(
            store, int(account["id"])
        )
        if amount > balance:
            raise InsufficientError(
                f"payment {format_money(amount)} exceeds the balance owed"
                f" {format_money(balance)} on {account['code']}"
            )
        store.conn.execute(
            "INSERT INTO cellarage_payments (account_id, amount_cents,"
            " paid_on, actor, created_at) VALUES (?, ?, ?, ?, ?)",
            (account["id"], amount, on.isoformat(), args.actor, now_iso()),
        )
        store.audit(
            args.actor,
            "cellarage_pay",
            "cellarage_accounts",
            int(account["id"]),
            {"code": account["code"], "amount_cents": amount},
        )
    return {"account": account_view(store, get_account(store, args.code), on)}


def account_close(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    on = _on(args)
    with store.write(args.actor):
        account = get_account(store, args.code)
        _require_active(account)
        cases = _cases_on_hand(store, int(account["id"]))
        if cases:
            raise TransitionError(
                f"account {account['code']} still holds {cases} case(s);"
                " withdraw them before closing"
            )
        balance = _billed_cents(store, int(account["id"])) - _paid_cents(
            store, int(account["id"])
        )
        if balance > 0:
            raise TransitionError(
                f"account {account['code']} still owes"
                f" {format_money(balance)}; settle before closing"
            )
        store.conn.execute(
            "UPDATE cellarage_accounts SET status = 'closed', closed_on = ?"
            " WHERE id = ?",
            (on.isoformat(), account["id"]),
        )
        store.audit(
            args.actor,
            "cellarage_close",
            "cellarage_accounts",
            int(account["id"]),
            {"code": account["code"]},
        )
    return {"account": account_view(store, get_account(store, args.code), on)}


def account_show(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    on = _on(args)
    account = get_account(store, args.code)
    deposits = store.all(
        "SELECT * FROM cellarage_deposits WHERE account_id = ?"
        " ORDER BY deposited_on, id",
        (account["id"],),
    )
    return {
        "account": account_view(store, account, on),
        "deposits": [
            {
                "id": int(r["id"]),
                "wine": r["wine"],
                "vintage": int(r["vintage"]),
                "cases_deposited": int(r["cases_deposited"]),
                "cases_on_hand": int(r["cases_on_hand"]),
                "bottles_per_case": int(r["bottles_per_case"]),
                "declared_value_per_case": format_money(int(r["declared_value_cents"])),
                "deposited_on": r["deposited_on"],
                "status": r["status"],
                "months_stored": _months_between(
                    date.fromisoformat(str(r["deposited_on"])), on
                ),
            }
            for r in deposits
        ],
    }


def account_list(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    on = _on(args)
    sql = "SELECT * FROM cellarage_accounts WHERE 1 = 1"
    params: list[Any] = []
    if args.status:
        sql += " AND status = ?"
        params.append(require_choice(args.status, "status", STATUSES))
    rows = store.all(sql + " ORDER BY owner, code", tuple(params))
    views = [account_view(store, row, on) for row in rows]
    if args.arrears:
        views = [v for v in views if v["in_arrears"]]
    return {"accounts": views, "count": len(views), "as_of": on.isoformat()}


def cellarage_report(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    on = _on(args)
    rows = store.all("SELECT * FROM cellarage_accounts ORDER BY owner, code")
    views = [account_view(store, row, on) for row in rows]
    oldest = store.one(
        "SELECT d.wine, d.vintage, d.deposited_on, a.code AS account"
        " FROM cellarage_deposits d"
        " JOIN cellarage_accounts a ON a.id = d.account_id"
        " WHERE d.cases_on_hand > 0 ORDER BY d.vintage, d.deposited_on LIMIT 1"
    )
    billed = int(
        store.scalar("SELECT COALESCE(SUM(amount_cents), 0) FROM cellarage_fees") or 0
    )
    paid = int(
        store.scalar("SELECT COALESCE(SUM(amount_cents), 0) FROM cellarage_payments")
        or 0
    )
    return {
        "as_of": on.isoformat(),
        "accounts": len(views),
        "active_accounts": sum(1 for v in views if v["status"] == "active"),
        "cases_stored": sum(int(v["cases_on_hand"]) for v in views),
        "insured_value_stored": format_money(
            int(
                store.scalar(
                    "SELECT COALESCE(SUM(cases_on_hand * declared_value_cents), 0)"
                    " FROM cellarage_deposits"
                )
                or 0
            )
        ),
        "fees_billed_total": format_money(billed),
        "fees_collected_total": format_money(paid),
        "fees_outstanding": format_money(billed - paid),
        "collection_percent": percent(paid, billed),
        "accounts_in_arrears": [
            {
                "account": v["code"],
                "owner": v["owner"],
                "balance_owed": v["balance_owed"],
            }
            for v in views
            if v["in_arrears"]
        ],
        "oldest_wine_stored": (
            {
                "wine": oldest["wine"],
                "vintage": int(oldest["vintage"]),
                "account": oldest["account"],
                "deposited_on": oldest["deposited_on"],
            }
            if oldest is not None
            else None
        ),
        "monthly_fee_run_rate": format_money(
            sum(
                _cases_on_hand(store, int(row["id"])) * int(row["fee_per_case_cents"])
                for row in rows
                if row["status"] == "active"
            )
        ),
    }


def register(sub: argparse._SubParsersAction[Any]) -> None:
    accounts = sub.add_parser(
        "cellarage", help="client wine storage accounts and fees"
    ).add_subparsers(dest="cellarage_command", required=True)

    p = accounts.add_parser("add", help="open a storage account")
    p.add_argument("code")
    p.add_argument("--owner", required=True)
    p.add_argument("--fee-per-case", required=True)
    p.add_argument("--insured-cap", required=True)
    p.add_argument("--grace-days", type=int, default=30)
    p.add_argument("--opened")
    p.add_argument("--notes")
    p.set_defaults(handler=account_add)

    p = accounts.add_parser("deposit", help="deposit cases")
    p.add_argument("code")
    p.add_argument("--wine", required=True)
    p.add_argument("--vintage", type=int, required=True)
    p.add_argument("--cases", type=int, required=True)
    p.add_argument("--bottles-per-case", type=int, default=12)
    p.add_argument("--declared-value", default="0")
    p.add_argument("--notes")
    p.add_argument("--on")
    p.set_defaults(handler=account_deposit)

    p = accounts.add_parser("withdraw", help="withdraw cases from a deposit")
    p.add_argument("code")
    p.add_argument("--deposit", type=int, required=True)
    p.add_argument("--cases", type=int, required=True)
    p.add_argument("--override-reason")
    p.add_argument("--on")
    p.set_defaults(handler=account_withdraw)

    p = accounts.add_parser("bill", help="bill accrued storage fees")
    p.add_argument("code")
    p.add_argument("--on")
    p.set_defaults(handler=account_bill)

    p = accounts.add_parser("pay", help="pay storage fees")
    p.add_argument("code")
    p.add_argument("--amount", required=True)
    p.add_argument("--on")
    p.set_defaults(handler=account_pay)

    p = accounts.add_parser("close", help="close an empty, settled account")
    p.add_argument("code")
    p.add_argument("--on")
    p.set_defaults(handler=account_close)

    p = accounts.add_parser("show", help="show one account with deposits")
    p.add_argument("code")
    p.add_argument("--on")
    p.set_defaults(handler=account_show)

    p = accounts.add_parser("list", help="list storage accounts")
    p.add_argument("--status")
    p.add_argument("--arrears", action="store_true")
    p.add_argument("--on")
    p.set_defaults(handler=account_list)

    p = accounts.add_parser("report", help="stored value, fees and arrears")
    p.add_argument("--on")
    p.set_defaults(handler=cellarage_report)
