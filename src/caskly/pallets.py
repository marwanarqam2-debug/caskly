"""Pallet hire: the pool charges by the pallet-day, so count them.

Cases leave on hired pallets and the pool (CHEP-style) bills for
every day a pallet is out, so the estate's pallet balance is a
meter running in the yard:

* Each hire contract names the supplier, the pallet type, the
  daily hire rate, the issue fee, the free days before hire starts
  to accrue, and what a lost or damaged pallet costs.
* Issues, returns, losses and damage are counted movements.
  Returns, losses and damage can never pass the balance actually
  on site -- sending back pallets the estate never received is a
  counting error or someone else's pallets, and either way it
  stops here.
* Hire accrues FIFO: a return is matched against the oldest issue
  still out, so pallet-days are the sum over batches of pallets
  times days held, less the free days each pallet was allowed.
  The oldest batch still out is the one the pool will ask about.
* Settlement is arithmetic, not negotiation: chargeable
  pallet-days times the daily rate, plus issue fees, plus loss
  and damage charges, minus what earlier settlements already
  paid. A settlement that does not match the ledger is refused.
"""

from __future__ import annotations

import argparse
import sqlite3
from datetime import date
from typing import Any

from caskly.common import by_code, entity_auditor, insert_row, int_field, on_date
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

STATUSES = ("active", "suspended", "closed")
PALLET_TYPES = ("euro", "standard", "block", "presswood", "plastic")
MOVEMENT_KINDS = ("issue", "return", "loss", "damage")
# A batch still out this long is flagged: pools audit long-held
# balances and the hire on them dwarfs the issue fee.
LONG_HELD_DAYS = 90
MAX_FREE_DAYS = 60

_audit = entity_auditor("pallet")


def _check(condition: bool, message: str) -> None:
    if not condition:
        raise ValidationError(message)


def _status(row: sqlite3.Row, allowed: tuple[str, ...], what: str) -> None:
    if row["status"] not in allowed:
        raise TransitionError(f"contract {row['code']} is {row['status']}; {what}")


def get_contract(store: Store, ref: str) -> sqlite3.Row:
    return by_code(store, "pallet_contracts", ref, "pallet contract")


def _movements(store: Store, contract_id: int) -> list[sqlite3.Row]:
    return store.all(
        "SELECT * FROM pallet_movements WHERE contract_id = ?" " ORDER BY moved_on, id",
        (contract_id,),
    )


def _settlements(store: Store, contract_id: int) -> list[sqlite3.Row]:
    return store.all(
        "SELECT * FROM pallet_settlements WHERE contract_id = ?"
        " ORDER BY settled_on, id",
        (contract_id,),
    )


def _totals(
    store: Store, row: sqlite3.Row, as_of: date
) -> tuple[list[sqlite3.Row], list[sqlite3.Row], dict[str, int]]:
    movements = _movements(store, int(row["id"]))
    settlements = _settlements(store, int(row["id"]))
    free_days = int(row["free_days"])
    counts = {kind: 0 for kind in MOVEMENT_KINDS}
    # FIFO slices: (pallets, days held) for every closed slice and
    # every batch still open at as_of, so free days apply per pallet.
    batches: list[list[Any]] = []
    slices: list[tuple[int, int]] = []
    for movement in movements:
        moved = parse_date(str(movement["moved_on"]))
        if moved > as_of:
            continue
        kind = str(movement["kind"])
        count = int(movement["pallets"])
        counts[kind] += count
        if kind == "issue":
            batches.append([moved, count])
            continue
        remaining = count
        for batch in batches:
            if remaining == 0:
                break
            take = min(int(batch[1]), remaining)
            if take:
                slices.append((take, (moved - batch[0]).days))
                batch[1] = int(batch[1]) - take
                remaining -= take
    open_batches = [(b[0], int(b[1])) for b in batches if int(b[1]) > 0]
    slices.extend((qty, (as_of - issued).days) for issued, qty in open_batches)
    gross_days = sum(qty * days for qty, days in slices)
    chargeable_days = sum(qty * max(days - free_days, 0) for qty, days in slices)
    balance = counts["issue"] - counts["return"] - counts["loss"] - counts["damage"]
    hire_accrued = chargeable_days * int(row["hire_rate_cents"])
    issue_fees = counts["issue"] * int(row["issue_fee_cents"])
    loss_charges = counts["loss"] * int(row["loss_charge_cents"])
    damage_charges = counts["damage"] * int(row["damage_charge_cents"])
    settled = sum(int(s["amount_cents"]) for s in settlements)
    accrued = hire_accrued + issue_fees + loss_charges + damage_charges
    oldest_age = (
        max((as_of - issued).days for issued, _qty in open_batches)
        if open_batches
        else 0
    )
    long_held = sum(
        qty for issued, qty in open_batches if (as_of - issued).days > LONG_HELD_DAYS
    )
    totals = {
        "issued": counts["issue"],
        "returned": counts["return"],
        "lost": counts["loss"],
        "damaged": counts["damage"],
        "balance": balance,
        "gross_pallet_days": gross_days,
        "chargeable_pallet_days": chargeable_days,
        "hire_accrued": hire_accrued,
        "issue_fees": issue_fees,
        "loss_charges": loss_charges,
        "damage_charges": damage_charges,
        "accrued": accrued,
        "settled": settled,
        "settlement_due": accrued - settled,
        "oldest_batch_age_days": oldest_age,
        "long_held": long_held,
        "open_batches": len(open_batches),
    }
    return movements, settlements, totals


def contract_flags(totals: dict[str, int]) -> list[str]:
    flags: list[str] = []
    if totals["long_held"]:
        flags.append("long-held-pallets")
    if totals["settlement_due"] > 0:
        flags.append("settlement-due")
    if totals["lost"]:
        flags.append("pallets-lost")
    return flags


def contract_view(
    store: Store, row: sqlite3.Row, as_of: date | None = None
) -> dict[str, Any]:
    today = as_of or date.today()
    movements, settlements, totals = _totals(store, row, today)
    data = row_dict(row) or {}
    for field in list(data):
        if field.endswith("_cents"):
            value = data.pop(field)
            data[field[: -len("_cents")]] = (
                None if value is None else format_money(int(value))
            )
    for key in (
        "issued",
        "returned",
        "lost",
        "damaged",
        "balance",
        "gross_pallet_days",
        "chargeable_pallet_days",
        "oldest_batch_age_days",
        "long_held",
        "open_batches",
    ):
        data[key] = totals[key]
    for key in (
        "hire_accrued",
        "issue_fees",
        "loss_charges",
        "damage_charges",
        "accrued",
        "settled",
        "settlement_due",
    ):
        data[key] = format_money(totals[key])
    data["movements"] = len(movements)
    data["settlements"] = len(settlements)
    data["flags"] = contract_flags(totals)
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
            f"UPDATE pallet_contracts SET {assignments} WHERE id = ?",  # noqa: S608
            (*columns.values(), int(row["id"])),
        )
        _audit(
            store,
            args.actor,
            action,
            "pallet_contracts",
            int(row["id"]),
            code=row["code"],
            **(audit or {}),
        )
    return {
        "contract": contract_view(store, get_contract(store, str(row["code"])), as_of)
    }


def _money_field(args: argparse.Namespace, attr: str, field: str) -> int:
    cents = parse_money(getattr(args, attr), field)
    _check(cents >= 0, f"{field} cannot be negative")
    return cents


def open_contract(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    code = require_code(args.code)
    pallet_type = require_choice(args.pallet_type, "pallet-type", PALLET_TYPES)
    hire_rate = _money_field(args, "hire_rate", "hire-rate")
    _check(hire_rate > 0, "hire-rate must be positive; a free pool is not a pool")
    issue_fee = _money_field(args, "issue_fee", "issue-fee")
    loss_charge = _money_field(args, "loss_charge", "loss-charge")
    damage_charge = _money_field(args, "damage_charge", "damage-charge")
    _check(
        damage_charge <= loss_charge,
        "a damaged pallet returned cannot cost more than one lost outright",
    )
    free_days = int_field(args.free_days, "free-days", minimum=0, maximum=MAX_FREE_DAYS)
    opened = on_date(args)
    with store.write(args.actor):
        try:
            contract_id = insert_row(
                store,
                "pallet_contracts",
                code=code,
                supplier=require_text(args.supplier, "supplier"),
                pallet_type=pallet_type,
                hire_rate_cents=hire_rate,
                issue_fee_cents=issue_fee,
                loss_charge_cents=loss_charge,
                damage_charge_cents=damage_charge,
                free_days=free_days,
                opened_on=opened.isoformat(),
                notes=optional_text(args.notes),
                created_at=now_iso(),
            )
        except sqlite3.IntegrityError as exc:
            raise conflict_or_validation(
                exc, f"pallet contract {code} already exists"
            ) from exc
        _audit(
            store,
            args.actor,
            "pallet.open",
            "pallet_contracts",
            contract_id,
            code=code,
            pallet_type=pallet_type,
            hire_rate=format_money(hire_rate),
        )
    return {"contract": contract_view(store, get_contract(store, code), opened)}


def move(store: Store, args: argparse.Namespace, kind: str) -> dict[str, Any]:
    row = get_contract(store, args.code)
    _status(row, ("active",), "pallets move under an active contract")
    pallets = int_field(args.pallets, "pallets", minimum=1, maximum=1_000_000)
    moved = on_date(args)
    _check(
        moved >= parse_date(str(row["opened_on"])),
        "the movement precedes the contract opening",
    )
    _m, _s, totals = _totals(store, row, moved)
    if kind != "issue":
        _check(
            pallets <= totals["balance"],
            f"{kind} of {pallets} passes the {totals['balance']} pallets"
            " on site; the pool only takes back its own",
        )
    with store.write(args.actor):
        insert_row(
            store,
            "pallet_movements",
            contract_id=int(row["id"]),
            kind=kind,
            pallets=pallets,
            moved_on=moved.isoformat(),
            reference=require_text(args.reference, "reference"),
            notes=optional_text(args.notes),
            created_at=now_iso(),
        )
        _audit(
            store,
            args.actor,
            f"pallet.{kind}",
            "pallet_contracts",
            int(row["id"]),
            code=row["code"],
            pallets=pallets,
        )
    return {"contract": contract_view(store, get_contract(store, args.code), moved)}


def issue(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    return move(store, args, "issue")


def give_back(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    return move(store, args, "return")


def lose(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    return move(store, args, "loss")


def damage(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    return move(store, args, "damage")


def settle(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    row = get_contract(store, args.code)
    _status(row, ("active", "suspended"), "settlement needs a live contract")
    settled_on = on_date(args)
    _check(
        settled_on >= parse_date(str(row["opened_on"])),
        "settlement precedes the contract opening",
    )
    _m, settlements, totals = _totals(store, row, settled_on)
    if settlements:
        last = max(parse_date(str(s["settled_on"])) for s in settlements)
        _check(
            settled_on >= last,
            "settlements run forward; this one precedes the last",
        )
    amount = parse_money(args.amount, "amount")
    _check(
        amount == totals["settlement_due"],
        f"settlement {format_money(amount)} does not match the ledger"
        f" {format_money(totals['settlement_due'])}: chargeable"
        " pallet-days at the daily rate, plus issue fees and"
        " loss/damage charges, minus earlier settlements",
    )
    with store.write(args.actor):
        insert_row(
            store,
            "pallet_settlements",
            contract_id=int(row["id"]),
            settled_on=settled_on.isoformat(),
            chargeable_pallet_days=totals["chargeable_pallet_days"],
            amount_cents=amount,
            reference=require_text(args.reference, "reference"),
            notes=optional_text(args.notes),
            created_at=now_iso(),
        )
        _audit(
            store,
            args.actor,
            "pallet.settle",
            "pallet_contracts",
            int(row["id"]),
            code=row["code"],
            amount=format_money(amount),
        )
    return {
        "contract": contract_view(store, get_contract(store, args.code), settled_on)
    }


def suspend(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    row = get_contract(store, args.code)
    _status(row, ("active",), "only an active contract suspends")
    return _save(
        store,
        args,
        row,
        "pallet.suspend",
        on_date(args),
        audit={"reason": require_text(args.reason, "reason")},
        status="suspended",
        decision_reason=require_text(args.reason, "reason"),
    )


def resume(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    row = get_contract(store, args.code)
    _status(row, ("suspended",), "only a suspended contract resumes")
    return _save(store, args, row, "pallet.resume", on_date(args), status="active")


def close(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    row = get_contract(store, args.code)
    _status(row, ("active", "suspended"), "the contract is already closed")
    closed = on_date(args)
    _m, _s, totals = _totals(store, row, closed)
    override = optional_text(args.override)
    _check(
        totals["balance"] == 0 or bool(override),
        f"{totals['balance']} pallets are still on site; closing"
        " strands the hire meter -- return them or record an --override",
    )
    _check(
        totals["settlement_due"] == 0 or bool(override),
        "the ledger is not settled; settle first or record an --override",
    )
    return _save(
        store,
        args,
        row,
        "pallet.close",
        closed,
        status="closed",
        closed_on=closed.isoformat(),
        override_reason=override or row["override_reason"],
    )


def list_contracts(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    sql = "SELECT * FROM pallet_contracts WHERE 1 = 1"
    params: list[Any] = []
    for value, column, choices in (
        (args.status, "status", STATUSES),
        (args.pallet_type, "pallet_type", PALLET_TYPES),
        (args.supplier, "supplier", ()),
    ):
        if value:
            sql += f" AND {column} = ?"
            params.append(require_choice(value, column, choices) if choices else value)
    as_of = parse_date(args.as_of, "as-of") if args.as_of else date.today()
    rows = store.all(sql + " ORDER BY opened_on, id", tuple(params))
    return {"contracts": [contract_view(store, row, as_of) for row in rows]}


def kinds(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    return {
        "pallet_types": list(PALLET_TYPES),
        "movement_kinds": list(MOVEMENT_KINDS),
        "long_held_days": LONG_HELD_DAYS,
        "max_free_days": MAX_FREE_DAYS,
    }


def report(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    as_of = parse_date(args.as_of, "as-of") if args.as_of else date.today()
    rows = store.all("SELECT * FROM pallet_contracts ORDER BY opened_on, id")
    views = [contract_view(store, row, as_of) for row in rows]
    totals = [_totals(store, row, as_of)[2] for row in rows]
    return {
        "as_of": as_of.isoformat(),
        "contracts": len(views),
        **{s: sum(1 for v in views if v["status"] == s) for s in STATUSES},
        "balance": sum(t["balance"] for t in totals),
        "chargeable_pallet_days": sum(t["chargeable_pallet_days"] for t in totals),
        "settlement_due": format_money(sum(t["settlement_due"] for t in totals)),
        "long_held": sum(t["long_held"] for t in totals),
        "flagged": [v for v in views if v["flags"]],
    }


def register(sub: argparse._SubParsersAction[Any]) -> None:
    top = sub.add_parser(
        "pallet", help="pallet hire: issues, returns, pallet-day settlement"
    ).add_subparsers(dest="pallet_command", required=True)
    p = top.add_parser("open", help="open a hire contract")
    p.add_argument("code")
    p.add_argument("--supplier", required=True)
    p.add_argument("--pallet-type", required=True, choices=PALLET_TYPES)
    p.add_argument("--hire-rate", required=True, help="per pallet per day")
    p.add_argument("--issue-fee", required=True)
    p.add_argument("--loss-charge", required=True)
    p.add_argument("--damage-charge", required=True)
    p.add_argument("--free-days", required=True)
    p.add_argument("--on", help="opened YYYY-MM-DD")
    p.add_argument("--notes")
    p.set_defaults(handler=open_contract)
    for name, handler, help_text in (
        ("issue", issue, "pallets issued to the estate"),
        ("return", give_back, "pallets returned to the pool"),
        ("loss", lose, "pallets lost and charged"),
        ("damage", damage, "pallets returned damaged and charged"),
    ):
        p = top.add_parser(name, help=help_text)
        p.add_argument("code")
        p.add_argument("--pallets", required=True)
        p.add_argument("--reference", required=True)
        p.add_argument("--on", help="moved YYYY-MM-DD")
        p.add_argument("--notes")
        p.set_defaults(handler=handler)
    p = top.add_parser("settle", help="settle hire with the pool")
    p.add_argument("code")
    p.add_argument("--amount", required=True, help="net ledger amount")
    p.add_argument("--reference", required=True)
    p.add_argument("--on", help="settled YYYY-MM-DD")
    p.add_argument("--notes")
    p.set_defaults(handler=settle)
    p = top.add_parser("suspend", help="suspend movements")
    p.add_argument("code")
    p.add_argument("--reason", required=True)
    p.add_argument("--on")
    p.set_defaults(handler=suspend)
    p = top.add_parser("resume", help="resume a suspended contract")
    p.add_argument("code")
    p.add_argument("--on")
    p.set_defaults(handler=resume)
    p = top.add_parser("close", help="close a settled contract")
    p.add_argument("code")
    p.add_argument("--override", help="recorded reason for crossing a rule")
    p.add_argument("--on", help="closed YYYY-MM-DD")
    p.set_defaults(handler=close)
    p = top.add_parser("list", help="list contracts")
    p.add_argument("--status", choices=STATUSES)
    p.add_argument("--pallet-type", choices=PALLET_TYPES)
    p.add_argument("--supplier")
    p.add_argument("--as-of")
    p.set_defaults(handler=list_contracts)
    p = top.add_parser("kinds", help="pallet types and thresholds")
    p.set_defaults(handler=kinds)
    p = top.add_parser("report", help="pallet hire across contracts")
    p.add_argument("--as-of")
    p.set_defaults(handler=report)
