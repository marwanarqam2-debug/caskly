"""Finished-goods case stock created by bottling runs.

Each stock line is one bottling run's output: cases on hand, cases
reserved by confirmed sales orders, and loose bottles that did not
fill a case, all traceable back to the run and its source lot.
Availability is on hand minus reserved; that is the number sales
may promise.
"""

from __future__ import annotations

import argparse
import sqlite3
from typing import Any

from caskly.cellar import get_lot
from caskly.common import litres
from caskly.errors import NotFoundError
from caskly.store import Store, row_dict


def get_stock(store: Store, ref: str) -> sqlite3.Row:
    """Resolve finished stock by code (the run code) or numeric id."""
    row = store.one(
        "SELECT s.*, l.code AS lot_code, l.vintage AS lot_vintage,"
        " l.style AS lot_style, r.code AS run_code,"
        " r.completed_on AS run_completed_on FROM finished_stock s"
        " JOIN wine_lots l ON l.id = s.lot_id"
        " JOIN bottling_runs r ON r.id = s.run_id"
        " WHERE s.code = ? COLLATE NOCASE OR s.id = ?",
        (ref, int(ref) if ref.isdigit() else -1),
    )
    if row is None:
        raise NotFoundError(f"no finished stock {ref!r}")
    return row


def stock_view(row: sqlite3.Row) -> dict[str, Any]:
    data = row_dict(row) or {}
    on_hand = int(data["cases_on_hand"])
    reserved = int(data["cases_reserved"])
    data["cases_available"] = on_hand - reserved
    data["bottles_on_hand"] = on_hand * int(data["bottles_per_case"]) + int(
        data["loose_bottles"]
    )
    data["wine_volume_l"] = litres(data["bottles_on_hand"] * int(data["bottle_ml"]))
    return data


def list_stock(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    sql = (
        "SELECT s.*, l.code AS lot_code, l.vintage AS lot_vintage,"
        " l.style AS lot_style, r.code AS run_code,"
        " r.completed_on AS run_completed_on FROM finished_stock s"
        " JOIN wine_lots l ON l.id = s.lot_id"
        " JOIN bottling_runs r ON r.id = s.run_id WHERE 1 = 1"
    )
    params: list[Any] = []
    if args.lot:
        sql += " AND s.lot_id = ?"
        params.append(get_lot(store, args.lot)["id"])
    if args.available_only:
        sql += " AND s.cases_on_hand > s.cases_reserved"
    rows = store.all(sql + " ORDER BY s.id DESC", tuple(params))
    views = [stock_view(row) for row in rows]
    return {
        "stock": views,
        "total_cases_on_hand": sum(int(view["cases_on_hand"]) for view in views),
        "total_cases_available": sum(int(view["cases_available"]) for view in views),
    }


def show_stock(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    return {"stock": stock_view(get_stock(store, args.code))}


def register(sub: argparse._SubParsersAction[Any]) -> None:
    stock = sub.add_parser("stock", help="finished-goods case stock").add_subparsers(
        dest="stock_command", required=True
    )
    p = stock.add_parser("list", help="list finished stock")
    p.add_argument("--lot")
    p.add_argument("--available-only", action="store_true")
    p.set_defaults(handler=list_stock)
    p = stock.add_parser("show", help="show one stock line (run code or id)")
    p.add_argument("code")
    p.set_defaults(handler=show_stock)
