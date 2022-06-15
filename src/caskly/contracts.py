"""Growers and grape supply contracts: bought-in fruit, honestly priced.

Most estates buy some fruit. A contract fixes the grower, variety,
season, target weight, price per kilogram and the ripeness spec the
price assumes -- a minimum Brix, optionally a maximum, and the
discount that applies per tenth of a Brix below the minimum.

Deliveries are weighed gross and tare; the net is derived, never
typed. Accepting a delivery prices it: at or above spec it earns the
contract price, below spec it earns the discounted price (and if the
contract allows no discount, a below-spec load cannot be accepted
at all -- it must be rejected with a reason). Accepted weight
cannot pass the target plus its tolerance unless the over-delivery
is explicitly allowed, so a contract cannot quietly become twice
the fruit the cellar planned for.

The season report sets contracted against accepted weight and money
owed per contract and grower, flagging shortfalls beyond tolerance.
Weights are integer grams and money integer USD cents throughout.
"""

from __future__ import annotations

import argparse
import sqlite3
from datetime import date
from typing import Any

from caskly.common import get_variety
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

GROWER_STATUSES = ("active", "inactive")
CONTRACT_STATUSES = ("draft", "active", "closed", "cancelled")
DELIVERY_STATUSES = ("pending", "accepted", "rejected")


def get_grower(store: Store, ref: str) -> sqlite3.Row:
    row = store.one(
        "SELECT * FROM growers WHERE code = ? COLLATE NOCASE OR id = ?",
        (ref, int(ref) if ref.isdigit() else -1),
    )
    if row is None:
        raise NotFoundError(f"no grower {ref!r}")
    return row


def get_contract(store: Store, ref: str) -> sqlite3.Row:
    row = store.one(
        "SELECT c.*, g.code AS grower_code, g.name AS grower_name,"
        " v.name AS variety_name FROM grape_contracts c"
        " JOIN growers g ON g.id = c.grower_id"
        " JOIN varieties v ON v.id = c.variety_id"
        " WHERE c.code = ? COLLATE NOCASE OR c.id = ?",
        (ref, int(ref) if ref.isdigit() else -1),
    )
    if row is None:
        raise NotFoundError(f"no grape contract {ref!r}")
    return row


def _deliveries(store: Store, contract_id: int) -> list[sqlite3.Row]:
    return store.all(
        "SELECT * FROM grape_deliveries WHERE contract_id = ?"
        " ORDER BY delivered_on, id",
        (contract_id,),
    )


def _delivery_view(row: sqlite3.Row) -> dict[str, Any]:
    view = row_dict(row) or {}
    for field, scale, name in (
        ("gross_grams", 1000, "gross_kg"),
        ("tare_grams", 1000, "tare_kg"),
        ("net_grams", 1000, "net_kg"),
        ("brix_x10", 10, "brix"),
        ("ph_x100", 100, "ph"),
        ("ta_x100", 100, "ta_g_l"),
    ):
        value = view.pop(field)
        view[name] = None if value is None else format_scaled(int(value), scale)
    price = view.pop("adjusted_price_cents_per_kg")
    view["adjusted_price_per_kg"] = None if price is None else format_money(int(price))
    payable = view.pop("payable_cents")
    view["payable"] = None if payable is None else format_money(int(payable))
    view["payable_cents"] = payable
    return view


def contract_view(store: Store, row: sqlite3.Row) -> dict[str, Any]:
    data = row_dict(row) or {}
    target = int(data.pop("target_grams"))
    data["target_kg"] = format_scaled(target, 1000)
    price = int(data.pop("price_cents_per_kg"))
    data["price_per_kg"] = format_money(price)
    for field, name in (("min_brix_x10", "min_brix"), ("max_brix_x10", "max_brix")):
        value = data.pop(field)
        data[name] = None if value is None else format_scaled(int(value), 10)
    deliveries = _deliveries(store, int(row["id"]))
    accepted = [d for d in deliveries if d["status"] == "accepted"]
    accepted_grams = sum(int(d["net_grams"]) for d in accepted)
    payable_cents = sum(int(d["payable_cents"] or 0) for d in accepted)
    weighted_brix = (
        round(
            sum(
                int(d["brix_x10"]) * int(d["net_grams"])
                for d in accepted
                if d["brix_x10"] is not None
            )
            / sum(int(d["net_grams"]) for d in accepted if d["brix_x10"] is not None)
        )
        if any(d["brix_x10"] is not None for d in accepted)
        else None
    )
    tolerance = int(row["tolerance_pct"])
    data["deliveries"] = [_delivery_view(d) for d in deliveries]
    data["accepted_kg"] = format_scaled(accepted_grams, 1000)
    data["accepted_pct_of_target"] = percent(accepted_grams, target)
    data["remaining_kg"] = format_scaled(max(target - accepted_grams, 0), 1000)
    data["max_acceptable_kg"] = format_scaled(target * (100 + tolerance) // 100, 1000)
    data["payable_cents"] = payable_cents
    data["payable"] = format_money(payable_cents)
    data["weighted_brix"] = (
        None if weighted_brix is None else format_scaled(weighted_brix, 10)
    )
    data["shortfall"] = accepted_grams < target * (100 - tolerance) // 100
    return data


def add_grower(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    code = require_code(args.code)
    with store.write(args.actor):
        try:
            cur = store.conn.execute(
                "INSERT INTO growers (code, name, region, contact, notes,"
                " created_at) VALUES (?, ?, ?, ?, ?, ?)",
                (
                    code,
                    require_text(args.name, "name", max_len=200),
                    optional_text(args.region, max_len=200),
                    optional_text(args.contact, max_len=200),
                    optional_text(args.notes),
                    now_iso(),
                ),
            )
        except sqlite3.IntegrityError as exc:
            raise conflict_or_validation(exc, f"grower {code} already exists") from exc
        store.audit(
            args.actor,
            "grower.add",
            "growers",
            int(cur.lastrowid or 0),
            {"code": code},
        )
    return {"grower": row_dict(get_grower(store, code))}


def set_grower_status(
    store: Store, args: argparse.Namespace, status: str
) -> dict[str, Any]:
    grower = get_grower(store, args.code)
    if grower["status"] == status:
        raise TransitionError(f"grower {grower['code']} is already {status}")
    if status == "inactive":
        live = int(
            store.scalar(
                "SELECT COUNT(*) FROM grape_contracts WHERE grower_id = ?"
                " AND status = 'active'",
                (grower["id"],),
            )
            or 0
        )
        if live:
            raise TransitionError(
                f"grower {grower['code']} has {live} active contracts;"
                " close them before deactivating"
            )
    with store.write(args.actor):
        store.conn.execute(
            "UPDATE growers SET status = ? WHERE id = ?", (status, grower["id"])
        )
        store.audit(
            args.actor,
            f"grower.{status}",
            "growers",
            int(grower["id"]),
            {"code": grower["code"]},
        )
    return {"grower": row_dict(get_grower(store, args.code))}


def list_growers(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    sql = "SELECT * FROM growers WHERE 1 = 1"
    params: list[Any] = []
    if args.status:
        sql += " AND status = ?"
        params.append(require_choice(args.status, "status", GROWER_STATUSES))
    rows = store.all(sql + " ORDER BY code", tuple(params))
    return {"growers": [row_dict(row) for row in rows]}


def add_contract(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    code = require_code(args.code)
    grower = get_grower(store, args.grower)
    if grower["status"] != "active":
        raise TransitionError(f"grower {grower['code']} is inactive")
    variety = get_variety(store, args.variety)
    season = require_int(args.season, "season", minimum=1900, maximum=2100)
    target_grams = parse_scaled(args.target_kg, "target-kg", 1000, minimum=1)
    price = parse_money(args.price_per_kg, "price-per-kg")
    if price <= 0:
        raise ValidationError("price-per-kg must be positive")
    min_brix = (
        None
        if args.min_brix is None
        else parse_scaled(args.min_brix, "min-brix", 10, minimum=50, maximum=400)
    )
    max_brix = (
        None
        if args.max_brix is None
        else parse_scaled(args.max_brix, "max-brix", 10, minimum=50, maximum=400)
    )
    if min_brix is not None and max_brix is not None and max_brix <= min_brix:
        raise ValidationError("max-brix must exceed min-brix")
    discount_bp = require_int(
        args.discount_bp_per_tenth,
        "discount-bp-per-tenth",
        minimum=0,
        maximum=10000,
    )
    if discount_bp and min_brix is None:
        raise ValidationError(
            "a below-spec discount needs a min-brix to measure against"
        )
    tolerance = require_int(args.tolerance_pct, "tolerance-pct", minimum=0, maximum=100)
    window_start = (
        parse_date(args.window_start, "window-start") if args.window_start else None
    )
    window_end = parse_date(args.window_end, "window-end") if args.window_end else None
    if window_start and window_end and window_end < window_start:
        raise ValidationError("window-end is before window-start")
    with store.write(args.actor):
        try:
            cur = store.conn.execute(
                "INSERT INTO grape_contracts (code, grower_id, variety_id,"
                " season, target_grams, price_cents_per_kg, min_brix_x10,"
                " max_brix_x10, discount_bp_per_tenth, tolerance_pct,"
                " window_start, window_end, notes, created_at)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    code,
                    grower["id"],
                    variety["id"],
                    season,
                    target_grams,
                    price,
                    min_brix,
                    max_brix,
                    discount_bp,
                    tolerance,
                    window_start.isoformat() if window_start else None,
                    window_end.isoformat() if window_end else None,
                    optional_text(args.notes),
                    now_iso(),
                ),
            )
        except sqlite3.IntegrityError as exc:
            raise conflict_or_validation(
                exc, f"grape contract {code} already exists"
            ) from exc
        store.audit(
            args.actor,
            "contract.add",
            "grape_contracts",
            int(cur.lastrowid or 0),
            {"code": code, "grower": grower["code"], "season": season},
        )
    return {"contract": contract_view(store, get_contract(store, code))}


def set_contract_status(
    store: Store, args: argparse.Namespace, status: str
) -> dict[str, Any]:
    contract = get_contract(store, args.code)
    current = str(contract["status"])
    allowed = {
        "active": ("draft",),
        "closed": ("active",),
        "cancelled": ("draft", "active"),
    }[status]
    if current not in allowed:
        raise TransitionError(
            f"contract {contract['code']} is {current}; it cannot become" f" {status}"
        )
    if status == "cancelled" and current == "active":
        accepted = int(
            store.scalar(
                "SELECT COUNT(*) FROM grape_deliveries WHERE contract_id = ?"
                " AND status = 'accepted'",
                (contract["id"],),
            )
            or 0
        )
        if accepted:
            raise TransitionError(
                f"contract {contract['code']} has {accepted} accepted"
                " deliveries; close it instead of cancelling history"
            )
    with store.write(args.actor):
        store.conn.execute(
            "UPDATE grape_contracts SET status = ? WHERE id = ?",
            (status, contract["id"]),
        )
        store.audit(
            args.actor,
            f"contract.{status}",
            "grape_contracts",
            int(contract["id"]),
            {"code": contract["code"]},
        )
    return {"contract": contract_view(store, get_contract(store, args.code))}


def deliver(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    contract = get_contract(store, args.code)
    if contract["status"] != "active":
        raise TransitionError(
            f"contract {contract['code']} is {contract['status']};"
            " deliveries need an active contract"
        )
    delivered_on = parse_date(args.on, "on")
    if contract["window_start"] and delivered_on < parse_date(
        str(contract["window_start"])
    ):
        raise ValidationError(
            f"delivery {delivered_on} is before the contract window"
            f" opens {contract['window_start']}"
        )
    if contract["window_end"] and delivered_on > parse_date(
        str(contract["window_end"])
    ):
        raise ValidationError(
            f"delivery {delivered_on} is after the contract window"
            f" closes {contract['window_end']}"
        )
    gross = parse_scaled(args.gross_kg, "gross-kg", 1000, minimum=1)
    tare = parse_scaled(args.tare_kg, "tare-kg", 1000, minimum=0)
    if tare >= gross:
        raise ValidationError(
            "tare must be less than gross; net weight would not be positive"
        )
    brix = (
        None
        if args.brix is None
        else parse_scaled(args.brix, "brix", 10, minimum=50, maximum=400)
    )
    ph = (
        None
        if args.ph is None
        else parse_scaled(args.ph, "ph", 100, minimum=200, maximum=600)
    )
    ta = (
        None
        if args.ta is None
        else parse_scaled(args.ta, "ta", 100, minimum=0, maximum=3000)
    )
    with store.write(args.actor):
        cur = store.conn.execute(
            "INSERT INTO grape_deliveries (contract_id, delivered_on,"
            " gross_grams, tare_grams, net_grams, brix_x10, ph_x100,"
            " ta_x100, vehicle, notes, created_at)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                contract["id"],
                delivered_on.isoformat(),
                gross,
                tare,
                gross - tare,
                brix,
                ph,
                ta,
                optional_text(args.vehicle, max_len=100),
                optional_text(args.notes),
                now_iso(),
            ),
        )
        delivery_id = int(cur.lastrowid or 0)
        store.audit(
            args.actor,
            "contract.deliver",
            "grape_deliveries",
            delivery_id,
            {
                "contract": contract["code"],
                "net_kg": format_scaled(gross - tare, 1000),
            },
        )
    view = contract_view(store, get_contract(store, args.code))
    view["delivery_id"] = delivery_id
    return {"contract": view}


def _get_delivery(store: Store, delivery_id: int) -> sqlite3.Row:
    row = store.one("SELECT * FROM grape_deliveries WHERE id = ?", (delivery_id,))
    if row is None:
        raise NotFoundError(f"no grape delivery {delivery_id}")
    return row


def accept_delivery(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    delivery = _get_delivery(store, args.delivery_id)
    if delivery["status"] != "pending":
        raise TransitionError(
            f"delivery {delivery['id']} is {delivery['status']}, not pending"
        )
    contract = get_contract(store, str(delivery["contract_id"]))
    if contract["status"] != "active":
        raise TransitionError(
            f"contract {contract['code']} is {contract['status']};"
            " pending deliveries can no longer be accepted"
        )
    warnings: list[str] = []
    price = int(contract["price_cents_per_kg"])
    adjusted = price
    min_brix = contract["min_brix_x10"]
    if min_brix is not None:
        if delivery["brix_x10"] is None:
            raise ValidationError(
                "this contract prices on Brix; record the delivery Brix"
                " before accepting"
            )
        shortfall_tenths = int(min_brix) - int(delivery["brix_x10"])
        if shortfall_tenths > 0:
            rate = int(contract["discount_bp_per_tenth"])
            if rate == 0:
                raise TransitionError(
                    f"delivery Brix {format_scaled(int(delivery['brix_x10']), 10)}"
                    f" is below the contract minimum"
                    f" {format_scaled(int(min_brix), 10)} and the contract"
                    " allows no discount; reject the load or renegotiate"
                )
            discount_bp = min(shortfall_tenths * rate, 10000)
            adjusted = price * (10000 - discount_bp) // 10000
            warnings.append(
                f"Brix {format_scaled(int(delivery['brix_x10']), 10)} is"
                f" {format_scaled(shortfall_tenths, 10)} below spec;"
                f" price discounted {discount_bp / 100:.2f}% to"
                f" {format_money(adjusted)}/kg"
            )
    max_brix = contract["max_brix_x10"]
    if (
        max_brix is not None
        and delivery["brix_x10"] is not None
        and int(delivery["brix_x10"]) > int(max_brix)
    ):
        warnings.append(
            f"Brix {format_scaled(int(delivery['brix_x10']), 10)} exceeds"
            f" the contract maximum {format_scaled(int(max_brix), 10)};"
            " fruit may be overripe"
        )
    accepted_grams = int(
        store.scalar(
            "SELECT COALESCE(SUM(net_grams), 0) FROM grape_deliveries"
            " WHERE contract_id = ? AND status = 'accepted'",
            (contract["id"],),
        )
        or 0
    )
    ceiling = (
        int(contract["target_grams"]) * (100 + int(contract["tolerance_pct"])) // 100
    )
    if accepted_grams + int(delivery["net_grams"]) > ceiling and not args.allow_over:
        raise ConflictError(
            f"accepting {format_scaled(int(delivery['net_grams']), 1000)} kg"
            f" would take contract {contract['code']} to"
            f" {format_scaled(accepted_grams + int(delivery['net_grams']), 1000)}"
            f" kg, past its {format_scaled(ceiling, 1000)} kg ceiling"
            " (target plus tolerance); pass --allow-over to accept anyway"
        )
    payable = round(int(delivery["net_grams"]) * adjusted / 1000)
    with store.write(args.actor):
        store.conn.execute(
            "UPDATE grape_deliveries SET status = 'accepted',"
            " adjusted_price_cents_per_kg = ?, payable_cents = ?"
            " WHERE id = ?",
            (adjusted, payable, delivery["id"]),
        )
        store.audit(
            args.actor,
            "contract.accept",
            "grape_deliveries",
            int(delivery["id"]),
            {
                "contract": contract["code"],
                "payable": format_money(payable),
                "allow_over": bool(args.allow_over),
            },
        )
    view = contract_view(store, get_contract(store, str(contract["code"])))
    view["accepted_delivery_id"] = int(delivery["id"])
    view["warnings"] = warnings
    return {"contract": view}


def reject_delivery(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    delivery = _get_delivery(store, args.delivery_id)
    if delivery["status"] != "pending":
        raise TransitionError(
            f"delivery {delivery['id']} is {delivery['status']}, not pending"
        )
    reason = require_text(args.reason, "reason", max_len=500)
    contract = get_contract(store, str(delivery["contract_id"]))
    with store.write(args.actor):
        store.conn.execute(
            "UPDATE grape_deliveries SET status = 'rejected',"
            " reject_reason = ? WHERE id = ?",
            (reason, delivery["id"]),
        )
        store.audit(
            args.actor,
            "contract.reject",
            "grape_deliveries",
            int(delivery["id"]),
            {"contract": contract["code"], "reason": reason},
        )
    return {
        "contract": contract_view(store, get_contract(store, str(contract["code"])))
    }


def list_contracts(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    sql = (
        "SELECT c.*, g.code AS grower_code, g.name AS grower_name,"
        " v.name AS variety_name FROM grape_contracts c"
        " JOIN growers g ON g.id = c.grower_id"
        " JOIN varieties v ON v.id = c.variety_id WHERE 1 = 1"
    )
    params: list[Any] = []
    if args.season:
        sql += " AND c.season = ?"
        params.append(args.season)
    if args.grower:
        sql += " AND c.grower_id = ?"
        params.append(get_grower(store, args.grower)["id"])
    if args.status:
        sql += " AND c.status = ?"
        params.append(require_choice(args.status, "status", CONTRACT_STATUSES))
    rows = store.all(sql + " ORDER BY c.season DESC, c.code", tuple(params))
    return {"contracts": [contract_view(store, row) for row in rows]}


def show_contract(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    return {"contract": contract_view(store, get_contract(store, args.code))}


def report(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    season = require_int(args.season, "season", minimum=1900, maximum=2100)
    rows = store.all(
        "SELECT c.*, g.code AS grower_code, g.name AS grower_name,"
        " v.name AS variety_name FROM grape_contracts c"
        " JOIN growers g ON g.id = c.grower_id"
        " JOIN varieties v ON v.id = c.variety_id"
        " WHERE c.season = ? AND c.status != 'cancelled' ORDER BY c.code",
        (season,),
    )
    views = [contract_view(store, row) for row in rows]
    by_grower: dict[str, dict[str, Any]] = {}
    for view in views:
        entry = by_grower.setdefault(
            str(view["grower_code"]),
            {"grower_code": view["grower_code"], "contracts": 0, "payable_cents": 0},
        )
        entry["contracts"] += 1
        entry["payable_cents"] += int(view["payable_cents"])
    for entry in by_grower.values():
        entry["payable"] = format_money(int(entry["payable_cents"]))
    total_payable = sum(int(v["payable_cents"]) for v in views)
    return {
        "season": season,
        "contracts": [
            {
                "code": v["code"],
                "grower_code": v["grower_code"],
                "variety_name": v["variety_name"],
                "status": v["status"],
                "target_kg": v["target_kg"],
                "accepted_kg": v["accepted_kg"],
                "accepted_pct_of_target": v["accepted_pct_of_target"],
                "weighted_brix": v["weighted_brix"],
                "payable": v["payable"],
                "shortfall": v["shortfall"],
            }
            for v in views
        ],
        "shortfalls": [v["code"] for v in views if v["shortfall"]],
        "by_grower": sorted(by_grower.values(), key=lambda e: e["grower_code"]),
        "total_payable_cents": total_payable,
        "total_payable": format_money(total_payable),
        "as_of": date.today().isoformat(),
    }


def register(sub: argparse._SubParsersAction[Any]) -> None:
    gro = sub.add_parser("grower", help="fruit growers").add_subparsers(
        dest="grower_command", required=True
    )
    p = gro.add_parser("add", help="register a grower")
    p.add_argument("code")
    p.add_argument("--name", required=True)
    p.add_argument("--region")
    p.add_argument("--contact")
    p.add_argument("--notes")
    p.set_defaults(handler=add_grower)
    for name, status in (("deactivate", "inactive"), ("reactivate", "active")):
        p = gro.add_parser(name, help=f"mark a grower {status}")
        p.add_argument("code")
        p.set_defaults(handler=lambda s, a, st=status: set_grower_status(s, a, st))
    p = gro.add_parser("list", help="list growers")
    p.add_argument("--status", choices=GROWER_STATUSES)
    p.set_defaults(handler=list_growers)

    con = sub.add_parser("contract", help="grape supply contracts").add_subparsers(
        dest="contract_command", required=True
    )
    p = con.add_parser("add", help="draft a grape supply contract")
    p.add_argument("code")
    p.add_argument("--grower", required=True)
    p.add_argument("--variety", required=True)
    p.add_argument("--season", type=int, required=True)
    p.add_argument("--target-kg", required=True)
    p.add_argument("--price-per-kg", required=True, help="USD per kg")
    p.add_argument("--min-brix")
    p.add_argument("--max-brix")
    p.add_argument(
        "--discount-bp-per-tenth",
        type=int,
        default=0,
        help="basis points off per 0.1 Brix below the minimum",
    )
    p.add_argument("--tolerance-pct", type=int, default=10)
    p.add_argument("--window-start", help="YYYY-MM-DD")
    p.add_argument("--window-end", help="YYYY-MM-DD")
    p.add_argument("--notes")
    p.set_defaults(handler=add_contract)
    for name, status in (
        ("activate", "active"),
        ("close", "closed"),
        ("cancel", "cancelled"),
    ):
        p = con.add_parser(name, help=f"move a contract to {status}")
        p.add_argument("code")
        p.set_defaults(handler=lambda s, a, st=status: set_contract_status(s, a, st))
    p = con.add_parser("deliver", help="record a weighed delivery")
    p.add_argument("code")
    p.add_argument("--on", required=True, help="YYYY-MM-DD")
    p.add_argument("--gross-kg", required=True)
    p.add_argument("--tare-kg", required=True)
    p.add_argument("--brix")
    p.add_argument("--ph")
    p.add_argument("--ta", help="titratable acidity g/L")
    p.add_argument("--vehicle")
    p.add_argument("--notes")
    p.set_defaults(handler=deliver)
    p = con.add_parser("accept", help="accept and price a delivery")
    p.add_argument("delivery_id", type=int)
    p.add_argument("--allow-over", action="store_true")
    p.set_defaults(handler=accept_delivery)
    p = con.add_parser("reject", help="reject a pending delivery")
    p.add_argument("delivery_id", type=int)
    p.add_argument("--reason", required=True)
    p.set_defaults(handler=reject_delivery)
    p = con.add_parser("list", help="list contracts")
    p.add_argument("--season", type=int)
    p.add_argument("--grower")
    p.add_argument("--status", choices=CONTRACT_STATUSES)
    p.set_defaults(handler=list_contracts)
    p = con.add_parser("show", help="show one contract with deliveries")
    p.add_argument("code")
    p.set_defaults(handler=show_contract)
    p = con.add_parser("report", help="season fulfilment and payables")
    p.add_argument("--season", type=int, required=True)
    p.set_defaults(handler=report)
