"""Residues: pesticide residue testing against market MRLs.

A spray diary says what was applied and when the withholding
period ends; it does not prove what is actually in the fruit or
the finished wine. Export markets each publish maximum residue
limits (MRLs) per analyte, and they differ -- a lot that is legal
at home can fail abroad, and a "not detected" result only means
something when the lab's detection limit sits below the MRL it is
being judged against. This module keeps that evidence chain:

* Limits are dated: an MRL row carries the market, analyte,
  commodity (grapes or wine), the limit in mg/kg and the date it
  takes effect, so a sample is always judged against the limit
  in force on the day it was taken, never against today's table
  retroactively.
* Samples are physical things with a lifecycle -- submitted to
  the lab, received, reported, or voided with a reason before
  reporting. A sample names its block or its wine and vintage,
  so a failure can be traced back to the rows it came from.
* Results are per analyte: a measured value in mg/kg, or not
  detected, always with the lab's limit of detection (LOD) and
  limit of quantification (LOQ). A measured value below the LOQ
  is an estimate, and the record says so rather than dressing it
  up as a precise number.
* Assessment is arithmetic, per market: measured against MRL is
  a pass or a fail with the margin spelled out; not detected is
  a pass only when the LOD is at or under the MRL, otherwise
  the honest verdict is inconclusive -- the test could not have
  seen a breach. An analyte with no limit in that market is
  reported as no-limit, never silently passed.
* The report surfaces what needs action: samples sitting at the
  lab unreported, analytes failing in any market, and results
  no market limit covers.
"""

from __future__ import annotations

import argparse
import sqlite3
from datetime import date
from typing import Any

from caskly.common import entity_auditor, get_block, insert_row, on_date, resolve_ref
from caskly.errors import TransitionError, ValidationError, conflict_or_validation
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

COMMODITIES = ("grapes", "wine")
SAMPLE_STATUSES = ("submitted", "received", "reported", "void")
VERDICTS = ("pass", "fail", "inconclusive", "no-limit")
STALE_DAYS = 14

_audit = entity_auditor("residue")


def _check(condition: bool, message: str) -> None:
    if not condition:
        raise ValidationError(message)


def _milli(value: str, field: str) -> int:
    """Parse an mg/kg decimal into integer milli-mg/kg."""
    return parse_scaled(value, field, 1000, minimum=0, maximum=1_000_000)


def _mg(milli: int | None) -> str | None:
    return None if milli is None else format_scaled(milli, 1000)


def verdict(measured_milli: int | None, lod_milli: int, mrl_milli: int | None) -> str:
    """Judge one analyte result against one market limit.

    Pure integer arithmetic so the policy unit-tests without a
    database. ``measured_milli`` is None for not detected: that
    passes only when the lab could have seen a breach, i.e. its
    detection limit is at or under the MRL. A missing limit is
    its own verdict, never a pass.
    """
    if mrl_milli is None:
        return "no-limit"
    if measured_milli is None:
        return "pass" if lod_milli <= mrl_milli else "inconclusive"
    return "pass" if measured_milli <= mrl_milli else "fail"


def get_limit(store: Store, ref: str) -> sqlite3.Row:
    return resolve_ref(store, "SELECT * FROM residue_limits", ref, "residue limit")


def get_sample(store: Store, ref: str) -> sqlite3.Row:
    return resolve_ref(
        store,
        "SELECT s.*, b.code AS block_code FROM residue_samples s"
        " LEFT JOIN blocks b ON b.id = s.block_id",
        ref,
        "residue sample",
        key="s.code",
    )


def _results(store: Store, sample_id: int) -> list[sqlite3.Row]:
    return store.all(
        "SELECT * FROM residue_results WHERE sample_id = ? ORDER BY analyte",
        (sample_id,),
    )


def _applicable_limit(
    store: Store, market: str, analyte: str, commodity: str, sampled_on: str
) -> sqlite3.Row | None:
    """The limit in force for a market/analyte on the sample date."""
    return store.one(
        "SELECT * FROM residue_limits WHERE market = ? COLLATE NOCASE"
        " AND analyte = ? COLLATE NOCASE AND commodity = ?"
        " AND effective_from <= ?"
        " ORDER BY effective_from DESC, id DESC LIMIT 1",
        (market, analyte, commodity, sampled_on),
    )


def limit_view(row: sqlite3.Row) -> dict[str, Any]:
    data = row_dict(row) or {}
    data["mrl_mg_kg"] = _mg(int(data.pop("mrl_milli")))
    return data


def result_view(row: sqlite3.Row) -> dict[str, Any]:
    data = row_dict(row) or {}
    measured = data.pop("measured_milli")
    data["measured_mg_kg"] = _mg(measured)
    data["detected"] = measured is not None
    data["lod_mg_kg"] = _mg(int(data.pop("lod_milli")))
    data["loq_mg_kg"] = _mg(int(data.pop("loq_milli")))
    data["estimated"] = measured is not None and int(measured) < int(row["loq_milli"])
    return data


def sample_view(
    store: Store, row: sqlite3.Row, as_of: date | None = None
) -> dict[str, Any]:
    today = as_of or date.today()
    data = row_dict(row) or {}
    results = _results(store, int(row["id"]))
    data["results"] = len(results)
    data["detected"] = sum(1 for r in results if r["measured_milli"] is not None)
    flags: list[str] = []
    if row["status"] in ("submitted", "received"):
        age = (today - parse_date(str(row["sampled_on"]))).days
        if age > STALE_DAYS:
            flags.append("unreported-stale")
    if row["status"] == "reported" and not results:
        flags.append("reported-without-results")
    data["flags"] = flags
    return data


def add_limit(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    code = require_code(args.code)
    mrl = _milli(args.mrl, "mrl")
    _check(mrl > 0, "mrl must be positive; a zero limit is a ban, record it as one")
    effective = parse_date(args.effective_from, "effective-from")
    with store.write(args.actor):
        try:
            limit_id = insert_row(
                store,
                "residue_limits",
                code=code,
                market=require_text(args.market, "market"),
                analyte=require_text(args.analyte, "analyte"),
                commodity=require_choice(args.commodity, "commodity", COMMODITIES),
                mrl_milli=mrl,
                effective_from=effective.isoformat(),
                source=optional_text(args.source),
                notes=optional_text(args.notes),
                created_at=now_iso(),
            )
        except sqlite3.IntegrityError as exc:
            raise conflict_or_validation(
                exc, f"residue limit {code} already exists"
            ) from exc
        _audit(
            store,
            args.actor,
            "limit-add",
            "residue_limits",
            limit_id,
            code=code,
            market=args.market,
            analyte=args.analyte,
            mrl_mg_kg=_mg(mrl),
        )
    return {"limit": limit_view(get_limit(store, code))}


def list_limits(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    sql = "SELECT * FROM residue_limits WHERE 1 = 1"
    params: list[Any] = []
    if args.market:
        sql += " AND market = ? COLLATE NOCASE"
        params.append(args.market)
    if args.analyte:
        sql += " AND analyte = ? COLLATE NOCASE"
        params.append(args.analyte)
    if args.commodity:
        sql += " AND commodity = ?"
        params.append(require_choice(args.commodity, "commodity", COMMODITIES))
    rows = store.all(sql + " ORDER BY market, analyte, effective_from", tuple(params))
    return {"limits": [limit_view(row) for row in rows]}


def add_sample(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    code = require_code(args.code)
    commodity = require_choice(args.commodity, "commodity", COMMODITIES)
    block_id = None
    if args.block:
        block_id = int(get_block(store, args.block)["id"])
    wine = optional_text(args.wine)
    _check(
        block_id is not None or bool(wine),
        "a sample names its block or its wine; an orphan result proves nothing",
    )
    vintage = None
    if args.vintage:
        vintage = parse_scaled(args.vintage, "vintage", 1, minimum=1900, maximum=2100)
    sampled_on = on_date(args)
    with store.write(args.actor):
        try:
            sample_id = insert_row(
                store,
                "residue_samples",
                code=code,
                commodity=commodity,
                block_id=block_id,
                wine=wine,
                vintage=vintage,
                sampled_on=sampled_on.isoformat(),
                lab=require_text(args.lab, "lab"),
                notes=optional_text(args.notes),
                created_at=now_iso(),
            )
        except sqlite3.IntegrityError as exc:
            raise conflict_or_validation(
                exc, f"residue sample {code} already exists"
            ) from exc
        _audit(
            store,
            args.actor,
            "sample-add",
            "residue_samples",
            sample_id,
            code=code,
            commodity=commodity,
            lab=args.lab,
        )
    return {"sample": sample_view(store, get_sample(store, code), sampled_on)}


def _move_sample(
    store: Store, args: argparse.Namespace, allowed: tuple[str, ...], target: str
) -> dict[str, Any]:
    row = get_sample(store, args.code)
    if row["status"] not in allowed:
        raise TransitionError(
            f"sample {row['code']} is {row['status']};"
            f" only {' or '.join(allowed)} moves to {target}"
        )
    with store.write(args.actor):
        store.conn.execute(
            "UPDATE residue_samples SET status = ? WHERE id = ?",
            (target, int(row["id"])),
        )
        _audit(
            store,
            args.actor,
            target,
            "residue_samples",
            int(row["id"]),
            code=row["code"],
            reason=optional_text(getattr(args, "reason", None)),
        )
    return {"sample": sample_view(store, get_sample(store, args.code), on_date(args))}


def receive_sample(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    return _move_sample(store, args, ("submitted",), "received")


def void_sample(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    require_text(args.reason, "reason")
    return _move_sample(store, args, ("submitted", "received"), "void")


def record_result(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    row = get_sample(store, args.code)
    if row["status"] not in ("submitted", "received", "reported"):
        raise TransitionError(
            f"sample {row['code']} is {row['status']};"
            " a void sample takes no results"
        )
    analyte = require_text(args.analyte, "analyte")
    lod = _milli(args.lod, "lod")
    loq = _milli(args.loq, "loq")
    _check(lod > 0, "lod must be positive; no lab detects nothing")
    _check(loq >= lod, "loq sits below lod; quantification cannot beat detection")
    measured: int | None = None
    if args.not_detected:
        _check(
            not args.measured,
            "give a measured value or --not-detected, not both",
        )
    else:
        _check(bool(args.measured), "give --measured or --not-detected")
        measured = _milli(str(args.measured), "measured")
        _check(
            measured >= lod,
            "a measured value below the lod is not detected, record it so",
        )
    reported_on = on_date(args)
    _check(
        reported_on >= parse_date(str(row["sampled_on"])),
        "reported-on precedes the sample date",
    )
    with store.write(args.actor):
        try:
            result_id = insert_row(
                store,
                "residue_results",
                sample_id=int(row["id"]),
                analyte=analyte,
                measured_milli=measured,
                lod_milli=lod,
                loq_milli=loq,
                reported_on=reported_on.isoformat(),
                created_at=now_iso(),
            )
        except sqlite3.IntegrityError as exc:
            raise conflict_or_validation(
                exc,
                f"sample {row['code']} already has a {analyte} result;"
                " a retest is a new sample",
            ) from exc
        store.conn.execute(
            "UPDATE residue_samples SET status = 'reported' WHERE id = ?",
            (int(row["id"]),),
        )
        _audit(
            store,
            args.actor,
            "result",
            "residue_samples",
            int(row["id"]),
            code=row["code"],
            analyte=analyte,
            measured_mg_kg=_mg(measured),
        )
    result = store.one("SELECT * FROM residue_results WHERE id = ?", (result_id,))
    return {
        "sample": sample_view(store, get_sample(store, args.code), reported_on),
        "result": result_view(result) if result else None,
    }


def assess(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    row = get_sample(store, args.code)
    market = require_text(args.market, "market")
    lines: list[dict[str, Any]] = []
    for result in _results(store, int(row["id"])):
        limit = _applicable_limit(
            store,
            market,
            str(result["analyte"]),
            str(row["commodity"]),
            str(row["sampled_on"]),
        )
        mrl = int(limit["mrl_milli"]) if limit else None
        measured = result["measured_milli"]
        line = result_view(result)
        line["market"] = market
        line["mrl_mg_kg"] = _mg(mrl)
        line["limit_code"] = limit["code"] if limit else None
        line["verdict"] = verdict(
            int(measured) if measured is not None else None,
            int(result["lod_milli"]),
            mrl,
        )
        line["of_mrl_pct"] = (
            percent(int(measured), mrl) if measured is not None and mrl else None
        )
        lines.append(line)
    verdicts = [str(line["verdict"]) for line in lines]
    if not lines:
        overall = "incomplete"
    elif "fail" in verdicts:
        overall = "non-compliant"
    elif "inconclusive" in verdicts or "no-limit" in verdicts:
        overall = "inconclusive"
    else:
        overall = "compliant"
    return {
        "sample": sample_view(store, row),
        "market": market,
        "overall": overall,
        "lines": lines,
    }


def list_samples(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    sql = (
        "SELECT s.*, b.code AS block_code FROM residue_samples s"
        " LEFT JOIN blocks b ON b.id = s.block_id WHERE 1 = 1"
    )
    params: list[Any] = []
    if args.status:
        sql += " AND s.status = ?"
        params.append(require_choice(args.status, "status", SAMPLE_STATUSES))
    if args.commodity:
        sql += " AND s.commodity = ?"
        params.append(require_choice(args.commodity, "commodity", COMMODITIES))
    as_of = parse_date(args.as_of, "as-of") if args.as_of else date.today()
    rows = store.all(sql + " ORDER BY s.sampled_on, s.code", tuple(params))
    return {"samples": [sample_view(store, row, as_of) for row in rows]}


def show_sample(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    row = get_sample(store, args.code)
    as_of = parse_date(args.as_of, "as-of") if args.as_of else date.today()
    return {
        "sample": sample_view(store, row, as_of),
        "results": [result_view(r) for r in _results(store, int(row["id"]))],
    }


def kinds(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    markets = store.all("SELECT DISTINCT market FROM residue_limits ORDER BY market")
    analytes = store.all("SELECT DISTINCT analyte FROM residue_limits ORDER BY analyte")
    return {
        "commodities": list(COMMODITIES),
        "sample_statuses": list(SAMPLE_STATUSES),
        "verdicts": list(VERDICTS),
        "markets": [str(r["market"]) for r in markets],
        "analytes": [str(r["analyte"]) for r in analytes],
    }


def report(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    as_of = parse_date(args.as_of, "as-of") if args.as_of else date.today()
    rows = store.all(
        "SELECT s.*, b.code AS block_code FROM residue_samples s"
        " LEFT JOIN blocks b ON b.id = s.block_id"
        " ORDER BY s.sampled_on, s.code"
    )
    views = [sample_view(store, row, as_of) for row in rows]
    markets = [
        str(r["market"])
        for r in store.all("SELECT DISTINCT market FROM residue_limits ORDER BY market")
    ]
    failures: list[dict[str, Any]] = []
    uncovered: list[dict[str, Any]] = []
    for row in rows:
        if row["status"] != "reported":
            continue
        for result in _results(store, int(row["id"])):
            covered = False
            for market in markets:
                limit = _applicable_limit(
                    store,
                    market,
                    str(result["analyte"]),
                    str(row["commodity"]),
                    str(row["sampled_on"]),
                )
                if limit is None:
                    continue
                covered = True
                measured = result["measured_milli"]
                if (
                    verdict(
                        int(measured) if measured is not None else None,
                        int(result["lod_milli"]),
                        int(limit["mrl_milli"]),
                    )
                    == "fail"
                ):
                    failures.append(
                        {
                            "sample": row["code"],
                            "analyte": result["analyte"],
                            "market": market,
                            "measured_mg_kg": _mg(
                                int(measured) if measured is not None else None
                            ),
                            "mrl_mg_kg": _mg(int(limit["mrl_milli"])),
                        }
                    )
            if not covered:
                uncovered.append({"sample": row["code"], "analyte": result["analyte"]})
    return {
        "as_of": as_of.isoformat(),
        "samples": len(views),
        **{s: sum(1 for v in views if v["status"] == s) for s in SAMPLE_STATUSES},
        "markets": markets,
        "failures": failures,
        "uncovered_results": uncovered,
        "flagged": [v for v in views if v["flags"]],
    }


def register(sub: argparse._SubParsersAction[Any]) -> None:
    top = sub.add_parser(
        "residue", help="residue testing: market MRLs, samples, verdicts"
    ).add_subparsers(dest="residue_command", required=True)
    p = top.add_parser("limit-add", help="record a dated market MRL")
    p.add_argument("code")
    p.add_argument("--market", required=True)
    p.add_argument("--analyte", required=True)
    p.add_argument("--commodity", required=True, choices=COMMODITIES)
    p.add_argument("--mrl", required=True, help="limit in mg/kg")
    p.add_argument("--effective-from", required=True)
    p.add_argument("--source")
    p.add_argument("--notes")
    p.set_defaults(handler=add_limit)
    p = top.add_parser("limit-list", help="list market MRLs")
    p.add_argument("--market")
    p.add_argument("--analyte")
    p.add_argument("--commodity", choices=COMMODITIES)
    p.set_defaults(handler=list_limits)
    p = top.add_parser("sample-add", help="submit a sample to the lab")
    p.add_argument("code")
    p.add_argument("--commodity", required=True, choices=COMMODITIES)
    p.add_argument("--block", help="block code the sample came from")
    p.add_argument("--wine")
    p.add_argument("--vintage")
    p.add_argument("--lab", required=True)
    p.add_argument("--on", help="sampled YYYY-MM-DD")
    p.add_argument("--notes")
    p.set_defaults(handler=add_sample)
    p = top.add_parser("receive", help="the lab received the sample")
    p.add_argument("code")
    p.add_argument("--on")
    p.set_defaults(handler=receive_sample)
    p = top.add_parser("void", help="void a sample before reporting")
    p.add_argument("code")
    p.add_argument("--reason", required=True)
    p.add_argument("--on")
    p.set_defaults(handler=void_sample)
    p = top.add_parser("result", help="record one analyte result")
    p.add_argument("code")
    p.add_argument("--analyte", required=True)
    p.add_argument("--measured", help="measured mg/kg")
    p.add_argument("--not-detected", action="store_true")
    p.add_argument("--lod", required=True, help="limit of detection mg/kg")
    p.add_argument("--loq", required=True, help="limit of quantification mg/kg")
    p.add_argument("--on", help="reported YYYY-MM-DD")
    p.set_defaults(handler=record_result)
    p = top.add_parser("assess", help="judge a sample against one market")
    p.add_argument("code")
    p.add_argument("--market", required=True)
    p.set_defaults(handler=assess)
    p = top.add_parser("list", help="list residue samples")
    p.add_argument("--status", choices=SAMPLE_STATUSES)
    p.add_argument("--commodity", choices=COMMODITIES)
    p.add_argument("--as-of")
    p.set_defaults(handler=list_samples)
    p = top.add_parser("show", help="one sample with its results")
    p.add_argument("code")
    p.add_argument("--as-of")
    p.set_defaults(handler=show_sample)
    p = top.add_parser("kinds", help="commodities, verdicts, markets")
    p.set_defaults(handler=kinds)
    p = top.add_parser("report", help="failures, uncovered results, stale samples")
    p.add_argument("--as-of")
    p.set_defaults(handler=report)
