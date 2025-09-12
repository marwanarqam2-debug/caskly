"""Deposit return: bottles sold with a deposit owe their way back.

Deposit-return schemes turn every container into a small loan:
the winery collects a deposit at sale, refunds it on return, and
answers to the scheme operator for the difference:

* Each market runs its own contract -- deposit per container by
  material, the return-rate target the law sets, the handling fee
  the operator pays per returned container, and the administration
  fee charged per container placed on the market.
* Placements and returns are counted, never netted in prose:
  deposits collected are a liability until the container comes
  back or the scheme's redemption window closes, and returns can
  never pass placements in a market (more empties than fulls is
  fraud or a counting error, and either way it stops here).
* The return rate is judged against the target on containers
  whose window has had time to close; a market behind target
  accrues the shortfall in containers, which is the number the
  operator fines on.
* Settlement with the operator is arithmetic: handling fees
  earned on returns, minus administration fees on placements,
  minus unredeemed deposits surrendered when their window
  closes -- a settlement that does not match the ledger is
  refused, not rounded.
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
    format_scaled,
    now_iso,
    optional_text,
    parse_date,
    parse_money,
    parse_scaled,
    percent,
    require_choice,
    require_code,
    require_text,
)

STATUSES = ("active", "suspended", "closed")
MATERIALS = ("glass", "pet", "can", "carton")
# material -> (deposit cents floor, deposit cents ceiling)
DEPOSIT_BANDS: dict[str, tuple[int, int]] = {
    "glass": (5, 50),
    "pet": (5, 50),
    "can": (5, 50),
    "carton": (5, 50),
}
REDEMPTION_WINDOW_MONTHS = 24
TARGET_WARN_PCT = 5  # within this many points of target is a warning

_audit = entity_auditor("deposit")
_fmt = format_scaled


def _check(condition: bool, message: str) -> None:
    if not condition:
        raise ValidationError(message)


def _status(row: sqlite3.Row, allowed: tuple[str, ...], what: str) -> None:
    if row["status"] not in allowed:
        raise TransitionError(f"scheme {row['code']} is {row['status']}; {what}")


def get_scheme(store: Store, ref: str) -> sqlite3.Row:
    return by_code(store, "deposit_schemes", ref, "deposit scheme")


def _movements(store: Store, scheme_id: int) -> list[sqlite3.Row]:
    return store.all(
        "SELECT * FROM deposit_movements WHERE scheme_id = ?" " ORDER BY moved_on, id",
        (scheme_id,),
    )


def _settlements(store: Store, scheme_id: int) -> list[sqlite3.Row]:
    return store.all(
        "SELECT * FROM deposit_settlements WHERE scheme_id = ?"
        " ORDER BY settled_on, id",
        (scheme_id,),
    )


def _totals(
    store: Store, row: sqlite3.Row, as_of: date
) -> tuple[list[sqlite3.Row], list[sqlite3.Row], dict[str, int]]:
    movements = _movements(store, int(row["id"]))
    settlements = _settlements(store, int(row["id"]))
    placed = sum(int(m["containers"]) for m in movements if m["kind"] == "placed")
    returned = sum(int(m["containers"]) for m in movements if m["kind"] == "returned")
    deposit = int(row["deposit_cents"])
    # Placements old enough that their redemption window has
    # closed: their unredeemed deposits belong to the operator.
    cutoff_year = as_of.year - REDEMPTION_WINDOW_MONTHS // 12
    try:
        cutoff = date(cutoff_year, as_of.month, as_of.day)
    except ValueError:  # 29 February
        cutoff = date(cutoff_year, as_of.month, 28)
    matured = sum(
        int(m["containers"])
        for m in movements
        if m["kind"] == "placed" and parse_date(str(m["moved_on"])) <= cutoff
    )
    surrendered = sum(int(s["surrendered_cents"]) for s in settlements)
    totals = {
        "placed": placed,
        "returned": returned,
        "outstanding": placed - returned,
        "deposits_collected": placed * deposit,
        "deposits_refunded": returned * deposit,
        "liability": (placed - returned) * deposit,
        "matured": matured,
        # Unredeemed deposits on matured placements, less what
        # earlier settlements already surrendered.
        "surrender_due": max((matured - returned) * deposit - surrendered, 0)
        if matured > returned
        else 0,
        "handling_earned": returned * int(row["handling_fee_cents"]),
        "admin_owed": placed * int(row["admin_fee_cents"]),
        "settled_net": sum(int(s["net_cents"]) for s in settlements),
    }
    # What the next settlement should net: fees earned since the
    # last settlement, minus fees owed since, minus surrender due.
    settled_returned = sum(int(s["returned"]) for s in settlements)
    settled_placed = sum(int(s["placed"]) for s in settlements)
    totals["settlement_due"] = (
        (returned - settled_returned) * int(row["handling_fee_cents"])
        - (placed - settled_placed) * int(row["admin_fee_cents"])
        - totals["surrender_due"]
    )
    totals["settled_placed"] = settled_placed
    totals["settled_returned"] = settled_returned
    return movements, settlements, totals


def scheme_flags(
    row: sqlite3.Row, totals: dict[str, int], rate_pct: float
) -> list[str]:
    flags: list[str] = []
    target = int(row["target_rate_deci_pct"]) / 10
    if totals["matured"] and rate_pct < target:
        flags.append("below-return-target")
    elif totals["placed"] and rate_pct < target - TARGET_WARN_PCT:
        flags.append("return-rate-lagging")
    if totals["surrender_due"]:
        flags.append("surrender-due")
    return flags


def scheme_view(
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
    data["target_rate_pct"] = _fmt(int(row["target_rate_deci_pct"]), 10)
    del data["target_rate_deci_pct"]
    rate = percent(totals["returned"], totals["placed"])
    matured_rate = percent(
        min(totals["returned"], totals["matured"]), totals["matured"]
    )
    data["placed"] = totals["placed"]
    data["returned"] = totals["returned"]
    data["outstanding"] = totals["outstanding"]
    data["return_rate_pct"] = rate
    data["matured_placed"] = totals["matured"]
    data["matured_return_rate_pct"] = matured_rate
    target = int(row["target_rate_deci_pct"])
    data["shortfall_containers"] = max(
        (totals["matured"] * target + 999) // 1000
        - min(totals["returned"], totals["matured"]),
        0,
    )
    for key in (
        "deposits_collected",
        "deposits_refunded",
        "liability",
        "surrender_due",
        "handling_earned",
        "admin_owed",
        "settlement_due",
        "settled_net",
    ):
        data[key] = format_money(totals[key])
    data["movements"] = len(movements)
    data["settlements"] = len(settlements)
    data["flags"] = scheme_flags(
        row, totals, matured_rate if totals["matured"] else rate
    )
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
            f"UPDATE deposit_schemes SET {assignments} WHERE id = ?",  # noqa: S608
            (*columns.values(), int(row["id"])),
        )
        _audit(
            store,
            args.actor,
            action,
            "deposit_schemes",
            int(row["id"]),
            code=row["code"],
            **(audit or {}),
        )
    return {"scheme": scheme_view(store, get_scheme(store, str(row["code"])), as_of)}


def open_scheme(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    code = require_code(args.code)
    material = require_choice(args.material, "material", MATERIALS)
    deposit = parse_money(args.deposit, "deposit")
    floor, ceiling = DEPOSIT_BANDS[material]
    _check(
        floor <= deposit <= ceiling,
        f"a {material} deposit of {format_money(deposit)} is outside"
        f" {format_money(floor)}-{format_money(ceiling)}",
    )
    target = parse_scaled(
        args.target_rate_pct, "target-rate-pct", 10, minimum=1, maximum=1000
    )
    handling = parse_money(args.handling_fee, "handling-fee")
    admin = parse_money(args.admin_fee, "admin-fee")
    _check(handling >= 0, "handling-fee cannot be negative")
    _check(admin >= 0, "admin-fee cannot be negative")
    opened = on_date(args)
    with store.write(args.actor):
        try:
            scheme_id = insert_row(
                store,
                "deposit_schemes",
                code=code,
                market=require_text(args.market, "market"),
                operator=require_text(args.operator, "operator"),
                material=material,
                deposit_cents=deposit,
                target_rate_deci_pct=target,
                handling_fee_cents=handling,
                admin_fee_cents=admin,
                opened_on=opened.isoformat(),
                notes=optional_text(args.notes),
                created_at=now_iso(),
            )
        except sqlite3.IntegrityError as exc:
            raise conflict_or_validation(
                exc, f"deposit scheme {code} already exists"
            ) from exc
        _audit(
            store,
            args.actor,
            "deposit.open",
            "deposit_schemes",
            scheme_id,
            code=code,
            material=material,
            deposit=format_money(deposit),
        )
    return {"scheme": scheme_view(store, get_scheme(store, code), opened)}


def move(store: Store, args: argparse.Namespace, kind: str) -> dict[str, Any]:
    row = get_scheme(store, args.code)
    _status(row, ("active",), "containers move under an active scheme")
    containers = int_field(
        args.containers, "containers", minimum=1, maximum=100_000_000
    )
    moved = on_date(args)
    _check(
        moved >= parse_date(str(row["opened_on"])),
        "the movement precedes the scheme opening",
    )
    _movements_rows, _settlement_rows, totals = _totals(store, row, moved)
    if kind == "returned":
        _check(
            totals["returned"] + containers <= totals["placed"],
            f"returning {containers} would pass the {totals['placed']}"
            " placed; more empties than fulls is fraud or a miscount",
        )
    with store.write(args.actor):
        insert_row(
            store,
            "deposit_movements",
            scheme_id=int(row["id"]),
            kind=kind,
            containers=containers,
            moved_on=moved.isoformat(),
            reference=require_text(args.reference, "reference"),
            notes=optional_text(args.notes),
            created_at=now_iso(),
        )
        _audit(
            store,
            args.actor,
            f"deposit.{kind}",
            "deposit_schemes",
            int(row["id"]),
            code=row["code"],
            containers=containers,
        )
    return {"scheme": scheme_view(store, get_scheme(store, args.code), moved)}


def place(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    return move(store, args, "placed")


def take_back(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    return move(store, args, "returned")


def settle(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    row = get_scheme(store, args.code)
    _status(row, ("active", "suspended"), "settlement needs a live scheme")
    settled = on_date(args)
    _check(
        settled >= parse_date(str(row["opened_on"])),
        "settlement precedes the scheme opening",
    )
    _m, _s, totals = _totals(store, row, settled)
    amount = parse_money(args.amount, "amount")
    _check(
        amount == totals["settlement_due"],
        f"settlement {format_money(amount)} does not match the ledger"
        f" {format_money(totals['settlement_due'])}: handling fees on"
        " returns since the last settlement, minus admin fees on"
        " placements, minus unredeemed deposits surrendered",
    )
    with store.write(args.actor):
        insert_row(
            store,
            "deposit_settlements",
            scheme_id=int(row["id"]),
            settled_on=settled.isoformat(),
            placed=totals["placed"] - totals["settled_placed"],
            returned=totals["returned"] - totals["settled_returned"],
            surrendered_cents=totals["surrender_due"],
            net_cents=amount,
            reference=require_text(args.reference, "reference"),
            notes=optional_text(args.notes),
            created_at=now_iso(),
        )
        _audit(
            store,
            args.actor,
            "deposit.settle",
            "deposit_schemes",
            int(row["id"]),
            code=row["code"],
            amount=format_money(amount),
        )
    return {"scheme": scheme_view(store, get_scheme(store, args.code), settled)}


def suspend(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    row = get_scheme(store, args.code)
    _status(row, ("active",), "only an active scheme suspends")
    return _save(
        store,
        args,
        row,
        "deposit.suspend",
        on_date(args),
        audit={"reason": require_text(args.reason, "reason")},
        status="suspended",
        decision_reason=require_text(args.reason, "reason"),
    )


def resume(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    row = get_scheme(store, args.code)
    _status(row, ("suspended",), "only a suspended scheme resumes")
    return _save(store, args, row, "deposit.resume", on_date(args), status="active")


def close(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    row = get_scheme(store, args.code)
    _status(row, ("active", "suspended"), "the scheme is already closed")
    closed = on_date(args)
    _m, _s, totals = _totals(store, row, closed)
    _check(
        totals["settlement_due"] == 0
        and totals["surrender_due"] == 0
        or bool(optional_text(args.override)),
        "the ledger is not settled; settle first or record an --override",
    )
    _check(
        totals["outstanding"] == 0 or bool(optional_text(args.override)),
        f"{totals['outstanding']} containers are still out;"
        " closing strands their deposits -- record an --override",
    )
    return _save(
        store,
        args,
        row,
        "deposit.close",
        closed,
        status="closed",
        closed_on=closed.isoformat(),
        override_reason=optional_text(args.override) or row["override_reason"],
    )


def list_schemes(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    sql = "SELECT * FROM deposit_schemes WHERE 1 = 1"
    params: list[Any] = []
    for value, column, choices in (
        (args.status, "status", STATUSES),
        (args.material, "material", MATERIALS),
        (args.market, "market", ()),
    ):
        if value:
            sql += f" AND {column} = ?"
            params.append(require_choice(value, column, choices) if choices else value)
    as_of = parse_date(args.as_of, "as-of") if args.as_of else date.today()
    rows = store.all(sql + " ORDER BY opened_on, id", tuple(params))
    return {"schemes": [scheme_view(store, row, as_of) for row in rows]}


def kinds(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    return {
        "materials": {
            name: {
                "deposit_band": [format_money(floor), format_money(ceiling)],
            }
            for name, (floor, ceiling) in DEPOSIT_BANDS.items()
        },
        "redemption_window_months": REDEMPTION_WINDOW_MONTHS,
    }


def report(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    as_of = parse_date(args.as_of, "as-of") if args.as_of else date.today()
    rows = store.all("SELECT * FROM deposit_schemes ORDER BY opened_on, id")
    views = [scheme_view(store, row, as_of) for row in rows]
    totals = [_totals(store, row, as_of)[2] for row in rows]
    return {
        "as_of": as_of.isoformat(),
        "schemes": len(views),
        **{s: sum(1 for v in views if v["status"] == s) for s in STATUSES},
        "placed": sum(t["placed"] for t in totals),
        "returned": sum(t["returned"] for t in totals),
        "liability": format_money(sum(t["liability"] for t in totals)),
        "settlement_due": format_money(sum(t["settlement_due"] for t in totals)),
        "flagged": [v for v in views if v["flags"]],
    }


def register(sub: argparse._SubParsersAction[Any]) -> None:
    top = sub.add_parser(
        "deposit", help="deposit return: placements, returns, settlement"
    ).add_subparsers(dest="deposit_command", required=True)
    p = top.add_parser("open", help="open a market scheme")
    p.add_argument("code")
    p.add_argument("--market", required=True)
    p.add_argument("--operator", required=True)
    p.add_argument("--material", required=True, choices=MATERIALS)
    p.add_argument("--deposit", required=True)
    p.add_argument("--target-rate-pct", required=True)
    p.add_argument("--handling-fee", required=True)
    p.add_argument("--admin-fee", required=True)
    p.add_argument("--on", help="opened YYYY-MM-DD")
    p.add_argument("--notes")
    p.set_defaults(handler=open_scheme)
    for name, handler, help_text in (
        ("place", place, "containers placed on the market"),
        ("return", take_back, "containers returned for refund"),
    ):
        p = top.add_parser(name, help=help_text)
        p.add_argument("code")
        p.add_argument("--containers", required=True)
        p.add_argument("--reference", required=True)
        p.add_argument("--on", help="moved YYYY-MM-DD")
        p.add_argument("--notes")
        p.set_defaults(handler=handler)
    p = top.add_parser("settle", help="settle with the operator")
    p.add_argument("code")
    p.add_argument("--amount", required=True, help="net, may be negative")
    p.add_argument("--reference", required=True)
    p.add_argument("--on", help="settled YYYY-MM-DD")
    p.add_argument("--notes")
    p.set_defaults(handler=settle)
    p = top.add_parser("suspend", help="suspend placements and returns")
    p.add_argument("code")
    p.add_argument("--reason", required=True)
    p.add_argument("--on")
    p.set_defaults(handler=suspend)
    p = top.add_parser("resume", help="resume a suspended scheme")
    p.add_argument("code")
    p.add_argument("--on")
    p.set_defaults(handler=resume)
    p = top.add_parser("close", help="close a settled scheme")
    p.add_argument("code")
    p.add_argument("--override", help="recorded reason for crossing a rule")
    p.add_argument("--on", help="closed YYYY-MM-DD")
    p.set_defaults(handler=close)
    p = top.add_parser("list", help="list schemes")
    p.add_argument("--status", choices=STATUSES)
    p.add_argument("--material", choices=MATERIALS)
    p.add_argument("--market")
    p.add_argument("--as-of")
    p.set_defaults(handler=list_schemes)
    p = top.add_parser("kinds", help="materials and deposit bands")
    p.set_defaults(handler=kinds)
    p = top.add_parser("report", help="deposit return across markets")
    p.add_argument("--as-of")
    p.set_defaults(handler=report)
