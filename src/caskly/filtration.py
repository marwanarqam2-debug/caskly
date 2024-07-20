"""Clarification and filtration: media, filterability, and runs.

Filtration is where a wine either becomes bottling-ready or quietly
loses aroma, volume and a day to a blinded membrane. This module
records the evidence and the physics rather than a diary note that
the wine "was filtered":

* Filter media are catalogued by kind -- pad sheet, lenticular,
  membrane cartridge, crossflow membrane, diatomaceous earth,
  perlite and cellulose -- each stating only the specification its
  kind actually has. Depth media (earth, perlite, cellulose) have
  no pore size and may not invent one; sheet and membrane media
  must state theirs, because a sterile claim is a pore-size claim:
  at or under 0.45 micron is sterile grade, and only sterile-grade
  membrane or lenticular media may be planned for sterile bottling
  or microbial stabilisation. Lees recovery belongs to earth or
  crossflow, which can take solids a polishing pad cannot.
* Filterability tests time the two halves of a sample through a
  stated membrane. The plugging ratio (second half over first)
  derives the verdict -- easy, moderate, difficult, severe -- and a
  recommended prefiltration step, so a severe wine sent straight at
  a sterile membrane is refused at planning unless the planner
  records an override admitting the risk.
* Runs move planned -> running -> completed, with aborted and
  cancelled exits. Starting states the incoming turbidity and
  differential pressure; completing states volume, duration,
  outgoing turbidity, closing pressure, wine loss and, for sterile
  purposes, a passed integrity test (bubble point, water flow or
  diffusive flow) -- sterile without integrity evidence is a hope,
  not a result. Closing pressure may not pass the medium's rated
  maximum, outgoing turbidity may not be worse than incoming, and
  both refusals can only be crossed with a recorded override.
  Flux (litres per square metre per hour), throughput, turbidity
  reduction, clarity band and cost per litre are derived, and the
  recorded loss really leaves the lot, so cellar volume and
  filtration loss can never disagree.
* A lot's filtration state is derived, never stored: the latest
  completed run's clarity, whether a sterile run with passed
  integrity postdates any later non-sterile handling recorded here,
  or ``never_filtered``. One live (planned or running) run per lot.
"""

from __future__ import annotations

import argparse
import sqlite3
from datetime import date
from typing import Any

from caskly.cellar import get_lot
from caskly.common import entity_auditor, litres, on_date, parse_litres, resolve_ref
from caskly.errors import TransitionError, ValidationError, conflict_or_validation
from caskly.store import Store, row_dict
from caskly.values import (
    format_money,
    format_scaled,
    now_iso,
    optional_text,
    parse_date,
    parse_money,
    parse_scaled,
    percent,
    require_choice,
    require_code,
    require_int,
    require_text,
)

MEDIA_KINDS = (
    "pad_sheet",
    "lenticular",
    "membrane_cartridge",
    "crossflow_membrane",
    "diatomaceous_earth",
    "perlite",
    "cellulose",
)
DEPTH_KINDS = ("diatomaceous_earth", "perlite", "cellulose")
PORE_KINDS = ("pad_sheet", "lenticular", "membrane_cartridge", "crossflow_membrane")
STERILE_KINDS = ("lenticular", "membrane_cartridge")
AREA_KINDS = PORE_KINDS
MEDIA_STATUSES = ("active", "retired")
PURPOSES = (
    "clarification",
    "polish",
    "sterile_bottling",
    "microbial_stabilisation",
    "lees_recovery",
    "juice_clarification",
)
STERILE_PURPOSES = ("sterile_bottling", "microbial_stabilisation")
RUN_STATUSES = ("planned", "running", "completed", "aborted", "cancelled")
INTEGRITY_KINDS = ("bubble_point", "water_flow", "diffusive_flow", "none")
INTEGRITY_RESULTS = ("pass", "fail")
TEST_STATUSES = ("recorded", "void")
CLARITY_BANDS = ("brilliant", "clear", "hazy", "cloudy")
FILTERABILITY_VERDICTS = ("easy", "moderate", "difficult", "severe")
CLOSED_LOT_STATUSES = ("bottled", "archived")
REPORT_LOT_STATUSES = ("ageing", "ready")

# Pore size in centi-microns: 45 is the 0.45 micron sterile grade.
STERILE_MAX_PORE_CENTI = 45
PORE_MIN_CENTI = 10
PORE_MAX_CENTI = 1000
# Differential pressure in centi-bar; no cellar filter is rated
# past ten bar, and a run may not close past its medium's rating.
DP_MAX_CENTI_BAR = 1000
# Turbidity in centi-NTU. Brilliant wine reads under 1 NTU; the
# bottling-ready line used in reporting is the same 1 NTU.
NTU_MAX_CENTI = 100_000
BRILLIANT_MAX_NTU_CENTI = 100
CLEAR_MAX_NTU_CENTI = 200
HAZY_MAX_NTU_CENTI = 500
# Plugging-ratio bands, ratio x100: second half over first half.
EASY_MAX_RATIO_X100 = 150
MODERATE_MAX_RATIO_X100 = 250
DIFFICULT_MAX_RATIO_X100 = 400
# A membrane run whose closing pressure has doubled its opening
# pressure is flagged as blinding even when it finished.
BLINDING_DP_RATIO_X100 = 200

_audit = entity_auditor("filtration")


def clarity_band(ntu_centi: int) -> str:
    if ntu_centi < BRILLIANT_MAX_NTU_CENTI:
        return "brilliant"
    if ntu_centi < CLEAR_MAX_NTU_CENTI:
        return "clear"
    if ntu_centi < HAZY_MAX_NTU_CENTI:
        return "hazy"
    return "cloudy"


def plugging_ratio_x100(first_half_sec: int, second_half_sec: int) -> int:
    return second_half_sec * 100 // first_half_sec


def filterability_verdict(ratio_x100: int) -> str:
    if ratio_x100 < EASY_MAX_RATIO_X100:
        return "easy"
    if ratio_x100 < MODERATE_MAX_RATIO_X100:
        return "moderate"
    if ratio_x100 < DIFFICULT_MAX_RATIO_X100:
        return "difficult"
    return "severe"


def recommended_prefiltration(verdict: str, ntu_centi: int | None) -> str:
    """The step a wine of this verdict should see before a membrane."""
    if verdict == "severe":
        return "crossflow_or_earth"
    if verdict == "difficult":
        return "earth_or_pad"
    if verdict == "moderate" or (ntu_centi is not None and ntu_centi >= 500):
        return "pad_sheet"
    return "none"


def _money(value: str | None, field: str) -> int | None:
    if not value:
        return None
    cents = parse_money(value, field)
    if cents < 0:
        raise ValidationError(f"{field} must not be negative")
    return cents


def _ntu(value: str | None, field: str) -> int | None:
    if value is None:
        return None
    return parse_scaled(value, field, 100, minimum=0, maximum=NTU_MAX_CENTI)


def _dp(value: str | None, field: str) -> int | None:
    if value is None:
        return None
    return parse_scaled(value, field, 100, minimum=0, maximum=DP_MAX_CENTI_BAR)


def _require_open_lot(lot: sqlite3.Row, action: str) -> None:
    if lot["status"] in CLOSED_LOT_STATUSES:
        raise TransitionError(
            f"lot {lot['code']} is {lot['status']}; it cannot be {action}"
        )


def get_media(store: Store, ref: str) -> sqlite3.Row:
    return resolve_ref(store, "SELECT * FROM filter_media", ref, "filter medium")


def get_test(store: Store, ref: str) -> sqlite3.Row:
    return resolve_ref(
        store,
        "SELECT t.*, l.code AS lot_code FROM filterability_tests t"
        " JOIN wine_lots l ON l.id = t.lot_id",
        ref,
        "filterability test",
        key="t.code",
    )


def get_run(store: Store, ref: str) -> sqlite3.Row:
    return resolve_ref(
        store,
        "SELECT r.*, l.code AS lot_code, l.status AS lot_status,"
        " l.volume_ml AS lot_volume_ml, m.code AS media_code,"
        " m.kind AS media_kind, m.pore_centi_micron AS media_pore_centi,"
        " m.area_centi_m2 AS media_area_centi_m2,"
        " m.max_dp_centi_bar AS media_max_dp_centi_bar"
        " FROM filtration_runs r"
        " JOIN wine_lots l ON l.id = r.lot_id"
        " JOIN filter_media m ON m.id = r.media_id",
        ref,
        "filtration run",
        key="r.code",
    )


def media_view(store: Store, row: sqlite3.Row) -> dict[str, Any]:
    data = row_dict(row) or {}
    pore = data.pop("pore_centi_micron")
    data["pore_micron"] = None if pore is None else format_scaled(int(pore), 100)
    data["sterile_grade"] = bool(
        pore is not None
        and int(pore) <= STERILE_MAX_PORE_CENTI
        and data["kind"] in STERILE_KINDS
    )
    area = data.pop("area_centi_m2")
    data["area_m2"] = None if area is None else format_scaled(int(area), 100)
    data["max_dp_bar"] = format_scaled(int(data.pop("max_dp_centi_bar")), 100)
    cost = data.pop("unit_cost_cents")
    data["unit_cost"] = None if cost is None else format_money(int(cost))
    usage = store.one(
        "SELECT COUNT(*) AS runs,"
        " SUM(CASE WHEN status = 'completed' THEN 1 ELSE 0 END) AS done,"
        " COALESCE(SUM(CASE WHEN status IN ('completed', 'aborted')"
        "   THEN COALESCE(volume_ml, 0) ELSE 0 END), 0) AS volume_ml,"
        " COALESCE(SUM(CASE WHEN status IN ('completed', 'aborted')"
        "   THEN COALESCE(loss_ml, 0) ELSE 0 END), 0) AS loss_ml"
        " FROM filtration_runs WHERE media_id = ?",
        (int(row["id"]),),
    )
    data["runs"] = int(usage["runs"]) if usage is not None else 0
    data["runs_completed"] = int(usage["done"] or 0) if usage is not None else 0
    volume_ml = int(usage["volume_ml"]) if usage is not None else 0
    data["volume_filtered_l"] = litres(volume_ml)
    data["loss_l"] = litres(int(usage["loss_ml"]) if usage is not None else 0)
    if area is not None and int(area) > 0 and volume_ml:
        # ml through centi-m2 -> litres per square metre.
        data["throughput_l_per_m2"] = format_scaled(
            volume_ml * 100 // int(area) // 10, 100
        )
    else:
        data["throughput_l_per_m2"] = None
    return data


def test_view(row: sqlite3.Row) -> dict[str, Any]:
    data = row_dict(row) or {}
    pore = data.pop("pore_centi_micron")
    data["pore_micron"] = format_scaled(int(pore), 100)
    ntu = data.pop("ntu_centi")
    data["ntu"] = None if ntu is None else format_scaled(int(ntu), 100)
    ratio = plugging_ratio_x100(
        int(data["first_half_sec"]), int(data["second_half_sec"])
    )
    data["plugging_ratio"] = format_scaled(ratio, 100)
    data["verdict"] = filterability_verdict(ratio)
    data["recommended_prefiltration"] = recommended_prefiltration(
        str(data["verdict"]), None if ntu is None else int(ntu)
    )
    return data


def run_view(row: sqlite3.Row) -> dict[str, Any]:
    data = row_dict(row) or {}
    data.pop("lot_status", None)
    lot_volume_ml = int(data.pop("lot_volume_ml"))
    pore = data.pop("media_pore_centi")
    data["media_pore_micron"] = None if pore is None else format_scaled(int(pore), 100)
    area = data.pop("media_area_centi_m2")
    max_dp = int(data.pop("media_max_dp_centi_bar"))
    data["media_max_dp_bar"] = format_scaled(max_dp, 100)
    for field in ("target_volume_ml", "volume_ml", "loss_ml"):
        value = data.pop(field)
        data[field.replace("_ml", "_l")] = None if value is None else litres(int(value))
    pre = data.pop("pre_ntu_centi")
    post = data.pop("post_ntu_centi")
    data["pre_ntu"] = None if pre is None else format_scaled(int(pre), 100)
    data["post_ntu"] = None if post is None else format_scaled(int(post), 100)
    data["clarity"] = None if post is None else clarity_band(int(post))
    data["ntu_reduction_pct"] = (
        percent(int(pre) - int(post), int(pre))
        if pre is not None and post is not None and int(pre) > 0
        else None
    )
    start_dp = data.pop("start_dp_centi_bar")
    end_dp = data.pop("end_dp_centi_bar")
    data["start_dp_bar"] = (
        None if start_dp is None else format_scaled(int(start_dp), 100)
    )
    data["end_dp_bar"] = None if end_dp is None else format_scaled(int(end_dp), 100)
    data["dp_rise_pct"] = (
        percent(int(end_dp) - int(start_dp), int(start_dp))
        if start_dp is not None and end_dp is not None and int(start_dp) > 0
        else None
    )
    data["blinding"] = bool(
        start_dp is not None
        and end_dp is not None
        and int(start_dp) > 0
        and int(end_dp) * 100 >= int(start_dp) * BLINDING_DP_RATIO_X100
    )
    data["dp_over_rating"] = bool(end_dp is not None and int(end_dp) > max_dp)
    volume_ml = row["volume_ml"]
    duration = data.get("duration_min")
    if volume_ml is not None and area is not None and int(area) > 0:
        data["throughput_l_per_m2"] = format_scaled(
            int(volume_ml) * 100 // int(area) // 10, 100
        )
        data["flux_l_per_m2_h"] = (
            format_scaled(
                int(volume_ml) * 100 * 60 // int(area) // int(duration) // 10,
                100,
            )
            if duration
            else None
        )
    else:
        data["throughput_l_per_m2"] = None
        data["flux_l_per_m2_h"] = None
    loss_ml = row["loss_ml"]
    data["loss_pct"] = (
        percent(int(loss_ml), int(volume_ml))
        if loss_ml is not None and volume_ml
        else None
    )
    cost = data.pop("actual_cost_cents")
    data["actual_cost"] = None if cost is None else format_money(int(cost))
    data["cost_per_litre"] = (
        format_money(int(cost) * 1000 // int(volume_ml))
        if cost is not None and volume_ml
        else None
    )
    data["sterile_evidenced"] = bool(
        data["purpose"] in STERILE_PURPOSES
        and data["status"] == "completed"
        and data.get("integrity_kind") not in (None, "none")
        and data.get("integrity_result") == "pass"
    )
    data["lot_volume_l"] = litres(lot_volume_ml)
    return data


def _latest_test(store: Store, lot_id: int) -> sqlite3.Row | None:
    return store.one(
        "SELECT t.*, l.code AS lot_code FROM filterability_tests t"
        " JOIN wine_lots l ON l.id = t.lot_id"
        " WHERE t.lot_id = ? AND t.status = 'recorded'"
        " ORDER BY t.tested_on DESC, t.id DESC LIMIT 1",
        (lot_id,),
    )


def _latest_completed(store: Store, lot_id: int) -> sqlite3.Row | None:
    return store.one(
        "SELECT r.*, l.code AS lot_code, l.status AS lot_status,"
        " l.volume_ml AS lot_volume_ml, m.code AS media_code,"
        " m.kind AS media_kind, m.pore_centi_micron AS media_pore_centi,"
        " m.area_centi_m2 AS media_area_centi_m2,"
        " m.max_dp_centi_bar AS media_max_dp_centi_bar"
        " FROM filtration_runs r"
        " JOIN wine_lots l ON l.id = r.lot_id"
        " JOIN filter_media m ON m.id = r.media_id"
        " WHERE r.lot_id = ? AND r.status = 'completed'"
        " ORDER BY r.completed_on DESC, r.id DESC LIMIT 1",
        (lot_id,),
    )


def lot_state(store: Store, lot_id: int) -> dict[str, Any]:
    """Derive a lot's filtration state from its runs and tests."""
    latest = _latest_completed(store, lot_id)
    test = _latest_test(store, lot_id)
    if latest is None:
        state = "never_filtered"
    else:
        view = run_view(latest)
        if view["sterile_evidenced"]:
            state = "sterile_filtered"
        elif view["clarity"] in ("brilliant", "clear"):
            state = "filtered_clear"
        else:
            state = "filtered_hazy"
    return {
        "filtration_state": state,
        "latest_run": None if latest is None else run_view(latest),
        "latest_test": None if test is None else test_view(test),
        "bottling_ready_clarity": bool(
            latest is not None
            and latest["post_ntu_centi"] is not None
            and int(latest["post_ntu_centi"]) < BRILLIANT_MAX_NTU_CENTI
        ),
    }


def add_media(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    code = require_code(args.code)
    kind = require_choice(args.kind, "kind", MEDIA_KINDS)
    pore = (
        None
        if args.pore_micron is None
        else parse_scaled(
            args.pore_micron,
            "pore-micron",
            100,
            minimum=PORE_MIN_CENTI,
            maximum=PORE_MAX_CENTI,
        )
    )
    if kind in DEPTH_KINDS and pore is not None:
        raise ValidationError(
            f"{kind} is a depth medium with no pore size; drop --pore-micron"
        )
    if kind in PORE_KINDS and pore is None:
        raise ValidationError(f"{kind} must state --pore-micron")
    if kind == "membrane_cartridge" and pore is not None and pore > 120:
        raise ValidationError(
            "a membrane cartridge coarser than 1.2 micron is a prefilter,"
            " not a membrane; catalogue it as lenticular or pad_sheet"
        )
    area = (
        None
        if args.area_m2 is None
        else parse_scaled(args.area_m2, "area-m2", 100, minimum=1)
    )
    if kind in AREA_KINDS and area is None:
        raise ValidationError(f"{kind} must state --area-m2")
    if kind in DEPTH_KINDS and area is not None:
        raise ValidationError(f"{kind} is dosed by weight, not area; drop --area-m2")
    max_dp = _dp(args.max_dp_bar, "max-dp-bar")
    if max_dp is None or max_dp <= 0:
        raise ValidationError("max-dp-bar must be positive")
    unit_cost = _money(args.unit_cost, "unit-cost")
    with store.write(args.actor):
        try:
            cur = store.conn.execute(
                "INSERT INTO filter_media (code, name, kind,"
                " pore_centi_micron, area_centi_m2, max_dp_centi_bar,"
                " material, supplier, unit_cost_cents, notes, created_at)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    code,
                    require_text(args.name, "name"),
                    kind,
                    pore,
                    area,
                    max_dp,
                    optional_text(args.material, max_len=200),
                    optional_text(args.supplier, max_len=200),
                    unit_cost,
                    optional_text(args.notes),
                    now_iso(),
                ),
            )
        except sqlite3.IntegrityError as exc:
            raise conflict_or_validation(
                exc, f"filter medium {code} already exists"
            ) from exc
        _audit(
            store,
            args.actor,
            "media.add",
            "filter_media",
            int(cur.lastrowid or 0),
            code=code,
            kind=kind,
            pore_micron=None if pore is None else format_scaled(pore, 100),
        )
    return {"media": media_view(store, get_media(store, code))}


def retire_media(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    row = get_media(store, args.code)
    if row["status"] == "retired":
        raise TransitionError(f"filter medium {row['code']} is already retired")
    reason = require_text(args.reason, "reason")
    live = store.scalar(
        "SELECT COUNT(*) FROM filtration_runs"
        " WHERE media_id = ? AND status IN ('planned', 'running')",
        (int(row["id"]),),
    )
    if int(live or 0) > 0:
        raise TransitionError(
            f"filter medium {row['code']} has {live} live run(s);"
            " finish or cancel them before retiring it"
        )
    with store.write(args.actor):
        store.conn.execute(
            "UPDATE filter_media SET status = 'retired', retire_reason = ?"
            " WHERE id = ?",
            (reason, int(row["id"])),
        )
        _audit(
            store,
            args.actor,
            "media.retire",
            "filter_media",
            int(row["id"]),
            code=row["code"],
            reason=reason,
        )
    return {"media": media_view(store, get_media(store, args.code))}


def list_media(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    sql = "SELECT * FROM filter_media WHERE 1 = 1"
    params: list[Any] = []
    if args.kind:
        sql += " AND kind = ?"
        params.append(require_choice(args.kind, "kind", MEDIA_KINDS))
    if args.status:
        sql += " AND status = ?"
        params.append(require_choice(args.status, "status", MEDIA_STATUSES))
    if args.sterile_grade:
        sql += (
            " AND pore_centi_micron IS NOT NULL"
            " AND pore_centi_micron <= ? AND kind IN ('lenticular',"
            " 'membrane_cartridge')"
        )
        params.append(STERILE_MAX_PORE_CENTI)
    rows = store.all(sql + " ORDER BY kind, code", tuple(params))
    return {"media": [media_view(store, row) for row in rows]}


def add_test(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    code = require_code(args.code)
    lot = get_lot(store, args.lot)
    _require_open_lot(lot, "filterability-tested")
    pore = parse_scaled(
        args.pore_micron,
        "pore-micron",
        100,
        minimum=PORE_MIN_CENTI,
        maximum=PORE_MAX_CENTI,
    )
    first = require_int(args.first_half_sec, "first-half-sec", minimum=1)
    second = require_int(args.second_half_sec, "second-half-sec", minimum=1)
    if second < first:
        raise ValidationError(
            "the second half cannot filter faster than the first;" " check the timings"
        )
    sample_ml = parse_litres(args.sample_l) if args.sample_l else 400
    if sample_ml <= 0:
        raise ValidationError("sample-l must be positive")
    ntu = _ntu(args.ntu, "ntu")
    tested_on = on_date(args)
    ratio = plugging_ratio_x100(first, second)
    verdict = filterability_verdict(ratio)
    with store.write(args.actor):
        try:
            cur = store.conn.execute(
                "INSERT INTO filterability_tests (code, lot_id, tested_on,"
                " pore_centi_micron, sample_ml, first_half_sec,"
                " second_half_sec, ntu_centi, tester, notes, created_at)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    code,
                    int(lot["id"]),
                    tested_on.isoformat(),
                    pore,
                    sample_ml,
                    first,
                    second,
                    ntu,
                    optional_text(args.tester, max_len=200),
                    optional_text(args.notes),
                    now_iso(),
                ),
            )
        except sqlite3.IntegrityError as exc:
            raise conflict_or_validation(
                exc, f"filterability test {code} already exists"
            ) from exc
        _audit(
            store,
            args.actor,
            "test.add",
            "filterability_tests",
            int(cur.lastrowid or 0),
            code=code,
            lot=lot["code"],
            verdict=verdict,
            plugging_ratio=format_scaled(ratio, 100),
        )
    return {
        "test": test_view(get_test(store, code)),
        "filtration_state": lot_state(store, int(lot["id"]))["filtration_state"],
    }


def void_test(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    row = get_test(store, args.code)
    if row["status"] == "void":
        raise TransitionError(f"filterability test {row['code']} is already void")
    reason = require_text(args.reason, "reason")
    with store.write(args.actor):
        store.conn.execute(
            "UPDATE filterability_tests SET status = 'void', void_reason = ?"
            " WHERE id = ?",
            (reason, int(row["id"])),
        )
        _audit(
            store,
            args.actor,
            "test.void",
            "filterability_tests",
            int(row["id"]),
            code=row["code"],
            lot=row["lot_code"],
            reason=reason,
        )
    return {"test": test_view(get_test(store, args.code))}


def list_tests(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    sql = (
        "SELECT t.*, l.code AS lot_code FROM filterability_tests t"
        " JOIN wine_lots l ON l.id = t.lot_id WHERE 1 = 1"
    )
    params: list[Any] = []
    if args.lot:
        sql += " AND t.lot_id = ?"
        params.append(int(get_lot(store, args.lot)["id"]))
    if not args.include_void:
        sql += " AND t.status = 'recorded'"
    rows = store.all(sql + " ORDER BY t.tested_on DESC, t.id DESC", tuple(params))
    tests = [test_view(row) for row in rows]
    if args.verdict:
        verdict = require_choice(args.verdict, "verdict", FILTERABILITY_VERDICTS)
        tests = [item for item in tests if item["verdict"] == verdict]
    return {"tests": tests}


def _validate_purpose_media(purpose: str, media: sqlite3.Row, override: str) -> None:
    kind = str(media["kind"])
    pore = media["pore_centi_micron"]
    if purpose in STERILE_PURPOSES:
        if (
            kind not in STERILE_KINDS
            or pore is None
            or int(pore) > STERILE_MAX_PORE_CENTI
        ):
            raise ValidationError(
                f"{purpose} needs sterile-grade (<= 0.45 micron) membrane"
                f" or lenticular media; {media['code']} is {kind}"
                + (
                    ""
                    if pore is None
                    else f" at {format_scaled(int(pore), 100)} micron"
                )
            )
    if purpose == "lees_recovery" and kind not in (
        "diatomaceous_earth",
        "crossflow_membrane",
        "perlite",
    ):
        raise ValidationError(
            "lees_recovery needs diatomaceous earth, perlite or crossflow;"
            f" {media['code']} is {kind} and would blind on solids"
        )
    if purpose == "polish" and kind in DEPTH_KINDS and not override:
        raise ValidationError(
            f"polishing through {kind} sheds earth into finished wine;"
            " use sheet or membrane media, or record --override"
        )


def plan_run(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    code = require_code(args.code)
    lot = get_lot(store, args.lot)
    _require_open_lot(lot, "filtered")
    media = get_media(store, args.media)
    if media["status"] != "active":
        raise TransitionError(
            f"filter medium {media['code']} is {media['status']};"
            " it cannot be planned"
        )
    purpose = require_choice(args.purpose, "purpose", PURPOSES)
    override = optional_text(args.override)
    _validate_purpose_media(purpose, media, override)
    target_ml = parse_litres(args.target_volume_l) if args.target_volume_l else None
    if target_ml is not None:
        if target_ml <= 0:
            raise ValidationError("target-volume-l must be positive")
        held = int(lot["volume_ml"])
        if target_ml > held:
            raise ValidationError(
                f"target-volume-l {litres(target_ml)} exceeds lot"
                f" {lot['code']}'s {litres(held)} L"
            )
    # A severe filterability verdict sent straight at a membrane is
    # how a bottling day dies; prefilter first or say so on record.
    test = _latest_test(store, int(lot["id"]))
    if (
        test is not None
        and str(media["kind"]) in STERILE_KINDS
        and filterability_verdict(
            plugging_ratio_x100(
                int(test["first_half_sec"]), int(test["second_half_sec"])
            )
        )
        == "severe"
        and not override
    ):
        raise ValidationError(
            f"lot {lot['code']}'s latest filterability test {test['code']}"
            " is severe; prefilter (crossflow or earth) before a membrane"
            " run, or record --override"
        )
    planned_on = on_date(args)
    with store.write(args.actor):
        try:
            cur = store.conn.execute(
                "INSERT INTO filtration_runs (code, lot_id, media_id,"
                " purpose, planned_on, target_volume_ml, override_reason,"
                " notes, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    code,
                    int(lot["id"]),
                    int(media["id"]),
                    purpose,
                    planned_on.isoformat(),
                    target_ml,
                    override,
                    optional_text(args.notes),
                    now_iso(),
                ),
            )
        except sqlite3.IntegrityError as exc:
            raise conflict_or_validation(
                exc,
                f"filtration run {code} already exists (or lot"
                f" {lot['code']} already has a live run)",
            ) from exc
        _audit(
            store,
            args.actor,
            "run.plan",
            "filtration_runs",
            int(cur.lastrowid or 0),
            code=code,
            lot=lot["code"],
            media=media["code"],
            purpose=purpose,
            override=override or None,
        )
    return {"run": run_view(get_run(store, code))}


def start_run(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    row = get_run(store, args.code)
    if row["status"] != "planned":
        raise TransitionError(
            f"filtration run {row['code']} is {row['status']}, not planned"
        )
    lot = get_lot(store, str(row["lot_code"]))
    _require_open_lot(lot, "filtered")
    started_on = on_date(args)
    if started_on < parse_date(str(row["planned_on"])):
        raise ValidationError("a run cannot start before it was planned")
    pre_ntu = _ntu(args.pre_ntu, "pre-ntu")
    if pre_ntu is None:
        raise ValidationError("starting a run needs --pre-ntu (incoming turbidity)")
    start_dp = _dp(args.start_dp_bar, "start-dp-bar")
    if start_dp is None:
        raise ValidationError("starting a run needs --start-dp-bar")
    if start_dp > int(row["media_max_dp_centi_bar"]):
        raise ValidationError(
            f"start-dp-bar {format_scaled(start_dp, 100)} already passes"
            f" {row['media_code']}'s rated maximum"
            f" {format_scaled(int(row['media_max_dp_centi_bar']), 100)} bar"
        )
    with store.write(args.actor):
        store.conn.execute(
            "UPDATE filtration_runs SET status = 'running', started_on = ?,"
            " pre_ntu_centi = ?, start_dp_centi_bar = ? WHERE id = ?",
            (started_on.isoformat(), pre_ntu, start_dp, int(row["id"])),
        )
        _audit(
            store,
            args.actor,
            "run.start",
            "filtration_runs",
            int(row["id"]),
            code=row["code"],
            lot=row["lot_code"],
            pre_ntu=format_scaled(pre_ntu, 100),
        )
    return {"run": run_view(get_run(store, args.code))}


def _apply_loss(store: Store, lot_id: int, loss_ml: int) -> None:
    if loss_ml:
        store.conn.execute(
            "UPDATE wine_lots SET volume_ml = volume_ml - ? WHERE id = ?",
            (loss_ml, lot_id),
        )


def complete_run(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    row = get_run(store, args.code)
    if row["status"] != "running":
        raise TransitionError(
            f"filtration run {row['code']} is {row['status']}, not running"
        )
    lot = get_lot(store, str(row["lot_code"]))
    _require_open_lot(lot, "filtered")
    completed_on = on_date(args)
    if completed_on < parse_date(str(row["started_on"])):
        raise ValidationError("completion must not predate the start")
    volume_ml = parse_litres(args.volume_l) if args.volume_l else None
    if volume_ml is None or volume_ml <= 0:
        raise ValidationError("completing a run needs a positive --volume-l")
    held = int(lot["volume_ml"])
    if volume_ml > held:
        raise ValidationError(
            f"volume-l {litres(volume_ml)} exceeds lot {lot['code']}'s"
            f" {litres(held)} L"
        )
    duration = require_int(args.duration_min, "duration-min", minimum=1)
    post_ntu = _ntu(args.post_ntu, "post-ntu")
    if post_ntu is None:
        raise ValidationError("completing a run needs --post-ntu")
    end_dp = _dp(args.end_dp_bar, "end-dp-bar")
    if end_dp is None:
        raise ValidationError("completing a run needs --end-dp-bar")
    if end_dp < int(row["start_dp_centi_bar"]):
        raise ValidationError(
            "closing differential pressure cannot be below the opening"
            " pressure on the same run; check the gauges"
        )
    loss_ml = parse_litres(args.loss_l) if args.loss_l else 0
    if loss_ml < 0 or loss_ml > volume_ml:
        raise ValidationError("loss-l must sit between zero and the volume filtered")
    if loss_ml > held:
        raise ValidationError("loss-l exceeds what the lot holds")
    override = optional_text(args.override) or str(row["override_reason"])
    pre_ntu = int(row["pre_ntu_centi"])
    if post_ntu > pre_ntu and not override:
        raise ValidationError(
            f"outgoing turbidity {format_scaled(post_ntu, 100)} NTU is worse"
            f" than incoming {format_scaled(pre_ntu, 100)} NTU; the run"
            " shed media or was misread -- record --override to keep it"
        )
    if end_dp > int(row["media_max_dp_centi_bar"]) and not override:
        raise ValidationError(
            f"closing pressure {format_scaled(end_dp, 100)} bar passes"
            f" {row['media_code']}'s rated maximum"
            f" {format_scaled(int(row['media_max_dp_centi_bar']), 100)} bar;"
            " record --override to keep the result"
        )
    integrity_kind = require_choice(
        args.integrity_kind or "none", "integrity-kind", INTEGRITY_KINDS
    )
    integrity_result = args.integrity_result
    if integrity_kind == "none" and integrity_result is not None:
        raise ValidationError(
            "an integrity result needs an --integrity-kind that was run"
        )
    if integrity_kind != "none" and integrity_result is None:
        raise ValidationError("an integrity test needs --integrity-result")
    if integrity_result is not None:
        require_choice(integrity_result, "integrity-result", INTEGRITY_RESULTS)
    if str(row["purpose"]) in STERILE_PURPOSES and (
        integrity_kind == "none" or integrity_result != "pass"
    ):
        raise ValidationError(
            f"{row['purpose']} cannot complete without a passed integrity"
            " test; sterile is evidenced, not asserted"
        )
    if integrity_result == "fail" and not override:
        raise ValidationError(
            "the integrity test failed; the wine is not evidenced sterile"
            " -- abort the run or record --override"
        )
    cost = _money(args.actual_cost, "actual-cost")
    with store.write(args.actor):
        store.conn.execute(
            "UPDATE filtration_runs SET status = 'completed',"
            " completed_on = ?, volume_ml = ?, duration_min = ?,"
            " post_ntu_centi = ?, end_dp_centi_bar = ?, loss_ml = ?,"
            " integrity_kind = ?, integrity_result = ?,"
            " actual_cost_cents = ?, override_reason = ? WHERE id = ?",
            (
                completed_on.isoformat(),
                volume_ml,
                duration,
                post_ntu,
                end_dp,
                loss_ml,
                integrity_kind,
                integrity_result,
                cost,
                override,
                int(row["id"]),
            ),
        )
        _apply_loss(store, int(row["lot_id"]), loss_ml)
        _audit(
            store,
            args.actor,
            "run.complete",
            "filtration_runs",
            int(row["id"]),
            code=row["code"],
            lot=row["lot_code"],
            volume_l=litres(volume_ml),
            post_ntu=format_scaled(post_ntu, 100),
            clarity=clarity_band(post_ntu),
            loss_l=litres(loss_ml),
            integrity_result=integrity_result,
        )
    return {
        "run": run_view(get_run(store, args.code)),
        "filtration_state": lot_state(store, int(row["lot_id"]))["filtration_state"],
    }


def abort_run(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    row = get_run(store, args.code)
    if row["status"] != "running":
        raise TransitionError(
            f"filtration run {row['code']} is {row['status']}, not running;"
            " cancel a planned run instead"
        )
    reason = require_text(args.reason, "reason")
    aborted_on = on_date(args)
    if aborted_on < parse_date(str(row["started_on"])):
        raise ValidationError("an abort must not predate the start")
    volume_ml = parse_litres(args.volume_l) if args.volume_l else None
    if volume_ml is not None and volume_ml < 0:
        raise ValidationError("volume-l must not be negative")
    loss_ml = parse_litres(args.loss_l) if args.loss_l else 0
    lot = get_lot(store, str(row["lot_code"]))
    if loss_ml < 0 or loss_ml > int(lot["volume_ml"]):
        raise ValidationError("loss-l must sit between zero and what the lot holds")
    if volume_ml is not None and loss_ml > volume_ml:
        raise ValidationError("loss-l cannot exceed the volume put through")
    end_dp = _dp(args.end_dp_bar, "end-dp-bar")
    with store.write(args.actor):
        store.conn.execute(
            "UPDATE filtration_runs SET status = 'aborted', completed_on = ?,"
            " volume_ml = ?, loss_ml = ?, end_dp_centi_bar = ?,"
            " abort_reason = ? WHERE id = ?",
            (
                aborted_on.isoformat(),
                volume_ml,
                loss_ml,
                end_dp,
                reason,
                int(row["id"]),
            ),
        )
        _apply_loss(store, int(row["lot_id"]), loss_ml)
        _audit(
            store,
            args.actor,
            "run.abort",
            "filtration_runs",
            int(row["id"]),
            code=row["code"],
            lot=row["lot_code"],
            reason=reason,
            loss_l=litres(loss_ml),
        )
    return {"run": run_view(get_run(store, args.code))}


def cancel_run(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    row = get_run(store, args.code)
    if row["status"] != "planned":
        raise TransitionError(
            f"filtration run {row['code']} is {row['status']}, not planned;"
            " abort a running run instead"
        )
    reason = require_text(args.reason, "reason")
    with store.write(args.actor):
        store.conn.execute(
            "UPDATE filtration_runs SET status = 'cancelled',"
            " abort_reason = ? WHERE id = ?",
            (reason, int(row["id"])),
        )
        _audit(
            store,
            args.actor,
            "run.cancel",
            "filtration_runs",
            int(row["id"]),
            code=row["code"],
            lot=row["lot_code"],
            reason=reason,
        )
    return {"run": run_view(get_run(store, args.code))}


def list_runs(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    sql = (
        "SELECT r.*, l.code AS lot_code, l.status AS lot_status,"
        " l.volume_ml AS lot_volume_ml, m.code AS media_code,"
        " m.kind AS media_kind, m.pore_centi_micron AS media_pore_centi,"
        " m.area_centi_m2 AS media_area_centi_m2,"
        " m.max_dp_centi_bar AS media_max_dp_centi_bar"
        " FROM filtration_runs r"
        " JOIN wine_lots l ON l.id = r.lot_id"
        " JOIN filter_media m ON m.id = r.media_id WHERE 1 = 1"
    )
    params: list[Any] = []
    if args.lot:
        sql += " AND r.lot_id = ?"
        params.append(int(get_lot(store, args.lot)["id"]))
    if args.media:
        sql += " AND r.media_id = ?"
        params.append(int(get_media(store, args.media)["id"]))
    if args.purpose:
        sql += " AND r.purpose = ?"
        params.append(require_choice(args.purpose, "purpose", PURPOSES))
    if args.status:
        sql += " AND r.status = ?"
        params.append(require_choice(args.status, "status", RUN_STATUSES))
    rows = store.all(sql + " ORDER BY r.planned_on DESC, r.id DESC", tuple(params))
    return {"runs": [run_view(row) for row in rows]}


def show_lot(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    lot = get_lot(store, args.lot)
    state = lot_state(store, int(lot["id"]))
    runs = [
        run_view(row)
        for row in store.all(
            "SELECT r.*, l.code AS lot_code, l.status AS lot_status,"
            " l.volume_ml AS lot_volume_ml, m.code AS media_code,"
            " m.kind AS media_kind, m.pore_centi_micron AS media_pore_centi,"
            " m.area_centi_m2 AS media_area_centi_m2,"
            " m.max_dp_centi_bar AS media_max_dp_centi_bar"
            " FROM filtration_runs r"
            " JOIN wine_lots l ON l.id = r.lot_id"
            " JOIN filter_media m ON m.id = r.media_id"
            " WHERE r.lot_id = ? ORDER BY r.planned_on DESC, r.id DESC",
            (int(lot["id"]),),
        )
    ]
    totals = store.one(
        "SELECT COALESCE(SUM(CASE WHEN status = 'completed'"
        "   THEN COALESCE(volume_ml, 0) ELSE 0 END), 0) AS volume_ml,"
        " COALESCE(SUM(CASE WHEN status IN ('completed', 'aborted')"
        "   THEN COALESCE(loss_ml, 0) ELSE 0 END), 0) AS loss_ml,"
        " COALESCE(SUM(CASE WHEN status = 'completed'"
        "   THEN COALESCE(actual_cost_cents, 0) ELSE 0 END), 0) AS cost"
        " FROM filtration_runs WHERE lot_id = ?",
        (int(lot["id"]),),
    )
    volume_ml = int(totals["volume_ml"]) if totals is not None else 0
    loss_ml = int(totals["loss_ml"]) if totals is not None else 0
    cost = int(totals["cost"]) if totals is not None else 0
    return {
        "lot": {
            "code": lot["code"],
            "name": lot["name"],
            "vintage": int(lot["vintage"]),
            "style": lot["style"],
            "status": lot["status"],
            "volume_l": litres(int(lot["volume_ml"])),
            "variety_name": lot["variety_name"],
        },
        "filtration_state": state["filtration_state"],
        "bottling_ready_clarity": state["bottling_ready_clarity"],
        "latest_run": state["latest_run"],
        "latest_test": state["latest_test"],
        "runs": runs,
        "runs_completed": sum(1 for item in runs if item["status"] == "completed"),
        "runs_aborted": sum(1 for item in runs if item["status"] == "aborted"),
        "volume_filtered_l": litres(volume_ml),
        "loss_l": litres(loss_ml),
        "loss_pct_of_filtered": percent(loss_ml, volume_ml) if volume_ml else None,
        "spend": format_money(cost),
        "cost_per_litre_filtered": (
            format_money(cost * 1000 // volume_ml) if volume_ml else None
        ),
    }


def kinds(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    return {
        "media_kinds": list(MEDIA_KINDS),
        "depth_kinds_no_pore": list(DEPTH_KINDS),
        "sterile_kinds": list(STERILE_KINDS),
        "sterile_max_pore_micron": format_scaled(STERILE_MAX_PORE_CENTI, 100),
        "purposes": list(PURPOSES),
        "sterile_purposes": list(STERILE_PURPOSES),
        "clarity_bands_ntu": {
            "brilliant": "< 1",
            "clear": "1 to < 2",
            "hazy": "2 to < 5",
            "cloudy": ">= 5",
        },
        "filterability_bands_ratio": {
            "easy": "< 1.5",
            "moderate": "1.5 to < 2.5",
            "difficult": "2.5 to < 4",
            "severe": ">= 4",
        },
        "integrity_kinds": list(INTEGRITY_KINDS),
    }


def report(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    as_of = parse_date(args.as_of, "as-of") if args.as_of else date.today()
    lots = store.all(
        "SELECT * FROM wine_lots WHERE status IN ('ageing', 'ready')" " ORDER BY code"
    )
    summaries: list[dict[str, Any]] = []
    by_state: dict[str, int] = {}
    for lot in lots:
        state = lot_state(store, int(lot["id"]))
        by_state[str(state["filtration_state"])] = (
            by_state.get(str(state["filtration_state"]), 0) + 1
        )
        latest = state["latest_run"]
        summaries.append(
            {
                "lot_code": lot["code"],
                "style": lot["style"],
                "status": lot["status"],
                "volume_l": litres(int(lot["volume_ml"])),
                "filtration_state": state["filtration_state"],
                "bottling_ready_clarity": state["bottling_ready_clarity"],
                "latest_clarity": None if latest is None else latest["clarity"],
                "latest_post_ntu": None if latest is None else latest["post_ntu"],
                "latest_completed_on": (
                    None if latest is None else latest["completed_on"]
                ),
            }
        )
    totals = store.one(
        "SELECT COUNT(*) AS runs,"
        " SUM(CASE WHEN status = 'completed' THEN 1 ELSE 0 END) AS done,"
        " SUM(CASE WHEN status = 'aborted' THEN 1 ELSE 0 END) AS aborted,"
        " COALESCE(SUM(CASE WHEN status = 'completed'"
        "   THEN COALESCE(volume_ml, 0) ELSE 0 END), 0) AS volume_ml,"
        " COALESCE(SUM(CASE WHEN status IN ('completed', 'aborted')"
        "   THEN COALESCE(loss_ml, 0) ELSE 0 END), 0) AS loss_ml,"
        " COALESCE(SUM(CASE WHEN status = 'completed'"
        "   THEN COALESCE(actual_cost_cents, 0) ELSE 0 END), 0) AS cost"
        " FROM filtration_runs"
    )
    by_purpose = {
        str(row["purpose"]): {
            "runs": int(row["runs"]),
            "completed": int(row["done"] or 0),
            "volume_l": litres(int(row["volume_ml"])),
        }
        for row in store.all(
            "SELECT purpose, COUNT(*) AS runs,"
            " SUM(CASE WHEN status = 'completed' THEN 1 ELSE 0 END) AS done,"
            " COALESCE(SUM(CASE WHEN status = 'completed'"
            "   THEN COALESCE(volume_ml, 0) ELSE 0 END), 0) AS volume_ml"
            " FROM filtration_runs GROUP BY purpose ORDER BY purpose"
        )
    }
    blinding = [
        run_view(row)
        for row in store.all(
            "SELECT r.*, l.code AS lot_code, l.status AS lot_status,"
            " l.volume_ml AS lot_volume_ml, m.code AS media_code,"
            " m.kind AS media_kind, m.pore_centi_micron AS media_pore_centi,"
            " m.area_centi_m2 AS media_area_centi_m2,"
            " m.max_dp_centi_bar AS media_max_dp_centi_bar"
            " FROM filtration_runs r"
            " JOIN wine_lots l ON l.id = r.lot_id"
            " JOIN filter_media m ON m.id = r.media_id"
            " WHERE r.status = 'completed' AND r.start_dp_centi_bar > 0"
            " AND r.end_dp_centi_bar * 100"
            "   >= r.start_dp_centi_bar * ?"
            " ORDER BY r.completed_on DESC, r.id DESC",
            (BLINDING_DP_RATIO_X100,),
        )
    ]
    severe = [
        item for item in summaries if item["filtration_state"] == "never_filtered"
    ]
    volume_ml = int(totals["volume_ml"]) if totals is not None else 0
    loss_ml = int(totals["loss_ml"]) if totals is not None else 0
    cost = int(totals["cost"]) if totals is not None else 0
    return {
        "as_of": as_of.isoformat(),
        "lots_considered": len(summaries),
        "lots_by_state": by_state,
        "never_filtered_lots": severe,
        "filtered_hazy_lots": [
            item for item in summaries if item["filtration_state"] == "filtered_hazy"
        ],
        "sterile_filtered_lots": [
            item for item in summaries if item["filtration_state"] == "sterile_filtered"
        ],
        "bottling_ready_lots": [
            item for item in summaries if item["bottling_ready_clarity"]
        ],
        "runs": int(totals["runs"]) if totals is not None else 0,
        "runs_completed": int(totals["done"] or 0) if totals is not None else 0,
        "runs_aborted": int(totals["aborted"] or 0) if totals is not None else 0,
        "volume_filtered_l": litres(volume_ml),
        "loss_l": litres(loss_ml),
        "loss_pct_of_filtered": percent(loss_ml, volume_ml) if volume_ml else None,
        "spend": format_money(cost),
        "cost_per_litre_filtered": (
            format_money(cost * 1000 // volume_ml) if volume_ml else None
        ),
        "by_purpose": by_purpose,
        "blinding_runs": blinding,
        "media": [
            media_view(store, row)
            for row in store.all(
                "SELECT * FROM filter_media WHERE status = 'active'"
                " ORDER BY kind, code"
            )
        ],
    }


def register(sub: argparse._SubParsersAction[Any]) -> None:
    top = sub.add_parser(
        "filtration", help="clarification and filtration media, tests and runs"
    ).add_subparsers(dest="filtration_command", required=True)
    media = top.add_parser("media", help="filter media catalogue").add_subparsers(
        dest="media_command", required=True
    )
    p = media.add_parser("add", help="catalogue a filter medium")
    p.add_argument("code")
    p.add_argument("--name", required=True)
    p.add_argument("--kind", required=True, choices=MEDIA_KINDS)
    p.add_argument("--pore-micron", help="sheet/membrane pore size, micron")
    p.add_argument("--area-m2", help="sheet/membrane area, m2")
    p.add_argument("--max-dp-bar", required=True, help="rated max differential, bar")
    p.add_argument("--material")
    p.add_argument("--supplier")
    p.add_argument("--unit-cost", help="USD")
    p.add_argument("--notes")
    p.set_defaults(handler=add_media)
    p = media.add_parser("retire", help="retire a medium with no live runs")
    p.add_argument("code")
    p.add_argument("--reason", required=True)
    p.set_defaults(handler=retire_media)
    p = media.add_parser("list", help="list filter media")
    p.add_argument("--kind", choices=MEDIA_KINDS)
    p.add_argument("--status", choices=MEDIA_STATUSES)
    p.add_argument("--sterile-grade", action="store_true")
    p.set_defaults(handler=list_media)
    test = top.add_parser("test", help="filterability tests").add_subparsers(
        dest="test_command", required=True
    )
    p = test.add_parser("add", help="record a filterability test")
    p.add_argument("code")
    p.add_argument("--lot", required=True)
    p.add_argument("--pore-micron", required=True)
    p.add_argument("--first-half-sec", type=int, required=True)
    p.add_argument("--second-half-sec", type=int, required=True)
    p.add_argument("--sample-l", help="sample volume, L (default 0.4)")
    p.add_argument("--ntu", help="sample turbidity, NTU")
    p.add_argument("--tester")
    p.add_argument("--on", help="tested YYYY-MM-DD")
    p.add_argument("--notes")
    p.set_defaults(handler=add_test)
    p = test.add_parser("void", help="void a mistaken test")
    p.add_argument("code")
    p.add_argument("--reason", required=True)
    p.set_defaults(handler=void_test)
    p = test.add_parser("list", help="list filterability tests")
    p.add_argument("--lot")
    p.add_argument("--verdict", choices=FILTERABILITY_VERDICTS)
    p.add_argument("--include-void", action="store_true")
    p.set_defaults(handler=list_tests)
    run = top.add_parser("run", help="filtration runs").add_subparsers(
        dest="run_command", required=True
    )
    p = run.add_parser("plan", help="plan a filtration run")
    p.add_argument("code")
    p.add_argument("--lot", required=True)
    p.add_argument("--media", required=True)
    p.add_argument("--purpose", required=True, choices=PURPOSES)
    p.add_argument("--target-volume-l")
    p.add_argument("--override", help="recorded reason for crossing a rule")
    p.add_argument("--on", help="planned YYYY-MM-DD")
    p.add_argument("--notes")
    p.set_defaults(handler=plan_run)
    p = run.add_parser("start", help="start a planned run")
    p.add_argument("code")
    p.add_argument("--pre-ntu", required=True, help="incoming turbidity, NTU")
    p.add_argument("--start-dp-bar", required=True)
    p.add_argument("--on", help="started YYYY-MM-DD")
    p.set_defaults(handler=start_run)
    p = run.add_parser("complete", help="complete a running run")
    p.add_argument("code")
    p.add_argument("--volume-l", required=True)
    p.add_argument("--duration-min", type=int, required=True)
    p.add_argument("--post-ntu", required=True, help="outgoing turbidity, NTU")
    p.add_argument("--end-dp-bar", required=True)
    p.add_argument("--loss-l", help="wine lost to the filter, L")
    p.add_argument("--integrity-kind", choices=INTEGRITY_KINDS)
    p.add_argument("--integrity-result", choices=INTEGRITY_RESULTS)
    p.add_argument("--actual-cost", help="USD")
    p.add_argument("--override", help="recorded reason for crossing a rule")
    p.add_argument("--on", help="completed YYYY-MM-DD")
    p.set_defaults(handler=complete_run)
    p = run.add_parser("abort", help="abort a running run")
    p.add_argument("code")
    p.add_argument("--reason", required=True)
    p.add_argument("--volume-l", help="volume put through before aborting, L")
    p.add_argument("--loss-l")
    p.add_argument("--end-dp-bar")
    p.add_argument("--on", help="aborted YYYY-MM-DD")
    p.set_defaults(handler=abort_run)
    p = run.add_parser("cancel", help="cancel a planned run")
    p.add_argument("code")
    p.add_argument("--reason", required=True)
    p.set_defaults(handler=cancel_run)
    p = run.add_parser("list", help="list filtration runs")
    p.add_argument("--lot")
    p.add_argument("--media")
    p.add_argument("--purpose", choices=PURPOSES)
    p.add_argument("--status", choices=RUN_STATUSES)
    p.set_defaults(handler=list_runs)
    p = top.add_parser("lot", help="one lot's filtration state and spend")
    p.add_argument("--lot", required=True)
    p.set_defaults(handler=show_lot)
    p = top.add_parser("kinds", help="media kinds, purposes and bands")
    p.set_defaults(handler=kinds)
    p = top.add_parser("report", help="filtration across ageing/ready lots")
    p.add_argument("--as-of")
    p.set_defaults(handler=report)
