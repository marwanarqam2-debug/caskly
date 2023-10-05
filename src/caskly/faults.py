"""Wine fault diagnosis and remediation.

A fault case has to earn its status and then earn its way out:
the catalogue names each fault, category, typical markers and the
primary marker that decides it, with suspect/confirm/resolve
thresholds (readings x1000 in the marker unit: volatile acidity
g/L, SO2/dissolved O2 mg/L, H2S score 0-5). A case opens against
a lot reference as ``suspected``; confirmation needs one lab
reading past the confirm threshold or two independent observers
at suspect level or worse. Remediation is an ordered plan against
a confirmed case: dosed treatments compute grams from mg/L x
volume, legal caps refuse outright (copper at most 0.50 mg/L,
one SO2 addition at most 50 mg/L), required steps cannot be
skipped, and downgrade/destroy close the case as such, never as
resolved. A re-test resolves only inside the resolve threshold;
still over, severity escalates and the next treatment may run.
Unresolved confirmed faults block bottling clearance (exit 1);
suspected cases warn but do not block.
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
    format_money,
    format_scaled,
    now_iso,
    optional_text,
    parse_money,
    parse_scaled,
    percent,
    require_choice,
    require_code,
    require_int,
    require_text,
)

CATEGORIES = ("microbial", "oxidative", "reductive", "chemical", "physical")
MARKERS = (
    "volatile_acidity",
    "free_so2",
    "total_so2",
    "dissolved_o2",
    "h2s_score",
    "ethyl_acetate",
    "brett_4ep",
    "acetaldehyde",
    "copper_residual",
    "turbidity",
)
# Every marker is mg/L except these.
MARKER_UNITS = {
    "volatile_acidity": "g/L",
    "h2s_score": "score",
    "brett_4ep": "ug/L",
    "turbidity": "NTU",
}
DIRECTIONS = ("above", "below")
SEVERITIES = ("low", "moderate", "high", "severe")
CASE_STATUSES = ("suspected", "confirmed", "resolved", "downgraded", "destroyed")
OPEN_STATUSES = ("suspected", "confirmed")
OBSERVATION_KINDS = ("lab", "sensory")
TREATMENTS = (
    "copper_fining",
    "so2_addition",
    "racking_aeration",
    "filtration",
    "sterile_filtration",
    "bentonite_fining",
    "carbon_treatment",
    "blending_away",
    "downgrade",
    "destroy",
)
DOSE_CAPS_X100 = {"copper_fining": 50, "so2_addition": 5000}
DOSED_TREATMENTS = tuple(DOSE_CAPS_X100) + (
    "bentonite_fining",
    "carbon_treatment",
)
TERMINAL_TREATMENTS = ("downgrade", "destroy")
# Caps on a single dose, mg/L x100. Copper is elemental copper;
# residual copper in finished wine is capped near 1 mg/L, so
# additions are held to half of that.

# Default catalogue, pipe-packed for legibility at a glance:
# code|name|category|markers|marker|direction|suspect|confirm|
# resolve (thresholds x1000)|default severity
_DEFAULT_ROWS = (
    "VA|Volatile acidity (acetic spoilage)|microbial|vinegar aroma"
    "|volatile_acidity|above|600|1200|600|high",
    "BRETT|Brettanomyces spoilage|microbial|barnyard, band-aid"
    "|brett_4ep|above|400000|800000|400000|high",
    "ETHYL-ACETATE|Ethyl acetate excess|microbial|nail-polish aroma"
    "|ethyl_acetate|above|90000|150000|90000|moderate",
    "OXIDATION|Oxidation|oxidative|browning, flat fruit, acetaldehyde"
    "|dissolved_o2|above|1000|2500|1000|moderate",
    "LOW-SO2|Free SO2 depletion|oxidative|unprotected wine"
    "|free_so2|below|20000|10000|25000|moderate",
    "H2S|Hydrogen sulfide (reduction)|reductive|rotten egg"
    "|h2s_score|above|2000|4000|1000|moderate",
    "MERCAPTAN|Mercaptan reduction|reductive|onion, burnt rubber"
    "|h2s_score|above|2000|3000|1000|high",
    "COPPER-HAZE|Copper casse|chemical|reddish haze, metallic"
    "|copper_residual|above|500|1000|500|high",
    "ACETALDEHYDE|Acetaldehyde excess|chemical|bruised apple"
    "|acetaldehyde|above|100000|200000|100000|moderate",
    "PROTEIN-HAZE|Protein instability|physical|heat-unstable haze"
    "|turbidity|above|5000|20000|2000|low",
    "TARTRATE|Tartrate instability|physical|wine diamonds"
    "|turbidity|above|5000|20000|2000|low",
)

_audit = entity_auditor("faults")
_CASE_SELECT = (
    "SELECT c.*, t.code AS fault_code, t.name AS fault_name,"
    " t.category AS category, t.marker AS marker,"
    " t.marker_unit AS marker_unit, t.direction AS direction,"
    " t.suspect_threshold_x1000 AS suspect_x1000,"
    " t.confirm_threshold_x1000 AS confirm_x1000,"
    " t.resolve_threshold_x1000 AS resolve_x1000"
    " FROM fault_cases c JOIN fault_types t ON t.id = c.fault_type_id"
)


def _log(
    store: Store,
    args: argparse.Namespace,
    action: str,
    row: sqlite3.Row,
    **details: Any,
) -> None:
    entity = "fault_plans" if action.startswith(("plan_", "step_")) else "fault_cases"
    _audit(store, args.actor, action, entity, int(row["id"]), **details)


def _unit(marker: str) -> str:
    return MARKER_UNITS.get(marker, "mg/L")


def _reading(value: int) -> str:
    return format_scaled(value, 1000)


def _get(store: Store, sql: str, ref: str, label: str) -> sqlite3.Row:
    row = store.one(sql, (ref, int(ref) if ref.isdigit() else -1))
    if row is None:
        raise NotFoundError(f"no {label} {ref!r}")
    return row


def get_fault_type(store: Store, ref: str) -> sqlite3.Row:
    return _get(
        store,
        "SELECT * FROM fault_types WHERE code = ? COLLATE NOCASE OR id = ?",
        ref,
        "fault type",
    )


def get_case(store: Store, ref: str) -> sqlite3.Row:
    return _get(
        store,
        _CASE_SELECT + " WHERE c.code = ? COLLATE NOCASE OR c.id = ?",
        ref,
        "fault case",
    )


def get_plan(store: Store, ref: str) -> sqlite3.Row:
    return _get(
        store,
        "SELECT p.*, c.code AS case_code, c.lot_ref AS lot_ref"
        " FROM fault_plans p JOIN fault_cases c ON c.id = p.case_id"
        " WHERE p.code = ? COLLATE NOCASE OR p.id = ?",
        ref,
        "remediation plan",
    )


def _insert(store: Store, sql: str, params: tuple[Any, ...], conflict: str) -> int:
    try:
        cursor = store.conn.execute(sql, params)
    except sqlite3.IntegrityError as exc:
        raise conflict_or_validation(exc, conflict) from exc
    return int(cursor.lastrowid or 0)


def _level(fault: sqlite3.Row, reading: int) -> str:
    """clear/suspect/confirm for a primary-marker reading (x1000)."""
    suspect = int(fault["suspect_threshold_x1000"])
    confirm = int(fault["confirm_threshold_x1000"])
    if fault["direction"] == "above":
        if reading >= confirm:
            return "confirm"
        return "suspect" if reading >= suspect else "clear"
    if reading <= confirm:
        return "confirm"
    return "suspect" if reading <= suspect else "clear"


def _is_resolved(case: sqlite3.Row, reading: int) -> bool:
    resolve = int(case["resolve_x1000"])
    return reading <= resolve if case["direction"] == "above" else reading >= resolve


def _severity_for(case: sqlite3.Row, reading: int) -> str:
    suspect, confirm = int(case["suspect_x1000"]), int(case["confirm_x1000"])
    if case["direction"] == "above":
        if reading >= confirm * 2:
            return "severe"
        if reading >= confirm:
            return "high"
        return "moderate" if reading >= suspect else "low"
    if confirm and reading * 2 <= confirm:
        return "severe"
    if reading <= confirm:
        return "high"
    return "moderate" if reading <= suspect else "low"


def _worse(first: str, second: str) -> str:
    return first if SEVERITIES.index(first) >= SEVERITIES.index(second) else second


def _dose_grams_x1000(dose_x100: int, volume_ml: int) -> int:
    """Grams x1000 (milligrams) for a mg/L dose over a volume.

    mg/L x litres = mg, so milligrams = dose_x100 x volume_ml /
    100000: 30 mg/L SO2 over 1000 L is 30 g, i.e. 30000 here.
    """
    return dose_x100 * volume_ml // 100_000


def _check_dose(treatment: str, dose_x100: int) -> None:
    if treatment in DOSED_TREATMENTS and dose_x100 <= 0:
        raise ValidationError(f"{treatment} needs a --dose-mg-l")
    cap = DOSE_CAPS_X100.get(treatment)
    if cap is not None and dose_x100 > cap:
        raise TransitionError(
            f"{treatment} dose {format_scaled(dose_x100, 100)} mg/L exceeds"
            f" the {format_scaled(cap, 100)} mg/L legal cap; refused"
        )


def _dose_and_volume(
    args: argparse.Namespace, default_dose_x100: int, case: sqlite3.Row
) -> tuple[int, int]:
    """Dose (mg/L x100) and volume (ml), checked against the case."""
    dose_x100 = (
        parse_scaled(args.dose_mg_l, "dose-mg-l", 100, minimum=0)
        if args.dose_mg_l
        else default_dose_x100
    )
    volume_ml = (
        parse_litres(args.volume_l, "volume-l")
        if args.volume_l
        else int(case["volume_ml"])
    )
    if volume_ml <= 0:
        raise ValidationError("volume-l must be positive")
    if volume_ml > int(case["volume_ml"]):
        raise InsufficientError(
            f"case {case['code']} covers {litres(int(case['volume_ml']))} L;"
            f" cannot work on {litres(volume_ml)} L"
        )
    return dose_x100, volume_ml


def _scalars(row: sqlite3.Row, keys: tuple[str, ...]) -> dict[str, Any]:
    return {key: row[key] for key in keys}


def fault_type_view(row: sqlite3.Row) -> dict[str, Any]:
    view = _scalars(
        row,
        (
            "code",
            "name",
            "category",
            "markers",
            "marker",
            "marker_unit",
            "direction",
            "default_severity",
        ),
    )
    view.update(
        id=int(row["id"]),
        suspect_threshold=_reading(int(row["suspect_threshold_x1000"])),
        confirm_threshold=_reading(int(row["confirm_threshold_x1000"])),
        resolve_threshold=_reading(int(row["resolve_threshold_x1000"])),
        severity_scale=list(SEVERITIES),
    )
    return view


def case_view(store: Store, case: sqlite3.Row) -> dict[str, Any]:
    observations = store.all(
        "SELECT * FROM fault_observations WHERE case_id = ?"
        " ORDER BY observed_on, id",
        (case["id"],),
    )
    treatments = store.all(
        "SELECT * FROM fault_treatments WHERE case_id = ?" " ORDER BY performed_on, id",
        (case["id"],),
    )
    view = _scalars(
        case,
        (
            "code",
            "category",
            "lot_ref",
            "variety",
            "status",
            "severity",
            "marker",
            "marker_unit",
            "direction",
            "opened_on",
            "confirmed_on",
            "closed_on",
            "resolution",
            "notes",
        ),
    )
    view.update(
        id=int(case["id"]),
        fault=case["fault_code"],
        vintage=int(case["vintage"]),
        volume_l=litres(int(case["volume_ml"])),
        suspect_threshold=_reading(int(case["suspect_x1000"])),
        confirm_threshold=_reading(int(case["confirm_x1000"])),
        resolve_threshold=_reading(int(case["resolve_x1000"])),
        observations=[
            _scalars(o, ("kind", "marker", "level", "observer", "observed_on"))
            | {"id": int(o["id"]), "reading": _reading(int(o["reading_x1000"]))}
            for o in observations
        ],
        treatments=[
            _scalars(t, ("treatment", "performed_on", "operator"))
            | {
                "id": int(t["id"]),
                "volume_l": litres(int(t["volume_ml"])),
                "dose_mg_per_l": format_scaled(int(t["dose_mg_per_l_x100"]), 100),
                "dose_g": format_scaled(int(t["dose_grams_x1000"]), 1000),
                "cost": format_money(int(t["cost_cents"])),
            }
            for t in treatments
        ],
        treatment_cost=format_money(sum(int(t["cost_cents"]) for t in treatments)),
    )
    return view


def plan_view(store: Store, plan: sqlite3.Row) -> dict[str, Any]:
    steps = store.all(
        "SELECT * FROM fault_plan_steps WHERE plan_id = ? ORDER BY step_no",
        (plan["id"],),
    )
    view = _scalars(plan, ("code", "lot_ref", "status", "created_on", "notes"))
    view.update(
        id=int(plan["id"]),
        case=plan["case_code"],
        steps=[
            _scalars(s, ("treatment", "status"))
            | {
                "step_no": int(s["step_no"]),
                "required": bool(s["required"]),
                "dose_mg_per_l": format_scaled(int(s["dose_mg_per_l_x100"]), 100),
                "planned_volume_l": litres(int(s["planned_volume_ml"])),
                "planned_dose_g": format_scaled(
                    int(s["planned_dose_grams_x1000"]), 1000
                ),
            }
            for s in steps
        ],
    )
    return view


_TYPE_INSERT = (
    "INSERT INTO fault_types (code, name, category, markers, marker,"
    " marker_unit, direction, suspect_threshold_x1000,"
    " confirm_threshold_x1000, resolve_threshold_x1000,"
    " default_severity, notes, actor, created_at)"
    " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)"
)


def catalogue_seed(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    added: list[str] = []
    with store.write(args.actor):
        for packed in _DEFAULT_ROWS:
            f = packed.split("|")
            if store.one(
                "SELECT id FROM fault_types WHERE code = ? COLLATE NOCASE", (f[0],)
            ):
                continue
            params: tuple[Any, ...] = tuple(f[:5]) + (_unit(f[4]), f[5])
            params += tuple(int(x) for x in f[6:9]) + (f[9], "", args.actor, now_iso())
            _insert(store, _TYPE_INSERT, params, f"fault type {f[0]!r} exists")
            added.append(f[0])
        _audit(
            store, args.actor, "catalogue_seed", "fault_types", 0, added=",".join(added)
        )
    return {"added": added, "count": len(added)}


def catalogue_list(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    rows = store.all("SELECT * FROM fault_types ORDER BY category, code")
    if args.category:
        category = require_choice(args.category, "category", CATEGORIES)
        rows = [r for r in rows if r["category"] == category]
    return {"fault_types": [fault_type_view(r) for r in rows], "count": len(rows)}


def case_open(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    code = require_code(args.code)
    lot_ref = require_text(args.lot_ref, "lot-ref", max_len=64)
    vintage = require_int(args.vintage, "vintage", minimum=1900, maximum=2100)
    volume_ml = parse_litres(args.volume_l, "volume-l")
    if volume_ml <= 0:
        raise ValidationError("volume-l must be positive")
    on = on_date(args)
    with store.write(args.actor):
        fault = get_fault_type(store, args.fault)
        duplicate = store.one(
            "SELECT code FROM fault_cases WHERE fault_type_id = ?"
            " AND lot_ref = ? COLLATE NOCASE AND vintage = ?"
            " AND status IN ('suspected', 'confirmed')",
            (fault["id"], lot_ref, vintage),
        )
        if duplicate is not None:
            raise TransitionError(
                f"lot {lot_ref} already has open {fault['code']} case"
                f" {duplicate['code']}; observe against that one"
            )
        params: tuple[Any, ...] = (code, fault["id"], lot_ref, vintage)
        params += (require_text(args.variety, "variety"), volume_ml)
        params += (fault["default_severity"], on.isoformat())
        params += (optional_text(args.notes), args.actor, now_iso())
        _insert(
            store,
            "INSERT INTO fault_cases (code, fault_type_id, lot_ref, vintage,"
            " variety, volume_ml, status, severity, opened_on, notes,"
            " actor, created_at) VALUES (?, ?, ?, ?, ?, ?, 'suspected',"
            " ?, ?, ?, ?, ?)",
            params,
            f"fault case {code!r} already exists",
        )
        _log(
            store,
            args,
            "case_open",
            get_case(store, code),
            code=code,
            fault=fault["code"],
            lot_ref=lot_ref,
        )
    return {"case": case_view(store, get_case(store, code))}


def case_list(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    rows = store.all(_CASE_SELECT + " ORDER BY c.opened_on, c.code")
    if args.status:
        status = require_choice(args.status, "status", CASE_STATUSES)
        rows = [r for r in rows if r["status"] == status]
    if args.lot_ref:
        rows = [r for r in rows if r["lot_ref"].lower() == args.lot_ref.lower()]
    return {"cases": [case_view(store, r) for r in rows], "count": len(rows)}


def observe(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    kind = require_choice(args.kind, "kind", OBSERVATION_KINDS)
    reading = parse_scaled(args.reading, "reading", 1000, minimum=0)
    observer = require_text(args.observer, "observer")
    on = on_date(args)
    with store.write(args.actor):
        case = get_case(store, args.case)
        if case["status"] not in OPEN_STATUSES:
            raise TransitionError(
                f"case {case['code']} is {case['status']}; no more observations"
            )
        if on.isoformat() < case["opened_on"]:
            raise ValidationError(
                f"observation {on.isoformat()} predates case opened"
                f" {case['opened_on']}"
            )
        marker = require_choice(args.marker or str(case["marker"]), "marker", MARKERS)
        # A non-primary marker supports the picture but never
        # confirms: thresholds belong to the primary marker.
        level = (
            _level(get_fault_type(store, str(case["fault_code"])), reading)
            if marker == case["marker"]
            else "supporting"
        )
        params: tuple[Any, ...] = (case["id"], kind, marker, reading, level, observer)
        params += (on.isoformat(), optional_text(args.notes), args.actor)
        params += (now_iso(),)
        _insert(
            store,
            "INSERT INTO fault_observations (case_id, kind, marker,"
            " reading_x1000, level, observer, observed_on, notes, actor,"
            " created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            params,
            "observation already exists",
        )
        severity = str(case["severity"])
        if level in ("suspect", "confirm"):
            severity = _worse(severity, _severity_for(case, reading))
        status, confirmed_on, basis = str(case["status"]), case["confirmed_on"], ""
        if status == "suspected":
            if kind == "lab" and level == "confirm":
                status, basis = "confirmed", "lab reading past confirm threshold"
            else:
                rows = store.all(
                    "SELECT observer FROM fault_observations WHERE case_id = ?"
                    " AND level IN ('suspect', 'confirm')",
                    (case["id"],),
                )
                if len({str(r["observer"]).lower() for r in rows}) >= 2:
                    status, basis = "confirmed", "two independent observations"
            if status == "confirmed":
                confirmed_on = on.isoformat()
        store.conn.execute(
            "UPDATE fault_cases SET status = ?, severity = ?, confirmed_on = ?"
            " WHERE id = ?",
            (status, severity, confirmed_on, case["id"]),
        )
        _log(
            store,
            args,
            "observe",
            case,
            kind=kind,
            level=level,
            reading=_reading(reading),
            status=status,
            basis=basis,
        )
    return {
        "observation": {
            "case": case["code"],
            "kind": kind,
            "marker": marker,
            "reading": _reading(reading),
            "level": level,
            "observer": observer,
            "confirmation_basis": basis,
        },
        "case": case_view(store, get_case(store, args.case)),
    }


def plan_add(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    code, on = require_code(args.code), on_date(args)
    with store.write(args.actor):
        case = get_case(store, args.case)
        if case["status"] != "confirmed":
            raise TransitionError(
                f"case {case['code']} is {case['status']}; plans are for"
                " confirmed faults only"
            )
        active = store.one(
            "SELECT code FROM fault_plans WHERE case_id = ? AND status = 'active'",
            (case["id"],),
        )
        if active is not None:
            raise TransitionError(
                f"case {case['code']} already has active plan {active['code']}"
            )
        params: tuple[Any, ...] = (
            code,
            case["id"],
            on.isoformat(),
            optional_text(args.notes),
        )
        params += (args.actor, now_iso())
        _insert(
            store,
            "INSERT INTO fault_plans (code, case_id, status, created_on,"
            " notes, actor, created_at) VALUES (?, ?, 'active', ?, ?, ?, ?)",
            params,
            f"remediation plan {code!r} already exists",
        )
        _log(
            store, args, "plan_add", get_plan(store, code), code=code, case=case["code"]
        )
    return {"plan": plan_view(store, get_plan(store, code))}


def plan_abandon(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    reason = require_text(args.reason, "reason")
    with store.write(args.actor):
        plan = get_plan(store, args.plan)
        if plan["status"] != "active":
            raise TransitionError(f"plan {plan['code']} is {plan['status']}")
        store.conn.execute(
            "UPDATE fault_plans SET status = 'abandoned' WHERE id = ?", (plan["id"],)
        )
        _log(store, args, "plan_abandon", plan, reason=reason)
    return {"plan": plan_view(store, get_plan(store, args.plan))}


def _active_plan_case(store: Store, plan_ref: str) -> tuple[sqlite3.Row, sqlite3.Row]:
    plan = get_plan(store, plan_ref)
    if plan["status"] != "active":
        raise TransitionError(f"plan {plan['code']} is {plan['status']}")
    return plan, get_case(store, str(plan["case_code"]))


def step_add(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    treatment = require_choice(args.treatment, "treatment", TREATMENTS)
    with store.write(args.actor):
        plan, case = _active_plan_case(store, args.plan)
        dose_x100, volume_ml = _dose_and_volume(args, 0, case)
        _check_dose(treatment, dose_x100)
        step_no = int(
            store.scalar(
                "SELECT COALESCE(MAX(step_no), 0) + 1 FROM fault_plan_steps"
                " WHERE plan_id = ?",
                (plan["id"],),
            )
            or 1
        )
        dose_grams = _dose_grams_x1000(dose_x100, volume_ml)
        params: tuple[Any, ...] = (
            plan["id"],
            step_no,
            treatment,
            0 if args.optional else 1,
        )
        params += (dose_x100, volume_ml, dose_grams, optional_text(args.notes))
        params += (args.actor, now_iso())
        _insert(
            store,
            "INSERT INTO fault_plan_steps (plan_id, step_no, treatment,"
            " required, dose_mg_per_l_x100, planned_volume_ml,"
            " planned_dose_grams_x1000, status, notes, actor, created_at)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, 'pending', ?, ?, ?)",
            params,
            "plan step already exists",
        )
        _log(
            store,
            args,
            "step_add",
            plan,
            step_no=step_no,
            treatment=treatment,
            dose_g=format_scaled(dose_grams, 1000),
        )
    return {
        "step": {
            "plan": plan["code"],
            "step_no": step_no,
            "treatment": treatment,
            "required": not args.optional,
            "dose_mg_per_l": format_scaled(dose_x100, 100),
            "planned_volume_l": litres(volume_ml),
            "planned_dose_g": format_scaled(dose_grams, 1000),
        },
        "plan": plan_view(store, get_plan(store, args.plan)),
    }


def treat(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    step_no = require_int(args.step_no, "step-no", minimum=1)
    operator = require_text(args.operator, "operator")
    cost_cents = parse_money(args.cost, "cost") if args.cost else 0
    if cost_cents < 0:
        raise ValidationError("cost cannot be negative")
    on = on_date(args)
    with store.write(args.actor):
        plan, case = _active_plan_case(store, args.plan)
        if case["status"] != "confirmed":
            raise TransitionError(
                f"case {case['code']} is {case['status']}; treatments need"
                " a confirmed fault"
            )
        step = store.one(
            "SELECT * FROM fault_plan_steps WHERE plan_id = ? AND step_no = ?",
            (plan["id"], step_no),
        )
        if step is None:
            raise NotFoundError(f"plan {plan['code']} has no step {step_no}")
        if step["status"] != "pending":
            raise TransitionError(f"step {step_no} is already {step['status']}")
        earlier = store.all(
            "SELECT * FROM fault_plan_steps WHERE plan_id = ? AND step_no < ?"
            " AND status = 'pending' ORDER BY step_no",
            (plan["id"], step_no),
        )
        blocking = [s for s in earlier if s["required"]]
        if blocking:
            first = blocking[0]
            raise TransitionError(
                f"step {step_no} cannot run before required step"
                f" {first['step_no']} ({first['treatment']}); required"
                " steps are not skipped"
            )
        for skipped in earlier:  # optional steps passed over
            store.conn.execute(
                "UPDATE fault_plan_steps SET status = 'skipped' WHERE id = ?",
                (skipped["id"],),
            )
        treatment = str(step["treatment"])
        dose_x100, volume_ml = _dose_and_volume(
            args, int(step["dose_mg_per_l_x100"]), case
        )
        if not args.volume_l:
            volume_ml = int(step["planned_volume_ml"])
        _check_dose(treatment, dose_x100)
        dose_grams = _dose_grams_x1000(dose_x100, volume_ml)
        params: tuple[Any, ...] = (
            case["id"],
            step["id"],
            treatment,
            on.isoformat(),
            operator,
        )
        params += (volume_ml, dose_x100, dose_grams, cost_cents)
        params += (optional_text(args.notes), args.actor, now_iso())
        _insert(
            store,
            "INSERT INTO fault_treatments (case_id, plan_step_id, treatment,"
            " performed_on, operator, volume_ml, dose_mg_per_l_x100,"
            " dose_grams_x1000, cost_cents, notes, actor, created_at)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            params,
            "treatment already recorded for this step",
        )
        store.conn.execute(
            "UPDATE fault_plan_steps SET status = 'done' WHERE id = ?", (step["id"],)
        )
        pending = int(
            store.scalar(
                "SELECT COUNT(*) FROM fault_plan_steps WHERE plan_id = ?"
                " AND status = 'pending'",
                (plan["id"],),
            )
            or 0
        )
        if treatment in TERMINAL_TREATMENTS:
            store.conn.execute(
                "UPDATE fault_cases SET status = ?, closed_on = ?,"
                " resolution = ? WHERE id = ?",
                (
                    "downgraded" if treatment == "downgrade" else "destroyed",
                    on.isoformat(),
                    f"{treatment} under plan {plan['code']} step {step_no}",
                    case["id"],
                ),
            )
        if treatment in TERMINAL_TREATMENTS or pending == 0:
            store.conn.execute(
                "UPDATE fault_plans SET status = 'completed' WHERE id = ?",
                (plan["id"],),
            )
        _log(
            store,
            args,
            "treat",
            case,
            plan=plan["code"],
            step_no=step_no,
            treatment=treatment,
            dose_g=format_scaled(dose_grams, 1000),
            cost=format_money(cost_cents),
        )
    return {
        "treatment": {
            "case": case["code"],
            "plan": plan["code"],
            "step_no": step_no,
            "treatment": treatment,
            "volume_l": litres(volume_ml),
            "dose_mg_per_l": format_scaled(dose_x100, 100),
            "dose_g": format_scaled(dose_grams, 1000),
            "cost": format_money(cost_cents),
        },
        "plan": plan_view(store, get_plan(store, args.plan)),
        "case": case_view(store, get_case(store, str(case["code"]))),
    }


def retest(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    reading = parse_scaled(args.reading, "reading", 1000, minimum=0)
    on = on_date(args)
    with store.write(args.actor):
        case = get_case(store, args.case)
        if case["status"] != "confirmed":
            raise TransitionError(
                f"case {case['code']} is {case['status']}; re-tests follow"
                " treatment of a confirmed fault"
            )
        latest = store.one(
            "SELECT * FROM fault_treatments WHERE case_id = ?"
            " ORDER BY performed_on DESC, id DESC LIMIT 1",
            (case["id"],),
        )
        if latest is None:
            raise TransitionError(
                f"case {case['code']} has had no treatment yet; treat, then re-test"
            )
        if on.isoformat() < latest["performed_on"]:
            raise ValidationError(
                f"re-test {on.isoformat()} predates latest treatment"
                f" {latest['performed_on']}"
            )
        severity = str(case["severity"])
        if _is_resolved(case, reading):
            result = "resolved"
            store.conn.execute(
                "UPDATE fault_cases SET status = 'resolved', closed_on = ?,"
                " resolution = ? WHERE id = ?",
                (
                    on.isoformat(),
                    f"{case['marker']} back to {_reading(reading)}"
                    f" {case['marker_unit']} (resolve threshold"
                    f" {_reading(int(case['resolve_x1000']))})",
                    case["id"],
                ),
            )
            store.conn.execute(
                "UPDATE fault_plans SET status = 'completed'"
                " WHERE case_id = ? AND status = 'active'",
                (case["id"],),
            )
        else:
            result = "still_over"
            severity = SEVERITIES[min(SEVERITIES.index(severity) + 1, 3)]
            store.conn.execute(
                "UPDATE fault_cases SET severity = ? WHERE id = ?",
                (severity, case["id"]),
            )
        params: tuple[Any, ...] = (
            case["id"],
            latest["id"],
            case["marker"],
            reading,
            result,
        )
        params += (severity, on.isoformat(), optional_text(args.notes))
        params += (args.actor, now_iso())
        _insert(
            store,
            "INSERT INTO fault_retests (case_id, treatment_id, marker,"
            " reading_x1000, result, severity_after, tested_on, notes,"
            " actor, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            params,
            "re-test already exists",
        )
        _log(
            store,
            args,
            "retest",
            case,
            reading=_reading(reading),
            result=result,
            severity=severity,
        )
    return {
        "retest": {
            "case": case["code"],
            "marker": case["marker"],
            "reading": _reading(reading),
            "resolve_threshold": _reading(int(case["resolve_x1000"])),
            "result": result,
            "severity_after": severity,
        },
        "case": case_view(store, get_case(store, args.case)),
    }


def clearance(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    lot_ref = require_text(args.lot_ref, "lot-ref", max_len=64)
    rows = store.all(
        "SELECT c.*, t.code AS fault_code FROM fault_cases c"
        " JOIN fault_types t ON t.id = c.fault_type_id"
        " WHERE c.lot_ref = ? COLLATE NOCASE"
        " AND c.status IN ('suspected', 'confirmed') ORDER BY c.code",
        (lot_ref,),
    )
    if args.vintage:
        vintage = require_int(args.vintage, "vintage", minimum=1900, maximum=2100)
        rows = [r for r in rows if int(r["vintage"]) == vintage]
    blocking = [r for r in rows if r["status"] == "confirmed"]
    if blocking:
        reasons = "; ".join(
            f"{r['code']}: confirmed {r['fault_code']} ({r['severity']})"
            f" open since {r['opened_on']}"
            for r in blocking
        )
        raise TransitionError(
            f"lot {lot_ref} is not cleared for bottling/release: {reasons}"
        )
    return {
        "lot_ref": lot_ref,
        "vintage": args.vintage,
        "cleared": True,
        "blocking": [],
        "warnings": [
            f"{r['code']}: suspected {r['fault_code']} ({r['severity']})"
            f" since {r['opened_on']}"
            for r in rows
        ],
    }


def _counts(
    rows: list[sqlite3.Row], key: str, values: tuple[str, ...]
) -> dict[str, int]:
    return {v: sum(1 for r in rows if r[key] == v) for v in values}


def report(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    on = on_date(args)
    rows = store.all(
        "SELECT c.*, t.code AS fault_code, t.category AS category"
        " FROM fault_cases c JOIN fault_types t ON t.id = c.fault_type_id"
        " ORDER BY c.opened_on, c.code"
    )
    open_rows = [r for r in rows if r["status"] in OPEN_STATUSES]
    resolved = [r for r in rows if r["status"] == "resolved"]
    closed = [r for r in rows if r["status"] not in OPEN_STATUSES]
    buckets = {"0-7d": 0, "8-30d": 0, "31-90d": 0, "over_90d": 0}
    open_cases: list[dict[str, Any]] = []
    for row in open_rows:
        age_days = max((on - date.fromisoformat(str(row["opened_on"]))).days, 0)
        bucket = (
            "0-7d"
            if age_days <= 7
            else "8-30d"
            if age_days <= 30
            else "31-90d"
            if age_days <= 90
            else "over_90d"
        )
        buckets[bucket] += 1
        open_cases.append(
            {
                "code": row["code"],
                "fault": row["fault_code"],
                "category": row["category"],
                "lot_ref": row["lot_ref"],
                "vintage": int(row["vintage"]),
                "status": row["status"],
                "severity": row["severity"],
                "opened_on": row["opened_on"],
                "age_days": age_days,
                "volume_l": litres(int(row["volume_ml"])),
            }
        )
    cost_rows = store.all(
        "SELECT treatment, COUNT(*) AS n, COALESCE(SUM(cost_cents), 0) AS cents"
        " FROM fault_treatments GROUP BY treatment ORDER BY treatment"
    )
    return {
        "as_of": on.isoformat(),
        "cases": len(rows),
        "by_status": _counts(rows, "status", CASE_STATUSES),
        "open": len(open_rows),
        "open_by_severity": _counts(open_rows, "severity", SEVERITIES),
        "open_by_category": _counts(open_rows, "category", CATEGORIES),
        "open_ageing": buckets,
        "oldest_open_days": max((int(c["age_days"]) for c in open_cases), default=0),
        "resolved": len(resolved),
        "closed": len(closed),
        "resolution_rate_pct": percent(len(resolved), len(closed)),
        "treatment_cost": format_money(sum(int(r["cents"]) for r in cost_rows)),
        "treatment_costs": [
            {
                "treatment": r["treatment"],
                "count": int(r["n"]),
                "cost": format_money(int(r["cents"])),
            }
            for r in cost_rows
        ],
        "lots_blocked": sorted(
            {str(r["lot_ref"]) for r in open_rows if r["status"] == "confirmed"}
        ),
        "open_cases": open_cases,
    }


def register(sub: argparse._SubParsersAction[Any]) -> None:
    faults = sub.add_parser(
        "faults", help="wine fault diagnosis and remediation"
    ).add_subparsers(dest="faults_command", required=True)

    p = faults.add_parser("catalogue-seed", help="seed the default fault catalogue")
    p.set_defaults(handler=catalogue_seed)

    p = faults.add_parser("catalogue-list", help="list fault types")
    p.add_argument("--category", choices=CATEGORIES)
    p.set_defaults(handler=catalogue_list)

    p = faults.add_parser("case-open", help="open a suspected fault case")
    p.add_argument("code")
    p.add_argument("--fault", required=True)
    p.add_argument("--lot-ref", required=True)
    p.add_argument("--vintage", type=int, required=True)
    p.add_argument("--variety", required=True)
    p.add_argument("--volume-l", required=True)
    p.add_argument("--on")
    p.add_argument("--notes")
    p.set_defaults(handler=case_open)

    p = faults.add_parser("case-list", help="list fault cases")
    p.add_argument("--status", choices=CASE_STATUSES)
    p.add_argument("--lot-ref")
    p.set_defaults(handler=case_list)

    p = faults.add_parser("observe", help="record a marker observation")
    p.add_argument("case")
    p.add_argument("--kind", default="lab", choices=OBSERVATION_KINDS)
    p.add_argument("--marker", choices=MARKERS)
    p.add_argument("--reading", required=True)
    p.add_argument("--observer", required=True)
    p.add_argument("--on")
    p.add_argument("--notes")
    p.set_defaults(handler=observe)

    p = faults.add_parser("plan-add", help="remediation plan for a confirmed case")
    p.add_argument("code")
    p.add_argument("--case", required=True)
    p.add_argument("--on")
    p.add_argument("--notes")
    p.set_defaults(handler=plan_add)

    p = faults.add_parser("plan-abandon", help="abandon an active plan")
    p.add_argument("plan")
    p.add_argument("--reason", required=True)
    p.set_defaults(handler=plan_abandon)

    p = faults.add_parser("step-add", help="append an ordered treatment step")
    p.add_argument("plan")
    p.add_argument("--treatment", required=True, choices=TREATMENTS)
    p.add_argument("--dose-mg-l")
    p.add_argument("--volume-l")
    p.add_argument("--optional", action="store_true")
    p.add_argument("--notes")
    p.set_defaults(handler=step_add)

    p = faults.add_parser("treat", help="execute one plan step in order")
    p.add_argument("plan")
    p.add_argument("step_no", type=int)
    p.add_argument("--operator", required=True)
    p.add_argument("--volume-l")
    p.add_argument("--dose-mg-l")
    p.add_argument("--cost")
    p.add_argument("--on")
    p.add_argument("--notes")
    p.set_defaults(handler=treat)

    p = faults.add_parser("retest", help="re-test the marker after treatment")
    p.add_argument("case")
    p.add_argument("--reading", required=True)
    p.add_argument("--on")
    p.add_argument("--notes")
    p.set_defaults(handler=retest)

    p = faults.add_parser(
        "clearance", help="bottling/release gate for a lot (exit 1 if blocked)"
    )
    p.add_argument("--lot-ref", required=True)
    p.add_argument("--vintage", type=int)
    p.set_defaults(handler=clearance)

    p = faults.add_parser("report", help="open faults, ageing, costs, blocked lots")
    p.add_argument("--on")
    p.set_defaults(handler=report)
