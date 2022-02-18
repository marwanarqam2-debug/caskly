"""Ageing operations: racking, topping, lees and oak work.

Every physical movement of ageing wine is recorded as a cellar
operation with the volume before and after, so losses are accounted
rather than silently absorbed:

* **Racking** moves a lot to a new vessel, leaving lees (and a
  declared loss) behind; the destination must accept the reduced
  volume and the source vessel is freed.
* **Topping** moves wine from a source lot into a barrel lot to
  replace evaporation ullage; total volume across both lots is
  conserved, styles must match, and a vintage mismatch is reported
  as a warning because topping wine is normally the same wine.
* **Lees stirring, oak and sampling** are recorded against the lot;
  sampling removes its volume, the others do not.

The ageing report lists barrel-aged lots with their ullage and how
long since they were last topped or racked, flagging lots overdue
against a topping interval -- the routine check that keeps barrels
from oxidising.
"""

from __future__ import annotations

import argparse
import sqlite3
from datetime import date, timedelta
from typing import Any

from caskly.cellar import get_lot, get_vessel
from caskly.errors import (
    InsufficientError,
    NotFoundError,
    TransitionError,
    ValidationError,
)
from caskly.store import Store, row_dict
from caskly.values import (
    format_scaled,
    now_iso,
    optional_text,
    parse_date,
    parse_scaled,
    percent,
    require_choice,
)

OPERATION_KINDS = ("rack", "topping", "lees_stir", "oak", "sample")
LIVE_STATUSES = ("fermenting", "ageing", "ready")
DEFAULT_TOPPING_INTERVAL_DAYS = 30


def _litres(ml: int) -> str:
    return format_scaled(ml, 1000)


def _parse_litres(value: str, field: str) -> int:
    return parse_scaled(value, field, 1000, minimum=0)


def _op_view(row: sqlite3.Row) -> dict[str, Any]:
    data = row_dict(row) or {}
    for field in ("volume_before_ml", "volume_after_ml", "loss_ml"):
        value = data.pop(field, None)
        data[field.removesuffix("_ml") + "_l"] = (
            None if value is None else _litres(int(value))
        )
    return data


def _record(
    store: Store,
    lot_id: int,
    kind: str,
    on: date | None,
    *,
    from_vessel_id: int | None = None,
    to_vessel_id: int | None = None,
    source_lot_id: int | None = None,
    before_ml: int,
    after_ml: int,
    product: str = "",
    notes: str | None = None,
) -> int:
    cur = store.conn.execute(
        "INSERT INTO cellar_operations (lot_id, kind, on_date,"
        " from_vessel_id, to_vessel_id, source_lot_id, volume_before_ml,"
        " volume_after_ml, loss_ml, product, notes, created_at)"
        " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (
            lot_id,
            kind,
            None if on is None else on.isoformat(),
            from_vessel_id,
            to_vessel_id,
            source_lot_id,
            before_ml,
            after_ml,
            before_ml - after_ml if kind != "topping" else 0,
            product,
            optional_text(notes),
            now_iso(),
        ),
    )
    return int(cur.lastrowid or 0)


def _require_live(lot: sqlite3.Row, action: str) -> None:
    if lot["status"] not in LIVE_STATUSES:
        raise TransitionError(
            f"lot {lot['code']} is {lot['status']}; {action} needs a "
            "fermenting, ageing or ready lot"
        )


def _op_date(args: argparse.Namespace, lot: sqlite3.Row) -> date | None:
    if not args.on:
        return None
    on = parse_date(args.on, "on")
    if lot["started_on"] and on < date.fromisoformat(str(lot["started_on"])):
        raise ValidationError(
            f"operation date {on} is before lot {lot['code']} started"
        )
    return on


def _sync_vessel(store: Store, vessel_id: int | None) -> None:
    if vessel_id is None:
        return
    row = store.one("SELECT status FROM vessels WHERE id = ?", (vessel_id,))
    if row is None or row["status"] not in ("empty", "in_use"):
        return
    occupant = store.one(
        "SELECT id FROM wine_lots WHERE vessel_id = ? AND volume_ml > 0"
        " AND status NOT IN ('bottled', 'archived') LIMIT 1",
        (vessel_id,),
    )
    target = "in_use" if occupant is not None else "empty"
    if target != row["status"]:
        store.conn.execute(
            "UPDATE vessels SET status = ? WHERE id = ?", (target, vessel_id)
        )


# --------------------------------------------------------------------- rack


def rack_lot(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    lot = get_lot(store, args.lot)
    _require_live(lot, "racking")
    destination = get_vessel(store, args.to_vessel)
    if lot["vessel_id"] is not None and int(lot["vessel_id"]) == int(destination["id"]):
        raise ValidationError(f"lot {lot['code']} is already in {destination['code']}")
    loss_ml = _parse_litres(args.loss_l, "loss-l") if args.loss_l else 0
    before_ml = int(lot["volume_ml"])
    after_ml = before_ml - loss_ml
    if after_ml <= 0:
        raise InsufficientError(
            f"loss of {_litres(loss_ml)} L leaves nothing of lot "
            f"{lot['code']} ({_litres(before_ml)} L)"
        )
    on = _op_date(args, lot)
    old_vessel_id = None if lot["vessel_id"] is None else int(lot["vessel_id"])
    with store.write(args.actor):
        if destination["status"] in ("cleaning", "maintenance", "retired"):
            raise TransitionError(
                f"vessel {destination['code']} is {destination['status']}; "
                "it cannot receive wine"
            )
        occupant = store.one(
            "SELECT code FROM wine_lots WHERE vessel_id = ?"
            " AND volume_ml > 0 AND status NOT IN ('bottled', 'archived')"
            " AND id != ? LIMIT 1",
            (destination["id"], lot["id"]),
        )
        if occupant is not None:
            raise TransitionError(
                f"vessel {destination['code']} already holds lot " f"{occupant['code']}"
            )
        if after_ml > int(destination["capacity_ml"]):
            raise InsufficientError(
                f"{_litres(after_ml)} L does not fit vessel "
                f"{destination['code']} "
                f"(capacity {_litres(int(destination['capacity_ml']))} L)"
            )
        store.conn.execute(
            "UPDATE wine_lots SET volume_ml = ?, vessel_id = ? WHERE id = ?",
            (after_ml, destination["id"], lot["id"]),
        )
        op_id = _record(
            store,
            int(lot["id"]),
            "rack",
            on,
            from_vessel_id=old_vessel_id,
            to_vessel_id=int(destination["id"]),
            before_ml=before_ml,
            after_ml=after_ml,
            notes=args.notes,
        )
        _sync_vessel(store, old_vessel_id)
        _sync_vessel(store, int(destination["id"]))
        store.audit(
            args.actor,
            "ageing.rack",
            "wine_lot",
            int(lot["id"]),
            {
                "code": lot["code"],
                "to_vessel": destination["code"],
                "loss_l": _litres(loss_ml),
            },
        )
    return {
        "operation_id": op_id,
        "lot": _lot_summary(store, args.lot),
        "loss_l": _litres(loss_ml),
        "loss_pct": percent(loss_ml, before_ml),
    }


def _lot_summary(store: Store, ref: str) -> dict[str, Any]:
    lot = get_lot(store, ref)
    return {
        "code": lot["code"],
        "status": lot["status"],
        "volume_l": _litres(int(lot["volume_ml"])),
        "vessel_code": lot["vessel_code"],
    }


# ------------------------------------------------------------------ topping


def top_up(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    lot = get_lot(store, args.lot)
    source = get_lot(store, args.source_lot)
    _require_live(lot, "topping")
    _require_live(source, "topping source")
    if int(lot["id"]) == int(source["id"]):
        raise ValidationError("a lot cannot top itself up")
    if lot["style"] != source["style"]:
        raise ValidationError(
            f"style mismatch: lot {lot['code']} is {lot['style']} but "
            f"topping lot {source['code']} is {source['style']}"
        )
    volume_ml = _parse_litres(args.volume_l, "volume-l")
    if volume_ml <= 0:
        raise ValidationError("volume-l must be positive")
    if volume_ml > int(source["volume_ml"]):
        raise InsufficientError(
            f"topping lot {source['code']} holds "
            f"{_litres(int(source['volume_ml']))} L; cannot take "
            f"{_litres(volume_ml)} L"
        )
    on = _op_date(args, lot)
    warnings: list[str] = []
    if lot["vintage"] != source["vintage"]:
        warnings.append(
            f"topping wine is vintage {source['vintage']}, lot is "
            f"{lot['vintage']}; check labelling rules"
        )
    if (
        lot["variety_id"] is not None
        and source["variety_id"] is not None
        and int(lot["variety_id"]) != int(source["variety_id"])
    ):
        warnings.append(
            f"topping wine variety {source['variety_name']} differs from "
            f"lot variety {lot['variety_name']}"
        )
    before_ml = int(lot["volume_ml"])
    after_ml = before_ml + volume_ml
    with store.write(args.actor):
        if lot["vessel_id"] is not None and after_ml > int(lot["vessel_capacity_ml"]):
            raise InsufficientError(
                f"topping to {_litres(after_ml)} L overflows vessel "
                f"{lot['vessel_code']} "
                f"(capacity {_litres(int(lot['vessel_capacity_ml']))} L)"
            )
        store.conn.execute(
            "UPDATE wine_lots SET volume_ml = volume_ml - ? WHERE id = ?",
            (volume_ml, source["id"]),
        )
        store.conn.execute(
            "UPDATE wine_lots SET volume_ml = ? WHERE id = ?",
            (after_ml, lot["id"]),
        )
        op_id = _record(
            store,
            int(lot["id"]),
            "topping",
            on,
            source_lot_id=int(source["id"]),
            before_ml=before_ml,
            after_ml=after_ml,
            notes=args.notes,
        )
        _sync_vessel(
            store, None if source["vessel_id"] is None else int(source["vessel_id"])
        )
        _sync_vessel(store, None if lot["vessel_id"] is None else int(lot["vessel_id"]))
        store.audit(
            args.actor,
            "ageing.topping",
            "wine_lot",
            int(lot["id"]),
            {
                "code": lot["code"],
                "source": source["code"],
                "volume_l": _litres(volume_ml),
            },
        )
    return {
        "operation_id": op_id,
        "lot": _lot_summary(store, args.lot),
        "source_lot": _lot_summary(store, args.source_lot),
        "warnings": warnings,
    }


# ------------------------------------------------------- recorded operations


def record_operation(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    """Lees stirring, oak work and sampling against a live lot."""
    lot = get_lot(store, args.lot)
    _require_live(lot, args.kind)
    kind = require_choice(args.kind, "kind", ("lees_stir", "oak", "sample"))
    on = _op_date(args, lot)
    before_ml = int(lot["volume_ml"])
    after_ml = before_ml
    product = optional_text(args.product)
    if kind == "oak" and not product:
        raise ValidationError("oak work needs --product (e.g. 'medium toast staves')")
    if kind == "sample":
        volume_ml = _parse_litres(args.volume_l, "volume-l") if args.volume_l else 750
        if volume_ml <= 0 or volume_ml >= before_ml:
            raise InsufficientError(
                f"sample of {_litres(volume_ml)} L from lot {lot['code']} "
                f"({_litres(before_ml)} L) is not possible"
            )
        after_ml = before_ml - volume_ml
    with store.write(args.actor):
        if after_ml != before_ml:
            store.conn.execute(
                "UPDATE wine_lots SET volume_ml = ? WHERE id = ?",
                (after_ml, lot["id"]),
            )
        op_id = _record(
            store,
            int(lot["id"]),
            kind,
            on,
            before_ml=before_ml,
            after_ml=after_ml,
            product=product,
            notes=args.notes,
        )
        store.audit(
            args.actor,
            f"ageing.{kind}",
            "wine_lot",
            int(lot["id"]),
            {"code": lot["code"], "product": product},
        )
    return {"operation_id": op_id, "lot": _lot_summary(store, args.lot)}


def list_operations(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    lot = get_lot(store, args.lot)
    sql = (
        "SELECT o.*, fv.code AS from_vessel_code,"
        " tv.code AS to_vessel_code, sl.code AS source_lot_code"
        " FROM cellar_operations o"
        " LEFT JOIN vessels fv ON fv.id = o.from_vessel_id"
        " LEFT JOIN vessels tv ON tv.id = o.to_vessel_id"
        " LEFT JOIN wine_lots sl ON sl.id = o.source_lot_id"
        " WHERE o.lot_id = ?"
    )
    params: list[Any] = [lot["id"]]
    if args.kind:
        sql += " AND o.kind = ?"
        params.append(require_choice(args.kind, "kind", OPERATION_KINDS))
    rows = store.all(sql + " ORDER BY o.id", tuple(params))
    total_loss = sum(int(row["loss_ml"]) for row in rows)
    return {
        "lot_code": lot["code"],
        "operations": [_op_view(row) for row in rows],
        "total_loss_l": _litres(total_loss),
    }


# -------------------------------------------------------------------- report


def ageing_report(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    as_of = parse_date(args.as_of, "as-of") if args.as_of else date.today()
    interval = args.topping_interval_days
    if interval < 1:
        raise ValidationError("topping-interval-days must be at least 1")
    rows = store.all(
        "SELECT l.*, v.code AS vessel_code, v.kind AS vessel_kind,"
        " v.capacity_ml AS vessel_capacity_ml, v.toast AS vessel_toast,"
        " v.fill_number AS vessel_fill_number"
        " FROM wine_lots l JOIN vessels v ON v.id = l.vessel_id"
        " WHERE l.status IN ('fermenting', 'ageing', 'ready')"
        " AND l.volume_ml > 0 ORDER BY v.code"
    )
    entries: list[dict[str, Any]] = []
    overdue = 0
    for row in rows:
        last = store.one(
            "SELECT MAX(on_date) AS last_on FROM cellar_operations"
            " WHERE lot_id = ? AND kind IN ('topping', 'rack')"
            " AND on_date IS NOT NULL",
            (row["id"],),
        )
        last_on = None if last is None else last["last_on"]
        reference = last_on or row["started_on"]
        days_since: int | None = None
        due_on: str | None = None
        is_overdue = False
        if reference:
            ref_day = date.fromisoformat(str(reference))
            days_since = (as_of - ref_day).days
            due = ref_day + timedelta(days=interval)
            due_on = due.isoformat()
            is_overdue = row["vessel_kind"] in ("barrel", "cask") and as_of > due
        if is_overdue:
            overdue += 1
        capacity = int(row["vessel_capacity_ml"])
        volume = int(row["volume_ml"])
        entries.append(
            {
                "lot_code": row["code"],
                "lot_status": row["status"],
                "vintage": row["vintage"],
                "vessel_code": row["vessel_code"],
                "vessel_kind": row["vessel_kind"],
                "toast": row["vessel_toast"],
                "fill_number": row["vessel_fill_number"],
                "volume_l": _litres(volume),
                "ullage_l": _litres(max(capacity - volume, 0)),
                "ullage_pct": percent(max(capacity - volume, 0), capacity),
                "last_topped_or_racked": last_on,
                "days_since": days_since,
                "topping_due_on": due_on,
                "overdue": is_overdue,
            }
        )
    if args.overdue_only:
        entries = [entry for entry in entries if entry["overdue"]]
    return {
        "as_of": as_of.isoformat(),
        "topping_interval_days": interval,
        "overdue_count": overdue,
        "lots": entries,
    }


def require_operation(store: Store, operation_id: int) -> sqlite3.Row:
    row = store.one("SELECT * FROM cellar_operations WHERE id = ?", (operation_id,))
    if row is None:
        raise NotFoundError(f"no cellar operation {operation_id}")
    return row


# ----------------------------------------------------------------------- CLI


def register(sub: argparse._SubParsersAction[Any]) -> None:
    ageing = sub.add_parser("ageing", help="ageing operations").add_subparsers(
        dest="ageing_command", required=True
    )
    p = ageing.add_parser("rack", help="rack a lot to another vessel")
    p.add_argument("--lot", required=True)
    p.add_argument("--to-vessel", required=True)
    p.add_argument("--loss-l", help="lees/loss left behind, litres")
    p.add_argument("--on")
    p.add_argument("--notes")
    p.set_defaults(handler=rack_lot)
    p = ageing.add_parser("top", help="top a lot up from a source lot")
    p.add_argument("--lot", required=True)
    p.add_argument("--source-lot", required=True)
    p.add_argument("--volume-l", required=True)
    p.add_argument("--on")
    p.add_argument("--notes")
    p.set_defaults(handler=top_up)
    p = ageing.add_parser("record", help="record lees stirring, oak work or sampling")
    p.add_argument("--lot", required=True)
    p.add_argument("kind", choices=("lees_stir", "oak", "sample"))
    p.add_argument("--product", help="required for oak")
    p.add_argument("--volume-l", help="sample volume, default 0.75 L")
    p.add_argument("--on")
    p.add_argument("--notes")
    p.set_defaults(handler=record_operation)
    p = ageing.add_parser("operations", help="operation history for a lot")
    p.add_argument("--lot", required=True)
    p.add_argument("--kind", choices=OPERATION_KINDS)
    p.set_defaults(handler=list_operations)
    p = ageing.add_parser("report", help="barrel ullage and topping-due report")
    p.add_argument("--as-of")
    p.add_argument(
        "--topping-interval-days", type=int, default=DEFAULT_TOPPING_INTERVAL_DAYS
    )
    p.add_argument("--overdue-only", action="store_true")
    p.set_defaults(handler=ageing_report)
