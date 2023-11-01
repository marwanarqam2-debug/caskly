"""Pomace and winery byproduct valorisation.

Byproduct streams (marc, seeds, skins, lees, tartrate, stems)
carry an expected yield per tonne crushed and a storage limit;
batches received against a crush reference spoil -- derived from
the receipt date plus the stream limit, never stored -- once the
limit passes, and spoiled raw material can be disposed of but
never processed into saleable product. Processing runs enforce a
mass balance (output plus recorded loss never exceeds input) and
produce stock in the product's sale unit (kilograms, or litres
for seed oil and spirit). Sales draw that stock oldest-first
(FIFO by run), skip perishable stock past its own storage limit,
honour buyer contract price and minimum lot when a contract is
named, and track payment as unpaid / partial / paid from the
payment ledger. Disposals record reason, method, cost and a
compliance note for spoiled or unsellable material, raw or
processed. Batch status is re-derived from quantities after
every mutation: received -> processing -> processed, ending
sold or disposed once nothing remains.
"""

from __future__ import annotations

import argparse
import sqlite3
from collections.abc import Callable
from datetime import date, timedelta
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
    parse_date,
    parse_money,
    parse_scaled,
    percent,
    require_choice,
    require_code,
    require_int,
    require_text,
)

STREAM_KINDS = ("marc", "seeds", "skins", "lees", "tartrate", "stems", "other")
STREAM_STATUSES = ("active", "retired")
BATCH_STATUSES = ("received", "processing", "processed", "sold", "disposed")
PRODUCT_UNITS = {
    "seed_oil": "l",
    "compost": "kg",
    "tartrate": "kg",
    "spirit": "l",
    "animal_feed": "kg",
    "grape_seed": "kg",
    "dried_skins": "kg",
    "soil_amendment": "kg",
    "other": "kg",
}
PRODUCTS = tuple(PRODUCT_UNITS)
# Processed stock that itself goes off: it inherits the stream's
# storage limit counted from the processing date. Oil, spirit,
# tartrate and compost are shelf-stable and never expire here.
PERISHABLE_PRODUCTS = ("animal_feed", "grape_seed", "dried_skins")
DISPOSAL_REASONS = (
    "spoiled",
    "contaminated",
    "unsellable",
    "spilled",
    "regulatory",
    "other",
)
DISPOSAL_METHODS = (
    "landfill",
    "composted_on_site",
    "incineration",
    "anaerobic_digestion",
    "land_spread",
    "other",
)
SPOILAGE_RISK_DAYS = 7

_audit = entity_auditor("pomace")

_BATCH_SELECT = (
    "SELECT b.*, s.code AS stream_code, s.kind AS stream_kind,"
    " s.storage_limit_days AS storage_limit_days,"
    " s.expected_yield_kg_per_tonne_x10 AS expected_yield_x10"
    " FROM pomace_batches b JOIN pomace_streams s ON s.id = b.stream_id"
)
_RUN_SELECT = (
    "SELECT r.*, b.code AS batch_code, b.stream_id AS stream_id,"
    " s.code AS stream_code, s.storage_limit_days AS storage_limit_days"
    " FROM pomace_runs r"
    " JOIN pomace_batches b ON b.id = r.batch_id"
    " JOIN pomace_streams s ON s.id = b.stream_id"
)
_SALE_SELECT = (
    "SELECT sa.*, bu.code AS buyer_code, bu.name AS buyer_name,"
    " co.code AS contract_code FROM pomace_sales sa"
    " JOIN pomace_buyers bu ON bu.id = sa.buyer_id"
    " LEFT JOIN pomace_contracts co ON co.id = sa.contract_id"
)


def _int_scalar(store: Store, sql: str, params: tuple[Any, ...] = ()) -> int:
    return int(store.scalar(sql, params) or 0)


def _kg(grams: int) -> str:
    return format_scaled(grams, 1000)


def _parse_kg(value: str, field: str) -> int:
    return parse_scaled(value, field, 1000, minimum=0)


def _units(units: int, unit: str) -> str:
    return litres(units) if unit == "l" else _kg(units)


def _parse_units(value: str, field: str, unit: str) -> int:
    if unit == "l":
        return parse_litres(value, field)
    return _parse_kg(value, field)


def _by_code(store: Store, table: str, ref: str, label: str) -> sqlite3.Row:
    row = store.one(
        f"SELECT * FROM {table}"  # noqa: S608 - table is a literal below
        " WHERE code = ? COLLATE NOCASE OR id = ?",
        (ref, int(ref) if ref.isdigit() else -1),
    )
    if row is None:
        raise NotFoundError(f"no {label} {ref!r}")
    return row


def get_stream(store: Store, ref: str) -> sqlite3.Row:
    return _by_code(store, "pomace_streams", ref, "byproduct stream")


def get_buyer(store: Store, ref: str) -> sqlite3.Row:
    return _by_code(store, "pomace_buyers", ref, "byproduct buyer")


def get_contract(store: Store, ref: str) -> sqlite3.Row:
    row = store.one(
        "SELECT c.*, bu.code AS buyer_code FROM pomace_contracts c"  # noqa: S608
        " JOIN pomace_buyers bu ON bu.id = c.buyer_id"
        " WHERE c.code = ? COLLATE NOCASE OR c.id = ?",
        (ref, int(ref) if ref.isdigit() else -1),
    )
    if row is None:
        raise NotFoundError(f"no byproduct contract {ref!r}")
    return row


def get_batch(store: Store, ref: str) -> sqlite3.Row:
    row = store.one(
        _BATCH_SELECT + " WHERE b.code = ? COLLATE NOCASE OR b.id = ?",
        (ref, int(ref) if ref.isdigit() else -1),
    )
    if row is None:
        raise NotFoundError(f"no byproduct batch {ref!r}")
    return row


def get_run(store: Store, run_id: int) -> sqlite3.Row:
    row = store.one(_RUN_SELECT + " WHERE r.id = ?", (run_id,))
    if row is None:
        raise NotFoundError(f"no processing run {run_id}")
    return row


def get_sale(store: Store, ref: str) -> sqlite3.Row:
    row = store.one(
        _SALE_SELECT + " WHERE sa.code = ? COLLATE NOCASE OR sa.id = ?",
        (ref, int(ref) if ref.isdigit() else -1),
    )
    if row is None:
        raise NotFoundError(f"no byproduct sale {ref!r}")
    return row


def _batch_quantities(store: Store, batch_id: int) -> dict[str, int]:
    row = store.one(
        "SELECT (SELECT COALESCE(SUM(input_g), 0) FROM pomace_runs"
        " WHERE batch_id = ?) AS processed_input,"
        " (SELECT COALESCE(SUM(quantity_g), 0) FROM pomace_disposals"
        " WHERE batch_id = ?) AS disposed_raw,"
        " (SELECT COALESCE(SUM(output_g), 0) FROM pomace_runs"
        " WHERE batch_id = ?) AS output_g,"
        " (SELECT COALESCE(SUM(loss_g), 0) FROM pomace_runs"
        " WHERE batch_id = ?) AS loss_g",
        (batch_id,) * 4,
    )
    if row is None:  # aggregate always returns one row
        raise ValidationError("batch quantities unavailable")
    return {
        "processed_input_g": int(row["processed_input"]),
        "disposed_raw_g": int(row["disposed_raw"]),
        "output_g": int(row["output_g"]),
        "loss_g": int(row["loss_g"]),
    }


def _run_stock(store: Store, run: sqlite3.Row) -> dict[str, int]:
    output_units = int(run["output_ml"] if run["unit"] == "l" else run["output_g"])
    sold = _int_scalar(
        store,
        "SELECT COALESCE(SUM(quantity_units), 0)"
        " FROM pomace_sale_allocations WHERE run_id = ?",
        (run["id"],),
    )
    disposed = _int_scalar(
        store,
        "SELECT COALESCE(SUM(quantity_units), 0)"
        " FROM pomace_disposals WHERE run_id = ?",
        (run["id"],),
    )
    return {
        "output_units": output_units,
        "sold_units": sold,
        "disposed_units": disposed,
        "on_hand_units": output_units - sold - disposed,
    }


def _run_expires_on(run: sqlite3.Row) -> date | None:
    if run["product"] not in PERISHABLE_PRODUCTS:
        return None
    return date.fromisoformat(str(run["processed_on"])) + timedelta(
        days=int(run["storage_limit_days"])
    )


def _batch_expires_on(batch: sqlite3.Row) -> date:
    return date.fromisoformat(str(batch["received_on"])) + timedelta(
        days=int(batch["storage_limit_days"])
    )


def _sync_batch_status(store: Store, batch_id: int) -> str:
    """Re-derive the stored lifecycle status from quantities."""
    batch = get_batch(store, str(batch_id))
    quantities = _batch_quantities(store, batch_id)
    remaining_raw = (
        int(batch["quantity_g"])
        - quantities["processed_input_g"]
        - quantities["disposed_raw_g"]
    )
    if remaining_raw > 0:
        status = (
            "received"
            if quantities["processed_input_g"] == 0
            and quantities["disposed_raw_g"] == 0
            else "processing"
        )
    else:
        runs = store.all(_RUN_SELECT + " WHERE r.batch_id = ?", (batch_id,))
        run_stock = [_run_stock(store, r) for r in runs]
        stock = sum(s["on_hand_units"] for s in run_stock)
        sold = sum(s["sold_units"] for s in run_stock)
        disposed_output = _int_scalar(
            store,
            "SELECT COALESCE(SUM(quantity_g), 0) FROM pomace_disposals d"
            " JOIN pomace_runs r ON r.id = d.run_id WHERE r.batch_id = ?",
            (batch_id,),
        )
        disposed = quantities["disposed_raw_g"] + disposed_output
        if stock > 0:
            status = "processed"
        elif sold > 0:
            status = "sold"
        elif disposed > 0:
            status = "disposed"
        else:
            status = "processed"  # everything left as recorded loss
    if status != batch["status"]:
        store.conn.execute(
            "UPDATE pomace_batches SET status = ? WHERE id = ?",
            (status, batch_id),
        )
    return status


def stream_view(store: Store, stream: sqlite3.Row, on: date) -> dict[str, Any]:
    batches = store.all(
        _BATCH_SELECT + " WHERE b.stream_id = ? ORDER BY b.received_on, b.id",
        (stream["id"],),
    )
    received_g = sum(int(b["quantity_g"]) for b in batches)
    remaining_g = 0
    spoiled_g = 0
    for batch in batches:
        quantities = _batch_quantities(store, int(batch["id"]))
        left = (
            int(batch["quantity_g"])
            - quantities["processed_input_g"]
            - quantities["disposed_raw_g"]
        )
        remaining_g += left
        if left > 0 and on > _batch_expires_on(batch):
            spoiled_g += left
    expected_x10 = int(stream["expected_yield_kg_per_tonne_x10"])
    return {
        "id": int(stream["id"]),
        "code": stream["code"],
        "name": stream["name"],
        "kind": stream["kind"],
        "expected_yield_kg_per_tonne": format_scaled(expected_x10, 10),
        "expected_yield_pct": round(expected_x10 / 100, 1),
        "storage_limit_days": int(stream["storage_limit_days"]),
        "status": stream["status"],
        "batches": len(batches),
        "received_kg": _kg(received_g),
        "remaining_raw_kg": _kg(remaining_g),
        "spoiled_raw_kg": _kg(spoiled_g),
        "notes": stream["notes"],
    }


def batch_view(store: Store, batch: sqlite3.Row, on: date) -> dict[str, Any]:
    quantities = _batch_quantities(store, int(batch["id"]))
    remaining_raw = (
        int(batch["quantity_g"])
        - quantities["processed_input_g"]
        - quantities["disposed_raw_g"]
    )
    expires = _batch_expires_on(batch)
    spoiled = remaining_raw > 0 and on > expires
    runs = store.all(
        _RUN_SELECT + " WHERE r.batch_id = ? ORDER BY r.processed_on, r.id",
        (batch["id"],),
    )
    crush_x1000 = int(batch["crush_tonnes_x1000"])
    expected_g = crush_x1000 * int(batch["expected_yield_x10"]) // 10
    return {
        "id": int(batch["id"]),
        "code": batch["code"],
        "stream": batch["stream_code"],
        "stream_kind": batch["stream_kind"],
        "source_ref": batch["source_ref"],
        "received_on": batch["received_on"],
        "expires_on": expires.isoformat(),
        "days_to_expiry": (expires - on).days,
        "spoiled": spoiled,
        "spoilage_risk": bool(
            remaining_raw > 0
            and not spoiled
            and (expires - on).days <= SPOILAGE_RISK_DAYS
        ),
        "quantity_kg": _kg(int(batch["quantity_g"])),
        "crush_tonnes": format_scaled(crush_x1000, 1000),
        "expected_kg": _kg(expected_g) if crush_x1000 else None,
        "received_vs_expected_pct": (
            percent(int(batch["quantity_g"]), expected_g) if expected_g else None
        ),
        "moisture_pct": format_scaled(int(batch["moisture_pct_x100"]), 100),
        "status": batch["status"],
        "processed_input_kg": _kg(quantities["processed_input_g"]),
        "remaining_raw_kg": _kg(remaining_raw),
        "disposed_raw_kg": _kg(quantities["disposed_raw_g"]),
        "output_kg": _kg(quantities["output_g"]),
        "loss_kg": _kg(quantities["loss_g"]),
        "runs": [run_view(store, r, on) for r in runs],
        "notes": batch["notes"],
    }


def run_view(store: Store, run: sqlite3.Row, on: date) -> dict[str, Any]:
    stock = _run_stock(store, run)
    expires = _run_expires_on(run)
    unit = str(run["unit"])
    return {
        "id": int(run["id"]),
        "batch": run["batch_code"],
        "stream": run["stream_code"],
        "product": run["product"],
        "unit": unit,
        "processed_on": run["processed_on"],
        "operator": run["operator"],
        "method": run["method"],
        "input_kg": _kg(int(run["input_g"])),
        "output_kg": _kg(int(run["output_g"])),
        "output_l": litres(int(run["output_ml"])) if unit == "l" else None,
        "output": _units(stock["output_units"], unit),
        "loss_kg": _kg(int(run["loss_g"])),
        "residual_kg": _kg(
            int(run["input_g"]) - int(run["output_g"]) - int(run["loss_g"])
        ),
        "yield_pct": percent(int(run["output_g"]), int(run["input_g"])),
        "cost": format_money(int(run["cost_cents"])),
        "sold": _units(stock["sold_units"], unit),
        "disposed": _units(stock["disposed_units"], unit),
        "on_hand": _units(stock["on_hand_units"], unit),
        "expires_on": expires.isoformat() if expires else None,
        "expired": bool(expires and on > expires and stock["on_hand_units"] > 0),
        "notes": run["notes"],
    }


def buyer_view(store: Store, buyer: sqlite3.Row) -> dict[str, Any]:
    contracts = _int_scalar(
        store,
        "SELECT COUNT(*) FROM pomace_contracts WHERE buyer_id = ?",
        (buyer["id"],),
    )
    sales = store.all("SELECT * FROM pomace_sales WHERE buyer_id = ?", (buyer["id"],))
    invoiced = sum(int(s["amount_cents"]) for s in sales)
    paid = _int_scalar(
        store,
        "SELECT COALESCE(SUM(p.amount_cents), 0) FROM pomace_payments p"
        " JOIN pomace_sales sa ON sa.id = p.sale_id WHERE sa.buyer_id = ?",
        (buyer["id"],),
    )
    return {
        "id": int(buyer["id"]),
        "code": buyer["code"],
        "name": buyer["name"],
        "contact": buyer["contact"],
        "status": buyer["status"],
        "contracts": contracts,
        "sales": len(sales),
        "invoiced": format_money(invoiced),
        "paid": format_money(paid),
        "outstanding": format_money(invoiced - paid),
        "notes": buyer["notes"],
    }


def contract_view(contract: sqlite3.Row) -> dict[str, Any]:
    unit = str(contract["unit"])
    return {
        "id": int(contract["id"]),
        "code": contract["code"],
        "buyer": contract["buyer_code"],
        "product": contract["product"],
        "unit": unit,
        "price_per_unit": format_money(int(contract["price_cents_per_unit"])),
        "min_lot": _units(int(contract["min_lot_units"]), unit),
        "starts_on": contract["starts_on"],
        "ends_on": contract["ends_on"],
        "status": contract["status"],
        "notes": contract["notes"],
    }


def _sale_paid_cents(store: Store, sale_id: int) -> int:
    return _int_scalar(
        store,
        "SELECT COALESCE(SUM(amount_cents), 0) FROM pomace_payments"
        " WHERE sale_id = ?",
        (sale_id,),
    )


def sale_view(store: Store, sale: sqlite3.Row, on: date) -> dict[str, Any]:
    paid = _sale_paid_cents(store, int(sale["id"]))
    amount = int(sale["amount_cents"])
    if paid >= amount:
        payment_status = "paid"
    elif paid > 0:
        payment_status = "partial"
    else:
        payment_status = "unpaid"
    allocations = store.all(
        "SELECT a.*, r.product AS product, b.code AS batch_code"
        " FROM pomace_sale_allocations a"
        " JOIN pomace_runs r ON r.id = a.run_id"
        " JOIN pomace_batches b ON b.id = r.batch_id"
        " WHERE a.sale_id = ? ORDER BY a.id",
        (sale["id"],),
    )
    payments = store.all(
        "SELECT * FROM pomace_payments WHERE sale_id = ?" " ORDER BY paid_on, id",
        (sale["id"],),
    )
    unit = str(sale["unit"])
    return {
        "id": int(sale["id"]),
        "code": sale["code"],
        "buyer": sale["buyer_code"],
        "contract": sale["contract_code"],
        "product": sale["product"],
        "unit": unit,
        "quantity": _units(int(sale["quantity_units"]), unit),
        "price_per_unit": format_money(int(sale["price_cents_per_unit"])),
        "amount": format_money(amount),
        "paid": format_money(paid),
        "balance": format_money(amount - paid),
        "payment_status": payment_status,
        "sold_on": sale["sold_on"],
        "due_on": sale["due_on"],
        "overdue": bool(
            payment_status != "paid" and on.isoformat() > str(sale["due_on"])
        ),
        "allocations": [
            {
                "run_id": int(a["run_id"]),
                "batch": a["batch_code"],
                "quantity": _units(int(a["quantity_units"]), unit),
            }
            for a in allocations
        ],
        "payments": [
            {
                "id": int(p["id"]),
                "amount": format_money(int(p["amount_cents"])),
                "paid_on": p["paid_on"],
                "method": p["method"],
                "reference": p["reference"],
            }
            for p in payments
        ],
        "notes": sale["notes"],
    }


def disposal_view(disposal: sqlite3.Row) -> dict[str, Any]:
    return {
        "id": int(disposal["id"]),
        "batch": disposal["batch_code"],
        "run_id": int(disposal["run_id"]) if disposal["run_id"] else None,
        "product": disposal["product"],
        "quantity": _units(
            int(disposal["quantity_units"]), str(disposal["unit"] or "kg")
        ),
        "quantity_kg": _kg(int(disposal["quantity_g"])),
        "reason": disposal["reason"],
        "method": disposal["method"],
        "disposed_on": disposal["disposed_on"],
        "cost": format_money(int(disposal["cost_cents"])),
        "compliance_note": disposal["compliance_note"],
        "notes": disposal["notes"],
    }


def _get_disposal(store: Store, disposal_id: int) -> sqlite3.Row:
    row = store.one(
        "SELECT d.*, COALESCE(b.code, rb.code) AS batch_code,"  # noqa: S608
        " r.product AS product, r.unit AS unit FROM pomace_disposals d"
        " LEFT JOIN pomace_batches b ON b.id = d.batch_id"
        " LEFT JOIN pomace_runs r ON r.id = d.run_id"
        " LEFT JOIN pomace_batches rb ON rb.id = r.batch_id"
        " WHERE d.id = ?",
        (disposal_id,),
    )
    if row is None:
        raise NotFoundError(f"no disposal {disposal_id}")
    return row


def _insert(store: Store, table: str, **columns: Any) -> int:
    """Insert one row; table/columns are module literals, values bound."""
    names = ", ".join(columns)
    marks = ", ".join("?" for _ in columns)
    cursor = store.conn.execute(
        f"INSERT INTO {table} ({names}) VALUES ({marks})",  # noqa: S608
        tuple(columns.values()),
    )
    return int(cursor.lastrowid or 0)


def stream_add(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    code = require_code(args.code)
    kind = require_choice(args.kind, "kind", STREAM_KINDS)
    expected = parse_scaled(
        args.expected_yield_kg_per_tonne or "0",
        "expected-yield-kg-per-tonne",
        10,
        minimum=0,
        maximum=10000,
    )
    limit = require_int(
        args.storage_limit_days, "storage-limit-days", minimum=1, maximum=3650
    )
    with store.write(args.actor):
        try:
            stream_id = _insert(
                store,
                "pomace_streams",
                code=code,
                name=require_text(args.name, "name"),
                kind=kind,
                expected_yield_kg_per_tonne_x10=expected,
                storage_limit_days=limit,
                status="active",
                notes=optional_text(args.notes),
                actor=args.actor,
                created_at=now_iso(),
            )
        except sqlite3.IntegrityError as exc:
            raise conflict_or_validation(
                exc, f"byproduct stream {code!r} already exists"
            ) from exc
        _audit(
            store,
            args.actor,
            "stream_add",
            "pomace_streams",
            stream_id,
            code=code,
            kind=kind,
        )
    return {"stream": stream_view(store, get_stream(store, code), on_date(args))}


def stream_status(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    status = require_choice(args.status, "status", STREAM_STATUSES)
    with store.write(args.actor):
        stream = get_stream(store, args.stream)
        if stream["status"] == status:
            raise TransitionError(f"stream {stream['code']} is already {status}")
        store.conn.execute(
            "UPDATE pomace_streams SET status = ? WHERE id = ?",
            (status, stream["id"]),
        )
        _audit(
            store,
            args.actor,
            "stream_status",
            "pomace_streams",
            int(stream["id"]),
            code=stream["code"],
            status=status,
        )
    return {"stream": stream_view(store, get_stream(store, args.stream), on_date(args))}


def stream_list(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    on = on_date(args)
    rows = store.all("SELECT * FROM pomace_streams ORDER BY code")
    if args.status:
        status = require_choice(args.status, "status", STREAM_STATUSES)
        rows = [r for r in rows if r["status"] == status]
    return {
        "streams": [stream_view(store, r, on) for r in rows],
        "count": len(rows),
        "as_of": on.isoformat(),
    }


def batch_receive(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    code = require_code(args.code)
    source_ref = require_text(args.source_ref, "source-ref")
    quantity_g = _parse_kg(args.quantity_kg, "quantity-kg")
    if quantity_g <= 0:
        raise ValidationError("quantity-kg must be positive")
    crush = parse_scaled(args.crush_tonnes or "0", "crush-tonnes", 1000, minimum=0)
    moisture = parse_scaled(
        args.moisture_pct or "0", "moisture-pct", 100, minimum=0, maximum=10000
    )
    on = on_date(args)
    with store.write(args.actor):
        stream = get_stream(store, args.stream)
        if stream["status"] != "active":
            raise TransitionError(
                f"stream {stream['code']} is {stream['status']}; no new batches"
            )
        try:
            batch_id = _insert(
                store,
                "pomace_batches",
                code=code,
                stream_id=stream["id"],
                source_ref=source_ref,
                received_on=on.isoformat(),
                quantity_g=quantity_g,
                crush_tonnes_x1000=crush,
                moisture_pct_x100=moisture,
                status="received",
                notes=optional_text(args.notes),
                actor=args.actor,
                created_at=now_iso(),
            )
        except sqlite3.IntegrityError as exc:
            raise conflict_or_validation(
                exc, f"byproduct batch {code!r} already exists"
            ) from exc
        _audit(
            store,
            args.actor,
            "batch_receive",
            "pomace_batches",
            batch_id,
            code=code,
            stream=stream["code"],
            source_ref=source_ref,
            quantity_kg=_kg(quantity_g),
        )
    return {"batch": batch_view(store, get_batch(store, code), on)}


def batch_list(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    on = on_date(args)
    rows = store.all(_BATCH_SELECT + " ORDER BY b.received_on, b.id")
    if args.stream:
        stream_id = int(get_stream(store, args.stream)["id"])
        rows = [r for r in rows if int(r["stream_id"]) == stream_id]
    views = [batch_view(store, r, on) for r in rows]
    if args.status:
        status = require_choice(args.status, "status", BATCH_STATUSES)
        views = [v for v in views if v["status"] == status]
    if args.spoiled:
        views = [v for v in views if v["spoiled"]]
    return {"batches": views, "count": len(views), "as_of": on.isoformat()}


def _remaining_raw_g(store: Store, batch: sqlite3.Row) -> int:
    quantities = _batch_quantities(store, int(batch["id"]))
    return (
        int(batch["quantity_g"])
        - quantities["processed_input_g"]
        - quantities["disposed_raw_g"]
    )


def process_add(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    product = require_choice(args.product, "product", PRODUCTS)
    unit = PRODUCT_UNITS[product]
    input_g = _parse_kg(args.input_kg, "input-kg")
    output_g = _parse_kg(args.output_kg, "output-kg")
    loss_g = _parse_kg(args.loss_kg or "0", "loss-kg")
    output_ml = parse_litres(args.output_l, "output-l") if args.output_l else 0
    cost = parse_money(args.cost, "cost") if args.cost else 0
    if input_g <= 0:
        raise ValidationError("input-kg must be positive")
    if unit == "l" and output_ml <= 0:
        raise ValidationError(f"{product} is sold by the litre; output-l is required")
    if unit == "kg" and output_g <= 0:
        raise ValidationError("output-kg must be positive")
    if unit == "kg" and output_ml:
        raise ValidationError(f"{product} is sold by the kilogram; drop output-l")
    if cost < 0:
        raise ValidationError("cost cannot be negative")
    if output_g + loss_g > input_g:
        raise ValidationError(
            f"mass balance broken: output {_kg(output_g)} kg plus loss"
            f" {_kg(loss_g)} kg exceeds input {_kg(input_g)} kg"
        )
    on = on_date(args)
    with store.write(args.actor):
        batch = get_batch(store, args.batch)
        if on < date.fromisoformat(str(batch["received_on"])):
            raise ValidationError(
                f"run dated {on.isoformat()} is before batch {batch['code']}"
                f" was received on {batch['received_on']}"
            )
        remaining = _remaining_raw_g(store, batch)
        if remaining <= 0:
            raise TransitionError(
                f"batch {batch['code']} is {batch['status']}; no raw material remains"
            )
        if on > _batch_expires_on(batch):
            raise TransitionError(
                f"batch {batch['code']} spoiled after "
                f"{_batch_expires_on(batch).isoformat()} "
                f"({batch['storage_limit_days']} day storage limit); "
                "dispose of it instead"
            )
        if input_g > remaining:
            raise InsufficientError(
                f"batch {batch['code']} holds {_kg(remaining)} kg raw; "
                f"the run needs {_kg(input_g)} kg"
            )
        run_id = _insert(
            store,
            "pomace_runs",
            batch_id=batch["id"],
            product=product,
            unit=unit,
            processed_on=on.isoformat(),
            operator=require_text(args.operator, "operator"),
            method=optional_text(args.method),
            input_g=input_g,
            output_g=output_g,
            output_ml=output_ml,
            loss_g=loss_g,
            cost_cents=cost,
            notes=optional_text(args.notes),
            actor=args.actor,
            created_at=now_iso(),
        )
        status = _sync_batch_status(store, int(batch["id"]))
        _audit(
            store,
            args.actor,
            "process_add",
            "pomace_batches",
            int(batch["id"]),
            code=batch["code"],
            run_id=run_id,
            product=product,
            input_kg=_kg(input_g),
            batch_status=status,
        )
    return {
        "run": run_view(store, get_run(store, run_id), on),
        "batch": batch_view(store, get_batch(store, args.batch), on),
    }


def process_list(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    on = on_date(args)
    clauses: list[str] = []
    params: list[Any] = []
    if args.batch:
        clauses.append("r.batch_id = ?")
        params.append(int(get_batch(store, args.batch)["id"]))
    if args.product:
        clauses.append("r.product = ?")
        params.append(require_choice(args.product, "product", PRODUCTS))
    query = _RUN_SELECT + (" WHERE " + " AND ".join(clauses) if clauses else "")
    rows = store.all(query + " ORDER BY r.processed_on, r.id", tuple(params))
    return {
        "runs": [run_view(store, r, on) for r in rows],
        "count": len(rows),
        "as_of": on.isoformat(),
    }


def buyer_add(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    code = require_code(args.code)
    with store.write(args.actor):
        try:
            buyer_id = _insert(
                store,
                "pomace_buyers",
                code=code,
                name=require_text(args.name, "name"),
                contact=optional_text(args.contact),
                status="active",
                notes=optional_text(args.notes),
                actor=args.actor,
                created_at=now_iso(),
            )
        except sqlite3.IntegrityError as exc:
            raise conflict_or_validation(
                exc, f"byproduct buyer {code!r} already exists"
            ) from exc
        _audit(store, args.actor, "buyer_add", "pomace_buyers", buyer_id, code=code)
    return {"buyer": buyer_view(store, get_buyer(store, code))}


def buyer_list(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    rows = store.all("SELECT * FROM pomace_buyers ORDER BY code")
    return {"buyers": [buyer_view(store, r) for r in rows], "count": len(rows)}


def contract_add(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    code = require_code(args.code)
    product = require_choice(args.product, "product", PRODUCTS)
    unit = PRODUCT_UNITS[product]
    price = parse_money(args.price_per_unit, "price-per-unit")
    if price <= 0:
        raise ValidationError("price-per-unit must be positive")
    min_lot = _parse_units(args.min_lot, "min-lot", unit) if args.min_lot else 0
    starts = on_date(args)
    ends = parse_date(args.ends_on, "ends-on") if args.ends_on else None
    if ends is not None and ends < starts:
        raise ValidationError("ends-on is before the contract start")
    with store.write(args.actor):
        buyer = get_buyer(store, args.buyer)
        if buyer["status"] != "active":
            raise TransitionError(
                f"buyer {buyer['code']} is {buyer['status']}; no new contracts"
            )
        try:
            contract_id = _insert(
                store,
                "pomace_contracts",
                code=code,
                buyer_id=buyer["id"],
                product=product,
                unit=unit,
                price_cents_per_unit=price,
                min_lot_units=min_lot,
                starts_on=starts.isoformat(),
                ends_on=ends.isoformat() if ends else None,
                status="active",
                notes=optional_text(args.notes),
                actor=args.actor,
                created_at=now_iso(),
            )
        except sqlite3.IntegrityError as exc:
            raise conflict_or_validation(
                exc, f"byproduct contract {code!r} already exists"
            ) from exc
        _audit(
            store,
            args.actor,
            "contract_add",
            "pomace_contracts",
            contract_id,
            code=code,
            buyer=buyer["code"],
            product=product,
        )
    return {"contract": contract_view(get_contract(store, code))}


def contract_list(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    clauses: list[str] = []
    params: list[Any] = []
    if args.buyer:
        clauses.append("c.buyer_id = ?")
        params.append(int(get_buyer(store, args.buyer)["id"]))
    if args.product:
        clauses.append("c.product = ?")
        params.append(require_choice(args.product, "product", PRODUCTS))
    query = (
        "SELECT c.*, bu.code AS buyer_code FROM pomace_contracts c"  # noqa: S608
        " JOIN pomace_buyers bu ON bu.id = c.buyer_id"
        + (" WHERE " + " AND ".join(clauses) if clauses else "")
        + " ORDER BY c.code"
    )
    rows = store.all(query, tuple(params))
    return {"contracts": [contract_view(r) for r in rows], "count": len(rows)}


def _contract_price(
    store: Store,
    args: argparse.Namespace,
    buyer: sqlite3.Row,
    product: str,
    unit: str,
    quantity: int,
    on: date,
) -> tuple[int, int | None]:
    """Resolve sale price: contract terms win, else the named price."""
    if not args.contract:
        if not args.price_per_unit:
            raise ValidationError("a sale needs a contract or price-per-unit")
        price = parse_money(args.price_per_unit, "price-per-unit")
        if price <= 0:
            raise ValidationError("price-per-unit must be positive")
        return price, None
    if args.price_per_unit:
        raise ValidationError("price comes from the contract; drop price-per-unit")
    contract = get_contract(store, args.contract)
    if int(contract["buyer_id"]) != int(buyer["id"]):
        raise ValidationError(
            f"contract {contract['code']} belongs to "
            f"{contract['buyer_code']}, not {buyer['code']}"
        )
    if contract["product"] != product:
        raise ValidationError(
            f"contract {contract['code']} is for {contract['product']}, not {product}"
        )
    if contract["status"] != "active":
        raise TransitionError(f"contract {contract['code']} has ended")
    if on.isoformat() < str(contract["starts_on"]) or (
        contract["ends_on"] and on.isoformat() > str(contract["ends_on"])
    ):
        raise TransitionError(
            f"contract {contract['code']} does not cover {on.isoformat()}"
        )
    if quantity < int(contract["min_lot_units"]):
        raise ValidationError(
            f"contract {contract['code']} minimum lot is"
            f" {_units(int(contract['min_lot_units']), unit)} {unit};"
            f" the sale is {_units(quantity, unit)} {unit}"
        )
    return int(contract["price_cents_per_unit"]), int(contract["id"])


def sale_add(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    code = require_code(args.code)
    product = require_choice(args.product, "product", PRODUCTS)
    unit = PRODUCT_UNITS[product]
    quantity = _parse_units(args.quantity, "quantity", unit)
    if quantity <= 0:
        raise ValidationError("quantity must be positive")
    due_days = require_int(args.due_days, "due-days", minimum=0, maximum=365)
    on = on_date(args)
    with store.write(args.actor):
        buyer = get_buyer(store, args.buyer)
        if buyer["status"] != "active":
            raise TransitionError(f"buyer {buyer['code']} is {buyer['status']}")
        price, contract_id = _contract_price(
            store, args, buyer, product, unit, quantity, on
        )
        runs = store.all(
            _RUN_SELECT + " WHERE r.product = ? ORDER BY r.processed_on, r.id",
            (product,),
        )
        available: list[tuple[sqlite3.Row, int]] = []
        spoiled_units = 0
        for run in runs:  # FIFO: oldest processed stock first
            on_hand = _run_stock(store, run)["on_hand_units"]
            if on_hand <= 0:
                continue
            expires = _run_expires_on(run)
            if expires is not None and on > expires:
                spoiled_units += on_hand  # spoiled stock is never sold
                continue
            available.append((run, on_hand))
        total = sum(qty for _, qty in available)
        if quantity > total:
            detail = (
                f"; {_units(spoiled_units, unit)} {unit} is spoiled and cannot be sold"
                if spoiled_units
                else ""
            )
            raise InsufficientError(
                f"only {_units(total, unit)} {unit} of processed {product} on hand;"
                f" the sale needs {_units(quantity, unit)} {unit}{detail}"
            )
        amount = (quantity * price + 500) // 1000
        try:
            sale_id = _insert(
                store,
                "pomace_sales",
                code=code,
                buyer_id=buyer["id"],
                contract_id=contract_id,
                product=product,
                unit=unit,
                quantity_units=quantity,
                price_cents_per_unit=price,
                amount_cents=amount,
                sold_on=on.isoformat(),
                due_on=(on + timedelta(days=due_days)).isoformat(),
                notes=optional_text(args.notes),
                actor=args.actor,
                created_at=now_iso(),
            )
        except sqlite3.IntegrityError as exc:
            raise conflict_or_validation(
                exc, f"byproduct sale {code!r} already exists"
            ) from exc
        left = quantity
        touched: set[int] = set()
        for run, on_hand in available:
            if left <= 0:
                break
            take = min(on_hand, left)
            _insert(
                store,
                "pomace_sale_allocations",
                sale_id=sale_id,
                run_id=run["id"],
                quantity_units=take,
                actor=args.actor,
                created_at=now_iso(),
            )
            touched.add(int(run["batch_id"]))
            left -= take
        for batch_id in touched:
            _sync_batch_status(store, batch_id)
        _audit(
            store,
            args.actor,
            "sale_add",
            "pomace_sales",
            sale_id,
            code=code,
            buyer=buyer["code"],
            product=product,
            quantity=_units(quantity, unit),
            unit=unit,
            amount=format_money(amount),
        )
    return {"sale": sale_view(store, get_sale(store, code), on)}


def sale_list(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    on = on_date(args)
    clauses: list[str] = []
    params: list[Any] = []
    if args.buyer:
        clauses.append("sa.buyer_id = ?")
        params.append(int(get_buyer(store, args.buyer)["id"]))
    if args.product:
        clauses.append("sa.product = ?")
        params.append(require_choice(args.product, "product", PRODUCTS))
    query = _SALE_SELECT + (" WHERE " + " AND ".join(clauses) if clauses else "")
    rows = store.all(query + " ORDER BY sa.sold_on, sa.id", tuple(params))
    views = [sale_view(store, r, on) for r in rows]
    if args.unpaid:
        views = [v for v in views if v["payment_status"] != "paid"]
    return {"sales": views, "count": len(views), "as_of": on.isoformat()}


def sale_pay(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    amount = parse_money(args.amount, "amount")
    if amount <= 0:
        raise ValidationError("amount must be positive")
    on = on_date(args)
    with store.write(args.actor):
        sale = get_sale(store, args.sale)
        if on < date.fromisoformat(str(sale["sold_on"])):
            raise ValidationError(
                f"payment dated {on.isoformat()} is before the sale "
                f"on {sale['sold_on']}"
            )
        balance = int(sale["amount_cents"]) - _sale_paid_cents(store, int(sale["id"]))
        if balance <= 0:
            raise TransitionError(f"sale {sale['code']} is already paid in full")
        if amount > balance:
            raise ValidationError(
                f"payment {format_money(amount)} exceeds the "
                f"{format_money(balance)} balance on {sale['code']}"
            )
        payment_id = _insert(
            store,
            "pomace_payments",
            sale_id=sale["id"],
            amount_cents=amount,
            paid_on=on.isoformat(),
            method=optional_text(args.method),
            reference=optional_text(args.reference),
            notes=optional_text(args.notes),
            actor=args.actor,
            created_at=now_iso(),
        )
        _audit(
            store,
            args.actor,
            "sale_pay",
            "pomace_sales",
            int(sale["id"]),
            code=sale["code"],
            amount=format_money(amount),
            payment_id=payment_id,
        )
    return {"sale": sale_view(store, get_sale(store, args.sale), on)}


def disposal_add(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    if bool(args.batch) == bool(args.run):
        raise ValidationError("name exactly one of --batch (raw) or --run (processed)")
    reason = require_choice(args.reason, "reason", DISPOSAL_REASONS)
    method = require_choice(args.method, "method", DISPOSAL_METHODS)
    cost = parse_money(args.cost, "cost") if args.cost else 0
    if cost < 0:
        raise ValidationError("cost cannot be negative")
    on = on_date(args)
    with store.write(args.actor):
        batch_id: int | None = None
        run_id: int | None = None
        if args.batch:
            batch = get_batch(store, args.batch)
            quantity_units = _parse_kg(args.quantity, "quantity")
            quantity_g = quantity_units
            if on < date.fromisoformat(str(batch["received_on"])):
                raise ValidationError("disposal is before the batch was received")
            remaining = _remaining_raw_g(store, batch)
            if quantity_units <= 0:
                raise ValidationError("quantity must be positive")
            if quantity_units > remaining:
                raise InsufficientError(
                    f"batch {batch['code']} holds {_kg(remaining)} kg raw; "
                    f"cannot dispose of {_kg(quantity_units)} kg"
                )
            batch_id = int(batch["id"])
        else:
            run = get_run(store, int(args.run))
            batch = get_batch(store, str(run["batch_id"]))
            unit = str(run["unit"])
            quantity_units = _parse_units(args.quantity, "quantity", unit)
            if quantity_units <= 0:
                raise ValidationError("quantity must be positive")
            if on < date.fromisoformat(str(run["processed_on"])):
                raise ValidationError("disposal is before the run was processed")
            on_hand = _run_stock(store, run)["on_hand_units"]
            if quantity_units > on_hand:
                raise InsufficientError(
                    f"run {run['id']} holds {_units(on_hand, unit)} {unit} "
                    f"of {run['product']}; cannot dispose of "
                    f"{_units(quantity_units, unit)} {unit}"
                )
            quantity_g = (
                quantity_units
                if unit == "kg"
                else quantity_units * int(run["output_g"]) // int(run["output_ml"])
            )
            run_id = int(run["id"])
        disposal_id = _insert(
            store,
            "pomace_disposals",
            batch_id=batch_id,
            run_id=run_id,
            quantity_units=quantity_units,
            quantity_g=quantity_g,
            reason=reason,
            method=method,
            disposed_on=on.isoformat(),
            cost_cents=cost,
            compliance_note=optional_text(args.compliance_note),
            notes=optional_text(args.notes),
            actor=args.actor,
            created_at=now_iso(),
        )
        status = _sync_batch_status(store, int(batch["id"]))
        _audit(
            store,
            args.actor,
            "disposal_add",
            "pomace_batches",
            int(batch["id"]),
            code=batch["code"],
            disposal_id=disposal_id,
            reason=reason,
            method=method,
            quantity_kg=_kg(quantity_g),
            batch_status=status,
        )
    return {
        "disposal": disposal_view(_get_disposal(store, disposal_id)),
        "batch": batch_view(store, get_batch(store, str(batch["id"])), on),
    }


def disposal_list(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    clauses: list[str] = []
    params: list[Any] = []
    if args.batch:
        batch_id = int(get_batch(store, args.batch)["id"])
        clauses.append("(d.batch_id = ? OR rb.id = ?)")
        params += [batch_id, batch_id]
    if args.reason:
        clauses.append("d.reason = ?")
        params.append(require_choice(args.reason, "reason", DISPOSAL_REASONS))
    query = (
        "SELECT d.*, COALESCE(b.code, rb.code) AS batch_code, r.product AS product,"  # noqa: S608
        " r.unit AS unit FROM pomace_disposals d"
        " LEFT JOIN pomace_batches b ON b.id = d.batch_id"
        " LEFT JOIN pomace_runs r ON r.id = d.run_id"
        " LEFT JOIN pomace_batches rb ON rb.id = r.batch_id"
        + (" WHERE " + " AND ".join(clauses) if clauses else "")
        + " ORDER BY d.disposed_on, d.id"
    )
    rows = store.all(query, tuple(params))
    return {
        "disposals": [disposal_view(r) for r in rows],
        "count": len(rows),
        "total_kg": _kg(sum(int(r["quantity_g"]) for r in rows)),
        "total_cost": format_money(sum(int(r["cost_cents"]) for r in rows)),
    }


def report(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    on = on_date(args)
    streams = store.all("SELECT * FROM pomace_streams ORDER BY code")
    batches = store.all(_BATCH_SELECT + " ORDER BY b.received_on, b.id")
    batch_views = [batch_view(store, b, on) for b in batches]
    runs = store.all(_RUN_SELECT + " ORDER BY r.processed_on, r.id")
    products: list[dict[str, Any]] = []
    for product in PRODUCTS:
        product_runs = [r for r in runs if r["product"] == product]
        if not product_runs:
            continue
        unit = PRODUCT_UNITS[product]
        stock = [_run_stock(store, r) for r in product_runs]
        expired = sum(
            s["on_hand_units"]
            for r, s in zip(product_runs, stock, strict=True)
            if (exp := _run_expires_on(r)) is not None and on > exp
        )
        products.append(
            {
                "product": product,
                "unit": unit,
                "runs": len(product_runs),
                "produced": _units(sum(s["output_units"] for s in stock), unit),
                "sold": _units(sum(s["sold_units"] for s in stock), unit),
                "disposed": _units(sum(s["disposed_units"] for s in stock), unit),
                "on_hand": _units(sum(s["on_hand_units"] for s in stock), unit),
                "expired_on_hand": _units(expired, unit),
            }
        )
    yields: list[dict[str, Any]] = []
    for stream in streams:
        stream_runs = [r for r in runs if int(r["stream_id"]) == int(stream["id"])]
        stream_batches = [
            b for b in batches if int(b["stream_id"]) == int(stream["id"])
        ]
        input_g = sum(int(r["input_g"]) for r in stream_runs)
        output_g = sum(int(r["output_g"]) for r in stream_runs)
        expected_g = sum(
            int(b["crush_tonnes_x1000"])
            * int(stream["expected_yield_kg_per_tonne_x10"])
            // 10
            for b in stream_batches
        )
        received_g = sum(int(b["quantity_g"]) for b in stream_batches)
        avg_yield = percent(output_g, input_g)
        expected_pct = round(int(stream["expected_yield_kg_per_tonne_x10"]) / 100, 1)
        yields.append(
            {
                "stream": stream["code"],
                "kind": stream["kind"],
                "runs": len(stream_runs),
                "input_kg": _kg(input_g),
                "output_kg": _kg(output_g),
                "avg_yield_pct": avg_yield,
                "expected_yield_pct": expected_pct,
                "yield_variance_pp": round(avg_yield - expected_pct, 1),
                "received_kg": _kg(received_g),
                "expected_from_crush_kg": _kg(expected_g) if expected_g else None,
                "received_vs_expected_pct": percent(received_g, expected_g)
                if expected_g
                else None,
            }
        )
    sales = store.all(_SALE_SELECT + " ORDER BY sa.sold_on, sa.id")
    sale_views = [sale_view(store, s, on) for s in sales]
    invoiced = sum(int(s["amount_cents"]) for s in sales)
    paid = _int_scalar(
        store, "SELECT COALESCE(SUM(amount_cents), 0) FROM pomace_payments"
    )
    processing_cost = sum(int(r["cost_cents"]) for r in runs)
    disposals = store.all("SELECT * FROM pomace_disposals ORDER BY disposed_on, id")
    disposal_cost = sum(int(d["cost_cents"]) for d in disposals)
    by_reason: dict[str, dict[str, int]] = {}
    for disposal in disposals:
        entry = by_reason.setdefault(
            str(disposal["reason"]), {"count": 0, "kg": 0, "cost": 0}
        )
        entry["count"] += 1
        entry["kg"] += int(disposal["quantity_g"])
        entry["cost"] += int(disposal["cost_cents"])
    overdue = [v for v in sale_views if v["overdue"]]
    return {
        "as_of": on.isoformat(),
        "streams": [stream_view(store, s, on) for s in streams],
        "products": products,
        "spoilage_risk": [v for v in batch_views if v["spoilage_risk"]],
        "spoiled_batches": [v for v in batch_views if v["spoiled"]],
        "yield_by_stream": yields,
        "sales": len(sales),
        "revenue_invoiced": format_money(invoiced),
        "revenue_paid": format_money(paid),
        "outstanding": format_money(invoiced - paid),
        "overdue_sales": overdue,
        "overdue_count": len(overdue),
        "processing_cost": format_money(processing_cost),
        "disposal_cost": format_money(disposal_cost),
        "margin": format_money(invoiced - processing_cost - disposal_cost),
        "disposals": len(disposals),
        "disposal_kg": _kg(sum(int(d["quantity_g"]) for d in disposals)),
        "disposals_by_reason": {
            reason: {
                "count": e["count"],
                "kg": _kg(e["kg"]),
                "cost": format_money(e["cost"]),
            }
            for reason, e in sorted(by_reason.items())
        },
    }


def register(sub: argparse._SubParsersAction[Any]) -> None:
    pomace = sub.add_parser(
        "pomace", help="pomace and byproduct valorisation"
    ).add_subparsers(dest="pomace_command", required=True)

    def add(
        name: str, help_text: str, handler: Callable[..., dict[str, Any]]
    ) -> argparse.ArgumentParser:
        parser: argparse.ArgumentParser = pomace.add_parser(name, help=help_text)
        parser.set_defaults(handler=handler)
        return parser

    p = add("stream-add", "define a byproduct stream", stream_add)
    p.add_argument("code")
    p.add_argument("--name", required=True)
    p.add_argument("--kind", required=True, choices=STREAM_KINDS)
    p.add_argument("--expected-yield-kg-per-tonne")
    p.add_argument("--storage-limit-days", type=int, required=True)
    p.add_argument("--on")
    p.add_argument("--notes")
    p = add("stream-status", "retire or reactivate a stream", stream_status)
    p.add_argument("stream")
    p.add_argument("status", choices=STREAM_STATUSES)
    p.add_argument("--on")
    p = add("stream-list", "streams with raw stock and spoilage", stream_list)
    p.add_argument("--status", choices=STREAM_STATUSES)
    p.add_argument("--on")
    p = add("batch-receive", "receive a batch from a crush", batch_receive)
    p.add_argument("code")
    p.add_argument("--stream", required=True)
    p.add_argument("--source-ref", required=True)
    p.add_argument("--quantity-kg", required=True)
    p.add_argument("--crush-tonnes")
    p.add_argument("--moisture-pct")
    p.add_argument("--on")
    p.add_argument("--notes")
    p = add("batch-list", "batches with derived spoilage", batch_list)
    p.add_argument("--stream")
    p.add_argument("--status", choices=BATCH_STATUSES)
    p.add_argument("--spoiled", action="store_true")
    p.add_argument("--on")
    p = add("process-add", "record a processing run", process_add)
    p.add_argument("batch")
    p.add_argument("--product", required=True, choices=PRODUCTS)
    p.add_argument("--operator", required=True)
    p.add_argument("--method")
    p.add_argument("--input-kg", required=True)
    p.add_argument("--output-kg", required=True)
    p.add_argument("--output-l")
    p.add_argument("--loss-kg")
    p.add_argument("--cost")
    p.add_argument("--on")
    p.add_argument("--notes")
    p = add("process-list", "processing runs and stock", process_list)
    p.add_argument("--batch")
    p.add_argument("--product", choices=PRODUCTS)
    p.add_argument("--on")
    p = add("buyer-add", "register a byproduct buyer", buyer_add)
    p.add_argument("code")
    p.add_argument("--name", required=True)
    p.add_argument("--contact")
    p.add_argument("--notes")
    add("buyer-list", "buyers with invoiced and outstanding", buyer_list)
    p = add("contract-add", "buyer contract for a product", contract_add)
    p.add_argument("code")
    p.add_argument("--buyer", required=True)
    p.add_argument("--product", required=True, choices=PRODUCTS)
    p.add_argument("--price-per-unit", required=True)
    p.add_argument("--min-lot")
    p.add_argument("--ends-on")
    p.add_argument("--on", help="contract start date")
    p.add_argument("--notes")
    p = add("contract-list", "buyer contracts", contract_list)
    p.add_argument("--buyer")
    p.add_argument("--product", choices=PRODUCTS)
    p = add("sale-add", "sell processed stock FIFO", sale_add)
    p.add_argument("code")
    p.add_argument("--buyer", required=True)
    p.add_argument("--product", required=True, choices=PRODUCTS)
    p.add_argument("--quantity", required=True)
    p.add_argument("--contract")
    p.add_argument("--price-per-unit")
    p.add_argument("--due-days", type=int, default=30)
    p.add_argument("--on")
    p.add_argument("--notes")
    p = add("sale-list", "sales with payment state", sale_list)
    p.add_argument("--buyer")
    p.add_argument("--product", choices=PRODUCTS)
    p.add_argument("--unpaid", action="store_true")
    p.add_argument("--on")
    p = add("sale-pay", "record a payment against a sale", sale_pay)
    p.add_argument("sale")
    p.add_argument("--amount", required=True)
    p.add_argument("--method")
    p.add_argument("--reference")
    p.add_argument("--on")
    p.add_argument("--notes")
    p = add("disposal-add", "dispose of raw or processed material", disposal_add)
    p.add_argument("--batch")
    p.add_argument("--run", type=int)
    p.add_argument("--quantity", required=True)
    p.add_argument("--reason", required=True, choices=DISPOSAL_REASONS)
    p.add_argument("--method", required=True, choices=DISPOSAL_METHODS)
    p.add_argument("--cost")
    p.add_argument("--compliance-note")
    p.add_argument("--on")
    p.add_argument("--notes")
    p = add("disposal-list", "disposal records and totals", disposal_list)
    p.add_argument("--batch")
    p.add_argument("--reason", choices=DISPOSAL_REASONS)
    p = add("report", "stock, spoilage risk, yields, margin", report)
    p.add_argument("--on")
