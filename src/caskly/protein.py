"""Protein stability: heat tests, bentonite trials and fining.

The proteins a white wine carries out of fermentation are soluble
in the cellar and insoluble in a warm shop window, where they
throw a haze no customer reads as harmless. Bentonite removes
them, but bentonite also strips aroma and flavour, so the craft
is the smallest dose that stabilises the wine -- found by trial,
not by habit. This module records that evidence chain.

* Two stability tests, each judged from its own measurements. A
  heat test holds a sample hot (at least 70 C for at least an
  hour) and compares turbidity before and after: a rise under
  2 NTU is stable, 2 to 5 NTU is borderline, over 5 NTU is
  unstable. A TCA precipitation test is judged by whether
  precipitate forms. The verdict is computed, never typed in,
  and a mistaken test is voided with a reason so the lot's state
  re-derives from the previous recorded test.
* Bentonite trials are the dose ladder: one bench fining per
  record, at a stated dose, heat-tested afterwards so the
  resulting turbidity rise gives a verdict on the same bands.
  The minimum effective dose is derived -- the lowest recorded
  dose that came back stable -- and that, not the highest dose
  anyone dared, is the recommendation. A ladder with no stable
  rung recommends nothing and says so. Two trials at the same
  dose on the same lot on the same day are a duplicate, refused
  so the ladder stays readable; void one to redo it.
* Fining treatments are planned against a lot, optionally
  anchored to the trial that sized them (which must belong to
  that lot and still stand). Each agent carries a house dose
  cap -- bentonite, casein, gelatin, isinglass, pea protein --
  because over-fining is a quality fault, not thoroughness. A
  bentonite dose below the lot's minimum effective dose is
  refused unless an override reason is recorded: the trial
  already proved that dose does not work. Bentonite on a red
  lot needs an override too, since it strips colour along with
  protein. A finished treatment derives total agent from the
  lot volume and flags stripping risk above 1 g/L of bentonite.
* A lot's protein state is derived, never stored: the latest
  recorded test's verdict, ``treated_unverified`` when a
  finished fining postdates that test (fined is not the same as
  proven), or ``untested``. Bottled and archived lots can
  neither be tested, trialled nor fined: once the wine is in
  glass the haze question is already answered.
"""

from __future__ import annotations

import argparse
import sqlite3
from datetime import date
from typing import Any

from caskly.cellar import get_lot
from caskly.common import entity_auditor, litres, on_date
from caskly.errors import (
    NotFoundError,
    TransitionError,
    ValidationError,
    conflict_or_validation,
)
from caskly.store import Store, row_dict
from caskly.values import (
    format_money,
    format_scaled,
    now_iso,
    optional_text,
    parse_date,
    parse_money,
    parse_scaled,
    require_choice,
    require_code,
    require_int,
    require_text,
)

METHODS = ("heat_test", "tca_test")
VERDICTS = ("stable", "borderline", "unstable")
TEST_STATUSES = ("recorded", "void")
TRIAL_STATUSES = ("recorded", "void")
TREATMENT_KINDS = (
    "bentonite",
    "bentonite_silica",
    "casein",
    "gelatin",
    "isinglass",
    "pea_protein",
    "other",
)
TREATMENT_STATUSES = ("planned", "done", "cancelled")
STABILITY_STATES = (
    "stable",
    "borderline",
    "unstable",
    "treated_unverified",
    "untested",
)
CLOSED_LOT_STATUSES = ("bottled", "archived")
REPORT_LOT_STATUSES = ("ageing", "ready")

# Heat-test verdict bands on the turbidity rise, in deci-NTU:
# below STABLE_MAX_DELTA stable, up to BORDERLINE_MAX_DELTA
# borderline, above that unstable.
STABLE_MAX_DELTA_DECI_NTU = 20
BORDERLINE_MAX_DELTA_DECI_NTU = 50
NTU_MAX_DECI = 10000
# A heat test proves nothing unless the sample actually got hot
# and stayed there: at least 70 C for at least an hour.
HEAT_TEST_MIN_TEMP_DECI_C = 700
HEAT_TEST_MAX_TEMP_DECI_C = 1000
HEAT_TEST_MIN_HOURS = 1
HEAT_TEST_MAX_HOURS = 48
# House dose caps in centi-g/L. Bentonite practice runs
# 0.2-1.0 g/L; 2.0 is the ceiling past which the wine is being
# stripped, not fined. Isinglass works in milligrams.
DOSE_CAPS_CENTI_G_L = {
    "bentonite": 200,
    "bentonite_silica": 200,
    "casein": 100,
    "gelatin": 30,
    "isinglass": 5,
    "pea_protein": 50,
    "other": 200,
}
BENTONITE_KINDS = ("bentonite", "bentonite_silica")
# Above this bentonite dose, aroma stripping is flagged.
STRIPPING_RISK_CENTI_G_L = 100
TRIAL_DOSE_MAX_CENTI_G_L = 200

_audit = entity_auditor("protein")


def delta_verdict(delta_deci_ntu: int) -> str:
    """Verdict for a turbidity rise, in deci-NTU."""
    if delta_deci_ntu < STABLE_MAX_DELTA_DECI_NTU:
        return "stable"
    if delta_deci_ntu <= BORDERLINE_MAX_DELTA_DECI_NTU:
        return "borderline"
    return "unstable"


def _money(value: str | None, field: str) -> int | None:
    if not value:
        return None
    cents = parse_money(value, field)
    if cents < 0:
        raise ValidationError(f"{field} must not be negative")
    return cents


def _ntu_deci(value: str | None, field: str) -> int | None:
    if value is None:
        return None
    return parse_scaled(value, field, 10, minimum=0, maximum=NTU_MAX_DECI)


def _dose_centi(value: str | None, field: str = "dose-g-l") -> int | None:
    if value is None:
        return None
    return parse_scaled(value, field, 100, minimum=1)


def _require_open_lot(lot: sqlite3.Row, action: str) -> None:
    if lot["status"] in CLOSED_LOT_STATUSES:
        raise TransitionError(
            f"lot {lot['code']} is {lot['status']}; it cannot be {action}"
        )


def get_test(store: Store, ref: str) -> sqlite3.Row:
    row = store.one(
        "SELECT t.*, l.code AS lot_code, l.status AS lot_status,"
        " l.volume_ml AS lot_volume_ml FROM protein_tests t"
        " JOIN wine_lots l ON l.id = t.lot_id"
        " WHERE t.code = ? COLLATE NOCASE OR t.id = ?",
        (ref, int(ref) if ref.isdigit() else -1),
    )
    if row is None:
        raise NotFoundError(f"no protein test {ref!r}")
    return row


def get_trial(store: Store, ref: str) -> sqlite3.Row:
    row = store.one(
        "SELECT tr.*, l.code AS lot_code, l.status AS lot_status,"
        " t.code AS test_code FROM bentonite_trials tr"
        " JOIN wine_lots l ON l.id = tr.lot_id"
        " LEFT JOIN protein_tests t ON t.id = tr.test_id"
        " WHERE tr.code = ? COLLATE NOCASE OR tr.id = ?",
        (ref, int(ref) if ref.isdigit() else -1),
    )
    if row is None:
        raise NotFoundError(f"no bentonite trial {ref!r}")
    return row


def get_treatment(store: Store, ref: str) -> sqlite3.Row:
    row = store.one(
        "SELECT tr.*, l.code AS lot_code, l.status AS lot_status,"
        " l.style AS lot_style, l.volume_ml AS lot_volume_ml,"
        " t.code AS trial_code FROM protein_treatments tr"
        " JOIN wine_lots l ON l.id = tr.lot_id"
        " LEFT JOIN bentonite_trials t ON t.id = tr.trial_id"
        " WHERE tr.code = ? COLLATE NOCASE OR tr.id = ?",
        (ref, int(ref) if ref.isdigit() else -1),
    )
    if row is None:
        raise NotFoundError(f"no protein treatment {ref!r}")
    return row


def _latest_test(store: Store, lot_id: int) -> sqlite3.Row | None:
    return store.one(
        "SELECT t.*, l.code AS lot_code FROM protein_tests t"
        " JOIN wine_lots l ON l.id = t.lot_id"
        " WHERE t.lot_id = ? AND t.status = 'recorded'"
        " ORDER BY t.tested_on DESC, t.id DESC LIMIT 1",
        (lot_id,),
    )


def _latest_done_treatment(store: Store, lot_id: int) -> sqlite3.Row | None:
    return store.one(
        "SELECT tr.*, l.code AS lot_code, l.style AS lot_style,"
        " l.volume_ml AS lot_volume_ml, t.code AS trial_code"
        " FROM protein_treatments tr"
        " JOIN wine_lots l ON l.id = tr.lot_id"
        " LEFT JOIN bentonite_trials t ON t.id = tr.trial_id"
        " WHERE tr.lot_id = ? AND tr.status = 'done'"
        " ORDER BY tr.done_on DESC, tr.id DESC LIMIT 1",
        (lot_id,),
    )


def minimum_effective_dose(store: Store, lot_id: int) -> int | None:
    """Lowest recorded trial dose (centi-g/L) that came back stable."""
    value = store.scalar(
        "SELECT MIN(dose_centi_g_l) FROM bentonite_trials"
        " WHERE lot_id = ? AND status = 'recorded'"
        " AND verdict = 'stable'",
        (lot_id,),
    )
    return None if value is None else int(value)


def stability_state(store: Store, lot_id: int) -> dict[str, Any]:
    """Derive a lot's protein state from its tests and finings."""
    latest_test = _latest_test(store, lot_id)
    latest_done = _latest_done_treatment(store, lot_id)
    if latest_done is not None and (
        latest_test is None
        or str(latest_done["done_on"]) > str(latest_test["tested_on"])
    ):
        state = "treated_unverified"
    elif latest_test is not None:
        state = str(latest_test["verdict"])
    else:
        state = "untested"
    min_dose = minimum_effective_dose(store, lot_id)
    return {
        "stability": state,
        "latest_test": None if latest_test is None else test_view(latest_test),
        "latest_treatment": (
            None if latest_done is None else treatment_view(latest_done)
        ),
        "minimum_effective_dose_g_l": (
            None if min_dose is None else format_scaled(min_dose, 100)
        ),
    }


def test_view(row: sqlite3.Row) -> dict[str, Any]:
    data = row_dict(row) or {}
    data.pop("lot_status", None)
    data.pop("lot_volume_ml", None)
    before = data.pop("turbidity_before_deci_ntu")
    after = data.pop("turbidity_after_deci_ntu")
    data["turbidity_before_ntu"] = (
        None if before is None else format_scaled(int(before), 10)
    )
    data["turbidity_after_ntu"] = (
        None if after is None else format_scaled(int(after), 10)
    )
    data["turbidity_delta_ntu"] = (
        format_scaled(int(after) - int(before), 10)
        if before is not None and after is not None
        else None
    )
    temp = data.pop("heat_temp_deci_c")
    data["heat_temp_c"] = None if temp is None else format_scaled(int(temp), 10)
    precipitate = data["precipitate_observed"]
    data["precipitate_observed"] = None if precipitate is None else bool(precipitate)
    return data


def trial_view(row: sqlite3.Row) -> dict[str, Any]:
    data = row_dict(row) or {}
    data.pop("lot_status", None)
    dose = data.pop("dose_centi_g_l")
    data["dose_g_l"] = format_scaled(int(dose), 100)
    data["dose_g_hl"] = format_scaled(int(dose) * 100, 100)
    delta = data.pop("turbidity_delta_deci_ntu")
    data["turbidity_delta_ntu"] = format_scaled(int(delta), 10)
    return data


def treatment_view(row: sqlite3.Row) -> dict[str, Any]:
    data = row_dict(row) or {}
    lot_volume_ml = int(data.pop("lot_volume_ml"))
    data.pop("lot_status", None)
    dose = data.pop("dose_centi_g_l")
    data["dose_g_l"] = format_scaled(int(dose), 100)
    budget = data.pop("budget_cents")
    actual = data.pop("actual_cost_cents")
    data["budget"] = None if budget is None else format_money(int(budget))
    data["actual_cost"] = None if actual is None else format_money(int(actual))
    data["variance"] = (
        format_money(int(actual) - int(budget))
        if budget is not None and actual is not None
        else None
    )
    if lot_volume_ml:
        # centi-g/L x ml / 1000 = centi-grams of agent in total.
        total_centi_g = int(dose) * lot_volume_ml // 1000
        data["agent_total_g"] = format_scaled(total_centi_g, 100)
        data["agent_total_kg"] = format_scaled(total_centi_g, 100000)
    else:
        data["agent_total_g"] = None
        data["agent_total_kg"] = None
    data["cost_per_litre"] = (
        format_money(int(actual) * 1000 // lot_volume_ml)
        if actual is not None and lot_volume_ml
        else None
    )
    data["stripping_risk"] = (
        data["kind"] in BENTONITE_KINDS and int(dose) > STRIPPING_RISK_CENTI_G_L
    )
    if data["status"] == "planned" and data.get("due_on"):
        data["overdue"] = str(data["due_on"]) < date.today().isoformat()
    else:
        data["overdue"] = False
    return data


def _validate_test_evidence(
    args: argparse.Namespace, method: str
) -> tuple[int | None, int | None, int | None, int | None, int | None, str]:
    """Return (before, after, temp_deci, hours, precipitate, verdict)."""
    before = _ntu_deci(args.before_ntu, "before-ntu")
    after = _ntu_deci(args.after_ntu, "after-ntu")
    temp = (
        None
        if args.heat_temp_c is None
        else parse_scaled(args.heat_temp_c, "heat-temp-c", 10)
    )
    hours = (
        None
        if args.duration_hours is None
        else require_int(
            args.duration_hours,
            "duration-hours",
            minimum=1,
            maximum=HEAT_TEST_MAX_HOURS,
        )
    )
    precipitate: bool | None = args.precipitate
    if method == "heat_test":
        if before is None or after is None:
            raise ValidationError("a heat test needs --before-ntu and --after-ntu")
        if after < before:
            raise ValidationError(
                "turbidity fell from"
                f" {format_scaled(before, 10)} to"
                f" {format_scaled(after, 10)} NTU under heat;"
                " check the readings"
            )
        if temp is None:
            raise ValidationError("a heat test needs --heat-temp-c")
        if temp < HEAT_TEST_MIN_TEMP_DECI_C:
            raise ValidationError(
                "a heat test holds the sample at 70 C or hotter;"
                f" {format_scaled(temp, 10)} C proves nothing"
            )
        if temp > HEAT_TEST_MAX_TEMP_DECI_C:
            raise ValidationError(
                f"heat-temp-c {format_scaled(temp, 10)} is above"
                " boiling; check the reading"
            )
        if hours is None:
            raise ValidationError("a heat test needs --duration-hours")
        if hours < HEAT_TEST_MIN_HOURS:
            raise ValidationError(
                f"a heat test runs at least {HEAT_TEST_MIN_HOURS} hour"
            )
        if precipitate is not None:
            raise ValidationError(
                "a heat test is judged by turbidity, not by"
                " --precipitate/--no-precipitate"
            )
        return before, after, temp, hours, None, delta_verdict(after - before)
    if before is not None or after is not None:
        raise ValidationError(
            "a TCA test is judged by precipitate, not by" " --before-ntu/--after-ntu"
        )
    if temp is not None or hours is not None:
        raise ValidationError(
            "a TCA test is not heated; drop --heat-temp-c/--duration-hours"
        )
    if precipitate is None:
        raise ValidationError("a TCA test needs --precipitate or --no-precipitate")
    verdict = "unstable" if precipitate else "stable"
    return None, None, None, None, int(precipitate), verdict


def add_test(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    code = require_code(args.code)
    lot = get_lot(store, args.lot)
    _require_open_lot(lot, "protein-tested")
    method = require_choice(args.method, "method", METHODS)
    before, after, temp, hours, precipitate, verdict = _validate_test_evidence(
        args, method
    )
    tested_on = on_date(args)
    with store.write(args.actor):
        try:
            cur = store.conn.execute(
                "INSERT INTO protein_tests (code, lot_id, tested_on,"
                " method, turbidity_before_deci_ntu,"
                " turbidity_after_deci_ntu, heat_temp_deci_c,"
                " duration_hours, precipitate_observed, verdict,"
                " tester, notes, created_at)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    code,
                    int(lot["id"]),
                    tested_on.isoformat(),
                    method,
                    before,
                    after,
                    temp,
                    hours,
                    precipitate,
                    verdict,
                    optional_text(args.tester, max_len=200),
                    optional_text(args.notes),
                    now_iso(),
                ),
            )
        except sqlite3.IntegrityError as exc:
            raise conflict_or_validation(
                exc, f"protein test {code} already exists"
            ) from exc
        _audit(
            store,
            args.actor,
            "test.add",
            "protein_tests",
            int(cur.lastrowid or 0),
            code=code,
            lot=lot["code"],
            method=method,
            verdict=verdict,
            turbidity_delta_ntu=(
                format_scaled(after - before, 10)
                if before is not None and after is not None
                else None
            ),
        )
    return {
        "test": test_view(get_test(store, code)),
        "stability": stability_state(store, int(lot["id"]))["stability"],
    }


def void_test(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    row = get_test(store, args.code)
    if row["status"] == "void":
        raise TransitionError(f"protein test {row['code']} is already void")
    reason = require_text(args.reason, "reason")
    with store.write(args.actor):
        store.conn.execute(
            "UPDATE protein_tests SET status = 'void'," " void_reason = ? WHERE id = ?",
            (reason, int(row["id"])),
        )
        _audit(
            store,
            args.actor,
            "test.void",
            "protein_tests",
            int(row["id"]),
            code=row["code"],
            lot=row["lot_code"],
            reason=reason,
        )
    return {
        "test": test_view(get_test(store, args.code)),
        "stability": stability_state(store, int(row["lot_id"]))["stability"],
    }


def list_tests(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    sql = (
        "SELECT t.*, l.code AS lot_code FROM protein_tests t"
        " JOIN wine_lots l ON l.id = t.lot_id WHERE 1 = 1"
    )
    params: list[Any] = []
    if args.lot:
        sql += " AND t.lot_id = ?"
        params.append(int(get_lot(store, args.lot)["id"]))
    if args.method:
        sql += " AND t.method = ?"
        params.append(require_choice(args.method, "method", METHODS))
    if args.verdict:
        sql += " AND t.verdict = ?"
        params.append(require_choice(args.verdict, "verdict", VERDICTS))
    if not args.include_void:
        sql += " AND t.status = 'recorded'"
    rows = store.all(sql + " ORDER BY t.tested_on DESC, t.id DESC", tuple(params))
    return {"tests": [test_view(row) for row in rows]}


def add_trial(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    code = require_code(args.code)
    lot = get_lot(store, args.lot)
    _require_open_lot(lot, "bentonite-trialled")
    dose = _dose_centi(args.dose_g_l)
    if dose is None:
        raise ValidationError("a trial needs --dose-g-l")
    if dose > TRIAL_DOSE_MAX_CENTI_G_L:
        raise ValidationError(
            f"trial dose {format_scaled(dose, 100)} g/L exceeds the"
            f" {format_scaled(TRIAL_DOSE_MAX_CENTI_G_L, 100)} g/L cap"
        )
    delta = _ntu_deci(args.delta_ntu, "delta-ntu")
    if delta is None:
        raise ValidationError(
            "a trial needs --delta-ntu, the turbidity rise of the"
            " fined sample under heat"
        )
    verdict = delta_verdict(delta)
    test_id: int | None = None
    if args.test:
        test = get_test(store, args.test)
        if int(test["lot_id"]) != int(lot["id"]):
            raise ValidationError(
                f"test {test['code']} belongs to lot"
                f" {test['lot_code']}, not {lot['code']}"
            )
        if test["status"] == "void":
            raise TransitionError(
                f"test {test['code']} is void; it cannot anchor a trial"
            )
        test_id = int(test["id"])
    trialled_on = on_date(args)
    duplicate = store.one(
        "SELECT code FROM bentonite_trials WHERE lot_id = ?"
        " AND trialled_on = ? AND dose_centi_g_l = ?"
        " AND status = 'recorded'",
        (int(lot["id"]), trialled_on.isoformat(), dose),
    )
    if duplicate is not None:
        raise ValidationError(
            f"trial {duplicate['code']} already fines lot"
            f" {lot['code']} at {format_scaled(dose, 100)} g/L on"
            f" {trialled_on.isoformat()}; void it to redo the rung"
        )
    with store.write(args.actor):
        try:
            cur = store.conn.execute(
                "INSERT INTO bentonite_trials (code, lot_id, test_id,"
                " trialled_on, dose_centi_g_l,"
                " turbidity_delta_deci_ntu, verdict, tester, notes,"
                " created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    code,
                    int(lot["id"]),
                    test_id,
                    trialled_on.isoformat(),
                    dose,
                    delta,
                    verdict,
                    optional_text(args.tester, max_len=200),
                    optional_text(args.notes),
                    now_iso(),
                ),
            )
        except sqlite3.IntegrityError as exc:
            raise conflict_or_validation(
                exc, f"bentonite trial {code} already exists"
            ) from exc
        _audit(
            store,
            args.actor,
            "trial.add",
            "bentonite_trials",
            int(cur.lastrowid or 0),
            code=code,
            lot=lot["code"],
            dose_g_l=format_scaled(dose, 100),
            verdict=verdict,
        )
    min_dose = minimum_effective_dose(store, int(lot["id"]))
    return {
        "trial": trial_view(get_trial(store, code)),
        "minimum_effective_dose_g_l": (
            None if min_dose is None else format_scaled(min_dose, 100)
        ),
    }


def void_trial(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    row = get_trial(store, args.code)
    if row["status"] == "void":
        raise TransitionError(f"bentonite trial {row['code']} is already void")
    reason = require_text(args.reason, "reason")
    with store.write(args.actor):
        store.conn.execute(
            "UPDATE bentonite_trials SET status = 'void',"
            " void_reason = ? WHERE id = ?",
            (reason, int(row["id"])),
        )
        _audit(
            store,
            args.actor,
            "trial.void",
            "bentonite_trials",
            int(row["id"]),
            code=row["code"],
            lot=row["lot_code"],
            reason=reason,
        )
    min_dose = minimum_effective_dose(store, int(row["lot_id"]))
    return {
        "trial": trial_view(get_trial(store, args.code)),
        "minimum_effective_dose_g_l": (
            None if min_dose is None else format_scaled(min_dose, 100)
        ),
    }


def list_trials(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    sql = (
        "SELECT tr.*, l.code AS lot_code, t.code AS test_code"
        " FROM bentonite_trials tr"
        " JOIN wine_lots l ON l.id = tr.lot_id"
        " LEFT JOIN protein_tests t ON t.id = tr.test_id WHERE 1 = 1"
    )
    params: list[Any] = []
    if args.lot:
        sql += " AND tr.lot_id = ?"
        params.append(int(get_lot(store, args.lot)["id"]))
    if args.verdict:
        sql += " AND tr.verdict = ?"
        params.append(require_choice(args.verdict, "verdict", VERDICTS))
    if not args.include_void:
        sql += " AND tr.status = 'recorded'"
    rows = store.all(
        sql + " ORDER BY tr.lot_id, tr.dose_centi_g_l, tr.id", tuple(params)
    )
    return {"trials": [trial_view(row) for row in rows]}


def plan_treatment(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    code = require_code(args.code)
    lot = get_lot(store, args.lot)
    _require_open_lot(lot, "protein-fined")
    kind = require_choice(args.kind, "kind", TREATMENT_KINDS)
    dose = _dose_centi(args.dose_g_l)
    if dose is None:
        raise ValidationError(f"{kind} needs --dose-g-l")
    cap = DOSE_CAPS_CENTI_G_L[kind]
    if dose > cap:
        raise ValidationError(
            f"{kind} dose {format_scaled(dose, 100)} g/L exceeds"
            f" the {format_scaled(cap, 100)} g/L house cap"
        )
    trial_id: int | None = None
    if args.trial:
        trial = get_trial(store, args.trial)
        if int(trial["lot_id"]) != int(lot["id"]):
            raise ValidationError(
                f"trial {trial['code']} belongs to lot"
                f" {trial['lot_code']}, not {lot['code']}"
            )
        if trial["status"] == "void":
            raise TransitionError(
                f"trial {trial['code']} is void; it cannot size a" " treatment"
            )
        trial_id = int(trial["id"])
    override = optional_text(args.override_reason, max_len=500)
    if kind in BENTONITE_KINDS:
        min_dose = minimum_effective_dose(store, int(lot["id"]))
        if min_dose is not None and dose < min_dose and not override:
            raise ValidationError(
                f"bentonite dose {format_scaled(dose, 100)} g/L is"
                " below the minimum effective dose"
                f" {format_scaled(min_dose, 100)} g/L the trials"
                " proved for this lot; raise the dose or record"
                " --override-reason"
            )
        if lot["style"] == "red" and not override:
            raise ValidationError(
                f"lot {lot['code']} is red; bentonite strips colour"
                " along with protein -- record --override-reason if"
                " that trade is intended"
            )
    planned_on = on_date(args)
    due_on = parse_date(args.due, "due") if args.due else None
    if due_on is not None and due_on < planned_on:
        raise ValidationError("due date must not be before the planned date")
    budget = _money(args.budget, "budget")
    with store.write(args.actor):
        try:
            cur = store.conn.execute(
                "INSERT INTO protein_treatments (code, lot_id,"
                " trial_id, kind, planned_on, due_on,"
                " dose_centi_g_l, budget_cents, override_reason,"
                " contractor, notes, created_at)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    code,
                    int(lot["id"]),
                    trial_id,
                    kind,
                    planned_on.isoformat(),
                    due_on.isoformat() if due_on else None,
                    dose,
                    budget,
                    override,
                    optional_text(args.contractor, max_len=200),
                    optional_text(args.notes),
                    now_iso(),
                ),
            )
        except sqlite3.IntegrityError as exc:
            raise conflict_or_validation(
                exc, f"protein treatment {code} already exists"
            ) from exc
        _audit(
            store,
            args.actor,
            "treat.plan",
            "protein_treatments",
            int(cur.lastrowid or 0),
            code=code,
            lot=lot["code"],
            kind=kind,
            dose_g_l=format_scaled(dose, 100),
            trial=args.trial,
            override_reason=override or None,
        )
    return {"treatment": treatment_view(get_treatment(store, code))}


def complete_treatment(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    row = get_treatment(store, args.code)
    if row["status"] != "planned":
        raise TransitionError(
            f"treatment {row['code']} is {row['status']}, not planned"
        )
    lot = get_lot(store, str(row["lot_code"]))
    _require_open_lot(lot, "protein-fined")
    done_on = on_date(args)
    if done_on < parse_date(str(row["planned_on"])):
        raise ValidationError("completion must not predate planning")
    actual = _money(args.actual_cost, "actual-cost")
    if actual is None:
        actual = row["budget_cents"]
    with store.write(args.actor):
        store.conn.execute(
            "UPDATE protein_treatments SET status = 'done',"
            " done_on = ?, actual_cost_cents = ? WHERE id = ?",
            (done_on.isoformat(), actual, int(row["id"])),
        )
        _audit(
            store,
            args.actor,
            "treat.done",
            "protein_treatments",
            int(row["id"]),
            code=row["code"],
            lot=row["lot_code"],
            kind=row["kind"],
            actual_cost_cents=actual,
        )
    return {
        "treatment": treatment_view(get_treatment(store, args.code)),
        "stability": stability_state(store, int(row["lot_id"]))["stability"],
    }


def cancel_treatment(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    row = get_treatment(store, args.code)
    if row["status"] != "planned":
        raise TransitionError(
            f"treatment {row['code']} is {row['status']}, not planned"
        )
    reason = require_text(args.reason, "reason")
    with store.write(args.actor):
        store.conn.execute(
            "UPDATE protein_treatments SET status = 'cancelled',"
            " cancel_reason = ? WHERE id = ?",
            (reason, int(row["id"])),
        )
        _audit(
            store,
            args.actor,
            "treat.cancel",
            "protein_treatments",
            int(row["id"]),
            code=row["code"],
            lot=row["lot_code"],
            reason=reason,
        )
    return {"treatment": treatment_view(get_treatment(store, args.code))}


def list_treatments(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    sql = (
        "SELECT tr.*, l.code AS lot_code, l.style AS lot_style,"
        " l.volume_ml AS lot_volume_ml, t.code AS trial_code"
        " FROM protein_treatments tr"
        " JOIN wine_lots l ON l.id = tr.lot_id"
        " LEFT JOIN bentonite_trials t ON t.id = tr.trial_id WHERE 1 = 1"
    )
    params: list[Any] = []
    if args.lot:
        sql += " AND tr.lot_id = ?"
        params.append(int(get_lot(store, args.lot)["id"]))
    if args.kind:
        sql += " AND tr.kind = ?"
        params.append(require_choice(args.kind, "kind", TREATMENT_KINDS))
    if args.status:
        sql += " AND tr.status = ?"
        params.append(require_choice(args.status, "status", TREATMENT_STATUSES))
    rows = store.all(sql + " ORDER BY tr.planned_on DESC, tr.id DESC", tuple(params))
    return {"treatments": [treatment_view(row) for row in rows]}


def _lot_spend(store: Store, lot_id: int) -> tuple[int, int]:
    """(spend_cents, planned_budget_cents) for one lot."""
    spend = store.scalar(
        "SELECT COALESCE(SUM(actual_cost_cents), 0)"
        " FROM protein_treatments WHERE lot_id = ? AND status = 'done'",
        (lot_id,),
    )
    planned = store.scalar(
        "SELECT COALESCE(SUM(budget_cents), 0) FROM protein_treatments"
        " WHERE lot_id = ? AND status = 'planned'",
        (lot_id,),
    )
    return int(spend or 0), int(planned or 0)


def show_lot(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    lot = get_lot(store, args.lot)
    state = stability_state(store, int(lot["id"]))
    trials = [
        trial_view(row)
        for row in store.all(
            "SELECT tr.*, l.code AS lot_code, t.code AS test_code"
            " FROM bentonite_trials tr"
            " JOIN wine_lots l ON l.id = tr.lot_id"
            " LEFT JOIN protein_tests t ON t.id = tr.test_id"
            " WHERE tr.lot_id = ? AND tr.status = 'recorded'"
            " ORDER BY tr.dose_centi_g_l, tr.id",
            (int(lot["id"]),),
        )
    ]
    treatments = [
        treatment_view(row)
        for row in store.all(
            "SELECT tr.*, l.code AS lot_code, l.style AS lot_style,"
            " l.volume_ml AS lot_volume_ml, t.code AS trial_code"
            " FROM protein_treatments tr"
            " JOIN wine_lots l ON l.id = tr.lot_id"
            " LEFT JOIN bentonite_trials t ON t.id = tr.trial_id"
            " WHERE tr.lot_id = ? ORDER BY tr.planned_on DESC, tr.id DESC",
            (int(lot["id"]),),
        )
    ]
    spend, planned_budget = _lot_spend(store, int(lot["id"]))
    counts = store.one(
        "SELECT COUNT(*) AS tests,"
        " SUM(CASE WHEN status = 'recorded' THEN 1 ELSE 0 END)"
        "   AS recorded"
        " FROM protein_tests WHERE lot_id = ?",
        (int(lot["id"]),),
    )
    volume_ml = int(lot["volume_ml"])
    return {
        "lot": {
            "code": lot["code"],
            "name": lot["name"],
            "vintage": int(lot["vintage"]),
            "style": lot["style"],
            "status": lot["status"],
            "volume_l": litres(volume_ml),
            "variety_name": lot["variety_name"],
        },
        "stability": state["stability"],
        "latest_test": state["latest_test"],
        "latest_treatment": state["latest_treatment"],
        "minimum_effective_dose_g_l": state["minimum_effective_dose_g_l"],
        "recommended_dose_g_l": state["minimum_effective_dose_g_l"],
        "tests_recorded": int(counts["recorded"] or 0) if counts else 0,
        "tests_total": int(counts["tests"]) if counts else 0,
        "trials": trials,
        "trials_recorded": len(trials),
        "treatments": treatments,
        "treatments_planned": sum(
            1 for item in treatments if item["status"] == "planned"
        ),
        "treatments_done": sum(1 for item in treatments if item["status"] == "done"),
        "spend": format_money(spend),
        "planned_budget": format_money(planned_budget),
        "cost_per_litre": (
            format_money(spend * 1000 // volume_ml) if volume_ml else None
        ),
    }


def _lot_summary(store: Store, lot: sqlite3.Row) -> dict[str, Any]:
    state = stability_state(store, int(lot["id"]))
    latest = state["latest_test"]
    trials = store.scalar(
        "SELECT COUNT(*) FROM bentonite_trials"
        " WHERE lot_id = ? AND status = 'recorded'",
        (int(lot["id"]),),
    )
    return {
        "lot_code": lot["code"],
        "name": lot["name"],
        "vintage": int(lot["vintage"]),
        "style": lot["style"],
        "status": lot["status"],
        "volume_l": litres(int(lot["volume_ml"])),
        "stability": state["stability"],
        "latest_test_code": None if latest is None else latest["code"],
        "latest_verdict": None if latest is None else latest["verdict"],
        "latest_tested_on": None if latest is None else latest["tested_on"],
        "trials_recorded": int(trials or 0),
        "minimum_effective_dose_g_l": state["minimum_effective_dose_g_l"],
    }


def report(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    as_of = parse_date(args.as_of, "as-of") if args.as_of else date.today()
    lots = store.all(
        "SELECT * FROM wine_lots WHERE status IN ('ageing', 'ready')" " ORDER BY code"
    )
    summaries = [_lot_summary(store, lot) for lot in lots]
    by_state = {state: 0 for state in STABILITY_STATES}
    volume_by_state = {state: 0 for state in STABILITY_STATES}
    for lot, summary in zip(lots, summaries, strict=True):
        state = str(summary["stability"])
        by_state[state] += 1
        volume_by_state[state] += int(lot["volume_ml"])
    overdue = [
        treatment_view(row)
        for row in store.all(
            "SELECT tr.*, l.code AS lot_code, l.style AS lot_style,"
            " l.volume_ml AS lot_volume_ml, t.code AS trial_code"
            " FROM protein_treatments tr"
            " JOIN wine_lots l ON l.id = tr.lot_id"
            " LEFT JOIN bentonite_trials t ON t.id = tr.trial_id"
            " WHERE tr.status = 'planned' AND tr.due_on IS NOT NULL"
            " AND tr.due_on < ? ORDER BY tr.due_on, tr.id",
            (as_of.isoformat(),),
        )
    ]
    spend = store.scalar(
        "SELECT COALESCE(SUM(actual_cost_cents), 0)"
        " FROM protein_treatments WHERE status = 'done'"
    )
    planned_budget = store.scalar(
        "SELECT COALESCE(SUM(budget_cents), 0)"
        " FROM protein_treatments WHERE status = 'planned'"
    )
    tests_recorded = store.scalar(
        "SELECT COUNT(*) FROM protein_tests WHERE status = 'recorded'"
    )
    trials_recorded = store.scalar(
        "SELECT COUNT(*) FROM bentonite_trials WHERE status = 'recorded'"
    )
    bentonite = store.one(
        "SELECT COUNT(*) AS done,"
        " COALESCE(AVG(dose_centi_g_l), 0) AS avg_dose"
        " FROM protein_treatments WHERE status = 'done'"
        " AND kind IN ('bentonite', 'bentonite_silica')"
    )
    return {
        "as_of": as_of.isoformat(),
        "lots_considered": len(summaries),
        "lots_by_stability": by_state,
        "volume_l_by_stability": {
            state: litres(volume_by_state[state]) for state in STABILITY_STATES
        },
        "unstable_lots": [
            item for item in summaries if item["stability"] == "unstable"
        ],
        "borderline_lots": [
            item for item in summaries if item["stability"] == "borderline"
        ],
        "treated_unverified_lots": [
            item for item in summaries if item["stability"] == "treated_unverified"
        ],
        "untested_lots": [
            item for item in summaries if item["stability"] == "untested"
        ],
        "trialled_without_stable_dose": [
            item
            for item in summaries
            if item["trials_recorded"] > 0
            and item["minimum_effective_dose_g_l"] is None
        ],
        "overdue_treatments": overdue,
        "tests_recorded": int(tests_recorded or 0),
        "trials_recorded": int(trials_recorded or 0),
        "bentonite_treatments_done": (
            int(bentonite["done"]) if bentonite is not None else 0
        ),
        "average_bentonite_dose_g_l": (
            format_scaled(int(round(float(bentonite["avg_dose"]))), 100)
            if bentonite is not None and int(bentonite["done"]) > 0
            else None
        ),
        "spend": format_money(int(spend or 0)),
        "planned_budget": format_money(int(planned_budget or 0)),
    }


def register(sub: argparse._SubParsersAction[Any]) -> None:
    top = sub.add_parser(
        "protein", help="protein stability tests, trials and fining"
    ).add_subparsers(dest="protein_command", required=True)
    test = top.add_parser("test", help="stability tests").add_subparsers(
        dest="test_command", required=True
    )
    p = test.add_parser("add", help="record a stability test")
    p.add_argument("code")
    p.add_argument("--lot", required=True)
    p.add_argument("--method", required=True, choices=METHODS)
    p.add_argument("--before-ntu", help="turbidity before heat, NTU")
    p.add_argument("--after-ntu", help="turbidity after heat, NTU")
    p.add_argument("--heat-temp-c", help="sample holding temperature, C")
    p.add_argument("--duration-hours", type=int)
    p.add_argument(
        "--precipitate",
        action=argparse.BooleanOptionalAction,
        default=None,
        help="precipitate observed (--no-precipitate for none)",
    )
    p.add_argument("--tester")
    p.add_argument("--on", help="tested YYYY-MM-DD")
    p.add_argument("--notes")
    p.set_defaults(handler=add_test)
    p = test.add_parser("void", help="void a mistaken test")
    p.add_argument("code")
    p.add_argument("--reason", required=True)
    p.set_defaults(handler=void_test)
    p = test.add_parser("list", help="list stability tests")
    p.add_argument("--lot")
    p.add_argument("--method", choices=METHODS)
    p.add_argument("--verdict", choices=VERDICTS)
    p.add_argument("--include-void", action="store_true")
    p.set_defaults(handler=list_tests)
    trial = top.add_parser("trial", help="bentonite dose-ladder trials").add_subparsers(
        dest="trial_command", required=True
    )
    p = trial.add_parser("add", help="record one rung of the ladder")
    p.add_argument("code")
    p.add_argument("--lot", required=True)
    p.add_argument("--dose-g-l", required=True, help="bentonite dose, g/L")
    p.add_argument(
        "--delta-ntu",
        required=True,
        help="turbidity rise of the fined sample under heat, NTU",
    )
    p.add_argument("--test", help="test that prompted the trial")
    p.add_argument("--tester")
    p.add_argument("--on", help="trialled YYYY-MM-DD")
    p.add_argument("--notes")
    p.set_defaults(handler=add_trial)
    p = trial.add_parser("void", help="void a mistaken trial")
    p.add_argument("code")
    p.add_argument("--reason", required=True)
    p.set_defaults(handler=void_trial)
    p = trial.add_parser("list", help="list trials, lowest dose first")
    p.add_argument("--lot")
    p.add_argument("--verdict", choices=VERDICTS)
    p.add_argument("--include-void", action="store_true")
    p.set_defaults(handler=list_trials)
    treat = top.add_parser("treat", help="fining treatments").add_subparsers(
        dest="treat_command", required=True
    )
    p = treat.add_parser("plan", help="plan a fining treatment")
    p.add_argument("code")
    p.add_argument("--lot", required=True)
    p.add_argument("--kind", required=True, choices=TREATMENT_KINDS)
    p.add_argument("--dose-g-l", required=True, help="agent dose, g/L")
    p.add_argument("--trial", help="trial that sized the dose")
    p.add_argument(
        "--override-reason",
        help="why a below-minimum or red-lot bentonite dose is intended",
    )
    p.add_argument("--budget", help="USD")
    p.add_argument("--due", help="due YYYY-MM-DD")
    p.add_argument("--contractor")
    p.add_argument("--on", help="planned YYYY-MM-DD")
    p.add_argument("--notes")
    p.set_defaults(handler=plan_treatment)
    p = treat.add_parser("done", help="complete a planned treatment")
    p.add_argument("code")
    p.add_argument("--actual-cost", help="USD; defaults to budget")
    p.add_argument("--on", help="completed YYYY-MM-DD")
    p.set_defaults(handler=complete_treatment)
    p = treat.add_parser("cancel", help="cancel a planned treatment")
    p.add_argument("code")
    p.add_argument("--reason", required=True)
    p.set_defaults(handler=cancel_treatment)
    p = treat.add_parser("list", help="list treatments")
    p.add_argument("--lot")
    p.add_argument("--kind", choices=TREATMENT_KINDS)
    p.add_argument("--status", choices=TREATMENT_STATUSES)
    p.set_defaults(handler=list_treatments)
    p = top.add_parser("lot", help="one lot's stability, ladder and spend")
    p.add_argument("--lot", required=True)
    p.set_defaults(handler=show_lot)
    p = top.add_parser("report", help="stability across ageing/ready lots")
    p.add_argument("--as-of")
    p.set_defaults(handler=report)
