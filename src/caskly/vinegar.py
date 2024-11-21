"""Wine vinegar: acetification, mother cultures, acidity targets.

Vinegar is wine deliberately spoiled under control. This module
records the control:

* Acetators are catalogued by kind -- Orleans barrel, submerged
  fermenter, trickling generator, surface vat -- each with a
  capacity and whether it aerates actively. A submerged
  fermenter or trickling generator without aeration is a tank of
  wine going nowhere and may not be catalogued as one; the
  Orleans barrel honestly has none, which is why it is slow.
* Mother cultures are tracked like yeast: source, generation,
  viability. A culture past its generation limit or marked
  unviable cannot inoculate a batch, because a tired mother
  makes ethyl acetate, not vinegar.
* A batch starts from a wine lot at a stated ABV. Ethanol
  converts to acetic acid at a theoretical 1.304 g per gram of
  ethanol, so the maximum reachable acidity is derived from the
  starting ABV, and a target acidity past it is refused at
  inoculation. Real conversion runs 85-95% of theory; readings
  derive the actual conversion efficiency so far.
* Acidity readings track the climb: acetic acid g/100mL, residual
  alcohol, temperature. Acidity may not fall by more than
  reading tolerance between readings -- acetobacter do not
  un-make acid, and a falling reading means over-oxidation,
  where the bacteria start eating the acid itself once alcohol
  runs out. Residual alcohol under 0.5% with acidity still short
  of target is flagged as over-oxidation risk, the classic way
  a vinegar batch dies at the finish line.
* Batches move acetifying -> ageing -> bottled, with a discarded
  exit. Ageing minimums by kind: Orleans barrels age longest.
  Bottling needs target acidity reached (or an override),
  residual alcohol inside the legal-style ceiling, and dilution
  arithmetic when the batch is cut with water or wine to a
  bottling acidity: the diluent volume is derived, and diluting
  below the 4 g/100mL vinegar floor is refused outright -- below
  that it is not vinegar, whatever the label wants.
* Flavoured vinegars record infusions (herb, fruit, spice) with
  steeping days, added after acetification, never during: fruit
  sugar in an active acetator feeds the wrong microbes.
* State is derived per batch: conversion efficiency, acidity
  rate, predicted finish date, over-oxidation risk; the report
  rolls acetators, cultures and batches together.
"""

from __future__ import annotations

import argparse
import sqlite3
from datetime import date, timedelta
from typing import Any

from caskly.cellar import get_lot
from caskly.common import entity_auditor, on_date, resolve_ref
from caskly.errors import (
    ConflictError,
    TransitionError,
    ValidationError,
    conflict_or_validation,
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
    require_code,
    require_int,
    require_text,
)

ACETATOR_KINDS = ("orleans_barrel", "submerged", "trickling", "surface_vat")
AERATED_KINDS = ("submerged", "trickling")
ACETATOR_STATUSES = ("active", "retired")
CULTURE_STATUSES = ("viable", "tired", "dead")
BATCH_STATUSES = ("acetifying", "ageing", "bottled", "discarded")
INFUSION_KINDS = ("herb", "fruit", "spice", "flower", "other")
# Minimum ageing days after acetification, by acetator kind.
AGEING_MIN_DAYS = {
    "orleans_barrel": 90,
    "submerged": 14,
    "trickling": 30,
    "surface_vat": 45,
}
# Ethanol g/mL 0.789; acetic acid per ethanol mass 60.05/46.07.
# Max acidity g/100mL = ABV% * 0.789 * 1.304 = ABV% * 1.029.
THEORY_FACTOR_CENTI = 1029  # per ABV centi-percent, x1000
VINEGAR_FLOOR_CENTI = 400  # 4.00 g/100mL
RESIDUAL_ALCOHOL_MAX_CENTI = 150  # 1.5% ceiling at bottling
OVER_OXIDATION_ALCOHOL_CENTI = 50  # 0.5%
ACIDITY_FALL_TOLERANCE_CENTI = 10  # 0.10 g/100mL
CULTURE_GENERATION_LIMIT = 20

_audit = entity_auditor("vinegar")


def _centi(
    value: str | None, field: str, *, minimum: int = 0, maximum: int
) -> int | None:
    if value is None:
        return None
    return parse_scaled(value, field, 100, minimum=minimum, maximum=maximum)


def max_acidity_centi(abv_centi: int) -> int:
    """Theoretical max acetic acid g/100mL from starting ABV."""
    return abv_centi * THEORY_FACTOR_CENTI // 1000


def get_acetator(store: Store, ref: str) -> sqlite3.Row:
    return resolve_ref(store, "SELECT * FROM acetators", ref, "acetator")


def get_culture(store: Store, ref: str) -> sqlite3.Row:
    return resolve_ref(store, "SELECT * FROM vinegar_cultures", ref, "mother culture")


def get_batch(store: Store, ref: str) -> sqlite3.Row:
    return resolve_ref(
        store,
        "SELECT b.*, a.code AS acetator_code, a.kind AS acetator_kind,"
        " c.code AS culture_code, l.code AS lot_code,"
        " l.status AS lot_status FROM vinegar_batches b"
        " JOIN acetators a ON a.id = b.acetator_id"
        " JOIN vinegar_cultures c ON c.id = b.culture_id"
        " JOIN wine_lots l ON l.id = b.lot_id",
        ref,
        "vinegar batch",
        key="b.code",
    )


def acetator_view(store: Store, row: sqlite3.Row) -> dict[str, Any]:
    data = row_dict(row) or {}
    capacity_ml = int(data.pop("capacity_ml"))
    data["capacity_l"] = format_scaled(capacity_ml, 1000)
    data["aerated"] = bool(data["aerated"])
    live = store.one(
        "SELECT COUNT(*) AS batches,"
        " COALESCE(SUM(volume_ml), 0) AS ml FROM vinegar_batches"
        " WHERE acetator_id = ? AND status IN ('acetifying', 'ageing')",
        (int(row["id"]),),
    )
    used_ml = int(live["ml"]) if live is not None else 0
    data["live_batches"] = int(live["batches"]) if live is not None else 0
    data["occupied_l"] = format_scaled(used_ml, 1000)
    data["free_l"] = format_scaled(max(capacity_ml - used_ml, 0), 1000)
    data["occupancy_pct"] = percent(used_ml, capacity_ml) if capacity_ml else 0.0
    return data


def culture_view(store: Store, row: sqlite3.Row) -> dict[str, Any]:
    data = row_dict(row) or {}
    usage = store.one(
        "SELECT COUNT(*) AS batches FROM vinegar_batches" " WHERE culture_id = ?",
        (int(row["id"]),),
    )
    data["batches_inoculated"] = int(usage["batches"]) if usage is not None else 0
    data["generation_limit"] = CULTURE_GENERATION_LIMIT
    data["can_inoculate"] = bool(
        row["status"] == "viable" and int(row["generation"]) <= CULTURE_GENERATION_LIMIT
    )
    return data


def _readings(store: Store, batch_id: int) -> list[sqlite3.Row]:
    return store.all(
        "SELECT * FROM vinegar_readings WHERE batch_id = ?" " ORDER BY read_on, id",
        (batch_id,),
    )


def batch_state(
    store: Store, row: sqlite3.Row, as_of: date | None = None
) -> dict[str, Any]:
    today = as_of or date.today()
    readings = _readings(store, int(row["id"]))
    latest = readings[-1] if readings else None
    acidity = (
        int(row["starting_acidity_centi"])
        if latest is None
        else int(latest["acidity_centi"])
    )
    residual = (
        None
        if latest is None or latest["residual_alcohol_centi"] is None
        else int(latest["residual_alcohol_centi"])
    )
    theory = max_acidity_centi(int(row["starting_abv_centi"]))
    gained = acidity - int(row["starting_acidity_centi"])
    efficiency = percent(gained, theory) if theory else 0.0
    started = parse_date(str(row["started_on"]))
    end = parse_date(str(row["bottled_on"])) if row["bottled_on"] else today
    days = max((end - started).days, 0)
    rate_centi_per_day = gained // days if days else 0
    target = int(row["target_acidity_centi"])
    predicted_finish = None
    if row["status"] == "acetifying" and rate_centi_per_day > 0:
        remaining = target - acidity
        if remaining <= 0:
            predicted_finish = today.isoformat()
        else:
            extra = -(-remaining // rate_centi_per_day)
            predicted_finish = (today + timedelta(days=extra)).isoformat()
    ageing_days = None
    if row["ageing_started_on"]:
        ageing_days = max((end - parse_date(str(row["ageing_started_on"]))).days, 0)
    infusions = store.all(
        "SELECT * FROM vinegar_infusions WHERE batch_id = ?" " ORDER BY infused_on, id",
        (int(row["id"]),),
    )
    return {
        "current_acidity_g_100ml": format_scaled(acidity, 100),
        "target_acidity_g_100ml": format_scaled(target, 100),
        "theoretical_max_acidity_g_100ml": format_scaled(theory, 100),
        "conversion_efficiency_pct": efficiency,
        "residual_alcohol_pct": (
            None if residual is None else format_scaled(residual, 100)
        ),
        "acidity_rate_g_100ml_per_day": format_scaled(rate_centi_per_day, 100),
        "days_acetifying": days,
        "predicted_finish_on": predicted_finish,
        "target_reached": acidity >= target,
        "over_oxidation_risk": bool(
            row["status"] == "acetifying"
            and residual is not None
            and residual < OVER_OXIDATION_ALCOHOL_CENTI
            and acidity < target
        ),
        "ageing_days": ageing_days,
        "ageing_min_days": AGEING_MIN_DAYS[str(row["acetator_kind"])],
        "readings": len(readings),
        "infusions": [
            {
                "kind": inf["kind"],
                "ingredient": inf["ingredient"],
                "infused_on": inf["infused_on"],
                "steep_days": int(inf["steep_days"]),
            }
            for inf in infusions
        ],
    }


def batch_view(
    store: Store, row: sqlite3.Row, as_of: date | None = None
) -> dict[str, Any]:
    data = row_dict(row) or {}
    data["volume_l"] = format_scaled(int(data.pop("volume_ml")), 1000)
    data["starting_abv_pct"] = format_scaled(int(data.pop("starting_abv_centi")), 100)
    data.pop("starting_acidity_centi")
    data.pop("target_acidity_centi")
    bottled_acidity = data.pop("bottled_acidity_centi")
    data["bottled_acidity_g_100ml"] = (
        None if bottled_acidity is None else format_scaled(int(bottled_acidity), 100)
    )
    diluent_ml = data.pop("diluent_ml")
    data["diluent_l"] = (
        None if diluent_ml is None else format_scaled(int(diluent_ml), 1000)
    )
    data.pop("lot_status", None)
    data.update(batch_state(store, row, as_of))
    return data


def add_acetator(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    code = require_code(args.code)
    kind = require_choice(args.kind, "kind", ACETATOR_KINDS)
    capacity_ml = (
        None
        if not args.capacity_l
        else parse_scaled(args.capacity_l, "capacity-l", 1000, minimum=1)
    )
    if capacity_ml is None:
        raise ValidationError("capacity-l is required")
    aerated = bool(args.aerated)
    if kind in AERATED_KINDS and not aerated:
        raise ValidationError(
            f"a {kind} acetator without aeration is a tank of wine"
            " going nowhere; acetobacter need oxygen -- state"
            " --aerated or catalogue what it is"
        )
    with store.write(args.actor):
        try:
            cur = store.conn.execute(
                "INSERT INTO acetators (code, name, kind, capacity_ml,"
                " aerated, location, notes, created_at)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    code,
                    require_text(args.name, "name"),
                    kind,
                    capacity_ml,
                    int(aerated),
                    optional_text(args.location, max_len=200),
                    optional_text(args.notes),
                    now_iso(),
                ),
            )
        except sqlite3.IntegrityError as exc:
            raise conflict_or_validation(
                exc, f"acetator {code} already exists"
            ) from exc
        _audit(
            store,
            args.actor,
            "acetator.add",
            "acetators",
            int(cur.lastrowid or 0),
            code=code,
            kind=kind,
            aerated=aerated,
        )
    return {"acetator": acetator_view(store, get_acetator(store, code))}


def retire_acetator(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    row = get_acetator(store, args.code)
    if row["status"] == "retired":
        raise TransitionError(f"acetator {row['code']} is already retired")
    reason = require_text(args.reason, "reason")
    live = store.scalar(
        "SELECT COUNT(*) FROM vinegar_batches WHERE acetator_id = ?"
        " AND status IN ('acetifying', 'ageing')",
        (int(row["id"]),),
    )
    if int(live or 0) > 0:
        raise TransitionError(
            f"acetator {row['code']} still holds {live} live"
            " batch(es); bottle or discard them first"
        )
    with store.write(args.actor):
        store.conn.execute(
            "UPDATE acetators SET status = 'retired',"
            " retire_reason = ? WHERE id = ?",
            (reason, int(row["id"])),
        )
        _audit(
            store,
            args.actor,
            "acetator.retire",
            "acetators",
            int(row["id"]),
            code=row["code"],
            reason=reason,
        )
    return {"acetator": acetator_view(store, get_acetator(store, args.code))}


def list_acetators(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    sql = "SELECT * FROM acetators WHERE 1 = 1"
    params: list[Any] = []
    if args.kind:
        sql += " AND kind = ?"
        params.append(require_choice(args.kind, "kind", ACETATOR_KINDS))
    if args.status:
        sql += " AND status = ?"
        params.append(require_choice(args.status, "status", ACETATOR_STATUSES))
    rows = store.all(sql + " ORDER BY kind, code", tuple(params))
    return {"acetators": [acetator_view(store, row) for row in rows]}


def add_culture(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    code = require_code(args.code)
    generation = require_int(args.generation, "generation", minimum=1, maximum=1000)
    with store.write(args.actor):
        try:
            cur = store.conn.execute(
                "INSERT INTO vinegar_cultures (code, name, source,"
                " generation, started_on, notes, created_at)"
                " VALUES (?, ?, ?, ?, ?, ?, ?)",
                (
                    code,
                    require_text(args.name, "name"),
                    optional_text(args.source, max_len=200),
                    generation,
                    on_date(args).isoformat(),
                    optional_text(args.notes),
                    now_iso(),
                ),
            )
        except sqlite3.IntegrityError as exc:
            raise conflict_or_validation(
                exc, f"mother culture {code} already exists"
            ) from exc
        _audit(
            store,
            args.actor,
            "culture.add",
            "vinegar_cultures",
            int(cur.lastrowid or 0),
            code=code,
            generation=generation,
        )
    return {"culture": culture_view(store, get_culture(store, code))}


def culture_status(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    row = get_culture(store, args.code)
    status = require_choice(args.status, "status", CULTURE_STATUSES)
    reason = require_text(args.reason, "reason")
    with store.write(args.actor):
        store.conn.execute(
            "UPDATE vinegar_cultures SET status = ?," " status_reason = ? WHERE id = ?",
            (status, reason, int(row["id"])),
        )
        _audit(
            store,
            args.actor,
            "culture.status",
            "vinegar_cultures",
            int(row["id"]),
            code=row["code"],
            status=status,
            reason=reason,
        )
    return {"culture": culture_view(store, get_culture(store, args.code))}


def list_cultures(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    sql = "SELECT * FROM vinegar_cultures WHERE 1 = 1"
    params: list[Any] = []
    if args.status:
        sql += " AND status = ?"
        params.append(require_choice(args.status, "status", CULTURE_STATUSES))
    rows = store.all(sql + " ORDER BY code", tuple(params))
    return {"cultures": [culture_view(store, row) for row in rows]}


def start_batch(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    code = require_code(args.code)
    acetator = get_acetator(store, args.acetator)
    if acetator["status"] != "active":
        raise TransitionError(f"acetator {acetator['code']} is {acetator['status']}")
    culture = get_culture(store, args.culture)
    if culture["status"] != "viable":
        raise TransitionError(
            f"mother culture {culture['code']} is"
            f" {culture['status']}; a tired mother makes ethyl"
            " acetate, not vinegar"
        )
    if int(culture["generation"]) > CULTURE_GENERATION_LIMIT:
        raise TransitionError(
            f"mother culture {culture['code']} is generation"
            f" {culture['generation']}, past the"
            f" {CULTURE_GENERATION_LIMIT}-generation limit; start"
            " a fresh mother"
        )
    lot = get_lot(store, args.lot)
    if lot["status"] in ("bottled", "archived"):
        raise TransitionError(
            f"lot {lot['code']} is {lot['status']}; it cannot be" " acetified"
        )
    volume_ml = (
        None
        if not args.volume_l
        else parse_scaled(args.volume_l, "volume-l", 1000, minimum=1)
    )
    if volume_ml is None:
        raise ValidationError("volume-l is required")
    if volume_ml > int(lot["volume_ml"]):
        raise ValidationError(
            f"lot {lot['code']} holds"
            f" {format_scaled(int(lot['volume_ml']), 1000)} L;"
            f" {format_scaled(volume_ml, 1000)} L cannot come out"
            " of it"
        )
    occupied = store.scalar(
        "SELECT COALESCE(SUM(volume_ml), 0) FROM vinegar_batches"
        " WHERE acetator_id = ?"
        " AND status IN ('acetifying', 'ageing')",
        (int(acetator["id"]),),
    )
    if int(occupied or 0) + volume_ml > int(acetator["capacity_ml"]):
        raise ConflictError(
            f"acetator {acetator['code']} holds"
            f" {format_scaled(int(occupied or 0), 1000)} of"
            f" {format_scaled(int(acetator['capacity_ml']), 1000)} L;"
            " this batch will not fit with headspace for air"
        )
    starting_abv = _centi(
        args.starting_abv_pct, "starting-abv-pct", minimum=1, maximum=2000
    )
    if starting_abv is None:
        raise ValidationError("starting-abv-pct is required")
    starting_acidity = (
        _centi(args.starting_acidity, "starting-acidity", maximum=2000) or 0
    )
    target = _centi(args.target_acidity, "target-acidity", minimum=1, maximum=2000)
    if target is None:
        raise ValidationError("target-acidity is required")
    if target < VINEGAR_FLOOR_CENTI:
        raise ValidationError(
            f"target acidity {format_scaled(target, 100)} g/100mL"
            " is below the 4 g/100mL vinegar floor; below that it"
            " is not vinegar"
        )
    theory = max_acidity_centi(starting_abv)
    if target - starting_acidity > theory:
        raise ValidationError(
            f"a {format_scaled(starting_abv, 100)}% ABV wine can"
            f" make at most {format_scaled(theory, 100)} g/100mL"
            " acetic acid in theory, less in practice; target"
            f" {format_scaled(target, 100)} is unreachable --"
            " start from stronger wine"
        )
    started_on = on_date(args)
    with store.write(args.actor):
        try:
            cur = store.conn.execute(
                "INSERT INTO vinegar_batches (code, acetator_id,"
                " culture_id, lot_id, volume_ml, starting_abv_centi,"
                " starting_acidity_centi, target_acidity_centi,"
                " started_on, notes, created_at)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    code,
                    int(acetator["id"]),
                    int(culture["id"]),
                    int(lot["id"]),
                    volume_ml,
                    starting_abv,
                    starting_acidity,
                    target,
                    started_on.isoformat(),
                    optional_text(args.notes),
                    now_iso(),
                ),
            )
        except sqlite3.IntegrityError as exc:
            raise conflict_or_validation(
                exc, f"vinegar batch {code} already exists"
            ) from exc
        store.conn.execute(
            "UPDATE vinegar_cultures SET generation = generation + 1" " WHERE id = ?",
            (int(culture["id"]),),
        )
        _audit(
            store,
            args.actor,
            "batch.start",
            "vinegar_batches",
            int(cur.lastrowid or 0),
            code=code,
            acetator=acetator["code"],
            culture=culture["code"],
            lot=lot["code"],
            target_acidity=format_scaled(target, 100),
            theoretical_max=format_scaled(theory, 100),
        )
    return {"batch": batch_view(store, get_batch(store, code), started_on)}


def read_acidity(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    row = get_batch(store, args.code)
    if row["status"] not in ("acetifying", "ageing"):
        raise TransitionError(
            f"batch {row['code']} is {row['status']}; readings"
            " belong to live batches"
        )
    acidity = _centi(args.acidity, "acidity", maximum=2000)
    if acidity is None:
        raise ValidationError("acidity is required")
    residual = _centi(args.residual_alcohol_pct, "residual-alcohol-pct", maximum=2000)
    read_on = on_date(args)
    if read_on < parse_date(str(row["started_on"])):
        raise ValidationError("a reading cannot predate the batch")
    readings = _readings(store, int(row["id"]))
    previous = (
        int(readings[-1]["acidity_centi"])
        if readings
        else int(row["starting_acidity_centi"])
    )
    if acidity < previous - ACIDITY_FALL_TOLERANCE_CENTI:
        raise ValidationError(
            f"acidity fell from {format_scaled(previous, 100)} to"
            f" {format_scaled(acidity, 100)} g/100mL; acetobacter"
            " do not un-make acid -- either the reading is wrong"
            " or the batch is over-oxidising, and both need"
            " investigating before this is recorded as progress"
        )
    with store.write(args.actor):
        try:
            cur = store.conn.execute(
                "INSERT INTO vinegar_readings (batch_id, read_on,"
                " acidity_centi, residual_alcohol_centi,"
                " temperature_c_x10, notes, created_at)"
                " VALUES (?, ?, ?, ?, ?, ?, ?)",
                (
                    int(row["id"]),
                    read_on.isoformat(),
                    acidity,
                    residual,
                    None
                    if not args.temperature_c
                    else parse_scaled(
                        args.temperature_c,
                        "temperature-c",
                        10,
                        minimum=-200,
                        maximum=600,
                    ),
                    optional_text(args.notes),
                    now_iso(),
                ),
            )
        except sqlite3.IntegrityError as exc:
            raise conflict_or_validation(
                exc,
                f"batch {row['code']} already has a reading on"
                f" {read_on.isoformat()}",
            ) from exc
        _audit(
            store,
            args.actor,
            "batch.read",
            "vinegar_batches",
            int(row["id"]),
            code=row["code"],
            acidity=format_scaled(acidity, 100),
            residual_alcohol_pct=(
                None if residual is None else format_scaled(residual, 100)
            ),
        )
        _ = cur
    return {"batch": batch_view(store, get_batch(store, args.code), read_on)}


def age(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    row = get_batch(store, args.code)
    if row["status"] != "acetifying":
        raise TransitionError(f"batch {row['code']} is {row['status']}, not acetifying")
    state = batch_state(store, row, on_date(args))
    override = optional_text(args.override)
    if not state["target_reached"] and not override:
        raise ValidationError(
            f"batch {row['code']} is at"
            f" {state['current_acidity_g_100ml']} of"
            f" {state['target_acidity_g_100ml']} g/100mL target;"
            " ageing short of target needs an --override"
        )
    ageing_on = on_date(args)
    with store.write(args.actor):
        store.conn.execute(
            "UPDATE vinegar_batches SET status = 'ageing',"
            " ageing_started_on = ?, override_reason = ? WHERE id = ?",
            (ageing_on.isoformat(), override, int(row["id"])),
        )
        _audit(
            store,
            args.actor,
            "batch.age",
            "vinegar_batches",
            int(row["id"]),
            code=row["code"],
            acidity=state["current_acidity_g_100ml"],
            override=override or None,
        )
    return {"batch": batch_view(store, get_batch(store, args.code), ageing_on)}


def infuse(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    row = get_batch(store, args.code)
    if row["status"] == "acetifying":
        raise TransitionError(
            f"batch {row['code']} is still acetifying; infusions"
            " go in after acetification, never during -- fruit"
            " sugar feeds the wrong microbes"
        )
    if row["status"] != "ageing":
        raise TransitionError(f"batch {row['code']} is {row['status']}, not ageing")
    kind = require_choice(args.kind, "kind", INFUSION_KINDS)
    steep_days = require_int(args.steep_days, "steep-days", minimum=1, maximum=365)
    infused_on = on_date(args)
    with store.write(args.actor):
        cur = store.conn.execute(
            "INSERT INTO vinegar_infusions (batch_id, kind,"
            " ingredient, infused_on, steep_days, notes, created_at)"
            " VALUES (?, ?, ?, ?, ?, ?, ?)",
            (
                int(row["id"]),
                kind,
                require_text(args.ingredient, "ingredient"),
                infused_on.isoformat(),
                steep_days,
                optional_text(args.notes),
                now_iso(),
            ),
        )
        _audit(
            store,
            args.actor,
            "batch.infuse",
            "vinegar_batches",
            int(row["id"]),
            code=row["code"],
            kind=kind,
            ingredient=args.ingredient,
            steep_days=steep_days,
        )
        _ = cur
    return {"batch": batch_view(store, get_batch(store, args.code), infused_on)}


def bottle(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    row = get_batch(store, args.code)
    if row["status"] != "ageing":
        raise TransitionError(f"batch {row['code']} is {row['status']}, not ageing")
    bottled_on = on_date(args)
    state = batch_state(store, row, bottled_on)
    override = optional_text(args.override)
    if (
        state["ageing_days"] is not None
        and state["ageing_days"] < state["ageing_min_days"]
        and not override
    ):
        raise ValidationError(
            f"a {row['acetator_kind']} vinegar ages at least"
            f" {state['ageing_min_days']} days; {row['code']} has"
            f" {state['ageing_days']} -- record --override to"
            " bottle it young"
        )
    residual = state["residual_alcohol_pct"]
    if (
        residual is not None
        and float(residual) * 100 > RESIDUAL_ALCOHOL_MAX_CENTI
        and not override
    ):
        raise ValidationError(
            f"batch {row['code']} still carries {residual}%"
            " residual alcohol, past the 1.5% bottling ceiling;"
            " it will keep acetifying in bottle"
        )
    current_centi = int(float(state["current_acidity_g_100ml"]) * 100)
    bottled_acidity = _centi(
        args.bottled_acidity, "bottled-acidity", minimum=1, maximum=2000
    )
    diluent_ml = None
    if bottled_acidity is not None:
        if bottled_acidity < VINEGAR_FLOOR_CENTI:
            raise ValidationError(
                f"bottling at {format_scaled(bottled_acidity, 100)}"
                " g/100mL is below the 4 g/100mL vinegar floor;"
                " below that it is not vinegar, whatever the"
                " label wants"
            )
        if bottled_acidity > current_centi:
            raise ValidationError(
                f"batch {row['code']} is at"
                f" {state['current_acidity_g_100ml']} g/100mL;"
                " dilution cannot raise it to"
                f" {format_scaled(bottled_acidity, 100)}"
            )
        volume_ml = int(row["volume_ml"])
        # current*volume = bottled*(volume+diluent)
        diluent_ml = volume_ml * (current_centi - bottled_acidity) // bottled_acidity
    else:
        bottled_acidity = current_centi
    with store.write(args.actor):
        store.conn.execute(
            "UPDATE vinegar_batches SET status = 'bottled',"
            " bottled_on = ?, bottled_acidity_centi = ?,"
            " diluent_ml = ?, override_reason = ? WHERE id = ?",
            (
                bottled_on.isoformat(),
                bottled_acidity,
                diluent_ml,
                override,
                int(row["id"]),
            ),
        )
        _audit(
            store,
            args.actor,
            "batch.bottle",
            "vinegar_batches",
            int(row["id"]),
            code=row["code"],
            bottled_acidity=format_scaled(bottled_acidity, 100),
            diluent_l=(None if diluent_ml is None else format_scaled(diluent_ml, 1000)),
            override=override or None,
        )
    return {"batch": batch_view(store, get_batch(store, args.code), bottled_on)}


def discard(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    row = get_batch(store, args.code)
    if row["status"] in ("bottled", "discarded"):
        raise TransitionError(
            f"batch {row['code']} is {row['status']}; it cannot be"
            " discarded as a batch"
        )
    reason = require_text(args.reason, "reason")
    with store.write(args.actor):
        store.conn.execute(
            "UPDATE vinegar_batches SET status = 'discarded',"
            " discard_reason = ? WHERE id = ?",
            (reason, int(row["id"])),
        )
        _audit(
            store,
            args.actor,
            "batch.discard",
            "vinegar_batches",
            int(row["id"]),
            code=row["code"],
            reason=reason,
        )
    return {"batch": batch_view(store, get_batch(store, args.code))}


def list_batches(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    sql = (
        "SELECT b.*, a.code AS acetator_code, a.kind AS acetator_kind,"
        " c.code AS culture_code, l.code AS lot_code,"
        " l.status AS lot_status FROM vinegar_batches b"
        " JOIN acetators a ON a.id = b.acetator_id"
        " JOIN vinegar_cultures c ON c.id = b.culture_id"
        " JOIN wine_lots l ON l.id = b.lot_id WHERE 1 = 1"
    )
    params: list[Any] = []
    if args.status:
        sql += " AND b.status = ?"
        params.append(require_choice(args.status, "status", BATCH_STATUSES))
    if args.acetator:
        sql += " AND b.acetator_id = ?"
        params.append(int(get_acetator(store, args.acetator)["id"]))
    as_of = parse_date(args.as_of, "as-of") if args.as_of else date.today()
    rows = store.all(sql + " ORDER BY b.started_on DESC, b.id DESC", tuple(params))
    return {"batches": [batch_view(store, row, as_of) for row in rows]}


def kinds(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    return {
        "acetator_kinds": list(ACETATOR_KINDS),
        "aerated_kinds": list(AERATED_KINDS),
        "ageing_min_days": AGEING_MIN_DAYS,
        "infusion_kinds": list(INFUSION_KINDS),
        "vinegar_floor_g_100ml": format_scaled(VINEGAR_FLOOR_CENTI, 100),
        "residual_alcohol_max_pct": format_scaled(RESIDUAL_ALCOHOL_MAX_CENTI, 100),
        "culture_generation_limit": CULTURE_GENERATION_LIMIT,
        "theory": "max acidity g/100mL = ABV% x 1.029",
    }


def report(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    as_of = parse_date(args.as_of, "as-of") if args.as_of else date.today()
    rows = store.all(
        "SELECT b.*, a.code AS acetator_code, a.kind AS acetator_kind,"
        " c.code AS culture_code, l.code AS lot_code,"
        " l.status AS lot_status FROM vinegar_batches b"
        " JOIN acetators a ON a.id = b.acetator_id"
        " JOIN vinegar_cultures c ON c.id = b.culture_id"
        " JOIN wine_lots l ON l.id = b.lot_id"
        " ORDER BY b.started_on, b.id"
    )
    views = [batch_view(store, row, as_of) for row in rows]
    live = [v for v in views if v["status"] in ("acetifying", "ageing")]
    return {
        "as_of": as_of.isoformat(),
        "acetators": [
            acetator_view(store, row)
            for row in store.all(
                "SELECT * FROM acetators WHERE status = 'active'" " ORDER BY kind, code"
            )
        ],
        "cultures": [
            culture_view(store, row)
            for row in store.all("SELECT * FROM vinegar_cultures ORDER BY code")
        ],
        "batches": len(views),
        "acetifying": sum(1 for v in views if v["status"] == "acetifying"),
        "ageing": sum(1 for v in views if v["status"] == "ageing"),
        "bottled": sum(1 for v in views if v["status"] == "bottled"),
        "over_oxidation_risk": [v for v in live if v["over_oxidation_risk"]],
        "target_reached": [v for v in live if v["target_reached"]],
        "live": live,
    }


def register(sub: argparse._SubParsersAction[Any]) -> None:
    top = sub.add_parser("vinegar", help="wine vinegar acetification").add_subparsers(
        dest="vinegar_command", required=True
    )
    acetator = top.add_parser("acetator", help="acetators").add_subparsers(
        dest="acetator_command", required=True
    )
    p = acetator.add_parser("add", help="catalogue an acetator")
    p.add_argument("code")
    p.add_argument("--name", required=True)
    p.add_argument("--kind", required=True, choices=ACETATOR_KINDS)
    p.add_argument("--capacity-l", required=True)
    p.add_argument("--aerated", action="store_true")
    p.add_argument("--location")
    p.add_argument("--notes")
    p.set_defaults(handler=add_acetator)
    p = acetator.add_parser("retire", help="retire an empty acetator")
    p.add_argument("code")
    p.add_argument("--reason", required=True)
    p.set_defaults(handler=retire_acetator)
    p = acetator.add_parser("list", help="list acetators")
    p.add_argument("--kind", choices=ACETATOR_KINDS)
    p.add_argument("--status", choices=ACETATOR_STATUSES)
    p.set_defaults(handler=list_acetators)
    culture = top.add_parser("culture", help="mother cultures").add_subparsers(
        dest="culture_command", required=True
    )
    p = culture.add_parser("add", help="record a mother culture")
    p.add_argument("code")
    p.add_argument("--name", required=True)
    p.add_argument("--source")
    p.add_argument("--generation", type=int, default=1)
    p.add_argument("--on", help="started YYYY-MM-DD")
    p.add_argument("--notes")
    p.set_defaults(handler=add_culture)
    p = culture.add_parser("status", help="mark a culture tired or dead")
    p.add_argument("code")
    p.add_argument("--status", required=True, choices=CULTURE_STATUSES)
    p.add_argument("--reason", required=True)
    p.set_defaults(handler=culture_status)
    p = culture.add_parser("list", help="list mother cultures")
    p.add_argument("--status", choices=CULTURE_STATUSES)
    p.set_defaults(handler=list_cultures)
    p = top.add_parser("start", help="inoculate a vinegar batch")
    p.add_argument("code")
    p.add_argument("--acetator", required=True)
    p.add_argument("--culture", required=True)
    p.add_argument("--lot", required=True)
    p.add_argument("--volume-l", required=True)
    p.add_argument("--starting-abv-pct", required=True)
    p.add_argument("--starting-acidity", help="g/100mL acetic acid")
    p.add_argument("--target-acidity", required=True, help="g/100mL")
    p.add_argument("--on", help="started YYYY-MM-DD")
    p.add_argument("--notes")
    p.set_defaults(handler=start_batch)
    p = top.add_parser("read", help="record an acidity reading")
    p.add_argument("code")
    p.add_argument("--acidity", required=True, help="g/100mL acetic acid")
    p.add_argument("--residual-alcohol-pct")
    p.add_argument("--temperature-c")
    p.add_argument("--on", help="read YYYY-MM-DD")
    p.add_argument("--notes")
    p.set_defaults(handler=read_acidity)
    p = top.add_parser("age", help="move a finished batch to ageing")
    p.add_argument("code")
    p.add_argument("--override", help="recorded reason for ageing short")
    p.add_argument("--on", help="ageing from YYYY-MM-DD")
    p.set_defaults(handler=age)
    p = top.add_parser("infuse", help="infuse an ageing vinegar")
    p.add_argument("code")
    p.add_argument("--kind", required=True, choices=INFUSION_KINDS)
    p.add_argument("--ingredient", required=True)
    p.add_argument("--steep-days", type=int, required=True)
    p.add_argument("--on", help="infused YYYY-MM-DD")
    p.add_argument("--notes")
    p.set_defaults(handler=infuse)
    p = top.add_parser("bottle", help="bottle an aged vinegar")
    p.add_argument("code")
    p.add_argument("--bottled-acidity", help="dilute to this g/100mL")
    p.add_argument("--override", help="recorded reason for crossing a rule")
    p.add_argument("--on", help="bottled YYYY-MM-DD")
    p.set_defaults(handler=bottle)
    p = top.add_parser("discard", help="discard a batch")
    p.add_argument("code")
    p.add_argument("--reason", required=True)
    p.set_defaults(handler=discard)
    p = top.add_parser("list", help="list vinegar batches")
    p.add_argument("--status", choices=BATCH_STATUSES)
    p.add_argument("--acetator")
    p.add_argument("--as-of")
    p.set_defaults(handler=list_batches)
    p = top.add_parser("kinds", help="kinds, floors and limits")
    p.set_defaults(handler=kinds)
    p = top.add_parser("report", help="vinegar across acetators")
    p.add_argument("--as-of")
    p.set_defaults(handler=report)
