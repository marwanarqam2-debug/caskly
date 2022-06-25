"""Blind sensory panels: scored tastings of wine lots by a panel.

A session pours samples under blind codes -- estate lots, or an
external benchmark wine named only in the books -- and each taster
scores every sample on a 100-point card (appearance 15, aroma 30,
palate 40, finish 15), names any faults from a fixed vocabulary and
gives a verdict. Scores are only accepted while the session is open,
one card per taster per sample, and the lot behind a blind code is
masked in every view until the session is closed and revealed, so a
panel cannot be anchored by knowing what it is drinking.

Closing requires every sample to have reached the session's minimum
panel size. The consensus then reports mean, median and spread, how
often each fault was called, and a recommendation derived from the
mean and the fault calls: a sample a majority calls corked or
volatile is not "ready" however generous the scores were. Taster
calibration compares each taster with the panel mean on the samples
they scored, flagging consistently harsh or lenient palates, and a
lot's history shows its consensus trend across closed sessions.
"""

from __future__ import annotations

import argparse
import sqlite3
import statistics
from collections import Counter
from typing import Any

from caskly.cellar import get_lot
from caskly.errors import (
    ConflictError,
    NotFoundError,
    TransitionError,
    ValidationError,
)
from caskly.store import Store, row_dict
from caskly.values import (
    now_iso,
    optional_text,
    parse_date,
    percent,
    require_code,
    require_int,
    require_text,
)

PURPOSES = ("blend", "release", "ageing", "quality", "benchmark")
SESSION_STATUSES = ("planned", "open", "closed", "cancelled")
VERDICTS = ("reject", "hold", "ready", "excellent")
FAULTS = (
    "corked",
    "volatile",
    "oxidised",
    "reduced",
    "brett",
    "mousy",
    "hazy",
    "flat",
    "hot",
    "green",
    "thin",
    "oaky",
)
SEVERE_FAULTS = ("corked", "volatile", "mousy")
COMPONENT_CAPS = {
    "appearance": 15,
    "aroma": 30,
    "palate": 40,
    "finish": 15,
}
READY_MEAN = 85.0
HOLD_MEAN = 70.0
CALIBRATION_BAND = 5.0


def _get_session(store: Store, ref: str) -> sqlite3.Row:
    row = store.one(
        "SELECT * FROM sensory_sessions WHERE code = ? COLLATE NOCASE OR id = ?",
        (ref, int(ref) if ref.isdigit() else -1),
    )
    if row is None:
        raise NotFoundError(f"no sensory session {ref!r}")
    return row


def _samples(store: Store, session_id: int) -> list[sqlite3.Row]:
    return store.all(
        "SELECT s.*, l.code AS lot_code, l.name AS lot_name,"
        " l.vintage AS lot_vintage, l.status AS lot_status"
        " FROM sensory_samples s"
        " LEFT JOIN wine_lots l ON l.id = s.lot_id"
        " WHERE s.session_id = ? ORDER BY s.position, s.id",
        (session_id,),
    )


def _scores(store: Store, sample_id: int) -> list[sqlite3.Row]:
    return store.all(
        "SELECT * FROM sensory_scores WHERE sample_id = ? ORDER BY taster",
        (sample_id,),
    )


def _total(row: sqlite3.Row) -> int:
    return sum(int(row[name]) for name in COMPONENT_CAPS)


def consensus(scores: list[sqlite3.Row]) -> dict[str, Any]:
    """Panel consensus for one sample from its score cards."""
    if not scores:
        return {
            "tasters": 0,
            "mean": None,
            "median": None,
            "spread": None,
            "faults": {},
            "verdicts": {},
            "recommendation": "unscored",
        }
    totals = [_total(row) for row in scores]
    mean = round(statistics.fmean(totals), 1)
    fault_counts: Counter[str] = Counter()
    for row in scores:
        for fault in str(row["faults"]).split(","):
            if fault:
                fault_counts[fault] += 1
    verdicts = Counter(str(row["verdict"]) for row in scores)
    severe_majority = any(
        fault_counts[fault] * 2 > len(scores) for fault in SEVERE_FAULTS
    )
    reject_majority = verdicts["reject"] * 2 > len(scores)
    if severe_majority or reject_majority or mean < HOLD_MEAN:
        recommendation = "reject"
    elif mean >= READY_MEAN and verdicts["reject"] == 0:
        recommendation = "ready"
    else:
        recommendation = "hold"
    return {
        "tasters": len(scores),
        "mean": mean,
        "median": statistics.median(totals),
        "spread": max(totals) - min(totals),
        "component_means": {
            name: round(statistics.fmean([int(r[name]) for r in scores]), 1)
            for name in COMPONENT_CAPS
        },
        "faults": dict(sorted(fault_counts.items())),
        "verdicts": dict(sorted(verdicts.items())),
        "recommendation": recommendation,
    }


def _sample_view(
    store: Store, session: sqlite3.Row, sample: sqlite3.Row
) -> dict[str, Any]:
    view = row_dict(sample) or {}
    revealed = bool(sample["revealed"]) or session["status"] == "cancelled"
    if not revealed:
        # Blind integrity: nothing in the view may identify the wine.
        view["lot_id"] = None
        view["lot_code"] = None
        view["lot_name"] = None
        view["lot_vintage"] = None
        view["lot_status"] = None
        view["benchmark_name"] = None
    view["revealed"] = revealed
    scores = _scores(store, int(sample["id"]))
    view["scores"] = [{**(row_dict(row) or {}), "total": _total(row)} for row in scores]
    view["consensus"] = consensus(scores)
    return view


def _session_view(store: Store, session: sqlite3.Row) -> dict[str, Any]:
    view = row_dict(session) or {}
    samples = _samples(store, int(session["id"]))
    view["samples"] = [_sample_view(store, session, s) for s in samples]
    view["sample_count"] = len(samples)
    return view


def add_session(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    code = require_code(args.code)
    held_on = parse_date(args.on, "on")
    if args.purpose not in PURPOSES:
        raise ValidationError(f"purpose must be one of {PURPOSES}")
    min_tasters = require_int(args.min_tasters, "min-tasters", minimum=1, maximum=50)
    with store.write(args.actor):
        clash = store.one(
            "SELECT id FROM sensory_sessions WHERE code = ? COLLATE NOCASE", (code,)
        )
        if clash is not None:
            raise ConflictError(f"sensory session {code!r} already exists")
        cur = store.conn.execute(
            "INSERT INTO sensory_sessions (code, held_on, purpose, min_tasters,"
            " location, notes, created_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
            (
                code,
                held_on.isoformat(),
                args.purpose,
                min_tasters,
                optional_text(args.location, max_len=200),
                optional_text(args.notes),
                now_iso(),
            ),
        )
        session_id = int(cur.lastrowid or 0)
        store.audit(args.actor, "sensory.session.add", "sensory_sessions", session_id)
    return {"session": _session_view(store, _get_session(store, code))}


def add_sample(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    session = _get_session(store, args.session)
    if session["status"] != "planned":
        raise TransitionError(
            f"session {session['code']} is {session['status']};"
            " samples are set up while it is planned"
        )
    lot = get_lot(store, args.lot) if args.lot else None
    benchmark = optional_text(args.benchmark, max_len=200)
    if (lot is None) == (not benchmark):
        raise ValidationError("give exactly one of --lot or --benchmark")
    if lot is not None and lot["status"] == "archived":
        raise TransitionError(f"lot {lot['code']} is archived; nothing to taste")
    with store.write(args.actor):
        existing = _samples(store, int(session["id"]))
        if lot is not None and any(
            s["lot_id"] is not None and int(s["lot_id"]) == int(lot["id"])
            for s in existing
        ):
            raise ConflictError(
                f"lot {lot['code']} is already a sample in session"
                f" {session['code']}; a duplicate pour needs a benchmark name"
            )
        position = args.position or (len(existing) + 1)
        require_int(position, "position", minimum=1, maximum=200)
        if any(int(s["position"]) == position for s in existing):
            raise ConflictError(
                f"position {position} is already poured in session {session['code']}"
            )
        blind_code = (
            require_code(args.blind_code, "blind-code")
            if args.blind_code
            else f"S{position}"
        )
        if any(str(s["blind_code"]).lower() == blind_code.lower() for s in existing):
            raise ConflictError(
                f"blind code {blind_code!r} is already used in session"
                f" {session['code']}"
            )
        cur = store.conn.execute(
            "INSERT INTO sensory_samples (session_id, lot_id, benchmark_name,"
            " blind_code, position, notes, created_at)"
            " VALUES (?, ?, ?, ?, ?, ?, ?)",
            (
                session["id"],
                int(lot["id"]) if lot is not None else None,
                benchmark,
                blind_code,
                position,
                optional_text(args.notes),
                now_iso(),
            ),
        )
        sample_id = int(cur.lastrowid or 0)
        store.audit(
            args.actor,
            "sensory.sample.add",
            "sensory_samples",
            sample_id,
            {"session": session["code"], "blind_code": blind_code},
        )
    view = _session_view(store, _get_session(store, str(session["code"])))
    sample = next(s for s in view["samples"] if s["id"] == sample_id)
    return {"sample": sample, "session_code": session["code"]}


def _set_status(store: Store, args: argparse.Namespace, target: str) -> dict[str, Any]:
    session = _get_session(store, args.session)
    status = str(session["status"])
    allowed = {
        "open": ("planned",),
        "closed": ("open",),
        "cancelled": ("planned", "open"),
    }[target]
    if status not in allowed:
        raise TransitionError(
            f"session {session['code']} is {status}; it cannot become {target}"
        )
    samples = _samples(store, int(session["id"]))
    if target == "open" and not samples:
        raise ConflictError(
            f"session {session['code']} has no samples; add one before opening"
        )
    if target == "closed":
        short = [
            str(s["blind_code"])
            for s in samples
            if len(_scores(store, int(s["id"]))) < int(session["min_tasters"])
        ]
        if short:
            raise ConflictError(
                f"samples {', '.join(short)} have fewer than"
                f" {session['min_tasters']} tasters; the panel is not complete"
            )
    if (
        target == "cancelled"
        and status == "open"
        and any(_scores(store, int(s["id"])) for s in samples)
    ):
        raise ConflictError(
            f"session {session['code']} already has scores;"
            " close it rather than cancelling the panel's work"
        )
    with store.write(args.actor):
        store.conn.execute(
            "UPDATE sensory_sessions SET status = ? WHERE id = ?",
            (target, session["id"]),
        )
        store.audit(
            args.actor,
            f"sensory.session.{target}",
            "sensory_sessions",
            int(session["id"]),
        )
    return {"session": _session_view(store, _get_session(store, args.session))}


def add_score(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    session = _get_session(store, args.session)
    if session["status"] != "open":
        raise TransitionError(
            f"session {session['code']} is {session['status']};"
            " scores are taken while it is open"
        )
    sample = next(
        (
            s
            for s in _samples(store, int(session["id"]))
            if str(s["blind_code"]).lower() == args.blind_code.lower()
        ),
        None,
    )
    if sample is None:
        raise NotFoundError(
            f"no sample {args.blind_code!r} in session {session['code']}"
        )
    taster = require_text(args.taster, "taster", max_len=100)
    components = {
        name: require_int(getattr(args, name), name, minimum=0, maximum=cap)
        for name, cap in COMPONENT_CAPS.items()
    }
    faults = [f.strip().lower() for f in (args.faults or "").split(",") if f.strip()]
    unknown = [f for f in faults if f not in FAULTS]
    if unknown:
        raise ValidationError(
            f"unknown faults {unknown}; known faults are {', '.join(FAULTS)}"
        )
    if len(set(faults)) != len(faults):
        raise ValidationError("each fault may be named once per card")
    if args.verdict not in VERDICTS:
        raise ValidationError(f"verdict must be one of {VERDICTS}")
    total = sum(components.values())
    warnings: list[str] = []
    if any(f in SEVERE_FAULTS for f in faults) and args.verdict != "reject":
        warnings.append(
            "a severe fault was named but the verdict is not reject;"
            " check the card before closing"
        )
    if total >= READY_MEAN and args.verdict == "reject":
        warnings.append(f"total {total} is high for a reject verdict")
    if total < HOLD_MEAN and args.verdict in ("ready", "excellent"):
        warnings.append(f"total {total} is low for a {args.verdict} verdict")
    with store.write(args.actor):
        clash = store.one(
            "SELECT id FROM sensory_scores WHERE sample_id = ?"
            " AND taster = ? COLLATE NOCASE",
            (sample["id"], taster),
        )
        if clash is not None:
            raise ConflictError(
                f"{taster} has already scored sample {sample['blind_code']}"
            )
        cur = store.conn.execute(
            "INSERT INTO sensory_scores (sample_id, taster, appearance, aroma,"
            " palate, finish, faults, verdict, notes, created_at)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                sample["id"],
                taster,
                components["appearance"],
                components["aroma"],
                components["palate"],
                components["finish"],
                ",".join(faults),
                args.verdict,
                optional_text(args.notes),
                now_iso(),
            ),
        )
        score_id = int(cur.lastrowid or 0)
        store.audit(
            args.actor,
            "sensory.score.add",
            "sensory_scores",
            score_id,
            {"session": session["code"], "blind_code": sample["blind_code"]},
        )
    scores = _scores(store, int(sample["id"]))
    return {
        "score": {
            "id": score_id,
            "taster": taster,
            "blind_code": sample["blind_code"],
            "total": total,
            "faults": faults,
            "verdict": args.verdict,
        },
        "consensus_so_far": consensus(scores),
        "warnings": warnings,
    }


def reveal(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    session = _get_session(store, args.session)
    if session["status"] != "closed":
        raise TransitionError(
            f"session {session['code']} is {session['status']};"
            " blind codes are revealed only after closing"
        )
    with store.write(args.actor):
        store.conn.execute(
            "UPDATE sensory_samples SET revealed = 1 WHERE session_id = ?",
            (session["id"],),
        )
        store.audit(
            args.actor,
            "sensory.session.reveal",
            "sensory_sessions",
            int(session["id"]),
        )
    return {"session": _session_view(store, _get_session(store, args.session))}


def list_sessions(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    sql = "SELECT * FROM sensory_sessions WHERE 1 = 1"
    params: list[Any] = []
    if args.status:
        if args.status not in SESSION_STATUSES:
            raise ValidationError(f"status must be one of {SESSION_STATUSES}")
        sql += " AND status = ?"
        params.append(args.status)
    if args.purpose:
        if args.purpose not in PURPOSES:
            raise ValidationError(f"purpose must be one of {PURPOSES}")
        sql += " AND purpose = ?"
        params.append(args.purpose)
    rows = store.all(sql + " ORDER BY held_on DESC, id DESC", tuple(params))
    entries = []
    for row in rows:
        view = row_dict(row) or {}
        samples = _samples(store, int(row["id"]))
        view["sample_count"] = len(samples)
        view["score_count"] = sum(len(_scores(store, int(s["id"]))) for s in samples)
        entries.append(view)
    return {"sessions": entries}


def show_session(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    return {"session": _session_view(store, _get_session(store, args.session))}


def report(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    closed = store.all(
        "SELECT * FROM sensory_sessions WHERE status = 'closed'" " ORDER BY held_on, id"
    )
    fault_totals: Counter[str] = Counter()
    recommendations: Counter[str] = Counter()
    # taster -> list of (own total - panel mean) over closed samples
    deviations: dict[str, list[float]] = {}
    lot_history: list[dict[str, Any]] = []
    wanted_lot = get_lot(store, args.lot) if args.lot else None
    for session in closed:
        for sample in _samples(store, int(session["id"])):
            scores = _scores(store, int(sample["id"]))
            view = consensus(scores)
            recommendations[str(view["recommendation"])] += 1
            for fault, count in dict(view["faults"]).items():
                fault_totals[fault] += int(count)
            if scores:
                mean = statistics.fmean([_total(r) for r in scores])
                for row in scores:
                    deviations.setdefault(str(row["taster"]), []).append(
                        _total(row) - mean
                    )
            if (
                wanted_lot is not None
                and sample["lot_id"] is not None
                and int(sample["lot_id"]) == int(wanted_lot["id"])
            ):
                lot_history.append(
                    {
                        "session_code": session["code"],
                        "held_on": session["held_on"],
                        "purpose": session["purpose"],
                        "blind_code": sample["blind_code"],
                        "mean": view["mean"],
                        "recommendation": view["recommendation"],
                    }
                )
    calibration = []
    for taster, values in sorted(deviations.items()):
        mean_dev = round(statistics.fmean(values), 1)
        calibration.append(
            {
                "taster": taster,
                "cards": len(values),
                "mean_deviation": mean_dev,
                "flag": (
                    "lenient"
                    if mean_dev > CALIBRATION_BAND
                    else "harsh"
                    if mean_dev < -CALIBRATION_BAND
                    else None
                ),
            }
        )
    result: dict[str, Any] = {
        "closed_sessions": len(closed),
        "recommendations": dict(sorted(recommendations.items())),
        "fault_calls": dict(sorted(fault_totals.items())),
        "taster_calibration": calibration,
    }
    if wanted_lot is not None:
        result["lot"] = {
            "code": wanted_lot["code"],
            "name": wanted_lot["name"],
            "history": lot_history,
            "latest_mean": lot_history[-1]["mean"] if lot_history else None,
            "mean_delta": (
                round(float(lot_history[-1]["mean"]) - float(lot_history[0]["mean"]), 1)
                if len(lot_history) > 1
                else None
            ),
            "ready_share_pct": percent(
                sum(1 for h in lot_history if h["recommendation"] == "ready"),
                len(lot_history),
            ),
        }
    return result


def register(sub: argparse._SubParsersAction[Any]) -> None:
    sen = sub.add_parser("sensory", help="blind sensory panels").add_subparsers(
        dest="sensory_command", required=True
    )
    p = sen.add_parser("add", help="plan a sensory session")
    p.add_argument("code")
    p.add_argument("--on", required=True, help="YYYY-MM-DD")
    p.add_argument("--purpose", default="quality", choices=PURPOSES)
    p.add_argument("--min-tasters", type=int, default=3)
    p.add_argument("--location")
    p.add_argument("--notes")
    p.set_defaults(handler=add_session)
    p = sen.add_parser("sample", help="add a blind sample (planned only)")
    p.add_argument("session")
    p.add_argument("--lot", help="wine lot code or id")
    p.add_argument("--benchmark", help="external benchmark wine name")
    p.add_argument("--blind-code")
    p.add_argument("--position", type=int)
    p.add_argument("--notes")
    p.set_defaults(handler=add_sample)
    for name, target in (
        ("open", "open"),
        ("close", "closed"),
        ("cancel", "cancelled"),
    ):
        p = sen.add_parser(name, help=f"move a session to {target}")
        p.add_argument("session")
        p.set_defaults(handler=lambda s, a, t=target: _set_status(s, a, t))
    p = sen.add_parser("score", help="score a sample (open only)")
    p.add_argument("session")
    p.add_argument("blind_code")
    p.add_argument("--taster", required=True)
    for name, cap in COMPONENT_CAPS.items():
        p.add_argument(f"--{name}", type=int, required=True, help=f"0-{cap}")
    p.add_argument("--faults", help="comma-separated fault names")
    p.add_argument("--verdict", default="hold", choices=VERDICTS)
    p.add_argument("--notes")
    p.set_defaults(handler=add_score)
    p = sen.add_parser("reveal", help="reveal blind codes (closed only)")
    p.add_argument("session")
    p.set_defaults(handler=reveal)
    p = sen.add_parser("list", help="list sensory sessions")
    p.add_argument("--status", choices=SESSION_STATUSES)
    p.add_argument("--purpose", choices=PURPOSES)
    p.set_defaults(handler=list_sessions)
    p = sen.add_parser("show", help="show a session, samples and consensus")
    p.add_argument("session")
    p.set_defaults(handler=show_session)
    p = sen.add_parser("report", help="faults, calibration and lot history")
    p.add_argument("--lot", help="wine lot code or id")
    p.set_defaults(handler=report)
