"""Distillery: marc, stills, cuts, spirit lots and proofing.

Nothing pressed leaves the estate wasted: pomace and lees are
distilled into marc spirit, and the bookkeeping has to respect
both the physics and the excise rules:

* a still is a pot or column of a stated charge capacity; it runs
  only while ``active`` -- a still in maintenance or retired takes
  no charge, and retirement is terminal;
* marc lots arrive as pomace, lees or surplus wine with a weighed
  quantity; a run draws its charge out of one lot, never more
  than the lot still holds, and the lot is ``spent`` when the last
  of it has been charged;
* a run is started, then completed with its three cuts -- heads,
  hearts and tails -- or aborted, which returns the charge to the
  lot. Hearts yield is sanity-checked against the charge (marc
  gives roughly 8-12 litres per 100 kg; the cap is generous but
  catches a misplaced decimal), and hearts strength must sit in
  the range a still actually produces;
* hearts become exactly one spirit lot. From there the lot is
  proofed down with water -- the new strength is derived from
  alcohol conservation, never asserted -- drawn for samples or
  recorded losses, and finally bottled, where the legal minimum
  strength for the spirit kind is enforced (grappa and marc
  spirit 37.5% ABV, brandy 36%);
* the report speaks excise: litres of pure alcohol (LPA) on hand
  by kind and status, marc still waiting, and hearts yield per
  100 kg of charge across completed runs.
"""

from __future__ import annotations

import argparse
import sqlite3
from datetime import date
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
    format_scaled,
    now_iso,
    optional_text,
    parse_scaled,
    percent,
    require_choice,
    require_code,
    require_int,
    require_text,
)

STILL_KINDS = ("pot", "column")
STILL_MATERIALS = ("copper", "stainless", "copper_stainless")
STILL_STATUSES = ("active", "maintenance", "retired")
MARC_SOURCES = ("pomace", "lees", "wine")
MARC_STATUSES = ("stored", "fermenting", "ready", "spent", "discarded")
RUN_STATUSES = ("running", "completed", "aborted")
SPIRIT_KINDS = ("grappa", "marc_spirit", "brandy", "eau_de_vie")
SPIRIT_STATUSES = ("resting", "ageing", "bottled", "sold_bulk", "exhausted")
DRAW_KINDS = ("sample", "loss", "bulk_sale")
# Legal minimum bottling strength, ABV x10.
MIN_BOTTLING_ABV = {
    "grappa": 375,
    "marc_spirit": 375,
    "brandy": 360,
    "eau_de_vie": 375,
}
# Hearts above this many millilitres per kilogram of charge is a
# data-entry error, not a generous still.
MAX_HEARTS_ML_PER_KG = 250
KG_SCALE = 100
ABV_SCALE = 10

_audit = entity_auditor("distillery")


def get_still(store: Store, ref: str) -> sqlite3.Row:
    row = store.one(
        "SELECT * FROM stills WHERE code = ? COLLATE NOCASE OR id = ?",
        (ref, int(ref) if ref.isdigit() else -1),
    )
    if row is None:
        raise NotFoundError(f"no still {ref!r}")
    return row


def get_marc(store: Store, ref: str) -> sqlite3.Row:
    row = store.one(
        "SELECT * FROM marc_lots WHERE code = ? COLLATE NOCASE OR id = ?",
        (ref, int(ref) if ref.isdigit() else -1),
    )
    if row is None:
        raise NotFoundError(f"no marc lot {ref!r}")
    return row


def get_run(store: Store, ref: str) -> sqlite3.Row:
    row = store.one(
        "SELECT r.*, s.code AS still_code, m.code AS marc_code"
        " FROM distillation_runs r"
        " JOIN stills s ON s.id = r.still_id"
        " JOIN marc_lots m ON m.id = r.marc_lot_id"
        " WHERE r.code = ? COLLATE NOCASE OR r.id = ?",
        (ref, int(ref) if ref.isdigit() else -1),
    )
    if row is None:
        raise NotFoundError(f"no distillation run {ref!r}")
    return row


def get_spirit(store: Store, ref: str) -> sqlite3.Row:
    row = store.one(
        "SELECT sp.*, r.code AS run_code FROM spirit_lots sp"
        " JOIN distillation_runs r ON r.id = sp.run_id"
        " WHERE sp.code = ? COLLATE NOCASE OR sp.id = ?",
        (ref, int(ref) if ref.isdigit() else -1),
    )
    if row is None:
        raise NotFoundError(f"no spirit lot {ref!r}")
    return row


def _lpa_ml(volume_ml: int, abv_scaled: int) -> int:
    """Millilitres of pure alcohol in a volume at a strength."""
    return volume_ml * abv_scaled // (100 * ABV_SCALE)


def still_view(still: sqlite3.Row) -> dict[str, Any]:
    return {
        "id": int(still["id"]),
        "code": still["code"],
        "name": still["name"],
        "kind": still["kind"],
        "material": still["material"],
        "capacity_l": litres(int(still["capacity_ml"])),
        "status": still["status"],
        "notes": still["notes"],
    }


def marc_view(marc: sqlite3.Row) -> dict[str, Any]:
    return {
        "id": int(marc["id"]),
        "code": marc["code"],
        "source": marc["source"],
        "variety": marc["variety"],
        "vintage_year": int(marc["vintage_year"]),
        "received_on": marc["received_on"],
        "kg_received": format_scaled(int(marc["kg_received_scaled"]), KG_SCALE),
        "kg_remaining": format_scaled(int(marc["kg_remaining_scaled"]), KG_SCALE),
        "status": marc["status"],
        "notes": marc["notes"],
    }


def run_view(run: sqlite3.Row) -> dict[str, Any]:
    charge_kg = int(run["charge_kg_scaled"])
    hearts_ml = run["hearts_ml"]
    return {
        "id": int(run["id"]),
        "code": run["code"],
        "still": run["still_code"],
        "marc_lot": run["marc_code"],
        "status": run["status"],
        "started_on": run["started_on"],
        "completed_on": run["completed_on"],
        "charge_kg": format_scaled(charge_kg, KG_SCALE),
        "heads_l": litres(int(run["heads_ml"]))
        if run["heads_ml"] is not None
        else None,
        "hearts_l": litres(int(hearts_ml)) if hearts_ml is not None else None,
        "tails_l": litres(int(run["tails_ml"]))
        if run["tails_ml"] is not None
        else None,
        "hearts_abv": (
            format_scaled(int(run["hearts_abv_scaled"]), ABV_SCALE)
            if run["hearts_abv_scaled"] is not None
            else None
        ),
        "hearts_l_per_100kg": (
            format_scaled(int(hearts_ml) * KG_SCALE * 100 // charge_kg // 10, 100)
            if hearts_ml is not None and charge_kg
            else None
        ),
        "notes": run["notes"],
    }


def spirit_view(spirit: sqlite3.Row) -> dict[str, Any]:
    volume_ml = int(spirit["volume_ml"])
    abv = int(spirit["abv_scaled"])
    return {
        "id": int(spirit["id"]),
        "code": spirit["code"],
        "run": spirit["run_code"],
        "kind": spirit["kind"],
        "status": spirit["status"],
        "volume_l": litres(volume_ml),
        "abv": format_scaled(abv, ABV_SCALE),
        "lpa_l": litres(_lpa_ml(volume_ml, abv)),
        "min_bottling_abv": format_scaled(
            MIN_BOTTLING_ABV[str(spirit["kind"])], ABV_SCALE
        ),
        "bottlable": abv >= MIN_BOTTLING_ABV[str(spirit["kind"])],
        "vessel": spirit["vessel"],
        "created_on": spirit["created_on"],
        "notes": spirit["notes"],
    }


def still_add(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    code = require_code(args.code)
    name = require_text(args.name, "name")
    kind = require_choice(args.kind, "kind", STILL_KINDS)
    material = require_choice(args.material, "material", STILL_MATERIALS)
    capacity_ml = parse_litres(args.capacity_l, "capacity-l")
    if capacity_ml <= 0:
        raise ValidationError("capacity-l must be positive")
    with store.write(args.actor):
        try:
            store.conn.execute(
                "INSERT INTO stills (code, name, kind, material,"
                " capacity_ml, status, notes, actor, created_at)"
                " VALUES (?, ?, ?, ?, ?, 'active', ?, ?, ?)",
                (
                    code,
                    name,
                    kind,
                    material,
                    capacity_ml,
                    optional_text(args.notes),
                    args.actor,
                    now_iso(),
                ),
            )
        except sqlite3.IntegrityError as exc:
            raise conflict_or_validation(exc, f"still {code!r} already exists") from exc
        still = get_still(store, code)
        _audit(store, args.actor, "still_add", "stills", int(still["id"]), code=code)
    return {"still": still_view(get_still(store, code))}


def still_status(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    status = require_choice(args.status, "status", STILL_STATUSES)
    with store.write(args.actor):
        still = get_still(store, args.still)
        if still["status"] == "retired" and status != "retired":
            raise TransitionError(f"still {still['code']} is retired; that is terminal")
        if status != still["status"]:
            running = store.one(
                "SELECT id FROM distillation_runs WHERE still_id = ?"
                " AND status = 'running' LIMIT 1",
                (still["id"],),
            )
            if running is not None:
                raise TransitionError(
                    f"still {still['code']} has a run in progress;"
                    " finish or abort it first"
                )
            store.conn.execute(
                "UPDATE stills SET status = ? WHERE id = ?", (status, still["id"])
            )
            _audit(
                store,
                args.actor,
                "still_status",
                "stills",
                int(still["id"]),
                code=still["code"],
                status=status,
            )
    return {"still": still_view(get_still(store, args.still))}


def still_list(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    rows = store.all("SELECT * FROM stills ORDER BY code")
    return {"stills": [still_view(r) for r in rows], "count": len(rows)}


def marc_add(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    code = require_code(args.code)
    source = require_choice(args.source, "source", MARC_SOURCES)
    vintage = require_int(args.vintage_year, "vintage-year", minimum=1900, maximum=2100)
    kg = parse_scaled(args.kg, "kg", KG_SCALE, minimum=1)
    on = on_date(args)
    with store.write(args.actor):
        try:
            store.conn.execute(
                "INSERT INTO marc_lots (code, source, variety,"
                " vintage_year, received_on, kg_received_scaled,"
                " kg_remaining_scaled, status, notes, actor, created_at)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, 'stored', ?, ?, ?)",
                (
                    code,
                    source,
                    optional_text(args.variety),
                    vintage,
                    on.isoformat(),
                    kg,
                    kg,
                    optional_text(args.notes),
                    args.actor,
                    now_iso(),
                ),
            )
        except sqlite3.IntegrityError as exc:
            raise conflict_or_validation(
                exc, f"marc lot {code!r} already exists"
            ) from exc
        marc = get_marc(store, code)
        _audit(store, args.actor, "marc_add", "marc_lots", int(marc["id"]), code=code)
    return {"marc_lot": marc_view(get_marc(store, code))}


def marc_status(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    status = require_choice(
        args.status, "status", ("stored", "fermenting", "ready", "discarded")
    )
    with store.write(args.actor):
        marc = get_marc(store, args.marc)
        if marc["status"] in ("spent", "discarded"):
            raise TransitionError(
                f"marc lot {marc['code']} is {marc['status']}; it cannot move"
            )
        store.conn.execute(
            "UPDATE marc_lots SET status = ? WHERE id = ?", (status, marc["id"])
        )
        _audit(
            store,
            args.actor,
            "marc_status",
            "marc_lots",
            int(marc["id"]),
            code=marc["code"],
            status=status,
        )
    return {"marc_lot": marc_view(get_marc(store, args.marc))}


def marc_list(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    rows = store.all("SELECT * FROM marc_lots ORDER BY received_on, code")
    return {"marc_lots": [marc_view(r) for r in rows], "count": len(rows)}


def run_start(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    code = require_code(args.code)
    charge = parse_scaled(args.charge_kg, "charge-kg", KG_SCALE, minimum=1)
    on = on_date(args)
    with store.write(args.actor):
        still = get_still(store, args.still)
        if still["status"] != "active":
            raise TransitionError(
                f"still {still['code']} is {still['status']}; it takes no charge"
            )
        busy = store.one(
            "SELECT code FROM distillation_runs WHERE still_id = ?"
            " AND status = 'running' LIMIT 1",
            (still["id"],),
        )
        if busy is not None:
            raise TransitionError(
                f"still {still['code']} already has run {busy['code']} in progress"
            )
        marc = get_marc(store, args.marc)
        if marc["status"] in ("spent", "discarded"):
            raise TransitionError(
                f"marc lot {marc['code']} is {marc['status']}; nothing to distil"
            )
        if charge > int(marc["kg_remaining_scaled"]):
            raise InsufficientError(
                f"charge {format_scaled(charge, KG_SCALE)} kg exceeds the"
                f" {format_scaled(int(marc['kg_remaining_scaled']), KG_SCALE)} kg"
                f" left in marc lot {marc['code']}"
            )
        remaining = int(marc["kg_remaining_scaled"]) - charge
        try:
            store.conn.execute(
                "INSERT INTO distillation_runs (code, still_id,"
                " marc_lot_id, status, started_on, charge_kg_scaled,"
                " notes, actor, created_at)"
                " VALUES (?, ?, ?, 'running', ?, ?, ?, ?, ?)",
                (
                    code,
                    still["id"],
                    marc["id"],
                    on.isoformat(),
                    charge,
                    optional_text(args.notes),
                    args.actor,
                    now_iso(),
                ),
            )
        except sqlite3.IntegrityError as exc:
            raise conflict_or_validation(exc, f"run {code!r} already exists") from exc
        store.conn.execute(
            "UPDATE marc_lots SET kg_remaining_scaled = ?,"
            " status = CASE WHEN ? = 0 THEN 'spent' ELSE status END"
            " WHERE id = ?",
            (remaining, remaining, marc["id"]),
        )
        run = get_run(store, code)
        _audit(
            store,
            args.actor,
            "run_start",
            "distillation_runs",
            int(run["id"]),
            code=code,
            still=still["code"],
            marc=marc["code"],
            charge_kg=format_scaled(charge, KG_SCALE),
        )
    return {"run": run_view(get_run(store, code))}


def run_complete(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    heads_ml = parse_litres(args.heads_l, "heads-l")
    hearts_ml = parse_litres(args.hearts_l, "hearts-l")
    tails_ml = parse_litres(args.tails_l, "tails-l")
    hearts_abv = parse_scaled(args.hearts_abv, "hearts-abv", ABV_SCALE, minimum=1)
    on = on_date(args)
    if hearts_ml <= 0:
        raise ValidationError("hearts-l must be positive")
    if not 400 <= hearts_abv <= 850:
        raise ValidationError("hearts-abv must sit between 40 and 85 percent")
    with store.write(args.actor):
        run = get_run(store, args.run)
        if run["status"] != "running":
            raise TransitionError(f"run {run['code']} is {run['status']}, not running")
        if on < date.fromisoformat(str(run["started_on"])):
            raise ValidationError("completion date is before the run started")
        charge_kg = int(run["charge_kg_scaled"]) / KG_SCALE
        if hearts_ml > charge_kg * MAX_HEARTS_ML_PER_KG:
            raise ValidationError(
                f"hearts {litres(hearts_ml)} L from"
                f" {format_scaled(int(run['charge_kg_scaled']), KG_SCALE)} kg"
                " of marc is beyond any still; check the figures"
            )
        store.conn.execute(
            "UPDATE distillation_runs SET status = 'completed',"
            " completed_on = ?, heads_ml = ?, hearts_ml = ?,"
            " tails_ml = ?, hearts_abv_scaled = ? WHERE id = ?",
            (on.isoformat(), heads_ml, hearts_ml, tails_ml, hearts_abv, run["id"]),
        )
        _audit(
            store,
            args.actor,
            "run_complete",
            "distillation_runs",
            int(run["id"]),
            code=run["code"],
            hearts_l=litres(hearts_ml),
            hearts_abv=format_scaled(hearts_abv, ABV_SCALE),
        )
    return {"run": run_view(get_run(store, args.run))}


def run_abort(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    reason = require_text(args.reason, "reason")
    with store.write(args.actor):
        run = get_run(store, args.run)
        if run["status"] != "running":
            raise TransitionError(f"run {run['code']} is {run['status']}, not running")
        marc = get_marc(store, str(run["marc_lot_id"]))
        remaining = int(marc["kg_remaining_scaled"]) + int(run["charge_kg_scaled"])
        status = "ready" if marc["status"] == "spent" else str(marc["status"])
        store.conn.execute(
            "UPDATE marc_lots SET kg_remaining_scaled = ?, status = ? WHERE id = ?",
            (remaining, status, marc["id"]),
        )
        store.conn.execute(
            "UPDATE distillation_runs SET status = 'aborted',"
            " notes = CASE WHEN notes = '' THEN ?"
            " ELSE notes || '; aborted: ' || ? END WHERE id = ?",
            (f"aborted: {reason}", reason, run["id"]),
        )
        _audit(
            store,
            args.actor,
            "run_abort",
            "distillation_runs",
            int(run["id"]),
            code=run["code"],
            reason=reason,
        )
    return {"run": run_view(get_run(store, args.run))}


def run_list(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    rows = store.all(
        "SELECT r.*, s.code AS still_code, m.code AS marc_code"
        " FROM distillation_runs r"
        " JOIN stills s ON s.id = r.still_id"
        " JOIN marc_lots m ON m.id = r.marc_lot_id"
        " ORDER BY r.started_on, r.code"
    )
    return {"runs": [run_view(r) for r in rows], "count": len(rows)}


def spirit_create(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    code = require_code(args.code)
    kind = require_choice(args.kind, "kind", SPIRIT_KINDS)
    on = on_date(args)
    with store.write(args.actor):
        run = get_run(store, args.run)
        if run["status"] != "completed":
            raise TransitionError(
                f"run {run['code']} is {run['status']}; only completed"
                " runs yield a spirit lot"
            )
        existing = store.one(
            "SELECT code FROM spirit_lots WHERE run_id = ?", (run["id"],)
        )
        if existing is not None:
            raise TransitionError(
                f"run {run['code']} already yielded spirit lot {existing['code']}"
            )
        try:
            store.conn.execute(
                "INSERT INTO spirit_lots (code, run_id, kind, status,"
                " volume_ml, abv_scaled, vessel, created_on, notes,"
                " actor, created_at)"
                " VALUES (?, ?, ?, 'resting', ?, ?, ?, ?, ?, ?, ?)",
                (
                    code,
                    run["id"],
                    kind,
                    int(run["hearts_ml"]),
                    int(run["hearts_abv_scaled"]),
                    optional_text(args.vessel),
                    on.isoformat(),
                    optional_text(args.notes),
                    args.actor,
                    now_iso(),
                ),
            )
        except sqlite3.IntegrityError as exc:
            raise conflict_or_validation(
                exc, f"spirit lot {code!r} already exists"
            ) from exc
        spirit = get_spirit(store, code)
        _audit(
            store,
            args.actor,
            "spirit_create",
            "spirit_lots",
            int(spirit["id"]),
            code=code,
            run=run["code"],
            kind=kind,
        )
    return {"spirit_lot": spirit_view(get_spirit(store, code))}


def _require_drawable(spirit: sqlite3.Row, what: str) -> None:
    if spirit["status"] in ("bottled", "sold_bulk", "exhausted"):
        raise TransitionError(
            f"spirit lot {spirit['code']} is {spirit['status']}; {what} is closed"
        )


def _record_movement(
    store: Store,
    spirit: sqlite3.Row,
    kind: str,
    volume_delta_ml: int,
    abv_after: int,
    on: date,
    actor: str,
    notes: str,
) -> None:
    store.conn.execute(
        "INSERT INTO spirit_movements (spirit_lot_id, kind,"
        " volume_delta_ml, abv_after_scaled, moved_on, notes, actor,"
        " created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
        (
            spirit["id"],
            kind,
            volume_delta_ml,
            abv_after,
            on.isoformat(),
            notes,
            actor,
            now_iso(),
        ),
    )


def spirit_dilute(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    water_ml = parse_litres(args.water_l, "water-l")
    if water_ml <= 0:
        raise ValidationError("water-l must be positive")
    on = on_date(args)
    with store.write(args.actor):
        spirit = get_spirit(store, args.spirit)
        _require_drawable(spirit, "dilution")
        volume_ml = int(spirit["volume_ml"])
        abv = int(spirit["abv_scaled"])
        new_volume = volume_ml + water_ml
        # Alcohol is conserved; the new strength is derived, and
        # rounded down so the book never overstates strength.
        new_abv = volume_ml * abv // new_volume
        if new_abv <= 0:
            raise ValidationError("that much water leaves no spirit worth naming")
        store.conn.execute(
            "UPDATE spirit_lots SET volume_ml = ?, abv_scaled = ? WHERE id = ?",
            (new_volume, new_abv, spirit["id"]),
        )
        _record_movement(
            store,
            spirit,
            "dilution",
            water_ml,
            new_abv,
            on,
            args.actor,
            optional_text(args.notes),
        )
        _audit(
            store,
            args.actor,
            "spirit_dilute",
            "spirit_lots",
            int(spirit["id"]),
            code=spirit["code"],
            water_l=litres(water_ml),
            abv=format_scaled(new_abv, ABV_SCALE),
        )
    return {"spirit_lot": spirit_view(get_spirit(store, args.spirit))}


def spirit_draw(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    kind = require_choice(args.kind, "kind", DRAW_KINDS)
    volume_ml = parse_litres(args.volume_l, "volume-l")
    if volume_ml <= 0:
        raise ValidationError("volume-l must be positive")
    on = on_date(args)
    with store.write(args.actor):
        spirit = get_spirit(store, args.spirit)
        _require_drawable(spirit, "drawing")
        remaining = int(spirit["volume_ml"]) - volume_ml
        if remaining < 0:
            raise InsufficientError(
                f"drawing {litres(volume_ml)} L exceeds the"
                f" {litres(int(spirit['volume_ml']))} L in lot {spirit['code']}"
            )
        status = str(spirit["status"])
        if remaining == 0:
            status = "sold_bulk" if kind == "bulk_sale" else "exhausted"
        store.conn.execute(
            "UPDATE spirit_lots SET volume_ml = ?, status = ? WHERE id = ?",
            (remaining, status, spirit["id"]),
        )
        _record_movement(
            store,
            spirit,
            kind,
            -volume_ml,
            int(spirit["abv_scaled"]),
            on,
            args.actor,
            optional_text(args.notes),
        )
        _audit(
            store,
            args.actor,
            "spirit_draw",
            "spirit_lots",
            int(spirit["id"]),
            code=spirit["code"],
            kind=kind,
            volume_l=litres(volume_ml),
        )
    return {"spirit_lot": spirit_view(get_spirit(store, args.spirit))}


def spirit_age(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    vessel = require_text(args.vessel, "vessel")
    on = on_date(args)
    with store.write(args.actor):
        spirit = get_spirit(store, args.spirit)
        if spirit["status"] != "resting":
            raise TransitionError(
                f"spirit lot {spirit['code']} is {spirit['status']};"
                " only a resting lot goes to barrel"
            )
        store.conn.execute(
            "UPDATE spirit_lots SET status = 'ageing', vessel = ? WHERE id = ?",
            (vessel, spirit["id"]),
        )
        _record_movement(
            store,
            spirit,
            "to_barrel",
            0,
            int(spirit["abv_scaled"]),
            on,
            args.actor,
            vessel,
        )
        _audit(
            store,
            args.actor,
            "spirit_age",
            "spirit_lots",
            int(spirit["id"]),
            code=spirit["code"],
            vessel=vessel,
        )
    return {"spirit_lot": spirit_view(get_spirit(store, args.spirit))}


def spirit_bottle(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    bottles = require_int(args.bottles, "bottles", minimum=1)
    bottle_ml = require_int(args.bottle_ml, "bottle-ml", minimum=50, maximum=3000)
    on = on_date(args)
    needed_ml = bottles * bottle_ml
    with store.write(args.actor):
        spirit = get_spirit(store, args.spirit)
        _require_drawable(spirit, "bottling")
        minimum = MIN_BOTTLING_ABV[str(spirit["kind"])]
        if int(spirit["abv_scaled"]) < minimum:
            raise TransitionError(
                f"{spirit['kind']} may not be bottled below"
                f" {format_scaled(minimum, ABV_SCALE)}% ABV; lot"
                f" {spirit['code']} is at"
                f" {format_scaled(int(spirit['abv_scaled']), ABV_SCALE)}%"
            )
        remaining = int(spirit["volume_ml"]) - needed_ml
        if remaining < 0:
            raise InsufficientError(
                f"{bottles} x {bottle_ml} ml needs {litres(needed_ml)} L;"
                f" lot {spirit['code']} holds"
                f" {litres(int(spirit['volume_ml']))} L"
            )
        status = "bottled" if remaining == 0 else str(spirit["status"])
        store.conn.execute(
            "UPDATE spirit_lots SET volume_ml = ?, status = ? WHERE id = ?",
            (remaining, status, spirit["id"]),
        )
        _record_movement(
            store,
            spirit,
            "bottling",
            -needed_ml,
            int(spirit["abv_scaled"]),
            on,
            args.actor,
            f"{bottles} x {bottle_ml} ml",
        )
        _audit(
            store,
            args.actor,
            "spirit_bottle",
            "spirit_lots",
            int(spirit["id"]),
            code=spirit["code"],
            bottles=bottles,
            bottle_ml=bottle_ml,
        )
    view = spirit_view(get_spirit(store, args.spirit))
    return {"spirit_lot": view, "bottles": bottles, "bottle_ml": bottle_ml}


def spirit_show(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    spirit = get_spirit(store, args.spirit)
    movements = store.all(
        "SELECT * FROM spirit_movements WHERE spirit_lot_id = ?"
        " ORDER BY moved_on, id",
        (spirit["id"],),
    )
    return {
        "spirit_lot": spirit_view(spirit),
        "movements": [
            {
                "kind": m["kind"],
                "volume_delta_l": litres(int(m["volume_delta_ml"])),
                "abv_after": format_scaled(int(m["abv_after_scaled"]), ABV_SCALE),
                "moved_on": m["moved_on"],
                "notes": m["notes"],
            }
            for m in movements
        ],
    }


def spirit_list(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    rows = store.all(
        "SELECT sp.*, r.code AS run_code FROM spirit_lots sp"
        " JOIN distillation_runs r ON r.id = sp.run_id"
        " ORDER BY sp.created_on, sp.code"
    )
    return {"spirit_lots": [spirit_view(r) for r in rows], "count": len(rows)}


def report(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    stills = store.all("SELECT * FROM stills ORDER BY code")
    marc_by_status: dict[str, dict[str, Any]] = {}
    for row in store.all(
        "SELECT status, COUNT(*) AS lots,"
        " COALESCE(SUM(kg_remaining_scaled), 0) AS kg"
        " FROM marc_lots GROUP BY status"
    ):
        marc_by_status[str(row["status"])] = {
            "lots": int(row["lots"]),
            "kg_remaining": format_scaled(int(row["kg"]), KG_SCALE),
        }
    runs = store.all(
        "SELECT status, COUNT(*) AS runs,"
        " COALESCE(SUM(charge_kg_scaled), 0) AS charge,"
        " COALESCE(SUM(hearts_ml), 0) AS hearts"
        " FROM distillation_runs GROUP BY status"
    )
    run_summary = {
        str(r["status"]): {
            "runs": int(r["runs"]),
            "charge_kg": format_scaled(int(r["charge"]), KG_SCALE),
            "hearts_l": litres(int(r["hearts"])),
        }
        for r in runs
    }
    completed = next((r for r in runs if r["status"] == "completed"), None)
    yield_per_100kg = None
    if completed is not None and int(completed["charge"]) > 0:
        yield_per_100kg = format_scaled(
            int(completed["hearts"]) * KG_SCALE * 100 // int(completed["charge"]) // 10,
            100,
        )
    spirits = store.all(
        "SELECT sp.*, r.code AS run_code FROM spirit_lots sp"
        " JOIN distillation_runs r ON r.id = sp.run_id"
    )
    by_kind: dict[str, dict[str, int]] = {}
    total_lpa_ml = 0
    for spirit in spirits:
        if spirit["status"] in ("bottled", "sold_bulk", "exhausted"):
            continue
        bucket = by_kind.setdefault(
            str(spirit["kind"]), {"lots": 0, "volume_ml": 0, "lpa_ml": 0}
        )
        bucket["lots"] += 1
        bucket["volume_ml"] += int(spirit["volume_ml"])
        lpa = _lpa_ml(int(spirit["volume_ml"]), int(spirit["abv_scaled"]))
        bucket["lpa_ml"] += lpa
        total_lpa_ml += lpa
    return {
        "stills": [still_view(s) for s in stills],
        "marc_by_status": marc_by_status,
        "runs_by_status": run_summary,
        "hearts_l_per_100kg": yield_per_100kg,
        "spirit_on_hand_by_kind": {
            kind: {
                "lots": b["lots"],
                "volume_l": litres(b["volume_ml"]),
                "lpa_l": litres(b["lpa_ml"]),
            }
            for kind, b in sorted(by_kind.items())
        },
        "total_lpa_l": litres(total_lpa_ml),
        "bottlable_lots": [
            str(s["code"])
            for s in spirits
            if s["status"] in ("resting", "ageing")
            and int(s["abv_scaled"]) >= MIN_BOTTLING_ABV[str(s["kind"])]
        ],
        "below_minimum_lots": [
            str(s["code"])
            for s in spirits
            if s["status"] in ("resting", "ageing")
            and int(s["abv_scaled"]) < MIN_BOTTLING_ABV[str(s["kind"])]
        ],
        "marc_waiting_percent": percent(
            sum(
                int(r["kg"])
                for r in store.all(
                    "SELECT COALESCE(SUM(kg_remaining_scaled), 0) AS kg"
                    " FROM marc_lots WHERE status IN"
                    " ('stored', 'fermenting', 'ready')"
                )
            ),
            int(
                store.scalar(
                    "SELECT COALESCE(SUM(kg_received_scaled), 0)" " FROM marc_lots"
                )
                or 0
            ),
        ),
    }


def register(sub: argparse._SubParsersAction[Any]) -> None:
    distillery = sub.add_parser(
        "distillery", help="marc distillation, spirit lots and proofing"
    ).add_subparsers(dest="distillery_command", required=True)

    p = distillery.add_parser("still-add", help="register a still")
    p.add_argument("code")
    p.add_argument("--name", required=True)
    p.add_argument("--kind", required=True, choices=STILL_KINDS)
    p.add_argument("--material", default="copper", choices=STILL_MATERIALS)
    p.add_argument("--capacity-l", required=True)
    p.add_argument("--notes")
    p.set_defaults(handler=still_add)

    p = distillery.add_parser("still-status", help="move a still's status")
    p.add_argument("still")
    p.add_argument("--status", required=True, choices=STILL_STATUSES)
    p.set_defaults(handler=still_status)

    p = distillery.add_parser("still-list", help="list stills")
    p.set_defaults(handler=still_list)

    p = distillery.add_parser("marc-add", help="record a marc lot")
    p.add_argument("code")
    p.add_argument("--source", required=True, choices=MARC_SOURCES)
    p.add_argument("--variety")
    p.add_argument("--vintage-year", type=int, required=True)
    p.add_argument("--kg", required=True)
    p.add_argument("--on")
    p.add_argument("--notes")
    p.set_defaults(handler=marc_add)

    p = distillery.add_parser("marc-status", help="move a marc lot's status")
    p.add_argument("marc")
    p.add_argument(
        "--status",
        required=True,
        choices=("stored", "fermenting", "ready", "discarded"),
    )
    p.set_defaults(handler=marc_status)

    p = distillery.add_parser("marc-list", help="list marc lots")
    p.set_defaults(handler=marc_list)

    p = distillery.add_parser("run-start", help="charge a still")
    p.add_argument("code")
    p.add_argument("--still", required=True)
    p.add_argument("--marc", required=True)
    p.add_argument("--charge-kg", required=True)
    p.add_argument("--on")
    p.add_argument("--notes")
    p.set_defaults(handler=run_start)

    p = distillery.add_parser("run-complete", help="record the cuts")
    p.add_argument("run")
    p.add_argument("--heads-l", required=True)
    p.add_argument("--hearts-l", required=True)
    p.add_argument("--tails-l", required=True)
    p.add_argument("--hearts-abv", required=True)
    p.add_argument("--on")
    p.set_defaults(handler=run_complete)

    p = distillery.add_parser("run-abort", help="abort a run, charge returns")
    p.add_argument("run")
    p.add_argument("--reason", required=True)
    p.set_defaults(handler=run_abort)

    p = distillery.add_parser("run-list", help="list distillation runs")
    p.set_defaults(handler=run_list)

    p = distillery.add_parser("spirit-create", help="hearts become a spirit lot")
    p.add_argument("code")
    p.add_argument("--run", required=True)
    p.add_argument("--kind", required=True, choices=SPIRIT_KINDS)
    p.add_argument("--vessel")
    p.add_argument("--on")
    p.add_argument("--notes")
    p.set_defaults(handler=spirit_create)

    p = distillery.add_parser("spirit-dilute", help="proof down with water")
    p.add_argument("spirit")
    p.add_argument("--water-l", required=True)
    p.add_argument("--on")
    p.add_argument("--notes")
    p.set_defaults(handler=spirit_dilute)

    p = distillery.add_parser("spirit-draw", help="sample, loss or bulk sale")
    p.add_argument("spirit")
    p.add_argument("--kind", required=True, choices=DRAW_KINDS)
    p.add_argument("--volume-l", required=True)
    p.add_argument("--on")
    p.add_argument("--notes")
    p.set_defaults(handler=spirit_draw)

    p = distillery.add_parser("spirit-age", help="send a resting lot to barrel")
    p.add_argument("spirit")
    p.add_argument("--vessel", required=True)
    p.add_argument("--on")
    p.set_defaults(handler=spirit_age)

    p = distillery.add_parser("spirit-bottle", help="bottle from a spirit lot")
    p.add_argument("spirit")
    p.add_argument("--bottles", type=int, required=True)
    p.add_argument("--bottle-ml", type=int, default=700)
    p.add_argument("--on")
    p.set_defaults(handler=spirit_bottle)

    p = distillery.add_parser("spirit-show", help="one lot with its movements")
    p.add_argument("spirit")
    p.set_defaults(handler=spirit_show)

    p = distillery.add_parser("spirit-list", help="list spirit lots")
    p.set_defaults(handler=spirit_list)

    p = distillery.add_parser("report", help="excise and yield picture")
    p.set_defaults(handler=report)
