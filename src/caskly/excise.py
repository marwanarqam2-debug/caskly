"""Excise bonded warehouses, duty-suspended movements and duty ledger.

Wine held under duty suspension lives in a bonded warehouse under a
financial guarantee. Three kinds of movement move it:

* a *receipt* brings wine into bond (from production or another
  estate) and is credited when received;
* a *transfer* moves wine between bonded warehouses under suspension:
  dispatch debits the source, receipt credits the destination with
  what actually arrived, and any shortage beyond a half-percent
  transit allowance is charged duty as if removed for home use;
* a *removal* takes wine out of bond: for domestic sale duty falls
  due on the alcohol removed, while export and supervised
  destruction removals are duty-free but must carry a reference.

Duty is charged per litre of pure alcohol, so it depends on both
volume and strength: ``duty = litres x ABV x rate``, computed in
integer cents from millilitres and ABV x100 with half-up rounding.

The guarantee caps exposure: unpaid duty plus the potential duty on
wine in transit may never exceed the source warehouse's guarantee,
so a dispatch that would breach the guarantee is refused until duty
is paid down. A warehouse can only close empty, with nothing in
transit and no duty outstanding.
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

WAREHOUSE_STATUSES = ("active", "suspended", "closed")
MOVEMENT_KINDS = (
    "receipt",
    "transfer",
    "removal_domestic",
    "removal_export",
    "removal_destruction",
)
MOVEMENT_STATUSES = ("draft", "dispatched", "received", "cancelled")
SHORTAGE_ALLOWANCE_PERMILLE = 5  # 0.5% transit loss is duty-free


def duty_cents(volume_ml: int, abv_x100: int, rate_cents_per_l_alcohol: int) -> int:
    """Duty in cents on ``volume_ml`` at ``abv_x100``, half-up rounded."""
    numerator = volume_ml * abv_x100 * rate_cents_per_l_alcohol
    return (numerator + 5_000_000) // 10_000_000


def get_warehouse(store: Store, ref: str) -> sqlite3.Row:
    row = store.one(
        "SELECT * FROM excise_warehouses WHERE code = ? COLLATE NOCASE",
        (ref,),
    )
    if row is None:
        raise NotFoundError(f"excise warehouse {ref!r} not found")
    return row


def get_movement(store: Store, code: str) -> sqlite3.Row:
    row = store.one(
        "SELECT m.*, fw.code AS from_code, tw.code AS to_code"
        " FROM excise_movements m"
        " LEFT JOIN excise_warehouses fw ON fw.id = m.from_warehouse_id"
        " LEFT JOIN excise_warehouses tw ON tw.id = m.to_warehouse_id"
        " WHERE m.code = ? COLLATE NOCASE",
        (code,),
    )
    if row is None:
        raise NotFoundError(f"excise movement {code!r} not found")
    return row


def balance_ml(store: Store, warehouse_id: int) -> int:
    """Bonded stock: received in, minus dispatched out."""
    received = int(
        store.scalar(
            "SELECT COALESCE(SUM(received_ml), 0) FROM excise_movements"
            " WHERE to_warehouse_id = ? AND status = 'received'",
            (warehouse_id,),
        )
    )
    dispatched = int(
        store.scalar(
            "SELECT COALESCE(SUM(volume_ml), 0) FROM excise_movements"
            " WHERE from_warehouse_id = ?"
            " AND status IN ('dispatched', 'received')",
            (warehouse_id,),
        )
    )
    return received - dispatched


def in_transit_ml(store: Store, warehouse_id: int) -> int:
    return int(
        store.scalar(
            "SELECT COALESCE(SUM(volume_ml), 0) FROM excise_movements"
            " WHERE from_warehouse_id = ? AND kind = 'transfer'"
            " AND status = 'dispatched'",
            (warehouse_id,),
        )
    )


def duty_outstanding_cents(store: Store, warehouse_id: int) -> int:
    return int(
        store.scalar(
            "SELECT COALESCE(SUM(duty_cents - duty_paid_cents), 0)"
            " FROM excise_movements WHERE from_warehouse_id = ?",
            (warehouse_id,),
        )
    )


def exposure_cents(store: Store, warehouse_id: int) -> int:
    """Unpaid duty plus potential duty on wine in transit."""
    potential = 0
    for row in store.all(
        "SELECT volume_ml, abv_x100, duty_rate_cents FROM excise_movements"
        " WHERE from_warehouse_id = ? AND kind = 'transfer'"
        " AND status = 'dispatched'",
        (warehouse_id,),
    ):
        potential += duty_cents(
            int(row["volume_ml"]), int(row["abv_x100"]), int(row["duty_rate_cents"])
        )
    return duty_outstanding_cents(store, warehouse_id) + potential


def warehouse_view(store: Store, row: sqlite3.Row) -> dict[str, Any]:
    warehouse_id = int(row["id"])
    balance = balance_ml(store, warehouse_id)
    exposure = exposure_cents(store, warehouse_id)
    guarantee = int(row["guarantee_cents"])
    return {
        "code": row["code"],
        "name": row["name"],
        "licence_no": row["licence_no"],
        "status": row["status"],
        "capacity_l": format_scaled(int(row["capacity_ml"]), 1000),
        "balance_l": format_scaled(balance, 1000),
        "capacity_used_percent": percent(balance, int(row["capacity_ml"])),
        "in_transit_l": format_scaled(in_transit_ml(store, warehouse_id), 1000),
        "guarantee": format_money(guarantee),
        "guarantee_cents": guarantee,
        "exposure": format_money(exposure),
        "exposure_cents": exposure,
        "guarantee_headroom_cents": guarantee - exposure,
        "duty_outstanding_cents": duty_outstanding_cents(store, warehouse_id),
        "opened_on": row["opened_on"],
        "notes": row["notes"],
    }


def movement_view(row: sqlite3.Row) -> dict[str, Any]:
    volume = int(row["volume_ml"])
    received = row["received_ml"]
    shortage = None if received is None else volume - int(received)
    return {
        "code": row["code"],
        "kind": row["kind"],
        "status": row["status"],
        "from_warehouse": row["from_code"],
        "to_warehouse": row["to_code"],
        "wine": row["wine"],
        "volume_l": format_scaled(volume, 1000),
        "received_l": (
            None if received is None else format_scaled(int(received), 1000)
        ),
        "shortage_l": (None if shortage is None else format_scaled(shortage, 1000)),
        "abv_percent": format_scaled(int(row["abv_x100"]), 100),
        "duty_rate_cents_per_l_alcohol": int(row["duty_rate_cents"]),
        "duty": format_money(int(row["duty_cents"])),
        "duty_cents": int(row["duty_cents"]),
        "duty_paid_cents": int(row["duty_paid_cents"]),
        "duty_outstanding_cents": int(row["duty_cents"]) - int(row["duty_paid_cents"]),
        "reference": row["reference"],
        "dispatched_on": row["dispatched_on"],
        "received_on": row["received_on"],
        "notes": row["notes"],
    }


def _audit(
    store: Store, actor: str, action: str, entity: str, row_id: int, **d: Any
) -> None:
    store.audit(actor, f"excise.{action}", entity, row_id, d)


def _on(args: argparse.Namespace) -> date:
    return parse_date(args.on, "on") if getattr(args, "on", None) else date.today()


def warehouse_add(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    code = require_code(args.code)
    name = require_text(args.name, "name")
    licence = require_text(args.licence_no, "licence-no")
    capacity = parse_scaled(args.capacity_l, "capacity-l", 1000, minimum=1)
    guarantee = parse_money(args.guarantee, "guarantee")
    if guarantee < 0:
        raise ValidationError("guarantee must not be negative")
    opened = parse_date(args.opened, "opened") if args.opened else date.today()
    with store.write(args.actor):
        clash = store.one(
            "SELECT code FROM excise_warehouses WHERE licence_no = ? COLLATE NOCASE",
            (licence,),
        )
        if clash is not None:
            raise ValidationError(
                f"licence {licence!r} already belongs to warehouse {clash['code']}"
            )
        try:
            store.conn.execute(
                "INSERT INTO excise_warehouses (code, name, licence_no,"
                " capacity_ml, guarantee_cents, opened_on, notes, created_at)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    code,
                    name,
                    licence,
                    capacity,
                    guarantee,
                    opened.isoformat(),
                    optional_text(args.notes),
                    now_iso(),
                ),
            )
        except sqlite3.IntegrityError as exc:
            raise conflict_or_validation(
                exc, f"excise warehouse {code!r} already exists"
            ) from exc
        warehouse = get_warehouse(store, code)
        _audit(
            store,
            args.actor,
            "warehouse_add",
            "excise_warehouses",
            int(warehouse["id"]),
            code=code,
            licence_no=licence,
        )
    return {"warehouse": warehouse_view(store, get_warehouse(store, code))}


def _warehouse_transition(
    store: Store, args: argparse.Namespace, target: str, allowed: tuple[str, ...]
) -> dict[str, Any]:
    with store.write(args.actor):
        warehouse = get_warehouse(store, args.code)
        if warehouse["status"] not in allowed:
            raise TransitionError(
                f"warehouse {warehouse['code']} is {warehouse['status']};"
                f" it cannot become {target} from there"
            )
        if target == "closed":
            warehouse_id = int(warehouse["id"])
            balance = balance_ml(store, warehouse_id)
            if balance:
                raise TransitionError(
                    f"warehouse {warehouse['code']} still holds"
                    f" {format_scaled(balance, 1000)} l in bond;"
                    " remove or transfer it before closing"
                )
            if in_transit_ml(store, warehouse_id):
                raise TransitionError(
                    f"warehouse {warehouse['code']} has wine in transit;"
                    " it cannot close until every transfer is received"
                )
            outstanding = duty_outstanding_cents(store, warehouse_id)
            if outstanding:
                raise TransitionError(
                    f"warehouse {warehouse['code']} still owes"
                    f" {format_money(outstanding)} duty; pay it before closing"
                )
        store.conn.execute(
            "UPDATE excise_warehouses SET status = ? WHERE id = ?",
            (target, warehouse["id"]),
        )
        _audit(
            store,
            args.actor,
            f"warehouse_{target}",
            "excise_warehouses",
            int(warehouse["id"]),
            code=warehouse["code"],
        )
    return {"warehouse": warehouse_view(store, get_warehouse(store, args.code))}


def warehouse_suspend(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    return _warehouse_transition(store, args, "suspended", ("active",))


def warehouse_reinstate(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    return _warehouse_transition(store, args, "active", ("suspended",))


def warehouse_close(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    return _warehouse_transition(store, args, "closed", ("active", "suspended"))


def warehouse_show(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    return {"warehouse": warehouse_view(store, get_warehouse(store, args.code))}


def warehouse_list(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    sql = "SELECT * FROM excise_warehouses WHERE 1 = 1"
    params: list[Any] = []
    if args.status:
        sql += " AND status = ?"
        params.append(require_choice(args.status, "status", WAREHOUSE_STATUSES))
    rows = store.all(sql + " ORDER BY code", tuple(params))
    views = []
    for row in rows:
        view = warehouse_view(store, row)
        views.append(
            {
                key: view[key]
                for key in (
                    "code",
                    "name",
                    "licence_no",
                    "status",
                    "balance_l",
                    "in_transit_l",
                    "exposure_cents",
                    "guarantee_cents",
                )
            }
        )
    return {"warehouses": views, "count": len(views)}


def movement_add(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    code = require_code(args.code)
    kind = require_choice(args.kind, "kind", MOVEMENT_KINDS)
    wine = require_text(args.wine, "wine")
    volume = parse_scaled(args.volume_l, "volume-l", 1000, minimum=1)
    abv = parse_scaled(args.abv, "abv", 100, minimum=1, maximum=10000)
    rate = require_int(args.duty_rate_cents, "duty-rate-cents", minimum=0)
    reference = optional_text(args.reference)
    if kind in ("removal_export", "removal_destruction") and not reference:
        raise ValidationError(
            f"a {kind} removal needs --reference"
            " (export declaration or destruction certificate)"
        )
    if kind == "receipt" and args.from_warehouse:
        raise ValidationError("a receipt has no --from warehouse")
    if kind != "receipt" and not args.from_warehouse:
        raise ValidationError(f"a {kind} movement needs --from")
    if kind in ("receipt", "transfer") and not args.to_warehouse:
        raise ValidationError(f"a {kind} movement needs --to")
    if kind.startswith("removal") and args.to_warehouse:
        raise ValidationError("a removal has no --to warehouse")
    if (
        args.from_warehouse
        and args.to_warehouse
        and args.from_warehouse.lower() == args.to_warehouse.lower()
    ):
        raise ValidationError("--from and --to must be different warehouses")
    with store.write(args.actor):
        from_id = (
            int(get_warehouse(store, args.from_warehouse)["id"])
            if args.from_warehouse
            else None
        )
        to_id = (
            int(get_warehouse(store, args.to_warehouse)["id"])
            if args.to_warehouse
            else None
        )
        try:
            store.conn.execute(
                "INSERT INTO excise_movements (code, kind, from_warehouse_id,"
                " to_warehouse_id, wine, volume_ml, abv_x100, duty_rate_cents,"
                " reference, notes, created_at)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    code,
                    kind,
                    from_id,
                    to_id,
                    wine,
                    volume,
                    abv,
                    rate,
                    reference,
                    optional_text(args.notes),
                    now_iso(),
                ),
            )
        except sqlite3.IntegrityError as exc:
            raise conflict_or_validation(
                exc, f"excise movement {code!r} already exists"
            ) from exc
        movement = get_movement(store, code)
        _audit(
            store,
            args.actor,
            "movement_add",
            "excise_movements",
            int(movement["id"]),
            code=code,
            kind=kind,
        )
    return {"movement": movement_view(get_movement(store, code))}


def _require_active(warehouse: sqlite3.Row, what: str) -> None:
    if warehouse["status"] != "active":
        raise TransitionError(
            f"warehouse {warehouse['code']} is {warehouse['status']};"
            f" {what} needs an active warehouse"
        )


def movement_dispatch(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    on = _on(args)
    with store.write(args.actor):
        movement = get_movement(store, args.code)
        if movement["kind"] == "receipt":
            raise TransitionError("a receipt is credited with receive, not dispatched")
        if movement["status"] != "draft":
            raise TransitionError(
                f"movement {movement['code']} is {movement['status']};"
                " only a draft can be dispatched"
            )
        source = get_warehouse(store, str(movement["from_code"]))
        _require_active(source, "dispatch")
        if movement["kind"] == "transfer":
            destination = get_warehouse(store, str(movement["to_code"]))
            _require_active(destination, "transfer receipt")
            room = int(destination["capacity_ml"]) - balance_ml(
                store, int(destination["id"])
            )
            if int(movement["volume_ml"]) > room:
                raise InsufficientError(
                    f"destination {destination['code']} has"
                    f" {format_scaled(max(room, 0), 1000)} l of bonded"
                    " capacity free, less than the transfer volume"
                )
        balance = balance_ml(store, int(source["id"]))
        if int(movement["volume_ml"]) > balance:
            raise InsufficientError(
                f"warehouse {source['code']} holds"
                f" {format_scaled(balance, 1000)} l in bond, less than"
                f" the {format_scaled(int(movement['volume_ml']), 1000)} l"
                " movement"
            )
        duty = (
            duty_cents(
                int(movement["volume_ml"]),
                int(movement["abv_x100"]),
                int(movement["duty_rate_cents"]),
            )
            if movement["kind"] == "removal_domestic"
            else 0
        )
        potential = (
            duty_cents(
                int(movement["volume_ml"]),
                int(movement["abv_x100"]),
                int(movement["duty_rate_cents"]),
            )
            if movement["kind"] == "transfer"
            else duty
        )
        exposure_after = exposure_cents(store, int(source["id"])) + potential
        if exposure_after > int(source["guarantee_cents"]):
            raise InsufficientError(
                f"dispatch would take exposure to"
                f" {format_money(exposure_after)}, past the"
                f" {format_money(int(source['guarantee_cents']))} guarantee"
                f" on {source['code']}; pay duty down first"
            )
        store.conn.execute(
            "UPDATE excise_movements SET status = 'dispatched',"
            " dispatched_on = ?, duty_cents = ? WHERE id = ?",
            (on.isoformat(), duty, movement["id"]),
        )
        _audit(
            store,
            args.actor,
            "dispatch",
            "excise_movements",
            int(movement["id"]),
            code=movement["code"],
            duty_cents=duty,
        )
    return {"movement": movement_view(get_movement(store, args.code))}


def movement_receive(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    on = _on(args)
    with store.write(args.actor):
        movement = get_movement(store, args.code)
        if movement["kind"] == "receipt":
            if movement["status"] != "draft":
                raise TransitionError(
                    f"receipt {movement['code']} is {movement['status']};"
                    " only a draft receipt can be received"
                )
        elif movement["kind"] == "transfer":
            if movement["status"] != "dispatched":
                raise TransitionError(
                    f"transfer {movement['code']} is {movement['status']};"
                    " only a dispatched transfer can be received"
                )
        else:
            raise TransitionError(
                f"a {movement['kind']} removal is final at dispatch;"
                " there is nothing to receive"
            )
        destination = get_warehouse(store, str(movement["to_code"]))
        _require_active(destination, "receipt")
        if args.received_l:
            received = parse_scaled(args.received_l, "received-l", 1000, minimum=0)
        else:
            received = int(movement["volume_ml"])
        if received > int(movement["volume_ml"]):
            raise ValidationError(
                "received volume cannot exceed the dispatched volume"
                f" {format_scaled(int(movement['volume_ml']), 1000)} l"
            )
        room = int(destination["capacity_ml"]) - balance_ml(
            store, int(destination["id"])
        )
        if received > room:
            raise InsufficientError(
                f"destination {destination['code']} has"
                f" {format_scaled(max(room, 0), 1000)} l of bonded"
                " capacity free, less than the received volume"
            )
        shortage = int(movement["volume_ml"]) - received
        allowance = int(movement["volume_ml"]) * SHORTAGE_ALLOWANCE_PERMILLE // 1000
        chargeable = max(0, shortage - allowance)
        duty = (
            duty_cents(
                chargeable,
                int(movement["abv_x100"]),
                int(movement["duty_rate_cents"]),
            )
            if movement["kind"] == "transfer"
            else 0
        )
        store.conn.execute(
            "UPDATE excise_movements SET status = 'received',"
            " received_ml = ?, received_on = ?, duty_cents = ? WHERE id = ?",
            (received, on.isoformat(), duty, movement["id"]),
        )
        _audit(
            store,
            args.actor,
            "receive",
            "excise_movements",
            int(movement["id"]),
            code=movement["code"],
            received_ml=received,
            shortage_ml=shortage,
            duty_cents=duty,
        )
    return {"movement": movement_view(get_movement(store, args.code))}


def movement_cancel(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    with store.write(args.actor):
        movement = get_movement(store, args.code)
        if movement["status"] != "draft":
            raise TransitionError(
                f"movement {movement['code']} is {movement['status']};"
                " only a draft can be cancelled"
            )
        store.conn.execute(
            "UPDATE excise_movements SET status = 'cancelled' WHERE id = ?",
            (movement["id"],),
        )
        _audit(
            store,
            args.actor,
            "cancel",
            "excise_movements",
            int(movement["id"]),
            code=movement["code"],
        )
    return {"movement": movement_view(get_movement(store, args.code))}


def duty_pay(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    amount = parse_money(args.amount, "amount")
    if amount <= 0:
        raise ValidationError("amount must be positive")
    with store.write(args.actor):
        movement = get_movement(store, args.code)
        outstanding = int(movement["duty_cents"]) - int(movement["duty_paid_cents"])
        if outstanding <= 0:
            raise TransitionError(
                f"movement {movement['code']} has no duty outstanding"
            )
        if amount > outstanding:
            raise ValidationError(
                f"payment {format_money(amount)} exceeds the"
                f" {format_money(outstanding)} duty outstanding"
            )
        store.conn.execute(
            "UPDATE excise_movements SET duty_paid_cents = duty_paid_cents + ?"
            " WHERE id = ?",
            (amount, movement["id"]),
        )
        _audit(
            store,
            args.actor,
            "duty_pay",
            "excise_movements",
            int(movement["id"]),
            code=movement["code"],
            amount_cents=amount,
        )
    return {"movement": movement_view(get_movement(store, args.code))}


def movement_show(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    return {"movement": movement_view(get_movement(store, args.code))}


def movement_list(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    sql = (
        "SELECT m.*, fw.code AS from_code, tw.code AS to_code"
        " FROM excise_movements m"
        " LEFT JOIN excise_warehouses fw ON fw.id = m.from_warehouse_id"
        " LEFT JOIN excise_warehouses tw ON tw.id = m.to_warehouse_id"
        " WHERE 1 = 1"
    )
    params: list[Any] = []
    if args.kind:
        sql += " AND m.kind = ?"
        params.append(require_choice(args.kind, "kind", MOVEMENT_KINDS))
    if args.status:
        sql += " AND m.status = ?"
        params.append(require_choice(args.status, "status", MOVEMENT_STATUSES))
    if args.warehouse:
        warehouse = get_warehouse(store, args.warehouse)
        sql += " AND (m.from_warehouse_id = ? OR m.to_warehouse_id = ?)"
        params += [warehouse["id"], warehouse["id"]]
    if args.duty_outstanding:
        sql += " AND m.duty_cents > m.duty_paid_cents"
    rows = store.all(sql + " ORDER BY m.id", tuple(params))
    views = [movement_view(row) for row in rows]
    return {"movements": views, "count": len(views)}


def excise_report(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    warehouses = [
        warehouse_view(store, row)
        for row in store.all("SELECT * FROM excise_warehouses ORDER BY code")
    ]
    by_kind: dict[str, dict[str, Any]] = {}
    for row in store.all(
        "SELECT kind, COUNT(*) AS n,"
        " COALESCE(SUM(volume_ml), 0) AS volume_ml,"
        " COALESCE(SUM(duty_cents), 0) AS duty_cents,"
        " COALESCE(SUM(duty_paid_cents), 0) AS paid_cents"
        " FROM excise_movements WHERE status != 'cancelled'"
        " GROUP BY kind ORDER BY kind"
    ):
        by_kind[str(row["kind"])] = {
            "movements": int(row["n"]),
            "volume_l": format_scaled(int(row["volume_ml"]), 1000),
            "duty_cents": int(row["duty_cents"]),
            "duty_paid_cents": int(row["paid_cents"]),
        }
    total_balance = sum(
        balance_ml(store, int(row["id"]))
        for row in store.all("SELECT id FROM excise_warehouses")
    )
    total_duty = int(
        store.scalar("SELECT COALESCE(SUM(duty_cents), 0) FROM excise_movements")
    )
    total_paid = int(
        store.scalar("SELECT COALESCE(SUM(duty_paid_cents), 0) FROM excise_movements")
    )
    shortages = int(
        store.scalar(
            "SELECT COALESCE(SUM(volume_ml - received_ml), 0)"
            " FROM excise_movements WHERE kind = 'transfer'"
            " AND status = 'received'"
        )
    )
    return {
        "warehouses": warehouses,
        "by_kind": by_kind,
        "total_balance_l": format_scaled(total_balance, 1000),
        "total_in_transit_l": format_scaled(
            sum(
                in_transit_ml(store, int(row["id"]))
                for row in store.all("SELECT id FROM excise_warehouses")
            ),
            1000,
        ),
        "shortage_l": format_scaled(shortages, 1000),
        "duty_cents": total_duty,
        "duty_paid_cents": total_paid,
        "duty_outstanding_cents": total_duty - total_paid,
        "duty_outstanding": format_money(total_duty - total_paid),
    }


def register(sub: argparse._SubParsersAction[Any]) -> None:
    exc = sub.add_parser(
        "excise", help="bonded warehouses, movements and duty"
    ).add_subparsers(dest="excise_command", required=True)

    p = exc.add_parser("warehouse-add", help="open a bonded warehouse")
    p.add_argument("code")
    p.add_argument("--name", required=True)
    p.add_argument("--licence-no", required=True)
    p.add_argument("--capacity-l", required=True)
    p.add_argument("--guarantee", required=True, help="USD guarantee amount")
    p.add_argument("--opened")
    p.add_argument("--notes")
    p.set_defaults(handler=warehouse_add)

    for name, handler, help_text in (
        ("warehouse-suspend", warehouse_suspend, "suspend a warehouse"),
        ("warehouse-reinstate", warehouse_reinstate, "reinstate a warehouse"),
        ("warehouse-close", warehouse_close, "close an empty warehouse"),
        ("warehouse-show", warehouse_show, "show a warehouse and exposure"),
    ):
        p = exc.add_parser(name, help=help_text)
        p.add_argument("code")
        p.set_defaults(handler=handler)

    p = exc.add_parser("warehouses", help="list bonded warehouses")
    p.add_argument("--status")
    p.set_defaults(handler=warehouse_list)

    p = exc.add_parser("movement-add", help="draft a bonded movement")
    p.add_argument("code")
    p.add_argument("--kind", required=True, choices=MOVEMENT_KINDS)
    p.add_argument("--from", dest="from_warehouse")
    p.add_argument("--to", dest="to_warehouse")
    p.add_argument("--wine", required=True)
    p.add_argument("--volume-l", required=True)
    p.add_argument("--abv", required=True, help="alcohol by volume percent")
    p.add_argument(
        "--duty-rate-cents",
        type=int,
        required=True,
        help="cents per litre of pure alcohol",
    )
    p.add_argument("--reference")
    p.add_argument("--notes")
    p.set_defaults(handler=movement_add)

    p = exc.add_parser("dispatch", help="dispatch a transfer or removal")
    p.add_argument("code")
    p.add_argument("--on")
    p.set_defaults(handler=movement_dispatch)

    p = exc.add_parser("receive", help="receive a receipt or transfer")
    p.add_argument("code")
    p.add_argument("--received-l")
    p.add_argument("--on")
    p.set_defaults(handler=movement_receive)

    p = exc.add_parser("cancel", help="cancel a draft movement")
    p.add_argument("code")
    p.set_defaults(handler=movement_cancel)

    p = exc.add_parser("duty-pay", help="pay duty outstanding on a movement")
    p.add_argument("code")
    p.add_argument("--amount", required=True, help="USD amount")
    p.set_defaults(handler=duty_pay)

    p = exc.add_parser("movement-show", help="show one movement")
    p.add_argument("code")
    p.set_defaults(handler=movement_show)

    p = exc.add_parser("movements", help="list bonded movements")
    p.add_argument("--kind")
    p.add_argument("--status")
    p.add_argument("--warehouse")
    p.add_argument("--duty-outstanding", action="store_true")
    p.set_defaults(handler=movement_list)

    p = exc.add_parser("report", help="bonded stock, transit and duty totals")
    p.set_defaults(handler=excise_report)
