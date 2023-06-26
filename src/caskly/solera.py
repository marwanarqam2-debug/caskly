"""Solera fractional blending: scales, sacas, rocios and age maths.

A solera is never emptied. Wine for bottling (the *saca*) is drawn
from the oldest scale, that scale is replenished (*rocio*) from the
next criadera up, and so on to the youngest scale, which receives
new wine (*sobretabla*). The estate therefore sells wine of a
stable average age while no single vintage dominates -- but only if
the draw discipline holds, which is what this module enforces:

* scales are contiguous levels: level 0 is the solera itself,
  level 1 the first criadera, and so on; a new scale can only be
  added on top of the existing stack, never leaving a gap;
* every scale carries its volume and an age-weighted volume
  (millilitre-days), so the average age of a scale is derived from
  the mixing arithmetic, never asserted; ageing between operations
  is applied exactly from the dates, and backdating an operation
  before a scale was last touched is refused;
* a saca may only leave level 0, may not exceed the system's
  maximum draw fraction of that scale, and must respect the
  minimum rest since the previous saca -- either gate can be
  overridden only with a written reason on the record;
* a rocio moves wine exactly one level down (skipping a criadera
  would defeat the fractional blending), a sobretabla enters only
  at the top scale, and both respect source volume and destination
  headroom inside the write transaction;
* evaporation and other losses (*merma*) are booked against a
  scale so inventory shrinkage is explained, not discovered;
* cellar checks record alcohol, volatile acidity and flor
  coverage; the verdict flags are derived from estate thresholds.

The report derives turnover (draws in the last year against the
solera scale) and the steady-state average age the current draw
rate implies, and flags a solera whose actual average age has
slipped below its target.
"""

from __future__ import annotations

import argparse
import sqlite3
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

STYLES = (
    "fino",
    "manzanilla",
    "amontillado",
    "oloroso",
    "palo_cortado",
    "pedro_ximenez",
    "moscatel",
    "other",
)
STATUSES = ("active", "resting", "retired")
MOVEMENT_KINDS = ("saca", "rocio", "sobretabla", "merma")
LOSS_REASONS = ("evaporation", "leak", "sampling", "spillage", "other")
MAX_LEVEL = 12
# Estate check thresholds: volatile acidity in g/L x100, flor cover %.
VA_WATCH_X100 = 90
VA_ALERT_X100 = 120
FLOR_THIN_PCT = 50
BOTTLE_ML = 750

_audit = entity_auditor("solera")


def get_system(store: Store, ref: str) -> sqlite3.Row:
    row = store.one(
        "SELECT * FROM solera_systems WHERE code = ? COLLATE NOCASE OR id = ?",
        (ref, int(ref) if ref.isdigit() else -1),
    )
    if row is None:
        raise NotFoundError(f"no solera system {ref!r}")
    return row


def scales_of(store: Store, system_id: int) -> list[sqlite3.Row]:
    return store.all(
        "SELECT * FROM solera_scales WHERE system_id = ? ORDER BY level",
        (system_id,),
    )


def get_scale(store: Store, system_id: int, level: int) -> sqlite3.Row:
    row = store.one(
        "SELECT * FROM solera_scales WHERE system_id = ? AND level = ?",
        (system_id, level),
    )
    if row is None:
        raise NotFoundError(f"system has no scale at level {level}")
    return row


def _current_weighted(scale: sqlite3.Row, as_of: date) -> int:
    """Age-weighted ml-days of a scale aged forward to ``as_of``."""
    volume = int(scale["volume_ml"])
    weighted = int(scale["weighted_ml_days"])
    updated = date.fromisoformat(str(scale["updated_on"]))
    if as_of > updated:
        weighted += volume * (as_of - updated).days
    return weighted


def avg_age_years_x10(volume_ml: int, weighted_ml_days: int) -> int | None:
    if volume_ml <= 0:
        return None
    return weighted_ml_days * 10 // (volume_ml * 365)


def _age_in_place(store: Store, scale: sqlite3.Row, on: date) -> tuple[int, int]:
    """Age a scale to ``on`` and persist it; returns (volume, weighted)."""
    updated = date.fromisoformat(str(scale["updated_on"]))
    if on < updated:
        raise ValidationError(
            f"operation date {on.isoformat()} is before scale level"
            f" {scale['level']} was last touched ({updated.isoformat()});"
            " solera movements cannot be backdated"
        )
    weighted = _current_weighted(scale, on)
    if on != updated:
        store.conn.execute(
            "UPDATE solera_scales SET weighted_ml_days = ?, updated_on = ?"
            " WHERE id = ?",
            (weighted, on.isoformat(), scale["id"]),
        )
    return int(scale["volume_ml"]), weighted


def _set_scale(
    store: Store, scale_id: int, volume_ml: int, weighted_ml_days: int, on: date
) -> None:
    store.conn.execute(
        "UPDATE solera_scales SET volume_ml = ?, weighted_ml_days = ?,"
        " updated_on = ? WHERE id = ?",
        (volume_ml, weighted_ml_days, on.isoformat(), scale_id),
    )


def _take(volume_ml: int, weighted_ml_days: int, take_ml: int) -> tuple[int, int, int]:
    """Remove ``take_ml``; returns (new volume, new weighted, taken weighted)."""
    if take_ml >= volume_ml:
        return 0, 0, weighted_ml_days
    taken = weighted_ml_days * take_ml // volume_ml
    return volume_ml - take_ml, weighted_ml_days - taken, taken


def _require_active(system: sqlite3.Row, action: str) -> None:
    if system["status"] != "active":
        raise TransitionError(
            f"solera {system['code']} is {system['status']};"
            f" {action} needs an active system"
        )


def _record_movement(
    store: Store,
    system: sqlite3.Row,
    kind: str,
    from_level: int | None,
    to_level: int | None,
    volume_ml: int,
    taken_weighted: int,
    on: date,
    actor: str,
    reason: str,
    notes: str,
) -> int:
    avg_days_x10 = taken_weighted * 10 // volume_ml if volume_ml > 0 else 0
    cursor = store.conn.execute(
        "INSERT INTO solera_movements (system_id, kind, from_level,"
        " to_level, volume_ml, avg_age_days_x10, moved_on, reason,"
        " notes, actor, created_at)"
        " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (
            system["id"],
            kind,
            from_level,
            to_level,
            volume_ml,
            avg_days_x10,
            on.isoformat(),
            reason,
            notes,
            actor,
            now_iso(),
        ),
    )
    return int(cursor.lastrowid or 0)


def scale_view(scale: sqlite3.Row, as_of: date) -> dict[str, Any]:
    volume = int(scale["volume_ml"])
    capacity = int(scale["capacity_ml"])
    weighted = _current_weighted(scale, as_of)
    age_x10 = avg_age_years_x10(volume, weighted)
    butts = int(scale["butts"])
    return {
        "level": int(scale["level"]),
        "name": scale["name"],
        "butts": butts,
        "capacity_l": litres(capacity),
        "volume_l": litres(volume),
        "fill_pct": percent(volume, capacity),
        "avg_fill_per_butt_l": litres(volume // butts) if butts else None,
        "avg_age_years": (format_scaled(age_x10, 10) if age_x10 is not None else None),
        "updated_on": scale["updated_on"],
    }


def system_view(store: Store, system: sqlite3.Row, as_of: date) -> dict[str, Any]:
    scales = scales_of(store, int(system["id"]))
    total_ml = sum(int(s["volume_ml"]) for s in scales)
    total_weighted = sum(_current_weighted(s, as_of) for s in scales)
    overall_x10 = avg_age_years_x10(total_ml, total_weighted)
    return {
        "id": int(system["id"]),
        "code": system["code"],
        "name": system["name"],
        "style": system["style"],
        "status": system["status"],
        "founded_on": system["founded_on"],
        "target_avg_age_years": format_scaled(int(system["target_age_years_x10"]), 10),
        "max_draw_pct": format_scaled(int(system["max_draw_pct_x10"]), 10),
        "min_rest_days": int(system["min_rest_days"]),
        "scales": [scale_view(s, as_of) for s in scales],
        "total_volume_l": litres(total_ml),
        "overall_avg_age_years": (
            format_scaled(overall_x10, 10) if overall_x10 is not None else None
        ),
        "notes": system["notes"],
    }


def system_add(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    code = require_code(args.code)
    name = require_text(args.name, "name")
    style = require_choice(args.style, "style", STYLES)
    target_x10 = parse_scaled(args.target_age_years, "target-age-years", 10, minimum=1)
    max_draw_x10 = parse_scaled(
        args.max_draw_pct, "max-draw-pct", 10, minimum=1, maximum=1000
    )
    min_rest = require_int(args.min_rest_days, "min-rest-days", minimum=0)
    on = on_date(args)
    with store.write(args.actor):
        try:
            store.conn.execute(
                "INSERT INTO solera_systems (code, name, style, status,"
                " founded_on, target_age_years_x10, max_draw_pct_x10,"
                " min_rest_days, notes, actor, created_at)"
                " VALUES (?, ?, ?, 'active', ?, ?, ?, ?, ?, ?, ?)",
                (
                    code,
                    name,
                    style,
                    on.isoformat(),
                    target_x10,
                    max_draw_x10,
                    min_rest,
                    optional_text(args.notes),
                    args.actor,
                    now_iso(),
                ),
            )
        except sqlite3.IntegrityError as exc:
            raise conflict_or_validation(
                exc, f"solera system {code!r} already exists"
            ) from exc
        system = get_system(store, code)
        _audit(
            store,
            args.actor,
            "system_add",
            "solera_systems",
            int(system["id"]),
            code=code,
            style=style,
        )
    return {"system": system_view(store, get_system(store, code), on)}


def system_list(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    on = on_date(args)
    rows = store.all("SELECT * FROM solera_systems ORDER BY code")
    return {
        "systems": [system_view(store, r, on) for r in rows],
        "count": len(rows),
    }


def _status_change(
    store: Store, args: argparse.Namespace, target: str
) -> dict[str, Any]:
    on = on_date(args)
    with store.write(args.actor):
        system = get_system(store, args.system)
        current = str(system["status"])
        allowed = {
            "resting": ("active",),
            "active": ("resting",),
            "retired": ("active", "resting"),
        }[target]
        if current not in allowed:
            raise TransitionError(
                f"solera {system['code']} is {current};" f" it cannot become {target}"
            )
        if target == "retired":
            total = sum(
                int(s["volume_ml"]) for s in scales_of(store, int(system["id"]))
            )
            if total > 0:
                raise TransitionError(
                    f"solera {system['code']} still holds"
                    f" {litres(total)} L; draw or transfer it out"
                    " before retiring the system"
                )
        store.conn.execute(
            "UPDATE solera_systems SET status = ? WHERE id = ?",
            (target, system["id"]),
        )
        _audit(
            store,
            args.actor,
            f"system_{target}",
            "solera_systems",
            int(system["id"]),
            code=system["code"],
            **({"reason": optional_text(args.reason)} if target == "retired" else {}),
        )
    return {"system": system_view(store, get_system(store, args.system), on)}


def system_rest(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    return _status_change(store, args, "resting")


def system_resume(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    return _status_change(store, args, "active")


def system_retire(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    return _status_change(store, args, "retired")


def scale_add(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    level = require_int(args.level, "level", minimum=0, maximum=MAX_LEVEL)
    butts = require_int(args.butts, "butts", minimum=1)
    capacity_ml = parse_litres(args.capacity_l, "capacity-l")
    if capacity_ml <= 0:
        raise ValidationError("capacity-l must be positive")
    volume_ml = parse_litres(args.volume_l, "volume-l") if args.volume_l else 0
    if volume_ml > capacity_ml:
        raise ValidationError("initial volume exceeds scale capacity")
    age_years_x10 = (
        parse_scaled(args.age_years, "age-years", 10, minimum=0)
        if args.age_years
        else 0
    )
    if volume_ml == 0 and age_years_x10:
        raise ValidationError("an empty scale has no age to seed")
    on = on_date(args)
    default_name = "solera" if level == 0 else f"criadera {level}"
    name = optional_text(args.name) or default_name
    weighted = volume_ml * age_years_x10 * 365 // 10
    with store.write(args.actor):
        system = get_system(store, args.system)
        if system["status"] == "retired":
            raise TransitionError(f"solera {system['code']} is retired; no new scales")
        existing = scales_of(store, int(system["id"]))
        if level != len(existing):
            raise TransitionError(
                f"scales are contiguous from level 0; the next level"
                f" for {system['code']} is {len(existing)}, not {level}"
            )
        if on < date.fromisoformat(str(system["founded_on"])):
            raise ValidationError("scale date is before the system was founded")
        try:
            store.conn.execute(
                "INSERT INTO solera_scales (system_id, level, name, butts,"
                " capacity_ml, volume_ml, weighted_ml_days, updated_on,"
                " actor, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    system["id"],
                    level,
                    name,
                    butts,
                    capacity_ml,
                    volume_ml,
                    weighted,
                    on.isoformat(),
                    args.actor,
                    now_iso(),
                ),
            )
        except sqlite3.IntegrityError as exc:
            raise conflict_or_validation(
                exc, f"level {level} already exists on {system['code']}"
            ) from exc
        _audit(
            store,
            args.actor,
            "scale_add",
            "solera_systems",
            int(system["id"]),
            code=system["code"],
            level=level,
            volume_l=litres(volume_ml),
        )
    return {"system": system_view(store, get_system(store, args.system), on)}


def saca(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    volume_ml = parse_litres(args.volume_l, "volume-l")
    if volume_ml <= 0:
        raise ValidationError("volume-l must be positive")
    reason = optional_text(args.reason)
    on = on_date(args)
    with store.write(args.actor):
        system = get_system(store, args.system)
        _require_active(system, "a saca")
        scale = get_scale(store, int(system["id"]), 0)
        volume, weighted = _age_in_place(store, scale, on)
        if volume_ml > volume:
            raise InsufficientError(
                f"solera scale holds {litres(volume)} L;"
                f" cannot draw {litres(volume_ml)} L"
            )
        draw_pct_x10 = volume_ml * 1000 // volume
        max_draw_x10 = int(system["max_draw_pct_x10"])
        if draw_pct_x10 > max_draw_x10 and not reason:
            raise TransitionError(
                f"saca of {format_scaled(draw_pct_x10, 10)}% exceeds the"
                f" {format_scaled(max_draw_x10, 10)}% maximum draw for"
                f" {system['code']}; a larger draw needs a written reason"
            )
        last = store.one(
            "SELECT MAX(moved_on) AS last_on FROM solera_movements"
            " WHERE system_id = ? AND kind = 'saca'",
            (system["id"],),
        )
        if last is not None and last["last_on"] and not reason:
            rested = (on - date.fromisoformat(str(last["last_on"]))).days
            if rested < int(system["min_rest_days"]):
                raise TransitionError(
                    f"last saca was {rested} days ago; {system['code']}"
                    f" rests at least {system['min_rest_days']} days"
                    " between sacas (or record a reason)"
                )
        new_volume, new_weighted, taken = _take(volume, weighted, volume_ml)
        _set_scale(store, int(scale["id"]), new_volume, new_weighted, on)
        movement_id = _record_movement(
            store,
            system,
            "saca",
            0,
            None,
            volume_ml,
            taken,
            on,
            args.actor,
            reason,
            optional_text(args.notes),
        )
        _audit(
            store,
            args.actor,
            "saca",
            "solera_systems",
            int(system["id"]),
            code=system["code"],
            volume_l=litres(volume_ml),
            draw_pct=format_scaled(draw_pct_x10, 10),
            override=bool(reason),
        )
    age_x10 = avg_age_years_x10(volume_ml, taken)
    return {
        "saca": {
            "id": movement_id,
            "system": system["code"],
            "volume_l": litres(volume_ml),
            "draw_pct": format_scaled(draw_pct_x10, 10),
            "avg_age_years": (
                format_scaled(age_x10, 10) if age_x10 is not None else None
            ),
            "estimated_bottles_750ml": volume_ml // BOTTLE_ML,
            "moved_on": on.isoformat(),
            "override_reason": reason,
        },
        "system": system_view(store, get_system(store, args.system), on),
    }


def rocio(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    from_level = require_int(args.from_level, "from-level", minimum=1)
    volume_ml = parse_litres(args.volume_l, "volume-l")
    if volume_ml <= 0:
        raise ValidationError("volume-l must be positive")
    on = on_date(args)
    with store.write(args.actor):
        system = get_system(store, args.system)
        _require_active(system, "a rocio")
        source = get_scale(store, int(system["id"]), from_level)
        dest = get_scale(store, int(system["id"]), from_level - 1)
        src_volume, src_weighted = _age_in_place(store, source, on)
        dst_volume, dst_weighted = _age_in_place(store, dest, on)
        if volume_ml > src_volume:
            raise InsufficientError(
                f"level {from_level} holds {litres(src_volume)} L;"
                f" cannot move {litres(volume_ml)} L down"
            )
        headroom = int(dest["capacity_ml"]) - dst_volume
        if volume_ml > headroom:
            raise InsufficientError(
                f"level {from_level - 1} has {litres(headroom)} L of"
                f" headroom; draw a saca before replenishing it"
            )
        new_src_volume, new_src_weighted, taken = _take(
            src_volume, src_weighted, volume_ml
        )
        _set_scale(store, int(source["id"]), new_src_volume, new_src_weighted, on)
        _set_scale(
            store,
            int(dest["id"]),
            dst_volume + volume_ml,
            dst_weighted + taken,
            on,
        )
        movement_id = _record_movement(
            store,
            system,
            "rocio",
            from_level,
            from_level - 1,
            volume_ml,
            taken,
            on,
            args.actor,
            "",
            optional_text(args.notes),
        )
        _audit(
            store,
            args.actor,
            "rocio",
            "solera_systems",
            int(system["id"]),
            code=system["code"],
            from_level=from_level,
            volume_l=litres(volume_ml),
        )
    return {
        "rocio": {
            "id": movement_id,
            "system": system["code"],
            "from_level": from_level,
            "to_level": from_level - 1,
            "volume_l": litres(volume_ml),
            "moved_on": on.isoformat(),
        },
        "system": system_view(store, get_system(store, args.system), on),
    }


def sobretabla(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    volume_ml = parse_litres(args.volume_l, "volume-l")
    if volume_ml <= 0:
        raise ValidationError("volume-l must be positive")
    age_years_x10 = (
        parse_scaled(args.age_years, "age-years", 10, minimum=0)
        if args.age_years
        else 0
    )
    on = on_date(args)
    with store.write(args.actor):
        system = get_system(store, args.system)
        _require_active(system, "a sobretabla")
        scales = scales_of(store, int(system["id"]))
        if not scales:
            raise TransitionError(
                f"solera {system['code']} has no scales yet;"
                " add level 0 before feeding it"
            )
        top = scales[-1]
        volume, weighted = _age_in_place(store, top, on)
        headroom = int(top["capacity_ml"]) - volume
        if volume_ml > headroom:
            raise InsufficientError(
                f"top scale (level {top['level']}) has"
                f" {litres(headroom)} L of headroom"
            )
        incoming_weighted = volume_ml * age_years_x10 * 365 // 10
        _set_scale(
            store,
            int(top["id"]),
            volume + volume_ml,
            weighted + incoming_weighted,
            on,
        )
        movement_id = _record_movement(
            store,
            system,
            "sobretabla",
            None,
            int(top["level"]),
            volume_ml,
            incoming_weighted,
            on,
            args.actor,
            "",
            optional_text(args.notes),
        )
        _audit(
            store,
            args.actor,
            "sobretabla",
            "solera_systems",
            int(system["id"]),
            code=system["code"],
            level=int(top["level"]),
            volume_l=litres(volume_ml),
            age_years=format_scaled(age_years_x10, 10),
        )
    return {
        "sobretabla": {
            "id": movement_id,
            "system": system["code"],
            "to_level": int(top["level"]),
            "volume_l": litres(volume_ml),
            "age_years": format_scaled(age_years_x10, 10),
            "moved_on": on.isoformat(),
        },
        "system": system_view(store, get_system(store, args.system), on),
    }


def merma(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    level = require_int(args.level, "level", minimum=0)
    volume_ml = parse_litres(args.volume_l, "volume-l")
    if volume_ml <= 0:
        raise ValidationError("volume-l must be positive")
    reason = require_choice(args.reason, "reason", LOSS_REASONS)
    on = on_date(args)
    with store.write(args.actor):
        system = get_system(store, args.system)
        if system["status"] == "retired":
            raise TransitionError(f"solera {system['code']} is retired")
        scale = get_scale(store, int(system["id"]), level)
        volume, weighted = _age_in_place(store, scale, on)
        if volume_ml > volume:
            raise InsufficientError(
                f"level {level} holds {litres(volume)} L;"
                f" cannot lose {litres(volume_ml)} L"
            )
        loss_pct = percent(volume_ml, volume)
        new_volume, new_weighted, taken = _take(volume, weighted, volume_ml)
        _set_scale(store, int(scale["id"]), new_volume, new_weighted, on)
        movement_id = _record_movement(
            store,
            system,
            "merma",
            level,
            None,
            volume_ml,
            taken,
            on,
            args.actor,
            reason,
            optional_text(args.notes),
        )
        _audit(
            store,
            args.actor,
            "merma",
            "solera_systems",
            int(system["id"]),
            code=system["code"],
            level=level,
            volume_l=litres(volume_ml),
            reason=reason,
        )
    return {
        "merma": {
            "id": movement_id,
            "system": system["code"],
            "level": level,
            "volume_l": litres(volume_ml),
            "loss_pct_of_scale": loss_pct,
            "reason": reason,
            "moved_on": on.isoformat(),
        },
        "system": system_view(store, get_system(store, args.system), on),
    }


def check_flags(style: str, va_x100: int, flor_pct: int | None) -> list[str]:
    flags: list[str] = []
    if va_x100 > VA_ALERT_X100:
        flags.append("volatile_acidity_alert")
    elif va_x100 > VA_WATCH_X100:
        flags.append("volatile_acidity_watch")
    if (
        style in ("fino", "manzanilla")
        and flor_pct is not None
        and flor_pct < FLOR_THIN_PCT
    ):
        flags.append("flor_thin")
    return flags


def check_add(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    level = require_int(args.level, "level", minimum=0)
    alcohol_x10 = parse_scaled(
        args.alcohol_pct, "alcohol-pct", 10, minimum=0, maximum=250
    )
    va_x100 = parse_scaled(args.va, "va", 100, minimum=0)
    flor_pct = (
        require_int(args.flor_pct, "flor-pct", minimum=0, maximum=100)
        if args.flor_pct is not None
        else None
    )
    on = on_date(args)
    with store.write(args.actor):
        system = get_system(store, args.system)
        if system["status"] == "retired":
            raise TransitionError(f"solera {system['code']} is retired")
        get_scale(store, int(system["id"]), level)
        flags = check_flags(str(system["style"]), va_x100, flor_pct)
        cursor = store.conn.execute(
            "INSERT INTO solera_checks (system_id, level, checked_on,"
            " alcohol_pct_x10, va_x100, flor_pct, flags, notes, actor,"
            " created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                system["id"],
                level,
                on.isoformat(),
                alcohol_x10,
                va_x100,
                flor_pct,
                ",".join(flags),
                optional_text(args.notes),
                args.actor,
                now_iso(),
            ),
        )
        check_id = int(cursor.lastrowid or 0)
        _audit(
            store,
            args.actor,
            "check_add",
            "solera_systems",
            int(system["id"]),
            code=system["code"],
            level=level,
            flags=flags,
        )
    return {
        "check": {
            "id": check_id,
            "system": system["code"],
            "level": level,
            "checked_on": on.isoformat(),
            "alcohol_pct": format_scaled(alcohol_x10, 10),
            "volatile_acidity_g_l": format_scaled(va_x100, 100),
            "flor_pct": flor_pct,
            "flags": flags,
            "verdict": "attention" if flags else "sound",
        }
    }


def movement_list(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    system = get_system(store, args.system)
    rows = store.all(
        "SELECT * FROM solera_movements WHERE system_id = ?" " ORDER BY moved_on, id",
        (system["id"],),
    )
    movements = []
    for row in rows:
        age_x10 = avg_age_years_x10(
            int(row["volume_ml"]),
            int(row["avg_age_days_x10"]) * int(row["volume_ml"]) // 10,
        )
        movements.append(
            {
                "id": int(row["id"]),
                "kind": row["kind"],
                "from_level": row["from_level"],
                "to_level": row["to_level"],
                "volume_l": litres(int(row["volume_ml"])),
                "avg_age_years": (
                    format_scaled(age_x10, 10) if age_x10 is not None else None
                ),
                "moved_on": row["moved_on"],
                "reason": row["reason"],
            }
        )
    return {"system": system["code"], "movements": movements, "count": len(rows)}


def report(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    on = on_date(args)
    since = (on - timedelta(days=365)).isoformat()
    systems = []
    for system in store.all("SELECT * FROM solera_systems ORDER BY code"):
        view = system_view(store, system, on)
        scales = scales_of(store, int(system["id"]))
        drawn = int(
            store.scalar(
                "SELECT COALESCE(SUM(volume_ml), 0) FROM solera_movements"
                " WHERE system_id = ? AND kind = 'saca' AND moved_on > ?"
                " AND moved_on <= ?",
                (system["id"], since, on.isoformat()),
            )
            or 0
        )
        lost = int(
            store.scalar(
                "SELECT COALESCE(SUM(volume_ml), 0) FROM solera_movements"
                " WHERE system_id = ? AND kind = 'merma' AND moved_on > ?"
                " AND moved_on <= ?",
                (system["id"], since, on.isoformat()),
            )
            or 0
        )
        last_saca = store.scalar(
            "SELECT MAX(moved_on) FROM solera_movements"
            " WHERE system_id = ? AND kind = 'saca'",
            (system["id"],),
        )
        solera_volume = int(scales[0]["volume_ml"]) if scales else 0
        total_ml = sum(int(s["volume_ml"]) for s in scales)
        # Steady state: with annual draw D from a system holding V,
        # wine spends on average V/D years in the system.
        steady_x10 = total_ml * 10 // drawn if drawn > 0 else None
        solera_age_x10 = (
            avg_age_years_x10(solera_volume, _current_weighted(scales[0], on))
            if scales
            else None
        )
        target_x10 = int(system["target_age_years_x10"])
        flags: list[str] = []
        if solera_age_x10 is not None and solera_age_x10 < target_x10:
            flags.append("below_target_age")
        if any(int(s["volume_ml"]) == 0 for s in scales):
            flags.append("empty_scale")
        if last_saca is None and system["status"] == "active":
            flags.append("never_drawn")
        latest_check = store.one(
            "SELECT * FROM solera_checks WHERE system_id = ?"
            " ORDER BY checked_on DESC, id DESC LIMIT 1",
            (system["id"],),
        )
        view.update(
            {
                "drawn_last_365d_l": litres(drawn),
                "merma_last_365d_l": litres(lost),
                "turnover_pct_of_solera_scale": percent(drawn, solera_volume + drawn),
                "steady_state_avg_age_years": (
                    format_scaled(steady_x10, 10) if steady_x10 is not None else None
                ),
                "solera_avg_age_years": (
                    format_scaled(solera_age_x10, 10)
                    if solera_age_x10 is not None
                    else None
                ),
                "target_met": (
                    solera_age_x10 is not None and solera_age_x10 >= target_x10
                ),
                "last_saca_on": last_saca,
                "latest_check_flags": (
                    str(latest_check["flags"]).split(",")
                    if latest_check is not None and latest_check["flags"]
                    else []
                ),
                "flags": flags,
            }
        )
        systems.append(view)
    return {"as_of": on.isoformat(), "systems": systems, "count": len(systems)}


def register(sub: argparse._SubParsersAction[Any]) -> None:
    solera = sub.add_parser(
        "solera", help="fractional blending scales, sacas and rocios"
    ).add_subparsers(dest="solera_command", required=True)

    p = solera.add_parser("system-add", help="found a solera system")
    p.add_argument("code")
    p.add_argument("--name", required=True)
    p.add_argument("--style", required=True, choices=STYLES)
    p.add_argument("--target-age-years", default="5")
    p.add_argument("--max-draw-pct", default="33.3")
    p.add_argument("--min-rest-days", type=int, default=90)
    p.add_argument("--on")
    p.add_argument("--notes")
    p.set_defaults(handler=system_add)

    p = solera.add_parser("system-list", help="list solera systems and scales")
    p.add_argument("--on")
    p.set_defaults(handler=system_list)

    for name, handler, help_text in (
        ("system-rest", system_rest, "pause draws and replenishment"),
        ("system-resume", system_resume, "return a resting system to active"),
        ("system-retire", system_retire, "retire an emptied system"),
    ):
        p = solera.add_parser(name, help=help_text)
        p.add_argument("system")
        p.add_argument("--on")
        p.add_argument("--reason")
        p.set_defaults(handler=handler)

    p = solera.add_parser("scale-add", help="add the next scale on the stack")
    p.add_argument("system")
    p.add_argument("--level", type=int, required=True)
    p.add_argument("--name")
    p.add_argument("--butts", type=int, required=True)
    p.add_argument("--capacity-l", required=True)
    p.add_argument("--volume-l")
    p.add_argument("--age-years")
    p.add_argument("--on")
    p.set_defaults(handler=scale_add)

    p = solera.add_parser("saca", help="draw wine from the solera scale")
    p.add_argument("system")
    p.add_argument("--volume-l", required=True)
    p.add_argument("--reason", help="written override for draw/rest gates")
    p.add_argument("--on")
    p.add_argument("--notes")
    p.set_defaults(handler=saca)

    p = solera.add_parser("rocio", help="replenish one level from the one above")
    p.add_argument("system")
    p.add_argument("--from-level", type=int, required=True)
    p.add_argument("--volume-l", required=True)
    p.add_argument("--on")
    p.add_argument("--notes")
    p.set_defaults(handler=rocio)

    p = solera.add_parser("sobretabla", help="feed new wine into the top scale")
    p.add_argument("system")
    p.add_argument("--volume-l", required=True)
    p.add_argument("--age-years")
    p.add_argument("--on")
    p.add_argument("--notes")
    p.set_defaults(handler=sobretabla)

    p = solera.add_parser("merma", help="book evaporation or other losses")
    p.add_argument("system")
    p.add_argument("--level", type=int, required=True)
    p.add_argument("--volume-l", required=True)
    p.add_argument("--reason", required=True, choices=LOSS_REASONS)
    p.add_argument("--on")
    p.add_argument("--notes")
    p.set_defaults(handler=merma)

    p = solera.add_parser("check-add", help="cellar check: alcohol, VA, flor")
    p.add_argument("system")
    p.add_argument("--level", type=int, default=0)
    p.add_argument("--alcohol-pct", required=True)
    p.add_argument("--va", required=True, help="volatile acidity g/L")
    p.add_argument("--flor-pct", type=int)
    p.add_argument("--on")
    p.add_argument("--notes")
    p.set_defaults(handler=check_add)

    p = solera.add_parser("movement-list", help="movement history of a system")
    p.add_argument("system")
    p.set_defaults(handler=movement_list)

    p = solera.add_parser("report", help="age, turnover and target picture")
    p.add_argument("--on")
    p.set_defaults(handler=report)
