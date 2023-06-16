"""Apiary: hives, inspections, varroa and honey.

Bees pollinate the cover crops and hedgerows around the blocks,
and a hive book is only useful if it catches trouble early:

* hives live at a named apiary site with a queen line and year;
  status runs active -> queenless -> active (requeened), or to
  dead/removed with a reason, and a dead hive takes no more
  inspections, supers or harvests;
* inspections record what the beekeeper actually saw -- queen
  seen or eggs present, brood frames, stores frames, temperament
  and a varroa count per 100 bees from a sugar roll or alcohol
  wash; a count at or over the treatment threshold (3 per 100)
  flags the hive in every report until a treatment lands after
  it;
* varroa treatments name the product and carry a honey
  withholding period: supers on the hive during treatment are
  flagged, and no honey harvest is taken from a hive inside its
  withholding window;
* supers are counted on and off the hive, and a harvest cannot
  take more supers than are on, nor honey from a queenless hive
  that needs its stores more than the estate needs the jar;
* queen events (requeened, supersedure, swarm, queen cell) are
  dated, because queen age explains half of all hive behaviour;
* the report is the winter picture: hives by status, losses,
  overdue inspections (none in 45 days while active), varroa
  alerts and honey taken per hive.
"""

from __future__ import annotations

import argparse
import sqlite3
from datetime import date, timedelta
from typing import Any

from caskly.common import entity_auditor, on_date
from caskly.errors import (
    ConflictError,
    NotFoundError,
    TransitionError,
    ValidationError,
    conflict_or_validation,
)
from caskly.store import Store
from caskly.values import (
    format_scaled,
    now_iso,
    optional_text,
    parse_date,
    parse_scaled,
    percent,
    require_choice,
    require_code,
    require_int,
    require_text,
)

HIVE_STATUSES = ("active", "queenless", "dead", "removed")
TEMPERAMENTS = ("calm", "nervous", "defensive")
QUEEN_EVENTS = ("requeened", "supersedure", "swarm", "queen_cell", "marked")
TREATMENT_PRODUCTS = (
    "oxalic_acid",
    "formic_acid",
    "thymol",
    "amitraz",
    "hop_beta_acids",
)
VARROA_THRESHOLD_SCALED = 300  # 3.00 mites per 100 bees, x100
INSPECTION_OVERDUE_DAYS = 45
SCALE = 100

_audit = entity_auditor("apiary")


def get_site(store: Store, ref: str) -> sqlite3.Row:
    row = store.one(
        "SELECT * FROM apiary_sites WHERE code = ? COLLATE NOCASE OR id = ?",
        (ref, int(ref) if ref.isdigit() else -1),
    )
    if row is None:
        raise NotFoundError(f"no apiary site {ref!r}")
    return row


def get_hive(store: Store, ref: str) -> sqlite3.Row:
    row = store.one(
        "SELECT h.*, s.code AS site_code FROM hives h"
        " JOIN apiary_sites s ON s.id = h.site_id"
        " WHERE h.code = ? COLLATE NOCASE OR h.id = ?",
        (ref, int(ref) if ref.isdigit() else -1),
    )
    if row is None:
        raise NotFoundError(f"no hive {ref!r}")
    return row


def _last_inspection(store: Store, hive_id: int) -> sqlite3.Row | None:
    return store.one(
        "SELECT * FROM hive_inspections WHERE hive_id = ?"
        " ORDER BY inspected_on DESC, id DESC LIMIT 1",
        (hive_id,),
    )


def _varroa_alert(store: Store, hive_id: int) -> bool:
    """Latest count over threshold with no treatment since."""
    last = store.one(
        "SELECT * FROM hive_inspections WHERE hive_id = ?"
        " AND varroa_per_100_scaled IS NOT NULL"
        " ORDER BY inspected_on DESC, id DESC LIMIT 1",
        (hive_id,),
    )
    if last is None or int(last["varroa_per_100_scaled"]) < VARROA_THRESHOLD_SCALED:
        return False
    treated = store.one(
        "SELECT id FROM hive_treatments WHERE hive_id = ?"
        " AND treated_on >= ? LIMIT 1",
        (hive_id, last["inspected_on"]),
    )
    return treated is None


def _withholding_until(store: Store, hive_id: int) -> date | None:
    row = store.one(
        "SELECT MAX(withholding_until) AS until FROM hive_treatments"
        " WHERE hive_id = ?",
        (hive_id,),
    )
    if row is None or row["until"] is None:
        return None
    return date.fromisoformat(str(row["until"]))


def _honey_kg_scaled(store: Store, hive_id: int) -> int:
    return int(
        store.scalar(
            "SELECT COALESCE(SUM(honey_kg_scaled), 0) FROM honey_harvests"
            " WHERE hive_id = ?",
            (hive_id,),
        )
        or 0
    )


def hive_view(store: Store, hive: sqlite3.Row, today: date) -> dict[str, Any]:
    last = _last_inspection(store, int(hive["id"]))
    last_on = date.fromisoformat(str(last["inspected_on"])) if last else None
    withholding = _withholding_until(store, int(hive["id"]))
    return {
        "id": int(hive["id"]),
        "code": hive["code"],
        "site": hive["site_code"],
        "status": hive["status"],
        "queen_line": hive["queen_line"],
        "queen_year": (
            int(hive["queen_year"]) if hive["queen_year"] is not None else None
        ),
        "supers_on": int(hive["supers_on"]),
        "established_on": hive["established_on"],
        "ended_on": hive["ended_on"],
        "end_reason": hive["end_reason"],
        "last_inspection_on": last_on.isoformat() if last_on else None,
        "days_since_inspection": ((today - last_on).days if last_on else None),
        "inspection_overdue": bool(
            hive["status"] in ("active", "queenless")
            and (last_on is None or (today - last_on).days > INSPECTION_OVERDUE_DAYS)
        ),
        "varroa_alert": _varroa_alert(store, int(hive["id"])),
        "last_varroa_per_100": (
            format_scaled(int(last["varroa_per_100_scaled"]), SCALE)
            if last is not None and last["varroa_per_100_scaled"] is not None
            else None
        ),
        "withholding_until": (withholding.isoformat() if withholding else None),
        "honey_kg_total": format_scaled(
            _honey_kg_scaled(store, int(hive["id"])), SCALE
        ),
        "notes": hive["notes"],
    }


def site_add(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    code = require_code(args.code)
    name = require_text(args.name, "name")
    with store.write(args.actor):
        try:
            store.conn.execute(
                "INSERT INTO apiary_sites (code, name, location, notes,"
                " actor, created_at) VALUES (?, ?, ?, ?, ?, ?)",
                (
                    code,
                    name,
                    optional_text(args.location),
                    optional_text(args.notes),
                    args.actor,
                    now_iso(),
                ),
            )
        except sqlite3.IntegrityError as exc:
            raise conflict_or_validation(
                exc, f"apiary site {code!r} already exists"
            ) from exc
        site = get_site(store, code)
        _audit(
            store, args.actor, "site_add", "apiary_sites", int(site["id"]), code=code
        )
    return {
        "site": {"code": code, "name": name, "location": optional_text(args.location)}
    }


def hive_add(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    code = require_code(args.code)
    queen_year = (
        require_int(args.queen_year, "queen-year", minimum=2000, maximum=2100)
        if args.queen_year
        else None
    )
    on = on_date(args)
    with store.write(args.actor):
        site = get_site(store, args.site)
        try:
            store.conn.execute(
                "INSERT INTO hives (code, site_id, status, queen_line,"
                " queen_year, established_on, notes, actor, created_at)"
                " VALUES (?, ?, 'active', ?, ?, ?, ?, ?, ?)",
                (
                    code,
                    site["id"],
                    optional_text(args.queen_line),
                    queen_year,
                    on.isoformat(),
                    optional_text(args.notes),
                    args.actor,
                    now_iso(),
                ),
            )
        except sqlite3.IntegrityError as exc:
            raise conflict_or_validation(exc, f"hive {code!r} already exists") from exc
        hive = get_hive(store, code)
        _audit(
            store,
            args.actor,
            "hive_add",
            "hives",
            int(hive["id"]),
            code=code,
            site=site["code"],
        )
    return {"hive": hive_view(store, get_hive(store, code), date.today())}


def _require_live(hive: sqlite3.Row, what: str) -> None:
    if hive["status"] in ("dead", "removed"):
        raise TransitionError(
            f"hive {hive['code']} is {hive['status']}; {what} is closed"
        )


def inspect(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    brood = require_int(args.brood_frames, "brood-frames", minimum=0, maximum=40)
    stores = require_int(args.stores_frames, "stores-frames", minimum=0, maximum=40)
    temperament = require_choice(args.temperament, "temperament", TEMPERAMENTS)
    varroa = (
        parse_scaled(
            args.varroa_per_100, "varroa-per-100", SCALE, minimum=0, maximum=10000
        )
        if args.varroa_per_100
        else None
    )
    on = on_date(args)
    with store.write(args.actor):
        hive = get_hive(store, args.hive)
        _require_live(hive, "inspection")
        if on < date.fromisoformat(str(hive["established_on"])):
            raise ValidationError("inspection date is before the hive was established")
        queen_seen = bool(args.queen_seen)
        eggs = bool(args.eggs_seen)
        store.conn.execute(
            "INSERT INTO hive_inspections (hive_id, inspected_on,"
            " queen_seen, eggs_seen, brood_frames, stores_frames,"
            " temperament, varroa_per_100_scaled, notes, actor,"
            " created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                hive["id"],
                on.isoformat(),
                1 if queen_seen else 0,
                1 if eggs else 0,
                brood,
                stores,
                temperament,
                varroa,
                optional_text(args.notes),
                args.actor,
                now_iso(),
            ),
        )
        # No queen and no eggs on an active hive is the queenless
        # signal; eggs alone mean she was there within three days.
        status = str(hive["status"])
        if status == "active" and not queen_seen and not eggs:
            store.conn.execute(
                "UPDATE hives SET status = 'queenless' WHERE id = ?",
                (hive["id"],),
            )
            status = "queenless"
        elif status == "queenless" and (queen_seen or eggs):
            store.conn.execute(
                "UPDATE hives SET status = 'active' WHERE id = ?",
                (hive["id"],),
            )
            status = "active"
        _audit(
            store,
            args.actor,
            "inspect",
            "hives",
            int(hive["id"]),
            code=hive["code"],
            queen_seen=queen_seen,
            eggs_seen=eggs,
            varroa_per_100=(
                format_scaled(varroa, SCALE) if varroa is not None else None
            ),
            status=status,
        )
    view = hive_view(store, get_hive(store, args.hive), date.today())
    return {
        "hive": view,
        "inspection": {
            "inspected_on": on.isoformat(),
            "queen_seen": queen_seen,
            "eggs_seen": eggs,
            "brood_frames": brood,
            "stores_frames": stores,
            "temperament": temperament,
            "varroa_per_100": (
                format_scaled(varroa, SCALE) if varroa is not None else None
            ),
            "varroa_alert": view["varroa_alert"],
        },
    }


def treat(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    product = require_choice(args.product, "product", TREATMENT_PRODUCTS)
    withholding_days = require_int(
        args.withholding_days, "withholding-days", minimum=0, maximum=365
    )
    on = on_date(args)
    until = on + timedelta(days=withholding_days)
    with store.write(args.actor):
        hive = get_hive(store, args.hive)
        _require_live(hive, "treatment")
        store.conn.execute(
            "INSERT INTO hive_treatments (hive_id, product, treated_on,"
            " withholding_until, notes, actor, created_at)"
            " VALUES (?, ?, ?, ?, ?, ?, ?)",
            (
                hive["id"],
                product,
                on.isoformat(),
                until.isoformat(),
                optional_text(args.notes),
                args.actor,
                now_iso(),
            ),
        )
        _audit(
            store,
            args.actor,
            "treat",
            "hives",
            int(hive["id"]),
            code=hive["code"],
            product=product,
            withholding_until=until.isoformat(),
            supers_on=int(hive["supers_on"]),
        )
    return {
        "hive": hive_view(store, get_hive(store, args.hive), date.today()),
        "treatment": {
            "product": product,
            "treated_on": on.isoformat(),
            "withholding_until": until.isoformat(),
            "supers_on_during_treatment": int(hive["supers_on"]),
        },
    }


def supers(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    change = require_int(args.change, "change", minimum=-20, maximum=20)
    if change == 0:
        raise ValidationError("change must not be zero")
    with store.write(args.actor):
        hive = get_hive(store, args.hive)
        _require_live(hive, "super changes")
        new_total = int(hive["supers_on"]) + change
        if new_total < 0:
            raise ConflictError(
                f"hive {hive['code']} has {hive['supers_on']} super(s) on;"
                f" cannot remove {-change}"
            )
        store.conn.execute(
            "UPDATE hives SET supers_on = ? WHERE id = ?",
            (new_total, hive["id"]),
        )
        _audit(
            store,
            args.actor,
            "supers",
            "hives",
            int(hive["id"]),
            code=hive["code"],
            change=change,
            supers_on=new_total,
        )
    return {"hive": hive_view(store, get_hive(store, args.hive), date.today())}


def harvest(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    supers_taken = require_int(args.supers, "supers", minimum=1, maximum=20)
    honey = parse_scaled(args.honey_kg, "honey-kg", SCALE, minimum=1)
    on = on_date(args)
    with store.write(args.actor):
        hive = get_hive(store, args.hive)
        _require_live(hive, "harvest")
        if hive["status"] == "queenless":
            raise TransitionError(
                f"hive {hive['code']} is queenless; its stores stay"
                " with the bees until it is queenright"
            )
        if supers_taken > int(hive["supers_on"]):
            raise ConflictError(
                f"hive {hive['code']} has {hive['supers_on']} super(s)"
                f" on; cannot harvest {supers_taken}"
            )
        until = _withholding_until(store, int(hive["id"]))
        if until is not None and on < until:
            raise ConflictError(
                f"hive {hive['code']} is inside treatment withholding"
                f" until {until.isoformat()}; no honey harvest"
            )
        store.conn.execute(
            "INSERT INTO honey_harvests (hive_id, harvested_on, supers,"
            " honey_kg_scaled, actor, created_at) VALUES (?, ?, ?, ?, ?, ?)",
            (hive["id"], on.isoformat(), supers_taken, honey, args.actor, now_iso()),
        )
        store.conn.execute(
            "UPDATE hives SET supers_on = supers_on - ? WHERE id = ?",
            (supers_taken, hive["id"]),
        )
        _audit(
            store,
            args.actor,
            "harvest",
            "hives",
            int(hive["id"]),
            code=hive["code"],
            supers=supers_taken,
            honey_kg=format_scaled(honey, SCALE),
        )
    return {
        "hive": hive_view(store, get_hive(store, args.hive), date.today()),
        "harvest": {
            "harvested_on": on.isoformat(),
            "supers": supers_taken,
            "honey_kg": format_scaled(honey, SCALE),
            "kg_per_super": format_scaled(honey // supers_taken, SCALE),
        },
    }


def queen_event(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    event = require_choice(args.event, "event", QUEEN_EVENTS)
    queen_year = (
        require_int(args.queen_year, "queen-year", minimum=2000, maximum=2100)
        if args.queen_year
        else None
    )
    on = on_date(args)
    with store.write(args.actor):
        hive = get_hive(store, args.hive)
        _require_live(hive, "queen events")
        store.conn.execute(
            "INSERT INTO queen_events (hive_id, event, event_on,"
            " queen_line, queen_year, notes, actor, created_at)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (
                hive["id"],
                event,
                on.isoformat(),
                optional_text(args.queen_line),
                queen_year,
                optional_text(args.notes),
                args.actor,
                now_iso(),
            ),
        )
        if event in ("requeened", "supersedure"):
            store.conn.execute(
                "UPDATE hives SET status = 'active',"
                " queen_line = CASE WHEN ? != '' THEN ? ELSE queen_line END,"
                " queen_year = COALESCE(?, queen_year) WHERE id = ?",
                (
                    optional_text(args.queen_line),
                    optional_text(args.queen_line),
                    queen_year,
                    hive["id"],
                ),
            )
        _audit(
            store,
            args.actor,
            "queen_event",
            "hives",
            int(hive["id"]),
            code=hive["code"],
            event=event,
        )
    return {"hive": hive_view(store, get_hive(store, args.hive), date.today())}


def hive_end(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    status = require_choice(args.status, "status", ("dead", "removed"))
    reason = require_text(args.reason, "reason", max_len=500)
    on = on_date(args)
    with store.write(args.actor):
        hive = get_hive(store, args.hive)
        _require_live(hive, "ending")
        store.conn.execute(
            "UPDATE hives SET status = ?, ended_on = ?, end_reason = ?,"
            " supers_on = 0 WHERE id = ?",
            (status, on.isoformat(), reason, hive["id"]),
        )
        _audit(
            store,
            args.actor,
            "hive_end",
            "hives",
            int(hive["id"]),
            code=hive["code"],
            status=status,
            reason=reason,
        )
    return {"hive": hive_view(store, get_hive(store, args.hive), date.today())}


def show(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    hive = get_hive(store, args.hive)
    inspections = [
        {
            "inspected_on": row["inspected_on"],
            "queen_seen": bool(row["queen_seen"]),
            "eggs_seen": bool(row["eggs_seen"]),
            "brood_frames": int(row["brood_frames"]),
            "stores_frames": int(row["stores_frames"]),
            "temperament": row["temperament"],
            "varroa_per_100": (
                format_scaled(int(row["varroa_per_100_scaled"]), SCALE)
                if row["varroa_per_100_scaled"] is not None
                else None
            ),
            "notes": row["notes"],
        }
        for row in store.all(
            "SELECT * FROM hive_inspections WHERE hive_id = ?"
            " ORDER BY inspected_on DESC, id DESC LIMIT 20",
            (hive["id"],),
        )
    ]
    treatments = [
        {
            "product": row["product"],
            "treated_on": row["treated_on"],
            "withholding_until": row["withholding_until"],
        }
        for row in store.all(
            "SELECT * FROM hive_treatments WHERE hive_id = ?"
            " ORDER BY treated_on DESC, id DESC",
            (hive["id"],),
        )
    ]
    events = [
        {
            "event": row["event"],
            "event_on": row["event_on"],
            "queen_line": row["queen_line"],
            "queen_year": (
                int(row["queen_year"]) if row["queen_year"] is not None else None
            ),
        }
        for row in store.all(
            "SELECT * FROM queen_events WHERE hive_id = ?"
            " ORDER BY event_on DESC, id DESC",
            (hive["id"],),
        )
    ]
    harvests = [
        {
            "harvested_on": row["harvested_on"],
            "supers": int(row["supers"]),
            "honey_kg": format_scaled(int(row["honey_kg_scaled"]), SCALE),
        }
        for row in store.all(
            "SELECT * FROM honey_harvests WHERE hive_id = ?"
            " ORDER BY harvested_on DESC, id DESC",
            (hive["id"],),
        )
    ]
    return {
        "hive": hive_view(store, hive, date.today()),
        "inspections": inspections,
        "treatments": treatments,
        "queen_events": events,
        "harvests": harvests,
    }


def hive_list(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    today = parse_date(args.on, "on") if args.on else date.today()
    sql = (
        "SELECT h.*, s.code AS site_code FROM hives h"
        " JOIN apiary_sites s ON s.id = h.site_id WHERE 1 = 1"
    )
    params: list[Any] = []
    if args.status:
        sql += " AND h.status = ?"
        params.append(require_choice(args.status, "status", HIVE_STATUSES))
    if args.site:
        site = get_site(store, args.site)
        sql += " AND h.site_id = ?"
        params.append(site["id"])
    rows = store.all(sql + " ORDER BY s.code, h.code", tuple(params))
    views = [hive_view(store, row, today) for row in rows]
    return {"hives": views, "count": len(views)}


def report(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    today = parse_date(args.on, "on") if args.on else date.today()
    rows = store.all(
        "SELECT h.*, s.code AS site_code FROM hives h"
        " JOIN apiary_sites s ON s.id = h.site_id ORDER BY s.code, h.code"
    )
    views = [hive_view(store, row, today) for row in rows]
    live = [v for v in views if v["status"] in ("active", "queenless")]
    dead = [v for v in views if v["status"] == "dead"]
    honey_total = sum(_honey_kg_scaled(store, int(v["id"])) for v in views)
    return {
        "sites": int(store.scalar("SELECT COUNT(*) FROM apiary_sites") or 0),
        "hives": len(views),
        "active": sum(1 for v in views if v["status"] == "active"),
        "queenless": [v["code"] for v in views if v["status"] == "queenless"],
        "dead": len(dead),
        "removed": sum(1 for v in views if v["status"] == "removed"),
        "loss_percent": percent(len(dead), len(views)),
        "supers_on": sum(int(v["supers_on"]) for v in live),
        "honey_kg_total": format_scaled(honey_total, SCALE),
        "honey_kg_per_live_hive": (
            format_scaled(honey_total // len(live), SCALE) if live else None
        ),
        "varroa_alerts": [v["code"] for v in live if v["varroa_alert"]],
        "inspection_overdue": [v["code"] for v in live if v["inspection_overdue"]],
        "in_withholding": [
            v["code"]
            for v in live
            if v["withholding_until"]
            and date.fromisoformat(str(v["withholding_until"])) > today
        ],
    }


def register(sub: argparse._SubParsersAction[Any]) -> None:
    apiary = sub.add_parser(
        "apiary", help="hives, inspections, varroa and honey"
    ).add_subparsers(dest="apiary_command", required=True)

    p = apiary.add_parser("site-add", help="add an apiary site")
    p.add_argument("code")
    p.add_argument("--name", required=True)
    p.add_argument("--location")
    p.add_argument("--notes")
    p.set_defaults(handler=site_add)

    p = apiary.add_parser("hive-add", help="establish a hive")
    p.add_argument("code")
    p.add_argument("--site", required=True)
    p.add_argument("--queen-line")
    p.add_argument("--queen-year", type=int)
    p.add_argument("--on")
    p.add_argument("--notes")
    p.set_defaults(handler=hive_add)

    p = apiary.add_parser("inspect", help="record a hive inspection")
    p.add_argument("hive")
    p.add_argument("--queen-seen", action="store_true")
    p.add_argument("--eggs-seen", action="store_true")
    p.add_argument("--brood-frames", type=int, required=True)
    p.add_argument("--stores-frames", type=int, required=True)
    p.add_argument("--temperament", default="calm", choices=TEMPERAMENTS)
    p.add_argument("--varroa-per-100")
    p.add_argument("--on")
    p.add_argument("--notes")
    p.set_defaults(handler=inspect)

    p = apiary.add_parser("treat", help="record a varroa treatment")
    p.add_argument("hive")
    p.add_argument("--product", required=True, choices=TREATMENT_PRODUCTS)
    p.add_argument("--withholding-days", type=int, default=0)
    p.add_argument("--on")
    p.add_argument("--notes")
    p.set_defaults(handler=treat)

    p = apiary.add_parser("supers", help="add or remove honey supers")
    p.add_argument("hive")
    p.add_argument("--change", type=int, required=True)
    p.set_defaults(handler=supers)

    p = apiary.add_parser("harvest", help="take honey supers off")
    p.add_argument("hive")
    p.add_argument("--supers", type=int, required=True)
    p.add_argument("--honey-kg", required=True)
    p.add_argument("--on")
    p.set_defaults(handler=harvest)

    p = apiary.add_parser("queen-event", help="record a queen event")
    p.add_argument("hive")
    p.add_argument("--event", required=True, choices=QUEEN_EVENTS)
    p.add_argument("--queen-line")
    p.add_argument("--queen-year", type=int)
    p.add_argument("--on")
    p.add_argument("--notes")
    p.set_defaults(handler=queen_event)

    p = apiary.add_parser("hive-end", help="mark a hive dead or removed")
    p.add_argument("hive")
    p.add_argument("--status", required=True, choices=("dead", "removed"))
    p.add_argument("--reason", required=True)
    p.add_argument("--on")
    p.set_defaults(handler=hive_end)

    p = apiary.add_parser("show", help="show one hive book")
    p.add_argument("hive")
    p.set_defaults(handler=show)

    p = apiary.add_parser("list", help="list hives")
    p.add_argument("--status")
    p.add_argument("--site")
    p.add_argument("--on")
    p.set_defaults(handler=hive_list)

    p = apiary.add_parser("report", help="apiary health summary")
    p.add_argument("--on")
    p.set_defaults(handler=report)
