"""Biosecurity: phylloxera zones, hygiene gates and plant material.

One load of infested soil on a boot or a harvester tyre can end a
vineyard, so the estate is divided into zones and movement is
booked, not assumed:

* zones group blocks (a block sits in exactly one zone) and carry
  a risk level -- low, medium, high -- plus a quarantine state
  that is entered with a reason and lifted only after a clear
  inspection dated after the quarantine began;
* hygiene stations (footbaths, washdown pads, steam units) belong
  to a zone and go overdue on their service interval, because a
  dry footbath is decoration;
* every entry of a person, vehicle or machine into a zone is
  logged, and the gate rule is enforced at booking time: high-risk
  and quarantined zones refuse entry without hygiene done, and
  machinery arriving from off-estate must show a washdown wherever
  it enters;
* pest inspections check a stated number of vines by a stated
  method; positives make the result suspect or confirmed, and a
  confirmed phylloxera finding quarantines the zone on the spot;
* incoming plant material -- cuttings, rootlings, potted vines --
  needs a phytosanitary certificate reference and serves a
  quarantine period before release; releasing early, or without a
  clear inspection of the consignment, is refused;
* incidents track an outbreak from reported through contained to
  eradicated or long-term monitoring, with the zone's quarantine
  days counted in the report.
"""

from __future__ import annotations

import argparse
import sqlite3
from datetime import date, timedelta
from typing import Any

from caskly.common import entity_auditor, get_block, on_date
from caskly.errors import (
    NotFoundError,
    TransitionError,
    ValidationError,
    conflict_or_validation,
)
from caskly.store import Store
from caskly.values import (
    now_iso,
    optional_text,
    percent,
    require_choice,
    require_code,
    require_int,
    require_text,
)

RISK_LEVELS = ("low", "medium", "high")
ZONE_STATUSES = ("active", "quarantined")
STATION_KINDS = ("footbath", "washdown", "steam", "air_shower")
ENTRANT_KINDS = ("person", "vehicle", "machinery")
ORIGINS = ("estate", "neighbour", "contractor", "unknown")
PESTS = (
    "phylloxera",
    "mealybug",
    "glassy_winged_sharpshooter",
    "eutypa",
    "leafroll_virus",
    "red_blotch_virus",
    "powdery_mildew",
    "downy_mildew",
)
INSPECTION_METHODS = ("visual", "root_dig", "trap", "lab_sample", "dog")
INSPECTION_RESULTS = ("clear", "suspect", "confirmed")
MATERIAL_KINDS = ("cuttings", "rootlings", "potted_vines", "seed")
MATERIAL_STATUSES = ("in_quarantine", "released", "rejected", "destroyed")
INCIDENT_STATUSES = ("reported", "contained", "monitoring", "eradicated")
DEFAULT_QUARANTINE_DAYS = 90

_audit = entity_auditor("biosecurity")


def get_zone(store: Store, ref: str) -> sqlite3.Row:
    row = store.one(
        "SELECT * FROM biosecurity_zones" " WHERE code = ? COLLATE NOCASE OR id = ?",
        (ref, int(ref) if ref.isdigit() else -1),
    )
    if row is None:
        raise NotFoundError(f"no biosecurity zone {ref!r}")
    return row


def get_station(store: Store, ref: str) -> sqlite3.Row:
    row = store.one(
        "SELECT s.*, z.code AS zone_code FROM hygiene_stations s"
        " JOIN biosecurity_zones z ON z.id = s.zone_id"
        " WHERE s.code = ? COLLATE NOCASE OR s.id = ?",
        (ref, int(ref) if ref.isdigit() else -1),
    )
    if row is None:
        raise NotFoundError(f"no hygiene station {ref!r}")
    return row


def get_material(store: Store, ref: str) -> sqlite3.Row:
    row = store.one(
        "SELECT * FROM plant_material" " WHERE code = ? COLLATE NOCASE OR id = ?",
        (ref, int(ref) if ref.isdigit() else -1),
    )
    if row is None:
        raise NotFoundError(f"no plant material consignment {ref!r}")
    return row


def get_incident(store: Store, ref: str) -> sqlite3.Row:
    row = store.one(
        "SELECT i.*, z.code AS zone_code FROM biosecurity_incidents i"
        " JOIN biosecurity_zones z ON z.id = i.zone_id"
        " WHERE i.code = ? COLLATE NOCASE OR i.id = ?",
        (ref, int(ref) if ref.isdigit() else -1),
    )
    if row is None:
        raise NotFoundError(f"no biosecurity incident {ref!r}")
    return row


def _zone_blocks(store: Store, zone_id: int) -> list[str]:
    return [
        str(r["code"])
        for r in store.all(
            "SELECT b.code FROM zone_blocks zb"
            " JOIN blocks b ON b.id = zb.block_id"
            " WHERE zb.zone_id = ? ORDER BY b.code",
            (zone_id,),
        )
    ]


def zone_view(store: Store, zone: sqlite3.Row, today: date) -> dict[str, Any]:
    quarantined_since = zone["quarantined_since"]
    return {
        "id": int(zone["id"]),
        "code": zone["code"],
        "name": zone["name"],
        "risk_level": zone["risk_level"],
        "status": zone["status"],
        "blocks": _zone_blocks(store, int(zone["id"])),
        "quarantined_since": quarantined_since,
        "quarantine_days": (
            (today - date.fromisoformat(str(quarantined_since))).days
            if quarantined_since
            else None
        ),
        "quarantine_reason": zone["quarantine_reason"],
        "notes": zone["notes"],
    }


def station_view(station: sqlite3.Row, today: date) -> dict[str, Any]:
    last = station["last_serviced_on"]
    due = (
        date.fromisoformat(str(last))
        + timedelta(days=int(station["service_interval_days"]))
        if last
        else None
    )
    return {
        "id": int(station["id"]),
        "code": station["code"],
        "zone": station["zone_code"],
        "kind": station["kind"],
        "service_interval_days": int(station["service_interval_days"]),
        "last_serviced_on": last,
        "service_due_on": due.isoformat() if due else None,
        "overdue": due is None or today > due,
        "notes": station["notes"],
    }


def material_view(material: sqlite3.Row, today: date) -> dict[str, Any]:
    until = date.fromisoformat(str(material["quarantine_until"]))
    return {
        "id": int(material["id"]),
        "code": material["code"],
        "kind": material["kind"],
        "variety": material["variety"],
        "quantity": int(material["quantity"]),
        "source": material["source"],
        "certificate_ref": material["certificate_ref"],
        "received_on": material["received_on"],
        "quarantine_until": material["quarantine_until"],
        "quarantine_days_remaining": max(0, (until - today).days),
        "status": material["status"],
        "released_on": material["released_on"],
        "notes": material["notes"],
    }


def incident_view(incident: sqlite3.Row) -> dict[str, Any]:
    return {
        "id": int(incident["id"]),
        "code": incident["code"],
        "zone": incident["zone_code"],
        "pest": incident["pest"],
        "status": incident["status"],
        "reported_on": incident["reported_on"],
        "closed_on": incident["closed_on"],
        "summary": incident["summary"],
    }


def zone_add(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    code = require_code(args.code)
    name = require_text(args.name, "name")
    risk = require_choice(args.risk, "risk", RISK_LEVELS)
    with store.write(args.actor):
        try:
            store.conn.execute(
                "INSERT INTO biosecurity_zones (code, name,"
                " risk_level, status, notes, actor, created_at)"
                " VALUES (?, ?, ?, 'active', ?, ?, ?)",
                (code, name, risk, optional_text(args.notes), args.actor, now_iso()),
            )
        except sqlite3.IntegrityError as exc:
            raise conflict_or_validation(
                exc, f"biosecurity zone {code!r} already exists"
            ) from exc
        zone = get_zone(store, code)
        _audit(
            store,
            args.actor,
            "zone_add",
            "biosecurity_zones",
            int(zone["id"]),
            code=code,
            risk_level=risk,
        )
    return {"zone": zone_view(store, get_zone(store, code), date.today())}


def zone_assign(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    with store.write(args.actor):
        zone = get_zone(store, args.zone)
        block = get_block(store, args.block)
        existing = store.one(
            "SELECT z.code AS zone_code FROM zone_blocks zb"
            " JOIN biosecurity_zones z ON z.id = zb.zone_id"
            " WHERE zb.block_id = ?",
            (block["id"],),
        )
        if existing is not None:
            if existing["zone_code"] == zone["code"]:
                return {"zone": zone_view(store, zone, date.today())}
            raise TransitionError(
                f"block {block['code']} already sits in zone"
                f" {existing['zone_code']}; unassign it first"
            )
        store.conn.execute(
            "INSERT INTO zone_blocks (zone_id, block_id, actor, created_at)"
            " VALUES (?, ?, ?, ?)",
            (zone["id"], block["id"], args.actor, now_iso()),
        )
        _audit(
            store,
            args.actor,
            "zone_assign",
            "biosecurity_zones",
            int(zone["id"]),
            code=zone["code"],
            block=block["code"],
        )
    return {"zone": zone_view(store, get_zone(store, args.zone), date.today())}


def zone_unassign(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    with store.write(args.actor):
        zone = get_zone(store, args.zone)
        block = get_block(store, args.block)
        cursor = store.conn.execute(
            "DELETE FROM zone_blocks WHERE zone_id = ? AND block_id = ?",
            (zone["id"], block["id"]),
        )
        if cursor.rowcount == 0:
            raise TransitionError(
                f"block {block['code']} is not in zone {zone['code']}"
            )
        _audit(
            store,
            args.actor,
            "zone_unassign",
            "biosecurity_zones",
            int(zone["id"]),
            code=zone["code"],
            block=block["code"],
        )
    return {"zone": zone_view(store, get_zone(store, args.zone), date.today())}


def _quarantine_zone(
    store: Store, zone: sqlite3.Row, reason: str, on: date, actor: str
) -> None:
    store.conn.execute(
        "UPDATE biosecurity_zones SET status = 'quarantined',"
        " quarantined_since = ?, quarantine_reason = ? WHERE id = ?",
        (on.isoformat(), reason, zone["id"]),
    )
    _audit(
        store,
        actor,
        "zone_quarantine",
        "biosecurity_zones",
        int(zone["id"]),
        code=zone["code"],
        reason=reason,
    )


def zone_quarantine(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    reason = require_text(args.reason, "reason")
    on = on_date(args)
    with store.write(args.actor):
        zone = get_zone(store, args.zone)
        if zone["status"] == "quarantined":
            raise TransitionError(f"zone {zone['code']} is already quarantined")
        _quarantine_zone(store, zone, reason, on, args.actor)
    return {"zone": zone_view(store, get_zone(store, args.zone), date.today())}


def zone_lift(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    on = on_date(args)
    with store.write(args.actor):
        zone = get_zone(store, args.zone)
        if zone["status"] != "quarantined":
            raise TransitionError(f"zone {zone['code']} is not quarantined")
        since = str(zone["quarantined_since"])
        clear = store.one(
            "SELECT id FROM pest_inspections WHERE zone_id = ?"
            " AND result = 'clear' AND inspected_on > ?"
            " ORDER BY inspected_on DESC LIMIT 1",
            (zone["id"], since),
        )
        if clear is None:
            raise TransitionError(
                f"zone {zone['code']} cannot leave quarantine without a"
                f" clear inspection dated after {since}"
            )
        store.conn.execute(
            "UPDATE biosecurity_zones SET status = 'active',"
            " quarantined_since = NULL, quarantine_reason = ''"
            " WHERE id = ?",
            (zone["id"],),
        )
        _audit(
            store,
            args.actor,
            "zone_lift",
            "biosecurity_zones",
            int(zone["id"]),
            code=zone["code"],
            lifted_on=on.isoformat(),
        )
    return {"zone": zone_view(store, get_zone(store, args.zone), date.today())}


def zone_list(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    today = date.today()
    rows = store.all("SELECT * FROM biosecurity_zones ORDER BY code")
    return {
        "zones": [zone_view(store, r, today) for r in rows],
        "count": len(rows),
    }


def station_add(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    code = require_code(args.code)
    kind = require_choice(args.kind, "kind", STATION_KINDS)
    interval = require_int(
        args.service_interval_days,
        "service-interval-days",
        minimum=1,
        maximum=365,
    )
    with store.write(args.actor):
        zone = get_zone(store, args.zone)
        try:
            store.conn.execute(
                "INSERT INTO hygiene_stations (code, zone_id, kind,"
                " service_interval_days, notes, actor, created_at)"
                " VALUES (?, ?, ?, ?, ?, ?, ?)",
                (
                    code,
                    zone["id"],
                    kind,
                    interval,
                    optional_text(args.notes),
                    args.actor,
                    now_iso(),
                ),
            )
        except sqlite3.IntegrityError as exc:
            raise conflict_or_validation(
                exc, f"hygiene station {code!r} already exists"
            ) from exc
        station = get_station(store, code)
        _audit(
            store,
            args.actor,
            "station_add",
            "hygiene_stations",
            int(station["id"]),
            code=code,
            zone=zone["code"],
        )
    return {"station": station_view(get_station(store, code), date.today())}


def station_service(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    on = on_date(args)
    with store.write(args.actor):
        station = get_station(store, args.station)
        store.conn.execute(
            "UPDATE hygiene_stations SET last_serviced_on = ? WHERE id = ?",
            (on.isoformat(), station["id"]),
        )
        store.conn.execute(
            "INSERT INTO station_services (station_id, serviced_on,"
            " notes, actor, created_at) VALUES (?, ?, ?, ?, ?)",
            (
                station["id"],
                on.isoformat(),
                optional_text(args.notes),
                args.actor,
                now_iso(),
            ),
        )
        _audit(
            store,
            args.actor,
            "station_service",
            "hygiene_stations",
            int(station["id"]),
            code=station["code"],
        )
    return {"station": station_view(get_station(store, args.station), date.today())}


def station_list(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    today = date.today()
    rows = store.all(
        "SELECT s.*, z.code AS zone_code FROM hygiene_stations s"
        " JOIN biosecurity_zones z ON z.id = s.zone_id ORDER BY s.code"
    )
    return {
        "stations": [station_view(r, today) for r in rows],
        "count": len(rows),
    }


def entry_log(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    entrant_kind = require_choice(args.kind, "kind", ENTRANT_KINDS)
    name = require_text(args.name, "name")
    origin = require_choice(args.origin, "origin", ORIGINS)
    hygiene_done = bool(args.hygiene_done)
    on = on_date(args)
    with store.write(args.actor):
        zone = get_zone(store, args.zone)
        gated = zone["status"] == "quarantined" or zone["risk_level"] == "high"
        if gated and not hygiene_done:
            raise TransitionError(
                f"zone {zone['code']} is"
                f" {'quarantined' if zone['status'] == 'quarantined' else 'high risk'};"
                " entry without hygiene is refused"
            )
        if entrant_kind == "machinery" and origin != "estate" and not hygiene_done:
            raise TransitionError(
                "off-estate machinery must show a washdown before entry"
            )
        cursor = store.conn.execute(
            "INSERT INTO zone_entries (zone_id, entrant_kind, name,"
            " origin, hygiene_done, entered_on, notes, actor,"
            " created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                zone["id"],
                entrant_kind,
                name,
                origin,
                1 if hygiene_done else 0,
                on.isoformat(),
                optional_text(args.notes),
                args.actor,
                now_iso(),
            ),
        )
        entry_id = int(cursor.lastrowid or 0)
        _audit(
            store,
            args.actor,
            "entry_log",
            "zone_entries",
            entry_id,
            zone=zone["code"],
            entrant=name,
            hygiene_done=hygiene_done,
        )
    return {
        "entry": {
            "id": entry_id,
            "zone": zone["code"],
            "kind": entrant_kind,
            "name": name,
            "origin": origin,
            "hygiene_done": hygiene_done,
            "entered_on": on.isoformat(),
        }
    }


def entry_list(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    zone = get_zone(store, args.zone)
    rows = store.all(
        "SELECT * FROM zone_entries WHERE zone_id = ?"
        " ORDER BY entered_on DESC, id DESC LIMIT 200",
        (zone["id"],),
    )
    return {
        "zone": zone["code"],
        "entries": [
            {
                "id": int(r["id"]),
                "kind": r["entrant_kind"],
                "name": r["name"],
                "origin": r["origin"],
                "hygiene_done": bool(r["hygiene_done"]),
                "entered_on": r["entered_on"],
            }
            for r in rows
        ],
        "count": len(rows),
    }


def inspect(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    pest = require_choice(args.pest, "pest", PESTS)
    method = require_choice(args.method, "method", INSPECTION_METHODS)
    checked = require_int(args.vines_checked, "vines-checked", minimum=1)
    positives = require_int(args.positives, "positives", minimum=0)
    if positives > checked:
        raise ValidationError("positives cannot exceed vines checked")
    result = require_choice(args.result, "result", INSPECTION_RESULTS)
    if result == "clear" and positives > 0:
        raise ValidationError("a clear result cannot carry positives")
    if result != "clear" and positives == 0:
        raise ValidationError(f"a {result} result needs at least one positive")
    on = on_date(args)
    quarantined = False
    with store.write(args.actor):
        zone = get_zone(store, args.zone)
        block_id = None
        block_code = None
        if args.block:
            block = get_block(store, args.block)
            block_id = int(block["id"])
            block_code = str(block["code"])
            member = store.one(
                "SELECT id FROM zone_blocks WHERE zone_id = ?" " AND block_id = ?",
                (zone["id"], block_id),
            )
            if member is None:
                raise ValidationError(
                    f"block {block_code} is not in zone {zone['code']}"
                )
        cursor = store.conn.execute(
            "INSERT INTO pest_inspections (zone_id, block_id, pest,"
            " method, vines_checked, positives, result, inspected_on,"
            " notes, actor, created_at)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                zone["id"],
                block_id,
                pest,
                method,
                checked,
                positives,
                result,
                on.isoformat(),
                optional_text(args.notes),
                args.actor,
                now_iso(),
            ),
        )
        inspection_id = int(cursor.lastrowid or 0)
        if (
            pest == "phylloxera"
            and result == "confirmed"
            and zone["status"] != "quarantined"
        ):
            _quarantine_zone(
                store,
                zone,
                "confirmed phylloxera finding",
                on,
                args.actor,
            )
            quarantined = True
        _audit(
            store,
            args.actor,
            "inspect",
            "pest_inspections",
            inspection_id,
            zone=zone["code"],
            pest=pest,
            result=result,
            positives=positives,
        )
    return {
        "inspection": {
            "id": inspection_id,
            "zone": zone["code"],
            "block": block_code,
            "pest": pest,
            "method": method,
            "vines_checked": checked,
            "positives": positives,
            "positive_percent": percent(positives, checked),
            "result": result,
            "inspected_on": on.isoformat(),
            "zone_quarantined": quarantined,
        }
    }


def material_add(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    code = require_code(args.code)
    kind = require_choice(args.kind, "kind", MATERIAL_KINDS)
    quantity = require_int(args.quantity, "quantity", minimum=1)
    source = require_text(args.source, "source")
    certificate = require_text(args.certificate_ref, "certificate-ref")
    quarantine_days = require_int(
        args.quarantine_days, "quarantine-days", minimum=0, maximum=730
    )
    on = on_date(args)
    until = on + timedelta(days=quarantine_days)
    with store.write(args.actor):
        try:
            store.conn.execute(
                "INSERT INTO plant_material (code, kind, variety,"
                " quantity, source, certificate_ref, received_on,"
                " quarantine_until, status, notes, actor, created_at)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'in_quarantine',"
                " ?, ?, ?)",
                (
                    code,
                    kind,
                    optional_text(args.variety),
                    quantity,
                    source,
                    certificate,
                    on.isoformat(),
                    until.isoformat(),
                    optional_text(args.notes),
                    args.actor,
                    now_iso(),
                ),
            )
        except sqlite3.IntegrityError as exc:
            raise conflict_or_validation(
                exc, f"plant material {code!r} already exists"
            ) from exc
        material = get_material(store, code)
        _audit(
            store,
            args.actor,
            "material_add",
            "plant_material",
            int(material["id"]),
            code=code,
            kind=kind,
        )
    return {"material": material_view(get_material(store, code), date.today())}


def material_inspect(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    result = require_choice(args.result, "result", INSPECTION_RESULTS)
    on = on_date(args)
    with store.write(args.actor):
        material = get_material(store, args.material)
        if material["status"] != "in_quarantine":
            raise TransitionError(
                f"consignment {material['code']} is {material['status']};"
                " inspection is closed"
            )
        store.conn.execute(
            "INSERT INTO material_inspections (material_id, result,"
            " inspected_on, notes, actor, created_at)"
            " VALUES (?, ?, ?, ?, ?, ?)",
            (
                material["id"],
                result,
                on.isoformat(),
                optional_text(args.notes),
                args.actor,
                now_iso(),
            ),
        )
        _audit(
            store,
            args.actor,
            "material_inspect",
            "plant_material",
            int(material["id"]),
            code=material["code"],
            result=result,
        )
    return {
        "material": material_view(get_material(store, args.material), date.today()),
        "inspection_result": result,
    }


def material_release(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    on = on_date(args)
    with store.write(args.actor):
        material = get_material(store, args.material)
        if material["status"] != "in_quarantine":
            raise TransitionError(
                f"consignment {material['code']} is {material['status']},"
                " not in quarantine"
            )
        until = date.fromisoformat(str(material["quarantine_until"]))
        if on < until:
            raise TransitionError(
                f"consignment {material['code']} serves quarantine"
                f" until {until.isoformat()}; release on"
                f" {on.isoformat()} is early"
            )
        latest = store.one(
            "SELECT result FROM material_inspections"
            " WHERE material_id = ? ORDER BY inspected_on DESC, id DESC"
            " LIMIT 1",
            (material["id"],),
        )
        if latest is None or latest["result"] != "clear":
            raise TransitionError(
                f"consignment {material['code']} needs a clear"
                " inspection before release"
            )
        store.conn.execute(
            "UPDATE plant_material SET status = 'released',"
            " released_on = ? WHERE id = ?",
            (on.isoformat(), material["id"]),
        )
        _audit(
            store,
            args.actor,
            "material_release",
            "plant_material",
            int(material["id"]),
            code=material["code"],
        )
    return {"material": material_view(get_material(store, args.material), date.today())}


def material_reject(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    status = require_choice(args.status, "status", ("rejected", "destroyed"))
    reason = require_text(args.reason, "reason")
    with store.write(args.actor):
        material = get_material(store, args.material)
        if material["status"] not in ("in_quarantine", "released"):
            raise TransitionError(
                f"consignment {material['code']} is already" f" {material['status']}"
            )
        store.conn.execute(
            "UPDATE plant_material SET status = ?,"
            " notes = CASE WHEN notes = '' THEN ?"
            " ELSE notes || '; ' || ? END WHERE id = ?",
            (status, f"{status}: {reason}", f"{status}: {reason}", material["id"]),
        )
        _audit(
            store,
            args.actor,
            "material_reject",
            "plant_material",
            int(material["id"]),
            code=material["code"],
            status=status,
            reason=reason,
        )
    return {"material": material_view(get_material(store, args.material), date.today())}


def material_list(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    today = date.today()
    rows = store.all("SELECT * FROM plant_material ORDER BY received_on, code")
    return {
        "material": [material_view(r, today) for r in rows],
        "count": len(rows),
    }


def incident_add(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    code = require_code(args.code)
    pest = require_choice(args.pest, "pest", PESTS)
    summary = require_text(args.summary, "summary", max_len=500)
    on = on_date(args)
    with store.write(args.actor):
        zone = get_zone(store, args.zone)
        try:
            store.conn.execute(
                "INSERT INTO biosecurity_incidents (code, zone_id,"
                " pest, status, reported_on, summary, actor,"
                " created_at) VALUES (?, ?, ?, 'reported', ?, ?, ?, ?)",
                (
                    code,
                    zone["id"],
                    pest,
                    on.isoformat(),
                    summary,
                    args.actor,
                    now_iso(),
                ),
            )
        except sqlite3.IntegrityError as exc:
            raise conflict_or_validation(
                exc, f"incident {code!r} already exists"
            ) from exc
        incident = get_incident(store, code)
        _audit(
            store,
            args.actor,
            "incident_add",
            "biosecurity_incidents",
            int(incident["id"]),
            code=code,
            zone=zone["code"],
            pest=pest,
        )
    return {"incident": incident_view(get_incident(store, code))}


def incident_status(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    status = require_choice(args.status, "status", INCIDENT_STATUSES)
    on = on_date(args)
    allowed = {
        "reported": ("contained", "monitoring", "eradicated"),
        "contained": ("monitoring", "eradicated"),
        "monitoring": ("contained", "eradicated"),
        "eradicated": (),
    }
    with store.write(args.actor):
        incident = get_incident(store, args.incident)
        current = str(incident["status"])
        if status != current and status not in allowed[current]:
            raise TransitionError(
                f"incident {incident['code']} is {current};"
                f" it cannot move to {status}"
            )
        closed = on.isoformat() if status == "eradicated" else None
        store.conn.execute(
            "UPDATE biosecurity_incidents SET status = ?,"
            " closed_on = ? WHERE id = ?",
            (status, closed, incident["id"]),
        )
        _audit(
            store,
            args.actor,
            "incident_status",
            "biosecurity_incidents",
            int(incident["id"]),
            code=incident["code"],
            status=status,
        )
    return {"incident": incident_view(get_incident(store, args.incident))}


def report(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    today = date.today()
    zones = store.all("SELECT * FROM biosecurity_zones ORDER BY code")
    stations = store.all(
        "SELECT s.*, z.code AS zone_code FROM hygiene_stations s"
        " JOIN biosecurity_zones z ON z.id = s.zone_id ORDER BY s.code"
    )
    overdue = [
        station_view(s, today) for s in stations if station_view(s, today)["overdue"]
    ]
    entries = store.one(
        "SELECT COUNT(*) AS total,"
        " COALESCE(SUM(hygiene_done), 0) AS with_hygiene"
        " FROM zone_entries"
    )
    total_entries = int(entries["total"]) if entries else 0
    with_hygiene = int(entries["with_hygiene"]) if entries else 0
    inspections = {
        str(r["result"]): int(r["n"])
        for r in store.all(
            "SELECT result, COUNT(*) AS n FROM pest_inspections" " GROUP BY result"
        )
    }
    material = store.all(
        "SELECT * FROM plant_material WHERE status = 'in_quarantine'"
        " ORDER BY quarantine_until"
    )
    incidents = store.all(
        "SELECT i.*, z.code AS zone_code FROM biosecurity_incidents i"
        " JOIN biosecurity_zones z ON z.id = i.zone_id"
        " WHERE i.status != 'eradicated' ORDER BY i.reported_on"
    )
    unassigned = [
        str(r["code"])
        for r in store.all(
            "SELECT b.code FROM blocks b"
            " LEFT JOIN zone_blocks zb ON zb.block_id = b.id"
            " WHERE zb.id IS NULL AND b.status = 'active'"
            " ORDER BY b.code"
        )
    ]
    return {
        "zones": [zone_view(store, z, today) for z in zones],
        "quarantined_zones": [
            str(z["code"]) for z in zones if z["status"] == "quarantined"
        ],
        "unassigned_active_blocks": unassigned,
        "overdue_stations": overdue,
        "entries_total": total_entries,
        "entries_with_hygiene_percent": percent(with_hygiene, total_entries),
        "inspections_by_result": inspections,
        "material_in_quarantine": [material_view(m, today) for m in material],
        "open_incidents": [incident_view(i) for i in incidents],
    }


def register(sub: argparse._SubParsersAction[Any]) -> None:
    bio = sub.add_parser(
        "biosecurity", help="phylloxera zones, hygiene gates, plant material"
    ).add_subparsers(dest="biosecurity_command", required=True)

    p = bio.add_parser("zone-add", help="define a biosecurity zone")
    p.add_argument("code")
    p.add_argument("--name", required=True)
    p.add_argument("--risk", default="low", choices=RISK_LEVELS)
    p.add_argument("--notes")
    p.set_defaults(handler=zone_add)

    p = bio.add_parser("zone-assign", help="put a block in a zone")
    p.add_argument("zone")
    p.add_argument("--block", required=True)
    p.set_defaults(handler=zone_assign)

    p = bio.add_parser("zone-unassign", help="take a block out of a zone")
    p.add_argument("zone")
    p.add_argument("--block", required=True)
    p.set_defaults(handler=zone_unassign)

    p = bio.add_parser("zone-quarantine", help="quarantine a zone")
    p.add_argument("zone")
    p.add_argument("--reason", required=True)
    p.add_argument("--on")
    p.set_defaults(handler=zone_quarantine)

    p = bio.add_parser("zone-lift", help="lift quarantine after clear inspection")
    p.add_argument("zone")
    p.add_argument("--on")
    p.set_defaults(handler=zone_lift)

    p = bio.add_parser("zone-list", help="list zones")
    p.set_defaults(handler=zone_list)

    p = bio.add_parser("station-add", help="add a hygiene station")
    p.add_argument("code")
    p.add_argument("--zone", required=True)
    p.add_argument("--kind", required=True, choices=STATION_KINDS)
    p.add_argument("--service-interval-days", type=int, default=14)
    p.add_argument("--notes")
    p.set_defaults(handler=station_add)

    p = bio.add_parser("station-service", help="record station servicing")
    p.add_argument("station")
    p.add_argument("--on")
    p.add_argument("--notes")
    p.set_defaults(handler=station_service)

    p = bio.add_parser("station-list", help="list hygiene stations")
    p.set_defaults(handler=station_list)

    p = bio.add_parser("entry-log", help="log an entry into a zone")
    p.add_argument("--zone", required=True)
    p.add_argument("--kind", required=True, choices=ENTRANT_KINDS)
    p.add_argument("--name", required=True)
    p.add_argument("--origin", default="estate", choices=ORIGINS)
    p.add_argument("--hygiene-done", action="store_true")
    p.add_argument("--on")
    p.add_argument("--notes")
    p.set_defaults(handler=entry_log)

    p = bio.add_parser("entry-list", help="entries into a zone")
    p.add_argument("zone")
    p.set_defaults(handler=entry_list)

    p = bio.add_parser("inspect", help="record a pest inspection")
    p.add_argument("--zone", required=True)
    p.add_argument("--block")
    p.add_argument("--pest", required=True, choices=PESTS)
    p.add_argument("--method", default="visual", choices=INSPECTION_METHODS)
    p.add_argument("--vines-checked", type=int, required=True)
    p.add_argument("--positives", type=int, default=0)
    p.add_argument("--result", default="clear", choices=INSPECTION_RESULTS)
    p.add_argument("--on")
    p.add_argument("--notes")
    p.set_defaults(handler=inspect)

    p = bio.add_parser("material-add", help="receive plant material")
    p.add_argument("code")
    p.add_argument("--kind", required=True, choices=MATERIAL_KINDS)
    p.add_argument("--variety")
    p.add_argument("--quantity", type=int, required=True)
    p.add_argument("--source", required=True)
    p.add_argument("--certificate-ref", required=True)
    p.add_argument("--quarantine-days", type=int, default=DEFAULT_QUARANTINE_DAYS)
    p.add_argument("--on")
    p.add_argument("--notes")
    p.set_defaults(handler=material_add)

    p = bio.add_parser("material-inspect", help="inspect a consignment")
    p.add_argument("material")
    p.add_argument("--result", required=True, choices=INSPECTION_RESULTS)
    p.add_argument("--on")
    p.add_argument("--notes")
    p.set_defaults(handler=material_inspect)

    p = bio.add_parser("material-release", help="release from quarantine")
    p.add_argument("material")
    p.add_argument("--on")
    p.set_defaults(handler=material_release)

    p = bio.add_parser("material-reject", help="reject or destroy a consignment")
    p.add_argument("material")
    p.add_argument("--status", default="rejected", choices=("rejected", "destroyed"))
    p.add_argument("--reason", required=True)
    p.set_defaults(handler=material_reject)

    p = bio.add_parser("material-list", help="list consignments")
    p.set_defaults(handler=material_list)

    p = bio.add_parser("incident-add", help="report an outbreak incident")
    p.add_argument("code")
    p.add_argument("--zone", required=True)
    p.add_argument("--pest", required=True, choices=PESTS)
    p.add_argument("--summary", required=True)
    p.add_argument("--on")
    p.set_defaults(handler=incident_add)

    p = bio.add_parser("incident-status", help="move an incident")
    p.add_argument("incident")
    p.add_argument("--status", required=True, choices=INCIDENT_STATUSES)
    p.add_argument("--on")
    p.set_defaults(handler=incident_status)

    p = bio.add_parser("report", help="zones, gates and quarantine picture")
    p.set_defaults(handler=report)
