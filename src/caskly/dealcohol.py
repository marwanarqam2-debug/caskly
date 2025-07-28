"""Dealcoholisation: taking alcohol out without lying about it.

Low- and no-alcohol wine is made, not born: a finished wine is
stripped of ethanol by reverse osmosis, vacuum distillation or
spinning cone, and every pass costs volume and aroma. This
module records the stripping and holds the label to it:

* A run starts from a real cellar lot that is ageing or ready,
  with the volume drawn no more than the lot holds, the source
  alcohol measured, a target alcohol, and the claim the bottle
  will carry. House naming bands, stated plainly: alcohol-free
  at or under 0.50%, low-alcohol at or under 1.20%,
  reduced-alcohol at or under 8.50% and at least 30% below the
  source, partial for anything else below the source. A target
  outside its claim band is refused at registration, because
  planning to miss the name is planning a different product.
* Each pass records alcohol after, volume after and the stream
  taken off (permeate for reverse osmosis, distillate for the
  thermal methods). Alcohol must fall every pass, by no more
  than the method can honestly take in one pass -- reverse
  osmosis 2.50 points, spinning cone 5.00, vacuum distillation
  6.00 -- and the volume loss per pass is capped by method too,
  because wine does not vanish without a stream to show for it.
  The stream taken off must roughly account for the volume
  lost: permeate and distillate are measured, not assumed.
* Reverse osmosis leaves a permeate that must be accounted
  for at finishing -- distilled, blended back into other wine,
  or discarded -- and spinning cone exists to recover aroma,
  so a cone run finishing under 50% aroma recovery needs an
  override explaining what the cone was for.
* Finishing checks the arithmetic closes: achieved alcohol
  within 0.20 points of the last pass, achieved alcohol inside
  the claim band, total volume loss inside the method ceiling,
  and the label alcohol within 0.50 points of the achieved --
  the tolerance a drinker is owed. Ethanol removed and the
  reduction percentage are derived, never typed in.
* State is derived per run -- passes, points removed, volume
  loss, ethanol litres out, distance to target -- and the
  report rolls running and finished runs by method and claim.
"""

from __future__ import annotations

import argparse
import sqlite3
from datetime import date
from typing import Any

from caskly.cellar import get_lot
from caskly.common import entity_auditor, on_date, resolve_ref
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

RUN_STATUSES = ("running", "finished", "discarded")
METHODS = ("reverse_osmosis", "vacuum_distillation", "spinning_cone")
CLAIMS = ("alcohol_free", "low_alcohol", "reduced_alcohol", "partial")
# Claim ceiling, centi-percent ABV. Partial has no ceiling beyond
# sitting below the source.
CLAIM_CEILING_CENTI: dict[str, int | None] = {
    "alcohol_free": 50,
    "low_alcohol": 120,
    "reduced_alcohol": 850,
    "partial": None,
}
REDUCED_MIN_REDUCTION_PCT = 30
# Most ABV points one pass of each method may remove, centi.
MAX_PASS_REMOVAL_CENTI: dict[str, int] = {
    "reverse_osmosis": 250,
    "spinning_cone": 500,
    "vacuum_distillation": 600,
}
# Volume loss ceilings, percent of the volume entering the pass
# (per pass) and of the original input (whole run).
MAX_PASS_LOSS_PCT: dict[str, int] = {
    "reverse_osmosis": 15,
    "spinning_cone": 12,
    "vacuum_distillation": 10,
}
MAX_TOTAL_LOSS_PCT: dict[str, int] = {
    "reverse_osmosis": 25,
    "spinning_cone": 22,
    "vacuum_distillation": 20,
}
# The stream taken off must account for the volume lost within
# this share of the volume entering the pass, percent.
STREAM_TOLERANCE_PCT = 2
PERMEATE_DISPOSITIONS = ("distilled", "blended_back", "discarded")
AROMA_RECOVERY_FLOOR_PCT = 50
ACHIEVED_TOLERANCE_CENTI = 20
LABEL_TOLERANCE_CENTI = 50
SOURCE_ABV_MIN_CENTI = 500  # under 5% there is little to take out

_audit = entity_auditor("dealcohol")


def _centi(
    value: str | None, field: str, *, minimum: int = 0, maximum: int
) -> int | None:
    if value is None:
        return None
    return parse_scaled(value, field, 100, minimum=minimum, maximum=maximum)


def get_run(store: Store, ref: str) -> sqlite3.Row:
    return resolve_ref(
        store,
        "SELECT r.*, l.code AS lot_code, l.status AS lot_status"
        " FROM dealcohol_runs r JOIN wine_lots l ON l.id = r.lot_id",
        ref,
        "dealcoholisation run",
        key="r.code",
    )


def _passes(store: Store, run_id: int) -> list[sqlite3.Row]:
    return store.all(
        "SELECT * FROM dealcohol_passes WHERE run_id = ?" " ORDER BY pass_no",
        (run_id,),
    )


def _claim_holds(claim: str, abv_centi: int, source_centi: int) -> bool:
    ceiling = CLAIM_CEILING_CENTI[claim]
    if ceiling is not None and abv_centi > ceiling:
        return False
    if claim == "reduced_alcohol":
        return (source_centi - abv_centi) * 100 >= (
            source_centi * REDUCED_MIN_REDUCTION_PCT
        )
    return abv_centi < source_centi


def _current_abv(store: Store, row: sqlite3.Row) -> int:
    passes = _passes(store, int(row["id"]))
    return (
        int(passes[-1]["abv_after_centi"]) if passes else int(row["source_abv_centi"])
    )


def _current_ml(store: Store, row: sqlite3.Row) -> int:
    passes = _passes(store, int(row["id"]))
    return int(passes[-1]["volume_after_ml"]) if passes else int(row["input_ml"])


def run_state(store: Store, row: sqlite3.Row) -> dict[str, Any]:
    passes = _passes(store, int(row["id"]))
    source = int(row["source_abv_centi"])
    input_ml = int(row["input_ml"])
    current_abv = int(passes[-1]["abv_after_centi"]) if passes else source
    current_ml = int(passes[-1]["volume_after_ml"]) if passes else input_ml
    achieved = row["achieved_abv_centi"]
    final_ml = row["final_ml"]
    ethanol_out_ml = (input_ml * source - current_ml * current_abv) // 10000
    return {
        "passes": len(passes),
        "current_abv_pct": format_scaled(current_abv, 100),
        "current_volume_l": format_scaled(current_ml, 1000),
        "points_removed": format_scaled(source - current_abv, 100),
        "reduction_pct": percent(source - current_abv, source),
        "volume_loss_pct": percent(input_ml - current_ml, input_ml),
        "ethanol_removed_l": format_scaled(ethanol_out_ml, 1000),
        "distance_to_target_points": format_scaled(
            current_abv - int(row["target_abv_centi"]), 100
        ),
        "claim_holds_now": _claim_holds(
            str(row["claim"]),
            int(achieved) if achieved is not None else current_abv,
            source,
        ),
        "final_volume_loss_pct": (
            None if final_ml is None else percent(input_ml - int(final_ml), input_ml)
        ),
    }


def run_view(store: Store, row: sqlite3.Row) -> dict[str, Any]:
    data = row_dict(row) or {}
    for field, label, scale in (
        ("input_ml", "input_l", 1000),
        ("source_abv_centi", "source_abv_pct", 100),
        ("target_abv_centi", "target_abv_pct", 100),
        ("achieved_abv_centi", "achieved_abv_pct", 100),
        ("label_abv_centi", "label_abv_pct", 100),
        ("final_ml", "final_l", 1000),
    ):
        value = data.pop(field)
        data[label] = None if value is None else format_scaled(int(value), scale)
    data.update(run_state(store, row))
    return data


def start(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    code = require_code(args.code)
    lot = get_lot(store, args.lot)
    if lot["status"] not in ("ageing", "ready"):
        raise TransitionError(
            f"lot {lot['code']} is {lot['status']}; dealcoholisation"
            " starts from finished wine, ageing or ready"
        )
    method = require_choice(args.method, "method", METHODS)
    claim = require_choice(args.claim, "claim", CLAIMS)
    source_abv = _centi(args.source_abv_pct, "source-abv-pct", minimum=1, maximum=2000)
    if source_abv is None:
        raise ValidationError("source-abv-pct is required")
    if source_abv < SOURCE_ABV_MIN_CENTI:
        raise ValidationError(
            f"source alcohol {format_scaled(source_abv, 100)}% is"
            " under 5%; there is little alcohol to take out and"
            " the run would be theatre"
        )
    target_abv = _centi(args.target_abv_pct, "target-abv-pct", maximum=2000)
    if target_abv is None:
        raise ValidationError("target-abv-pct is required")
    if target_abv >= source_abv:
        raise ValidationError(
            "target alcohol must sit below the source; a run that"
            " removes nothing is not dealcoholisation"
        )
    if not _claim_holds(claim, target_abv, source_abv):
        ceiling = CLAIM_CEILING_CENTI[claim]
        band = (
            "below the source"
            if ceiling is None
            else f"at or under {format_scaled(ceiling, 100)}%"
        )
        extra = (
            " and at least 30% under the source" if claim == "reduced_alcohol" else ""
        )
        raise ValidationError(
            f"a target of {format_scaled(target_abv, 100)}% does"
            f" not earn the {claim} claim ({band}{extra}); declare"
            " the claim the target actually reaches"
        )
    input_ml = parse_scaled(args.input_l, "input-l", 1000, minimum=1)
    if input_ml > int(lot["volume_ml"]):
        raise ValidationError(
            f"input {format_scaled(input_ml, 1000)} L exceeds lot"
            f" {lot['code']} at"
            f" {format_scaled(int(lot['volume_ml']), 1000)} L"
        )
    started_on = on_date(args)
    with store.write(args.actor):
        try:
            cur = store.conn.execute(
                "INSERT INTO dealcohol_runs (code, lot_id, method,"
                " claim, source_abv_centi, target_abv_centi,"
                " input_ml, started_on, notes, created_at)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    code,
                    int(lot["id"]),
                    method,
                    claim,
                    source_abv,
                    target_abv,
                    input_ml,
                    started_on.isoformat(),
                    optional_text(args.notes),
                    now_iso(),
                ),
            )
        except sqlite3.IntegrityError as exc:
            raise conflict_or_validation(
                exc, f"dealcoholisation run {code} already exists"
            ) from exc
        _audit(
            store,
            args.actor,
            "run.start",
            "dealcohol_runs",
            int(cur.lastrowid or 0),
            code=code,
            lot=lot["code"],
            method=method,
            claim=claim,
            source_abv_pct=format_scaled(source_abv, 100),
            target_abv_pct=format_scaled(target_abv, 100),
        )
    return {"run": run_view(store, get_run(store, code))}


def record_pass(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    row = get_run(store, args.code)
    if row["status"] != "running":
        raise TransitionError(f"run {row['code']} is {row['status']}, not running")
    passes = _passes(store, int(row["id"]))
    prev_abv = (
        int(passes[-1]["abv_after_centi"]) if passes else int(row["source_abv_centi"])
    )
    prev_ml = int(passes[-1]["volume_after_ml"]) if passes else int(row["input_ml"])
    abv_after = _centi(args.abv_after_pct, "abv-after-pct", maximum=2000)
    if abv_after is None:
        raise ValidationError("abv-after-pct is required")
    if abv_after >= prev_abv:
        raise ValidationError(
            f"alcohol went from {format_scaled(prev_abv, 100)}% to"
            f" {format_scaled(abv_after, 100)}%; a pass that does"
            " not remove alcohol is a pump-over with paperwork"
        )
    method = str(row["method"])
    removed = prev_abv - abv_after
    if removed > MAX_PASS_REMOVAL_CENTI[method]:
        raise ValidationError(
            f"one {method} pass removed"
            f" {format_scaled(removed, 100)} points; the method"
            f" honestly takes at most"
            f" {format_scaled(MAX_PASS_REMOVAL_CENTI[method], 100)}"
            " per pass -- run another pass or check the analysis"
        )
    volume_after = parse_scaled(args.volume_after_l, "volume-after-l", 1000, minimum=1)
    if volume_after > prev_ml:
        raise ValidationError(
            "volume grew across a pass; dealcoholisation takes"
            " streams off, it does not add wine"
        )
    loss_ml = prev_ml - volume_after
    if loss_ml * 100 > prev_ml * MAX_PASS_LOSS_PCT[method]:
        raise ValidationError(
            f"pass lost {percent(loss_ml, prev_ml)}% of its volume;"
            f" {method} loses at most {MAX_PASS_LOSS_PCT[method]}%"
            " a pass before the loss is the story"
        )
    stream_ml = parse_scaled(args.stream_l, "stream-l", 1000, minimum=0)
    if abs(stream_ml - loss_ml) * 100 > prev_ml * STREAM_TOLERANCE_PCT:
        raise ValidationError(
            f"volume lost {format_scaled(loss_ml, 1000)} L but the"
            f" stream taken off measures"
            f" {format_scaled(stream_ml, 1000)} L; permeate and"
            " distillate are measured, not assumed -- the two"
            " must account for each other"
        )
    pass_on = on_date(args)
    if pass_on < parse_date(str(row["started_on"])):
        raise ValidationError("a pass cannot predate the run")
    pass_no = len(passes) + 1
    with store.write(args.actor):
        store.conn.execute(
            "INSERT INTO dealcohol_passes (run_id, pass_no, pass_on,"
            " abv_after_centi, volume_after_ml, stream_ml, notes,"
            " created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (
                int(row["id"]),
                pass_no,
                pass_on.isoformat(),
                abv_after,
                volume_after,
                stream_ml,
                optional_text(args.notes),
                now_iso(),
            ),
        )
        _audit(
            store,
            args.actor,
            "run.pass",
            "dealcohol_runs",
            int(row["id"]),
            code=row["code"],
            pass_no=pass_no,
            abv_after_pct=format_scaled(abv_after, 100),
            points_removed=format_scaled(removed, 100),
        )
    return {"run": run_view(store, get_run(store, args.code))}


def finish(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    row = get_run(store, args.code)
    if row["status"] != "running":
        raise TransitionError(f"run {row['code']} is {row['status']}, not running")
    passes = _passes(store, int(row["id"]))
    if not passes:
        raise TransitionError(
            f"run {row['code']} has no passes; nothing was removed,"
            " so there is nothing to finish"
        )
    finished_on = on_date(args)
    override = optional_text(args.override)
    achieved = _centi(args.achieved_abv_pct, "achieved-abv-pct", maximum=2000)
    if achieved is None:
        raise ValidationError("achieved-abv-pct is required")
    last_abv = int(passes[-1]["abv_after_centi"])
    # The removal arithmetic must close; an override can drop
    # the claim, never reconcile two different analyses.
    if abs(achieved - last_abv) > ACHIEVED_TOLERANCE_CENTI:
        raise ValidationError(
            f"achieved alcohol {format_scaled(achieved, 100)}%"
            " disagrees with the last pass at"
            f" {format_scaled(last_abv, 100)}% by more than 0.20"
            " points; the removal arithmetic and the analysis"
            " must close -- re-measure before finishing"
        )
    claim = str(row["claim"])
    source = int(row["source_abv_centi"])
    if not _claim_holds(claim, achieved, source) and not override:
        raise ValidationError(
            f"achieved alcohol {format_scaled(achieved, 100)}%"
            f" does not earn the {claim} claim the run was"
            " registered under; finishing under that name needs"
            " an --override naming what it will be called instead"
        )
    final_ml = parse_scaled(args.final_l, "final-l", 1000, minimum=1)
    last_ml = int(passes[-1]["volume_after_ml"])
    if final_ml > last_ml:
        raise ValidationError(
            "final volume exceeds the last pass volume; finishing"
            " does not create wine"
        )
    method = str(row["method"])
    input_ml = int(row["input_ml"])
    if (input_ml - final_ml) * 100 > input_ml * MAX_TOTAL_LOSS_PCT[
        method
    ] and not override:
        raise ValidationError(
            f"the run lost {percent(input_ml - final_ml, input_ml)}%"
            f" of its input; {method} honestly loses at most"
            f" {MAX_TOTAL_LOSS_PCT[method]}% -- past that needs an"
            " --override"
        )
    label_abv = _centi(args.label_abv_pct, "label-abv-pct", maximum=2000)
    if label_abv is None:
        raise ValidationError("label-abv-pct is required")
    # The label tolerance is owed to the drinker; an override
    # can drop the claim, never the honest number.
    if abs(label_abv - achieved) > LABEL_TOLERANCE_CENTI:
        raise ValidationError(
            f"label alcohol {format_scaled(label_abv, 100)}% is"
            f" more than 0.50 points from the achieved"
            f" {format_scaled(achieved, 100)}%; the label owes"
            " the drinker closer than that"
        )
    disposition = (
        require_choice(
            args.permeate_disposition,
            "permeate-disposition",
            PERMEATE_DISPOSITIONS,
        )
        if args.permeate_disposition
        else None
    )
    if method == "reverse_osmosis" and disposition is None:
        raise ValidationError(
            "reverse osmosis leaves a permeate; record its"
            " disposition (distilled, blended_back or discarded)"
            " -- it does not evaporate from the paperwork"
        )
    aroma = (
        None
        if args.aroma_recovery_pct is None
        else parse_scaled(
            args.aroma_recovery_pct,
            "aroma-recovery-pct",
            1,
            minimum=0,
            maximum=100,
        )
    )
    if method == "spinning_cone" and aroma is None:
        raise ValidationError(
            "spinning cone exists to recover aroma; record" " aroma-recovery-pct"
        )
    if (
        method == "spinning_cone"
        and aroma is not None
        and aroma < AROMA_RECOVERY_FLOOR_PCT
        and not override
    ):
        raise ValidationError(
            f"aroma recovery {aroma}% is under the"
            f" {AROMA_RECOVERY_FLOOR_PCT}% floor; a cone run that"
            " loses the aroma anyway needs an --override"
            " explaining what the cone was for"
        )
    with store.write(args.actor):
        store.conn.execute(
            "UPDATE dealcohol_runs SET status = 'finished',"
            " finished_on = ?, achieved_abv_centi = ?,"
            " label_abv_centi = ?, final_ml = ?,"
            " permeate_disposition = ?, aroma_recovery_pct = ?,"
            " override_reason = ? WHERE id = ?",
            (
                finished_on.isoformat(),
                achieved,
                label_abv,
                final_ml,
                disposition,
                aroma,
                override or None,
                int(row["id"]),
            ),
        )
        _audit(
            store,
            args.actor,
            "run.finish",
            "dealcohol_runs",
            int(row["id"]),
            code=row["code"],
            achieved_abv_pct=format_scaled(achieved, 100),
            label_abv_pct=format_scaled(label_abv, 100),
            claim=claim,
            override=override or None,
        )
    return {"run": run_view(store, get_run(store, args.code))}


def discard(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    row = get_run(store, args.code)
    if row["status"] in ("finished", "discarded"):
        raise TransitionError(
            f"run {row['code']} is {row['status']}; it cannot be" " discarded as a run"
        )
    reason = require_text(args.reason, "reason")
    with store.write(args.actor):
        store.conn.execute(
            "UPDATE dealcohol_runs SET status = 'discarded',"
            " discard_reason = ? WHERE id = ?",
            (reason, int(row["id"])),
        )
        _audit(
            store,
            args.actor,
            "run.discard",
            "dealcohol_runs",
            int(row["id"]),
            code=row["code"],
            reason=reason,
        )
    return {"run": run_view(store, get_run(store, args.code))}


def list_runs(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    sql = (
        "SELECT r.*, l.code AS lot_code, l.status AS lot_status"
        " FROM dealcohol_runs r JOIN wine_lots l ON l.id = r.lot_id"
        " WHERE 1 = 1"
    )
    params: list[Any] = []
    if args.status:
        sql += " AND r.status = ?"
        params.append(require_choice(args.status, "status", RUN_STATUSES))
    if args.method:
        sql += " AND r.method = ?"
        params.append(require_choice(args.method, "method", METHODS))
    if args.claim:
        sql += " AND r.claim = ?"
        params.append(require_choice(args.claim, "claim", CLAIMS))
    rows = store.all(sql + " ORDER BY r.started_on DESC, r.id DESC", tuple(params))
    return {"runs": [run_view(store, row) for row in rows]}


def kinds(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    return {
        "claims": {
            claim: (
                None
                if CLAIM_CEILING_CENTI[claim] is None
                else format_scaled(int(CLAIM_CEILING_CENTI[claim] or 0), 100)
            )
            for claim in CLAIMS
        },
        "reduced_min_reduction_pct": REDUCED_MIN_REDUCTION_PCT,
        "methods": {
            method: {
                "max_pass_removal_points": format_scaled(
                    MAX_PASS_REMOVAL_CENTI[method], 100
                ),
                "max_pass_loss_pct": MAX_PASS_LOSS_PCT[method],
                "max_total_loss_pct": MAX_TOTAL_LOSS_PCT[method],
            }
            for method in METHODS
        },
        "permeate_dispositions": list(PERMEATE_DISPOSITIONS),
        "aroma_recovery_floor_pct": AROMA_RECOVERY_FLOOR_PCT,
        "achieved_tolerance_points": format_scaled(ACHIEVED_TOLERANCE_CENTI, 100),
        "label_tolerance_points": format_scaled(LABEL_TOLERANCE_CENTI, 100),
    }


def report(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    as_of = parse_date(args.as_of, "as-of") if args.as_of else date.today()
    rows = store.all(
        "SELECT r.*, l.code AS lot_code, l.status AS lot_status"
        " FROM dealcohol_runs r JOIN wine_lots l ON l.id = r.lot_id"
        " ORDER BY r.started_on, r.id"
    )
    views = [run_view(store, row) for row in rows]
    running = [v for v in views if v["status"] == "running"]
    finished = [v for v in views if v["status"] == "finished"]
    return {
        "as_of": as_of.isoformat(),
        "runs": len(views),
        "running": len(running),
        "finished": len(finished),
        "finished_by_claim": {
            claim: sum(1 for v in finished if v["claim"] == claim) for claim in CLAIMS
        },
        "finished_by_method": {
            method: sum(1 for v in finished if v["method"] == method)
            for method in METHODS
        },
        "ethanol_removed_l": format_scaled(
            sum(
                (
                    int(row["input_ml"]) * int(row["source_abv_centi"])
                    - _current_ml(store, row) * _current_abv(store, row)
                )
                // 10000
                for row in rows
            ),
            1000,
        ),
        "running_runs": running,
        "target_reached_unfinished": [
            view
            for row, view in zip(rows, views, strict=True)
            if view["status"] == "running"
            and _current_abv(store, row) <= int(row["target_abv_centi"])
        ],
    }


def register(sub: argparse._SubParsersAction[Any]) -> None:
    top = sub.add_parser(
        "dealcohol", help="dealcoholisation and low-alcohol wine"
    ).add_subparsers(dest="dealcohol_command", required=True)
    p = top.add_parser("start", help="start a dealcoholisation run")
    p.add_argument("code")
    p.add_argument("--lot", required=True)
    p.add_argument("--method", required=True, choices=METHODS)
    p.add_argument("--claim", required=True, choices=CLAIMS)
    p.add_argument("--source-abv-pct", required=True)
    p.add_argument("--target-abv-pct", required=True)
    p.add_argument("--input-l", required=True)
    p.add_argument("--on", help="started YYYY-MM-DD")
    p.add_argument("--notes")
    p.set_defaults(handler=start)
    p = top.add_parser("pass", help="record one removal pass")
    p.add_argument("code")
    p.add_argument("--abv-after-pct", required=True)
    p.add_argument("--volume-after-l", required=True)
    p.add_argument(
        "--stream-l", required=True, help="permeate/distillate taken off, litres"
    )
    p.add_argument("--on", help="pass YYYY-MM-DD")
    p.add_argument("--notes")
    p.set_defaults(handler=record_pass)
    p = top.add_parser("finish", help="finish against the claim")
    p.add_argument("code")
    p.add_argument("--achieved-abv-pct", required=True)
    p.add_argument("--label-abv-pct", required=True)
    p.add_argument("--final-l", required=True)
    p.add_argument("--permeate-disposition", choices=PERMEATE_DISPOSITIONS)
    p.add_argument("--aroma-recovery-pct")
    p.add_argument("--override", help="recorded reason for crossing a rule")
    p.add_argument("--on", help="finished YYYY-MM-DD")
    p.set_defaults(handler=finish)
    p = top.add_parser("discard", help="discard a run")
    p.add_argument("code")
    p.add_argument("--reason", required=True)
    p.set_defaults(handler=discard)
    p = top.add_parser("list", help="list dealcoholisation runs")
    p.add_argument("--status", choices=RUN_STATUSES)
    p.add_argument("--method", choices=METHODS)
    p.add_argument("--claim", choices=CLAIMS)
    p.set_defaults(handler=list_runs)
    p = top.add_parser("kinds", help="claim bands and method limits")
    p.set_defaults(handler=kinds)
    p = top.add_parser("report", help="runs by method and claim")
    p.add_argument("--as-of")
    p.set_defaults(handler=report)
