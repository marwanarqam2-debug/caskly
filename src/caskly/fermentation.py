"""Fermentation monitoring: lab readings, additions and malolactic.

Lab readings are the cellar's memory: Brix, pH, titratable and
volatile acidity, free/total SO2, alcohol and temperature, each
stored as a scaled integer. On top of the raw readings this module
answers the questions a winemaker actually asks:

* Is this ferment healthy, sluggish, stuck or dry? Judged from the
  Brix drop between the first and latest readings and the recent
  rate of fall.
* How much alcohol has the sugar drop produced? Estimated at the
  standard rule of thumb, roughly 0.55 %vol per degree Brix
  consumed, and labelled an estimate.
* Is the wine protected by its SO2? Molecular SO2 -- the fraction
  that actually inhibits microbes -- is computed from free SO2 and
  pH (pKa 1.81) and compared with the usual 0.5 mg/L target.
* How much potassium metabisulfite (57% SO2 by weight) brings free
  SO2 to a target, given the lot volume?

Cellar additions (yeast, nutrient, SO2, acid, sugar, enzyme, fining)
accept either a total amount or a dose rate per hectolitre, which is
converted against the lot's current volume. Malolactic fermentation
is tracked per lot with its own small state machine.
"""

from __future__ import annotations

import argparse
import sqlite3
from datetime import date
from typing import Any

from caskly.cellar import get_lot
from caskly.errors import (
    NotFoundError,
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
    require_choice,
    require_int,
    require_text,
)

ADDITION_KINDS = (
    "yeast",
    "nutrient",
    "so2",
    "acid",
    "sugar",
    "enzyme",
    "fining",
    "other",
)
MLF_STATUSES = ("not_started", "in_progress", "complete", "blocked")
MLF_TRANSITIONS: dict[str, tuple[str, ...]] = {
    "not_started": ("in_progress", "blocked"),
    "in_progress": ("complete", "blocked"),
    "blocked": ("in_progress",),
    "complete": (),
}

# Winemaking reference points (documented estimates, not measurements).
ALCOHOL_PER_BRIX = 0.55  # %vol produced per degree Brix consumed
MOLECULAR_SO2_TARGET_MG_L = 0.5
SO2_PKA = 1.81
KMS_SO2_FRACTION = 0.57  # potassium metabisulfite is ~57% SO2
VA_WARNING_X100 = 70  # 0.70 g/L volatile acidity
TOTAL_SO2_WARNING_MG_L = 200
DRY_BRIX_X10 = 5  # at or below 0.5 Brix a ferment reads dry
STUCK_MIN_DAYS = 3
STUCK_MAX_DROP_X10 = 2  # <0.2 Brix fall over the stuck window
SLUGGISH_RATE_X10_PER_DAY = 5  # <0.5 Brix/day while still sweet


def _reading_view(row: sqlite3.Row) -> dict[str, Any]:
    data = row_dict(row) or {}
    for field, scale, name in (
        ("brix_x10", 10, "brix"),
        ("ph_x100", 100, "ph"),
        ("ta_x100", 100, "ta_g_l"),
        ("va_x100", 100, "va_g_l"),
        ("alcohol_x10", 10, "alcohol_pct"),
        ("temp_c_x10", 10, "temp_c"),
    ):
        value = data.pop(field, None)
        data[name] = None if value is None else format_scaled(int(value), scale)
    return data


def _warnings(row: sqlite3.Row) -> list[str]:
    warnings: list[str] = []
    if row["va_x100"] is not None and int(row["va_x100"]) > VA_WARNING_X100:
        warnings.append(
            f"volatile acidity {format_scaled(int(row['va_x100']), 100)} g/L "
            "is above the 0.70 g/L warning level"
        )
    if (
        row["total_so2_mg_l"] is not None
        and int(row["total_so2_mg_l"]) > TOTAL_SO2_WARNING_MG_L
    ):
        warnings.append(
            f"total SO2 {row['total_so2_mg_l']} mg/L is above "
            f"{TOTAL_SO2_WARNING_MG_L} mg/L; check the legal limit "
            "for the style and market"
        )
    if row["ph_x100"] is not None and not 280 <= int(row["ph_x100"]) <= 400:
        warnings.append(
            f"pH {format_scaled(int(row['ph_x100']), 100)} is outside the "
            "usual 2.80-4.00 wine range"
        )
    if (
        row["free_so2_mg_l"] is not None
        and row["total_so2_mg_l"] is not None
        and int(row["free_so2_mg_l"]) > int(row["total_so2_mg_l"])
    ):
        warnings.append("free SO2 exceeds total SO2; one reading is wrong")
    return warnings


def molecular_so2_mg_l(free_so2_mg_l: int, ph_x100: int) -> float:
    """Molecular (antimicrobial) SO2 from free SO2 and pH."""
    ph = ph_x100 / 100
    return round(free_so2_mg_l / (1 + 10 ** (ph - SO2_PKA)), 3)


# ----------------------------------------------------------------- lab input


def add_reading(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    lot = get_lot(store, args.lot)
    if lot["status"] in ("bottled", "archived"):
        raise TransitionError(
            f"lot {lot['code']} is {lot['status']}; no new lab readings"
        )
    taken = parse_date(args.on, "on")
    if lot["started_on"] and taken < date.fromisoformat(str(lot["started_on"])):
        raise ValidationError(
            f"reading date {taken} is before lot {lot['code']} "
            f"started ({lot['started_on']})"
        )

    def scaled(
        value: str | None, field: str, scale: int, lo: int, hi: int
    ) -> int | None:
        if value is None:
            return None
        return parse_scaled(value, field, scale, minimum=lo, maximum=hi)

    values = {
        "brix_x10": scaled(args.brix, "brix", 10, -20, 400),
        "ph_x100": scaled(args.ph, "ph", 100, 200, 600),
        "ta_x100": scaled(args.ta, "ta", 100, 0, 3000),
        "va_x100": scaled(args.va, "va", 100, 0, 500),
        "free_so2_mg_l": (
            None
            if args.free_so2 is None
            else require_int(args.free_so2, "free-so2", minimum=0, maximum=500)
        ),
        "total_so2_mg_l": (
            None
            if args.total_so2 is None
            else require_int(args.total_so2, "total-so2", minimum=0, maximum=1000)
        ),
        "alcohol_x10": scaled(args.alcohol, "alcohol", 10, 0, 250),
        "temp_c_x10": scaled(args.temp_c, "temp-c", 10, -50, 500),
    }
    if all(value is None for value in values.values()):
        raise ValidationError(
            "a lab reading needs at least one measurement "
            "(--brix/--ph/--ta/--va/--free-so2/--total-so2/--alcohol/--temp-c)"
        )
    with store.write(args.actor):
        cur = store.conn.execute(
            "INSERT INTO lab_readings (lot_id, taken_on, brix_x10, ph_x100,"
            " ta_x100, va_x100, free_so2_mg_l, total_so2_mg_l, alcohol_x10,"
            " temp_c_x10, notes, created_at)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                lot["id"],
                taken.isoformat(),
                values["brix_x10"],
                values["ph_x100"],
                values["ta_x100"],
                values["va_x100"],
                values["free_so2_mg_l"],
                values["total_so2_mg_l"],
                values["alcohol_x10"],
                values["temp_c_x10"],
                optional_text(args.notes),
                now_iso(),
            ),
        )
        reading_id = int(cur.lastrowid or 0)
        store.audit(
            args.actor,
            "fermentation.lab_reading",
            "wine_lot",
            int(lot["id"]),
            {"code": lot["code"], "taken_on": taken.isoformat()},
        )
    row = store.one("SELECT * FROM lab_readings WHERE id = ?", (reading_id,))
    if row is None:  # pragma: no cover - just inserted
        raise NotFoundError(f"no lab reading {reading_id}")
    return {
        "lot_code": lot["code"],
        "reading": _reading_view(row),
        "warnings": _warnings(row),
    }


def list_readings(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    lot = get_lot(store, args.lot)
    sql = "SELECT * FROM lab_readings WHERE lot_id = ?"
    params: list[Any] = [lot["id"]]
    if args.since:
        sql += " AND taken_on >= ?"
        params.append(parse_date(args.since, "since").isoformat())
    rows = store.all(sql + " ORDER BY taken_on, id", tuple(params))
    return {
        "lot_code": lot["code"],
        "readings": [_reading_view(row) for row in rows],
    }


def _latest_reading(store: Store, lot_id: int) -> sqlite3.Row | None:
    return store.one(
        "SELECT * FROM lab_readings WHERE lot_id = ?"
        " ORDER BY taken_on DESC, id DESC LIMIT 1",
        (lot_id,),
    )


def latest_readings(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    if args.lot:
        lots = [get_lot(store, args.lot)]
    else:
        lots = store.all(
            "SELECT l.*, v.code AS vessel_code,"
            " v.capacity_ml AS vessel_capacity_ml, vr.name AS variety_name"
            " FROM wine_lots l LEFT JOIN vessels v ON v.id = l.vessel_id"
            " LEFT JOIN varieties vr ON vr.id = l.variety_id"
            " WHERE l.status NOT IN ('bottled', 'archived') ORDER BY l.code"
        )
    entries = []
    for lot in lots:
        row = _latest_reading(store, int(lot["id"]))
        entries.append(
            {
                "lot_code": lot["code"],
                "lot_status": lot["status"],
                "reading": None if row is None else _reading_view(row),
                "warnings": [] if row is None else _warnings(row),
            }
        )
    return {"latest": entries}


# ----------------------------------------------------------------- additions


def add_addition(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    lot = get_lot(store, args.lot)
    if lot["status"] in ("bottled", "archived"):
        raise TransitionError(f"lot {lot['code']} is {lot['status']}; no additions")
    if bool(args.amount_g) == bool(args.dose_g_per_hl):
        raise ValidationError("pass exactly one of --amount-g or --dose-g-per-hl")
    if args.amount_g:
        amount_mg = parse_scaled(args.amount_g, "amount-g", 1000, minimum=1)
        dose_note = None
    else:
        if int(lot["volume_ml"]) == 0:
            raise ValidationError(
                f"lot {lot['code']} is empty; a dose rate needs a volume"
            )
        rate_mg_per_hl = parse_scaled(
            args.dose_g_per_hl, "dose-g-per-hl", 1000, minimum=1
        )
        # mg = (mg/hL) * (ml / 100_000 ml per hL), rounded to nearest mg.
        amount_mg = round(rate_mg_per_hl * int(lot["volume_ml"]) / 100_000)
        if amount_mg <= 0:
            raise ValidationError("dose rate rounds to nothing at this volume")
        dose_note = f"{args.dose_g_per_hl} g/hL"
    added_on = parse_date(args.on, "on") if args.on else None
    if (
        added_on is not None
        and lot["started_on"]
        and added_on < date.fromisoformat(str(lot["started_on"]))
    ):
        raise ValidationError(
            f"addition date {added_on} is before lot {lot['code']} started"
        )
    with store.write(args.actor):
        cur = store.conn.execute(
            "INSERT INTO cellar_additions (lot_id, added_on, kind, product,"
            " amount_mg, dose_note, notes, created_at)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (
                lot["id"],
                None if added_on is None else added_on.isoformat(),
                require_choice(args.kind, "kind", ADDITION_KINDS),
                require_text(args.product, "product"),
                amount_mg,
                dose_note or "",
                optional_text(args.notes),
                now_iso(),
            ),
        )
        addition_id = int(cur.lastrowid or 0)
        store.audit(
            args.actor,
            "fermentation.addition",
            "wine_lot",
            int(lot["id"]),
            {
                "code": lot["code"],
                "kind": args.kind,
                "product": args.product,
                "amount_g": format_scaled(amount_mg, 1000),
            },
        )
    row = store.one("SELECT * FROM cellar_additions WHERE id = ?", (addition_id,))
    if row is None:  # pragma: no cover - just inserted
        raise NotFoundError(f"no addition {addition_id}")
    return {"lot_code": lot["code"], "addition": _addition_view(row)}


def _addition_view(row: sqlite3.Row) -> dict[str, Any]:
    data = row_dict(row) or {}
    data["amount_g"] = format_scaled(int(data.pop("amount_mg")), 1000)
    return data


def list_additions(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    lot = get_lot(store, args.lot)
    sql = "SELECT * FROM cellar_additions WHERE lot_id = ?"
    params: list[Any] = [lot["id"]]
    if args.kind:
        sql += " AND kind = ?"
        params.append(require_choice(args.kind, "kind", ADDITION_KINDS))
    rows = store.all(sql + " ORDER BY added_on, id", tuple(params))
    totals: dict[str, int] = {}
    for row in rows:
        totals[str(row["kind"])] = totals.get(str(row["kind"]), 0) + int(
            row["amount_mg"]
        )
    return {
        "lot_code": lot["code"],
        "additions": [_addition_view(row) for row in rows],
        "totals_g_by_kind": {
            kind: format_scaled(mg, 1000) for kind, mg in sorted(totals.items())
        },
    }


# ----------------------------------------------------------------------- MLF


def set_mlf(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    lot = get_lot(store, args.lot)
    target = require_choice(args.status, "status", MLF_STATUSES)
    current = store.one("SELECT * FROM malolactic WHERE lot_id = ?", (lot["id"],))
    current_status = "not_started" if current is None else str(current["status"])
    if target not in MLF_TRANSITIONS[current_status]:
        raise TransitionError(
            f"malolactic for lot {lot['code']} cannot go from "
            f"{current_status} to {target}"
        )
    if target == "in_progress" and lot["status"] not in (
        "fermenting",
        "ageing",
        "ready",
    ):
        raise TransitionError(
            f"lot {lot['code']} is {lot['status']}; malolactic needs a "
            "fermenting or ageing lot"
        )
    on = parse_date(args.on, "on") if args.on else None
    started_on = None if current is None else current["started_on"]
    completed_on = None if current is None else current["completed_on"]
    if target == "in_progress" and current_status == "not_started":
        started_on = None if on is None else on.isoformat()
    if target == "complete":
        completed_on = None if on is None else on.isoformat()
        if (
            started_on
            and completed_on
            and date.fromisoformat(str(completed_on))
            < date.fromisoformat(str(started_on))
        ):
            raise ValidationError("malolactic completion is before its start")
    strain = optional_text(args.strain) or (
        "" if current is None else str(current["strain"])
    )
    with store.write(args.actor):
        try:
            store.conn.execute(
                "INSERT INTO malolactic (lot_id, status, strain, started_on,"
                " completed_on, notes, created_at) VALUES (?, ?, ?, ?, ?, ?, ?)"
                " ON CONFLICT(lot_id) DO UPDATE SET status = excluded.status,"
                " strain = excluded.strain, started_on = excluded.started_on,"
                " completed_on = excluded.completed_on,"
                " notes = excluded.notes",
                (
                    lot["id"],
                    target,
                    strain,
                    started_on,
                    completed_on,
                    optional_text(args.notes),
                    now_iso(),
                ),
            )
        except sqlite3.IntegrityError as exc:
            raise conflict_or_validation(exc, "malolactic record conflict") from exc
        store.audit(
            args.actor,
            "fermentation.mlf",
            "wine_lot",
            int(lot["id"]),
            {"code": lot["code"], "to": target},
        )
    return {"lot_code": lot["code"], "malolactic": _mlf_view(store, int(lot["id"]))}


def _mlf_view(store: Store, lot_id: int) -> dict[str, Any]:
    row = store.one("SELECT * FROM malolactic WHERE lot_id = ?", (lot_id,))
    if row is None:
        return {
            "status": "not_started",
            "strain": "",
            "started_on": None,
            "completed_on": None,
        }
    data = row_dict(row) or {}
    data.pop("id", None)
    data.pop("lot_id", None)
    data.pop("created_at", None)
    return data


# -------------------------------------------------------------------- report


def _ferment_assessment(store: Store, lot: sqlite3.Row) -> dict[str, Any]:
    rows = store.all(
        "SELECT * FROM lab_readings WHERE lot_id = ? AND brix_x10 IS NOT NULL"
        " ORDER BY taken_on, id",
        (lot["id"],),
    )
    latest = _latest_reading(store, int(lot["id"]))
    result: dict[str, Any] = {
        "lot_code": lot["code"],
        "lot_status": lot["status"],
        "vintage": lot["vintage"],
        "volume_l": format_scaled(int(lot["volume_ml"]), 1000),
        "brix_readings": len(rows),
        "malolactic": _mlf_view(store, int(lot["id"])),
        "warnings": [] if latest is None else _warnings(latest),
    }
    if latest is not None:
        result["latest_reading"] = _reading_view(latest)
        if latest["free_so2_mg_l"] is not None and latest["ph_x100"] is not None:
            molecular = molecular_so2_mg_l(
                int(latest["free_so2_mg_l"]), int(latest["ph_x100"])
            )
            result["molecular_so2_mg_l"] = molecular
            result["so2_protection"] = (
                "adequate"
                if molecular >= MOLECULAR_SO2_TARGET_MG_L
                else "below 0.5 mg/L molecular target"
            )
    if not rows:
        result["assessment"] = "no Brix readings yet"
        return result
    first, last = rows[0], rows[-1]
    first_day = date.fromisoformat(str(first["taken_on"]))
    last_day = date.fromisoformat(str(last["taken_on"]))
    days = (last_day - first_day).days
    drop_x10 = int(first["brix_x10"]) - int(last["brix_x10"])
    result.update(
        {
            "first_brix": format_scaled(int(first["brix_x10"]), 10),
            "latest_brix": format_scaled(int(last["brix_x10"]), 10),
            "brix_drop": format_scaled(drop_x10, 10),
            "days_tracked": days,
            "estimated_alcohol_pct": round(max(drop_x10, 0) / 10 * ALCOHOL_PER_BRIX, 2),
        }
    )
    if days > 0:
        result["brix_drop_per_day"] = round(drop_x10 / 10 / days, 3)
    # Recent rate: from the last reading at least STUCK_MIN_DAYS older.
    recent_drop: int | None = None
    recent_days = 0
    for row in reversed(rows[:-1]):
        gap = (last_day - date.fromisoformat(str(row["taken_on"]))).days
        if gap >= STUCK_MIN_DAYS:
            recent_drop = int(row["brix_x10"]) - int(last["brix_x10"])
            recent_days = gap
            break
    if int(last["brix_x10"]) <= DRY_BRIX_X10:
        assessment = "dry"
    elif (
        lot["status"] == "fermenting"
        and recent_drop is not None
        and recent_drop <= STUCK_MAX_DROP_X10
    ):
        assessment = (
            f"stuck: Brix fell only {format_scaled(recent_drop, 10)} "
            f"in {recent_days} days while still sweet"
        )
    elif (
        lot["status"] == "fermenting"
        and days > 0
        and drop_x10 * 1.0 / days < SLUGGISH_RATE_X10_PER_DAY
    ):
        assessment = "sluggish: Brix is falling slowly while still sweet"
    elif lot["status"] == "fermenting":
        assessment = "active"
    else:
        assessment = f"not fermenting ({lot['status']})"
    result["assessment"] = assessment
    return result


def ferment_report(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    if args.lot:
        lots = [get_lot(store, args.lot)]
    else:
        lots = store.all(
            "SELECT l.*, v.code AS vessel_code,"
            " v.capacity_ml AS vessel_capacity_ml, vr.name AS variety_name"
            " FROM wine_lots l LEFT JOIN vessels v ON v.id = l.vessel_id"
            " LEFT JOIN varieties vr ON vr.id = l.variety_id"
            " WHERE l.status IN ('must', 'fermenting', 'ageing')"
            " ORDER BY l.code"
        )
    return {"ferments": [_ferment_assessment(store, lot) for lot in lots]}


def so2_dose(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    """Potassium metabisulfite needed to reach a free-SO2 target."""
    lot = get_lot(store, args.lot)
    target = require_int(args.target_free, "target-free", minimum=0, maximum=500)
    latest = _latest_reading(store, int(lot["id"]))
    current = (
        0
        if latest is None or latest["free_so2_mg_l"] is None
        else int(latest["free_so2_mg_l"])
    )
    if args.current_free is not None:
        current = require_int(args.current_free, "current-free", minimum=0, maximum=500)
    volume_ml = int(lot["volume_ml"])
    deficit = max(target - current, 0)
    so2_mg = deficit * volume_ml / 1000  # mg/L * L
    kms_g = so2_mg / KMS_SO2_FRACTION / 1000
    result: dict[str, Any] = {
        "lot_code": lot["code"],
        "volume_l": format_scaled(volume_ml, 1000),
        "current_free_so2_mg_l": current,
        "target_free_so2_mg_l": target,
        "deficit_mg_l": deficit,
        "kms_to_add_g": round(kms_g, 2),
        "note": (
            "assumes every added mg/L stays free; real binding means "
            "re-measure after mixing and settling"
        ),
    }
    if latest is not None and latest["ph_x100"] is not None:
        result["molecular_at_target_mg_l"] = molecular_so2_mg_l(
            target, int(latest["ph_x100"])
        )
    return result


# ----------------------------------------------------------------------- CLI


def register(sub: argparse._SubParsersAction[Any]) -> None:
    lab = sub.add_parser("lab", help="lab readings").add_subparsers(
        dest="lab_command", required=True
    )
    p = lab.add_parser("add", help="record a lab reading for a lot")
    p.add_argument("--lot", required=True)
    p.add_argument("--on", required=True, help="YYYY-MM-DD")
    p.add_argument("--brix")
    p.add_argument("--ph")
    p.add_argument("--ta", help="titratable acidity g/L")
    p.add_argument("--va", help="volatile acidity g/L")
    p.add_argument("--free-so2", type=int, help="mg/L")
    p.add_argument("--total-so2", type=int, help="mg/L")
    p.add_argument("--alcohol", help="percent by volume")
    p.add_argument("--temp-c")
    p.add_argument("--notes")
    p.set_defaults(handler=add_reading)
    p = lab.add_parser("list", help="readings for a lot, oldest first")
    p.add_argument("--lot", required=True)
    p.add_argument("--since")
    p.set_defaults(handler=list_readings)
    p = lab.add_parser("latest", help="latest reading per live lot")
    p.add_argument("--lot")
    p.set_defaults(handler=latest_readings)
    p = lab.add_parser("so2", help="KMS dose to reach a free-SO2 target")
    p.add_argument("--lot", required=True)
    p.add_argument("--target-free", type=int, required=True, help="mg/L")
    p.add_argument("--current-free", type=int, help="mg/L override")
    p.set_defaults(handler=so2_dose)

    addition = sub.add_parser("addition", help="cellar additions").add_subparsers(
        dest="addition_command", required=True
    )
    p = addition.add_parser("add", help="record an addition to a lot")
    p.add_argument("--lot", required=True)
    p.add_argument("--kind", choices=ADDITION_KINDS, required=True)
    p.add_argument("--product", required=True)
    p.add_argument("--amount-g")
    p.add_argument("--dose-g-per-hl")
    p.add_argument("--on")
    p.add_argument("--notes")
    p.set_defaults(handler=add_addition)
    p = addition.add_parser("list", help="additions for a lot with totals")
    p.add_argument("--lot", required=True)
    p.add_argument("--kind", choices=ADDITION_KINDS)
    p.set_defaults(handler=list_additions)

    mlf = sub.add_parser("mlf", help="malolactic fermentation").add_subparsers(
        dest="mlf_command", required=True
    )
    p = mlf.add_parser("set", help="move malolactic state for a lot")
    p.add_argument("--lot", required=True)
    p.add_argument("status", choices=MLF_STATUSES)
    p.add_argument("--strain")
    p.add_argument("--on")
    p.add_argument("--notes")
    p.set_defaults(handler=set_mlf)

    p = sub.add_parser("ferment", help="fermentation health report for live lots")
    p.add_argument("--lot")
    p.set_defaults(handler=ferment_report)
