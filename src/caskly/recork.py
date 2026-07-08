"""Re-corking clinics: old bottles opened, topped and re-sealed.

A library holding whose inspection verdict is re-cork due cannot
be sold; the cure is a clinic -- bottles are opened under inert
gas, tasted, topped up with wine of the same or a younger vintage,
fitted with a new cork and capsule, and certified. This module
keeps that work honest:

* A clinic takes bottles from one library holding, and only when
  its latest inspection says re-cork due (or no inspection has
  cleared it since). Bottles cannot pass what the holding holds.
* The topping wine is named with its vintage and volume: topping
  with a younger vintage is the accepted practice, topping with
  an older one is not, and the volume per bottle is capped --
  a bottle needing more than the cap is not topped, it is
  condemned, because that much ullage means that much oxidation.
* Work is staged: booked, in clinic, certified, returned. The
  certificate records bottles passed, bottles condemned at the
  bench and the new cork lot; condemned bottles leave the
  holding's count, passed bottles return to it.
* Cost is per bottle quoted, then actual; an actual more than a
  quarter over the quote needs a recorded override, and payment
  is a ledger against the actual. A clinic closes only when the
  bottles are back and the balance is zero.
* Returning writes a fresh sound inspection onto the holding --
  the clinic is the evidence -- so releases unblock exactly when
  the work is done, not when it is promised.
* The report carries clinics by stage, bottles re-corked and
  condemned, topping wine used and money owed.
"""

from __future__ import annotations

import argparse
import sqlite3
from datetime import date
from typing import Any

from caskly.common import entity_auditor, insert_row, int_field, on_date, resolve_ref
from caskly.errors import TransitionError, ValidationError, conflict_or_validation
from caskly.library import get_holding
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

STATUSES = ("booked", "in_clinic", "certified", "returned", "closed", "cancelled")
OPEN_STATUSES = ("booked", "in_clinic", "certified", "returned")
# Topping wine per bottle cap, millilitres: past this the bottle
# is condemned, not topped.
MAX_TOPPING_ML_PER_BOTTLE = 60
# Actual cost may exceed the quote by at most this percent
# without a recorded override.
COST_HEADROOM_PCT = 25
MAX_BOTTLES = 100_000

_audit = entity_auditor("recork")

_CLINIC_SELECT = (
    "SELECT c.*, h.code AS holding_code, h.wine AS holding_wine,"
    " h.vintage AS holding_vintage, h.status AS holding_status"
    " FROM recork_clinics c JOIN library_holdings h ON h.id = c.holding_id"
)


def _check(condition: bool, message: str) -> None:
    if not condition:
        raise ValidationError(message)


def get_clinic(store: Store, ref: str) -> sqlite3.Row:
    return resolve_ref(store, _CLINIC_SELECT, ref, "re-corking clinic", key="c.code")


def _payments(store: Store, clinic_id: int) -> list[sqlite3.Row]:
    return store.all(
        "SELECT * FROM recork_payments WHERE clinic_id = ? ORDER BY paid_on, id",
        (clinic_id,),
    )


def _holding_on_hand(store: Store, holding_id: int) -> int:
    row = store.one(
        "SELECT bottles_laid - bottles_released - bottles_condemned"
        " - bottles_withdrawn AS on_hand FROM library_holdings WHERE id = ?",
        (holding_id,),
    )
    return int(row["on_hand"]) if row else 0


def _latest_verdict(store: Store, holding_id: int) -> str | None:
    row = store.one(
        "SELECT verdict FROM library_inspections WHERE holding_id = ?"
        " ORDER BY inspected_on DESC, id DESC LIMIT 1",
        (holding_id,),
    )
    return str(row["verdict"]) if row else None


def topping_ml_per_bottle(total_ml: int, bottles: int) -> int:
    """Mean topping volume per bottle, rounded half-up, in ml."""
    if bottles <= 0:
        return 0
    return (2 * total_ml + bottles) // (2 * bottles)


def clinic_view(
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
    topping = int(row["topping_ml"])
    data["topping_l"] = format_scaled(topping, 1000)
    topped = int(row["passed"]) if row["passed"] else int(row["bottles"])
    if topping and topped:
        data["topping_ml_per_bottle"] = topping_ml_per_bottle(topping, topped)
    if row["passed"] is not None:
        data["pass_rate_pct"] = (
            int(row["passed"]) * 1000 // int(row["bottles"]) / 10
            if int(row["bottles"])
            else 0.0
        )
    flags: list[str] = []
    if row["status"] in ("booked", "in_clinic") and today > parse_date(
        str(row["promised_on"])
    ):
        flags.append("past-promised-date")
    if actual is not None and int(actual) - paid > 0 and row["status"] == "returned":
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
    **columns: Any,
) -> dict[str, Any]:
    if not all(name.isidentifier() for name in columns):
        raise ValueError(f"unsafe column names {sorted(columns)!r}")
    assignments = ", ".join(f"{name} = ?" for name in columns)
    with store.write(args.actor):
        store.conn.execute(
            f"UPDATE recork_clinics SET {assignments} WHERE id = ?",  # noqa: S608
            (*columns.values(), int(row["id"])),
        )
        _audit(
            store,
            args.actor,
            action,
            "recork_clinics",
            int(row["id"]),
            code=row["code"],
            holding=row["holding_code"],
            **(audit or {}),
        )
    return {"clinic": clinic_view(store, get_clinic(store, str(row["code"])), as_of)}


def _status(row: sqlite3.Row, allowed: tuple[str, ...], what: str) -> None:
    if row["status"] not in allowed:
        raise TransitionError(f"clinic {row['code']} is {row['status']}; {what}")


def book(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    code = require_code(args.code)
    holding = get_holding(store, args.holding)
    _check(
        holding["status"] in ("holding", "releasing"),
        f"holding {holding['code']} is {holding['status']}; only an"
        " open holding goes to clinic",
    )
    verdict = _latest_verdict(store, int(holding["id"]))
    _check(
        verdict == "recork_due",
        f"holding {holding['code']} latest verdict is {verdict or 'none'};"
        " a clinic answers a re-cork-due inspection, not a hunch",
    )
    bottles = int_field(args.bottles, "bottles", minimum=1, maximum=MAX_BOTTLES)
    on_hand = _holding_on_hand(store, int(holding["id"]))
    _check(
        bottles <= on_hand,
        f"booking {bottles} bottles passes the {on_hand} on hand",
    )
    quoted = parse_money(args.quoted_per_bottle, "quoted-per-bottle")
    _check(quoted > 0, "quoted-per-bottle must be positive")
    booked_on = on_date(args)
    promised = parse_date(args.promised_on, "promised-on")
    _check(promised >= booked_on, "promised date precedes the booking")
    open_clinic = store.one(
        "SELECT code FROM recork_clinics WHERE holding_id = ?"
        " AND status IN ('booked', 'in_clinic', 'certified', 'returned')",
        (int(holding["id"]),),
    )
    _check(
        open_clinic is None,
        f"holding {holding['code']} already has open clinic"
        f" {open_clinic['code'] if open_clinic else ''}",
    )
    with store.write(args.actor):
        try:
            clinic_id = insert_row(
                store,
                "recork_clinics",
                code=code,
                holding_id=int(holding["id"]),
                bottles=bottles,
                provider=require_text(args.provider, "provider"),
                quoted_cents=quoted * bottles,
                quoted_per_bottle_cents=quoted,
                booked_on=booked_on.isoformat(),
                promised_on=promised.isoformat(),
                notes=optional_text(args.notes),
                created_at=now_iso(),
            )
        except sqlite3.IntegrityError as exc:
            raise conflict_or_validation(
                exc, f"re-corking clinic {code} already exists"
            ) from exc
        _audit(
            store,
            args.actor,
            "recork.book",
            "recork_clinics",
            clinic_id,
            code=code,
            holding=holding["code"],
            bottles=bottles,
        )
    return {"clinic": clinic_view(store, get_clinic(store, code), booked_on)}


def start(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    row = get_clinic(store, args.code)
    _status(row, ("booked",), "only a booked clinic starts")
    started = on_date(args)
    _check(started >= parse_date(str(row["booked_on"])), "start precedes booking")
    return _save(
        store,
        args,
        row,
        "recork.start",
        started,
        status="in_clinic",
        started_on=started.isoformat(),
    )


def certify(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    row = get_clinic(store, args.code)
    _status(row, ("in_clinic",), "only a clinic in work certifies")
    passed = int_field(args.passed, "passed", minimum=0, maximum=MAX_BOTTLES)
    condemned = int_field(args.condemned, "condemned", minimum=0, maximum=MAX_BOTTLES)
    _check(
        passed + condemned == int(row["bottles"]),
        f"passed {passed} plus condemned {condemned} must account for"
        f" all {row['bottles']} bottles booked",
    )
    topping_vintage = int_field(
        args.topping_vintage, "topping-vintage", minimum=1900, maximum=2100
    )
    _check(
        topping_vintage >= int(row["holding_vintage"]),
        f"topping wine {topping_vintage} is older than the holding"
        f" {row['holding_vintage']}; top with the same or a younger vintage",
    )
    topping_ml = parse_scaled(args.topping_l, "topping-l", 1000, minimum=0)
    per_bottle = topping_ml_per_bottle(topping_ml, passed) if passed else 0
    _check(
        per_bottle <= MAX_TOPPING_ML_PER_BOTTLE,
        f"topping {per_bottle} ml a bottle passes the"
        f" {MAX_TOPPING_ML_PER_BOTTLE} ml cap; that much ullage is"
        " condemnation, not topping",
    )
    actual = parse_money(args.actual, "actual")
    _check(actual >= 0, "actual cannot be negative")
    ceiling = int(row["quoted_cents"]) * (100 + COST_HEADROOM_PCT) // 100
    override = optional_text(args.override)
    _check(
        actual <= ceiling or bool(override),
        f"actual {format_money(actual)} passes the ceiling"
        f" {format_money(ceiling)} ({COST_HEADROOM_PCT}% over quote);"
        " record an --override",
    )
    certified_on = on_date(args)
    _check(
        certified_on >= parse_date(str(row["started_on"])),
        "certification precedes the clinic start",
    )
    return _save(
        store,
        args,
        row,
        "recork.certify",
        certified_on,
        audit={"passed": passed, "condemned": condemned},
        status="certified",
        certified_on=certified_on.isoformat(),
        passed=passed,
        condemned=condemned,
        topping_vintage=topping_vintage,
        topping_ml=topping_ml,
        cork_lot=require_text(args.cork_lot, "cork-lot"),
        actual_cents=actual,
        override_reason=override,
    )


def return_bottles(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    row = get_clinic(store, args.code)
    _status(row, ("certified",), "only a certified clinic returns")
    returned_on = on_date(args)
    _check(
        returned_on >= parse_date(str(row["certified_on"])),
        "return precedes certification",
    )
    condemned = int(row["condemned"] or 0)
    passed = int(row["passed"] or 0)
    with store.write(args.actor):
        if condemned:
            store.conn.execute(
                "UPDATE library_holdings SET bottles_condemned ="
                " bottles_condemned + ? WHERE id = ?",
                (condemned, int(row["holding_id"])),
            )
        # The clinic is the evidence: a fresh sound inspection on
        # the passed bottles clears the re-cork-due verdict.
        if passed:
            insert_row(
                store,
                "library_inspections",
                holding_id=int(row["holding_id"]),
                inspected_on=returned_on.isoformat(),
                sampled=passed,
                seeping=0,
                condemned=0,
                ullage_mm_x10=50,
                verdict="sound",
                notes=f"re-corked at clinic {row['code']}",
                created_at=now_iso(),
            )
        store.conn.execute(
            "UPDATE recork_clinics SET status = 'returned',"
            " returned_on = ? WHERE id = ?",
            (returned_on.isoformat(), int(row["id"])),
        )
        _audit(
            store,
            args.actor,
            "recork.return",
            "recork_clinics",
            int(row["id"]),
            code=row["code"],
            holding=row["holding_code"],
            passed=passed,
            condemned=condemned,
        )
    return {"clinic": clinic_view(store, get_clinic(store, args.code), returned_on)}


def pay(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    row = get_clinic(store, args.code)
    _status(row, ("returned",), "payment follows the bottles home")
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
            "recork_payments",
            clinic_id=int(row["id"]),
            amount_cents=amount,
            paid_on=paid_on.isoformat(),
            reference=require_text(args.reference, "reference"),
            notes=optional_text(args.notes),
            created_at=now_iso(),
        )
        _audit(
            store,
            args.actor,
            "recork.pay",
            "recork_clinics",
            int(row["id"]),
            code=row["code"],
            holding=row["holding_code"],
            amount=format_money(amount),
        )
    return {"clinic": clinic_view(store, get_clinic(store, args.code), paid_on)}


def close(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    row = get_clinic(store, args.code)
    _status(row, ("returned",), "only a returned clinic closes")
    paid = sum(int(p["amount_cents"]) for p in _payments(store, int(row["id"])))
    balance = int(row["actual_cents"]) - paid
    _check(
        balance == 0,
        f"balance {format_money(balance)} is still owed; pay it before closing",
    )
    closed_on = on_date(args)
    return _save(
        store,
        args,
        row,
        "recork.close",
        closed_on,
        status="closed",
        closed_on=closed_on.isoformat(),
    )


def cancel(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    row = get_clinic(store, args.code)
    _status(row, ("booked",), "a clinic in work cannot cancel")
    return _save(
        store,
        args,
        row,
        "recork.cancel",
        on_date(args),
        audit={"reason": require_text(args.reason, "reason")},
        status="cancelled",
        decision_reason=require_text(args.reason, "reason"),
    )


def list_clinics(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    sql = _CLINIC_SELECT + " WHERE 1 = 1"
    params: list[Any] = []
    for value, column, choices in (
        (args.status, "c.status", STATUSES),
        (args.holding, "h.code", ()),
        (args.provider, "c.provider", ()),
    ):
        if value:
            sql += f" AND {column} = ?"
            params.append(require_choice(value, column, choices) if choices else value)
    as_of = parse_date(args.as_of, "as-of") if args.as_of else date.today()
    rows = store.all(sql + " ORDER BY c.booked_on, c.id", tuple(params))
    return {"clinics": [clinic_view(store, row, as_of) for row in rows]}


def kinds(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    return {
        "statuses": list(STATUSES),
        "max_topping_ml_per_bottle": MAX_TOPPING_ML_PER_BOTTLE,
        "cost_headroom_pct": COST_HEADROOM_PCT,
    }


def report(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    as_of = parse_date(args.as_of, "as-of") if args.as_of else date.today()
    rows = store.all(_CLINIC_SELECT + " ORDER BY c.booked_on, c.id")
    views = [clinic_view(store, row, as_of) for row in rows]
    owed = 0
    for row in rows:
        if row["actual_cents"] is not None:
            paid = sum(int(p["amount_cents"]) for p in _payments(store, int(row["id"])))
            owed += int(row["actual_cents"]) - paid
    return {
        "as_of": as_of.isoformat(),
        "clinics": len(views),
        **{s: sum(1 for v in views if v["status"] == s) for s in STATUSES},
        "bottles_recorked": sum(int(r["passed"] or 0) for r in rows),
        "bottles_condemned": sum(int(r["condemned"] or 0) for r in rows),
        "topping_l": format_scaled(sum(int(r["topping_ml"]) for r in rows), 1000),
        "balance_owed": format_money(owed),
        "flagged": [v for v in views if v["flags"]],
    }


def register(sub: argparse._SubParsersAction[Any]) -> None:
    top = sub.add_parser(
        "recork", help="re-corking clinics for library holdings"
    ).add_subparsers(dest="recork_command", required=True)
    p = top.add_parser("book", help="book a clinic for a re-cork-due holding")
    p.add_argument("code")
    p.add_argument("--holding", required=True)
    p.add_argument("--bottles", required=True)
    p.add_argument("--provider", required=True)
    p.add_argument("--quoted-per-bottle", required=True)
    p.add_argument("--promised-on", required=True)
    p.add_argument("--on", help="booked YYYY-MM-DD")
    p.add_argument("--notes")
    p.set_defaults(handler=book)
    p = top.add_parser("start", help="bottles into the clinic")
    p.add_argument("code")
    p.add_argument("--on")
    p.set_defaults(handler=start)
    p = top.add_parser("certify", help="certify passed and condemned bottles")
    p.add_argument("code")
    p.add_argument("--passed", required=True)
    p.add_argument("--condemned", default="0")
    p.add_argument("--topping-vintage", required=True)
    p.add_argument("--topping-l", required=True)
    p.add_argument("--cork-lot", required=True)
    p.add_argument("--actual", required=True)
    p.add_argument("--override", help="recorded reason over the cost ceiling")
    p.add_argument("--on", help="certified YYYY-MM-DD")
    p.set_defaults(handler=certify)
    p = top.add_parser("return", help="bottles home; clears the verdict")
    p.add_argument("code")
    p.add_argument("--on", help="returned YYYY-MM-DD")
    p.set_defaults(handler=return_bottles)
    p = top.add_parser("pay", help="pay against the actual cost")
    p.add_argument("code")
    p.add_argument("--amount", required=True)
    p.add_argument("--reference", required=True)
    p.add_argument("--on", help="paid YYYY-MM-DD")
    p.add_argument("--notes")
    p.set_defaults(handler=pay)
    p = top.add_parser("close", help="close a returned, paid clinic")
    p.add_argument("code")
    p.add_argument("--on")
    p.set_defaults(handler=close)
    p = top.add_parser("cancel", help="cancel before work starts")
    p.add_argument("code")
    p.add_argument("--reason", required=True)
    p.add_argument("--on")
    p.set_defaults(handler=cancel)
    p = top.add_parser("list", help="list clinics")
    p.add_argument("--status", choices=STATUSES)
    p.add_argument("--holding")
    p.add_argument("--provider")
    p.add_argument("--as-of")
    p.set_defaults(handler=list_clinics)
    p = top.add_parser("kinds", help="topping cap and cost ceiling")
    p.set_defaults(handler=kinds)
    p = top.add_parser("report", help="clinics across holdings")
    p.add_argument("--as-of")
    p.set_defaults(handler=report)
