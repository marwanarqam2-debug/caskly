"""Icewine: fruit left hanging for the freeze, pressed still frozen.

Icewine is a wager against winter. Fruit hangs past harvest under
netting while birds, rot and dehydration take their share, and is
picked and pressed only when it is frozen solid, so the water stays
in the press as ice and what runs out is concentrated sugar and
acid. This module records the wager:

* A lot is registered hanging on a block: variety, vintage, the
  weight expected at registration, whether it is netted, and the
  target must Brix. The legal-style floor for calling the result
  icewine is 35 Brix in the pressed must; a target below it is
  refused at registration, because planning to miss the name is
  planning a different wine.
* Readings while hanging track air temperature and berry Brix.
  Brix may not fall by more than reading tolerance -- hanging fruit
  dehydrates and concentrates, it does not dilute. Freeze-thaw
  cycles are derived from temperature readings crossing zero, and
  each one is a small injury the report counts honestly. An
  unnetted lot past thirty hanging days is flagged for bird loss,
  the classic way an icewine block becomes a bird feeder.
* Picking is gated on physics, not hope: the pick temperature must
  be at or below -8 C, with no override, because fruit picked
  warmer is late-harvest fruit whatever the label wants. The
  picked weight against the registered expectation derives the
  hanging loss -- birds, rot, dehydration -- as one honest number.
* Pressing must happen while the fruit is still frozen (at or
  below -7 C at the press) and the yield is derived in litres per
  kilogram: icewine gives a tenth to a quarter of a litre per
  kilogram, and anything past 0.35 L/kg means the fruit was not
  frozen or the scales are lying. Must Brix under the 35 floor
  cannot finish as icewine without an override naming what it
  will be called instead. Sugar-to-acid ratio is derived, because
  icewine lives or dies on that balance.
* Finishing checks the fermentation arithmetic: alcohol produced
  consumes roughly 17 g/L of sugar per percent, so initial sugar
  (from must Brix) minus residual sugar must roughly account for
  the final alcohol, inside a stated tolerance. A finished
  icewine is sweet by definition -- residual sugar under 80 g/L
  needs an override -- and its alcohol sits in the 8-13% band
  where a stuck-at-sweet fermentation lands.
* State is derived per lot -- hanging days, freeze-thaw cycles,
  latest Brix and temperature, loss, yield, ratio -- and the
  report rolls hanging, picked and finished lots together.
"""

from __future__ import annotations

import argparse
import sqlite3
from datetime import date
from typing import Any

from caskly.common import entity_auditor, get_block, on_date, resolve_ref
from caskly.errors import (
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

LOT_STATUSES = ("hanging", "picked", "pressed", "finished", "discarded")
# Legal-style floor for the icewine name, must Brix centi.
MUST_BRIX_FLOOR_CENTI = 3500
# Pick and press temperature ceilings, tenths of a degree.
PICK_TEMP_MAX_X10 = -80
PRESS_TEMP_MAX_X10 = -70
# Press yield ceiling, millilitres per kilogram of frozen fruit.
MAX_PRESS_ML_PER_KG = 350
BRIX_FALL_TOLERANCE_CENTI = 50  # 0.50 Brix of reading noise
BIRD_RISK_DAYS = 30
# Sugar consumed per percent of alcohol, centi g/L.
SUGAR_PER_ABV_CENTI = 1700
# Brix to sugar g/L is roughly x10.4 at these concentrations;
# stored as centi g/L per Brix centi x1000.
SUGAR_PER_BRIX_X1000 = 10400
SWEET_FLOOR_CENTI_G_L = 8000  # 80.00 g/L residual sugar
ABV_BAND_CENTI = (800, 1300)
FERMENT_TOLERANCE_CENTI = 150  # 1.50% ABV of arithmetic slack

_audit = entity_auditor("icewine")


def _centi(
    value: str | None, field: str, *, minimum: int = 0, maximum: int
) -> int | None:
    if value is None:
        return None
    return parse_scaled(value, field, 100, minimum=minimum, maximum=maximum)


def _temp_x10(value: str | None, field: str) -> int | None:
    if value is None:
        return None
    return parse_scaled(value, field, 10, minimum=-400, maximum=400)


def sugar_centi_g_l(brix_centi: int) -> int:
    """Approximate must sugar g/L (centi) from Brix centi."""
    return brix_centi * SUGAR_PER_BRIX_X1000 // 1000


def get_lot(store: Store, ref: str) -> sqlite3.Row:
    return resolve_ref(
        store,
        "SELECT l.*, b.code AS block_code FROM icewine_lots l"
        " JOIN blocks b ON b.id = l.block_id",
        ref,
        "icewine lot",
        key="l.code",
    )


def _readings(store: Store, lot_id: int) -> list[sqlite3.Row]:
    return store.all(
        "SELECT * FROM icewine_readings WHERE lot_id = ? ORDER BY read_on, id",
        (lot_id,),
    )


def lot_state(
    store: Store, row: sqlite3.Row, as_of: date | None = None
) -> dict[str, Any]:
    today = as_of or date.today()
    readings = _readings(store, int(row["id"]))
    latest = readings[-1] if readings else None
    registered = parse_date(str(row["registered_on"]))
    hang_end = parse_date(str(row["picked_on"])) if row["picked_on"] else today
    hanging_days = max((hang_end - registered).days, 0)
    temps = [
        int(r["temperature_c_x10"])
        for r in readings
        if r["temperature_c_x10"] is not None
    ]
    freeze_thaw = sum(
        1
        for before, after in zip(temps, temps[1:], strict=False)
        if (before < 0) != (after < 0)
    )
    expected_g = int(row["expected_g"])
    picked_g = row["picked_g"]
    press_ml = row["press_volume_ml"]
    must_brix = row["must_brix_centi"]
    must_ta = row["must_ta_centi_g_l"]
    return {
        "hanging_days": hanging_days,
        "freeze_thaw_cycles": freeze_thaw,
        "latest_temperature_c": (
            None
            if latest is None or latest["temperature_c_x10"] is None
            else format_scaled(int(latest["temperature_c_x10"]), 10)
        ),
        "latest_berry_brix": (
            None
            if latest is None or latest["berry_brix_centi"] is None
            else format_scaled(int(latest["berry_brix_centi"]), 100)
        ),
        "bird_loss_risk": bool(
            row["status"] == "hanging"
            and not int(row["netted"])
            and hanging_days > BIRD_RISK_DAYS
        ),
        "hanging_loss_pct": (
            None
            if picked_g is None or not expected_g
            else percent(expected_g - int(picked_g), expected_g)
        ),
        "press_yield_l_per_kg": (
            None
            if press_ml is None or not picked_g
            else format_scaled(int(press_ml) * 1000 // int(picked_g), 1000)
        ),
        "must_sugar_g_l": (
            None
            if must_brix is None
            else format_scaled(sugar_centi_g_l(int(must_brix)), 100)
        ),
        "sugar_acid_ratio": (
            None
            if must_brix is None or not must_ta
            else format_scaled(
                sugar_centi_g_l(int(must_brix)) * 100 // int(must_ta), 100
            )
        ),
        "earns_icewine_name": (
            None if must_brix is None else bool(int(must_brix) >= MUST_BRIX_FLOOR_CENTI)
        ),
        "readings": len(readings),
    }


def lot_view(
    store: Store, row: sqlite3.Row, as_of: date | None = None
) -> dict[str, Any]:
    data = row_dict(row) or {}
    data["expected_kg"] = format_scaled(int(data.pop("expected_g")), 1000)
    picked_g = data.pop("picked_g")
    data["picked_kg"] = None if picked_g is None else format_scaled(int(picked_g), 1000)
    data["netted"] = bool(data["netted"])
    data["target_brix"] = format_scaled(int(data.pop("target_brix_centi")), 100)
    for field, label, scale in (
        ("pick_temperature_c_x10", "pick_temperature_c", 10),
        ("press_temperature_c_x10", "press_temperature_c", 10),
        ("press_volume_ml", "press_volume_l", 1000),
        ("must_brix_centi", "must_brix", 100),
        ("must_ta_centi_g_l", "must_ta_g_l", 100),
        ("final_abv_centi", "final_abv_pct", 100),
        ("residual_sugar_centi_g_l", "residual_sugar_g_l", 100),
    ):
        value = data.pop(field)
        data[label] = None if value is None else format_scaled(int(value), scale)
    data.update(lot_state(store, row, as_of))
    return data


def register_lot(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    code = require_code(args.code)
    block = get_block(store, args.block)
    if block["status"] == "retired":
        raise TransitionError(f"block {block['code']} is retired")
    vintage = parse_scaled(args.vintage, "vintage", 1, minimum=1900, maximum=2200)
    expected_g = (
        None
        if not args.expected_kg
        else parse_scaled(args.expected_kg, "expected-kg", 1000, minimum=1)
    )
    if expected_g is None:
        raise ValidationError("expected-kg is required")
    target_brix = _centi(args.target_brix, "target-brix", minimum=1, maximum=6000)
    if target_brix is None:
        raise ValidationError("target-brix is required")
    if target_brix < MUST_BRIX_FLOOR_CENTI:
        raise ValidationError(
            f"target must Brix {format_scaled(target_brix, 100)} is"
            " below the 35 Brix icewine floor; planning to miss the"
            " name is planning a different wine -- register it as"
            " late harvest elsewhere"
        )
    registered_on = on_date(args)
    with store.write(args.actor):
        try:
            cur = store.conn.execute(
                "INSERT INTO icewine_lots (code, block_id, variety,"
                " vintage, expected_g, netted, target_brix_centi,"
                " registered_on, notes, created_at)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    code,
                    int(block["id"]),
                    require_text(args.variety, "variety", max_len=100),
                    vintage,
                    expected_g,
                    int(bool(args.netted)),
                    target_brix,
                    registered_on.isoformat(),
                    optional_text(args.notes),
                    now_iso(),
                ),
            )
        except sqlite3.IntegrityError as exc:
            raise conflict_or_validation(
                exc, f"icewine lot {code} already exists"
            ) from exc
        _audit(
            store,
            args.actor,
            "lot.register",
            "icewine_lots",
            int(cur.lastrowid or 0),
            code=code,
            block=block["code"],
            variety=args.variety,
            netted=bool(args.netted),
        )
    return {"lot": lot_view(store, get_lot(store, code), registered_on)}


def read_lot(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    row = get_lot(store, args.code)
    if row["status"] != "hanging":
        raise TransitionError(
            f"lot {row['code']} is {row['status']}; readings belong"
            " to fruit still hanging"
        )
    read_on = on_date(args)
    if read_on < parse_date(str(row["registered_on"])):
        raise ValidationError("a reading cannot predate registration")
    temperature = _temp_x10(args.temperature_c, "temperature-c")
    berry_brix = _centi(args.berry_brix, "berry-brix", maximum=6000)
    if temperature is None and berry_brix is None:
        raise ValidationError(
            "a reading must measure something: temperature-c or" " berry-brix"
        )
    readings = _readings(store, int(row["id"]))
    previous_brix = [
        int(r["berry_brix_centi"])
        for r in readings
        if r["berry_brix_centi"] is not None
    ]
    if (
        berry_brix is not None
        and previous_brix
        and berry_brix < previous_brix[-1] - BRIX_FALL_TOLERANCE_CENTI
    ):
        raise ValidationError(
            "berry Brix fell from"
            f" {format_scaled(previous_brix[-1], 100)} to"
            f" {format_scaled(berry_brix, 100)}; hanging fruit"
            " dehydrates and concentrates, it does not dilute --"
            " check the sample"
        )
    with store.write(args.actor):
        try:
            store.conn.execute(
                "INSERT INTO icewine_readings (lot_id, read_on,"
                " temperature_c_x10, berry_brix_centi, notes,"
                " created_at) VALUES (?, ?, ?, ?, ?, ?)",
                (
                    int(row["id"]),
                    read_on.isoformat(),
                    temperature,
                    berry_brix,
                    optional_text(args.notes),
                    now_iso(),
                ),
            )
        except sqlite3.IntegrityError as exc:
            raise conflict_or_validation(
                exc,
                f"lot {row['code']} already has a reading on" f" {read_on.isoformat()}",
            ) from exc
        _audit(
            store,
            args.actor,
            "lot.read",
            "icewine_lots",
            int(row["id"]),
            code=row["code"],
            temperature_c=(
                None if temperature is None else format_scaled(temperature, 10)
            ),
            berry_brix=(None if berry_brix is None else format_scaled(berry_brix, 100)),
        )
    return {"lot": lot_view(store, get_lot(store, args.code), read_on)}


def pick(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    row = get_lot(store, args.code)
    if row["status"] != "hanging":
        raise TransitionError(f"lot {row['code']} is {row['status']}, not hanging")
    picked_on = on_date(args)
    temperature = _temp_x10(args.temperature_c, "temperature-c")
    if temperature is None:
        raise ValidationError(
            "temperature-c at picking is required; the freeze is the"
            " whole point and it must be evidenced"
        )
    if temperature > PICK_TEMP_MAX_X10:
        raise ValidationError(
            f"picking at {format_scaled(temperature, 10)} C is not"
            " an icewine pick; fruit must be frozen solid at or"
            " below -8 C, with no override -- warmer fruit is late"
            " harvest, whatever the label wants"
        )
    picked_g = (
        None
        if not args.picked_kg
        else parse_scaled(args.picked_kg, "picked-kg", 1000, minimum=1)
    )
    if picked_g is None:
        raise ValidationError("picked-kg is required")
    if picked_g > int(row["expected_g"]):
        raise ValidationError(
            f"picked {format_scaled(picked_g, 1000)} kg against"
            f" {format_scaled(int(row['expected_g']), 1000)} kg"
            " registered; hanging fruit only loses weight -- check"
            " the scales or the registration"
        )
    with store.write(args.actor):
        store.conn.execute(
            "UPDATE icewine_lots SET status = 'picked',"
            " picked_on = ?, picked_g = ?,"
            " pick_temperature_c_x10 = ? WHERE id = ?",
            (picked_on.isoformat(), picked_g, temperature, int(row["id"])),
        )
        _audit(
            store,
            args.actor,
            "lot.pick",
            "icewine_lots",
            int(row["id"]),
            code=row["code"],
            temperature_c=format_scaled(temperature, 10),
            hanging_loss_pct=percent(
                int(row["expected_g"]) - picked_g, int(row["expected_g"])
            ),
        )
    return {"lot": lot_view(store, get_lot(store, args.code), picked_on)}


def press(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    row = get_lot(store, args.code)
    if row["status"] != "picked":
        raise TransitionError(f"lot {row['code']} is {row['status']}, not picked")
    pressed_on = on_date(args)
    temperature = _temp_x10(args.temperature_c, "temperature-c")
    if temperature is None:
        raise ValidationError("temperature-c at the press is required")
    if temperature > PRESS_TEMP_MAX_X10:
        raise ValidationError(
            f"pressing at {format_scaled(temperature, 10)} C lets"
            " the ice melt into the must; icewine is pressed still"
            " frozen at or below -7 C"
        )
    press_ml = (
        None
        if not args.press_volume_l
        else parse_scaled(args.press_volume_l, "press-volume-l", 1000, minimum=1)
    )
    if press_ml is None:
        raise ValidationError("press-volume-l is required")
    picked_g = int(row["picked_g"] or 0)
    if press_ml * 1000 > picked_g * MAX_PRESS_ML_PER_KG:
        raise ValidationError(
            f"{format_scaled(press_ml, 1000)} L from"
            f" {format_scaled(picked_g, 1000)} kg is past"
            f" {format_scaled(MAX_PRESS_ML_PER_KG, 1000)} L/kg;"
            " frozen fruit keeps its water as ice in the press --"
            " that yield means the fruit was not frozen"
        )
    must_brix = _centi(args.must_brix, "must-brix", minimum=1, maximum=6000)
    if must_brix is None:
        raise ValidationError("must-brix is required")
    must_ta = _centi(args.must_ta_g_l, "must-ta-g-l", maximum=5000)
    with store.write(args.actor):
        store.conn.execute(
            "UPDATE icewine_lots SET status = 'pressed',"
            " pressed_on = ?, press_temperature_c_x10 = ?,"
            " press_volume_ml = ?, must_brix_centi = ?,"
            " must_ta_centi_g_l = ? WHERE id = ?",
            (
                pressed_on.isoformat(),
                temperature,
                press_ml,
                must_brix,
                must_ta,
                int(row["id"]),
            ),
        )
        _audit(
            store,
            args.actor,
            "lot.press",
            "icewine_lots",
            int(row["id"]),
            code=row["code"],
            must_brix=format_scaled(must_brix, 100),
            press_yield_l_per_kg=format_scaled(press_ml * 1000 // picked_g, 1000),
        )
    return {"lot": lot_view(store, get_lot(store, args.code), pressed_on)}


def finish(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    row = get_lot(store, args.code)
    if row["status"] != "pressed":
        raise TransitionError(f"lot {row['code']} is {row['status']}, not pressed")
    finished_on = on_date(args)
    override = optional_text(args.override)
    must_brix = int(row["must_brix_centi"] or 0)
    if must_brix < MUST_BRIX_FLOOR_CENTI and not override:
        raise ValidationError(
            f"must Brix {format_scaled(must_brix, 100)} is under the"
            " 35 Brix icewine floor; finishing it under the icewine"
            " name needs an --override naming what it will be"
            " called instead"
        )
    final_abv = _centi(args.final_abv_pct, "final-abv-pct", minimum=1, maximum=2000)
    if final_abv is None:
        raise ValidationError("final-abv-pct is required")
    low, high = ABV_BAND_CENTI
    if not low <= final_abv <= high and not override:
        raise ValidationError(
            f"final alcohol {format_scaled(final_abv, 100)}% is"
            " outside the 8-13% band where an icewine fermentation"
            " lands; outside it needs an --override"
        )
    residual = _centi(args.residual_sugar_g_l, "residual-sugar-g-l", maximum=60000)
    if residual is None:
        raise ValidationError("residual-sugar-g-l is required")
    if residual < SWEET_FLOOR_CENTI_G_L and not override:
        raise ValidationError(
            f"residual sugar {format_scaled(residual, 100)} g/L is"
            " not an icewine finish; the style is sweet by"
            " definition and a dry one needs an --override"
        )
    initial_sugar = sugar_centi_g_l(must_brix)
    if residual > initial_sugar:
        raise ValidationError(
            "residual sugar exceeds the sugar the must started"
            " with; fermentation does not make sugar"
        )
    implied_abv = (initial_sugar - residual) * 100 // SUGAR_PER_ABV_CENTI
    if abs(implied_abv - final_abv) > FERMENT_TOLERANCE_CENTI and not override:
        raise ValidationError(
            f"sugar consumed implies about"
            f" {format_scaled(implied_abv, 100)}% alcohol, not"
            f" {format_scaled(final_abv, 100)}%; the fermentation"
            " arithmetic does not close -- check the analyses or"
            " record an --override"
        )
    with store.write(args.actor):
        store.conn.execute(
            "UPDATE icewine_lots SET status = 'finished',"
            " finished_on = ?, final_abv_centi = ?,"
            " residual_sugar_centi_g_l = ?, override_reason = ?"
            " WHERE id = ?",
            (finished_on.isoformat(), final_abv, residual, override, int(row["id"])),
        )
        _audit(
            store,
            args.actor,
            "lot.finish",
            "icewine_lots",
            int(row["id"]),
            code=row["code"],
            final_abv_pct=format_scaled(final_abv, 100),
            residual_sugar_g_l=format_scaled(residual, 100),
            override=override or None,
        )
    return {"lot": lot_view(store, get_lot(store, args.code), finished_on)}


def discard(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    row = get_lot(store, args.code)
    if row["status"] in ("finished", "discarded"):
        raise TransitionError(
            f"lot {row['code']} is {row['status']}; it cannot be" " discarded as a lot"
        )
    reason = require_text(args.reason, "reason")
    with store.write(args.actor):
        store.conn.execute(
            "UPDATE icewine_lots SET status = 'discarded',"
            " discard_reason = ? WHERE id = ?",
            (reason, int(row["id"])),
        )
        _audit(
            store,
            args.actor,
            "lot.discard",
            "icewine_lots",
            int(row["id"]),
            code=row["code"],
            reason=reason,
        )
    return {"lot": lot_view(store, get_lot(store, args.code))}


def list_lots(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    sql = (
        "SELECT l.*, b.code AS block_code FROM icewine_lots l"
        " JOIN blocks b ON b.id = l.block_id WHERE 1 = 1"
    )
    params: list[Any] = []
    if args.status:
        sql += " AND l.status = ?"
        params.append(require_choice(args.status, "status", LOT_STATUSES))
    if args.block:
        sql += " AND l.block_id = ?"
        params.append(int(get_block(store, args.block)["id"]))
    as_of = parse_date(args.as_of, "as-of") if args.as_of else date.today()
    rows = store.all(sql + " ORDER BY l.registered_on DESC, l.id DESC", tuple(params))
    return {"lots": [lot_view(store, row, as_of) for row in rows]}


def kinds(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    return {
        "must_brix_floor": format_scaled(MUST_BRIX_FLOOR_CENTI, 100),
        "pick_temperature_max_c": format_scaled(PICK_TEMP_MAX_X10, 10),
        "press_temperature_max_c": format_scaled(PRESS_TEMP_MAX_X10, 10),
        "max_press_l_per_kg": format_scaled(MAX_PRESS_ML_PER_KG, 1000),
        "sweet_floor_g_l": format_scaled(SWEET_FLOOR_CENTI_G_L, 100),
        "abv_band_pct": [format_scaled(v, 100) for v in ABV_BAND_CENTI],
        "bird_risk_days_unnetted": BIRD_RISK_DAYS,
        "fermentation": "17 g/L sugar consumed per 1% alcohol",
    }


def report(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    as_of = parse_date(args.as_of, "as-of") if args.as_of else date.today()
    rows = store.all(
        "SELECT l.*, b.code AS block_code FROM icewine_lots l"
        " JOIN blocks b ON b.id = l.block_id"
        " ORDER BY l.registered_on, l.id"
    )
    views = [lot_view(store, row, as_of) for row in rows]
    hanging = [v for v in views if v["status"] == "hanging"]
    return {
        "as_of": as_of.isoformat(),
        "lots": len(views),
        "hanging": len(hanging),
        "picked": sum(1 for v in views if v["status"] == "picked"),
        "pressed": sum(1 for v in views if v["status"] == "pressed"),
        "finished": sum(1 for v in views if v["status"] == "finished"),
        "bird_loss_risk": [v for v in hanging if v["bird_loss_risk"]],
        "ready_by_brix": [
            v
            for v in hanging
            if v["latest_berry_brix"] is not None
            and float(v["latest_berry_brix"]) * 100 >= MUST_BRIX_FLOOR_CENTI
        ],
        "hanging_lots": hanging,
    }


def register(sub: argparse._SubParsersAction[Any]) -> None:
    top = sub.add_parser(
        "icewine", help="icewine hanging, frozen pick and press"
    ).add_subparsers(dest="icewine_command", required=True)
    p = top.add_parser("register", help="register fruit left hanging")
    p.add_argument("code")
    p.add_argument("--block", required=True)
    p.add_argument("--variety", required=True)
    p.add_argument("--vintage", required=True)
    p.add_argument("--expected-kg", required=True)
    p.add_argument("--netted", action="store_true")
    p.add_argument("--target-brix", required=True)
    p.add_argument("--on", help="registered YYYY-MM-DD")
    p.add_argument("--notes")
    p.set_defaults(handler=register_lot)
    p = top.add_parser("read", help="record a hanging reading")
    p.add_argument("code")
    p.add_argument("--temperature-c")
    p.add_argument("--berry-brix")
    p.add_argument("--on", help="read YYYY-MM-DD")
    p.add_argument("--notes")
    p.set_defaults(handler=read_lot)
    p = top.add_parser("pick", help="pick frozen fruit")
    p.add_argument("code")
    p.add_argument("--temperature-c", required=True)
    p.add_argument("--picked-kg", required=True)
    p.add_argument("--on", help="picked YYYY-MM-DD")
    p.set_defaults(handler=pick)
    p = top.add_parser("press", help="press still-frozen fruit")
    p.add_argument("code")
    p.add_argument("--temperature-c", required=True)
    p.add_argument("--press-volume-l", required=True)
    p.add_argument("--must-brix", required=True)
    p.add_argument("--must-ta-g-l")
    p.add_argument("--on", help="pressed YYYY-MM-DD")
    p.set_defaults(handler=press)
    p = top.add_parser("finish", help="finish the fermented icewine")
    p.add_argument("code")
    p.add_argument("--final-abv-pct", required=True)
    p.add_argument("--residual-sugar-g-l", required=True)
    p.add_argument("--override", help="recorded reason for crossing a rule")
    p.add_argument("--on", help="finished YYYY-MM-DD")
    p.set_defaults(handler=finish)
    p = top.add_parser("discard", help="discard a lot")
    p.add_argument("code")
    p.add_argument("--reason", required=True)
    p.set_defaults(handler=discard)
    p = top.add_parser("list", help="list icewine lots")
    p.add_argument("--status", choices=LOT_STATUSES)
    p.add_argument("--block")
    p.add_argument("--as-of")
    p.set_defaults(handler=list_lots)
    p = top.add_parser("kinds", help="floors, ceilings and bands")
    p.set_defaults(handler=kinds)
    p = top.add_parser("report", help="icewine lots across blocks")
    p.add_argument("--as-of")
    p.set_defaults(handler=report)
