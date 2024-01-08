"""Tartrate stability: crystal tests and stabilisation treatments.

Potassium bitartrate is soluble in warm wine and barely soluble in
cold wine, so a white that leaves the cellar clear can throw a
harmless but alarming crop of crystals in a customer's fridge.
This module records the evidence that a lot will not do that --
and the work done when the evidence says it will -- because
"bottled on a hope" is how a stable-looking wine becomes a
returns problem.

* Three test methods, each with its own required evidence. A
  conductivity (mini-contact) test seeds a chilled sample with
  bitartrate and measures how far conductivity falls as crystals
  form: a drop under three percent is stable, three to five is
  borderline, over five is unstable. A cold test holds the sample
  at or below freezing for at least a day and looks for crystals.
  A freeze test goes to -4 C or colder. The verdict is computed
  from the measurements, never typed in, and a mistaken test is
  voided with a reason rather than deleted, so the lot's state
  re-derives from the previous recorded test.
* Treatments are planned against a lot (optionally anchored to
  the test that condemned it, which must belong to that lot):
  cold stabilisation and the contact process carry a holding
  temperature, CMC / metatartaric acid / mannoprotein carry a
  dose capped at the legal or practical maximum, and
  electrodialysis / ion exchange carry a treated volume that
  cannot exceed what the lot actually holds. Irrelevant fields
  for a kind are refused instead of silently ignored.
* A lot's stability state is derived, never stored: the latest
  recorded test's verdict, ``treated_unverified`` when a finished
  treatment postdates that test (treated is not the same as
  proven), or ``untested``. A test on the same day as a treatment
  counts as its verification; void it if it was sampled before.
* Bottled and archived lots can neither be tested nor treated:
  once the wine is in glass the question is already answered.
  Spend and cost per litre treated come from finished treatments,
  counting a treatment with no recorded volume against the whole
  lot it was applied to.
"""

from __future__ import annotations

import argparse
import sqlite3
from datetime import date
from typing import Any

from caskly.cellar import get_lot
from caskly.common import entity_auditor, litres, on_date, parse_litres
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
    percent,
    require_choice,
    require_code,
    require_int,
    require_text,
)

METHODS = ("conductivity", "cold_test", "freeze_test")
VERDICTS = ("stable", "unstable", "borderline")
TEST_STATUSES = ("recorded", "void")
TREATMENT_KINDS = (
    "cold_stabilisation",
    "contact_process",
    "cmc",
    "metatartaric",
    "mannoprotein",
    "electrodialysis",
    "ion_exchange",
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

# Conductivity verdict bands, in percent drop (one decimal place):
# below STABLE_MAX_DROP_PCT stable, up to BORDERLINE_MAX_DROP_PCT
# borderline, above that unstable.
STABLE_MAX_DROP_PCT = 3.0
BORDERLINE_MAX_DROP_PCT = 5.0
# Cold test: sample held at/below 0 C for at least a day.
COLD_TEST_MAX_TEMP_DECI_C = 0
COLD_TEST_MIN_HOURS = 24
# Freeze test: sample taken to -4 C or colder.
FREEZE_TEST_MAX_TEMP_DECI_C = -40
TEST_TEMP_MIN_DECI_C = -200
TEST_TEMP_MAX_DECI_C = 100
# Cold stabilisation / contact process holding temperature, deci-C.
TREAT_TEMP_MIN_DECI_C = -80
TREAT_TEMP_MAX_DECI_C = 20
# Additive dose caps in centi-g/L: CMC and metatartaric acid are
# legally capped at 0.1 g/L; mannoprotein practice caps at 0.3 g/L.
DOSE_CAPS_CENTI_G_L = {"cmc": 10, "metatartaric": 10, "mannoprotein": 30}
TEMP_KINDS = ("cold_stabilisation", "contact_process")
DOSE_KINDS = ("cmc", "metatartaric", "mannoprotein")
VOLUME_KINDS = ("electrodialysis", "ion_exchange")

_audit = entity_auditor("tartrate")


def conductivity_drop_pct(before_us: int, after_us: int) -> float:
    """Percent conductivity fall, one decimal, from integer uS/cm."""
    return percent(before_us - after_us, before_us)


def conductivity_verdict(drop_pct: float) -> str:
    if drop_pct < STABLE_MAX_DROP_PCT:
        return "stable"
    if drop_pct <= BORDERLINE_MAX_DROP_PCT:
        return "borderline"
    return "unstable"


def _money(value: str | None, field: str) -> int | None:
    if not value:
        return None
    cents = parse_money(value, field)
    if cents < 0:
        raise ValidationError(f"{field} must not be negative")
    return cents


def _temp_deci(value: str | None, field: str = "temp-c") -> int | None:
    if value is None:
        return None
    return parse_scaled(
        value,
        field,
        10,
        minimum=TEST_TEMP_MIN_DECI_C,
        maximum=TEST_TEMP_MAX_DECI_C,
    )


def _require_open_lot(lot: sqlite3.Row, action: str) -> None:
    if lot["status"] in CLOSED_LOT_STATUSES:
        raise TransitionError(
            f"lot {lot['code']} is {lot['status']}; it cannot be {action}"
        )


def get_test(store: Store, ref: str) -> sqlite3.Row:
    row = store.one(
        "SELECT t.*, l.code AS lot_code, l.status AS lot_status,"
        " l.volume_ml AS lot_volume_ml FROM tartrate_tests t"
        " JOIN wine_lots l ON l.id = t.lot_id"
        " WHERE t.code = ? COLLATE NOCASE OR t.id = ?",
        (ref, int(ref) if ref.isdigit() else -1),
    )
    if row is None:
        raise NotFoundError(f"no tartrate test {ref!r}")
    return row


def get_treatment(store: Store, ref: str) -> sqlite3.Row:
    row = store.one(
        "SELECT tr.*, l.code AS lot_code, l.status AS lot_status,"
        " l.volume_ml AS lot_volume_ml, t.code AS test_code"
        " FROM tartrate_treatments tr"
        " JOIN wine_lots l ON l.id = tr.lot_id"
        " LEFT JOIN tartrate_tests t ON t.id = tr.test_id"
        " WHERE tr.code = ? COLLATE NOCASE OR tr.id = ?",
        (ref, int(ref) if ref.isdigit() else -1),
    )
    if row is None:
        raise NotFoundError(f"no tartrate treatment {ref!r}")
    return row


def _latest_test(store: Store, lot_id: int) -> sqlite3.Row | None:
    return store.one(
        "SELECT t.*, l.code AS lot_code FROM tartrate_tests t"
        " JOIN wine_lots l ON l.id = t.lot_id"
        " WHERE t.lot_id = ? AND t.status = 'recorded'"
        " ORDER BY t.tested_on DESC, t.id DESC LIMIT 1",
        (lot_id,),
    )


def _latest_done_treatment(store: Store, lot_id: int) -> sqlite3.Row | None:
    return store.one(
        "SELECT tr.*, l.code AS lot_code,"
        " l.volume_ml AS lot_volume_ml, t.code AS test_code"
        " FROM tartrate_treatments tr"
        " JOIN wine_lots l ON l.id = tr.lot_id"
        " LEFT JOIN tartrate_tests t ON t.id = tr.test_id"
        " WHERE tr.lot_id = ? AND tr.status = 'done'"
        " ORDER BY tr.done_on DESC, tr.id DESC LIMIT 1",
        (lot_id,),
    )


def stability_state(store: Store, lot_id: int) -> dict[str, Any]:
    """Derive a lot's tartrate state from its tests and treatments."""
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
    return {
        "stability": state,
        "latest_test": None if latest_test is None else test_view(latest_test),
        "latest_treatment": (
            None if latest_done is None else treatment_view(latest_done)
        ),
    }


def test_view(row: sqlite3.Row) -> dict[str, Any]:
    data = row_dict(row) or {}
    data.pop("lot_status", None)
    data.pop("lot_volume_ml", None)
    before = data.get("conductivity_before_us")
    after = data.get("conductivity_after_us")
    data["conductivity_drop_pct"] = (
        conductivity_drop_pct(int(before), int(after))
        if before is not None and after is not None
        else None
    )
    temp = data.pop("test_temp_deci_c")
    data["test_temp_c"] = None if temp is None else format_scaled(int(temp), 10)
    crystals = data["crystals_observed"]
    data["crystals_observed"] = None if crystals is None else bool(crystals)
    return data


def treatment_view(row: sqlite3.Row) -> dict[str, Any]:
    data = row_dict(row) or {}
    lot_volume_ml = int(data.pop("lot_volume_ml"))
    data.pop("lot_status", None)
    temp = data.pop("temp_deci_c")
    data["temp_c"] = None if temp is None else format_scaled(int(temp), 10)
    dose = data.pop("dose_centi_g_l")
    data["dose_g_l"] = None if dose is None else format_scaled(int(dose), 100)
    volume_ml = data.pop("volume_ml")
    data["volume_l"] = None if volume_ml is None else litres(int(volume_ml))
    budget = data.pop("budget_cents")
    actual = data.pop("actual_cost_cents")
    data["budget"] = None if budget is None else format_money(int(budget))
    data["actual_cost"] = None if actual is None else format_money(int(actual))
    data["variance"] = (
        format_money(int(actual) - int(budget))
        if budget is not None and actual is not None
        else None
    )
    # The wine actually put through the treatment: the recorded
    # volume, or the whole lot when none was recorded.
    treated_ml = int(volume_ml) if volume_ml is not None else lot_volume_ml
    data["treated_volume_l"] = litres(treated_ml) if treated_ml else None
    if dose is not None and treated_ml:
        # centi-g/L x ml / 1000 = centi-grams of additive in total.
        total_centi_g = int(dose) * treated_ml // 1000
        data["additive_total_g"] = format_scaled(total_centi_g, 100)
    else:
        data["additive_total_g"] = None
    if actual is not None and treated_ml:
        data["cost_per_litre"] = format_money(int(actual) * 1000 // treated_ml)
    else:
        data["cost_per_litre"] = None
    if data["status"] == "planned" and data.get("due_on"):
        data["overdue"] = str(data["due_on"]) < date.today().isoformat()
    else:
        data["overdue"] = False
    return data


def _validate_test_evidence(
    args: argparse.Namespace, method: str
) -> tuple[int | None, int | None, int | None, int | None, int | None, str]:
    """Return (before, after, temp_deci, hours, crystals, verdict)."""
    before = (
        None
        if args.before_us is None
        else require_int(args.before_us, "before-us", minimum=1)
    )
    after = (
        None
        if args.after_us is None
        else require_int(args.after_us, "after-us", minimum=1)
    )
    temp = _temp_deci(args.temp_c)
    hours = (
        None
        if args.duration_hours is None
        else require_int(args.duration_hours, "duration-hours", minimum=1)
    )
    crystals: bool | None = args.crystals
    if method == "conductivity":
        if before is None or after is None:
            raise ValidationError(
                "a conductivity test needs --before-us and --after-us"
            )
        if after > before:
            raise ValidationError(
                f"conductivity rose from {before} to {after} uS/cm;"
                " seeding can only drop it -- check the readings"
            )
        if crystals is not None:
            raise ValidationError(
                "a conductivity test is judged by the drop, not by"
                " --crystals/--no-crystals"
            )
        verdict = conductivity_verdict(conductivity_drop_pct(before, after))
        return before, after, temp, hours, None, verdict
    if before is not None or after is not None:
        raise ValidationError(
            f"a {method} is judged by crystals, not by" " --before-us/--after-us"
        )
    if crystals is None:
        raise ValidationError(f"a {method} needs --crystals or --no-crystals")
    if temp is None:
        raise ValidationError(f"a {method} needs --temp-c")
    if method == "cold_test":
        if temp > COLD_TEST_MAX_TEMP_DECI_C:
            raise ValidationError(
                "a cold test is held at or below 0 C; "
                f"{format_scaled(temp, 10)} C proves nothing"
            )
        if hours is None:
            raise ValidationError("a cold test needs --duration-hours")
        if hours < COLD_TEST_MIN_HOURS:
            raise ValidationError(
                f"a cold test runs at least {COLD_TEST_MIN_HOURS} hours;"
                f" {hours} is too short to grow crystals"
            )
    else:  # freeze_test
        if temp > FREEZE_TEST_MAX_TEMP_DECI_C:
            raise ValidationError(
                "a freeze test goes to -4 C or colder; "
                f"{format_scaled(temp, 10)} C is only a cold test"
            )
    verdict = "unstable" if crystals else "stable"
    return None, None, temp, hours, int(crystals), verdict


def add_test(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    code = require_code(args.code)
    lot = get_lot(store, args.lot)
    _require_open_lot(lot, "tartrate-tested")
    method = require_choice(args.method, "method", METHODS)
    before, after, temp, hours, crystals, verdict = _validate_test_evidence(
        args, method
    )
    tested_on = on_date(args)
    with store.write(args.actor):
        try:
            cur = store.conn.execute(
                "INSERT INTO tartrate_tests (code, lot_id, tested_on,"
                " method, conductivity_before_us,"
                " conductivity_after_us, test_temp_deci_c,"
                " duration_hours, crystals_observed, verdict, tester,"
                " notes, created_at)"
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
                    crystals,
                    verdict,
                    optional_text(args.tester, max_len=200),
                    optional_text(args.notes),
                    now_iso(),
                ),
            )
        except sqlite3.IntegrityError as exc:
            raise conflict_or_validation(
                exc, f"tartrate test {code} already exists"
            ) from exc
        _audit(
            store,
            args.actor,
            "test.add",
            "tartrate_tests",
            int(cur.lastrowid or 0),
            code=code,
            lot=lot["code"],
            method=method,
            verdict=verdict,
            conductivity_drop_pct=(
                conductivity_drop_pct(before, after)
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
        raise TransitionError(f"tartrate test {row['code']} is already void")
    reason = require_text(args.reason, "reason")
    with store.write(args.actor):
        store.conn.execute(
            "UPDATE tartrate_tests SET status = 'void',"
            " void_reason = ? WHERE id = ?",
            (reason, int(row["id"])),
        )
        _audit(
            store,
            args.actor,
            "test.void",
            "tartrate_tests",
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
        "SELECT t.*, l.code AS lot_code FROM tartrate_tests t"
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


def _validate_treatment_plan(
    args: argparse.Namespace, kind: str, lot: sqlite3.Row
) -> tuple[int | None, int | None, int | None]:
    """Return (temp_deci, dose_centi_g_l, volume_ml) for the kind."""
    temp = _temp_deci(args.temp_c)
    dose = (
        None
        if args.dose_g_l is None
        else parse_scaled(args.dose_g_l, "dose-g-l", 100, minimum=1)
    )
    volume_ml = parse_litres(args.volume_l) if args.volume_l else None
    if kind in TEMP_KINDS:
        if temp is None:
            raise ValidationError(f"{kind} needs --temp-c")
        if not TREAT_TEMP_MIN_DECI_C <= temp <= TREAT_TEMP_MAX_DECI_C:
            raise ValidationError(
                f"{kind} is held between -8 and 2 C;"
                f" {format_scaled(temp, 10)} C is outside that"
            )
    elif temp is not None and kind != "other":
        raise ValidationError(f"{kind} has no holding temperature; drop --temp-c")
    if kind in DOSE_KINDS:
        if dose is None:
            raise ValidationError(f"{kind} needs --dose-g-l")
        cap = DOSE_CAPS_CENTI_G_L[kind]
        if dose > cap:
            raise ValidationError(
                f"{kind} dose {format_scaled(dose, 100)} g/L exceeds"
                f" the {format_scaled(cap, 100)} g/L cap"
            )
    elif dose is not None and kind != "other":
        raise ValidationError(f"{kind} takes no additive dose; drop --dose-g-l")
    if kind in VOLUME_KINDS:
        if volume_ml is None:
            raise ValidationError(f"{kind} needs --volume-l")
    elif volume_ml is not None and kind != "other":
        raise ValidationError(f"{kind} treats the whole lot; drop --volume-l")
    if volume_ml is not None:
        if volume_ml <= 0:
            raise ValidationError("volume-l must be positive")
        held = int(lot["volume_ml"])
        if volume_ml > held:
            raise ValidationError(
                f"volume-l {litres(volume_ml)} exceeds lot"
                f" {lot['code']}'s {litres(held)} L"
            )
    if (
        kind == "other"
        and temp is not None
        and not (TREAT_TEMP_MIN_DECI_C <= temp <= TREAT_TEMP_MAX_DECI_C)
    ):
        raise ValidationError("temp-c for a treatment is between -8 and 2 C")
    return temp, dose, volume_ml


def plan_treatment(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    code = require_code(args.code)
    lot = get_lot(store, args.lot)
    _require_open_lot(lot, "tartrate-treated")
    kind = require_choice(args.kind, "kind", TREATMENT_KINDS)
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
                f"test {test['code']} is void; it cannot anchor a treatment"
            )
        test_id = int(test["id"])
    temp, dose, volume_ml = _validate_treatment_plan(args, kind, lot)
    planned_on = on_date(args)
    due_on = parse_date(args.due, "due") if args.due else None
    if due_on is not None and due_on < planned_on:
        raise ValidationError("due date must not be before the planned date")
    budget = _money(args.budget, "budget")
    with store.write(args.actor):
        try:
            cur = store.conn.execute(
                "INSERT INTO tartrate_treatments (code, lot_id,"
                " test_id, kind, planned_on, due_on, temp_deci_c,"
                " dose_centi_g_l, volume_ml, budget_cents, contractor,"
                " notes, created_at)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    code,
                    int(lot["id"]),
                    test_id,
                    kind,
                    planned_on.isoformat(),
                    due_on.isoformat() if due_on else None,
                    temp,
                    dose,
                    volume_ml,
                    budget,
                    optional_text(args.contractor, max_len=200),
                    optional_text(args.notes),
                    now_iso(),
                ),
            )
        except sqlite3.IntegrityError as exc:
            raise conflict_or_validation(
                exc, f"tartrate treatment {code} already exists"
            ) from exc
        _audit(
            store,
            args.actor,
            "treat.plan",
            "tartrate_treatments",
            int(cur.lastrowid or 0),
            code=code,
            lot=lot["code"],
            kind=kind,
            test=args.test,
        )
    return {"treatment": treatment_view(get_treatment(store, code))}


def complete_treatment(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    row = get_treatment(store, args.code)
    if row["status"] != "planned":
        raise TransitionError(
            f"treatment {row['code']} is {row['status']}, not planned"
        )
    lot = get_lot(store, str(row["lot_code"]))
    _require_open_lot(lot, "tartrate-treated")
    done_on = on_date(args)
    if done_on < parse_date(str(row["planned_on"])):
        raise ValidationError("completion must not predate planning")
    actual = _money(args.actual_cost, "actual-cost")
    if actual is None:
        actual = row["budget_cents"]
    with store.write(args.actor):
        store.conn.execute(
            "UPDATE tartrate_treatments SET status = 'done',"
            " done_on = ?, actual_cost_cents = ? WHERE id = ?",
            (done_on.isoformat(), actual, int(row["id"])),
        )
        _audit(
            store,
            args.actor,
            "treat.done",
            "tartrate_treatments",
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
            "UPDATE tartrate_treatments SET status = 'cancelled',"
            " cancel_reason = ? WHERE id = ?",
            (reason, int(row["id"])),
        )
        _audit(
            store,
            args.actor,
            "treat.cancel",
            "tartrate_treatments",
            int(row["id"]),
            code=row["code"],
            lot=row["lot_code"],
            reason=reason,
        )
    return {"treatment": treatment_view(get_treatment(store, args.code))}


def list_treatments(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    sql = (
        "SELECT tr.*, l.code AS lot_code,"
        " l.volume_ml AS lot_volume_ml, t.code AS test_code"
        " FROM tartrate_treatments tr"
        " JOIN wine_lots l ON l.id = tr.lot_id"
        " LEFT JOIN tartrate_tests t ON t.id = tr.test_id WHERE 1 = 1"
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


def _lot_spend(store: Store, lot_id: int) -> tuple[int, int, int]:
    """(spend_cents, treated_ml, planned_budget_cents) for one lot."""
    row = store.one(
        "SELECT COALESCE(SUM(actual_cost_cents), 0) AS spend,"
        " COALESCE(SUM(COALESCE(volume_ml,"
        "   (SELECT volume_ml FROM wine_lots WHERE id = ?))), 0)"
        "   AS treated_ml"
        " FROM tartrate_treatments WHERE lot_id = ? AND status = 'done'",
        (lot_id, lot_id),
    )
    planned = store.scalar(
        "SELECT COALESCE(SUM(budget_cents), 0) FROM tartrate_treatments"
        " WHERE lot_id = ? AND status = 'planned'",
        (lot_id,),
    )
    # An aggregate query always returns one row.
    spend = int(row["spend"]) if row is not None else 0
    treated = int(row["treated_ml"]) if row is not None else 0
    return spend, treated, int(planned or 0)


def show_lot(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    lot = get_lot(store, args.lot)
    state = stability_state(store, int(lot["id"]))
    treatments = [
        treatment_view(row)
        for row in store.all(
            "SELECT tr.*, l.code AS lot_code,"
            " l.volume_ml AS lot_volume_ml, t.code AS test_code"
            " FROM tartrate_treatments tr"
            " JOIN wine_lots l ON l.id = tr.lot_id"
            " LEFT JOIN tartrate_tests t ON t.id = tr.test_id"
            " WHERE tr.lot_id = ? ORDER BY tr.planned_on DESC, tr.id DESC",
            (int(lot["id"]),),
        )
    ]
    spend, treated_ml, planned_budget = _lot_spend(store, int(lot["id"]))
    counts = store.one(
        "SELECT COUNT(*) AS tests,"
        " SUM(CASE WHEN status = 'recorded' THEN 1 ELSE 0 END)"
        "   AS recorded"
        " FROM tartrate_tests WHERE lot_id = ?",
        (int(lot["id"]),),
    )
    test_counts = {
        "tests": int(counts["tests"]) if counts is not None else 0,
        "recorded": int(counts["recorded"] or 0) if counts is not None else 0,
    }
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
        "stability": state["stability"],
        "latest_test": state["latest_test"],
        "latest_treatment": state["latest_treatment"],
        "tests_recorded": test_counts["recorded"],
        "tests_total": test_counts["tests"],
        "treatments": treatments,
        "treatments_planned": sum(
            1 for item in treatments if item["status"] == "planned"
        ),
        "treatments_done": sum(1 for item in treatments if item["status"] == "done"),
        "spend": format_money(spend),
        "planned_budget": format_money(planned_budget),
        "treated_volume_l": litres(treated_ml) if treated_ml else None,
        "cost_per_litre_treated": (
            format_money(spend * 1000 // treated_ml) if treated_ml else None
        ),
    }


def _lot_summary(store: Store, lot: sqlite3.Row) -> dict[str, Any]:
    state = stability_state(store, int(lot["id"]))
    latest = state["latest_test"]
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
            "SELECT tr.*, l.code AS lot_code,"
            " l.volume_ml AS lot_volume_ml, t.code AS test_code"
            " FROM tartrate_treatments tr"
            " JOIN wine_lots l ON l.id = tr.lot_id"
            " LEFT JOIN tartrate_tests t ON t.id = tr.test_id"
            " WHERE tr.status = 'planned' AND tr.due_on IS NOT NULL"
            " AND tr.due_on < ? ORDER BY tr.due_on, tr.id",
            (as_of.isoformat(),),
        )
    ]
    spend = store.scalar(
        "SELECT COALESCE(SUM(actual_cost_cents), 0)"
        " FROM tartrate_treatments WHERE status = 'done'"
    )
    planned_budget = store.scalar(
        "SELECT COALESCE(SUM(budget_cents), 0)"
        " FROM tartrate_treatments WHERE status = 'planned'"
    )
    tests_recorded = store.scalar(
        "SELECT COUNT(*) FROM tartrate_tests WHERE status = 'recorded'"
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
        "overdue_treatments": overdue,
        "tests_recorded": int(tests_recorded or 0),
        "spend": format_money(int(spend or 0)),
        "planned_budget": format_money(int(planned_budget or 0)),
    }


def register(sub: argparse._SubParsersAction[Any]) -> None:
    top = sub.add_parser(
        "tartrate", help="tartrate stability tests and treatments"
    ).add_subparsers(dest="tartrate_command", required=True)
    test = top.add_parser("test", help="stability tests").add_subparsers(
        dest="test_command", required=True
    )
    p = test.add_parser("add", help="record a stability test")
    p.add_argument("code")
    p.add_argument("--lot", required=True)
    p.add_argument("--method", required=True, choices=METHODS)
    p.add_argument("--before-us", type=int, help="conductivity before, uS/cm")
    p.add_argument("--after-us", type=int, help="conductivity after, uS/cm")
    p.add_argument("--temp-c", help="sample temperature, C")
    p.add_argument("--duration-hours", type=int)
    p.add_argument(
        "--crystals",
        action=argparse.BooleanOptionalAction,
        default=None,
        help="crystals observed (--no-crystals for none)",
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
    treat = top.add_parser("treat", help="stabilisation treatments").add_subparsers(
        dest="treat_command", required=True
    )
    p = treat.add_parser("plan", help="plan a stabilisation treatment")
    p.add_argument("code")
    p.add_argument("--lot", required=True)
    p.add_argument("--kind", required=True, choices=TREATMENT_KINDS)
    p.add_argument("--test", help="test that prompted the treatment")
    p.add_argument("--temp-c", help="holding temperature, C")
    p.add_argument("--dose-g-l", help="additive dose, g/L")
    p.add_argument("--volume-l", help="volume to treat, L")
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
    p = top.add_parser("lot", help="one lot's stability state and spend")
    p.add_argument("--lot", required=True)
    p.set_defaults(handler=show_lot)
    p = top.add_parser("report", help="stability across ageing/ready lots")
    p.add_argument("--as-of")
    p.set_defaults(handler=report)
