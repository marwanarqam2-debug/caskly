"""Kombucha: a SCOBY, sweet tea, and an acidification that must land.

Kombucha is an aerobic acetic ferment, and its rules run unlike wine:

* The culture is the contract. Acidified starter -- a tenth to a
  fifth of the batch, itself at pH 3.5 or under -- pitches the sweet
  tea below pH 4.2, out of the mould/pathogen range, and the SCOBY
  pellicle floats with headspace to breathe. Tea is plain leaf only
  (flavoured teas carry oils that stall the culture), and the starter
  dilutes the sugar, so effective sugar is computed, not declared.
* First ferment is acidification: pH falls, acidity rises, sugar
  falls, and readings are judged against the last one -- a reversal
  is dilution, contamination or mis-measurement until explained.
  Flavouring waits until the lot is safely acid (pH <= 3.5), and the
  label claim already binds: soft <= 0.5% alcohol, hard declared.
* Flavouring is blending arithmetic: an addition dilutes alcohol and
  acidity and brings sugar, volume-weighted, so the blended lot is
  predicted before sealing. pH is not conserved and not predicted.
* Second ferment is pressure arithmetic: about 4 g/L priming sugar
  makes one volume of CO2 (on top of gas dissolved at conditioning
  temperature) and about 17 g/L makes 1% alcohol, so one dose
  predicts both carbonation and alcohol gain. Pressure is checked
  against the package cap, alcohol against the claim; neither cap
  takes an override.
* Stabilisation decides what may happen next: pasteurised, sterile-
  filtered or sorbated lots cannot carbonate naturally; a live lot
  with sugar left is refrigerated, never ambient.
"""

from __future__ import annotations

import argparse
import sqlite3
from datetime import date
from typing import Any

from caskly.cellar import get_vessel
from caskly.common import entity_auditor, insert_row, on_date, resolve_ref
from caskly.errors import TransitionError, ValidationError, conflict_or_validation
from caskly.store import Store, row_dict
from caskly.values import (
    format_scaled,
    now_iso,
    optional_text,
    parse_date,
    parse_scaled,
    require_choice,
    require_code,
    require_text,
)

LOT_STATUSES = ("brewing", "flavouring", "conditioning", "finished", "discarded")
TEAS = ("black", "green", "oolong", "white", "mixed")  # plain leaf only
CLAIMS = {"soft": (0, 50), "hard": (300, 800)}  # alcohol centi-% bands
STYLES = ("dry", "balanced", "sweet")
STYLE_SUGAR_X10 = {"dry": (0, 80), "balanced": (80, 200), "sweet": (200, 400)}
SUGAR_G_L_X10, TEA_G_L_X10 = (500, 900), (40, 100)  # sweet-tea ratios
STARTER_PCT_X10 = (100, 200)  # starter share of the batch, percent x10
STARTER_PH_MAX_X100, INITIAL_PH_X100 = 350, (340, 420)
FLAVOUR_PH_X100 = FINISH_PH_X100 = (250, 350)
TA_G_L_X10 = (40, 120)  # titratable acidity as acetic acid, g/L x10
SCOBY_GENERATION_SOFT_MAX, MAX_FILL_PCT = 20, 90  # drift / headspace
FERMENT_TEMP_C_X10 = (180, 300)
MIN_BREW_DAYS, MIN_FLAVOUR_DAYS = 5, 2
MAX_FLAVOUR_PCT = 20  # a flavouring seasons, it is not a second batch
FLAVOUR_KINDS = ("fruit", "herb", "spice", "ginger", "hops", "plain")
PELLICLE_FATES = ("retained", "hotel", "discarded")
CARBONATION = {"still": (0, 100), "petillant": (100, 220), "sparkling": (220, 380)}
CARBONATION_METHODS = ("natural", "force")
PACKAGES = {"glass-bottle": 350, "can": 380, "keg": 400}  # CO2 vol x100 caps
PRIMING_G_PER_VOL, SUGAR_G_PER_ALCOHOL_PCT = 4, 17  # g/L per vol / per %
PRIMING_G_L_X10 = (10, 120)
CO2_TARGET_TOLERANCE_X100, CO2_FINISH_TOLERANCE_X100 = 30, 40
SEAL_SUGAR_MAX_X10 = 250  # residual sugar safe to seal live, g/L x10
AMBIENT_SUGAR_MAX_X10 = 200  # live sugar safe at ambient, g/L x10
MIN_CONDITION_DAYS = {"natural": 7, "force": 1}
STABILISERS = ("pasteurised", "sterile-filtered", "sorbate")
MIN_PASTEURISATION_UNITS_X10 = 300
FILTER_PORE_MAX_X100, SORBATE_MAX_MG_L = 45, 200  # micron x100 / mg/L
STORAGES, ALCOHOL_TOLERANCE_CENTI = ("refrigerated", "ambient"), 30
PH_RISE_X100, TA_FALL_X10 = 30, 10  # reading reversals needing a reason
SUGAR_RISE_X10, ALCOHOL_FALL_CENTI = 20, 20
OVER_ACID_DAYS, CONDITIONING_STALE_DAYS = 21, 30
VESSEL_KINDS = ("tank", "amphora")

_audit = entity_auditor("kombucha")
_fmt = format_scaled


def _check(condition: bool, message: str) -> None:
    if not condition:
        raise ValidationError(message)


def _band(
    value: int, band: tuple[int, int], scale: int, what: str, override: str = ""
) -> None:
    """A measured value inside its band, or a recorded override."""
    if not band[0] <= value <= band[1] and not override:
        raise ValidationError(
            f"{what} {_fmt(value, scale)} is outside the"
            f" {_fmt(band[0], scale)}-{_fmt(band[1], scale)} band"
            " -- record an --override"
        )


def _scaled(
    value: str, field: str, scale: int, low: int | None = None, high: int | None = None
) -> int:
    return parse_scaled(value, field, scale, minimum=low, maximum=high)


def _status(row: sqlite3.Row, allowed: tuple[str, ...], what: str) -> None:
    if row["status"] not in allowed:
        raise TransitionError(f"lot {row['code']} is {row['status']}; {what}")


def get_lot(store: Store, ref: str) -> sqlite3.Row:
    return resolve_ref(
        store,
        "SELECT l.*, ve.code AS vessel_code, ve.kind AS vessel_kind,"
        " ve.capacity_ml AS vessel_capacity_ml FROM kombucha_lots l"
        " JOIN vessels ve ON ve.id = l.vessel_id",
        ref,
        "kombucha lot",
        key="l.code",
    )


def _save_lot(
    store: Store,
    args: argparse.Namespace,
    row: sqlite3.Row,
    action: str,
    as_of: date | None = None,
    audit: dict[str, Any] | None = None,
    **columns: Any,
) -> dict[str, Any]:
    """Update lot columns and audit, in one write; return the view.

    Column names are module literals at every call site, validated
    as plain identifiers before interpolation, as insert_row does;
    the values stay parameterised.
    """
    if not all(name.isidentifier() for name in columns):
        raise ValueError(f"unsafe column names {sorted(columns)!r}")
    assignments = ", ".join(f"{name} = ?" for name in columns)
    with store.write(args.actor):
        store.conn.execute(
            f"UPDATE kombucha_lots SET {assignments} WHERE id = ?",  # noqa: S608
            (*columns.values(), int(row["id"])),
        )
        _audit(
            store,
            args.actor,
            action,
            "kombucha_lots",
            int(row["id"]),
            code=row["code"],
            **(audit or {}),
        )
    return {"lot": lot_view(store, get_lot(store, str(row["code"])), as_of)}


def effective_sugar_x10(row: sqlite3.Row) -> int:
    """Sugar the culture sees, g/L x10, after starter dilution: the
    declared sugar sits in the sweet tea, the starter brings none."""
    volume = int(row["volume_ml"])
    return (
        int(row["sugar_g_l_x10"]) * (volume - int(row["starter_volume_ml"])) // volume
    )


def residual_co2_x100(temperature_c_x10: int) -> int:
    """CO2 already dissolved at a temperature, volumes x100: cold
    liquid holds gas, about 1.2 vol at 10 C, 0.8 at 20, 0.4 at 30."""
    return max(160 - temperature_c_x10 * 2 // 5, 0)


def priming_yield(priming_g_l_x10: int) -> tuple[int, int]:
    """(CO2 volumes x100, alcohol centi-%) a priming dose ferments into."""
    return (
        priming_g_l_x10 * 100 // (PRIMING_G_PER_VOL * 10),
        priming_g_l_x10 * 10 // SUGAR_G_PER_ALCOHOL_PCT,
    )


def pasteurisation_units_x10(temperature_c_x10: int, minutes: int) -> int:
    """Pasteurisation units x10: minutes at 60 C equivalent, lethality
    multiplying by 1.393 per degree above 60 C."""
    return int(round(minutes * (1.393 ** ((temperature_c_x10 - 600) / 10)) * 10))


def _events(store: Store, lot_id: int) -> list[sqlite3.Row]:
    return store.all(
        "SELECT * FROM kombucha_events WHERE lot_id = ? ORDER BY event_on, id",
        (lot_id,),
    )


def _latest(events: list[sqlite3.Row]) -> sqlite3.Row | None:
    readings = [e for e in events if e["kind"] == "reading"]
    return readings[-1] if readings else None


def lot_flags(row: sqlite3.Row, events: list[sqlite3.Row], today: date) -> list[str]:
    """Derived warnings a manager should see without asking."""
    flags: list[str] = []
    status, latest = str(row["status"]), _latest(events)
    age = (today - parse_date(str(row["started_on"]))).days
    if status == "brewing" and age > OVER_ACID_DAYS:
        flags.append("over-acidifying")
    if status == "brewing" and age >= 7 and latest is not None:
        if int(latest["ph_x100"]) > 380:
            flags.append("stalled-acidification")
    if status == "conditioning" and row["conditioned_on"]:
        stale = (today - parse_date(str(row["conditioned_on"]))).days
        if stale > CONDITIONING_STALE_DAYS:
            flags.append("conditioning-overdue")
    predicted = row["predicted_alcohol_centi"]
    if status in ("flavouring", "conditioning") and str(row["claim"]) == "soft":
        if predicted is not None and int(predicted) >= 40:
            flags.append("soft-claim-near-cap")
    return flags


def lot_state(
    store: Store, row: sqlite3.Row, as_of: date | None = None
) -> dict[str, Any]:
    today = as_of or date.today()
    events = _events(store, int(row["id"]))
    latest = _latest(events)

    def opt_date(field: str) -> date | None:
        return parse_date(str(row[field])) if row[field] else None

    started = parse_date(str(row["started_on"]))
    flavoured, conditioned = opt_date("flavoured_on"), opt_date("conditioned_on")
    finished = opt_date("finished_on")
    initial_sugar = effective_sugar_x10(row)

    def days(begin: date | None, end: date | None) -> int:
        return max(((end or today) - begin).days, 0) if begin else 0

    def latest_scaled(field: str, scale: int) -> str | None:
        if latest is None or latest[field] is None:
            return None
        return _fmt(int(latest[field]), scale)

    consumed = None
    if latest is not None:
        residual = int(latest["residual_sugar_g_l_x10"])
        consumed = max((initial_sugar - residual) * 100 // initial_sugar, 0)
    return {
        "days_brewing": days(started, flavoured),
        "days_flavouring": days(flavoured, conditioned),
        "days_conditioning": days(conditioned, finished),
        "effective_sugar_g_l": _fmt(initial_sugar, 10),
        "sugar_consumed_pct": consumed,
        "latest_ph": latest_scaled("ph_x100", 100),
        "latest_ta_g_l": latest_scaled("ta_g_l_x10", 10),
        "latest_residual_sugar_g_l": latest_scaled("residual_sugar_g_l_x10", 10),
        "latest_alcohol_pct": latest_scaled("alcohol_centi", 100),
        "hot_readings": sum(
            1 for e in events if int(e["temperature_c_x10"]) > FERMENT_TEMP_C_X10[1]
        ),
        "flags": lot_flags(row, events, today),
        "events": len(events),
    }


# Scaled-integer columns name their scale: *_ml is litres x1000,
# *_x10 / *_x100 their decimal places, *_centi alcohol percent x100.
_SCALES = (
    ("_ml", "_l", 1000),
    ("_x10", "", 10),
    ("_x100", "", 100),
    ("_centi", "_pct", 100),
)


def lot_view(
    store: Store, row: sqlite3.Row, as_of: date | None = None
) -> dict[str, Any]:
    data = row_dict(row) or {}
    data.pop("vessel_capacity_ml", None)
    for field, value in list(data.items()):
        for suffix, label_suffix, scale in _SCALES:
            if field.endswith(suffix):
                label = field[: -len(suffix)] + label_suffix
                data[label] = None if value is None else _fmt(int(value), scale)
                del data[field]
                break
    # Total priming sugar weighed out for the package run, grams.
    priming, conditioned = row["priming_sugar_g_l_x10"], row["conditioned_volume_ml"]
    data["priming_sugar_total_g"] = (
        _fmt(int(priming) * int(conditioned) // 1000, 10)
        if priming is not None and conditioned
        else None
    )
    data.update(lot_state(store, row, as_of))
    return data


def start(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    code = require_code(args.code)
    vessel = get_vessel(store, args.vessel)
    _check(
        vessel["kind"] in VESSEL_KINDS,
        f"vessel {vessel['code']} is a {vessel['kind']}; "
        "a SCOBY needs a tank or amphora",
    )
    if vessel["status"] in ("cleaning", "maintenance", "retired"):
        raise TransitionError(
            f"vessel {vessel['code']} is {vessel['status']};"
            " it cannot hold a brewing lot"
        )
    tea = require_choice(args.tea, "tea", TEAS)
    claim = require_choice(args.claim, "claim", tuple(CLAIMS))
    style = require_choice(args.style, "style", STYLES)
    volume_ml = _scaled(args.volume_l, "volume-l", 1000, 1)
    capacity_ml = int(vessel["capacity_ml"])
    _check(
        volume_ml * 100 <= capacity_ml * MAX_FILL_PCT,
        f"batch fills {volume_ml * 100 // capacity_ml}% of {vessel['code']};"
        f" a SCOBY needs {100 - MAX_FILL_PCT}% headspace to breathe",
    )
    sugar_x10 = _scaled(args.sugar_g_l, "sugar-g-l", 10, 1)
    _band(sugar_x10, SUGAR_G_L_X10, 10, "sugar g/L")
    tea_x10 = _scaled(args.tea_g_l, "tea-g-l", 10, 1)
    _band(tea_x10, TEA_G_L_X10, 10, "tea g/L")
    starter_ml = _scaled(args.starter_volume_l, "starter-volume-l", 1000, 1)
    _band(starter_ml * 1000 // volume_ml, STARTER_PCT_X10, 10, "starter % of batch")
    starter_ph = _scaled(args.starter_ph, "starter-ph", 100, 200, 600)
    _check(
        starter_ph <= STARTER_PH_MAX_X100,
        f"starter pH {_fmt(starter_ph, 100)} is past 3.5; it cannot acidify the batch",
    )
    initial_ph = _scaled(args.initial_ph, "initial-ph", 100, 200, 600)
    _band(initial_ph, INITIAL_PH_X100, 100, "pitched pH")
    generation = _scaled(args.scoby_generation, "scoby-generation", 1, 1, 50)
    override = optional_text(args.override)
    _check(
        generation <= SCOBY_GENERATION_SOFT_MAX or bool(override),
        f"SCOBY generation {generation} drifts -- record an --override",
    )
    started_on = on_date(args)
    with store.write(args.actor):
        try:
            lot_id = insert_row(
                store,
                "kombucha_lots",
                code=code,
                vessel_id=int(vessel["id"]),
                tea=tea,
                claim=claim,
                style=style,
                volume_ml=volume_ml,
                sugar_g_l_x10=sugar_x10,
                tea_g_l_x10=tea_x10,
                starter_volume_ml=starter_ml,
                starter_ph_x100=starter_ph,
                initial_ph_x100=initial_ph,
                scoby_generation=generation,
                started_on=started_on.isoformat(),
                override_reason=override or None,
                notes=optional_text(args.notes),
                created_at=now_iso(),
            )
        except sqlite3.IntegrityError as exc:
            raise conflict_or_validation(
                exc, f"kombucha lot {code} already exists"
            ) from exc
        _audit(
            store,
            args.actor,
            "lot.start",
            "kombucha_lots",
            lot_id,
            code=code,
            vessel=vessel["code"],
            tea=tea,
            claim=claim,
            volume_l=_fmt(volume_ml, 1000),
        )
    return {"lot": lot_view(store, get_lot(store, code), started_on)}


def read(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    row = get_lot(store, args.code)
    _status(
        row, ("brewing", "flavouring", "conditioning"), "readings need a fermenting lot"
    )
    event_on = on_date(args)
    _check(
        event_on >= parse_date(str(row["started_on"])),
        "a reading cannot predate the pitch",
    )
    ph = _scaled(args.ph, "ph", 100, 200, 600)
    ta_x10 = _scaled(args.ta_g_l, "ta-g-l", 10, 0, 200)
    sugar_x10 = _scaled(args.residual_sugar_g_l, "residual-sugar-g-l", 10, 0, 1000)
    alcohol = (
        None
        if args.alcohol_pct is None
        else _scaled(args.alcohol_pct, "alcohol-pct", 100, 0, 1000)
    )
    temperature = _scaled(args.temperature_c, "temperature-c", 10, 0, 400)
    override = optional_text(args.override)
    previous = _latest(_events(store, int(row["id"])))
    if previous is not None and not override:
        # Acidification moves one way; a reversal needs explaining.
        _check(
            ph - int(previous["ph_x100"]) <= PH_RISE_X100,
            f"pH rose to {_fmt(ph, 100)} -- record an --override",
        )
        _check(
            int(previous["ta_g_l_x10"]) - ta_x10 <= TA_FALL_X10,
            "acidity fell sharply; acid is not unmade -- record an --override",
        )
        # Sugar may rise across the flavouring addition: same phase only.
        same_phase = not row["flavoured_on"] or (
            parse_date(str(previous["event_on"]))
            >= parse_date(str(row["flavoured_on"]))
        )
        _check(
            not same_phase
            or sugar_x10 - int(previous["residual_sugar_g_l_x10"]) <= SUGAR_RISE_X10,
            "residual sugar rose with no addition -- record an --override",
        )
        _check(
            alcohol is None
            or previous["alcohol_centi"] is None
            or int(previous["alcohol_centi"]) - alcohol <= ALCOHOL_FALL_CENTI,
            "alcohol fell sharply -- record an --override",
        )
    _check(
        str(row["claim"]) != "soft"
        or alcohol is None
        or alcohol <= CLAIMS["soft"][1]
        or bool(override),
        f"alcohol {_fmt(alcohol or 0, 100)}% is past the soft 0.5% cap"
        " -- record an --override only to keep measuring it",
    )
    with store.write(args.actor):
        try:
            insert_row(
                store,
                "kombucha_events",
                lot_id=int(row["id"]),
                event_on=event_on.isoformat(),
                kind="reading",
                ph_x100=ph,
                ta_g_l_x10=ta_x10,
                residual_sugar_g_l_x10=sugar_x10,
                alcohol_centi=alcohol,
                temperature_c_x10=temperature,
                override_reason=override or None,
                notes=optional_text(args.notes),
                created_at=now_iso(),
            )
        except sqlite3.IntegrityError as exc:
            raise conflict_or_validation(
                exc,
                f"lot {row['code']} already has a reading on {event_on.isoformat()}",
            ) from exc
        _audit(
            store,
            args.actor,
            "lot.read",
            "kombucha_lots",
            int(row["id"]),
            code=row["code"],
            ph=_fmt(ph, 100),
        )
    return {"lot": lot_view(store, get_lot(store, args.code), event_on)}


def flavour(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    row = get_lot(store, args.code)
    _status(row, ("brewing",), "flavouring follows first ferment, once")
    flavoured_on, override = on_date(args), optional_text(args.override)
    days = (flavoured_on - parse_date(str(row["started_on"]))).days
    _check(
        days >= MIN_BREW_DAYS or bool(override),
        f"{days} days is short for first ferment -- record an --override",
    )
    latest = _latest(_events(store, int(row["id"])))
    if latest is None:
        raise ValidationError("no reading on the lot; flavouring needs measured values")
    age = (flavoured_on - parse_date(str(latest["event_on"]))).days
    _check(0 <= age <= 3, "the latest reading is not within three days of flavouring")
    ph = int(latest["ph_x100"])
    _check(
        ph <= FLAVOUR_PH_X100[1],
        f"pH {_fmt(ph, 100)} is past 3.5; not safely acid, no override makes it so",
    )
    _band(ph, FLAVOUR_PH_X100, 100, "pH", override)
    ta_x10 = int(latest["ta_g_l_x10"])
    _band(ta_x10, TA_G_L_X10, 10, "acidity g/L", override)
    if latest["alcohol_centi"] is None:
        raise ValidationError(
            "the latest reading carries no alcohol to check the claim"
        )
    alcohol, claim = int(latest["alcohol_centi"]), str(row["claim"])
    _check(
        claim != "soft" or alcohol <= CLAIMS["soft"][1],
        f"alcohol {_fmt(alcohol, 100)}% is past the soft 0.5% cap; "
        "redeclare or discard",
    )
    _check(
        claim != "hard" or alcohol >= 200 or bool(override),
        f"alcohol {_fmt(alcohol, 100)}% is short of hard kombucha; "
        "record an --override",
    )
    kind = require_choice(args.kind, "kind", FLAVOUR_KINDS)
    pellicle = require_choice(args.pellicle, "pellicle", PELLICLE_FATES)
    volume_ml = int(row["volume_ml"])
    if kind == "plain":
        _check(
            args.volume_l is None and args.sugar_g_l is None,
            "a plain lot takes no addition; declare the kind it is",
        )
        name, addition_ml, addition_sugar_x10 = optional_text(args.name), 0, 0
    else:
        name = require_text(args.name, "name")
        _check(args.volume_l is not None, f"a {kind} flavouring declares --volume-l")
        addition_ml = _scaled(args.volume_l, "volume-l", 1000, 1)
        _check(
            addition_ml * 100 <= volume_ml * MAX_FLAVOUR_PCT,
            f"addition is {addition_ml * 100 // volume_ml}% of the lot,"
            f" past the {MAX_FLAVOUR_PCT}% a flavouring may be",
        )
        addition_sugar_x10 = (
            0
            if args.sugar_g_l is None
            else _scaled(args.sugar_g_l, "sugar-g-l", 10, 0, 1000)
        )
    blended_ml = volume_ml + addition_ml
    residual_x10 = int(latest["residual_sugar_g_l_x10"])
    # Volume-weighted blending: conserved quantities over the new volume.
    blended_sugar = (
        residual_x10 * volume_ml + addition_sugar_x10 * addition_ml
    ) // blended_ml
    return _save_lot(
        store,
        args,
        row,
        "lot.flavour",
        flavoured_on,
        audit={
            "kind": kind,
            "name": name,
            "blended_volume_l": _fmt(blended_ml, 1000),
            "blended_sugar_g_l": _fmt(blended_sugar, 10),
            "override": override or None,
        },
        status="flavouring",
        flavoured_on=flavoured_on.isoformat(),
        flavour_kind=kind,
        flavour_name=name,
        flavour_volume_ml=addition_ml,
        flavour_sugar_g_l_x10=addition_sugar_x10,
        pellicle=pellicle,
        blended_volume_ml=blended_ml,
        blended_sugar_g_l_x10=blended_sugar,
        override_reason=override or row["override_reason"],
    )


def stabilise(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    row = get_lot(store, args.code)
    _status(
        row,
        ("flavouring", "conditioning"),
        "stabilising follows flavouring; earlier it kills the culture",
    )
    if row["stabiliser"]:
        raise TransitionError(
            f"lot {row['code']} is already {row['stabiliser']}; decided once"
        )
    method = require_choice(args.method, "method", STABILISERS)
    stabilised_on = on_date(args)
    temp_x10 = minutes = units_x10 = pore_x100 = sorbate = None
    if method == "pasteurised":
        _check(
            args.temperature_c is not None and args.minutes is not None,
            "pasteurisation declares --temperature-c and --minutes",
        )
        temp_x10 = _scaled(args.temperature_c, "temperature-c", 10, 500, 900)
        minutes = _scaled(args.minutes, "minutes", 1, 1, 240)
        units_x10 = pasteurisation_units_x10(temp_x10, minutes)
        _check(
            units_x10 >= MIN_PASTEURISATION_UNITS_X10,
            f"{_fmt(units_x10, 10)} pasteurisation units is short of the 30 claimed",
        )
    elif method == "sterile-filtered":
        _check(
            args.pore_micron is not None, "sterile filtration declares --pore-micron"
        )
        pore_x100 = _scaled(args.pore_micron, "pore-micron", 100, 1, 100)
        _check(
            pore_x100 <= FILTER_PORE_MAX_X100,
            f"a {_fmt(pore_x100, 100)} micron membrane passes yeast; "
            "sterile is 0.45 or under",
        )
    else:
        _check(args.sorbate_mg_l is not None, "sorbate declares --sorbate-mg-l")
        sorbate = _scaled(args.sorbate_mg_l, "sorbate-mg-l", 1, 1, 1000)
        _check(
            sorbate <= SORBATE_MAX_MG_L,
            f"sorbate {sorbate} mg/L is past the {SORBATE_MAX_MG_L} mg/L ceiling",
        )
    return _save_lot(
        store,
        args,
        row,
        "lot.stabilise",
        stabilised_on,
        audit={"method": method},
        stabiliser=method,
        stabilised_on=stabilised_on.isoformat(),
        pasteurisation_temp_c_x10=temp_x10,
        pasteurisation_minutes=minutes,
        pasteurisation_units_x10=units_x10,
        filter_pore_micron_x100=pore_x100,
        sorbate_mg_l=sorbate,
    )


def condition(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    row = get_lot(store, args.code)
    _status(row, ("flavouring",), "conditioning seals a flavoured lot, once")
    conditioned_on, override = on_date(args), optional_text(args.override)
    flavoured_on = parse_date(str(row["flavoured_on"]))
    days = (conditioned_on - flavoured_on).days
    _check(
        days >= MIN_FLAVOUR_DAYS or bool(override),
        f"{days} days is short for flavouring to marry -- record an --override",
    )
    latest = _latest(_events(store, int(row["id"])))
    if latest is None or parse_date(str(latest["event_on"])) < flavoured_on:
        raise ValidationError(
            "no reading since flavouring; sealing needs flavoured values"
        )
    if latest["alcohol_centi"] is None:
        raise ValidationError("the latest reading carries no alcohol")
    alcohol = int(latest["alcohol_centi"])
    residual_x10 = int(latest["residual_sugar_g_l_x10"])
    package = require_choice(args.package, "package", tuple(PACKAGES))
    method = require_choice(args.method, "method", CARBONATION_METHODS)
    level = require_choice(args.carbonation, "carbonation", tuple(CARBONATION))
    target_x100 = _scaled(args.target_co2_vol, "target-co2-vol", 100, 0, 450)
    _band(target_x100, CARBONATION[level], 100, f"{level} target CO2 volumes")
    temperature = _scaled(args.temperature_c, "temperature-c", 10, 0, 400)
    blended_ml = int(row["blended_volume_ml"])
    conditioned_ml = (
        blended_ml
        if args.volume_l is None
        else _scaled(args.volume_l, "volume-l", 1000, 1)
    )
    _check(
        conditioned_ml <= blended_ml, "conditioned volume exceeds the blended volume"
    )
    stabiliser = row["stabiliser"]
    if method == "natural":
        _check(
            not stabiliser,
            f"lot is {stabiliser}; a dead culture cannot carbonate naturally",
        )
        _check(
            args.priming_sugar_g_l is not None,
            "natural conditioning declares --priming-sugar-g-l",
        )
        priming_x10 = _scaled(args.priming_sugar_g_l, "priming-sugar-g-l", 10, 0)
        _band(priming_x10, PRIMING_G_L_X10, 10, "priming sugar g/L")
        _check(
            residual_x10 <= SEAL_SUGAR_MAX_X10 or package != "glass-bottle",
            f"residual sugar {_fmt(residual_x10, 10)} g/L sealed live in glass"
            " is a refermentation hazard; stabilise it or keg it",
        )
        _check(
            residual_x10 <= SEAL_SUGAR_MAX_X10 or bool(override),
            f"residual sugar {_fmt(residual_x10, 10)} g/L is high to seal live"
            " -- record an --override",
        )
        co2_gain, alcohol_gain = priming_yield(priming_x10)
        predicted_co2 = residual_co2_x100(temperature) + co2_gain
        predicted_alcohol = alcohol + alcohol_gain
    else:
        _check(
            args.priming_sugar_g_l is None,
            "force carbonation takes no priming sugar; cylinder gas needs no ferment",
        )
        _check(
            package == "keg" or bool(stabiliser),
            f"a live lot in a {package} keeps fermenting; stabilise it or keg it",
        )
        priming_x10, predicted_co2, predicted_alcohol = 0, target_x100, alcohol
    _check(
        abs(predicted_co2 - target_x100) <= CO2_TARGET_TOLERANCE_X100,
        f"dose predicts {_fmt(predicted_co2, 100)} volumes against a"
        f" {_fmt(target_x100, 100)} target; adjust priming "
        f"({PRIMING_G_PER_VOL} g/L per vol)",
    )
    cap = PACKAGES[package]
    _check(
        predicted_co2 <= cap,
        f"predicted {_fmt(predicted_co2, 100)} volumes is past the {_fmt(cap, 100)}"
        f" safety cap of a {package}; pressure takes no override",
    )
    claim = str(row["claim"])
    _check(
        predicted_alcohol <= CLAIMS[claim][1],
        f"dose predicts {_fmt(predicted_alcohol, 100)}% alcohol, past the"
        f" {_fmt(CLAIMS[claim][1], 100)}% a {claim} claim may carry",
    )
    return _save_lot(
        store,
        args,
        row,
        "lot.condition",
        conditioned_on,
        audit={
            "package": package,
            "method": method,
            "predicted_co2_vol": _fmt(predicted_co2, 100),
            "predicted_alcohol_pct": _fmt(predicted_alcohol, 100),
            "override": override or None,
        },
        status="conditioning",
        conditioned_on=conditioned_on.isoformat(),
        package=package,
        carbonation_method=method,
        carbonation=level,
        priming_sugar_g_l_x10=priming_x10,
        target_co2_vol_x100=target_x100,
        predicted_co2_vol_x100=predicted_co2,
        predicted_alcohol_centi=predicted_alcohol,
        conditioned_volume_ml=conditioned_ml,
        override_reason=override or row["override_reason"],
    )


def finish(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    row = get_lot(store, args.code)
    _status(row, ("conditioning",), "only a conditioning lot can finish")
    finished_on, override = on_date(args), optional_text(args.override)
    method = str(row["carbonation_method"])
    days = (finished_on - parse_date(str(row["conditioned_on"]))).days
    _check(
        days >= MIN_CONDITION_DAYS[method] or bool(override),
        f"{days} days is short for {method} conditioning -- record an --override",
    )
    storage = require_choice(args.storage, "storage", STORAGES)
    ph = _scaled(args.ph, "ph", 100, 200, 600)
    _check(
        ph <= FINISH_PH_X100[1],
        f"final pH {_fmt(ph, 100)} is past 3.5; not safely acid, not finished",
    )
    _band(ph, FINISH_PH_X100, 100, "final pH", override)
    ta_x10 = _scaled(args.ta_g_l, "ta-g-l", 10, 0, 200)
    _band(ta_x10, TA_G_L_X10, 10, "final acidity g/L", override)
    sugar_x10 = _scaled(args.residual_sugar_g_l, "residual-sugar-g-l", 10, 0, 1000)
    style = str(row["style"])
    _band(
        sugar_x10, STYLE_SUGAR_X10[style], 10, f"{style} residual sugar g/L", override
    )
    alcohol = _scaled(args.alcohol_pct, "alcohol-pct", 100, 0, 1000)
    claim = str(row["claim"])
    claim_low, claim_high = CLAIMS[claim]
    _check(
        claim_low <= alcohol <= claim_high,
        f"final alcohol {_fmt(alcohol, 100)}% is outside the {claim} claim"
        f" {_fmt(claim_low, 100)}-{_fmt(claim_high, 100)}%; "
        "the label takes no override",
    )
    predicted_alcohol = int(row["predicted_alcohol_centi"])
    _check(
        abs(alcohol - predicted_alcohol) <= ALCOHOL_TOLERANCE_CENTI or bool(override),
        f"alcohol {_fmt(alcohol, 100)}% drifts from the {_fmt(predicted_alcohol, 100)}%"
        " predicted -- record an --override",
    )
    co2_x100 = _scaled(args.co2_vol, "co2-vol", 100, 0, 450)
    cap = PACKAGES[str(row["package"])]
    _check(
        co2_x100 <= cap,
        f"measured {_fmt(co2_x100, 100)} volumes is past the {_fmt(cap, 100)} cap"
        f" of a {row['package']}; that package does not leave the building",
    )
    predicted_co2 = int(row["predicted_co2_vol_x100"])
    _check(
        abs(co2_x100 - predicted_co2) <= CO2_FINISH_TOLERANCE_X100 or bool(override),
        f"carbonation {_fmt(co2_x100, 100)} volumes drifts from the"
        f" {_fmt(predicted_co2, 100)} predicted -- record an --override",
    )
    _check(
        storage != "ambient"
        or bool(row["stabiliser"])
        or sugar_x10 <= AMBIENT_SUGAR_MAX_X10,
        "a live lot with sugar left does not sit at ambient; stabilise or refrigerate",
    )
    final_ml = _scaled(args.final_volume_l, "final-volume-l", 1000, 1)
    _check(
        final_ml <= int(row["conditioned_volume_ml"]),
        "final volume exceeds the conditioned volume",
    )
    return _save_lot(
        store,
        args,
        row,
        "lot.finish",
        finished_on,
        audit={"claim": claim, "storage": storage},
        status="finished",
        finished_on=finished_on.isoformat(),
        storage=storage,
        final_volume_ml=final_ml,
        final_ph_x100=ph,
        final_ta_g_l_x10=ta_x10,
        final_sugar_g_l_x10=sugar_x10,
        final_alcohol_centi=alcohol,
        final_co2_vol_x100=co2_x100,
        override_reason=override or row["override_reason"],
    )


def discard(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    row = get_lot(store, args.code)
    _status(row, ("brewing", "flavouring", "conditioning"), "it cannot be discarded")
    reason = require_text(args.reason, "reason")
    return _save_lot(
        store,
        args,
        row,
        "lot.discard",
        audit={"reason": reason},
        status="discarded",
        discard_reason=reason,
    )


def list_lots(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    sql = (
        "SELECT l.*, ve.code AS vessel_code, ve.kind AS vessel_kind,"
        " ve.capacity_ml AS vessel_capacity_ml FROM kombucha_lots l"
        " JOIN vessels ve ON ve.id = l.vessel_id WHERE 1 = 1"
    )
    params: list[Any] = []
    for value, column, choices in (
        (args.status, "status", LOT_STATUSES),
        (args.claim, "claim", tuple(CLAIMS)),
        (args.tea, "tea", TEAS),
    ):
        if value:
            sql += f" AND l.{column} = ?"
            params.append(require_choice(value, column, choices))
    as_of = parse_date(args.as_of, "as-of") if args.as_of else date.today()
    rows = store.all(sql + " ORDER BY l.started_on DESC, l.id DESC", tuple(params))
    return {"lots": [lot_view(store, row, as_of) for row in rows]}


def kinds(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    def band(values: tuple[int, int], scale: int) -> list[str]:
        return [_fmt(v, scale) for v in values]

    return {
        "teas": list(TEAS),
        "claims": {c: {"alcohol_pct": band(b, 100)} for c, b in CLAIMS.items()},
        "styles": {
            s: {"residual_sugar_g_l": band(STYLE_SUGAR_X10[s], 10)} for s in STYLES
        },
        "sugar_g_l": band(SUGAR_G_L_X10, 10),
        "tea_g_l": band(TEA_G_L_X10, 10),
        "starter_pct": band(STARTER_PCT_X10, 10),
        "starter_ph_max": _fmt(STARTER_PH_MAX_X100, 100),
        "initial_ph": band(INITIAL_PH_X100, 100),
        "max_fill_pct": MAX_FILL_PCT,
        "flavour_kinds": list(FLAVOUR_KINDS),
        "carbonation": {k: {"co2_vol": band(b, 100)} for k, b in CARBONATION.items()},
        "packages": {p: {"co2_vol_cap": _fmt(cap, 100)} for p, cap in PACKAGES.items()},
        "priming": {
            "sugar_g_l": band(PRIMING_G_L_X10, 10),
            "g_per_co2_vol": PRIMING_G_PER_VOL,
            "g_per_alcohol_pct": SUGAR_G_PER_ALCOHOL_PCT,
        },
        "stabilisers": list(STABILISERS),
        "min_pasteurisation_units": _fmt(MIN_PASTEURISATION_UNITS_X10, 10),
        "filter_pore_max_micron": _fmt(FILTER_PORE_MAX_X100, 100),
        "sorbate_max_mg_l": SORBATE_MAX_MG_L,
    }


def report(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    as_of = parse_date(args.as_of, "as-of") if args.as_of else date.today()
    rows = store.all(
        "SELECT l.*, ve.code AS vessel_code, ve.kind AS vessel_kind,"
        " ve.capacity_ml AS vessel_capacity_ml FROM kombucha_lots l"
        " JOIN vessels ve ON ve.id = l.vessel_id ORDER BY l.started_on, l.id"
    )
    views = [lot_view(store, row, as_of) for row in rows]
    finished = [v for v in views if v["status"] == "finished"]
    return {
        "as_of": as_of.isoformat(),
        "lots": len(views),
        **{s: sum(1 for v in views if v["status"] == s) for s in LOT_STATUSES},
        "finished_by_claim": {
            c: sum(1 for v in finished if v["claim"] == c) for c in CLAIMS
        },
        "flagged": [v for v in views if v["flags"]],
        "finished_volume_l": _fmt(
            sum(
                int(r["final_volume_ml"] or 0)
                for r in rows
                if r["status"] == "finished"
            ),
            1000,
        ),
    }


def register(sub: argparse._SubParsersAction[Any]) -> None:
    top = sub.add_parser(
        "kombucha", help="kombucha: SCOBY acidification, flavouring, second ferment"
    ).add_subparsers(dest="kombucha_command", required=True)
    p = top.add_parser("start", help="pitch a SCOBY into sweet tea")
    p.add_argument("code")
    p.add_argument("--vessel", required=True)
    p.add_argument("--tea", required=True, choices=TEAS)
    p.add_argument("--claim", required=True, choices=tuple(CLAIMS))
    p.add_argument("--style", required=True, choices=STYLES)
    p.add_argument("--volume-l", required=True)
    p.add_argument("--sugar-g-l", required=True)
    p.add_argument("--tea-g-l", required=True)
    p.add_argument("--starter-volume-l", required=True)
    p.add_argument("--starter-ph", required=True)
    p.add_argument("--initial-ph", required=True)
    p.add_argument("--scoby-generation", required=True)
    p.add_argument("--override", help="recorded reason for crossing a rule")
    p.add_argument("--on", help="pitched YYYY-MM-DD")
    p.add_argument("--notes")
    p.set_defaults(handler=start)
    p = top.add_parser("read", help="record an acidification reading")
    p.add_argument("code")
    p.add_argument("--ph", required=True)
    p.add_argument("--ta-g-l", required=True)
    p.add_argument("--residual-sugar-g-l", required=True)
    p.add_argument("--alcohol-pct")
    p.add_argument("--temperature-c", required=True)
    p.add_argument("--override", help="recorded reason for crossing a rule")
    p.add_argument("--on", help="read YYYY-MM-DD")
    p.add_argument("--notes")
    p.set_defaults(handler=read)
    p = top.add_parser("flavour", help="flavour after first ferment")
    p.add_argument("code")
    p.add_argument("--kind", required=True, choices=FLAVOUR_KINDS)
    p.add_argument("--name")
    p.add_argument("--volume-l", help="addition volume")
    p.add_argument("--sugar-g-l", help="addition sugar")
    p.add_argument("--pellicle", required=True, choices=PELLICLE_FATES)
    p.add_argument("--override", help="recorded reason for crossing a rule")
    p.add_argument("--on", help="flavoured YYYY-MM-DD")
    p.set_defaults(handler=flavour)
    p = top.add_parser("stabilise", help="pasteurise, filter or sorbate")
    p.add_argument("code")
    p.add_argument("--method", required=True, choices=STABILISERS)
    p.add_argument("--temperature-c", help="pasteurisation hold")
    p.add_argument("--minutes", help="pasteurisation hold")
    p.add_argument("--pore-micron", help="sterile filter membrane")
    p.add_argument("--sorbate-mg-l", help="sorbate dose")
    p.add_argument("--on", help="stabilised YYYY-MM-DD")
    p.set_defaults(handler=stabilise)
    p = top.add_parser("condition", help="seal for second ferment")
    p.add_argument("code")
    p.add_argument("--package", required=True, choices=tuple(PACKAGES))
    p.add_argument("--method", required=True, choices=CARBONATION_METHODS)
    p.add_argument("--carbonation", required=True, choices=tuple(CARBONATION))
    p.add_argument("--target-co2-vol", required=True)
    p.add_argument("--priming-sugar-g-l")
    p.add_argument("--temperature-c", required=True)
    p.add_argument("--volume-l", help="conditioned volume, default blended")
    p.add_argument("--override", help="recorded reason for crossing a rule")
    p.add_argument("--on", help="conditioned YYYY-MM-DD")
    p.set_defaults(handler=condition)
    p = top.add_parser("finish", help="finish after conditioning")
    p.add_argument("code")
    p.add_argument("--storage", required=True, choices=STORAGES)
    p.add_argument("--ph", required=True)
    p.add_argument("--ta-g-l", required=True)
    p.add_argument("--residual-sugar-g-l", required=True)
    p.add_argument("--alcohol-pct", required=True)
    p.add_argument("--co2-vol", required=True)
    p.add_argument("--final-volume-l", required=True)
    p.add_argument("--override", help="recorded reason for crossing a rule")
    p.add_argument("--on", help="finished YYYY-MM-DD")
    p.set_defaults(handler=finish)
    p = top.add_parser("discard", help="discard a lot")
    p.add_argument("code")
    p.add_argument("--reason", required=True)
    p.set_defaults(handler=discard)
    p = top.add_parser("list", help="list kombucha lots")
    p.add_argument("--status", choices=LOT_STATUSES)
    p.add_argument("--claim", choices=tuple(CLAIMS))
    p.add_argument("--tea", choices=TEAS)
    p.add_argument("--as-of")
    p.set_defaults(handler=list_lots)
    p = top.add_parser("kinds", help="claims, ratios and safety caps")
    p.set_defaults(handler=kinds)
    p = top.add_parser("report", help="kombucha across claims")
    p.add_argument("--as-of")
    p.set_defaults(handler=report)
