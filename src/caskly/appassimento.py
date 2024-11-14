"""Appassimento: drying grapes for passito and straw wines.

Drying is controlled dehydration, not storage. This module records
the rooms, the lots laid down in them and the evidence that a lot
is ready to press:

* Drying rooms (fruttaio, loft, tunnel, greenhouse, straw mats)
  state a capacity in kilograms and whether they have ventilation
  and dehumidification. A tunnel or greenhouse without ventilation
  is a mould incubator and may not be catalogued as one; straw
  mats are the one kind that honestly has neither. Occupancy is
  derived from the lots currently drying, never stored, and a lot
  that would take a room past capacity is refused.
* A drying lot is laid down for a target style -- passito, straw
  wine, vin santo, recioto, amarone-style dry red or generic
  sweet -- each with its own honest window: minimum drying days,
  a target weight-loss band and a maximum stay past which the
  fruit is raisins, not wine grapes. Intake records kilograms,
  Brix and the block/variety (or harvest pick) the fruit came
  from. Sugar is conserved while water leaves, so the Brix at any
  loss is derived, not guessed: predicted Brix = intake Brix /
  (1 - loss). A target Brix that the target loss cannot reach is
  refused at intake, while there is still time to change the plan.
* Weighings are the evidence. Each records the lot's current
  kilograms, mould percentage and any kilograms sorted out and
  discarded that day. Weight may not go back up by more than
  scale tolerance -- dried grapes do not gain water back -- and
  mould is banded: under 2% clean, 2-5% watch, 5-10% sorting
  required before the next weighing counts as progress, over 10%
  the lot may not be pressed without a recorded override, over
  25% it must be discarded, not pressed. Sorting removals are
  tracked apart from water loss so the loss percentage stays a
  drying figure, not a disposal figure.
* Turning and inspection events keep the record honest between
  weighings; a lot left unturned past its style's interval is
  flagged, because the bottom layer is where grey mould starts.
* Pressing closes the lot: it needs the minimum days, the target
  loss (or an override), mould inside the pressable band (or an
  override) and at least three weighings, because a single
  weighing proves nothing about a rate. Must volume and Brix are
  recorded and judged against prediction: yield litres per
  100 kg and Brix variance past 10% are flagged. Discarding is
  the other exit and always needs a reason.
* A lot's state is derived: loss so far, loss rate per day,
  predicted Brix now, predicted ready date at the current rate,
  days drying against the style window, mould band and whether
  it is ready, overdue or at risk. The report rolls rooms,
  occupancy, at-risk lots and pressed yields together.
"""

from __future__ import annotations

import argparse
import sqlite3
from datetime import date, timedelta
from typing import Any

from caskly.common import entity_auditor, get_block, get_variety, on_date, resolve_ref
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
    require_text,
)

ROOM_KINDS = ("fruttaio", "loft", "tunnel", "greenhouse", "straw_mats")
ROOM_STATUSES = ("active", "retired")
# Kinds that move air by construction; cataloguing one without
# ventilation contradicts what the kind is.
VENTILATED_KINDS = ("tunnel", "greenhouse")
TARGET_STYLES = (
    "passito",
    "straw_wine",
    "vin_santo",
    "recioto",
    "amarone_style",
    "sweet",
)
LOT_STATUSES = ("drying", "pressed", "discarded")
EVENT_KINDS = ("turn", "inspect", "sort", "fan_run", "fumigate")

# Per style: (min days, max days, target loss % min, target loss %
# max, turn interval days). Amarone fruit dries least and fastest;
# vin santo hangs longest and loses most. A target outside the
# band is a different wine wearing this style's name.
STYLE_WINDOWS: dict[str, tuple[int, int, int, int, int]] = {
    "passito": (30, 120, 25, 45, 7),
    "straw_wine": (21, 90, 20, 40, 5),
    "vin_santo": (60, 180, 35, 55, 10),
    "recioto": (45, 120, 30, 45, 7),
    "amarone_style": (60, 120, 25, 40, 7),
    "sweet": (14, 90, 15, 40, 5),
}

MOULD_WATCH_CENTI = 200  # 2.00%
MOULD_SORT_CENTI = 500  # 5.00%
MOULD_PRESS_MAX_CENTI = 1000  # 10.00%
MOULD_DISCARD_CENTI = 2500  # 25.00%
# A weighing may read this much heavier than the last (scale and
# sampling noise) before it is refused as impossible.
GAIN_TOLERANCE_PCT = 1
MIN_WEIGHINGS_TO_PRESS = 3
BRIX_VARIANCE_FLAG_PCT = 10

_audit = entity_auditor("appassimento")


def _kg(value: str | None, field: str) -> int | None:
    """Kilograms as integer grams."""
    if value is None:
        return None
    return parse_scaled(value, field, 1000, minimum=1)


def _brix(value: str | None, field: str) -> int | None:
    """Brix as centi-Brix (24.5 is 2450)."""
    if value is None:
        return None
    return parse_scaled(value, field, 100, minimum=500, maximum=6000)


def _pct(value: str | None, field: str) -> int | None:
    """A percentage as centi-percent (30 is 3000)."""
    if value is None:
        return None
    return parse_scaled(value, field, 100, minimum=0, maximum=10000)


def predicted_brix_centi(intake_brix_centi: int, loss_centi_pct: int) -> int:
    """Brix after losing loss% of weight as water; sugar conserved."""
    remaining = 10000 - loss_centi_pct
    if remaining <= 0:
        return intake_brix_centi
    return intake_brix_centi * 10000 // remaining


def mould_band(mould_centi: int | None) -> str:
    if mould_centi is None:
        return "unweighed"
    if mould_centi < MOULD_WATCH_CENTI:
        return "clean"
    if mould_centi < MOULD_SORT_CENTI:
        return "watch"
    if mould_centi <= MOULD_PRESS_MAX_CENTI:
        return "sort_required"
    if mould_centi <= MOULD_DISCARD_CENTI:
        return "press_override_only"
    return "discard"


def get_room(store: Store, ref: str) -> sqlite3.Row:
    return resolve_ref(store, "SELECT * FROM drying_rooms", ref, "drying room")


def get_lot(store: Store, ref: str) -> sqlite3.Row:
    return resolve_ref(
        store,
        "SELECT d.*, r.code AS room_code, b.code AS block_code,"
        " v.name AS variety_name FROM drying_lots d"
        " JOIN drying_rooms r ON r.id = d.room_id"
        " LEFT JOIN blocks b ON b.id = d.block_id"
        " LEFT JOIN varieties v ON v.id = d.variety_id",
        ref,
        "drying lot",
        key="d.code",
    )


def _weighings(store: Store, lot_id: int) -> list[sqlite3.Row]:
    return store.all(
        "SELECT * FROM drying_weighings WHERE lot_id = ?" " ORDER BY weighed_on, id",
        (lot_id,),
    )


def lot_state(
    store: Store, row: sqlite3.Row, as_of: date | None = None
) -> dict[str, Any]:
    """Derive a drying lot's loss, rate, prediction and risk."""
    today = as_of or date.today()
    intake_g = int(row["intake_grams"])
    weighings = _weighings(store, int(row["id"]))
    sorted_g = sum(int(w["sorted_grams"]) for w in weighings)
    current_g = int(weighings[-1]["current_grams"]) if weighings else intake_g
    water_loss_g = max(intake_g - current_g - sorted_g, 0)
    loss_centi = water_loss_g * 10000 // intake_g if intake_g else 0
    intake_on = parse_date(str(row["intake_on"]))
    end_on = parse_date(str(row["closed_on"])) if row["closed_on"] else today
    days = max((end_on - intake_on).days, 0)
    min_days, max_days, loss_min, loss_max, turn_interval = STYLE_WINDOWS[
        str(row["target_style"])
    ]
    target_loss_centi = int(row["target_loss_centi_pct"])
    rate_centi_per_day = loss_centi // days if days else 0
    predicted_ready_on = None
    if row["status"] == "drying" and rate_centi_per_day > 0:
        remaining = target_loss_centi - loss_centi
        if remaining <= 0:
            predicted_ready_on = today.isoformat()
        else:
            extra = -(-remaining // rate_centi_per_day)
            predicted_ready_on = (today + timedelta(days=extra)).isoformat()
    last_event = store.one(
        "SELECT MAX(event_on) AS last_on FROM drying_events"
        " WHERE lot_id = ? AND kind IN ('turn', 'inspect')",
        (int(row["id"]),),
    )
    last_turn_on = (
        None
        if last_event is None or last_event["last_on"] is None
        else str(last_event["last_on"])
    )
    turn_due = bool(
        row["status"] == "drying"
        and (
            last_turn_on is None
            and days > turn_interval
            or last_turn_on is not None
            and (today - parse_date(last_turn_on)).days > turn_interval
        )
    )
    latest_mould = None if not weighings else weighings[-1]["mould_centi_pct"]
    band = mould_band(None if latest_mould is None else int(latest_mould))
    ready = bool(
        row["status"] == "drying"
        and days >= min_days
        and loss_centi >= target_loss_centi
        and band in ("clean", "watch", "sort_required")
    )
    return {
        "current_kg": format_scaled(current_g, 1000),
        "sorted_out_kg": format_scaled(sorted_g, 1000),
        "water_loss_kg": format_scaled(water_loss_g, 1000),
        "loss_pct": format_scaled(loss_centi, 100),
        "target_loss_pct": format_scaled(target_loss_centi, 100),
        "loss_rate_pct_per_day": format_scaled(rate_centi_per_day, 100),
        "days_drying": days,
        "style_min_days": min_days,
        "style_max_days": max_days,
        "style_loss_band_pct": [
            format_scaled(loss_min * 100, 100),
            format_scaled(loss_max * 100, 100),
        ],
        "predicted_brix": format_scaled(
            predicted_brix_centi(int(row["intake_brix_centi"]), loss_centi),
            100,
        ),
        "predicted_brix_at_target": format_scaled(
            predicted_brix_centi(int(row["intake_brix_centi"]), target_loss_centi),
            100,
        ),
        "predicted_ready_on": predicted_ready_on,
        "weighings": len(weighings),
        "latest_mould_pct": (
            None if latest_mould is None else format_scaled(int(latest_mould), 100)
        ),
        "mould_band": band,
        "last_turn_on": last_turn_on,
        "turn_due": turn_due,
        "ready_to_press": ready,
        "overdue": bool(row["status"] == "drying" and days > max_days),
        "at_risk": bool(
            row["status"] == "drying"
            and band in ("sort_required", "press_override_only", "discard")
        ),
    }


def lot_view(
    store: Store, row: sqlite3.Row, as_of: date | None = None
) -> dict[str, Any]:
    data = row_dict(row) or {}
    intake_g = int(data.pop("intake_grams"))
    data["intake_kg"] = format_scaled(intake_g, 1000)
    data["intake_brix"] = format_scaled(int(data.pop("intake_brix_centi")), 100)
    target_brix = data.pop("target_brix_centi")
    data["target_brix"] = (
        None if target_brix is None else format_scaled(int(target_brix), 100)
    )
    data.pop("target_loss_centi_pct")
    must_ml = data.pop("must_ml")
    data["must_l"] = None if must_ml is None else format_scaled(int(must_ml), 1000)
    must_brix = data.pop("must_brix_centi")
    data["must_brix"] = (
        None if must_brix is None else format_scaled(int(must_brix), 100)
    )
    state = lot_state(store, row, as_of)
    data.update(state)
    if must_ml is not None and intake_g:
        data["yield_l_per_100kg_intake"] = format_scaled(
            int(must_ml) * 10000 // intake_g, 100
        )
    else:
        data["yield_l_per_100kg_intake"] = None
    if must_brix is not None:
        predicted = predicted_brix_centi(
            int(row["intake_brix_centi"]),
            int(float(state["loss_pct"]) * 100),
        )
        data["must_brix_variance_pct"] = percent(int(must_brix) - predicted, predicted)
        data["must_brix_variance_flag"] = bool(
            abs(int(must_brix) - predicted) * 100 > predicted * BRIX_VARIANCE_FLAG_PCT
        )
    else:
        data["must_brix_variance_pct"] = None
        data["must_brix_variance_flag"] = False
    return data


def room_view(store: Store, row: sqlite3.Row) -> dict[str, Any]:
    data = row_dict(row) or {}
    capacity_g = int(data.pop("capacity_grams"))
    data["capacity_kg"] = format_scaled(capacity_g, 1000)
    data["ventilated"] = bool(data["ventilated"])
    data["dehumidified"] = bool(data["dehumidified"])
    occupancy = store.one(
        "SELECT COUNT(*) AS lots,"
        " COALESCE(SUM(intake_grams), 0) AS grams"
        " FROM drying_lots WHERE room_id = ? AND status = 'drying'",
        (int(row["id"]),),
    )
    used_g = int(occupancy["grams"]) if occupancy is not None else 0
    data["drying_lots"] = int(occupancy["lots"]) if occupancy is not None else 0
    data["occupied_kg"] = format_scaled(used_g, 1000)
    data["free_kg"] = format_scaled(max(capacity_g - used_g, 0), 1000)
    data["occupancy_pct"] = percent(used_g, capacity_g) if capacity_g else 0.0
    return data


def add_room(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    code = require_code(args.code)
    kind = require_choice(args.kind, "kind", ROOM_KINDS)
    capacity_g = _kg(args.capacity_kg, "capacity-kg")
    if capacity_g is None:
        raise ValidationError("capacity-kg is required")
    ventilated = bool(args.ventilated)
    dehumidified = bool(args.dehumidified)
    if kind in VENTILATED_KINDS and not ventilated:
        raise ValidationError(
            f"a {kind} without ventilation is a mould incubator;"
            " catalogue it as what it is or state --ventilated"
        )
    if kind == "straw_mats" and dehumidified:
        raise ValidationError(
            "straw mats in the sun have no dehumidifier; that is" " the point of them"
        )
    with store.write(args.actor):
        try:
            cur = store.conn.execute(
                "INSERT INTO drying_rooms (code, name, kind,"
                " capacity_grams, ventilated, dehumidified, location,"
                " notes, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    code,
                    require_text(args.name, "name"),
                    kind,
                    capacity_g,
                    int(ventilated),
                    int(dehumidified),
                    optional_text(args.location, max_len=200),
                    optional_text(args.notes),
                    now_iso(),
                ),
            )
        except sqlite3.IntegrityError as exc:
            raise conflict_or_validation(
                exc, f"drying room {code} already exists"
            ) from exc
        _audit(
            store,
            args.actor,
            "room.add",
            "drying_rooms",
            int(cur.lastrowid or 0),
            code=code,
            kind=kind,
            capacity_kg=format_scaled(capacity_g, 1000),
        )
    return {"room": room_view(store, get_room(store, code))}


def retire_room(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    row = get_room(store, args.code)
    if row["status"] == "retired":
        raise TransitionError(f"drying room {row['code']} is already retired")
    reason = require_text(args.reason, "reason")
    live = store.scalar(
        "SELECT COUNT(*) FROM drying_lots" " WHERE room_id = ? AND status = 'drying'",
        (int(row["id"]),),
    )
    if int(live or 0) > 0:
        raise TransitionError(
            f"drying room {row['code']} still holds {live} drying"
            " lot(s); press or discard them before retiring it"
        )
    with store.write(args.actor):
        store.conn.execute(
            "UPDATE drying_rooms SET status = 'retired',"
            " retire_reason = ? WHERE id = ?",
            (reason, int(row["id"])),
        )
        _audit(
            store,
            args.actor,
            "room.retire",
            "drying_rooms",
            int(row["id"]),
            code=row["code"],
            reason=reason,
        )
    return {"room": room_view(store, get_room(store, args.code))}


def list_rooms(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    sql = "SELECT * FROM drying_rooms WHERE 1 = 1"
    params: list[Any] = []
    if args.kind:
        sql += " AND kind = ?"
        params.append(require_choice(args.kind, "kind", ROOM_KINDS))
    if args.status:
        sql += " AND status = ?"
        params.append(require_choice(args.status, "status", ROOM_STATUSES))
    rows = store.all(sql + " ORDER BY kind, code", tuple(params))
    return {"rooms": [room_view(store, row) for row in rows]}


def lay_down(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    code = require_code(args.code)
    room = get_room(store, args.room)
    if room["status"] != "active":
        raise TransitionError(
            f"drying room {room['code']} is {room['status']};"
            " fruit cannot be laid down in it"
        )
    style = require_choice(args.target_style, "target-style", TARGET_STYLES)
    min_days, max_days, loss_min, loss_max, _interval = STYLE_WINDOWS[style]
    intake_g = _kg(args.intake_kg, "intake-kg")
    if intake_g is None:
        raise ValidationError("intake-kg is required")
    intake_brix = _brix(args.intake_brix, "intake-brix")
    if intake_brix is None:
        raise ValidationError("intake-brix is required")
    target_loss = _pct(args.target_loss_pct, "target-loss-pct")
    if target_loss is None:
        target_loss = (loss_min + loss_max) * 50
    if not loss_min * 100 <= target_loss <= loss_max * 100:
        raise ValidationError(
            f"a {style} lot targets {loss_min}-{loss_max}% weight"
            f" loss, not {format_scaled(target_loss, 100)}%; pick"
            " the style the fruit is actually drying for"
        )
    target_brix = _brix(args.target_brix, "target-brix")
    if target_brix is not None:
        reachable = predicted_brix_centi(intake_brix, target_loss)
        if target_brix > reachable:
            raise ValidationError(
                f"target Brix {format_scaled(target_brix, 100)} is"
                f" unreachable: {format_scaled(intake_brix, 100)}"
                f" Brix at {format_scaled(target_loss, 100)}% loss"
                f" concentrates to {format_scaled(reachable, 100)};"
                " sugar is conserved while water leaves"
            )
    occupied = store.scalar(
        "SELECT COALESCE(SUM(intake_grams), 0) FROM drying_lots"
        " WHERE room_id = ? AND status = 'drying'",
        (int(room["id"]),),
    )
    if int(occupied or 0) + intake_g > int(room["capacity_grams"]):
        raise ConflictError(
            f"drying room {room['code']} holds"
            f" {format_scaled(int(occupied or 0), 1000)} of"
            f" {format_scaled(int(room['capacity_grams']), 1000)} kg;"
            f" {format_scaled(intake_g, 1000)} kg more will not fit"
            " with air around it"
        )
    block_id = int(get_block(store, args.block)["id"]) if args.block else None
    variety_id = int(get_variety(store, args.variety)["id"]) if args.variety else None
    intake_on = on_date(args)
    with store.write(args.actor):
        try:
            cur = store.conn.execute(
                "INSERT INTO drying_lots (code, room_id, block_id,"
                " variety_id, target_style, intake_grams,"
                " intake_brix_centi, target_loss_centi_pct,"
                " target_brix_centi, intake_on, notes, created_at)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    code,
                    int(room["id"]),
                    block_id,
                    variety_id,
                    style,
                    intake_g,
                    intake_brix,
                    target_loss,
                    target_brix,
                    intake_on.isoformat(),
                    optional_text(args.notes),
                    now_iso(),
                ),
            )
        except sqlite3.IntegrityError as exc:
            raise conflict_or_validation(
                exc, f"drying lot {code} already exists"
            ) from exc
        _audit(
            store,
            args.actor,
            "lot.lay_down",
            "drying_lots",
            int(cur.lastrowid or 0),
            code=code,
            room=room["code"],
            target_style=style,
            intake_kg=format_scaled(intake_g, 1000),
            intake_brix=format_scaled(intake_brix, 100),
            target_loss_pct=format_scaled(target_loss, 100),
            style_window_days=f"{min_days}-{max_days}",
        )
    return {"lot": lot_view(store, get_lot(store, code))}


def weigh(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    row = get_lot(store, args.code)
    if row["status"] != "drying":
        raise TransitionError(
            f"drying lot {row['code']} is {row['status']}, not drying"
        )
    current_g = _kg(args.current_kg, "current-kg")
    if current_g is None:
        raise ValidationError("current-kg is required")
    mould = _pct(args.mould_pct, "mould-pct")
    if mould is None:
        raise ValidationError("mould-pct is required")
    sorted_g = _kg(args.sorted_out_kg, "sorted-out-kg") or 0
    weighed_on = on_date(args)
    if weighed_on < parse_date(str(row["intake_on"])):
        raise ValidationError("a lot cannot be weighed before it was laid down")
    weighings = _weighings(store, int(row["id"]))
    previous_g = (
        int(weighings[-1]["current_grams"]) if weighings else int(row["intake_grams"])
    )
    if current_g * 100 > previous_g * (100 + GAIN_TOLERANCE_PCT):
        raise ValidationError(
            f"lot {row['code']} weighed"
            f" {format_scaled(previous_g, 1000)} kg last time and"
            f" {format_scaled(current_g, 1000)} kg now; drying"
            " grapes do not gain water back -- check the scale or"
            " the lot code"
        )
    if sorted_g >= current_g:
        raise ValidationError("sorted-out kilograms cannot meet or pass what is left")
    band = mould_band(mould)
    with store.write(args.actor):
        try:
            cur = store.conn.execute(
                "INSERT INTO drying_weighings (lot_id, weighed_on,"
                " current_grams, mould_centi_pct, sorted_grams,"
                " temperature_c_x10, humidity_centi_pct, notes,"
                " created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    int(row["id"]),
                    weighed_on.isoformat(),
                    current_g,
                    mould,
                    sorted_g,
                    None
                    if not args.temperature_c
                    else parse_scaled(
                        args.temperature_c,
                        "temperature-c",
                        10,
                        minimum=-200,
                        maximum=600,
                    ),
                    _pct(args.humidity_pct, "humidity-pct"),
                    optional_text(args.notes),
                    now_iso(),
                ),
            )
        except sqlite3.IntegrityError as exc:
            raise conflict_or_validation(
                exc,
                f"drying lot {row['code']} already has a weighing"
                f" on {weighed_on.isoformat()}",
            ) from exc
        _audit(
            store,
            args.actor,
            "lot.weigh",
            "drying_lots",
            int(row["id"]),
            code=row["code"],
            current_kg=format_scaled(current_g, 1000),
            mould_pct=format_scaled(mould, 100),
            mould_band=band,
            sorted_out_kg=format_scaled(sorted_g, 1000),
        )
        _ = cur
    return {"lot": lot_view(store, get_lot(store, args.code), weighed_on)}


def record_event(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    row = get_lot(store, args.code)
    if row["status"] != "drying":
        raise TransitionError(
            f"drying lot {row['code']} is {row['status']}, not drying"
        )
    kind = require_choice(args.kind, "kind", EVENT_KINDS)
    event_on = on_date(args)
    if event_on < parse_date(str(row["intake_on"])):
        raise ValidationError("an event cannot predate the lot being laid down")
    with store.write(args.actor):
        cur = store.conn.execute(
            "INSERT INTO drying_events (lot_id, kind, event_on, crew,"
            " notes, created_at) VALUES (?, ?, ?, ?, ?, ?)",
            (
                int(row["id"]),
                kind,
                event_on.isoformat(),
                optional_text(args.crew, max_len=200),
                optional_text(args.notes),
                now_iso(),
            ),
        )
        _audit(
            store,
            args.actor,
            "lot.event",
            "drying_lots",
            int(row["id"]),
            code=row["code"],
            kind=kind,
            event_on=event_on.isoformat(),
        )
        _ = cur
    return {"lot": lot_view(store, get_lot(store, args.code), event_on)}


def press(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    row = get_lot(store, args.code)
    if row["status"] != "drying":
        raise TransitionError(
            f"drying lot {row['code']} is {row['status']}, not drying"
        )
    pressed_on = on_date(args)
    state = lot_state(store, row, pressed_on)
    override = optional_text(args.override)
    if state["weighings"] < MIN_WEIGHINGS_TO_PRESS and not override:
        raise ValidationError(
            f"lot {row['code']} has {state['weighings']} weighing(s);"
            f" pressing needs at least {MIN_WEIGHINGS_TO_PRESS} so"
            " the loss rate is evidence, or an --override"
        )
    if state["days_drying"] < state["style_min_days"] and not override:
        raise ValidationError(
            f"a {row['target_style']} lot dries at least"
            f" {state['style_min_days']} days; {row['code']} has"
            f" {state['days_drying']} -- record --override to"
            " press it young"
        )
    loss_centi = int(float(state["loss_pct"]) * 100)
    if loss_centi < int(row["target_loss_centi_pct"]) and not override:
        raise ValidationError(
            f"lot {row['code']} has lost {state['loss_pct']}% of"
            f" {state['target_loss_pct']}% targeted; predicted"
            f" Brix {state['predicted_brix']} against"
            f" {state['predicted_brix_at_target']} at target --"
            " keep drying or record --override"
        )
    band = str(state["mould_band"])
    if band == "discard":
        raise TransitionError(
            f"lot {row['code']} is at {state['latest_mould_pct']}%"
            " mould; past 25% it is discarded, not pressed, and"
            " no override changes that"
        )
    if band == "press_override_only" and not override:
        raise ValidationError(
            f"lot {row['code']} is at {state['latest_mould_pct']}%"
            " mould, past the 10% pressable band; sort it down"
            " or record --override saying why it presses anyway"
        )
    must_ml = (
        None
        if not args.must_l
        else parse_scaled(args.must_l, "must-l", 1000, minimum=1)
    )
    must_brix = _brix(args.must_brix, "must-brix")
    with store.write(args.actor):
        store.conn.execute(
            "UPDATE drying_lots SET status = 'pressed',"
            " closed_on = ?, must_ml = ?, must_brix_centi = ?,"
            " override_reason = ? WHERE id = ?",
            (
                pressed_on.isoformat(),
                must_ml,
                must_brix,
                override,
                int(row["id"]),
            ),
        )
        _audit(
            store,
            args.actor,
            "lot.press",
            "drying_lots",
            int(row["id"]),
            code=row["code"],
            days_drying=state["days_drying"],
            loss_pct=state["loss_pct"],
            predicted_brix=state["predicted_brix"],
            must_brix=(None if must_brix is None else format_scaled(must_brix, 100)),
            override=override or None,
        )
    return {"lot": lot_view(store, get_lot(store, args.code), pressed_on)}


def discard(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    row = get_lot(store, args.code)
    if row["status"] != "drying":
        raise TransitionError(
            f"drying lot {row['code']} is {row['status']}, not drying"
        )
    reason = require_text(args.reason, "reason")
    closed_on = on_date(args)
    with store.write(args.actor):
        store.conn.execute(
            "UPDATE drying_lots SET status = 'discarded',"
            " closed_on = ?, discard_reason = ? WHERE id = ?",
            (closed_on.isoformat(), reason, int(row["id"])),
        )
        _audit(
            store,
            args.actor,
            "lot.discard",
            "drying_lots",
            int(row["id"]),
            code=row["code"],
            reason=reason,
        )
    return {"lot": lot_view(store, get_lot(store, args.code), closed_on)}


def list_lots(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    sql = (
        "SELECT d.*, r.code AS room_code, b.code AS block_code,"
        " v.name AS variety_name FROM drying_lots d"
        " JOIN drying_rooms r ON r.id = d.room_id"
        " LEFT JOIN blocks b ON b.id = d.block_id"
        " LEFT JOIN varieties v ON v.id = d.variety_id WHERE 1 = 1"
    )
    params: list[Any] = []
    if args.room:
        sql += " AND d.room_id = ?"
        params.append(int(get_room(store, args.room)["id"]))
    if args.status:
        sql += " AND d.status = ?"
        params.append(require_choice(args.status, "status", LOT_STATUSES))
    if args.target_style:
        sql += " AND d.target_style = ?"
        params.append(require_choice(args.target_style, "target-style", TARGET_STYLES))
    as_of = parse_date(args.as_of, "as-of") if args.as_of else date.today()
    rows = store.all(sql + " ORDER BY d.intake_on DESC, d.id DESC", tuple(params))
    return {"lots": [lot_view(store, row, as_of) for row in rows]}


def show_lot(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    as_of = parse_date(args.as_of, "as-of") if args.as_of else date.today()
    row = get_lot(store, args.code)
    view = lot_view(store, row, as_of)
    view["weighing_history"] = [
        {
            "weighed_on": w["weighed_on"],
            "current_kg": format_scaled(int(w["current_grams"]), 1000),
            "mould_pct": format_scaled(int(w["mould_centi_pct"]), 100),
            "mould_band": mould_band(int(w["mould_centi_pct"])),
            "sorted_out_kg": format_scaled(int(w["sorted_grams"]), 1000),
        }
        for w in _weighings(store, int(row["id"]))
    ]
    view["events"] = [
        {"kind": e["kind"], "event_on": e["event_on"], "crew": e["crew"]}
        for e in store.all(
            "SELECT * FROM drying_events WHERE lot_id = ?" " ORDER BY event_on, id",
            (int(row["id"]),),
        )
    ]
    return {"lot": view, "as_of": as_of.isoformat()}


def kinds(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    return {
        "room_kinds": list(ROOM_KINDS),
        "ventilated_kinds": list(VENTILATED_KINDS),
        "target_styles": list(TARGET_STYLES),
        "style_windows": {
            style: {
                "min_days": window[0],
                "max_days": window[1],
                "target_loss_pct": [window[2], window[3]],
                "turn_interval_days": window[4],
            }
            for style, window in STYLE_WINDOWS.items()
        },
        "event_kinds": list(EVENT_KINDS),
        "mould_bands_pct": {
            "clean": "<2",
            "watch": "2-5",
            "sort_required": "5-10",
            "press_override_only": "10-25",
            "discard": ">25",
        },
        "min_weighings_to_press": MIN_WEIGHINGS_TO_PRESS,
    }


def report(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    as_of = parse_date(args.as_of, "as-of") if args.as_of else date.today()
    rows = store.all(
        "SELECT d.*, r.code AS room_code, b.code AS block_code,"
        " v.name AS variety_name FROM drying_lots d"
        " JOIN drying_rooms r ON r.id = d.room_id"
        " LEFT JOIN blocks b ON b.id = d.block_id"
        " LEFT JOIN varieties v ON v.id = d.variety_id"
        " ORDER BY d.intake_on, d.id"
    )
    views = [lot_view(store, row, as_of) for row in rows]
    drying = [v for v in views if v["status"] == "drying"]
    pressed = [v for v in views if v["status"] == "pressed"]
    yields = [
        float(v["yield_l_per_100kg_intake"])
        for v in pressed
        if v["yield_l_per_100kg_intake"] is not None
    ]
    return {
        "as_of": as_of.isoformat(),
        "rooms": [
            room_view(store, row)
            for row in store.all(
                "SELECT * FROM drying_rooms WHERE status = 'active'"
                " ORDER BY kind, code"
            )
        ],
        "lots_drying": len(drying),
        "lots_pressed": len(pressed),
        "lots_discarded": len(views) - len(drying) - len(pressed),
        "ready_to_press": [v for v in drying if v["ready_to_press"]],
        "overdue": [v for v in drying if v["overdue"]],
        "at_risk": [v for v in drying if v["at_risk"]],
        "turn_due": [v for v in drying if v["turn_due"]],
        "drying": drying,
        "average_yield_l_per_100kg": (
            None
            if not yields
            else format_scaled(int(sum(yields) / len(yields) * 10), 10)
        ),
    }


def register(sub: argparse._SubParsersAction[Any]) -> None:
    top = sub.add_parser(
        "appassimento", help="grape drying for passito and straw wines"
    ).add_subparsers(dest="appassimento_command", required=True)
    room = top.add_parser("room", help="drying rooms").add_subparsers(
        dest="room_command", required=True
    )
    p = room.add_parser("add", help="catalogue a drying room")
    p.add_argument("code")
    p.add_argument("--name", required=True)
    p.add_argument("--kind", required=True, choices=ROOM_KINDS)
    p.add_argument("--capacity-kg", required=True)
    p.add_argument("--ventilated", action="store_true")
    p.add_argument("--dehumidified", action="store_true")
    p.add_argument("--location")
    p.add_argument("--notes")
    p.set_defaults(handler=add_room)
    p = room.add_parser("retire", help="retire an empty drying room")
    p.add_argument("code")
    p.add_argument("--reason", required=True)
    p.set_defaults(handler=retire_room)
    p = room.add_parser("list", help="list drying rooms")
    p.add_argument("--kind", choices=ROOM_KINDS)
    p.add_argument("--status", choices=ROOM_STATUSES)
    p.set_defaults(handler=list_rooms)
    p = top.add_parser("lay-down", help="lay a lot down to dry")
    p.add_argument("code")
    p.add_argument("--room", required=True)
    p.add_argument("--target-style", required=True, choices=TARGET_STYLES)
    p.add_argument("--intake-kg", required=True)
    p.add_argument("--intake-brix", required=True)
    p.add_argument("--target-loss-pct")
    p.add_argument("--target-brix")
    p.add_argument("--block")
    p.add_argument("--variety")
    p.add_argument("--on", help="laid down YYYY-MM-DD")
    p.add_argument("--notes")
    p.set_defaults(handler=lay_down)
    p = top.add_parser("weigh", help="weigh a drying lot")
    p.add_argument("code")
    p.add_argument("--current-kg", required=True)
    p.add_argument("--mould-pct", required=True)
    p.add_argument("--sorted-out-kg")
    p.add_argument("--temperature-c")
    p.add_argument("--humidity-pct")
    p.add_argument("--on", help="weighed YYYY-MM-DD")
    p.add_argument("--notes")
    p.set_defaults(handler=weigh)
    p = top.add_parser("event", help="turn, inspect or sort a lot")
    p.add_argument("code")
    p.add_argument("--kind", required=True, choices=EVENT_KINDS)
    p.add_argument("--crew")
    p.add_argument("--on", help="event YYYY-MM-DD")
    p.add_argument("--notes")
    p.set_defaults(handler=record_event)
    p = top.add_parser("press", help="press a dried lot")
    p.add_argument("code")
    p.add_argument("--must-l")
    p.add_argument("--must-brix")
    p.add_argument("--override", help="recorded reason for crossing a rule")
    p.add_argument("--on", help="pressed YYYY-MM-DD")
    p.set_defaults(handler=press)
    p = top.add_parser("discard", help="discard a drying lot")
    p.add_argument("code")
    p.add_argument("--reason", required=True)
    p.add_argument("--on", help="discarded YYYY-MM-DD")
    p.set_defaults(handler=discard)
    p = top.add_parser("list", help="list drying lots")
    p.add_argument("--room")
    p.add_argument("--status", choices=LOT_STATUSES)
    p.add_argument("--target-style", choices=TARGET_STYLES)
    p.add_argument("--as-of")
    p.set_defaults(handler=list_lots)
    p = top.add_parser("show", help="one lot with weighing history")
    p.add_argument("code")
    p.add_argument("--as-of")
    p.set_defaults(handler=show_lot)
    p = top.add_parser("kinds", help="styles, windows and mould bands")
    p.set_defaults(handler=kinds)
    p = top.add_parser("report", help="drying across rooms")
    p.add_argument("--as-of")
    p.set_defaults(handler=report)
