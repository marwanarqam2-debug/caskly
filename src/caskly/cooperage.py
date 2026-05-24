"""Cooperage work orders: barrels leave, work is quoted, barrels return.

A barrel that needs re-toasting, re-coopering or a new head goes
out to a cooper under a work order, and the order -- not a phone
call -- is what the estate holds the cooper to:

* The barrel must be empty to travel: a filled barrel cannot be
  shipped, a retired one is not worth the freight, and one open
  order per barrel stops two coopers being promised the same oak.
* Money is staged: a quote, an approved ceiling (never more than
  half again the quote), and the actual charge on return. An
  actual above the approved ceiling needs a recorded override,
  because that is the moment the quote stopped meaning anything.
* The cooper promises a turnaround in days; the order counts the
  days at the cooper, flags a late return, and carries the
  warranty the work came back with.
* The barrel's own record moves with the order: shipping puts it
  in ``repair``, returning brings it back ``empty_dirty`` (or
  ``empty_clean`` when the cooper sanitised it), and a re-toast
  rewrites its toast level to the one actually applied.
* Payment is a ledger against the actual charge; an order closes
  only when the barrel is back and the balance is zero.
"""

from __future__ import annotations

import argparse
import calendar
import sqlite3
from datetime import date
from typing import Any

from caskly.barrels import get_barrel
from caskly.common import entity_auditor, insert_row, int_field, on_date, resolve_ref
from caskly.errors import TransitionError, ValidationError, conflict_or_validation
from caskly.store import Store, row_dict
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

STATUSES = ("quoted", "approved", "at_cooper", "returned", "closed", "cancelled")
OPEN_STATUSES = ("quoted", "approved", "at_cooper", "returned")
WORK_KINDS = (
    "retoasting",
    "recoopering",
    "head_replacement",
    "hoop_replacement",
    "leak_repair",
    "shaving",
)
TOASTS = ("light", "medium", "medium_plus", "heavy", "untoasted")
# Barrel states that may travel to a cooper.
SHIPPABLE = ("new", "empty_clean", "empty_dirty")
# Approved ceiling may exceed the quote by at most this percent.
APPROVAL_HEADROOM_PCT = 50
MAX_PROMISED_DAYS = 365
MAX_WARRANTY_MONTHS = 60

_audit = entity_auditor("cooperage")

_ORDER_SELECT = (
    "SELECT o.*, b.code AS barrel_code, b.toast AS barrel_toast,"
    " b.status AS barrel_status, b.oak_origin AS barrel_oak_origin"
    " FROM cooperage_orders o JOIN barrels b ON b.id = o.barrel_id"
)


def _check(condition: bool, message: str) -> None:
    if not condition:
        raise ValidationError(message)


def _status(row: sqlite3.Row, allowed: tuple[str, ...], what: str) -> None:
    if row["status"] not in allowed:
        raise TransitionError(f"order {row['code']} is {row['status']}; {what}")


def get_order(store: Store, ref: str) -> sqlite3.Row:
    return resolve_ref(store, _ORDER_SELECT, ref, "cooperage order", key="o.code")


def _payments(store: Store, order_id: int) -> list[sqlite3.Row]:
    return store.all(
        "SELECT * FROM cooperage_payments WHERE order_id = ? ORDER BY paid_on, id",
        (order_id,),
    )


def _add_months(day: date, months: int) -> date:
    """Same day-of-month ``months`` later, clamped to month end.

    The clamp is to the target month's actual last day -- a
    warranty from 31 January ends 29 February in a leap year,
    not the 28th a blanket fallback used to give.
    """
    year = day.year + (day.month - 1 + months) // 12
    month = (day.month - 1 + months) % 12 + 1
    last_day = calendar.monthrange(year, month)[1]
    return date(year, month, min(day.day, last_day))


def order_view(
    store: Store, row: sqlite3.Row, as_of: date | None = None
) -> dict[str, Any]:
    today = as_of or date.today()
    payments = _payments(store, int(row["id"]))
    paid = sum(int(p["amount_cents"]) for p in payments)
    data = row_dict(row) or {}
    for field in list(data):
        if field.endswith("_cents"):
            value = data.pop(field)
            data[field[: -len("_cents")]] = (
                None if value is None else format_money(int(value))
            )
    actual = row["actual_cents"]
    data["paid"] = format_money(paid)
    data["balance"] = None if actual is None else format_money(int(actual) - paid)
    data["payments"] = len(payments)
    shipped = row["shipped_on"]
    returned = row["returned_on"]
    if shipped and returned:
        turnaround = (parse_date(str(returned)) - parse_date(str(shipped))).days
        data["turnaround_days"] = turnaround
        data["late_by_days"] = max(turnaround - int(row["promised_days"]), 0)
    elif shipped:
        at_cooper = (today - parse_date(str(shipped))).days
        data["days_at_cooper"] = at_cooper
        data["late_by_days"] = max(at_cooper - int(row["promised_days"]), 0)
    else:
        data["late_by_days"] = 0
    if actual is not None and row["approved_cents"] is not None:
        data["variance_vs_approved"] = format_money(
            int(actual) - int(row["approved_cents"])
        )
    if returned and int(row["warranty_months"]):
        until = _add_months(parse_date(str(returned)), int(row["warranty_months"]))
        data["warranty_until"] = until.isoformat()
        data["under_warranty"] = today <= until
    flags: list[str] = []
    if data["late_by_days"]:
        flags.append("late-return" if returned else "overdue-at-cooper")
    if (
        actual is not None
        and row["approved_cents"] is not None
        and int(actual) > int(row["approved_cents"])
    ):
        flags.append("over-approved-ceiling")
    if actual is not None and int(actual) - paid > 0 and returned:
        flags.append("balance-owed")
    data["flags"] = flags
    return data


def _save(
    store: Store,
    args: argparse.Namespace,
    row: sqlite3.Row,
    action: str,
    as_of: date | None = None,
    audit: dict[str, Any] | None = None,
    barrel_columns: dict[str, Any] | None = None,
    **columns: Any,
) -> dict[str, Any]:
    if not all(name.isidentifier() for name in columns):
        raise ValueError(f"unsafe column names {sorted(columns)!r}")
    assignments = ", ".join(f"{name} = ?" for name in columns)
    with store.write(args.actor):
        store.conn.execute(
            f"UPDATE cooperage_orders SET {assignments} WHERE id = ?",  # noqa: S608
            (*columns.values(), int(row["id"])),
        )
        if barrel_columns:
            if not all(name.isidentifier() for name in barrel_columns):
                raise ValueError(f"unsafe column names {sorted(barrel_columns)!r}")
            barrel_assignments = ", ".join(f"{name} = ?" for name in barrel_columns)
            store.conn.execute(
                f"UPDATE barrels SET {barrel_assignments} WHERE id = ?",  # noqa: S608
                (*barrel_columns.values(), int(row["barrel_id"])),
            )
        _audit(
            store,
            args.actor,
            action,
            "cooperage_orders",
            int(row["id"]),
            code=row["code"],
            barrel=row["barrel_code"],
            **(audit or {}),
        )
    return {"order": order_view(store, get_order(store, str(row["code"])), as_of)}


def quote(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    code = require_code(args.code)
    barrel = get_barrel(store, args.barrel)
    work = require_choice(args.work, "work", WORK_KINDS)
    new_toast = (
        require_choice(args.new_toast, "new-toast", TOASTS) if args.new_toast else None
    )
    if work == "retoasting":
        _check(
            new_toast is not None,
            "a re-toast quote names the --new-toast it will apply",
        )
        _check(
            new_toast != barrel["toast"],
            f"barrel {barrel['code']} is already {barrel['toast']} toast;"
            " re-toasting to the same level is freight for nothing",
        )
    else:
        _check(
            new_toast is None,
            "--new-toast only belongs to retoasting work",
        )
    _check(
        barrel["status"] in SHIPPABLE,
        f"barrel {barrel['code']} is {barrel['status']}; only an empty"
        " barrel travels to a cooper",
    )
    quoted = parse_money(args.quoted, "quoted")
    _check(quoted > 0, "quoted must be positive")
    promised = int_field(
        args.promised_days, "promised-days", minimum=1, maximum=MAX_PROMISED_DAYS
    )
    warranty = int_field(
        args.warranty_months,
        "warranty-months",
        minimum=0,
        maximum=MAX_WARRANTY_MONTHS,
    )
    quoted_on = on_date(args)
    open_order = store.one(
        "SELECT code FROM cooperage_orders WHERE barrel_id = ?"
        " AND status IN ('quoted', 'approved', 'at_cooper', 'returned')",
        (int(barrel["id"]),),
    )
    _check(
        open_order is None,
        f"barrel {barrel['code']} already has open order"
        f" {open_order['code'] if open_order else ''}",
    )
    with store.write(args.actor):
        try:
            order_id = insert_row(
                store,
                "cooperage_orders",
                code=code,
                barrel_id=int(barrel["id"]),
                cooper=require_text(args.cooper, "cooper"),
                work=work,
                new_toast=new_toast,
                quoted_cents=quoted,
                promised_days=promised,
                warranty_months=warranty,
                quoted_on=quoted_on.isoformat(),
                notes=optional_text(args.notes),
                created_at=now_iso(),
            )
        except sqlite3.IntegrityError as exc:
            raise conflict_or_validation(
                exc, f"cooperage order {code} already exists"
            ) from exc
        _audit(
            store,
            args.actor,
            "cooperage.quote",
            "cooperage_orders",
            order_id,
            code=code,
            barrel=barrel["code"],
            work=work,
            quoted=format_money(quoted),
        )
    return {"order": order_view(store, get_order(store, code), quoted_on)}


def approve(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    row = get_order(store, args.code)
    _status(row, ("quoted",), "only a quoted order approves")
    approved = parse_money(args.approved, "approved")
    quoted = int(row["quoted_cents"])
    ceiling = quoted * (100 + APPROVAL_HEADROOM_PCT) // 100
    _check(approved > 0, "approved must be positive")
    _check(
        approved <= ceiling,
        f"approved {format_money(approved)} passes the ceiling"
        f" {format_money(ceiling)} ({APPROVAL_HEADROOM_PCT}% over the"
        " quote); re-quote instead of approving blind",
    )
    approved_on = on_date(args)
    _check(
        approved_on >= parse_date(str(row["quoted_on"])),
        "approval precedes the quote",
    )
    return _save(
        store,
        args,
        row,
        "cooperage.approve",
        approved_on,
        audit={"approved": format_money(approved)},
        status="approved",
        approved_cents=approved,
        approved_on=approved_on.isoformat(),
    )


def ship(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    row = get_order(store, args.code)
    _status(row, ("approved",), "only an approved order ships")
    barrel = get_barrel(store, str(row["barrel_code"]))
    _check(
        barrel["status"] in SHIPPABLE,
        f"barrel {barrel['code']} is {barrel['status']} now; it was"
        " empty at quote time and is not any more",
    )
    shipped_on = on_date(args)
    _check(
        shipped_on >= parse_date(str(row["approved_on"])),
        "shipment precedes approval",
    )
    return _save(
        store,
        args,
        row,
        "cooperage.ship",
        shipped_on,
        status="at_cooper",
        shipped_on=shipped_on.isoformat(),
        barrel_columns={"status": "repair"},
    )


def receive(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    row = get_order(store, args.code)
    _status(row, ("at_cooper",), "only an order at the cooper returns")
    actual = parse_money(args.actual, "actual")
    _check(actual >= 0, "actual cannot be negative")
    approved = int(row["approved_cents"])
    override = optional_text(args.override)
    _check(
        actual <= approved or bool(override),
        f"actual {format_money(actual)} passes the approved ceiling"
        f" {format_money(approved)}; record an --override saying why"
        " the quote stopped meaning anything",
    )
    returned_on = on_date(args)
    _check(
        returned_on >= parse_date(str(row["shipped_on"])),
        "the barrel returned before it shipped",
    )
    barrel_columns: dict[str, Any] = {
        "status": "empty_clean" if args.sanitised else "empty_dirty"
    }
    if row["work"] == "retoasting" and row["new_toast"]:
        barrel_columns["toast"] = row["new_toast"]
    return _save(
        store,
        args,
        row,
        "cooperage.return",
        returned_on,
        audit={"actual": format_money(actual)},
        status="returned",
        actual_cents=actual,
        returned_on=returned_on.isoformat(),
        override_reason=override or row["override_reason"],
        barrel_columns=barrel_columns,
    )


def pay(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    row = get_order(store, args.code)
    _status(row, ("returned",), "payment follows the barrel home")
    amount = parse_money(args.amount, "amount")
    _check(amount > 0, "amount must be positive")
    paid = sum(int(p["amount_cents"]) for p in _payments(store, int(row["id"])))
    balance = int(row["actual_cents"]) - paid
    _check(
        amount <= balance,
        f"paying {format_money(amount)} passes the balance" f" {format_money(balance)}",
    )
    paid_on = on_date(args)
    _check(
        paid_on >= parse_date(str(row["returned_on"])),
        "payment precedes the return it pays for",
    )
    with store.write(args.actor):
        insert_row(
            store,
            "cooperage_payments",
            order_id=int(row["id"]),
            amount_cents=amount,
            paid_on=paid_on.isoformat(),
            reference=require_text(args.reference, "reference"),
            notes=optional_text(args.notes),
            created_at=now_iso(),
        )
        _audit(
            store,
            args.actor,
            "cooperage.pay",
            "cooperage_orders",
            int(row["id"]),
            code=row["code"],
            barrel=row["barrel_code"],
            amount=format_money(amount),
        )
    return {"order": order_view(store, get_order(store, args.code), paid_on)}


def close(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    row = get_order(store, args.code)
    _status(row, ("returned",), "only a returned order closes")
    paid = sum(int(p["amount_cents"]) for p in _payments(store, int(row["id"])))
    balance = int(row["actual_cents"]) - paid
    _check(
        balance == 0,
        f"balance {format_money(balance)} is still owed; pay it before"
        " closing the order",
    )
    closed_on = on_date(args)
    return _save(
        store,
        args,
        row,
        "cooperage.close",
        closed_on,
        status="closed",
        closed_on=closed_on.isoformat(),
    )


def cancel(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    row = get_order(store, args.code)
    _status(
        row,
        ("quoted", "approved"),
        "an order at the cooper cannot cancel; the barrel is there",
    )
    return _save(
        store,
        args,
        row,
        "cooperage.cancel",
        on_date(args),
        audit={"reason": require_text(args.reason, "reason")},
        status="cancelled",
        decision_reason=require_text(args.reason, "reason"),
    )


def list_orders(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    sql = _ORDER_SELECT + " WHERE 1 = 1"
    params: list[Any] = []
    for value, column, choices in (
        (args.status, "o.status", STATUSES),
        (args.work, "o.work", WORK_KINDS),
        (args.cooper, "o.cooper", ()),
        (args.barrel, "b.code", ()),
    ):
        if value:
            sql += f" AND {column} = ?"
            params.append(require_choice(value, column, choices) if choices else value)
    as_of = parse_date(args.as_of, "as-of") if args.as_of else date.today()
    rows = store.all(sql + " ORDER BY o.quoted_on, o.id", tuple(params))
    return {"orders": [order_view(store, row, as_of) for row in rows]}


def kinds(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    return {
        "work_kinds": list(WORK_KINDS),
        "toasts": list(TOASTS),
        "approval_headroom_pct": APPROVAL_HEADROOM_PCT,
        "shippable_barrel_statuses": list(SHIPPABLE),
    }


def report(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    as_of = parse_date(args.as_of, "as-of") if args.as_of else date.today()
    rows = store.all(_ORDER_SELECT + " ORDER BY o.quoted_on, o.id")
    views = [order_view(store, row, as_of) for row in rows]
    owed = 0
    spent = 0
    for row in rows:
        if row["actual_cents"] is not None:
            spent += int(row["actual_cents"])
            paid = sum(int(p["amount_cents"]) for p in _payments(store, int(row["id"])))
            owed += int(row["actual_cents"]) - paid
    return {
        "as_of": as_of.isoformat(),
        "orders": len(views),
        **{s: sum(1 for v in views if v["status"] == s) for s in STATUSES},
        "actual_spent": format_money(spent),
        "balance_owed": format_money(owed),
        "late": sum(1 for v in views if v["late_by_days"]),
        "flagged": [v for v in views if v["flags"]],
    }


def register(sub: argparse._SubParsersAction[Any]) -> None:
    top = sub.add_parser(
        "cooperage", help="cooperage work orders: quote, ship, return, pay"
    ).add_subparsers(dest="cooperage_command", required=True)
    p = top.add_parser("quote", help="quote work on an empty barrel")
    p.add_argument("code")
    p.add_argument("--barrel", required=True)
    p.add_argument("--cooper", required=True)
    p.add_argument("--work", required=True, choices=WORK_KINDS)
    p.add_argument("--new-toast", choices=TOASTS)
    p.add_argument("--quoted", required=True)
    p.add_argument("--promised-days", required=True)
    p.add_argument("--warranty-months", default="0")
    p.add_argument("--on", help="quoted YYYY-MM-DD")
    p.add_argument("--notes")
    p.set_defaults(handler=quote)
    p = top.add_parser("approve", help="approve a ceiling over the quote")
    p.add_argument("code")
    p.add_argument("--approved", required=True)
    p.add_argument("--on")
    p.set_defaults(handler=approve)
    p = top.add_parser("ship", help="ship the barrel to the cooper")
    p.add_argument("code")
    p.add_argument("--on", help="shipped YYYY-MM-DD")
    p.set_defaults(handler=ship)
    p = top.add_parser("return", help="barrel back with the actual charge")
    p.add_argument("code")
    p.add_argument("--actual", required=True)
    p.add_argument("--sanitised", action="store_true")
    p.add_argument("--override", help="recorded reason over the ceiling")
    p.add_argument("--on", help="returned YYYY-MM-DD")
    p.set_defaults(handler=receive)
    p = top.add_parser("pay", help="pay against the actual charge")
    p.add_argument("code")
    p.add_argument("--amount", required=True)
    p.add_argument("--reference", required=True)
    p.add_argument("--on", help="paid YYYY-MM-DD")
    p.add_argument("--notes")
    p.set_defaults(handler=pay)
    p = top.add_parser("close", help="close a returned, paid order")
    p.add_argument("code")
    p.add_argument("--on")
    p.set_defaults(handler=close)
    p = top.add_parser("cancel", help="cancel before shipment")
    p.add_argument("code")
    p.add_argument("--reason", required=True)
    p.add_argument("--on")
    p.set_defaults(handler=cancel)
    p = top.add_parser("list", help="list work orders")
    p.add_argument("--status", choices=STATUSES)
    p.add_argument("--work", choices=WORK_KINDS)
    p.add_argument("--cooper")
    p.add_argument("--barrel")
    p.add_argument("--as-of")
    p.set_defaults(handler=list_orders)
    p = top.add_parser("kinds", help="work kinds and ceilings")
    p.set_defaults(handler=kinds)
    p = top.add_parser("report", help="cooperage work across barrels")
    p.add_argument("--as-of")
    p.set_defaults(handler=report)
