"""Smoke taint: wildfire exposure, marker samples and decisions.

A fire upwind in the weeks before harvest can write itself into
the wine. The estate cannot control the fire, but it can measure
what reached each block and decide block by block:

* smoke events are opened when smoke arrives -- wildfire, hazard
  reduction burn or a neighbour's burn-off -- with distance and
  wind, and closed when the air clears; readings cannot be dated
  outside the event window;
* daily readings per block record PM2.5 and hours of exposure;
  the exposure index (PM2.5-hours) is derived, so a brief spike
  and a week of haze are not confused;
* grape samples go to the lab for the smoke markers guaiacol and
  4-methylguaiacol; risk is derived from their sum against estate
  thresholds, never asserted by the sampler;
* each sampled block gets a recorded decision -- accept, monitor,
  divert (bulk or distillation), reject -- and the gates are the
  point: accepting a high-risk block needs a written override,
  and a block cannot be both accepted and rejected for the same
  event; the latest decision stands and the trail stays;
* mitigations (fruit washing, carbon fining, reverse osmosis,
  blending dilution, early picking) are costed against the block
  so the report can price what the smoke cost the estate.
"""

from __future__ import annotations

import argparse
import sqlite3
from datetime import date
from typing import Any

from caskly.common import entity_auditor, get_block, on_date
from caskly.errors import (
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
    require_text,
)

EVENT_SOURCES = ("wildfire", "hazard_reduction", "neighbour_burn", "other")
EVENT_STATUSES = ("active", "ended", "assessed")
SAMPLE_STAGES = ("pre_veraison", "veraison", "pre_harvest", "harvest")
RISK_LEVELS = ("low", "moderate", "high", "severe")
DECISIONS = ("accept", "monitor", "divert", "reject")
MITIGATIONS = (
    "fruit_washing",
    "carbon_fining",
    "reverse_osmosis",
    "blending_dilution",
    "early_harvest",
    "hand_sorting",
    "other",
)
# Estate policy: guaiacol + 4-methylguaiacol in ug/L (x10 scaled).
# Background fruit sits under 2; sensory taint is commonly
# reported from around 6; past 15 the wine is rarely salvageable
# as estate label.
RISK_THRESHOLDS = ((20, "low"), (60, "moderate"), (150, "high"))
SCALE = 10

_audit = entity_auditor("smoke")


def risk_for(guaiacol_scaled: int, methyl_scaled: int) -> str:
    total = guaiacol_scaled + methyl_scaled
    for limit, level in RISK_THRESHOLDS:
        if total < limit:
            return level
    return "severe"


def get_event(store: Store, ref: str) -> sqlite3.Row:
    row = store.one(
        "SELECT * FROM smoke_events WHERE code = ? COLLATE NOCASE OR id = ?",
        (ref, int(ref) if ref.isdigit() else -1),
    )
    if row is None:
        raise NotFoundError(f"no smoke event {ref!r}")
    return row


def get_sample(store: Store, ref: str) -> sqlite3.Row:
    row = store.one(
        "SELECT s.*, e.code AS event_code, b.code AS block_code"
        " FROM smoke_samples s"
        " JOIN smoke_events e ON e.id = s.event_id"
        " JOIN blocks b ON b.id = s.block_id"
        " WHERE s.code = ? COLLATE NOCASE OR s.id = ?",
        (ref, int(ref) if ref.isdigit() else -1),
    )
    if row is None:
        raise NotFoundError(f"no smoke sample {ref!r}")
    return row


def _exposure_index(store: Store, event_id: int, block_id: int | None) -> int:
    """PM2.5-hours x100 summed over readings."""
    sql = (
        "SELECT COALESCE(SUM(pm25_scaled * hours_scaled), 0)"
        " FROM smoke_readings WHERE event_id = ?"
    )
    params: tuple[Any, ...] = (event_id,)
    if block_id is not None:
        sql += " AND block_id = ?"
        params = (event_id, block_id)
    return int(store.scalar(sql, params) or 0)


def event_view(store: Store, event: sqlite3.Row) -> dict[str, Any]:
    blocks = store.all(
        "SELECT b.code AS block_code,"
        " COALESCE(SUM(r.pm25_scaled * r.hours_scaled), 0) AS idx,"
        " COUNT(*) AS days, MAX(r.pm25_scaled) AS peak"
        " FROM smoke_readings r JOIN blocks b ON b.id = r.block_id"
        " WHERE r.event_id = ? GROUP BY b.code ORDER BY idx DESC",
        (event["id"],),
    )
    return {
        "id": int(event["id"]),
        "code": event["code"],
        "name": event["name"],
        "source": event["source"],
        "status": event["status"],
        "started_on": event["started_on"],
        "ended_on": event["ended_on"],
        "distance_km": (
            format_scaled(int(event["distance_km_scaled"]), SCALE)
            if event["distance_km_scaled"] is not None
            else None
        ),
        "wind_direction": event["wind_direction"],
        "exposure_by_block": [
            {
                "block": b["block_code"],
                "days": int(b["days"]),
                "peak_pm25": format_scaled(int(b["peak"]), SCALE),
                "exposure_index": format_scaled(int(b["idx"]), 100),
            }
            for b in blocks
        ],
        "notes": event["notes"],
    }


def sample_view(sample: sqlite3.Row) -> dict[str, Any]:
    guaiacol = int(sample["guaiacol_scaled"])
    methyl = int(sample["methylguaiacol_scaled"])
    return {
        "id": int(sample["id"]),
        "code": sample["code"],
        "event": sample["event_code"],
        "block": sample["block_code"],
        "stage": sample["stage"],
        "sampled_on": sample["sampled_on"],
        "guaiacol_ug_l": format_scaled(guaiacol, SCALE),
        "methylguaiacol_ug_l": format_scaled(methyl, SCALE),
        "marker_total_ug_l": format_scaled(guaiacol + methyl, SCALE),
        "risk": risk_for(guaiacol, methyl),
        "lab": sample["lab"],
        "notes": sample["notes"],
    }


def event_add(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    code = require_code(args.code)
    name = require_text(args.name, "name")
    source = require_choice(args.source, "source", EVENT_SOURCES)
    distance = (
        parse_scaled(args.distance_km, "distance-km", SCALE, minimum=0)
        if args.distance_km
        else None
    )
    on = on_date(args)
    with store.write(args.actor):
        try:
            store.conn.execute(
                "INSERT INTO smoke_events (code, name, source, status,"
                " started_on, distance_km_scaled, wind_direction,"
                " notes, actor, created_at)"
                " VALUES (?, ?, ?, 'active', ?, ?, ?, ?, ?, ?)",
                (
                    code,
                    name,
                    source,
                    on.isoformat(),
                    distance,
                    optional_text(args.wind_direction),
                    optional_text(args.notes),
                    args.actor,
                    now_iso(),
                ),
            )
        except sqlite3.IntegrityError as exc:
            raise conflict_or_validation(
                exc, f"smoke event {code!r} already exists"
            ) from exc
        event = get_event(store, code)
        _audit(
            store,
            args.actor,
            "event_add",
            "smoke_events",
            int(event["id"]),
            code=code,
            source=source,
        )
    return {"event": event_view(store, get_event(store, code))}


def event_end(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    on = on_date(args)
    with store.write(args.actor):
        event = get_event(store, args.event)
        if event["status"] != "active":
            raise TransitionError(
                f"smoke event {event['code']} is {event['status']}," " not active"
            )
        if on < date.fromisoformat(str(event["started_on"])):
            raise ValidationError("end date is before the event started")
        store.conn.execute(
            "UPDATE smoke_events SET status = 'ended', ended_on = ?" " WHERE id = ?",
            (on.isoformat(), event["id"]),
        )
        _audit(
            store,
            args.actor,
            "event_end",
            "smoke_events",
            int(event["id"]),
            code=event["code"],
        )
    return {"event": event_view(store, get_event(store, args.event))}


def event_assess(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    with store.write(args.actor):
        event = get_event(store, args.event)
        if event["status"] != "ended":
            raise TransitionError(
                f"smoke event {event['code']} is {event['status']};"
                " only an ended event can be assessed"
            )
        sampled = store.all(
            "SELECT DISTINCT block_id FROM smoke_samples" " WHERE event_id = ?",
            (event["id"],),
        )
        undecided = []
        for row in sampled:
            decision = store.one(
                "SELECT id FROM smoke_decisions WHERE event_id = ?"
                " AND block_id = ? LIMIT 1",
                (event["id"], row["block_id"]),
            )
            if decision is None:
                block = store.one(
                    "SELECT code FROM blocks WHERE id = ?",
                    (row["block_id"],),
                )
                undecided.append(str(block["code"]) if block else "?")
        if undecided:
            raise TransitionError(
                "sampled blocks still need a decision: " + ", ".join(sorted(undecided))
            )
        store.conn.execute(
            "UPDATE smoke_events SET status = 'assessed' WHERE id = ?",
            (event["id"],),
        )
        _audit(
            store,
            args.actor,
            "event_assess",
            "smoke_events",
            int(event["id"]),
            code=event["code"],
        )
    return {"event": event_view(store, get_event(store, args.event))}


def event_list(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    rows = store.all("SELECT * FROM smoke_events ORDER BY started_on, code")
    return {
        "events": [event_view(store, r) for r in rows],
        "count": len(rows),
    }


def reading_add(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    pm25 = parse_scaled(args.pm25, "pm25", SCALE, minimum=0, maximum=10000)
    hours = parse_scaled(args.hours, "hours", SCALE, minimum=1, maximum=240)
    on = on_date(args)
    with store.write(args.actor):
        event = get_event(store, args.event)
        block = get_block(store, args.block)
        if on < date.fromisoformat(str(event["started_on"])):
            raise ValidationError("reading date is before the event started")
        if event["ended_on"] and on > date.fromisoformat(str(event["ended_on"])):
            raise ValidationError("reading date is after the event ended")
        try:
            store.conn.execute(
                "INSERT INTO smoke_readings (event_id, block_id,"
                " reading_on, pm25_scaled, hours_scaled, actor,"
                " created_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
                (
                    event["id"],
                    block["id"],
                    on.isoformat(),
                    pm25,
                    hours,
                    args.actor,
                    now_iso(),
                ),
            )
        except sqlite3.IntegrityError as exc:
            raise conflict_or_validation(
                exc,
                f"block {block['code']} already has a reading for"
                f" {on.isoformat()} in event {event['code']}",
            ) from exc
        _audit(
            store,
            args.actor,
            "reading_add",
            "smoke_events",
            int(event["id"]),
            code=event["code"],
            block=block["code"],
            pm25=format_scaled(pm25, SCALE),
        )
    return {
        "reading": {
            "event": event["code"],
            "block": block["code"],
            "reading_on": on.isoformat(),
            "pm25": format_scaled(pm25, SCALE),
            "hours": format_scaled(hours, SCALE),
            "exposure_index": format_scaled(pm25 * hours, 100),
            "block_event_index": format_scaled(
                _exposure_index(store, int(event["id"]), int(block["id"])),
                100,
            ),
        }
    }


def sample_add(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    code = require_code(args.code)
    stage = require_choice(args.stage, "stage", SAMPLE_STAGES)
    guaiacol = parse_scaled(args.guaiacol, "guaiacol", SCALE, minimum=0)
    methyl = parse_scaled(args.methylguaiacol, "methylguaiacol", SCALE, minimum=0)
    on = on_date(args)
    with store.write(args.actor):
        event = get_event(store, args.event)
        block = get_block(store, args.block)
        if on < date.fromisoformat(str(event["started_on"])):
            raise ValidationError("sample date is before the event started")
        try:
            store.conn.execute(
                "INSERT INTO smoke_samples (code, event_id, block_id,"
                " stage, sampled_on, guaiacol_scaled,"
                " methylguaiacol_scaled, lab, notes, actor,"
                " created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    code,
                    event["id"],
                    block["id"],
                    stage,
                    on.isoformat(),
                    guaiacol,
                    methyl,
                    optional_text(args.lab),
                    optional_text(args.notes),
                    args.actor,
                    now_iso(),
                ),
            )
        except sqlite3.IntegrityError as exc:
            raise conflict_or_validation(
                exc, f"smoke sample {code!r} already exists"
            ) from exc
        sample = get_sample(store, code)
        _audit(
            store,
            args.actor,
            "sample_add",
            "smoke_samples",
            int(sample["id"]),
            code=code,
            block=block["code"],
            risk=risk_for(guaiacol, methyl),
        )
    return {"sample": sample_view(get_sample(store, code))}


def sample_list(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    rows = store.all(
        "SELECT s.*, e.code AS event_code, b.code AS block_code"
        " FROM smoke_samples s"
        " JOIN smoke_events e ON e.id = s.event_id"
        " JOIN blocks b ON b.id = s.block_id"
        " ORDER BY s.sampled_on, s.code"
    )
    return {"samples": [sample_view(r) for r in rows], "count": len(rows)}


def _latest_sample(store: Store, event_id: int, block_id: int) -> sqlite3.Row | None:
    return store.one(
        "SELECT s.*, e.code AS event_code, b.code AS block_code"
        " FROM smoke_samples s"
        " JOIN smoke_events e ON e.id = s.event_id"
        " JOIN blocks b ON b.id = s.block_id"
        " WHERE s.event_id = ? AND s.block_id = ?"
        " ORDER BY s.sampled_on DESC, s.id DESC LIMIT 1",
        (event_id, block_id),
    )


def decide(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    decision = require_choice(args.decision, "decision", DECISIONS)
    reason = optional_text(args.reason)
    on = on_date(args)
    with store.write(args.actor):
        event = get_event(store, args.event)
        block = get_block(store, args.block)
        sample = _latest_sample(store, int(event["id"]), int(block["id"]))
        if sample is None:
            raise TransitionError(
                f"block {block['code']} has no sample in event"
                f" {event['code']}; decide on evidence, not hope"
            )
        risk = risk_for(
            int(sample["guaiacol_scaled"]),
            int(sample["methylguaiacol_scaled"]),
        )
        if decision == "accept" and risk in ("high", "severe") and not reason:
            raise TransitionError(
                f"block {block['code']} samples {risk} risk;"
                " accepting it needs a written override reason"
            )
        if decision in ("divert", "reject") and not reason:
            raise ValidationError(
                f"a {decision} decision needs a reason for the record"
            )
        cursor = store.conn.execute(
            "INSERT INTO smoke_decisions (event_id, block_id,"
            " sample_id, decision, risk_at_decision, reason,"
            " decided_on, actor, created_at)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                event["id"],
                block["id"],
                sample["id"],
                decision,
                risk,
                reason,
                on.isoformat(),
                args.actor,
                now_iso(),
            ),
        )
        decision_id = int(cursor.lastrowid or 0)
        _audit(
            store,
            args.actor,
            "decide",
            "smoke_decisions",
            decision_id,
            event=event["code"],
            block=block["code"],
            decision=decision,
            risk=risk,
        )
    return {
        "decision": {
            "id": decision_id,
            "event": event["code"],
            "block": block["code"],
            "decision": decision,
            "risk_at_decision": risk,
            "sample": sample["code"],
            "reason": reason,
            "decided_on": on.isoformat(),
        }
    }


def mitigation_add(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    action = require_choice(args.action, "action", MITIGATIONS)
    cost_cents = parse_money(args.cost, "cost") if args.cost else 0
    if cost_cents < 0:
        raise ValidationError("cost cannot be negative")
    on = on_date(args)
    with store.write(args.actor):
        event = get_event(store, args.event)
        block = get_block(store, args.block)
        cursor = store.conn.execute(
            "INSERT INTO smoke_mitigations (event_id, block_id,"
            " action, cost_cents, done_on, notes, actor, created_at)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (
                event["id"],
                block["id"],
                action,
                cost_cents,
                on.isoformat(),
                optional_text(args.notes),
                args.actor,
                now_iso(),
            ),
        )
        mitigation_id = int(cursor.lastrowid or 0)
        total = int(
            store.scalar(
                "SELECT COALESCE(SUM(cost_cents), 0)"
                " FROM smoke_mitigations WHERE event_id = ?",
                (event["id"],),
            )
            or 0
        )
        _audit(
            store,
            args.actor,
            "mitigation_add",
            "smoke_mitigations",
            mitigation_id,
            event=event["code"],
            block=block["code"],
            mitigation_action=action,
            cost=format_money(cost_cents),
        )
    return {
        "mitigation": {
            "id": mitigation_id,
            "event": event["code"],
            "block": block["code"],
            "action": action,
            "cost": format_money(cost_cents),
            "done_on": on.isoformat(),
            "event_mitigation_total": format_money(total),
        }
    }


def report(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    events = store.all("SELECT * FROM smoke_events ORDER BY started_on, code")
    samples = store.all(
        "SELECT s.*, e.code AS event_code, b.code AS block_code"
        " FROM smoke_samples s"
        " JOIN smoke_events e ON e.id = s.event_id"
        " JOIN blocks b ON b.id = s.block_id"
    )
    by_risk: dict[str, int] = {level: 0 for level in RISK_LEVELS}
    for sample in samples:
        by_risk[
            risk_for(
                int(sample["guaiacol_scaled"]),
                int(sample["methylguaiacol_scaled"]),
            )
        ] += 1
    latest_decisions = store.all(
        "SELECT d.*, e.code AS event_code, b.code AS block_code"
        " FROM smoke_decisions d"
        " JOIN smoke_events e ON e.id = d.event_id"
        " JOIN blocks b ON b.id = d.block_id"
        " WHERE d.id = (SELECT MAX(id) FROM smoke_decisions"
        "               WHERE event_id = d.event_id"
        "                 AND block_id = d.block_id)"
        " ORDER BY e.code, b.code"
    )
    decided = {(int(d["event_id"]), int(d["block_id"])) for d in latest_decisions}
    awaiting = []
    seen: set[tuple[int, int]] = set()
    for sample in samples:
        key = (int(sample["event_id"]), int(sample["block_id"]))
        if key in decided or key in seen:
            continue
        seen.add(key)
        awaiting.append(
            {
                "event": sample["event_code"],
                "block": sample["block_code"],
                "risk": risk_for(
                    int(sample["guaiacol_scaled"]),
                    int(sample["methylguaiacol_scaled"]),
                ),
            }
        )
    mitigation_total = int(
        store.scalar("SELECT COALESCE(SUM(cost_cents), 0) FROM smoke_mitigations") or 0
    )
    mitigations_by_action = {
        str(r["action"]): {
            "count": int(r["n"]),
            "cost": format_money(int(r["cost"])),
        }
        for r in store.all(
            "SELECT action, COUNT(*) AS n,"
            " COALESCE(SUM(cost_cents), 0) AS cost"
            " FROM smoke_mitigations GROUP BY action"
        )
    }
    sampled_blocks = len({(int(s["event_id"]), int(s["block_id"])) for s in samples})
    return {
        "events": [event_view(store, e) for e in events],
        "samples_by_risk": by_risk,
        "latest_decisions": [
            {
                "event": d["event_code"],
                "block": d["block_code"],
                "decision": d["decision"],
                "risk_at_decision": d["risk_at_decision"],
                "decided_on": d["decided_on"],
            }
            for d in latest_decisions
        ],
        "awaiting_decision": awaiting,
        "decision_coverage_percent": percent(len(decided), sampled_blocks),
        "mitigation_total": format_money(mitigation_total),
        "mitigations_by_action": mitigations_by_action,
    }


def register(sub: argparse._SubParsersAction[Any]) -> None:
    smoke = sub.add_parser(
        "smoke", help="wildfire smoke exposure, samples and decisions"
    ).add_subparsers(dest="smoke_command", required=True)

    p = smoke.add_parser("event-add", help="open a smoke event")
    p.add_argument("code")
    p.add_argument("--name", required=True)
    p.add_argument("--source", required=True, choices=EVENT_SOURCES)
    p.add_argument("--distance-km")
    p.add_argument("--wind-direction")
    p.add_argument("--on")
    p.add_argument("--notes")
    p.set_defaults(handler=event_add)

    p = smoke.add_parser("event-end", help="close the exposure window")
    p.add_argument("event")
    p.add_argument("--on")
    p.set_defaults(handler=event_end)

    p = smoke.add_parser(
        "event-assess", help="assess once every sampled block is decided"
    )
    p.add_argument("event")
    p.set_defaults(handler=event_assess)

    p = smoke.add_parser("event-list", help="list smoke events")
    p.set_defaults(handler=event_list)

    p = smoke.add_parser("reading-add", help="daily PM2.5 exposure reading")
    p.add_argument("--event", required=True)
    p.add_argument("--block", required=True)
    p.add_argument("--pm25", required=True)
    p.add_argument("--hours", required=True)
    p.add_argument("--on")
    p.set_defaults(handler=reading_add)

    p = smoke.add_parser("sample-add", help="lab marker sample for a block")
    p.add_argument("code")
    p.add_argument("--event", required=True)
    p.add_argument("--block", required=True)
    p.add_argument("--stage", default="pre_harvest", choices=SAMPLE_STAGES)
    p.add_argument("--guaiacol", required=True)
    p.add_argument("--methylguaiacol", required=True)
    p.add_argument("--lab")
    p.add_argument("--on")
    p.add_argument("--notes")
    p.set_defaults(handler=sample_add)

    p = smoke.add_parser("sample-list", help="list marker samples")
    p.set_defaults(handler=sample_list)

    p = smoke.add_parser("decide", help="record a block decision")
    p.add_argument("--event", required=True)
    p.add_argument("--block", required=True)
    p.add_argument("--decision", required=True, choices=DECISIONS)
    p.add_argument("--reason")
    p.add_argument("--on")
    p.set_defaults(handler=decide)

    p = smoke.add_parser("mitigation-add", help="record a mitigation action")
    p.add_argument("--event", required=True)
    p.add_argument("--block", required=True)
    p.add_argument("--action", required=True, choices=MITIGATIONS)
    p.add_argument("--cost")
    p.add_argument("--on")
    p.add_argument("--notes")
    p.set_defaults(handler=mitigation_add)

    p = smoke.add_parser("report", help="exposure, risk and decision picture")
    p.set_defaults(handler=report)
