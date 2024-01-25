"""Winter pruning programmes and vine balance.

Pruning is the single most consequential pass of the dormant
season: the buds left on the vine set next year's crop, and the
wood taken off weighs the vine's vigour. This module plans one
programme per planting per season, records the passes that work
it, and weighs sample vines so balance is measured, not guessed.

* A programme names the training system (spur, cane, minimal,
  mechanical or mixed), the buds to retain per vine, how many of
  the planting's vines it covers and an optional budget. One
  programme per planting per season: a second plan for the same
  winter is a conflict, not a parallel truth. A removed planting
  cannot be pruned, and the target may not exceed the vines the
  planting actually holds.
* Passes carry the work: pre-pruning, the final prune, cane
  selection, tying down, wound protection, sucker removal. The
  first recorded pass moves a planned programme to in progress
  by itself. Final-prune vines accumulate against the target and
  may not pass it, so completion is arithmetic, not assertion.
  Tying down only makes sense where canes are laid down (cane or
  mixed systems; spur vines are not tied down), and wound
  protection protects fresh cuts, so it needs a recorded
  pre-prune or final prune before it. Every pass falls inside
  the dormant window, 1 September of the year before the season
  to 31 May of the season year -- a deliberately hemisphere-
  agnostic window wide enough for either winter, documented
  rather than clever. Crew size and hours give vines per
  crew-hour; actual cost gives cost per vine.
* Samples weigh what came off: mean pruning weight per vine,
  buds retained, cane count, and last harvest's yield per vine.
  From those come the balance readings: buds retained against
  the programme target, buds per gram of pruning wood, the
  Ravaz index (yield over pruning weight; under 4 over-vigorous,
  4 to 10 balanced, over 10 over-cropped) and a pruning-weight
  rating (under 0.30 kg weak, 0.30 to 0.80 kg balanced, over
  0.80 kg vigorous). A sample under ten vines is flagged
  undersized instead of being silently trusted.
* A programme completes only when recorded final-prune vines
  reach the target, or an override reason is recorded saying
  why not; abandoning needs a reason too. Complete and
  abandoned are terminal: no further passes, and samples stop
  at abandonment. Voiding a pass or sample corrects the record
  and every derived figure follows, but it never reopens a
  finished programme.
"""

from __future__ import annotations

import argparse
import sqlite3
from datetime import date
from typing import Any

from caskly.common import entity_auditor, get_planting, on_date
from caskly.errors import (
    ConflictError,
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

SYSTEMS = ("spur", "cane", "minimal", "mechanical", "mixed")
STATUSES = ("planned", "in_progress", "complete", "abandoned")
LIVE = ("planned", "in_progress")
PASS_KINDS = (
    "pre_prune",
    "final_prune",
    "cane_selection",
    "tying_down",
    "wound_protection",
    "sucker_removal",
    "other",
)
# Systems whose fruiting wood is laid down and tied.
TYING_SYSTEMS = ("cane", "mixed")
# Passes that cut wood and so leave wounds worth protecting.
CUTTING_KINDS = ("pre_prune", "final_prune")
# Ravaz index bands: yield kg / pruning-weight kg.
RAVAZ_BALANCED_MIN = 4.0
RAVAZ_BALANCED_MAX = 10.0
# Pruning-weight bands, centi-kg per vine (0.30 kg / 0.80 kg).
WEIGHT_WEAK_BELOW_CENTI = 30
WEIGHT_VIGOROUS_ABOVE_CENTI = 80
# Samples smaller than this are flagged, not trusted blindly.
SAMPLE_MIN_VINES = 10
# Report: in progress under this completion after 1 February of
# the season year counts as behind.
BEHIND_BELOW_PCT = 50.0

_audit = entity_auditor("pruning")


def season_window(season_year: int) -> tuple[date, date]:
    """Dormant-season window a pass date must fall inside.

    1 September of ``season_year - 1`` to 31 May of
    ``season_year``: wide enough for a northern or a southern
    winter, narrow enough to catch a pass dated in high summer
    or keyed into the wrong season.
    """
    return date(season_year - 1, 9, 1), date(season_year, 5, 31)


def ravaz_rating(ravaz_index: float) -> str:
    if ravaz_index < RAVAZ_BALANCED_MIN:
        return "over_vigorous"
    if ravaz_index > RAVAZ_BALANCED_MAX:
        return "over_cropped"
    return "balanced"


def pruning_weight_rating(weight_centi_kg: int) -> str:
    if weight_centi_kg < WEIGHT_WEAK_BELOW_CENTI:
        return "weak"
    if weight_centi_kg > WEIGHT_VIGOROUS_ABOVE_CENTI:
        return "vigorous"
    return "balanced"


def _money(value: str | None, field: str) -> int | None:
    if not value:
        return None
    cents = parse_money(value, field)
    if cents < 0:
        raise ValidationError(f"{field} must not be negative")
    return cents


def get_programme(store: Store, ref: str) -> sqlite3.Row:
    row = store.one(
        "SELECT p.*, pl.block_id, pl.vine_count AS planting_vines,"
        " pl.status AS planting_status, b.code AS block_code,"
        " v.name AS variety_name"
        " FROM pruning_programmes p"
        " JOIN plantings pl ON pl.id = p.planting_id"
        " JOIN blocks b ON b.id = pl.block_id"
        " JOIN varieties v ON v.id = pl.variety_id"
        " WHERE p.code = ? COLLATE NOCASE OR p.id = ?",
        (ref, int(ref) if ref.isdigit() else -1),
    )
    if row is None:
        raise NotFoundError(f"no pruning programme {ref!r}")
    return row


def get_pass(store: Store, ref: str) -> sqlite3.Row:
    row = store.one(
        "SELECT pa.*, p.code AS programme_code"
        " FROM pruning_passes pa"
        " JOIN pruning_programmes p ON p.id = pa.programme_id"
        " WHERE pa.code = ? COLLATE NOCASE OR pa.id = ?",
        (ref, int(ref) if ref.isdigit() else -1),
    )
    if row is None:
        raise NotFoundError(f"no pruning pass {ref!r}")
    return row


def get_sample(store: Store, ref: str) -> sqlite3.Row:
    row = store.one(
        "SELECT s.*, p.code AS programme_code,"
        " p.target_buds_per_vine"
        " FROM pruning_samples s"
        " JOIN pruning_programmes p ON p.id = s.programme_id"
        " WHERE s.code = ? COLLATE NOCASE OR s.id = ?",
        (ref, int(ref) if ref.isdigit() else -1),
    )
    if row is None:
        raise NotFoundError(f"no pruning sample {ref!r}")
    return row


def _final_prune_vines(store: Store, programme_id: int) -> int:
    return int(
        store.scalar(
            "SELECT COALESCE(SUM(vines_done), 0) FROM pruning_passes"
            " WHERE programme_id = ? AND kind = 'final_prune'"
            " AND status = 'recorded'",
            (programme_id,),
        )
        or 0
    )


def _spend_cents(store: Store, programme_id: int) -> int:
    return int(
        store.scalar(
            "SELECT COALESCE(SUM(actual_cost_cents), 0)"
            " FROM pruning_passes WHERE programme_id = ?"
            " AND status = 'recorded'",
            (programme_id,),
        )
        or 0
    )


def _latest_sample(store: Store, programme_id: int) -> sqlite3.Row | None:
    return store.one(
        "SELECT s.*, p.code AS programme_code,"
        " p.target_buds_per_vine"
        " FROM pruning_samples s"
        " JOIN pruning_programmes p ON p.id = s.programme_id"
        " WHERE s.programme_id = ? AND s.status = 'recorded'"
        " ORDER BY s.sampled_on DESC, s.id DESC LIMIT 1",
        (programme_id,),
    )


def sample_view(row: sqlite3.Row) -> dict[str, Any]:
    data = row_dict(row) or {}
    weight_centi = int(data.pop("pruning_weight_centi_kg_vine"))
    buds_x10 = int(data.pop("buds_retained_x10"))
    cane_x10 = data.pop("cane_count_x10")
    yield_centi = data.pop("yield_centi_kg_vine")
    target_buds = int(data["target_buds_per_vine"])
    data["pruning_weight_kg_vine"] = format_scaled(weight_centi, 100)
    data["buds_retained"] = format_scaled(buds_x10, 10)
    data["cane_count"] = None if cane_x10 is None else format_scaled(int(cane_x10), 10)
    data["yield_kg_vine"] = (
        None if yield_centi is None else format_scaled(int(yield_centi), 100)
    )
    # Buds actually left against the buds the programme aimed for.
    data["buds_delta_pct"] = round(
        (buds_x10 - target_buds * 10) * 100 / (target_buds * 10), 1
    )
    # Fruitfulness proxy: buds retained per gram of wood removed.
    # buds = buds_x10 / 10; grams = weight_centi * 10.
    data["buds_per_gram"] = round(buds_x10 / (weight_centi * 100), 3)
    if yield_centi is not None:
        ravaz = round(int(yield_centi) / weight_centi, 1)
        data["ravaz_index"] = ravaz
        data["ravaz_rating"] = ravaz_rating(ravaz)
    else:
        data["ravaz_index"] = None
        data["ravaz_rating"] = None
    data["pruning_weight_rating"] = pruning_weight_rating(weight_centi)
    undersized = int(data["vines_sampled"]) < SAMPLE_MIN_VINES
    data["undersized"] = undersized
    data["sample_adequacy"] = "undersized" if undersized else "adequate"
    return data


def pass_view(row: sqlite3.Row) -> dict[str, Any]:
    data = row_dict(row) or {}
    hours_centi = data.pop("hours_centi")
    actual = data.pop("actual_cost_cents")
    vines_done = int(data["vines_done"])
    crew = data.get("crew_size")
    data["hours"] = (
        None if hours_centi is None else format_scaled(int(hours_centi), 100)
    )
    data["actual_cost"] = None if actual is None else format_money(int(actual))
    if crew and hours_centi:
        # vines / (crew x hours); hours stored centi.
        data["vines_per_crew_hour"] = round(
            vines_done * 100 / (int(crew) * int(hours_centi)), 1
        )
    else:
        data["vines_per_crew_hour"] = None
    if actual is not None and vines_done:
        data["cost_per_vine"] = format_money(int(actual) // vines_done)
    else:
        data["cost_per_vine"] = None
    return data


def programme_view(store: Store, row: sqlite3.Row) -> dict[str, Any]:
    data = row_dict(row) or {}
    data.pop("block_id", None)
    budget = data.pop("budget_cents")
    programme_id = int(row["id"])
    target = int(data["target_vines"])
    final_vines = _final_prune_vines(store, programme_id)
    spend = _spend_cents(store, programme_id)
    data["budget"] = None if budget is None else format_money(int(budget))
    data["spend"] = format_money(spend)
    if budget is not None:
        data["budget_remaining"] = format_money(int(budget) - spend)
        data["budget_used_pct"] = percent(spend, int(budget)) if int(budget) else None
    else:
        data["budget_remaining"] = None
        data["budget_used_pct"] = None
    data["final_prune_vines"] = final_vines
    data["completion_pct"] = percent(final_vines, target)
    data["vines_remaining"] = max(0, target - final_vines)
    data["cost_per_pruned_vine"] = (
        format_money(spend // final_vines) if final_vines else None
    )
    window_start, window_end = season_window(int(data["season_year"]))
    data["window_start"] = window_start.isoformat()
    data["window_end"] = window_end.isoformat()
    by_kind: dict[str, dict[str, int]] = {}
    for kind_row in store.all(
        "SELECT kind, COUNT(*) AS passes,"
        " COALESCE(SUM(vines_done), 0) AS vines"
        " FROM pruning_passes WHERE programme_id = ?"
        " AND status = 'recorded' GROUP BY kind ORDER BY kind",
        (programme_id,),
    ):
        by_kind[str(kind_row["kind"])] = {
            "passes": int(kind_row["passes"]),
            "vines_done": int(kind_row["vines"]),
        }
    data["passes_by_kind"] = by_kind
    latest = _latest_sample(store, programme_id)
    data["latest_sample"] = None if latest is None else sample_view(latest)
    return data


def add_programme(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    code = require_code(args.code)
    planting = get_planting(
        store,
        require_int(
            int(args.planting) if str(args.planting).isdigit() else -1,
            "planting",
            minimum=1,
        ),
    )
    if planting["status"] == "removed":
        raise TransitionError(f"planting {planting['id']} is removed")
    system = require_choice(args.system, "system", SYSTEMS)
    season = (
        require_int(args.season, "season", minimum=1900, maximum=2100)
        if args.season is not None
        else on_date(args).year
    )
    target_buds = require_int(args.target_buds, "target-buds", minimum=1, maximum=200)
    held = int(planting["vine_count"])
    target_vines = (
        held
        if args.target_vines is None
        else require_int(args.target_vines, "target-vines", minimum=1)
    )
    if target_vines > held:
        raise ValidationError(
            f"target-vines {target_vines} exceeds the planting's" f" {held} vines"
        )
    existing = store.one(
        "SELECT code FROM pruning_programmes"
        " WHERE planting_id = ? AND season_year = ?",
        (int(planting["id"]), season),
    )
    if existing is not None:
        raise ConflictError(
            f"planting {planting['id']} already has pruning"
            f" programme {existing['code']} for season {season}"
        )
    budget = _money(args.budget, "budget")
    with store.write(args.actor):
        try:
            cur = store.conn.execute(
                "INSERT INTO pruning_programmes (code, planting_id,"
                " season_year, system, target_buds_per_vine,"
                " target_vines, budget_cents, notes, created_at)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    code,
                    int(planting["id"]),
                    season,
                    system,
                    target_buds,
                    target_vines,
                    budget,
                    optional_text(args.notes),
                    now_iso(),
                ),
            )
        except sqlite3.IntegrityError as exc:
            raise conflict_or_validation(
                exc, f"pruning programme {code} already exists"
            ) from exc
        _audit(
            store,
            args.actor,
            "programme.add",
            "pruning_programmes",
            int(cur.lastrowid or 0),
            code=code,
            planting=int(planting["id"]),
            block=planting["block_code"],
            variety=planting["variety_name"],
            season_year=season,
            system=system,
            target_buds_per_vine=target_buds,
            target_vines=target_vines,
        )
    return {"programme": programme_view(store, get_programme(store, code))}


def set_status(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    row = get_programme(store, args.code)
    target = require_choice(args.status, "status", STATUSES)
    current = str(row["status"])
    allowed: dict[str, tuple[str, ...]] = {
        "planned": ("in_progress", "complete", "abandoned"),
        "in_progress": ("complete", "abandoned"),
        "complete": (),
        "abandoned": (),
    }
    if target == current:
        raise TransitionError(f"programme {row['code']} is already {current}")
    if target not in allowed[current]:
        raise TransitionError(
            f"programme {row['code']} cannot go from {current}" f" to {target}"
        )
    override = optional_text(args.override_reason)
    if target == "complete" and not override:
        final_vines = _final_prune_vines(store, int(row["id"]))
        target_vines = int(row["target_vines"])
        if final_vines < target_vines:
            raise TransitionError(
                f"programme {row['code']} has final-pruned"
                f" {final_vines} of {target_vines} vines"
                f" ({percent(final_vines, target_vines)}%);"
                " finish the prune or use --override-reason"
            )
    if target == "abandoned" and not override:
        raise ValidationError("abandoning a programme needs --override-reason")
    with store.write(args.actor):
        store.conn.execute(
            "UPDATE pruning_programmes SET status = ?,"
            " status_reason = ? WHERE id = ?",
            (target, override, int(row["id"])),
        )
        _audit(
            store,
            args.actor,
            "programme.status",
            "pruning_programmes",
            int(row["id"]),
            code=row["code"],
            from_status=current,
            to_status=target,
            override_reason=override,
        )
    return {"programme": programme_view(store, get_programme(store, args.code))}


def list_programmes(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    sql = (
        "SELECT p.*, pl.block_id, pl.vine_count AS planting_vines,"
        " pl.status AS planting_status, b.code AS block_code,"
        " v.name AS variety_name"
        " FROM pruning_programmes p"
        " JOIN plantings pl ON pl.id = p.planting_id"
        " JOIN blocks b ON b.id = pl.block_id"
        " JOIN varieties v ON v.id = pl.variety_id WHERE 1 = 1"
    )
    params: list[Any] = []
    if args.planting:
        sql += " AND p.planting_id = ?"
        params.append(
            int(
                get_planting(
                    store,
                    require_int(
                        int(args.planting) if str(args.planting).isdigit() else -1,
                        "planting",
                        minimum=1,
                    ),
                )["id"]
            )
        )
    if args.season is not None:
        sql += " AND p.season_year = ?"
        params.append(require_int(args.season, "season", minimum=1900, maximum=2100))
    if args.system:
        sql += " AND p.system = ?"
        params.append(require_choice(args.system, "system", SYSTEMS))
    if args.status:
        sql += " AND p.status = ?"
        params.append(require_choice(args.status, "status", STATUSES))
    elif not args.include_finished:
        sql += " AND p.status IN ('planned', 'in_progress')"
    rows = store.all(sql + " ORDER BY p.season_year DESC, p.id DESC", tuple(params))
    return {"programmes": [programme_view(store, row) for row in rows]}


def show_programme(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    return {"programme": programme_view(store, get_programme(store, args.code))}


def add_pass(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    code = require_code(args.code)
    programme = get_programme(store, args.programme)
    kind = require_choice(args.kind, "kind", PASS_KINDS)
    if programme["status"] in ("complete", "abandoned"):
        raise TransitionError(
            f"programme {programme['code']} is {programme['status']};"
            " no further passes can be recorded"
        )
    pass_on = on_date(args)
    window_start, window_end = season_window(int(programme["season_year"]))
    if not window_start <= pass_on <= window_end:
        raise ValidationError(
            f"pass date {pass_on.isoformat()} is outside the"
            f" dormant window for season"
            f" {programme['season_year']} ({window_start.isoformat()}"
            f" to {window_end.isoformat()})"
        )
    vines_done = require_int(args.vines_done, "vines-done", minimum=0)
    if kind in CUTTING_KINDS and vines_done == 0:
        raise ValidationError(f"{kind} needs --vines-done above zero")
    if kind == "tying_down" and programme["system"] not in TYING_SYSTEMS:
        raise TransitionError(
            f"programme {programme['code']} is"
            f" {programme['system']}-pruned; only cane or mixed"
            " systems lay canes down to tie"
        )
    if kind == "wound_protection":
        cuts = int(
            store.scalar(
                "SELECT COUNT(*) FROM pruning_passes"
                " WHERE programme_id = ? AND status = 'recorded'"
                " AND kind IN ('pre_prune', 'final_prune')",
                (int(programme["id"]),),
            )
            or 0
        )
        if cuts == 0:
            raise TransitionError(
                f"programme {programme['code']} has no recorded"
                " pre-prune or final prune; wound protection"
                " protects fresh cuts"
            )
    if kind == "final_prune":
        already = _final_prune_vines(store, int(programme["id"]))
        target_vines = int(programme["target_vines"])
        if already + vines_done > target_vines:
            raise TransitionError(
                f"final-pruning {vines_done} more vines would pass"
                f" the target of {target_vines} ({already} already"
                " final-pruned)"
            )
    crew_size = (
        None
        if args.crew_size is None
        else require_int(args.crew_size, "crew-size", minimum=1)
    )
    hours_centi = (
        None
        if not args.hours
        else parse_scaled(args.hours, "hours", 100, minimum=1, maximum=100000)
    )
    actual = _money(args.actual_cost, "actual-cost")
    started = programme["status"] == "planned"
    with store.write(args.actor):
        try:
            cur = store.conn.execute(
                "INSERT INTO pruning_passes (code, programme_id,"
                " kind, pass_on, vines_done, crew_size,"
                " hours_centi, actual_cost_cents, contractor,"
                " notes, created_at)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    code,
                    int(programme["id"]),
                    kind,
                    pass_on.isoformat(),
                    vines_done,
                    crew_size,
                    hours_centi,
                    actual,
                    optional_text(args.contractor, max_len=200),
                    optional_text(args.notes),
                    now_iso(),
                ),
            )
        except sqlite3.IntegrityError as exc:
            raise conflict_or_validation(
                exc, f"pruning pass {code} already exists"
            ) from exc
        if started:
            store.conn.execute(
                "UPDATE pruning_programmes SET status = 'in_progress'"
                " WHERE id = ? AND status = 'planned'",
                (int(programme["id"]),),
            )
        _audit(
            store,
            args.actor,
            "pass.add",
            "pruning_passes",
            int(cur.lastrowid or 0),
            code=code,
            programme=programme["code"],
            kind=kind,
            pass_on=pass_on.isoformat(),
            vines_done=vines_done,
            programme_started=started,
        )
    return {"pass": pass_view(get_pass(store, code))}


def void_pass(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    row = get_pass(store, args.code)
    if row["status"] == "void":
        raise TransitionError(f"pass {row['code']} is already void")
    reason = require_text(args.reason, "reason")
    with store.write(args.actor):
        store.conn.execute(
            "UPDATE pruning_passes SET status = 'void',"
            " void_reason = ? WHERE id = ?",
            (reason, int(row["id"])),
        )
        _audit(
            store,
            args.actor,
            "pass.void",
            "pruning_passes",
            int(row["id"]),
            code=row["code"],
            programme=row["programme_code"],
            reason=reason,
        )
    return {"pass": pass_view(get_pass(store, args.code))}


def list_passes(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    sql = (
        "SELECT pa.*, p.code AS programme_code"
        " FROM pruning_passes pa"
        " JOIN pruning_programmes p ON p.id = pa.programme_id"
        " WHERE 1 = 1"
    )
    params: list[Any] = []
    if args.programme:
        sql += " AND pa.programme_id = ?"
        params.append(int(get_programme(store, args.programme)["id"]))
    if args.kind:
        sql += " AND pa.kind = ?"
        params.append(require_choice(args.kind, "kind", PASS_KINDS))
    if not args.include_void:
        sql += " AND pa.status = 'recorded'"
    rows = store.all(sql + " ORDER BY pa.pass_on, pa.id", tuple(params))
    return {"passes": [pass_view(row) for row in rows]}


def add_sample(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    code = require_code(args.code)
    programme = get_programme(store, args.programme)
    if programme["status"] == "abandoned":
        raise TransitionError(
            f"programme {programme['code']} is abandoned;"
            " its vines are no longer sampled"
        )
    sampled_on = on_date(args)
    vines_sampled = require_int(args.vines_sampled, "vines-sampled", minimum=1)
    weight_centi = parse_scaled(
        args.pruning_weight_kg_vine,
        "pruning-weight-kg-vine",
        100,
        minimum=10,
        maximum=2000,
    )
    buds_x10 = parse_scaled(
        args.buds_retained, "buds-retained", 10, minimum=10, maximum=2000
    )
    cane_x10 = (
        None
        if not args.cane_count
        else parse_scaled(args.cane_count, "cane-count", 10, minimum=1, maximum=1000)
    )
    yield_centi = (
        None
        if not args.yield_kg_vine
        else parse_scaled(
            args.yield_kg_vine, "yield-kg-vine", 100, minimum=1, maximum=5000
        )
    )
    with store.write(args.actor):
        try:
            cur = store.conn.execute(
                "INSERT INTO pruning_samples (code, programme_id,"
                " sampled_on, vines_sampled,"
                " pruning_weight_centi_kg_vine, buds_retained_x10,"
                " cane_count_x10, yield_centi_kg_vine, sampler,"
                " notes, created_at)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    code,
                    int(programme["id"]),
                    sampled_on.isoformat(),
                    vines_sampled,
                    weight_centi,
                    buds_x10,
                    cane_x10,
                    yield_centi,
                    optional_text(args.sampler, max_len=200),
                    optional_text(args.notes),
                    now_iso(),
                ),
            )
        except sqlite3.IntegrityError as exc:
            raise conflict_or_validation(
                exc, f"pruning sample {code} already exists"
            ) from exc
        _audit(
            store,
            args.actor,
            "sample.add",
            "pruning_samples",
            int(cur.lastrowid or 0),
            code=code,
            programme=programme["code"],
            sampled_on=sampled_on.isoformat(),
            vines_sampled=vines_sampled,
            pruning_weight_centi_kg_vine=weight_centi,
            buds_retained_x10=buds_x10,
        )
    return {"sample": sample_view(get_sample(store, code))}


def void_sample(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    row = get_sample(store, args.code)
    if row["status"] == "void":
        raise TransitionError(f"sample {row['code']} is already void")
    reason = require_text(args.reason, "reason")
    with store.write(args.actor):
        store.conn.execute(
            "UPDATE pruning_samples SET status = 'void',"
            " void_reason = ? WHERE id = ?",
            (reason, int(row["id"])),
        )
        _audit(
            store,
            args.actor,
            "sample.void",
            "pruning_samples",
            int(row["id"]),
            code=row["code"],
            programme=row["programme_code"],
            reason=reason,
        )
    return {"sample": sample_view(get_sample(store, args.code))}


def list_samples(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    sql = (
        "SELECT s.*, p.code AS programme_code,"
        " p.target_buds_per_vine"
        " FROM pruning_samples s"
        " JOIN pruning_programmes p ON p.id = s.programme_id"
        " WHERE 1 = 1"
    )
    params: list[Any] = []
    if args.programme:
        sql += " AND s.programme_id = ?"
        params.append(int(get_programme(store, args.programme)["id"]))
    if not args.include_void:
        sql += " AND s.status = 'recorded'"
    rows = store.all(sql + " ORDER BY s.sampled_on DESC, s.id DESC", tuple(params))
    return {"samples": [sample_view(row) for row in rows]}


def report(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    as_of = parse_date(args.as_of, "as-of") if args.as_of else date.today()
    sql = (
        "SELECT p.*, pl.block_id, pl.vine_count AS planting_vines,"
        " pl.status AS planting_status, b.code AS block_code,"
        " v.name AS variety_name"
        " FROM pruning_programmes p"
        " JOIN plantings pl ON pl.id = p.planting_id"
        " JOIN blocks b ON b.id = pl.block_id"
        " JOIN varieties v ON v.id = pl.variety_id WHERE 1 = 1"
    )
    params: list[Any] = []
    season: int | None = None
    if args.season is not None:
        season = require_int(args.season, "season", minimum=1900, maximum=2100)
        sql += " AND p.season_year = ?"
        params.append(season)
    rows = store.all(sql + " ORDER BY p.code", tuple(params))
    views = [programme_view(store, row) for row in rows]
    by_status: dict[str, int] = {}
    by_system: dict[str, int] = {}
    ravaz_ratings: dict[str, int] = {}
    weight_ratings: dict[str, int] = {}
    target_vines = 0
    final_vines = 0
    vines_remaining = 0
    spend_cents = 0
    undersized_latest = 0
    without_sample: list[dict[str, Any]] = []
    behind: list[dict[str, Any]] = []
    for view in views:
        status = str(view["status"])
        by_status[status] = by_status.get(status, 0) + 1
        system = str(view["system"])
        by_system[system] = by_system.get(system, 0) + 1
        if status != "abandoned":
            target_vines += int(view["target_vines"])
            final_vines += int(view["final_prune_vines"])
        if status in LIVE:
            vines_remaining += int(view["vines_remaining"])
        spend_cents += _spend_cents(store, int(view["id"]))
        latest = view["latest_sample"]
        if latest is None:
            if status in LIVE:
                without_sample.append(view)
        else:
            rating = latest["ravaz_rating"]
            if rating is not None:
                ravaz_ratings[str(rating)] = ravaz_ratings.get(str(rating), 0) + 1
            weight = str(latest["pruning_weight_rating"])
            weight_ratings[weight] = weight_ratings.get(weight, 0) + 1
            if latest["undersized"]:
                undersized_latest += 1
        if status == "in_progress":
            february = date(int(view["season_year"]), 2, 1)
            if as_of >= february and float(view["completion_pct"]) < BEHIND_BELOW_PCT:
                behind.append(view)
    return {
        "as_of": as_of.isoformat(),
        "season_year": season,
        "programmes": len(views),
        "programmes_by_status": by_status,
        "programmes_by_system": by_system,
        "target_vines": target_vines,
        "final_prune_vines": final_vines,
        "completion_pct": (
            percent(final_vines, target_vines) if target_vines else None
        ),
        "vines_remaining": vines_remaining,
        "spend": format_money(spend_cents),
        "cost_per_pruned_vine": (
            format_money(spend_cents // final_vines) if final_vines else None
        ),
        "ravaz_ratings": ravaz_ratings,
        "pruning_weight_ratings": weight_ratings,
        "undersized_latest_samples": undersized_latest,
        "programmes_without_sample": without_sample,
        "behind": behind,
        "programme_views": views,
    }


def register(sub: argparse._SubParsersAction[Any]) -> None:
    top = sub.add_parser(
        "pruning", help="winter pruning programmes and vine balance"
    ).add_subparsers(dest="pruning_command", required=True)
    programme = top.add_parser(
        "programme", help="one planting's pruning plan for a season"
    ).add_subparsers(dest="programme_command", required=True)
    p = programme.add_parser("add", help="plan a pruning programme")
    p.add_argument("code")
    p.add_argument("--planting", required=True, help="planting id")
    p.add_argument("--system", required=True, choices=SYSTEMS)
    p.add_argument("--target-buds", required=True, type=int)
    p.add_argument("--target-vines", type=int, help="defaults to the whole planting")
    p.add_argument("--season", type=int, help="season year, e.g. 2027")
    p.add_argument("--budget", help="USD")
    p.add_argument("--on", help="planned YYYY-MM-DD; sets the season year")
    p.add_argument("--notes")
    p.set_defaults(handler=add_programme)
    p = programme.add_parser("status", help="move a programme's status")
    p.add_argument("code")
    p.add_argument("--status", required=True, choices=STATUSES)
    p.add_argument("--override-reason", "--reason", dest="override_reason")
    p.set_defaults(handler=set_status)
    p = programme.add_parser("list", help="list pruning programmes")
    p.add_argument("--planting", help="planting id")
    p.add_argument("--season", type=int)
    p.add_argument("--system", choices=SYSTEMS)
    p.add_argument("--status", choices=STATUSES)
    p.add_argument("--include-finished", action="store_true")
    p.set_defaults(handler=list_programmes)
    p = programme.add_parser("show", help="show one programme")
    p.add_argument("code")
    p.set_defaults(handler=show_programme)
    passes = top.add_parser("pass", help="pruning passes").add_subparsers(
        dest="pass_command", required=True
    )
    p = passes.add_parser("add", help="record a pruning pass")
    p.add_argument("code")
    p.add_argument("--programme", required=True)
    p.add_argument("--kind", required=True, choices=PASS_KINDS)
    p.add_argument("--vines-done", type=int, default=0)
    p.add_argument("--crew-size", type=int)
    p.add_argument("--hours", help="elapsed crew hours, e.g. 7.5")
    p.add_argument("--actual-cost", help="USD")
    p.add_argument("--contractor")
    p.add_argument("--on", help="pass YYYY-MM-DD, inside the dormant window")
    p.add_argument("--notes")
    p.set_defaults(handler=add_pass)
    p = passes.add_parser("void", help="void a mistaken pass")
    p.add_argument("code")
    p.add_argument("--reason", required=True)
    p.set_defaults(handler=void_pass)
    p = passes.add_parser("list", help="list pruning passes")
    p.add_argument("--programme")
    p.add_argument("--kind", choices=PASS_KINDS)
    p.add_argument("--include-void", action="store_true")
    p.set_defaults(handler=list_passes)
    sample = top.add_parser(
        "sample", help="pruning-weight and balance samples"
    ).add_subparsers(dest="sample_command", required=True)
    p = sample.add_parser("add", help="record a balance sample")
    p.add_argument("code")
    p.add_argument("--programme", required=True)
    p.add_argument("--vines-sampled", required=True, type=int)
    p.add_argument("--pruning-weight-kg-vine", required=True, help="e.g. 0.55")
    p.add_argument("--buds-retained", required=True, help="e.g. 24")
    p.add_argument("--cane-count", help="mean canes per vine, e.g. 2")
    p.add_argument("--yield-kg-vine", help="previous harvest kg/vine, for Ravaz")
    p.add_argument("--sampler")
    p.add_argument("--on", help="sampled YYYY-MM-DD")
    p.add_argument("--notes")
    p.set_defaults(handler=add_sample)
    p = sample.add_parser("void", help="void a mistaken sample")
    p.add_argument("code")
    p.add_argument("--reason", required=True)
    p.set_defaults(handler=void_sample)
    p = sample.add_parser("list", help="list balance samples")
    p.add_argument("--programme")
    p.add_argument("--include-void", action="store_true")
    p.set_defaults(handler=list_samples)
    p = top.add_parser(
        "report", help="completion, spend, balance and programmes behind"
    )
    p.add_argument("--season", type=int)
    p.add_argument("--as-of", help="YYYY-MM-DD")
    p.set_defaults(handler=report)
