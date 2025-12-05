"""Allocation: scarce wine divided fairly, on the record.

When a vintage is short, who gets bottles is the decision members
remember. This module makes that decision arithmetic instead of
favour:

* An offer is one wine and vintage in one format: bottles
  available, price per bottle, a request window, a per-member cap
  and a claim window. Offers move draft -> open -> closed ->
  fulfilled, or cancelled before anyone is allocated.
* Requests come from active customers while the offer is open,
  one live request per customer per offer, each naming a tier.
  Tiers carry weights -- collector three, reserve two, classic
  one -- so loyalty counts, but nobody's request is worthless.
* Allocation runs once the window closes. Bottles are shared in
  proportion to tier weight, capped by each request and the
  per-member cap, with largest-remainder rounding so every bottle
  is accounted for and ties break by request order. When demand
  fits supply everyone is filled in full; the interesting case is
  oversubscription, and there the arithmetic is the policy.
* An allocation is a claim with a deadline: pay in full inside
  the claim window or the bottles expire back into the pool,
  where a reallocation offers them to the waitlist -- requests
  that got less than they asked, in the same weighted order.
* Fulfilment needs payment in full first; partial payments are
  ledgered against the claim. Declining releases the bottles the
  same way expiry does.
* The report carries demand against supply per offer, fill rates
  by tier, expired and unclaimed bottles, and revenue collected
  against revenue allocated.
"""

from __future__ import annotations

import argparse
import sqlite3
from datetime import date, timedelta
from typing import Any

from caskly.common import entity_auditor, insert_row, int_field, on_date, resolve_ref
from caskly.customers import get_customer
from caskly.errors import TransitionError, ValidationError, conflict_or_validation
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
    require_text,
)

OFFER_STATUSES = ("draft", "open", "closed", "fulfilled", "cancelled")
REQUEST_STATUSES = (
    "requested",
    "allocated",
    "partially_allocated",
    "declined",
    "expired",
    "paid",
    "fulfilled",
    "cancelled",
)
TIERS = ("collector", "reserve", "classic")
TIER_WEIGHTS = {"collector": 3, "reserve": 2, "classic": 1}
FORMATS_ML = (375, 750, 1500, 3000, 6000)
MAX_BOTTLES = 1_000_000

_audit = entity_auditor("allocation")


def _check(condition: bool, message: str) -> None:
    if not condition:
        raise ValidationError(message)


def fair_shares(demands: list[tuple[int, int]], available: int, cap: int) -> list[int]:
    """Divide ``available`` bottles among weighted demands.

    ``demands`` is (bottles wanted, tier weight) in request order.
    Each share is proportional to weight, capped by the demand and
    the per-member cap; bottles freed by capping are redistributed
    among the still-hungry, and the final rounding uses largest
    remainders with request order breaking ties. Pure integer
    arithmetic, so the policy unit-tests without a database and
    the shares always sum to min(available, total capped demand).
    """
    ceilings = [min(wanted, cap) for wanted, _ in demands]
    shares = [0] * len(demands)
    pool = min(available, sum(ceilings))
    hungry = [i for i in range(len(demands)) if ceilings[i] > 0]
    while pool > 0 and hungry:
        total_weight = sum(demands[i][1] for i in hungry)
        # Exact proportional entitlements as fractions of the pool:
        # floor first, then hand the leftovers to the largest
        # remainders, earliest request first on a tie.
        floors = {i: pool * demands[i][1] // total_weight for i in hungry}
        remainders = {
            i: pool * demands[i][1] - floors[i] * total_weight for i in hungry
        }
        leftover = pool - sum(floors.values())
        order = sorted(hungry, key=lambda i: (-remainders[i], i))
        for i in order[:leftover]:
            floors[i] += 1
        capped_out = []
        for i in hungry:
            room = ceilings[i] - shares[i]
            grant = min(floors[i], room)
            shares[i] += grant
            pool -= grant
            if shares[i] >= ceilings[i]:
                capped_out.append(i)
        if not capped_out:
            break
        hungry = [i for i in hungry if i not in capped_out]
        # Anyone the rounding left at zero while bottles remain
        # stays hungry for the redistribution pass.
        if pool > 0 and not hungry:
            break
    return shares


def get_offer(store: Store, ref: str) -> sqlite3.Row:
    return resolve_ref(store, "SELECT * FROM allocation_offers", ref, "offer")


def _requests(store: Store, offer_id: int) -> list[sqlite3.Row]:
    return store.all(
        "SELECT r.*, c.code AS customer_code, c.name AS customer_name"
        " FROM allocation_requests r JOIN customers c ON c.id = r.customer_id"
        " WHERE r.offer_id = ? ORDER BY r.requested_on, r.id",
        (offer_id,),
    )


def _paid(store: Store, request_id: int) -> int:
    row = store.one(
        "SELECT COALESCE(SUM(amount_cents), 0) AS total"
        " FROM allocation_payments WHERE request_id = ?",
        (request_id,),
    )
    return int(row["total"]) if row else 0


def _committed(requests: list[sqlite3.Row]) -> int:
    """Bottles promised to live claims (allocated, paid, fulfilled)."""
    return sum(
        int(r["bottles_allocated"])
        for r in requests
        if r["status"] in ("allocated", "partially_allocated", "paid", "fulfilled")
    )


def request_view(store: Store, row: sqlite3.Row, price_cents: int) -> dict[str, Any]:
    data = row_dict(row) or {}
    allocated = int(row["bottles_allocated"])
    paid = _paid(store, int(row["id"]))
    data["amount_due"] = format_money(allocated * price_cents)
    data["amount_paid"] = format_money(paid)
    data["balance"] = format_money(allocated * price_cents - paid)
    data["fill_pct"] = percent(allocated, int(row["bottles_requested"]))
    return data


def offer_view(
    store: Store, row: sqlite3.Row, as_of: date | None = None
) -> dict[str, Any]:
    today = as_of or date.today()
    data = row_dict(row) or {}
    data["price"] = format_money(int(data.pop("price_cents")))
    requests = _requests(store, int(row["id"]))
    live = [r for r in requests if r["status"] not in ("declined", "cancelled")]
    demanded = sum(int(r["bottles_requested"]) for r in live)
    committed = _committed(requests)
    data["requests"] = len(requests)
    data["bottles_demanded"] = demanded
    data["bottles_committed"] = committed
    data["bottles_uncommitted"] = int(row["bottles_available"]) - committed
    data["oversubscription_pct"] = percent(
        demanded - int(row["bottles_available"]), int(row["bottles_available"])
    )
    data["revenue_allocated"] = format_money(committed * int(row["price_cents"]))
    data["revenue_collected"] = format_money(
        sum(_paid(store, int(r["id"])) for r in requests)
    )
    flags: list[str] = []
    if row["status"] == "open" and today > parse_date(str(row["closes_on"])):
        flags.append("window-passed-unclosed")
    if (
        row["status"] == "closed"
        and data["bottles_uncommitted"] > 0
        and any(
            int(r["bottles_allocated"]) < int(r["bottles_requested"])
            and r["status"] in ("requested", "allocated", "partially_allocated")
            for r in requests
        )
    ):
        flags.append("waitlist-unserved")
    if any(
        r["status"] in ("allocated", "partially_allocated")
        and r["claim_by"]
        and today > parse_date(str(r["claim_by"]))
        for r in requests
    ):
        flags.append("claims-expired-unswept")
    data["flags"] = flags
    return data


def _save_offer(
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
            f"UPDATE allocation_offers SET {assignments} WHERE id = ?",  # noqa: S608
            (*columns.values(), int(row["id"])),
        )
        _audit(
            store,
            args.actor,
            action,
            "allocation_offers",
            int(row["id"]),
            code=row["code"],
            **(audit or {}),
        )
    return {"offer": offer_view(store, get_offer(store, str(row["code"])), as_of)}


def add_offer(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    code = require_code(args.code)
    vintage = int_field(args.vintage, "vintage", minimum=1900, maximum=2100)
    format_ml = int_field(args.format_ml, "format-ml", minimum=1, maximum=30000)
    _check(
        format_ml in FORMATS_ML,
        f"format-ml {format_ml} is not an allocation format {list(FORMATS_ML)}",
    )
    available = int_field(args.bottles, "bottles", minimum=1, maximum=MAX_BOTTLES)
    cap = int_field(
        args.max_per_member, "max-per-member", minimum=1, maximum=MAX_BOTTLES
    )
    _check(cap <= available, "max-per-member passes the bottles available")
    price = parse_money(args.price, "price")
    _check(price > 0, "price must be positive")
    opens = parse_date(args.opens_on, "opens-on")
    closes = parse_date(args.closes_on, "closes-on")
    _check(closes >= opens, "closes-on precedes opens-on")
    claim_days = int_field(args.claim_days, "claim-days", minimum=1, maximum=365)
    with store.write(args.actor):
        try:
            offer_id = insert_row(
                store,
                "allocation_offers",
                code=code,
                wine=require_text(args.wine, "wine"),
                vintage=vintage,
                format_ml=format_ml,
                bottles_available=available,
                price_cents=price,
                max_per_member=cap,
                opens_on=opens.isoformat(),
                closes_on=closes.isoformat(),
                claim_days=claim_days,
                notes=optional_text(args.notes),
                created_at=now_iso(),
            )
        except sqlite3.IntegrityError as exc:
            raise conflict_or_validation(
                exc, f"allocation offer {code} already exists"
            ) from exc
        _audit(
            store,
            args.actor,
            "add",
            "allocation_offers",
            offer_id,
            code=code,
            wine=args.wine,
            vintage=vintage,
            bottles=available,
        )
    return {"offer": offer_view(store, get_offer(store, code), on_date(args))}


def open_offer(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    row = get_offer(store, args.code)
    if row["status"] != "draft":
        raise TransitionError(
            f"offer {row['code']} is {row['status']}; only a draft opens"
        )
    return _save_offer(store, args, row, "open", on_date(args), status="open")


def close_offer(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    row = get_offer(store, args.code)
    if row["status"] != "open":
        raise TransitionError(
            f"offer {row['code']} is {row['status']}; only an open offer closes"
        )
    return _save_offer(store, args, row, "close", on_date(args), status="closed")


def cancel_offer(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    row = get_offer(store, args.code)
    if row["status"] not in ("draft", "open"):
        raise TransitionError(
            f"offer {row['code']} is {row['status']}; an offer with"
            " allocations is honoured, not cancelled"
        )
    with store.write(args.actor):
        store.conn.execute(
            "UPDATE allocation_offers SET status = 'cancelled' WHERE id = ?",
            (int(row["id"]),),
        )
        store.conn.execute(
            "UPDATE allocation_requests SET status = 'cancelled'"
            " WHERE offer_id = ? AND status = 'requested'",
            (int(row["id"]),),
        )
        _audit(
            store,
            args.actor,
            "cancel",
            "allocation_offers",
            int(row["id"]),
            code=row["code"],
            reason=require_text(args.reason, "reason"),
        )
    return {"offer": offer_view(store, get_offer(store, args.code), on_date(args))}


def request(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    row = get_offer(store, args.code)
    if row["status"] != "open":
        raise TransitionError(
            f"offer {row['code']} is {row['status']}; requests need an open offer"
        )
    customer = get_customer(store, args.customer)
    _check(
        customer["status"] == "active",
        f"customer {customer['code']} is {customer['status']};"
        " only active customers request an allocation",
    )
    tier = require_choice(args.tier, "tier", TIERS)
    bottles = int_field(args.bottles, "bottles", minimum=1, maximum=MAX_BOTTLES)
    requested_on = on_date(args)
    _check(
        parse_date(str(row["opens_on"]))
        <= requested_on
        <= parse_date(str(row["closes_on"])),
        f"request falls outside the window {row['opens_on']}..{row['closes_on']}",
    )
    existing = [
        r
        for r in _requests(store, int(row["id"]))
        if int(r["customer_id"]) == int(customer["id"])
        and r["status"] not in ("declined", "cancelled")
    ]
    _check(
        not existing,
        f"customer {customer['code']} already has a live request on"
        f" {row['code']}; amend the relationship, not the count",
    )
    with store.write(args.actor):
        request_id = insert_row(
            store,
            "allocation_requests",
            offer_id=int(row["id"]),
            customer_id=int(customer["id"]),
            tier=tier,
            bottles_requested=bottles,
            requested_on=requested_on.isoformat(),
            notes=optional_text(args.notes),
            created_at=now_iso(),
        )
        _audit(
            store,
            args.actor,
            "request",
            "allocation_offers",
            int(row["id"]),
            code=row["code"],
            customer=customer["code"],
            tier=tier,
            bottles=bottles,
        )
    view = offer_view(store, get_offer(store, args.code), requested_on)
    mine = [r for r in _requests(store, int(row["id"])) if int(r["id"]) == request_id]
    return {
        "offer": view,
        "request": request_view(store, mine[0], int(row["price_cents"])),
    }


def allocate(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    """Share the uncommitted bottles among the still-hungry requests.

    First run after closing divides the whole offer; later runs
    divide only what expiry or declines returned, among requests
    still short of what they asked (the waitlist), topping up
    partial allocations in the same weighted order.
    """
    row = get_offer(store, args.code)
    if row["status"] != "closed":
        raise TransitionError(
            f"offer {row['code']} is {row['status']}; allocation runs on"
            " a closed offer"
        )
    requests = _requests(store, int(row["id"]))
    pool = int(row["bottles_available"]) - _committed(requests)
    hungry = [
        r
        for r in requests
        if r["status"] in ("requested", "allocated", "partially_allocated")
        and int(r["bottles_allocated"]) < int(r["bottles_requested"])
    ]
    _check(pool > 0, "no uncommitted bottles to allocate")
    _check(bool(hungry), "no hungry requests; everyone is filled or gone")
    demands = [
        (
            int(r["bottles_requested"]) - int(r["bottles_allocated"]),
            TIER_WEIGHTS[str(r["tier"])],
        )
        for r in hungry
    ]
    # The cap binds the member's total, so a top-up may only fill
    # the room under it; fair_shares caps each demand, so pass the
    # smallest room as the cap and pre-trim demands to their room.
    rooms = [
        min(demand, int(row["max_per_member"]) - int(r["bottles_allocated"]))
        for (demand, _), r in zip(demands, hungry, strict=True)
    ]
    shares = fair_shares(
        [(room, weight) for room, (_, weight) in zip(rooms, demands, strict=True)],
        pool,
        int(row["max_per_member"]),
    )
    allocated_on = on_date(args)
    claim_by = allocated_on + timedelta(days=int(row["claim_days"]))
    with store.write(args.actor):
        for req, share in zip(hungry, shares, strict=True):
            total = int(req["bottles_allocated"]) + share
            if total == 0:
                continue
            status = (
                "allocated"
                if total >= int(req["bottles_requested"])
                else "partially_allocated"
            )
            store.conn.execute(
                "UPDATE allocation_requests SET bottles_allocated = ?,"
                " status = ?, allocated_on = ?, claim_by = ? WHERE id = ?",
                (
                    total,
                    status,
                    allocated_on.isoformat(),
                    claim_by.isoformat(),
                    int(req["id"]),
                ),
            )
        _audit(
            store,
            args.actor,
            "allocate",
            "allocation_offers",
            int(row["id"]),
            code=row["code"],
            pool=pool,
            granted=sum(shares),
            claim_by=claim_by.isoformat(),
        )
    refreshed = _requests(store, int(row["id"]))
    return {
        "offer": offer_view(store, get_offer(store, args.code), allocated_on),
        "requests": [
            request_view(store, r, int(row["price_cents"])) for r in refreshed
        ],
    }


def _find_request(store: Store, offer: sqlite3.Row, customer_ref: str) -> sqlite3.Row:
    customer = get_customer(store, customer_ref)
    for req in _requests(store, int(offer["id"])):
        if int(req["customer_id"]) == int(customer["id"]) and req["status"] not in (
            "declined",
            "cancelled",
        ):
            return req
    raise ValidationError(
        f"customer {customer['code']} has no live request on {offer['code']}"
    )


def pay(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    row = get_offer(store, args.code)
    req = _find_request(store, row, args.customer)
    if req["status"] not in ("allocated", "partially_allocated"):
        raise TransitionError(
            f"the claim is {req['status']}; only an allocated claim is paid"
        )
    paid_on = on_date(args)
    _check(
        not req["claim_by"] or paid_on <= parse_date(str(req["claim_by"])),
        f"the claim expired on {req['claim_by']}; the bottles return"
        " to the pool for the waitlist",
    )
    amount = parse_money(args.amount, "amount")
    _check(amount > 0, "amount must be positive")
    due = int(req["bottles_allocated"]) * int(row["price_cents"])
    already = _paid(store, int(req["id"]))
    _check(
        already + amount <= due,
        f"paying {format_money(amount)} passes the {format_money(due - already)}"
        " still due",
    )
    with store.write(args.actor):
        insert_row(
            store,
            "allocation_payments",
            request_id=int(req["id"]),
            paid_on=paid_on.isoformat(),
            amount_cents=amount,
            method=optional_text(args.method),
            created_at=now_iso(),
        )
        if already + amount == due:
            store.conn.execute(
                "UPDATE allocation_requests SET status = 'paid' WHERE id = ?",
                (int(req["id"]),),
            )
        _audit(
            store,
            args.actor,
            "pay",
            "allocation_offers",
            int(row["id"]),
            code=row["code"],
            customer=req["customer_code"],
            amount=format_money(amount),
        )
    refreshed = _find_request(store, row, args.customer)
    return {
        "offer": offer_view(store, get_offer(store, args.code), paid_on),
        "request": request_view(store, refreshed, int(row["price_cents"])),
    }


def fulfil(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    row = get_offer(store, args.code)
    req = _find_request(store, row, args.customer)
    if req["status"] != "paid":
        raise TransitionError(
            f"the claim is {req['status']}; fulfilment needs payment in full"
        )
    with store.write(args.actor):
        store.conn.execute(
            "UPDATE allocation_requests SET status = 'fulfilled' WHERE id = ?",
            (int(req["id"]),),
        )
        remaining = [
            r
            for r in _requests(store, int(row["id"]))
            if r["status"] in ("requested", "allocated", "partially_allocated", "paid")
            and int(r["id"]) != int(req["id"])
        ]
        if not remaining:
            store.conn.execute(
                "UPDATE allocation_offers SET status = 'fulfilled' WHERE id = ?",
                (int(row["id"]),),
            )
        _audit(
            store,
            args.actor,
            "fulfil",
            "allocation_offers",
            int(row["id"]),
            code=row["code"],
            customer=req["customer_code"],
            bottles=int(req["bottles_allocated"]),
        )
    refreshed = _find_request(store, row, args.customer)
    return {
        "offer": offer_view(store, get_offer(store, args.code), on_date(args)),
        "request": request_view(store, refreshed, int(row["price_cents"])),
    }


def decline(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    row = get_offer(store, args.code)
    req = _find_request(store, row, args.customer)
    if req["status"] not in ("requested", "allocated", "partially_allocated"):
        raise TransitionError(
            f"the claim is {req['status']}; only a live unpaid claim declines"
        )
    _check(
        _paid(store, int(req["id"])) == 0,
        "part payment is on the claim; settle that before declining",
    )
    with store.write(args.actor):
        store.conn.execute(
            "UPDATE allocation_requests SET status = 'declined',"
            " bottles_allocated = 0 WHERE id = ?",
            (int(req["id"]),),
        )
        _audit(
            store,
            args.actor,
            "decline",
            "allocation_offers",
            int(row["id"]),
            code=row["code"],
            customer=req["customer_code"],
            reason=optional_text(args.reason),
        )
    return {"offer": offer_view(store, get_offer(store, args.code), on_date(args))}


def expire(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    """Sweep claims past their claim-by date back into the pool."""
    row = get_offer(store, args.code)
    as_of = on_date(args)
    stale = [
        r
        for r in _requests(store, int(row["id"]))
        if r["status"] in ("allocated", "partially_allocated")
        and r["claim_by"]
        and as_of > parse_date(str(r["claim_by"]))
        and _paid(store, int(r["id"])) == 0
    ]
    returned = sum(int(r["bottles_allocated"]) for r in stale)
    with store.write(args.actor):
        for req in stale:
            store.conn.execute(
                "UPDATE allocation_requests SET status = 'expired',"
                " bottles_allocated = 0 WHERE id = ?",
                (int(req["id"]),),
            )
        _audit(
            store,
            args.actor,
            "expire",
            "allocation_offers",
            int(row["id"]),
            code=row["code"],
            expired=len(stale),
            bottles_returned=returned,
        )
    return {
        "offer": offer_view(store, get_offer(store, args.code), as_of),
        "expired": len(stale),
        "bottles_returned": returned,
    }


def list_offers(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    sql = "SELECT * FROM allocation_offers WHERE 1 = 1"
    params: list[Any] = []
    if args.status:
        sql += " AND status = ?"
        params.append(require_choice(args.status, "status", OFFER_STATUSES))
    if args.wine:
        sql += " AND wine = ? COLLATE NOCASE"
        params.append(args.wine)
    as_of = parse_date(args.as_of, "as-of") if args.as_of else date.today()
    rows = store.all(sql + " ORDER BY vintage, code", tuple(params))
    return {"offers": [offer_view(store, row, as_of) for row in rows]}


def show_offer(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    row = get_offer(store, args.code)
    as_of = parse_date(args.as_of, "as-of") if args.as_of else date.today()
    return {
        "offer": offer_view(store, row, as_of),
        "requests": [
            request_view(store, r, int(row["price_cents"]))
            for r in _requests(store, int(row["id"]))
        ],
    }


def kinds(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    return {
        "tiers": list(TIERS),
        "tier_weights": dict(TIER_WEIGHTS),
        "formats_ml": list(FORMATS_ML),
        "offer_statuses": list(OFFER_STATUSES),
        "request_statuses": list(REQUEST_STATUSES),
    }


def report(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    as_of = parse_date(args.as_of, "as-of") if args.as_of else date.today()
    rows = store.all("SELECT * FROM allocation_offers ORDER BY vintage, code")
    views = [offer_view(store, row, as_of) for row in rows]
    tier_fill: dict[str, dict[str, Any]] = {}
    for tier in TIERS:
        asked = granted = 0
        for row in rows:
            for req in _requests(store, int(row["id"])):
                if req["tier"] == tier and req["status"] not in (
                    "declined",
                    "cancelled",
                ):
                    asked += int(req["bottles_requested"])
                    granted += int(req["bottles_allocated"])
        tier_fill[tier] = {
            "requested": asked,
            "allocated": granted,
            "fill_pct": percent(granted, asked),
        }
    return {
        "as_of": as_of.isoformat(),
        "offers": len(views),
        **{s: sum(1 for v in views if v["status"] == s) for s in OFFER_STATUSES},
        "bottles_available": sum(v["bottles_available"] for v in views),
        "bottles_demanded": sum(v["bottles_demanded"] for v in views),
        "bottles_committed": sum(v["bottles_committed"] for v in views),
        "tier_fill": tier_fill,
        "flagged": [v for v in views if v["flags"]],
    }


def register(sub: argparse._SubParsersAction[Any]) -> None:
    top = sub.add_parser(
        "allocation", help="scarce-wine allocation: offers, requests, fair shares"
    ).add_subparsers(dest="allocation_command", required=True)
    p = top.add_parser("add", help="draft an allocation offer")
    p.add_argument("code")
    p.add_argument("--wine", required=True)
    p.add_argument("--vintage", required=True)
    p.add_argument("--format-ml", default="750")
    p.add_argument("--bottles", required=True, help="bottles available")
    p.add_argument("--price", required=True, help="price per bottle")
    p.add_argument("--max-per-member", required=True)
    p.add_argument("--opens-on", required=True)
    p.add_argument("--closes-on", required=True)
    p.add_argument("--claim-days", default="14")
    p.add_argument("--on")
    p.add_argument("--notes")
    p.set_defaults(handler=add_offer)
    for name, help_text, handler in (
        ("open", "open a draft offer for requests", open_offer),
        ("close", "close the request window", close_offer),
        ("allocate", "share bottles among hungry requests", allocate),
        ("expire", "sweep claims past their claim-by date", expire),
    ):
        p = top.add_parser(name, help=help_text)
        p.add_argument("code")
        p.add_argument("--on")
        p.set_defaults(handler=handler)
    p = top.add_parser("cancel", help="cancel a draft or open offer")
    p.add_argument("code")
    p.add_argument("--reason", required=True)
    p.add_argument("--on")
    p.set_defaults(handler=cancel_offer)
    p = top.add_parser("request", help="a customer requests bottles")
    p.add_argument("code")
    p.add_argument("--customer", required=True, help="customer code")
    p.add_argument("--tier", required=True, choices=TIERS)
    p.add_argument("--bottles", required=True)
    p.add_argument("--on", help="requested YYYY-MM-DD")
    p.add_argument("--notes")
    p.set_defaults(handler=request)
    p = top.add_parser("pay", help="pay against an allocated claim")
    p.add_argument("code")
    p.add_argument("--customer", required=True)
    p.add_argument("--amount", required=True)
    p.add_argument("--method")
    p.add_argument("--on")
    p.set_defaults(handler=pay)
    p = top.add_parser("fulfil", help="fulfil a paid claim")
    p.add_argument("code")
    p.add_argument("--customer", required=True)
    p.add_argument("--on")
    p.set_defaults(handler=fulfil)
    p = top.add_parser("decline", help="decline a live unpaid claim")
    p.add_argument("code")
    p.add_argument("--customer", required=True)
    p.add_argument("--reason")
    p.add_argument("--on")
    p.set_defaults(handler=decline)
    p = top.add_parser("list", help="list allocation offers")
    p.add_argument("--status", choices=OFFER_STATUSES)
    p.add_argument("--wine")
    p.add_argument("--as-of")
    p.set_defaults(handler=list_offers)
    p = top.add_parser("show", help="one offer with its requests")
    p.add_argument("code")
    p.add_argument("--as-of")
    p.set_defaults(handler=show_offer)
    p = top.add_parser("kinds", help="tiers, weights and formats")
    p.set_defaults(handler=kinds)
    p = top.add_parser("report", help="allocation demand, fill and revenue")
    p.add_argument("--as-of")
    p.set_defaults(handler=report)
