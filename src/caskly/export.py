"""Export consignments: case reservation gated by shipping documents.

An export consignment is a shipment of finished cases to a customer
in an export market, sold on an Incoterm (EXW through DDP) with the
freight the estate bears recorded separately from the goods value,
so the landed cost per case -- goods plus freight over the cases
shipped -- is visible before the container is booked.

The lifecycle is draft -> packing -> ready -> dispatched ->
arrived, with cancellation possible any time before dispatch.
Adding the first line moves a draft to packing and reserves its
cases immediately (on hand minus reserved is what may be promised,
exactly as sales orders reserve), so export and domestic sales can
never promise the same case twice; removing the last line drops
the consignment back to draft, and cancelling releases every
reservation it holds. Dispatch takes the cases off hand and out of
reserved in one movement, mirroring a shipped sales order.

Documents gate the shipment. Every consignment starts with the
standard required checklist -- commercial invoice, packing list,
certificate of origin and bill of lading -- and markets that
demand more (a health certificate, a phytosanitary certificate, a
lab analysis) add kinds with ``require-doc``. A consignment cannot
be marked ready while a required document is still pending, and
dispatch re-checks the gate, so a document demanded after the
consignment was readied still stops the truck. Documents are
issued before dispatch only; after that the paperwork is history.
"""

from __future__ import annotations

import argparse
import sqlite3
from datetime import date
from typing import Any

from caskly.customers import get_customer
from caskly.errors import (
    ConflictError,
    InsufficientError,
    NotFoundError,
    TransitionError,
    ValidationError,
    conflict_or_validation,
)
from caskly.stock import get_stock
from caskly.store import Store, row_dict
from caskly.values import (
    format_money,
    now_iso,
    optional_text,
    parse_date,
    parse_money,
    require_choice,
    require_code,
    require_int,
    require_text,
)

INCOTERMS = ("exw", "fca", "fob", "cfr", "cif", "dap", "ddp")
# Terms where the seller bears the main carriage: a consignment on
# one of these with no freight recorded is probably understated.
FREIGHT_BEARING_INCOTERMS = ("cfr", "cif", "dap", "ddp")
STATUSES = (
    "draft",
    "packing",
    "ready",
    "dispatched",
    "arrived",
    "cancelled",
)
# Statuses whose cases are still in the cellar, promised but not gone.
IN_PREPARATION = ("draft", "packing", "ready")
SHIPPED = ("dispatched", "arrived")
DOCUMENT_KINDS = (
    "certificate_of_origin",
    "health_certificate",
    "lab_analysis",
    "bill_of_lading",
    "packing_list",
    "commercial_invoice",
    "phytosanitary",
)
STANDARD_DOCUMENTS = (
    "commercial_invoice",
    "packing_list",
    "certificate_of_origin",
    "bill_of_lading",
)


def get_consignment(store: Store, ref: str) -> sqlite3.Row:
    """Resolve a consignment by code (case-insensitive) or numeric id."""
    row = store.one(
        "SELECT e.*, c.code AS customer_code, c.name AS customer_name,"
        " c.kind AS customer_kind FROM export_consignments e"
        " JOIN customers c ON c.id = e.customer_id"
        " WHERE e.code = ? COLLATE NOCASE OR e.id = ?",
        (ref, int(ref) if ref.isdigit() else -1),
    )
    if row is None:
        raise NotFoundError(f"no export consignment {ref!r}")
    return row


def _lines(store: Store, consignment_id: int) -> list[sqlite3.Row]:
    return store.all(
        "SELECT l.*, s.code AS stock_code, s.bottles_per_case,"
        " s.bottle_ml, wl.code AS lot_code, wl.vintage AS lot_vintage"
        " FROM export_lines l"
        " JOIN finished_stock s ON s.id = l.stock_id"
        " JOIN wine_lots wl ON wl.id = s.lot_id"
        " WHERE l.consignment_id = ? ORDER BY l.id",
        (consignment_id,),
    )


def _documents(store: Store, consignment_id: int) -> list[sqlite3.Row]:
    return store.all(
        "SELECT * FROM export_documents WHERE consignment_id = ?"
        " ORDER BY required DESC, kind",
        (consignment_id,),
    )


def _missing_documents(store: Store, consignment_id: int) -> list[str]:
    """Required document kinds still pending, in checklist order."""
    return [
        str(row["kind"])
        for row in store.all(
            "SELECT kind FROM export_documents WHERE consignment_id = ?"
            " AND required = 1 AND status != 'issued' ORDER BY kind",
            (consignment_id,),
        )
    ]


def _line_view(row: sqlite3.Row) -> dict[str, Any]:
    view = row_dict(row) or {}
    cases = int(view["cases"])
    price_cents = int(view["price_per_case_cents"])
    value_cents = cases * price_cents
    view["price_per_case"] = format_money(price_cents)
    view["value_cents"] = value_cents
    view["value"] = format_money(value_cents)
    view["bottles"] = cases * int(view["bottles_per_case"])
    return view


def _document_view(row: sqlite3.Row) -> dict[str, Any]:
    view = row_dict(row) or {}
    view["required"] = bool(view["required"])
    return view


def _totals(lines: list[dict[str, Any]], freight_cents: int) -> dict[str, Any]:
    total_cases = sum(int(line["cases"]) for line in lines)
    goods_cents = sum(int(line["value_cents"]) for line in lines)
    total_cents = goods_cents + freight_cents
    # Landed cost per case, half-up to the cent; None with no cases
    # to spread the freight over.
    landed_cents = (
        (2 * total_cents + total_cases) // (2 * total_cases) if total_cases else None
    )
    return {
        "total_cases": total_cases,
        "total_bottles": sum(int(line["bottles"]) for line in lines),
        "goods_value_cents": goods_cents,
        "goods_value": format_money(goods_cents),
        "freight_cents": freight_cents,
        "freight": format_money(freight_cents),
        "total_value_cents": total_cents,
        "total_value": format_money(total_cents),
        "landed_per_case_cents": landed_cents,
        "landed_per_case": (
            format_money(landed_cents) if landed_cents is not None else None
        ),
    }


def consignment_view(store: Store, row: sqlite3.Row) -> dict[str, Any]:
    view = row_dict(row) or {}
    lines = [_line_view(line) for line in _lines(store, int(row["id"]))]
    documents = [_document_view(doc) for doc in _documents(store, int(row["id"]))]
    missing = _missing_documents(store, int(row["id"]))
    view["lines"] = lines
    view["documents"] = documents
    view["missing_documents"] = missing
    view["documents_required"] = sum(1 for doc in documents if doc["required"])
    view["documents_issued"] = sum(
        1 for doc in documents if doc["required"] and doc["status"] == "issued"
    )
    view.update(_totals(lines, int(row["freight_cents"])))
    warnings: list[str] = []
    status = str(row["status"])
    if status in ("draft", "packing") and not lines:
        warnings.append("no cases on the consignment yet")
    if missing and status in IN_PREPARATION:
        warnings.append(
            f"{len(missing)} required document(s) still pending: " + ", ".join(missing)
        )
    if (
        str(row["incoterm"]) in FREIGHT_BEARING_INCOTERMS
        and int(row["freight_cents"]) == 0
        and status != "cancelled"
    ):
        warnings.append(
            f"incoterm {row['incoterm']} normally includes freight"
            " but no freight is recorded"
        )
    for line in lines:
        if int(line["price_per_case_cents"]) == 0 and status != "cancelled":
            warnings.append(f"line {line['stock_code']} is priced at $0.00")
    view["warnings"] = warnings
    return view


def _summary(view: dict[str, Any]) -> dict[str, Any]:
    return {
        "code": view["code"],
        "customer_code": view["customer_code"],
        "customer_name": view["customer_name"],
        "market": view["market"],
        "incoterm": view["incoterm"],
        "status": view["status"],
        "total_cases": view["total_cases"],
        "goods_value_cents": view["goods_value_cents"],
        "goods_value": view["goods_value"],
        "freight_cents": view["freight_cents"],
        "landed_per_case": view["landed_per_case"],
        "missing_documents": view["missing_documents"],
        "dispatched_on": view["dispatched_on"],
        "arrived_on": view["arrived_on"],
        "warnings": view["warnings"],
    }


def add_consignment(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    code = require_code(args.code)
    customer = get_customer(store, args.customer)
    if customer["status"] != "active":
        raise TransitionError(
            f"customer {customer['code']} is suspended;"
            " export consignments cannot be opened for them"
        )
    market = require_text(args.market, "market", max_len=100)
    incoterm = require_choice(args.incoterm, "incoterm", INCOTERMS)
    freight_cents = 0
    if args.freight is not None:
        freight_cents = parse_money(args.freight, "freight")
        if freight_cents < 0:
            raise ValidationError("freight must not be negative")
    with store.write(args.actor):
        try:
            cur = store.conn.execute(
                "INSERT INTO export_consignments (code, customer_id,"
                " market, incoterm, freight_cents, notes, created_at)"
                " VALUES (?, ?, ?, ?, ?, ?, ?)",
                (
                    code,
                    customer["id"],
                    market,
                    incoterm,
                    freight_cents,
                    optional_text(args.notes),
                    now_iso(),
                ),
            )
        except sqlite3.IntegrityError as exc:
            raise conflict_or_validation(
                exc, f"export consignment {code!r} already exists"
            ) from exc
        consignment_id = int(cur.lastrowid or 0)
        for kind in STANDARD_DOCUMENTS:
            store.conn.execute(
                "INSERT INTO export_documents (consignment_id, kind,"
                " required, created_at) VALUES (?, ?, 1, ?)",
                (consignment_id, kind, now_iso()),
            )
        _audit(
            store,
            args.actor,
            "add",
            get_consignment(store, code),
            customer=customer["code"],
            market=market,
            incoterm=incoterm,
        )
    return {"consignment": consignment_view(store, get_consignment(store, code))}


def list_consignments(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    sql = (
        "SELECT e.*, c.code AS customer_code, c.name AS customer_name,"
        " c.kind AS customer_kind FROM export_consignments e"
        " JOIN customers c ON c.id = e.customer_id WHERE 1 = 1"
    )
    params: list[Any] = []
    if args.status:
        sql += " AND e.status = ?"
        params.append(require_choice(args.status, "status", STATUSES))
    if args.market:
        sql += " AND e.market = ? COLLATE NOCASE"
        params.append(require_text(args.market, "market", max_len=100))
    rows = store.all(sql + " ORDER BY e.id DESC", tuple(params))
    views = [_summary(consignment_view(store, row)) for row in rows]
    return {
        "consignments": views,
        "total_cases": sum(int(view["total_cases"]) for view in views),
        "goods_value_cents": sum(int(view["goods_value_cents"]) for view in views),
    }


def show_consignment(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    return {"consignment": consignment_view(store, get_consignment(store, args.code))}


def _require_status(row: sqlite3.Row, allowed: tuple[str, ...], what: str) -> None:
    if row["status"] not in allowed:
        raise TransitionError(f"consignment {row['code']} is {row['status']}; {what}")


def _audit(
    store: Store,
    actor: str,
    action: str,
    consignment: sqlite3.Row,
    **details: Any,
) -> None:
    store.audit(
        actor,
        f"export.{action}",
        "export_consignments",
        int(consignment["id"]),
        {"code": consignment["code"], **details},
    )


def add_line(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    consignment = get_consignment(store, args.code)
    _require_status(
        consignment,
        ("draft", "packing"),
        "lines change only while draft or packing",
    )
    stock = get_stock(store, args.stock)
    cases = require_int(args.cases, "cases", minimum=1)
    price_cents = parse_money(args.price_per_case, "price-per-case")
    if price_cents < 0:
        raise ValidationError("price-per-case must not be negative")
    with store.write(args.actor):
        fresh = get_consignment(store, args.code)
        _require_status(
            fresh,
            ("draft", "packing"),
            "lines change only while draft or packing",
        )
        clash = store.one(
            "SELECT id FROM export_lines WHERE consignment_id = ?" " AND stock_id = ?",
            (fresh["id"], stock["id"]),
        )
        if clash is not None:
            raise ConflictError(
                f"stock {stock['code']} is already a line on consignment"
                f" {fresh['code']}; remove it with unline first if the"
                " quantity or price should change"
            )
        # Re-read the stock inside the write transaction: availability
        # is on hand minus reserved, and the reservation lands in the
        # same transaction so the cases cannot be promised twice.
        current = store.one(
            "SELECT cases_on_hand, cases_reserved FROM finished_stock" " WHERE id = ?",
            (stock["id"],),
        )
        available = (
            int(current["cases_on_hand"]) - int(current["cases_reserved"])
            if current is not None
            else 0
        )
        if cases > available:
            raise InsufficientError(
                f"consignment {fresh['code']} wants {cases} cases of"
                f" {stock['code']} but only {available} are available"
                " (on hand minus reserved)"
            )
        store.conn.execute(
            "INSERT INTO export_lines (consignment_id, stock_id, cases,"
            " price_per_case_cents, created_at) VALUES (?, ?, ?, ?, ?)",
            (fresh["id"], stock["id"], cases, price_cents, now_iso()),
        )
        store.conn.execute(
            "UPDATE finished_stock SET cases_reserved = cases_reserved + ?"
            " WHERE id = ?",
            (cases, stock["id"]),
        )
        if fresh["status"] == "draft":
            store.conn.execute(
                "UPDATE export_consignments SET status = 'packing'" " WHERE id = ?",
                (fresh["id"],),
            )
        _audit(store, args.actor, "line", fresh, stock=stock["code"], cases=cases)
    return {"consignment": consignment_view(store, get_consignment(store, args.code))}


def remove_line(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    consignment = get_consignment(store, args.code)
    _require_status(
        consignment,
        ("draft", "packing"),
        "lines change only while draft or packing",
    )
    stock = get_stock(store, args.stock)
    with store.write(args.actor):
        fresh = get_consignment(store, args.code)
        _require_status(
            fresh,
            ("draft", "packing"),
            "lines change only while draft or packing",
        )
        line = store.one(
            "SELECT * FROM export_lines WHERE consignment_id = ?" " AND stock_id = ?",
            (fresh["id"], stock["id"]),
        )
        if line is None:
            raise NotFoundError(
                f"consignment {fresh['code']} has no line for stock" f" {stock['code']}"
            )
        store.conn.execute(
            "UPDATE finished_stock SET cases_reserved = cases_reserved - ?"
            " WHERE id = ?",
            (line["cases"], stock["id"]),
        )
        store.conn.execute("DELETE FROM export_lines WHERE id = ?", (line["id"],))
        remaining = int(
            store.scalar(
                "SELECT COUNT(*) FROM export_lines WHERE consignment_id = ?",
                (fresh["id"],),
            )
            or 0
        )
        if remaining == 0 and fresh["status"] == "packing":
            store.conn.execute(
                "UPDATE export_consignments SET status = 'draft' WHERE id = ?",
                (fresh["id"],),
            )
        _audit(
            store,
            args.actor,
            "unline",
            fresh,
            stock=stock["code"],
            cases=int(line["cases"]),
        )
    return {"consignment": consignment_view(store, get_consignment(store, args.code))}


def _get_document(store: Store, consignment: sqlite3.Row, kind: str) -> sqlite3.Row:
    row = store.one(
        "SELECT * FROM export_documents WHERE consignment_id = ? AND kind = ?",
        (consignment["id"], kind),
    )
    if row is None:
        raise NotFoundError(
            f"consignment {consignment['code']} has no {kind} document;"
            " add it to the checklist with require-doc first"
        )
    return row


def issue_document(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    consignment = get_consignment(store, args.code)
    _require_status(consignment, IN_PREPARATION, "documents are issued before dispatch")
    kind = require_choice(args.kind, "kind", DOCUMENT_KINDS)
    issued_on = parse_date(args.on, "on") if args.on else date.today()
    reference = optional_text(args.reference, max_len=200)
    with store.write(args.actor):
        fresh = get_consignment(store, args.code)
        _require_status(fresh, IN_PREPARATION, "documents are issued before dispatch")
        document = _get_document(store, fresh, kind)
        if document["status"] == "issued":
            raise ConflictError(
                f"{kind} for consignment {fresh['code']} was already"
                f" issued on {document['issued_on']}"
            )
        store.conn.execute(
            "UPDATE export_documents SET status = 'issued', reference = ?,"
            " issued_on = ?, notes = ? WHERE id = ?",
            (
                reference or document["reference"],
                issued_on.isoformat(),
                optional_text(args.notes) or document["notes"],
                document["id"],
            ),
        )
        _audit(store, args.actor, "document", fresh, kind=kind, reference=reference)
    return {"consignment": consignment_view(store, get_consignment(store, args.code))}


def require_document(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    consignment = get_consignment(store, args.code)
    _require_status(
        consignment,
        IN_PREPARATION,
        "documents can only be required before dispatch",
    )
    kind = require_choice(args.kind, "kind", DOCUMENT_KINDS)
    with store.write(args.actor):
        fresh = get_consignment(store, args.code)
        _require_status(
            fresh,
            IN_PREPARATION,
            "documents can only be required before dispatch",
        )
        existing = store.one(
            "SELECT * FROM export_documents WHERE consignment_id = ?" " AND kind = ?",
            (fresh["id"], kind),
        )
        if existing is not None:
            raise ConflictError(
                f"{kind} is already on the checklist for consignment"
                f" {fresh['code']} ({existing['status']})"
            )
        store.conn.execute(
            "INSERT INTO export_documents (consignment_id, kind, required,"
            " notes, created_at) VALUES (?, ?, 1, ?, ?)",
            (fresh["id"], kind, optional_text(args.notes), now_iso()),
        )
        _audit(store, args.actor, "require_doc", fresh, kind=kind)
    return {"consignment": consignment_view(store, get_consignment(store, args.code))}


def _check_document_gate(store: Store, consignment: sqlite3.Row) -> None:
    missing = _missing_documents(store, int(consignment["id"]))
    if missing:
        raise ConflictError(
            f"consignment {consignment['code']} is missing required"
            f" document(s): {', '.join(missing)}"
        )


def mark_ready(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    consignment = get_consignment(store, args.code)
    _require_status(
        consignment, ("packing",), "only a packing consignment can be ready"
    )
    with store.write(args.actor):
        fresh = get_consignment(store, args.code)
        _require_status(fresh, ("packing",), "only a packing consignment can be ready")
        if not _lines(store, int(fresh["id"])):
            raise ConflictError(
                f"consignment {fresh['code']} has no lines;"
                " add cases before marking it ready"
            )
        _check_document_gate(store, fresh)
        store.conn.execute(
            "UPDATE export_consignments SET status = 'ready' WHERE id = ?",
            (fresh["id"],),
        )
        _audit(store, args.actor, "ready", fresh)
    return {"consignment": consignment_view(store, get_consignment(store, args.code))}


def dispatch(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    consignment = get_consignment(store, args.code)
    _require_status(
        consignment, ("ready",), "only a ready consignment can be dispatched"
    )
    dispatched_on = parse_date(args.on, "on") if args.on else date.today()
    with store.write(args.actor):
        fresh = get_consignment(store, args.code)
        _require_status(fresh, ("ready",), "only a ready consignment can be dispatched")
        # Re-check the gate: a document required after the
        # consignment was readied still stops the shipment.
        _check_document_gate(store, fresh)
        lines = _lines(store, int(fresh["id"]))
        for line in lines:
            store.conn.execute(
                "UPDATE finished_stock SET cases_on_hand ="
                " cases_on_hand - ?, cases_reserved = cases_reserved - ?"
                " WHERE id = ?",
                (line["cases"], line["cases"], line["stock_id"]),
            )
        store.conn.execute(
            "UPDATE export_consignments SET status = 'dispatched',"
            " dispatched_on = ? WHERE id = ?",
            (dispatched_on.isoformat(), fresh["id"]),
        )
        _audit(
            store,
            args.actor,
            "dispatch",
            fresh,
            cases=sum(int(line["cases"]) for line in lines),
            dispatched_on=dispatched_on.isoformat(),
        )
    return {"consignment": consignment_view(store, get_consignment(store, args.code))}


def arrive(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    consignment = get_consignment(store, args.code)
    _require_status(
        consignment,
        ("dispatched",),
        "only a dispatched consignment can arrive",
    )
    arrived_on = parse_date(args.on, "on") if args.on else date.today()
    dispatched_on = parse_date(str(consignment["dispatched_on"]))
    if arrived_on < dispatched_on:
        raise ValidationError(
            f"arrival {arrived_on.isoformat()} is before dispatch"
            f" {dispatched_on.isoformat()}"
        )
    with store.write(args.actor):
        fresh = get_consignment(store, args.code)
        _require_status(
            fresh,
            ("dispatched",),
            "only a dispatched consignment can arrive",
        )
        store.conn.execute(
            "UPDATE export_consignments SET status = 'arrived',"
            " arrived_on = ? WHERE id = ?",
            (arrived_on.isoformat(), fresh["id"]),
        )
        _audit(store, args.actor, "arrive", fresh, arrived_on=arrived_on.isoformat())
    return {"consignment": consignment_view(store, get_consignment(store, args.code))}


def cancel(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    consignment = get_consignment(store, args.code)
    _require_status(
        consignment,
        IN_PREPARATION,
        "only draft, packing or ready consignments can be cancelled",
    )
    reason = require_text(args.reason, "reason", max_len=500)
    with store.write(args.actor):
        fresh = get_consignment(store, args.code)
        _require_status(
            fresh,
            IN_PREPARATION,
            "only draft, packing or ready consignments can be cancelled",
        )
        released = 0
        for line in _lines(store, int(fresh["id"])):
            store.conn.execute(
                "UPDATE finished_stock SET cases_reserved ="
                " cases_reserved - ? WHERE id = ?",
                (line["cases"], line["stock_id"]),
            )
            released += int(line["cases"])
        store.conn.execute(
            "UPDATE export_consignments SET status = 'cancelled',"
            " cancel_reason = ? WHERE id = ?",
            (reason, fresh["id"]),
        )
        _audit(store, args.actor, "cancel", fresh, reason=reason, released=released)
    return {"consignment": consignment_view(store, get_consignment(store, args.code))}


def report(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    sql = (
        "SELECT e.*, c.code AS customer_code, c.name AS customer_name,"
        " c.kind AS customer_kind FROM export_consignments e"
        " JOIN customers c ON c.id = e.customer_id WHERE 1 = 1"
    )
    params: list[Any] = []
    market_filter = None
    if args.market:
        market_filter = require_text(args.market, "market", max_len=100)
        sql += " AND e.market = ? COLLATE NOCASE"
        params.append(market_filter)
    rows = store.all(sql + " ORDER BY e.market, e.id", tuple(params))
    views = [consignment_view(store, row) for row in rows]

    by_status = {
        status: sum(1 for view in views if view["status"] == status)
        for status in STATUSES
    }
    markets: dict[str, dict[str, Any]] = {}
    for view in views:
        entry = markets.setdefault(
            str(view["market"]),
            {
                "market": view["market"],
                "consignments": 0,
                "in_preparation_cases": 0,
                "in_preparation_value_cents": 0,
                "dispatched_cases": 0,
                "dispatched_value_cents": 0,
                "cancelled": 0,
            },
        )
        entry["consignments"] += 1
        if view["status"] in IN_PREPARATION:
            entry["in_preparation_cases"] += int(view["total_cases"])
            entry["in_preparation_value_cents"] += int(view["goods_value_cents"])
        elif view["status"] in SHIPPED:
            entry["dispatched_cases"] += int(view["total_cases"])
            entry["dispatched_value_cents"] += int(view["goods_value_cents"])
        else:
            entry["cancelled"] += 1
    by_market = []
    for market in sorted(markets, key=str.casefold):
        entry = markets[market]
        entry["total_cases"] = entry["in_preparation_cases"] + entry["dispatched_cases"]
        entry["total_value_cents"] = (
            entry["in_preparation_value_cents"] + entry["dispatched_value_cents"]
        )
        entry["total_value"] = format_money(int(entry["total_value_cents"]))
        by_market.append(entry)

    def total(group: list[dict[str, Any]], key: str) -> int:
        return sum(int(view[key]) for view in group)

    live = [view for view in views if view["status"] != "cancelled"]
    in_preparation = [view for view in views if view["status"] in IN_PREPARATION]
    shipped = [view for view in views if view["status"] in SHIPPED]
    missing = [
        {
            "code": view["code"],
            "market": view["market"],
            "status": view["status"],
            "missing_documents": view["missing_documents"],
        }
        for view in in_preparation
        if view["missing_documents"]
    ]
    return {
        "market": market_filter,
        "consignments": len(views),
        "by_status": by_status,
        "by_market": by_market,
        "missing_document_consignments": missing,
        "freight_warnings": [
            view["code"]
            for view in live
            if any("freight" in warning for warning in view["warnings"])
        ],
        "totals": {
            "total_cases": total(live, "total_cases"),
            "goods_value_cents": total(live, "goods_value_cents"),
            "goods_value": format_money(total(live, "goods_value_cents")),
            "freight_cents": total(live, "freight_cents"),
            "in_preparation_cases": total(in_preparation, "total_cases"),
            "in_preparation_value_cents": total(in_preparation, "goods_value_cents"),
            "dispatched_cases": total(shipped, "total_cases"),
            "dispatched_value_cents": total(shipped, "goods_value_cents"),
            "reserved_cases": total(in_preparation, "total_cases"),
        },
    }


def register(sub: argparse._SubParsersAction[Any]) -> None:
    export = sub.add_parser(
        "consignment", help="export consignments and shipping documents"
    ).add_subparsers(dest="export_command", required=True)
    p = export.add_parser("add", help="open an export consignment")
    p.add_argument("code")
    p.add_argument("--customer", required=True)
    p.add_argument("--market", required=True, help="destination country/market")
    p.add_argument("--incoterm", choices=INCOTERMS, default="fob")
    p.add_argument("--freight", help="freight borne by the estate, e.g. 1200.00")
    p.add_argument("--notes")
    p.set_defaults(handler=add_consignment)
    p = export.add_parser("list", help="list export consignments")
    p.add_argument("--status", choices=STATUSES)
    p.add_argument("--market")
    p.set_defaults(handler=list_consignments)
    p = export.add_parser("show", help="show a consignment, lines and documents")
    p.add_argument("code")
    p.set_defaults(handler=show_consignment)
    p = export.add_parser("line", help="add a case line and reserve the cases")
    p.add_argument("code")
    p.add_argument("--stock", required=True, help="finished stock code (run code)")
    p.add_argument("--cases", type=int, required=True)
    p.add_argument("--price-per-case", required=True)
    p.set_defaults(handler=add_line)
    p = export.add_parser("unline", help="remove a line, releasing its cases")
    p.add_argument("code")
    p.add_argument("--stock", required=True)
    p.set_defaults(handler=remove_line)
    p = export.add_parser("document", help="mark a checklist document issued")
    p.add_argument("code")
    p.add_argument("--kind", required=True, choices=DOCUMENT_KINDS)
    p.add_argument("--reference", help="document number/reference")
    p.add_argument("--on", help="issued date (default today)")
    p.add_argument("--notes")
    p.set_defaults(handler=issue_document)
    p = export.add_parser(
        "require-doc", help="add an extra required document to the checklist"
    )
    p.add_argument("code")
    p.add_argument("--kind", required=True, choices=DOCUMENT_KINDS)
    p.add_argument("--notes")
    p.set_defaults(handler=require_document)
    p = export.add_parser(
        "ready", help="mark ready (needs lines and all required documents)"
    )
    p.add_argument("code")
    p.set_defaults(handler=mark_ready)
    p = export.add_parser("dispatch", help="dispatch a ready consignment")
    p.add_argument("code")
    p.add_argument("--on", help="dispatch date (default today)")
    p.set_defaults(handler=dispatch)
    p = export.add_parser("arrive", help="mark a dispatched consignment arrived")
    p.add_argument("code")
    p.add_argument("--on", help="arrival date (default today)")
    p.set_defaults(handler=arrive)
    p = export.add_parser("cancel", help="cancel, releasing every reservation")
    p.add_argument("code")
    p.add_argument("--reason", required=True)
    p.set_defaults(handler=cancel)
    p = export.add_parser("report", help="consignments and value by market/status")
    p.add_argument("--market")
    p.set_defaults(handler=report)
