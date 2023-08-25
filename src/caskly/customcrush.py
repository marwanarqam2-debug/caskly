"""Custom crush: contract winemaking for third-party clients.

Neighbours without a winery bring fruit; the estate crushes,
ferments, ages and bottles it for a fee. The wine is never the
estate's, so the discipline is segregation and billing:

* clients and per-vintage contracts carry the commercial terms up
  front -- contracted tonnes, a crush rate per tonne, a tolerance
  band for the inevitable vintage variance, and which services
  (crush only, full winemaking, storage, bottling) are included;
* fruit intakes book against an active contract only, check the
  cumulative tonnage against the tolerance ceiling inside the
  write transaction, and record rejected fruit separately so
  yield is computed on accepted tonnes;
* each intake can be assigned to a segregated client lot; client
  wine volume is tracked per contract and can only leave through
  a release, never by editing a balance;
* billable operations (pressing, racking, filtration, bottling,
  storage months) price from a rate card frozen on the contract,
  and charges accumulate in a ledger with payments against it;
* release of finished wine is gated on a settled balance -- the
  estate does not hand over wine it has not been paid to make --
  unless a written override is recorded;
* the report derives yield in litres per tonne, contract
  fulfilment, charges, payments and outstanding balance per
  contract, and flags contracts over tolerance or holding wine
  against an unpaid balance.
"""

from __future__ import annotations

import argparse
import sqlite3
from datetime import date
from typing import Any

from caskly.common import entity_auditor, litres, on_date, parse_litres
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
    format_scaled,
    now_iso,
    optional_text,
    parse_money,
    parse_scaled,
    percent,
    require_choice,
    require_code,
    require_int,
    require_text,
)

CLIENT_STATUSES = ("active", "suspended")
CONTRACT_STATUSES = ("draft", "active", "completed", "cancelled")
SERVICES = ("crush_only", "full_winemaking", "storage", "bottling")
OPERATIONS = (
    "pressing",
    "racking",
    "filtration",
    "cold_stabilisation",
    "bottling",
    "storage_month",
    "lab_analysis",
    "other",
)
CHARGE_KINDS = ("crush", "operation", "storage", "adjustment")

_audit = entity_auditor("custom_crush")


def get_client(store: Store, ref: str) -> sqlite3.Row:
    row = store.one(
        "SELECT * FROM crush_clients WHERE code = ? COLLATE NOCASE OR id = ?",
        (ref, int(ref) if ref.isdigit() else -1),
    )
    if row is None:
        raise NotFoundError(f"no custom-crush client {ref!r}")
    return row


def get_contract(store: Store, ref: str) -> sqlite3.Row:
    row = store.one(
        "SELECT k.*, c.code AS client_code, c.name AS client_name,"
        " c.status AS client_status FROM crush_contracts k"
        " JOIN crush_clients c ON c.id = k.client_id"
        " WHERE k.code = ? COLLATE NOCASE OR k.id = ?",
        (ref, int(ref) if ref.isdigit() else -1),
    )
    if row is None:
        raise NotFoundError(f"no custom-crush contract {ref!r}")
    return row


def _tonnes(kg_grams: int) -> str:
    return format_scaled(kg_grams, 1_000_000)


def _contract_totals(store: Store, contract_id: int) -> dict[str, int]:
    row = store.one(
        "SELECT COALESCE(SUM(kg_grams), 0) AS kg,"
        " COALESCE(SUM(rejected_kg_grams), 0) AS rejected,"
        " COALESCE(SUM(juice_ml), 0) AS juice FROM crush_intakes"
        " WHERE contract_id = ?",
        (contract_id,),
    )
    charges = int(
        store.scalar(
            "SELECT COALESCE(SUM(amount_cents), 0) FROM crush_charges"
            " WHERE contract_id = ?",
            (contract_id,),
        )
        or 0
    )
    payments = int(
        store.scalar(
            "SELECT COALESCE(SUM(amount_cents), 0) FROM crush_payments"
            " WHERE contract_id = ?",
            (contract_id,),
        )
        or 0
    )
    released = int(
        store.scalar(
            "SELECT COALESCE(SUM(volume_ml), 0) FROM crush_releases"
            " WHERE contract_id = ?",
            (contract_id,),
        )
        or 0
    )
    if row is None:  # aggregate always returns one row
        raise ValidationError("contract totals unavailable")
    return {
        "kg_grams": int(row["kg"]),
        "rejected_kg_grams": int(row["rejected"]),
        "juice_ml": int(row["juice"]),
        "charges_cents": charges,
        "payments_cents": payments,
        "released_ml": released,
    }


def contract_view(store: Store, contract: sqlite3.Row) -> dict[str, Any]:
    totals = _contract_totals(store, int(contract["id"]))
    contracted_g = int(contract["contracted_kg_grams"])
    accepted_g = totals["kg_grams"] - totals["rejected_kg_grams"]
    balance = totals["charges_cents"] - totals["payments_cents"]
    yield_l_per_t = None
    if accepted_g > 0 and totals["juice_ml"] > 0:
        # ml per gram x 1000 == litres per tonne; x10 more for display.
        yield_l_per_t = format_scaled(totals["juice_ml"] * 10000 // accepted_g, 10)
    return {
        "id": int(contract["id"]),
        "code": contract["code"],
        "client": contract["client_code"],
        "vintage": int(contract["vintage"]),
        "variety": contract["variety"],
        "service": contract["service"],
        "status": contract["status"],
        "contracted_tonnes": _tonnes(contracted_g),
        "received_tonnes": _tonnes(totals["kg_grams"]),
        "rejected_tonnes": _tonnes(totals["rejected_kg_grams"]),
        "accepted_tonnes": _tonnes(accepted_g),
        "fulfilment_pct": percent(totals["kg_grams"], contracted_g),
        "tolerance_pct": format_scaled(int(contract["tolerance_pct_x10"]), 10),
        "crush_rate_per_tonne": format_money(
            int(contract["crush_rate_cents_per_tonne"])
        ),
        "juice_l": litres(totals["juice_ml"]),
        "yield_l_per_tonne": yield_l_per_t,
        "wine_held_l": litres(totals["juice_ml"] - totals["released_ml"]),
        "released_l": litres(totals["released_ml"]),
        "charges": format_money(totals["charges_cents"]),
        "payments": format_money(totals["payments_cents"]),
        "balance": format_money(balance),
        "notes": contract["notes"],
    }


def client_add(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    code = require_code(args.code)
    name = require_text(args.name, "name")
    on = on_date(args)
    with store.write(args.actor):
        try:
            store.conn.execute(
                "INSERT INTO crush_clients (code, name, licence_no,"
                " contact, status, notes, actor, created_at)"
                " VALUES (?, ?, ?, ?, 'active', ?, ?, ?)",
                (
                    code,
                    name,
                    optional_text(args.licence_no),
                    optional_text(args.contact),
                    optional_text(args.notes),
                    args.actor,
                    now_iso(),
                ),
            )
        except sqlite3.IntegrityError as exc:
            raise conflict_or_validation(
                exc, f"custom-crush client {code!r} already exists"
            ) from exc
        client = get_client(store, code)
        _audit(
            store,
            args.actor,
            "client_add",
            "crush_clients",
            int(client["id"]),
            code=code,
        )
    return {
        "client": {
            "id": int(client["id"]),
            "code": code,
            "name": name,
            "licence_no": optional_text(args.licence_no),
            "contact": optional_text(args.contact),
            "status": "active",
            "since": on.isoformat(),
        }
    }


def client_status(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    status = require_choice(args.status, "status", CLIENT_STATUSES)
    with store.write(args.actor):
        client = get_client(store, args.client)
        if client["status"] == status:
            raise TransitionError(f"client {client['code']} is already {status}")
        store.conn.execute(
            "UPDATE crush_clients SET status = ? WHERE id = ?",
            (status, client["id"]),
        )
        _audit(
            store,
            args.actor,
            "client_status",
            "crush_clients",
            int(client["id"]),
            code=client["code"],
            status=status,
        )
    return {"client": {"code": client["code"], "status": status}}


def contract_add(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    code = require_code(args.code)
    vintage = require_int(args.vintage, "vintage", minimum=1900, maximum=2100)
    variety = require_text(args.variety, "variety")
    service = require_choice(args.service, "service", SERVICES)
    contracted_g = parse_scaled(args.tonnes, "tonnes", 1_000_000, minimum=1)
    rate_cents = parse_money(args.rate_per_tonne, "rate-per-tonne")
    if rate_cents < 0:
        raise ValidationError("rate-per-tonne cannot be negative")
    tolerance_x10 = parse_scaled(
        args.tolerance_pct, "tolerance-pct", 10, minimum=0, maximum=1000
    )
    with store.write(args.actor):
        client = get_client(store, args.client)
        if client["status"] != "active":
            raise TransitionError(
                f"client {client['code']} is {client['status']};" " no new contracts"
            )
        try:
            store.conn.execute(
                "INSERT INTO crush_contracts (code, client_id, vintage,"
                " variety, service, status, contracted_kg_grams,"
                " crush_rate_cents_per_tonne, tolerance_pct_x10, notes,"
                " actor, created_at)"
                " VALUES (?, ?, ?, ?, ?, 'draft', ?, ?, ?, ?, ?, ?)",
                (
                    code,
                    client["id"],
                    vintage,
                    variety,
                    service,
                    contracted_g,
                    rate_cents,
                    tolerance_x10,
                    optional_text(args.notes),
                    args.actor,
                    now_iso(),
                ),
            )
        except sqlite3.IntegrityError as exc:
            raise conflict_or_validation(
                exc, f"custom-crush contract {code!r} already exists"
            ) from exc
        contract = get_contract(store, code)
        _audit(
            store,
            args.actor,
            "contract_add",
            "crush_contracts",
            int(contract["id"]),
            code=code,
            client=client["code"],
            vintage=vintage,
        )
    return {"contract": contract_view(store, get_contract(store, code))}


def contract_status(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    target = require_choice(args.status, "status", CONTRACT_STATUSES)
    reason = optional_text(args.reason)
    with store.write(args.actor):
        contract = get_contract(store, args.contract)
        current = str(contract["status"])
        allowed = {
            "draft": ("active", "cancelled"),
            "active": ("completed", "cancelled"),
            "completed": (),
            "cancelled": (),
        }[current]
        if target not in allowed:
            raise TransitionError(
                f"contract {contract['code']} is {current};"
                f" it cannot become {target}"
            )
        if target == "completed":
            totals = _contract_totals(store, int(contract["id"]))
            balance = totals["charges_cents"] - totals["payments_cents"]
            held = totals["juice_ml"] - totals["released_ml"]
            if balance > 0 and not reason:
                raise TransitionError(
                    f"contract {contract['code']} still owes"
                    f" {format_money(balance)}; settle or record a reason"
                )
            if held > 0 and not reason:
                raise TransitionError(
                    f"contract {contract['code']} still holds"
                    f" {litres(held)} L of client wine; release it"
                    " or record a reason"
                )
        if target == "cancelled" and not reason:
            raise ValidationError("cancelling a contract needs a reason")
        store.conn.execute(
            "UPDATE crush_contracts SET status = ? WHERE id = ?",
            (target, contract["id"]),
        )
        _audit(
            store,
            args.actor,
            "contract_status",
            "crush_contracts",
            int(contract["id"]),
            code=contract["code"],
            status=target,
            reason=reason,
        )
    return {"contract": contract_view(store, get_contract(store, args.contract))}


def contract_list(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    rows = store.all(
        "SELECT k.*, c.code AS client_code, c.name AS client_name,"
        " c.status AS client_status FROM crush_contracts k"
        " JOIN crush_clients c ON c.id = k.client_id ORDER BY k.code"
    )
    if args.status:
        status = require_choice(args.status, "status", CONTRACT_STATUSES)
        rows = [r for r in rows if r["status"] == status]
    return {
        "contracts": [contract_view(store, r) for r in rows],
        "count": len(rows),
    }


def _charge(
    store: Store,
    contract: sqlite3.Row,
    kind: str,
    description: str,
    amount_cents: int,
    on: date,
    actor: str,
) -> int:
    cursor = store.conn.execute(
        "INSERT INTO crush_charges (contract_id, kind, description,"
        " amount_cents, charged_on, actor, created_at)"
        " VALUES (?, ?, ?, ?, ?, ?, ?)",
        (
            contract["id"],
            kind,
            description,
            amount_cents,
            on.isoformat(),
            actor,
            now_iso(),
        ),
    )
    return int(cursor.lastrowid or 0)


def intake_add(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    kg_grams = parse_scaled(args.kg, "kg", 1000, minimum=1)
    rejected_g = (
        parse_scaled(args.rejected_kg, "rejected-kg", 1000, minimum=0)
        if args.rejected_kg
        else 0
    )
    if rejected_g > kg_grams:
        raise ValidationError("rejected-kg cannot exceed kg received")
    juice_ml = parse_litres(args.juice_l, "juice-l") if args.juice_l else 0
    brix_x10 = (
        parse_scaled(args.brix, "brix", 10, minimum=0, maximum=400)
        if args.brix
        else None
    )
    on = on_date(args)
    with store.write(args.actor):
        contract = get_contract(store, args.contract)
        if contract["status"] != "active":
            raise TransitionError(
                f"contract {contract['code']} is {contract['status']};"
                " fruit books against an active contract only"
            )
        if on.year != int(contract["vintage"]):
            raise ValidationError(
                f"intake dated {on.isoformat()} is outside the"
                f" {contract['vintage']} vintage of {contract['code']}"
            )
        totals = _contract_totals(store, int(contract["id"]))
        contracted_g = int(contract["contracted_kg_grams"])
        ceiling_g = (
            contracted_g + contracted_g * int(contract["tolerance_pct_x10"]) // 1000
        )
        if totals["kg_grams"] + kg_grams > ceiling_g:
            raise TransitionError(
                f"intake would take {contract['code']} to"
                f" {_tonnes(totals['kg_grams'] + kg_grams)} t, past the"
                f" {_tonnes(ceiling_g)} t ceiling"
                f" ({_tonnes(contracted_g)} t +"
                f" {format_scaled(int(contract['tolerance_pct_x10']), 10)}%"
                " tolerance); amend the contract first"
            )
        accepted_g = kg_grams - rejected_g
        # Plausible juice yield window, as for estate crush.
        if juice_ml and accepted_g:
            ml_per_kg = juice_ml * 1000 // accepted_g
            if ml_per_kg < 300 or ml_per_kg > 900:
                raise ValidationError(
                    f"juice yield {ml_per_kg} ml/kg is outside the"
                    " plausible 300-900 window; check the units"
                )
        cursor = store.conn.execute(
            "INSERT INTO crush_intakes (contract_id, received_on,"
            " source, kg_grams, rejected_kg_grams, brix_x10, juice_ml,"
            " lot_ref, notes, actor, created_at)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                contract["id"],
                on.isoformat(),
                optional_text(args.source),
                kg_grams,
                rejected_g,
                brix_x10,
                juice_ml,
                optional_text(args.lot_ref),
                optional_text(args.notes),
                args.actor,
                now_iso(),
            ),
        )
        intake_id = int(cursor.lastrowid or 0)
        # Crush is billed on accepted tonnes at the contract rate.
        charge_cents = (
            accepted_g * int(contract["crush_rate_cents_per_tonne"]) // 1_000_000
        )
        charge_id = _charge(
            store,
            contract,
            "crush",
            f"crush {_tonnes(accepted_g)} t accepted"
            f" ({_tonnes(rejected_g)} t rejected)",
            charge_cents,
            on,
            args.actor,
        )
        _audit(
            store,
            args.actor,
            "intake_add",
            "crush_contracts",
            int(contract["id"]),
            code=contract["code"],
            kg=format_scaled(kg_grams, 1000),
            charge=format_money(charge_cents),
        )
    return {
        "intake": {
            "id": intake_id,
            "contract": contract["code"],
            "received_on": on.isoformat(),
            "received_tonnes": _tonnes(kg_grams),
            "rejected_tonnes": _tonnes(rejected_g),
            "accepted_tonnes": _tonnes(accepted_g),
            "juice_l": litres(juice_ml),
            "crush_charge": format_money(charge_cents),
            "charge_id": charge_id,
        },
        "contract": contract_view(store, get_contract(store, args.contract)),
    }


def operation_add(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    operation = require_choice(args.operation, "operation", OPERATIONS)
    quantity = parse_scaled(args.quantity, "quantity", 100, minimum=1)
    unit = require_text(args.unit, "unit", max_len=32)
    rate_cents = parse_money(args.rate, "rate")
    if rate_cents < 0:
        raise ValidationError("rate cannot be negative")
    on = on_date(args)
    amount_cents = quantity * rate_cents // 100
    with store.write(args.actor):
        contract = get_contract(store, args.contract)
        if contract["status"] not in ("active",):
            raise TransitionError(
                f"contract {contract['code']} is {contract['status']};"
                " operations book against an active contract"
            )
        if operation == "bottling" and contract["service"] not in (
            "full_winemaking",
            "bottling",
        ):
            raise TransitionError(
                f"contract {contract['code']} is"
                f" {contract['service']}; bottling is not included"
            )
        if operation == "storage_month" and contract["service"] not in (
            "full_winemaking",
            "storage",
            "bottling",
        ):
            raise TransitionError(
                f"contract {contract['code']} is"
                f" {contract['service']}; storage is not included"
            )
        cursor = store.conn.execute(
            "INSERT INTO crush_operations (contract_id, operation,"
            " quantity_x100, unit, rate_cents, amount_cents, done_on,"
            " notes, actor, created_at)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                contract["id"],
                operation,
                quantity,
                unit,
                rate_cents,
                amount_cents,
                on.isoformat(),
                optional_text(args.notes),
                args.actor,
                now_iso(),
            ),
        )
        operation_id = int(cursor.lastrowid or 0)
        kind = "storage" if operation == "storage_month" else "operation"
        _charge(
            store,
            contract,
            kind,
            f"{operation} {format_scaled(quantity, 100)} {unit}"
            f" @ {format_money(rate_cents)}",
            amount_cents,
            on,
            args.actor,
        )
        _audit(
            store,
            args.actor,
            "operation_add",
            "crush_contracts",
            int(contract["id"]),
            code=contract["code"],
            operation=operation,
            amount=format_money(amount_cents),
        )
    return {
        "operation": {
            "id": operation_id,
            "contract": contract["code"],
            "operation": operation,
            "quantity": format_scaled(quantity, 100),
            "unit": unit,
            "amount": format_money(amount_cents),
            "done_on": on.isoformat(),
        },
        "contract": contract_view(store, get_contract(store, args.contract)),
    }


def payment_add(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    amount_cents = parse_money(args.amount, "amount")
    if amount_cents <= 0:
        raise ValidationError("amount must be positive")
    on = on_date(args)
    with store.write(args.actor):
        contract = get_contract(store, args.contract)
        if contract["status"] == "cancelled":
            raise TransitionError(f"contract {contract['code']} is cancelled")
        totals = _contract_totals(store, int(contract["id"]))
        balance = totals["charges_cents"] - totals["payments_cents"]
        if amount_cents > balance:
            raise ValidationError(
                f"payment {format_money(amount_cents)} exceeds the"
                f" {format_money(balance)} balance on {contract['code']}"
            )
        cursor = store.conn.execute(
            "INSERT INTO crush_payments (contract_id, amount_cents,"
            " method, paid_on, notes, actor, created_at)"
            " VALUES (?, ?, ?, ?, ?, ?, ?)",
            (
                contract["id"],
                amount_cents,
                optional_text(args.method) or "transfer",
                on.isoformat(),
                optional_text(args.notes),
                args.actor,
                now_iso(),
            ),
        )
        payment_id = int(cursor.lastrowid or 0)
        _audit(
            store,
            args.actor,
            "payment_add",
            "crush_contracts",
            int(contract["id"]),
            code=contract["code"],
            amount=format_money(amount_cents),
        )
    return {
        "payment": {
            "id": payment_id,
            "contract": contract["code"],
            "amount": format_money(amount_cents),
            "paid_on": on.isoformat(),
        },
        "contract": contract_view(store, get_contract(store, args.contract)),
    }


def release_add(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    volume_ml = parse_litres(args.volume_l, "volume-l")
    if volume_ml <= 0:
        raise ValidationError("volume-l must be positive")
    reason = optional_text(args.reason)
    on = on_date(args)
    with store.write(args.actor):
        contract = get_contract(store, args.contract)
        if contract["status"] not in ("active", "completed"):
            raise TransitionError(
                f"contract {contract['code']} is {contract['status']};"
                " no wine leaves on it"
            )
        totals = _contract_totals(store, int(contract["id"]))
        held_ml = totals["juice_ml"] - totals["released_ml"]
        if volume_ml > held_ml:
            raise InsufficientError(
                f"contract {contract['code']} holds {litres(held_ml)} L"
                f" of client wine; cannot release {litres(volume_ml)} L"
            )
        balance = totals["charges_cents"] - totals["payments_cents"]
        if balance > 0 and not reason:
            raise TransitionError(
                f"contract {contract['code']} owes"
                f" {format_money(balance)}; the estate does not release"
                " wine it has not been paid to make"
                " (or record an override reason)"
            )
        cursor = store.conn.execute(
            "INSERT INTO crush_releases (contract_id, volume_ml,"
            " released_on, destination, override_reason, notes, actor,"
            " created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (
                contract["id"],
                volume_ml,
                on.isoformat(),
                optional_text(args.destination),
                reason,
                optional_text(args.notes),
                args.actor,
                now_iso(),
            ),
        )
        release_id = int(cursor.lastrowid or 0)
        _audit(
            store,
            args.actor,
            "release_add",
            "crush_contracts",
            int(contract["id"]),
            code=contract["code"],
            volume_l=litres(volume_ml),
            override=bool(reason),
        )
    return {
        "release": {
            "id": release_id,
            "contract": contract["code"],
            "volume_l": litres(volume_ml),
            "released_on": on.isoformat(),
            "override_reason": reason,
        },
        "contract": contract_view(store, get_contract(store, args.contract)),
    }


def statement(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    contract = get_contract(store, args.contract)
    charges = store.all(
        "SELECT * FROM crush_charges WHERE contract_id = ?" " ORDER BY charged_on, id",
        (contract["id"],),
    )
    payments = store.all(
        "SELECT * FROM crush_payments WHERE contract_id = ?" " ORDER BY paid_on, id",
        (contract["id"],),
    )
    return {
        "contract": contract_view(store, contract),
        "charges": [
            {
                "id": int(c["id"]),
                "kind": c["kind"],
                "description": c["description"],
                "amount": format_money(int(c["amount_cents"])),
                "charged_on": c["charged_on"],
            }
            for c in charges
        ],
        "payments": [
            {
                "id": int(p["id"]),
                "amount": format_money(int(p["amount_cents"])),
                "method": p["method"],
                "paid_on": p["paid_on"],
            }
            for p in payments
        ],
    }


def report(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    on = on_date(args)
    rows = store.all(
        "SELECT k.*, c.code AS client_code, c.name AS client_name,"
        " c.status AS client_status FROM crush_contracts k"
        " JOIN crush_clients c ON c.id = k.client_id ORDER BY k.code"
    )
    contracts = []
    total_balance = 0
    total_held_ml = 0
    for contract in rows:
        view = contract_view(store, contract)
        totals = _contract_totals(store, int(contract["id"]))
        balance = totals["charges_cents"] - totals["payments_cents"]
        held_ml = totals["juice_ml"] - totals["released_ml"]
        total_balance += max(balance, 0)
        total_held_ml += held_ml
        flags: list[str] = []
        contracted_g = int(contract["contracted_kg_grams"])
        if totals["kg_grams"] > contracted_g:
            flags.append("over_contracted_tonnes")
        if held_ml > 0 and balance > 0:
            flags.append("wine_held_against_balance")
        if contract["status"] == "active" and totals["kg_grams"] == 0:
            flags.append("no_fruit_received")
        view["flags"] = flags
        contracts.append(view)
    return {
        "as_of": on.isoformat(),
        "contracts": contracts,
        "count": len(contracts),
        "total_outstanding": format_money(total_balance),
        "total_client_wine_held_l": litres(total_held_ml),
    }


def register(sub: argparse._SubParsersAction[Any]) -> None:
    crush = sub.add_parser(
        "custom-crush", help="contract winemaking for third-party clients"
    ).add_subparsers(dest="custom_crush_command", required=True)

    p = crush.add_parser("client-add", help="register a custom-crush client")
    p.add_argument("code")
    p.add_argument("--name", required=True)
    p.add_argument("--licence-no")
    p.add_argument("--contact")
    p.add_argument("--on")
    p.add_argument("--notes")
    p.set_defaults(handler=client_add)

    p = crush.add_parser("client-status", help="suspend or reactivate a client")
    p.add_argument("client")
    p.add_argument("status", choices=CLIENT_STATUSES)
    p.set_defaults(handler=client_status)

    p = crush.add_parser("contract-add", help="draft a per-vintage contract")
    p.add_argument("code")
    p.add_argument("--client", required=True)
    p.add_argument("--vintage", type=int, required=True)
    p.add_argument("--variety", required=True)
    p.add_argument("--service", default="full_winemaking", choices=SERVICES)
    p.add_argument("--tonnes", required=True)
    p.add_argument("--rate-per-tonne", required=True)
    p.add_argument("--tolerance-pct", default="10")
    p.add_argument("--notes")
    p.set_defaults(handler=contract_add)

    p = crush.add_parser("contract-status", help="activate/complete/cancel")
    p.add_argument("contract")
    p.add_argument("status", choices=CONTRACT_STATUSES)
    p.add_argument("--reason")
    p.set_defaults(handler=contract_status)

    p = crush.add_parser("contract-list", help="list contracts")
    p.add_argument("--status", choices=CONTRACT_STATUSES)
    p.set_defaults(handler=contract_list)

    p = crush.add_parser("intake-add", help="book a fruit delivery")
    p.add_argument("contract")
    p.add_argument("--kg", required=True)
    p.add_argument("--rejected-kg")
    p.add_argument("--juice-l")
    p.add_argument("--brix")
    p.add_argument("--source")
    p.add_argument("--lot-ref")
    p.add_argument("--on")
    p.add_argument("--notes")
    p.set_defaults(handler=intake_add)

    p = crush.add_parser("operation-add", help="billable cellar operation")
    p.add_argument("contract")
    p.add_argument("--operation", required=True, choices=OPERATIONS)
    p.add_argument("--quantity", required=True)
    p.add_argument("--unit", required=True)
    p.add_argument("--rate", required=True)
    p.add_argument("--on")
    p.add_argument("--notes")
    p.set_defaults(handler=operation_add)

    p = crush.add_parser("payment-add", help="record a client payment")
    p.add_argument("contract")
    p.add_argument("--amount", required=True)
    p.add_argument("--method")
    p.add_argument("--on")
    p.add_argument("--notes")
    p.set_defaults(handler=payment_add)

    p = crush.add_parser("release-add", help="release finished client wine")
    p.add_argument("contract")
    p.add_argument("--volume-l", required=True)
    p.add_argument("--destination")
    p.add_argument("--reason", help="override for an unpaid balance")
    p.add_argument("--on")
    p.add_argument("--notes")
    p.set_defaults(handler=release_add)

    p = crush.add_parser("statement", help="charges and payments for a contract")
    p.add_argument("contract")
    p.set_defaults(handler=statement)

    p = crush.add_parser("report", help="fulfilment, balances and held wine")
    p.add_argument("--on")
    p.set_defaults(handler=report)
