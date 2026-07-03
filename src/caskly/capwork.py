"""Cap management: the daily work that decides extraction.

A red ferment grows a cap of skins that floats, dries, heats and
-- left alone -- spoils. Punching it down, pumping juice over it
or racking and returning is how colour and tannin are drawn out
at the pace the winemaker chose, so the plan and the rounds are
recorded rather than remembered:

* A plan binds one fermenting lot to one technique, a rounds-per-
  day cadence, a target number of days on skins and a cap-
  temperature ceiling. Only a must or fermenting lot takes a plan,
  one active plan per lot, and skin-work techniques (punchdown,
  delestage, submerged cap) refuse a white lot -- there is no cap
  to work.
* Each round is a dated slot (first, second, third of the day)
  with cap and juice temperatures and minutes worked. A slot
  cannot be recorded twice, a round cannot precede the plan, and
  the slot cannot pass the day's cadence.
* A cap temperature past the ceiling is flagged on the round and
  counted in the report; a cap three degrees past it is a hot cap,
  the point where extraction and spoilage both accelerate.
* Adherence is arithmetic: rounds expected from the start to
  today (capped at the target days) against rounds recorded.
  Completing a plan early or with adherence under half needs a
  recorded reason, because that is the moment the extraction
  goal quietly changed.
* The cadence can be steered mid-ferment -- more rounds as the
  cap firms, fewer as tannins bite -- with the reason audited.
* The report carries active plans, adherence, hot rounds and
  plans running past their target days still open.
"""

from __future__ import annotations

import argparse
import sqlite3
from datetime import date, timedelta
from typing import Any

from caskly.cellar import get_lot
from caskly.common import (
    deci_temp_field,
    entity_auditor,
    insert_row,
    int_field,
    on_date,
    resolve_ref,
)
from caskly.errors import TransitionError, ValidationError, conflict_or_validation
from caskly.store import Store, row_dict
from caskly.values import (
    format_scaled,
    now_iso,
    optional_text,
    parse_date,
    percent,
    require_choice,
    require_code,
    require_text,
)

STATUSES = ("active", "completed", "abandoned")
TECHNIQUES = ("punchdown", "pumpover", "rack_return", "delestage", "submerged_cap")
# Techniques that work a skin cap; a white lot has none to work.
SKIN_TECHNIQUES = ("punchdown", "delestage", "submerged_cap")
GOALS = ("gentle", "moderate", "firm")
MAX_ROUNDS_PER_DAY = 6
MAX_TARGET_DAYS = 60
# A cap this far past its ceiling (deci-degrees C) is a hot cap.
HOT_CAP_DECI = 30
# Completing under this adherence percent needs a reason.
COMPLETION_FLOOR_PCT = 50

_audit = entity_auditor("capwork")

_PLAN_SELECT = (
    "SELECT p.*, l.code AS lot_code, l.style AS lot_style,"
    " l.status AS lot_status, l.vintage AS lot_vintage"
    " FROM cap_plans p JOIN wine_lots l ON l.id = p.lot_id"
)


def _check(condition: bool, message: str) -> None:
    if not condition:
        raise ValidationError(message)


def get_plan(store: Store, ref: str) -> sqlite3.Row:
    return resolve_ref(store, _PLAN_SELECT, ref, "cap plan", key="p.code")


def _rounds(store: Store, plan_id: int) -> list[sqlite3.Row]:
    return store.all(
        "SELECT * FROM cap_rounds WHERE plan_id = ? ORDER BY performed_on, slot",
        (plan_id,),
    )


def expected_rounds(
    started: date, target_days: int, rounds_per_day: int, as_of: date
) -> int:
    """Rounds the cadence owed from the start to ``as_of``.

    Pure date arithmetic: days elapsed counting the start day,
    capped at the target days on skins, times the daily cadence.
    Before the start, nothing is owed.
    """
    if as_of < started:
        return 0
    days = min((as_of - started).days + 1, target_days)
    return days * rounds_per_day


def temp_verdict(cap_temp_deci: int, ceiling_deci: int) -> str:
    """A round's cap temperature against the plan ceiling."""
    if cap_temp_deci > ceiling_deci + HOT_CAP_DECI:
        return "hot-cap"
    if cap_temp_deci > ceiling_deci:
        return "over-ceiling"
    return "within-ceiling"


def plan_view(
    store: Store, row: sqlite3.Row, as_of: date | None = None
) -> dict[str, Any]:
    today = as_of or date.today()
    rounds = _rounds(store, int(row["id"]))
    data = row_dict(row) or {}
    ceiling = int(data.pop("max_cap_temp_deci"))
    data["max_cap_temp_c"] = format_scaled(ceiling, 10)
    started = parse_date(str(row["started_on"]))
    horizon = today
    if row["completed_on"]:
        horizon = min(today, parse_date(str(row["completed_on"])))
    expected = expected_rounds(
        started, int(row["target_days"]), int(row["rounds_per_day"]), horizon
    )
    data["rounds_done"] = len(rounds)
    data["rounds_expected"] = expected
    data["adherence_pct"] = percent(len(rounds), expected) if expected else 100.0
    data["days_on_skins"] = max((horizon - started).days + 1, 0)
    data["target_end_on"] = (
        started + timedelta(days=int(row["target_days"]) - 1)
    ).isoformat()
    verdicts = [temp_verdict(int(r["cap_temp_deci"]), ceiling) for r in rounds]
    data["over_ceiling_rounds"] = verdicts.count("over-ceiling")
    data["hot_cap_rounds"] = verdicts.count("hot-cap")
    data["minutes_worked"] = sum(int(r["minutes"]) for r in rounds)
    flags: list[str] = []
    if row["status"] == "active":
        if today > parse_date(data["target_end_on"]):
            flags.append("past-target-days")
        if expected and data["adherence_pct"] < COMPLETION_FLOOR_PCT:
            flags.append("adherence-low")
        if data["hot_cap_rounds"]:
            flags.append("hot-cap-seen")
    data["flags"] = flags
    return data


def _save(
    store: Store,
    args: argparse.Namespace,
    row: sqlite3.Row,
    action: str,
    as_of: date | None = None,
    audit: dict[str, Any] | None = None,
    **columns: Any,
) -> dict[str, Any]:
    if not all(name.isidentifier() for name in columns):
        raise ValueError(f"unsafe column names {sorted(columns)!r}")
    assignments = ", ".join(f"{name} = ?" for name in columns)
    with store.write(args.actor):
        store.conn.execute(
            f"UPDATE cap_plans SET {assignments} WHERE id = ?",  # noqa: S608
            (*columns.values(), int(row["id"])),
        )
        _audit(
            store,
            args.actor,
            action,
            "cap_plans",
            int(row["id"]),
            code=row["code"],
            lot=row["lot_code"],
            **(audit or {}),
        )
    return {"plan": plan_view(store, get_plan(store, str(row["code"])), as_of)}


def _active(row: sqlite3.Row, what: str) -> None:
    if row["status"] != "active":
        raise TransitionError(f"cap plan {row['code']} is {row['status']}; {what}")


def plan(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    code = require_code(args.code)
    lot = get_lot(store, args.lot)
    technique = require_choice(args.technique, "technique", TECHNIQUES)
    _check(
        lot["status"] in ("must", "fermenting"),
        f"lot {lot['code']} is {lot['status']}; cap work belongs to"
        " a must or fermenting lot",
    )
    _check(
        technique not in SKIN_TECHNIQUES or lot["style"] != "white",
        f"lot {lot['code']} is white; {technique} works a skin cap"
        " a white ferment does not grow",
    )
    rounds_per_day = int_field(
        args.rounds_per_day, "rounds-per-day", minimum=1, maximum=MAX_ROUNDS_PER_DAY
    )
    target_days = int_field(
        args.target_days, "target-days", minimum=1, maximum=MAX_TARGET_DAYS
    )
    ceiling = deci_temp_field(args.max_cap_temp_c, "max-cap-temp-c")
    started = on_date(args)
    open_plan = store.one(
        "SELECT code FROM cap_plans WHERE lot_id = ? AND status = 'active'",
        (int(lot["id"]),),
    )
    _check(
        open_plan is None,
        f"lot {lot['code']} already has active cap plan"
        f" {open_plan['code'] if open_plan else ''}",
    )
    with store.write(args.actor):
        try:
            plan_id = insert_row(
                store,
                "cap_plans",
                code=code,
                lot_id=int(lot["id"]),
                technique=technique,
                goal=require_choice(args.goal, "goal", GOALS),
                rounds_per_day=rounds_per_day,
                target_days=target_days,
                max_cap_temp_deci=ceiling,
                started_on=started.isoformat(),
                notes=optional_text(args.notes),
                created_at=now_iso(),
            )
        except sqlite3.IntegrityError as exc:
            raise conflict_or_validation(
                exc, f"cap plan {code} already exists"
            ) from exc
        _audit(
            store,
            args.actor,
            "capwork.plan",
            "cap_plans",
            plan_id,
            code=code,
            lot=lot["code"],
            technique=technique,
            rounds_per_day=rounds_per_day,
        )
    return {"plan": plan_view(store, get_plan(store, code), started)}


def record_round(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    row = get_plan(store, args.code)
    _active(row, "only an active plan takes rounds")
    slot = int_field(args.slot, "slot", minimum=1, maximum=MAX_ROUNDS_PER_DAY)
    _check(
        slot <= int(row["rounds_per_day"]),
        f"slot {slot} passes the cadence of {row['rounds_per_day']} rounds a day",
    )
    performed = on_date(args)
    _check(
        performed >= parse_date(str(row["started_on"])),
        "round precedes the plan start",
    )
    cap_temp = deci_temp_field(args.cap_temp_c, "cap-temp-c")
    juice_temp = (
        deci_temp_field(args.juice_temp_c, "juice-temp-c")
        if args.juice_temp_c
        else None
    )
    minutes = int_field(args.minutes, "minutes", minimum=1, maximum=480)
    verdict = temp_verdict(cap_temp, int(row["max_cap_temp_deci"]))
    with store.write(args.actor):
        try:
            insert_row(
                store,
                "cap_rounds",
                plan_id=int(row["id"]),
                performed_on=performed.isoformat(),
                slot=slot,
                cap_temp_deci=cap_temp,
                juice_temp_deci=juice_temp,
                minutes=minutes,
                operator=optional_text(args.operator),
                notes=optional_text(args.notes),
                created_at=now_iso(),
            )
        except sqlite3.IntegrityError as exc:
            raise conflict_or_validation(
                exc,
                f"slot {slot} on {performed.isoformat()} is already recorded"
                f" for plan {row['code']}",
            ) from exc
        _audit(
            store,
            args.actor,
            "capwork.round",
            "cap_plans",
            int(row["id"]),
            code=row["code"],
            lot=row["lot_code"],
            slot=slot,
            verdict=verdict,
        )
    view = plan_view(store, get_plan(store, args.code), performed)
    return {"plan": view, "round_verdict": verdict}


def steer(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    row = get_plan(store, args.code)
    _active(row, "only an active plan steers")
    rounds_per_day = int_field(
        args.rounds_per_day, "rounds-per-day", minimum=1, maximum=MAX_ROUNDS_PER_DAY
    )
    _check(
        rounds_per_day != int(row["rounds_per_day"]),
        "the cadence already reads that; steering moves it",
    )
    return _save(
        store,
        args,
        row,
        "capwork.steer",
        on_date(args),
        audit={
            "from": int(row["rounds_per_day"]),
            "to": rounds_per_day,
            "reason": require_text(args.reason, "reason"),
        },
        rounds_per_day=rounds_per_day,
    )


def complete(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    row = get_plan(store, args.code)
    _active(row, "only an active plan completes")
    completed_on = on_date(args)
    started = parse_date(str(row["started_on"]))
    _check(completed_on >= started, "completion precedes the plan start")
    view = plan_view(store, row, completed_on)
    reason = optional_text(args.reason)
    early = (completed_on - started).days + 1 < int(row["target_days"])
    _check(
        not early or bool(reason),
        f"completing on day {(completed_on - started).days + 1} of"
        f" {row['target_days']} target days needs a --reason",
    )
    _check(
        view["adherence_pct"] >= COMPLETION_FLOOR_PCT or bool(reason),
        f"adherence {view['adherence_pct']}% is under the"
        f" {COMPLETION_FLOOR_PCT}% floor; record a --reason",
    )
    return _save(
        store,
        args,
        row,
        "capwork.complete",
        completed_on,
        audit={"adherence_pct": view["adherence_pct"], "reason": reason},
        status="completed",
        completed_on=completed_on.isoformat(),
        decision_reason=reason,
    )


def abandon(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    row = get_plan(store, args.code)
    _active(row, "only an active plan abandons")
    return _save(
        store,
        args,
        row,
        "capwork.abandon",
        on_date(args),
        audit={"reason": require_text(args.reason, "reason")},
        status="abandoned",
        completed_on=on_date(args).isoformat(),
        decision_reason=require_text(args.reason, "reason"),
    )


def list_plans(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    sql = _PLAN_SELECT + " WHERE 1 = 1"
    params: list[Any] = []
    for value, column, choices in (
        (args.status, "p.status", STATUSES),
        (args.technique, "p.technique", TECHNIQUES),
        (args.lot, "l.code", ()),
    ):
        if value:
            sql += f" AND {column} = ?"
            params.append(require_choice(value, column, choices) if choices else value)
    as_of = parse_date(args.as_of, "as-of") if args.as_of else date.today()
    rows = store.all(sql + " ORDER BY p.started_on, p.id", tuple(params))
    return {"plans": [plan_view(store, row, as_of) for row in rows]}


def show_plan(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    row = get_plan(store, args.code)
    as_of = parse_date(args.as_of, "as-of") if args.as_of else date.today()
    rounds = []
    for item in _rounds(store, int(row["id"])):
        entry = row_dict(item) or {}
        cap_temp = int(entry.pop("cap_temp_deci"))
        entry["cap_temp_c"] = format_scaled(cap_temp, 10)
        juice = entry.pop("juice_temp_deci")
        entry["juice_temp_c"] = None if juice is None else format_scaled(int(juice), 10)
        entry["verdict"] = temp_verdict(cap_temp, int(row["max_cap_temp_deci"]))
        rounds.append(entry)
    return {"plan": plan_view(store, row, as_of), "rounds": rounds}


def kinds(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    return {
        "techniques": list(TECHNIQUES),
        "skin_techniques": list(SKIN_TECHNIQUES),
        "goals": list(GOALS),
        "max_rounds_per_day": MAX_ROUNDS_PER_DAY,
        "max_target_days": MAX_TARGET_DAYS,
        "hot_cap_over_ceiling_c": format_scaled(HOT_CAP_DECI, 10),
        "completion_floor_pct": COMPLETION_FLOOR_PCT,
    }


def report(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    as_of = parse_date(args.as_of, "as-of") if args.as_of else date.today()
    rows = store.all(_PLAN_SELECT + " ORDER BY p.started_on, p.id")
    views = [plan_view(store, row, as_of) for row in rows]
    active = [v for v in views if v["status"] == "active"]
    return {
        "as_of": as_of.isoformat(),
        "plans": len(views),
        **{s: sum(1 for v in views if v["status"] == s) for s in STATUSES},
        "rounds_done": sum(int(v["rounds_done"]) for v in views),
        "hot_cap_rounds": sum(int(v["hot_cap_rounds"]) for v in views),
        "minutes_worked": sum(int(v["minutes_worked"]) for v in views),
        "active_adherence_pct": (
            percent(
                sum(int(v["rounds_done"]) for v in active),
                sum(int(v["rounds_expected"]) for v in active),
            )
            if active
            else None
        ),
        "flagged": [v for v in views if v["flags"]],
    }


def register(sub: argparse._SubParsersAction[Any]) -> None:
    top = sub.add_parser(
        "cap", help="cap management: plan, rounds, adherence on skins"
    ).add_subparsers(dest="cap_command", required=True)
    p = top.add_parser("plan", help="plan cap work for a fermenting lot")
    p.add_argument("code")
    p.add_argument("--lot", required=True)
    p.add_argument("--technique", required=True, choices=TECHNIQUES)
    p.add_argument("--goal", default="moderate", choices=GOALS)
    p.add_argument("--rounds-per-day", required=True)
    p.add_argument("--target-days", required=True)
    p.add_argument("--max-cap-temp-c", required=True)
    p.add_argument("--on", help="started YYYY-MM-DD")
    p.add_argument("--notes")
    p.set_defaults(handler=plan)
    p = top.add_parser("round", help="record one cap round")
    p.add_argument("code")
    p.add_argument("--slot", required=True, help="which round of the day")
    p.add_argument("--cap-temp-c", required=True)
    p.add_argument("--juice-temp-c")
    p.add_argument("--minutes", required=True)
    p.add_argument("--operator")
    p.add_argument("--on", help="performed YYYY-MM-DD")
    p.add_argument("--notes")
    p.set_defaults(handler=record_round)
    p = top.add_parser("steer", help="change the daily cadence, with a reason")
    p.add_argument("code")
    p.add_argument("--rounds-per-day", required=True)
    p.add_argument("--reason", required=True)
    p.add_argument("--on")
    p.set_defaults(handler=steer)
    p = top.add_parser("complete", help="complete the plan at pressing")
    p.add_argument("code")
    p.add_argument("--reason", help="required when early or adherence is low")
    p.add_argument("--on", help="completed YYYY-MM-DD")
    p.set_defaults(handler=complete)
    p = top.add_parser("abandon", help="abandon the plan, with a reason")
    p.add_argument("code")
    p.add_argument("--reason", required=True)
    p.add_argument("--on")
    p.set_defaults(handler=abandon)
    p = top.add_parser("list", help="list cap plans")
    p.add_argument("--status", choices=STATUSES)
    p.add_argument("--technique", choices=TECHNIQUES)
    p.add_argument("--lot")
    p.add_argument("--as-of")
    p.set_defaults(handler=list_plans)
    p = top.add_parser("show", help="one plan with its rounds")
    p.add_argument("code")
    p.add_argument("--as-of")
    p.set_defaults(handler=show_plan)
    p = top.add_parser("kinds", help="techniques, goals and ceilings")
    p.set_defaults(handler=kinds)
    p = top.add_parser("report", help="cap work across ferments")
    p.add_argument("--as-of")
    p.set_defaults(handler=report)
