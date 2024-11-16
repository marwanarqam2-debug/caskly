"""Vermouth and aromatised wine: botanicals, maceration, fortifying.

Vermouth is a legal name, not a flavour. This module records the
evidence a batch earns it:

* Botanicals are catalogued by role -- bitter, aromatic, citrus,
  spice, floral, root, fruit -- each with a maximum dose in g/L.
  Wormwood (Artemisia) is the defining botanical: a recipe with
  no bitter Artemisia in it is an aromatised wine, and the module
  refuses to call its batches vermouth. Thujone-bearing botanicals
  state it, because the cap on the finished drink is a legal one.
* Recipes state a style -- dry, semi-dry, semi-sweet, sweet --
  which is a sugar band, not an adjective: dry at most 50 g/L,
  semi-dry 50-90, semi-sweet 90-130, sweet at least 130, judged
  on the derived sugar of the finished batch. Target ABV sits in
  the aromatised-wine window of 14.5-22%. A recipe is a list of
  botanical doses in g/L; every dose inside its botanical's cap,
  at least one bitter, and the total botanical load stated.
* A batch macerates a recipe in a base wine lot. Base wine must
  be at least 75% of the finished volume -- the aromatised-wine
  rule -- so fortification and sweetening additions are budgeted
  against it from the start. Maceration method sets the minimum
  days: cold maceration is slow, warm infusion faster, vacuum
  fastest, and straining before the minimum needs an override.
* Fortification is arithmetic: given base volume and ABV, spirit
  ABV and target ABV, the spirit volume required is derived
  (Pearson-style, ignoring contraction, and saying so), never
  asserted. Recording a different spirit volume derives the
  actual ABV, and a finished ABV outside 14.5-22% blocks the
  vermouth name. Sweetening with mistelle or sugar syrup derives
  finished sugar g/L the same way; a batch whose derived sugar
  lands outside its recipe's style band is flagged and cannot be
  bottled under that style without an override.
* Batches move macerating -> strained -> resting -> bottled, with
  a discarded exit before bottling. Resting has a minimum by
  style -- sweet vermouth marries longer -- and bottling derives
  the final numbers: ABV, sugar, base-wine share, botanical load
  and thujone estimate against its cap.
* State is derived per batch and rolled up in the report: batches
  by stage, macerations past their window, batches whose derived
  numbers will not earn the name, and botanical usage.
"""

from __future__ import annotations

import argparse
import sqlite3
from datetime import date
from typing import Any

from caskly.cellar import get_lot
from caskly.common import entity_auditor, on_date, resolve_ref
from caskly.errors import (
    ConflictError,
    TransitionError,
    ValidationError,
    conflict_or_validation,
)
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

BOTANICAL_ROLES = (
    "bitter",
    "aromatic",
    "citrus",
    "spice",
    "floral",
    "root",
    "fruit",
    "other",
)
BOTANICAL_STATUSES = ("active", "retired")
STYLES = ("dry", "semi_dry", "semi_sweet", "sweet")
# Sugar bands in centi-g/L: (min inclusive, max inclusive or None).
SUGAR_BANDS: dict[str, tuple[int, int | None]] = {
    "dry": (0, 5000),
    "semi_dry": (5000, 9000),
    "semi_sweet": (9000, 13000),
    "sweet": (13000, None),
}
# Minimum resting days after straining, by style.
REST_MIN_DAYS = {"dry": 14, "semi_dry": 21, "semi_sweet": 30, "sweet": 45}
MACERATION_METHODS = ("cold", "warm", "vacuum", "percolation")
MACERATION_MIN_DAYS = {"cold": 21, "warm": 7, "vacuum": 3, "percolation": 5}
MACERATION_MAX_DAYS = {"cold": 90, "warm": 30, "vacuum": 14, "percolation": 21}
BATCH_STATUSES = ("macerating", "strained", "resting", "bottled", "discarded")
SWEETENERS = ("mistelle", "sugar_syrup", "concentrated_must", "none")

ABV_MIN_CENTI = 1450  # 14.5%
ABV_MAX_CENTI = 2200  # 22%
BASE_WINE_MIN_PCT = 75
THUJONE_CAP_MG_L_CENTI = 3500  # 35 mg/L, the usual legal cap

_audit = entity_auditor("vermouth")


def _scaled(
    value: str | None, field: str, *, minimum: int = 0, maximum: int
) -> int | None:
    if value is None:
        return None
    return parse_scaled(value, field, 100, minimum=minimum, maximum=maximum)


def spirit_ml_required(
    base_ml: int,
    base_abv_centi: int,
    spirit_abv_centi: int,
    target_abv_centi: int,
) -> int | None:
    """Spirit volume to reach target ABV, ignoring contraction.

    (base_abv*base + spirit_abv*x) / (base + x) = target, solved
    for x. None when the target cannot be reached by adding this
    spirit (target at or past spirit strength, or below base).
    """
    if target_abv_centi <= base_abv_centi:
        return 0 if target_abv_centi == base_abv_centi else None
    if target_abv_centi >= spirit_abv_centi:
        return None
    numerator = base_ml * (target_abv_centi - base_abv_centi)
    denominator = spirit_abv_centi - target_abv_centi
    return -(-numerator // denominator)


def blended_abv_centi(parts: list[tuple[int, int]]) -> int:
    """Volume-weighted ABV of (ml, abv_centi) parts."""
    total_ml = sum(ml for ml, _abv in parts)
    if total_ml <= 0:
        return 0
    return sum(ml * abv for ml, abv in parts) // total_ml


def get_botanical(store: Store, ref: str) -> sqlite3.Row:
    return resolve_ref(store, "SELECT * FROM botanicals", ref, "botanical")


def get_recipe(store: Store, ref: str) -> sqlite3.Row:
    return resolve_ref(store, "SELECT * FROM vermouth_recipes", ref, "recipe")


def get_batch(store: Store, ref: str) -> sqlite3.Row:
    return resolve_ref(
        store,
        "SELECT b.*, r.code AS recipe_code, r.style AS recipe_style,"
        " r.target_abv_centi, r.target_sugar_centi_g_l,"
        " l.code AS lot_code, l.status AS lot_status"
        " FROM vermouth_batches b"
        " JOIN vermouth_recipes r ON r.id = b.recipe_id"
        " JOIN wine_lots l ON l.id = b.lot_id",
        ref,
        "vermouth batch",
        key="b.code",
    )


def _recipe_lines(store: Store, recipe_id: int) -> list[sqlite3.Row]:
    return store.all(
        "SELECT rl.*, b.code AS botanical_code, b.role,"
        " b.is_artemisia, b.thujone_mg_per_g_centi"
        " FROM vermouth_recipe_lines rl"
        " JOIN botanicals b ON b.id = rl.botanical_id"
        " WHERE rl.recipe_id = ? ORDER BY b.role, b.code",
        (recipe_id,),
    )


def recipe_view(store: Store, row: sqlite3.Row) -> dict[str, Any]:
    data = row_dict(row) or {}
    data["target_abv_pct"] = format_scaled(int(data.pop("target_abv_centi")), 100)
    data["target_sugar_g_l"] = format_scaled(
        int(data.pop("target_sugar_centi_g_l")), 100
    )
    lines = _recipe_lines(store, int(row["id"]))
    data["botanicals"] = [
        {
            "botanical_code": line["botanical_code"],
            "role": line["role"],
            "is_artemisia": bool(line["is_artemisia"]),
            "dose_g_l": format_scaled(int(line["dose_centi_g_l"]), 100),
        }
        for line in lines
    ]
    data["botanical_load_g_l"] = format_scaled(
        sum(int(line["dose_centi_g_l"]) for line in lines), 100
    )
    data["has_artemisia"] = any(bool(line["is_artemisia"]) for line in lines)
    data["has_bitter"] = any(line["role"] == "bitter" for line in lines)
    thujone_centi_mg_l = sum(
        int(line["dose_centi_g_l"]) * int(line["thujone_mg_per_g_centi"] or 0) // 100
        for line in lines
    )
    data["thujone_estimate_mg_l"] = format_scaled(thujone_centi_mg_l, 100)
    data["thujone_over_cap"] = thujone_centi_mg_l > THUJONE_CAP_MG_L_CENTI
    low, high = SUGAR_BANDS[str(row["style"])]
    data["style_sugar_band_g_l"] = [
        format_scaled(low, 100),
        None if high is None else format_scaled(high, 100),
    ]
    return data


def batch_state(
    store: Store, row: sqlite3.Row, as_of: date | None = None
) -> dict[str, Any]:
    today = as_of or date.today()
    base_ml = int(row["base_ml"])
    spirit_ml = int(row["spirit_ml"] or 0)
    sweetener_ml = int(row["sweetener_ml"] or 0)
    total_ml = base_ml + spirit_ml + sweetener_ml
    finished_abv = blended_abv_centi(
        [
            (base_ml, int(row["base_abv_centi"])),
            (spirit_ml, int(row["spirit_abv_centi"] or 0)),
            (sweetener_ml, int(row["sweetener_abv_centi"] or 0)),
        ]
    )
    sugar_centi = (
        (
            base_ml * int(row["base_sugar_centi_g_l"])
            + sweetener_ml * int(row["sweetener_sugar_centi_g_l"] or 0)
        )
        // total_ml
        if total_ml
        else 0
    )
    low, high = SUGAR_BANDS[str(row["recipe_style"])]
    sugar_in_band = sugar_centi >= low and (high is None or sugar_centi <= high)
    base_share = percent(base_ml, total_ml) if total_ml else 0.0
    started = parse_date(str(row["maceration_started_on"]))
    strained_on = row["strained_on"]
    maceration_days = (
        (parse_date(str(strained_on)) - started).days
        if strained_on
        else max((today - started).days, 0)
    )
    method = str(row["maceration_method"])
    resting_days = None
    if row["resting_started_on"]:
        end = parse_date(str(row["bottled_on"])) if row["bottled_on"] else today
        resting_days = max((end - parse_date(str(row["resting_started_on"]))).days, 0)
    recipe = recipe_view(store, get_recipe(store, str(row["recipe_code"])))
    earns_name = bool(
        recipe["has_artemisia"]
        and ABV_MIN_CENTI <= finished_abv <= ABV_MAX_CENTI
        and base_share >= BASE_WINE_MIN_PCT
        and not recipe["thujone_over_cap"]
    )
    return {
        "total_l": format_scaled(total_ml, 1000),
        "base_wine_share_pct": base_share,
        "derived_abv_pct": format_scaled(finished_abv, 100),
        "abv_in_window": ABV_MIN_CENTI <= finished_abv <= ABV_MAX_CENTI,
        "derived_sugar_g_l": format_scaled(sugar_centi, 100),
        "sugar_in_style_band": sugar_in_band,
        "maceration_days": maceration_days,
        "maceration_min_days": MACERATION_MIN_DAYS[method],
        "maceration_overdue": bool(
            row["status"] == "macerating"
            and maceration_days > MACERATION_MAX_DAYS[method]
        ),
        "resting_days": resting_days,
        "rest_min_days": REST_MIN_DAYS[str(row["recipe_style"])],
        "has_artemisia": recipe["has_artemisia"],
        "thujone_estimate_mg_l": recipe["thujone_estimate_mg_l"],
        "thujone_over_cap": recipe["thujone_over_cap"],
        "earns_vermouth_name": earns_name,
    }


def batch_view(
    store: Store, row: sqlite3.Row, as_of: date | None = None
) -> dict[str, Any]:
    data = row_dict(row) or {}
    for field in ("base_ml", "spirit_ml", "sweetener_ml"):
        value = data.pop(field)
        data[field.replace("_ml", "_l")] = (
            None if value is None else format_scaled(int(value), 1000)
        )
    for field in (
        "base_abv_centi",
        "spirit_abv_centi",
        "sweetener_abv_centi",
        "base_sugar_centi_g_l",
        "sweetener_sugar_centi_g_l",
        "target_abv_centi",
        "target_sugar_centi_g_l",
    ):
        value = data.pop(field)
        name = field.replace("_centi_g_l", "_g_l").replace("_centi", "_pct")
        data[name] = None if value is None else format_scaled(int(value), 100)
    data.pop("lot_status", None)
    data.update(batch_state(store, row, as_of))
    return data


def botanical_view(store: Store, row: sqlite3.Row) -> dict[str, Any]:
    data = row_dict(row) or {}
    data["max_dose_g_l"] = format_scaled(int(data.pop("max_dose_centi_g_l")), 100)
    thujone = data.pop("thujone_mg_per_g_centi")
    data["thujone_mg_per_g"] = (
        None if thujone is None else format_scaled(int(thujone), 100)
    )
    data["is_artemisia"] = bool(data["is_artemisia"])
    usage = store.one(
        "SELECT COUNT(DISTINCT rl.recipe_id) AS recipes"
        " FROM vermouth_recipe_lines rl WHERE rl.botanical_id = ?",
        (int(row["id"]),),
    )
    data["recipes_using"] = int(usage["recipes"]) if usage is not None else 0
    return data


def add_botanical(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    code = require_code(args.code)
    role = require_choice(args.role, "role", BOTANICAL_ROLES)
    max_dose = _scaled(args.max_dose_g_l, "max-dose-g-l", minimum=1, maximum=10000)
    if max_dose is None:
        raise ValidationError("max-dose-g-l is required")
    is_artemisia = bool(args.artemisia)
    if is_artemisia and role != "bitter":
        raise ValidationError(
            "Artemisia is the bitter that defines vermouth;"
            " catalogue it under the bitter role"
        )
    thujone = _scaled(args.thujone_mg_per_g, "thujone-mg-per-g", maximum=100000)
    with store.write(args.actor):
        try:
            cur = store.conn.execute(
                "INSERT INTO botanicals (code, name, role, is_artemisia,"
                " max_dose_centi_g_l, thujone_mg_per_g_centi, origin,"
                " notes, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    code,
                    require_text(args.name, "name"),
                    role,
                    int(is_artemisia),
                    max_dose,
                    thujone,
                    optional_text(args.origin, max_len=200),
                    optional_text(args.notes),
                    now_iso(),
                ),
            )
        except sqlite3.IntegrityError as exc:
            raise conflict_or_validation(
                exc, f"botanical {code} already exists"
            ) from exc
        _audit(
            store,
            args.actor,
            "botanical.add",
            "botanicals",
            int(cur.lastrowid or 0),
            code=code,
            role=role,
            is_artemisia=is_artemisia,
        )
    return {"botanical": botanical_view(store, get_botanical(store, code))}


def retire_botanical(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    row = get_botanical(store, args.code)
    if row["status"] == "retired":
        raise TransitionError(f"botanical {row['code']} is already retired")
    reason = require_text(args.reason, "reason")
    with store.write(args.actor):
        store.conn.execute(
            "UPDATE botanicals SET status = 'retired',"
            " retire_reason = ? WHERE id = ?",
            (reason, int(row["id"])),
        )
        _audit(
            store,
            args.actor,
            "botanical.retire",
            "botanicals",
            int(row["id"]),
            code=row["code"],
            reason=reason,
        )
    return {"botanical": botanical_view(store, get_botanical(store, args.code))}


def list_botanicals(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    sql = "SELECT * FROM botanicals WHERE 1 = 1"
    params: list[Any] = []
    if args.role:
        sql += " AND role = ?"
        params.append(require_choice(args.role, "role", BOTANICAL_ROLES))
    if args.status:
        sql += " AND status = ?"
        params.append(require_choice(args.status, "status", BOTANICAL_STATUSES))
    if args.artemisia:
        sql += " AND is_artemisia = 1"
    rows = store.all(sql + " ORDER BY role, code", tuple(params))
    return {"botanicals": [botanical_view(store, row) for row in rows]}


def add_recipe(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    code = require_code(args.code)
    style = require_choice(args.style, "style", STYLES)
    target_abv = _scaled(args.target_abv_pct, "target-abv-pct", minimum=1, maximum=4000)
    if target_abv is None:
        raise ValidationError("target-abv-pct is required")
    if not ABV_MIN_CENTI <= target_abv <= ABV_MAX_CENTI:
        raise ValidationError(
            f"vermouth sits at 14.5-22% ABV; a target of"
            f" {format_scaled(target_abv, 100)}% is a different drink"
        )
    target_sugar = _scaled(args.target_sugar_g_l, "target-sugar-g-l", maximum=40000)
    if target_sugar is None:
        raise ValidationError("target-sugar-g-l is required")
    low, high = SUGAR_BANDS[style]
    if target_sugar < low or (high is not None and target_sugar > high):
        raise ValidationError(
            f"a {style} vermouth targets"
            f" {format_scaled(low, 100)}-"
            f"{'up' if high is None else format_scaled(high, 100)}"
            f" g/L sugar, not {format_scaled(target_sugar, 100)};"
            " the style is the band"
        )
    lines: list[tuple[sqlite3.Row, int]] = []
    seen: set[int] = set()
    for spec in args.botanical or []:
        if "=" not in spec:
            raise ValidationError(f"botanical {spec!r} must be CODE=DOSE_G_L")
        botanical_code, dose_text = spec.split("=", 1)
        botanical = get_botanical(store, botanical_code.strip())
        if botanical["status"] != "active":
            raise TransitionError(
                f"botanical {botanical['code']} is retired;"
                " it cannot go into a new recipe"
            )
        dose = _scaled(dose_text.strip(), "dose-g-l", minimum=1, maximum=10000)
        if dose is None:
            raise ValidationError(f"botanical {spec!r} needs a dose")
        if dose > int(botanical["max_dose_centi_g_l"]):
            raise ValidationError(
                f"{botanical['code']} is capped at"
                f" {format_scaled(int(botanical['max_dose_centi_g_l']), 100)}"
                f" g/L, not {format_scaled(dose, 100)}"
            )
        if int(botanical["id"]) in seen:
            raise ValidationError(
                f"botanical {botanical['code']} appears twice;" " state one dose"
            )
        seen.add(int(botanical["id"]))
        lines.append((botanical, dose))
    if not lines:
        raise ValidationError("a recipe needs at least one --botanical")
    if not any(bool(b["is_artemisia"]) for b, _dose in lines):
        raise ValidationError(
            "no Artemisia, no vermouth: a recipe without the"
            " defining bitter is an aromatised wine and may not"
            " be catalogued as vermouth"
        )
    with store.write(args.actor):
        try:
            cur = store.conn.execute(
                "INSERT INTO vermouth_recipes (code, name, style,"
                " target_abv_centi, target_sugar_centi_g_l, notes,"
                " created_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
                (
                    code,
                    require_text(args.name, "name"),
                    style,
                    target_abv,
                    target_sugar,
                    optional_text(args.notes),
                    now_iso(),
                ),
            )
        except sqlite3.IntegrityError as exc:
            raise conflict_or_validation(exc, f"recipe {code} already exists") from exc
        recipe_id = int(cur.lastrowid or 0)
        for botanical, dose in lines:
            store.conn.execute(
                "INSERT INTO vermouth_recipe_lines (recipe_id,"
                " botanical_id, dose_centi_g_l) VALUES (?, ?, ?)",
                (recipe_id, int(botanical["id"]), dose),
            )
        _audit(
            store,
            args.actor,
            "recipe.add",
            "vermouth_recipes",
            recipe_id,
            code=code,
            style=style,
            botanicals=len(lines),
            target_abv_pct=format_scaled(target_abv, 100),
        )
    return {"recipe": recipe_view(store, get_recipe(store, code))}


def list_recipes(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    sql = "SELECT * FROM vermouth_recipes WHERE 1 = 1"
    params: list[Any] = []
    if args.style:
        sql += " AND style = ?"
        params.append(require_choice(args.style, "style", STYLES))
    rows = store.all(sql + " ORDER BY style, code", tuple(params))
    return {"recipes": [recipe_view(store, row) for row in rows]}


def start_batch(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    code = require_code(args.code)
    recipe = get_recipe(store, args.recipe)
    lot = get_lot(store, args.lot)
    if lot["status"] in ("bottled", "archived"):
        raise TransitionError(
            f"lot {lot['code']} is {lot['status']}; it cannot be" " a vermouth base"
        )
    method = require_choice(
        args.maceration_method, "maceration-method", MACERATION_METHODS
    )
    base_ml = (
        None
        if not args.base_l
        else parse_scaled(args.base_l, "base-l", 1000, minimum=1)
    )
    if base_ml is None:
        raise ValidationError("base-l is required")
    if base_ml > int(lot["volume_ml"]):
        raise ValidationError(
            f"lot {lot['code']} holds"
            f" {format_scaled(int(lot['volume_ml']), 1000)} L;"
            f" a {format_scaled(base_ml, 1000)} L base cannot come"
            " out of it"
        )
    base_abv = _scaled(args.base_abv_pct, "base-abv-pct", minimum=1, maximum=4000)
    if base_abv is None:
        raise ValidationError("base-abv-pct is required")
    base_sugar = _scaled(args.base_sugar_g_l, "base-sugar-g-l", maximum=40000)
    if base_sugar is None:
        base_sugar = 0
    started_on = on_date(args)
    with store.write(args.actor):
        try:
            cur = store.conn.execute(
                "INSERT INTO vermouth_batches (code, recipe_id, lot_id,"
                " maceration_method, maceration_started_on, base_ml,"
                " base_abv_centi, base_sugar_centi_g_l, notes,"
                " created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    code,
                    int(recipe["id"]),
                    int(lot["id"]),
                    method,
                    started_on.isoformat(),
                    base_ml,
                    base_abv,
                    base_sugar,
                    optional_text(args.notes),
                    now_iso(),
                ),
            )
        except sqlite3.IntegrityError as exc:
            raise conflict_or_validation(
                exc, f"vermouth batch {code} already exists"
            ) from exc
        _audit(
            store,
            args.actor,
            "batch.start",
            "vermouth_batches",
            int(cur.lastrowid or 0),
            code=code,
            recipe=recipe["code"],
            lot=lot["code"],
            method=method,
            base_l=format_scaled(base_ml, 1000),
        )
    return {"batch": batch_view(store, get_batch(store, code), started_on)}


def strain(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    row = get_batch(store, args.code)
    if row["status"] != "macerating":
        raise TransitionError(f"batch {row['code']} is {row['status']}, not macerating")
    strained_on = on_date(args)
    state = batch_state(store, row, strained_on)
    override = optional_text(args.override)
    if state["maceration_days"] < state["maceration_min_days"] and not override:
        raise ValidationError(
            f"{row['maceration_method']} maceration needs at least"
            f" {state['maceration_min_days']} days; {row['code']}"
            f" has {state['maceration_days']} -- record --override"
            " to strain it young"
        )
    with store.write(args.actor):
        store.conn.execute(
            "UPDATE vermouth_batches SET status = 'strained',"
            " strained_on = ?, override_reason = ? WHERE id = ?",
            (strained_on.isoformat(), override, int(row["id"])),
        )
        _audit(
            store,
            args.actor,
            "batch.strain",
            "vermouth_batches",
            int(row["id"]),
            code=row["code"],
            maceration_days=state["maceration_days"],
            override=override or None,
        )
    return {"batch": batch_view(store, get_batch(store, args.code), strained_on)}


def fortify(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    row = get_batch(store, args.code)
    if row["status"] not in ("macerating", "strained"):
        raise TransitionError(
            f"batch {row['code']} is {row['status']}; fortification"
            " happens before resting"
        )
    spirit_abv = _scaled(
        args.spirit_abv_pct, "spirit-abv-pct", minimum=1, maximum=10000
    )
    if spirit_abv is None:
        raise ValidationError("spirit-abv-pct is required")
    if args.spirit_l:
        spirit_ml = parse_scaled(args.spirit_l, "spirit-l", 1000, minimum=1)
    else:
        current_ml = int(row["base_ml"]) + int(row["sweetener_ml"] or 0)
        current_abv = blended_abv_centi(
            [
                (int(row["base_ml"]), int(row["base_abv_centi"])),
                (
                    int(row["sweetener_ml"] or 0),
                    int(row["sweetener_abv_centi"] or 0),
                ),
            ]
        )
        required = spirit_ml_required(
            current_ml,
            current_abv,
            spirit_abv,
            int(row["target_abv_centi"]),
        )
        if required is None:
            raise ValidationError(
                f"spirit at {format_scaled(spirit_abv, 100)}% cannot"
                f" lift a {format_scaled(int(row['base_abv_centi']), 100)}%"
                f" base to {format_scaled(int(row['target_abv_centi']), 100)}%"
            )
        spirit_ml = required
    total_ml = int(row["base_ml"]) + spirit_ml + int(row["sweetener_ml"] or 0)
    if percent(int(row["base_ml"]), total_ml) < BASE_WINE_MIN_PCT:
        raise ConflictError(
            f"fortifying {row['code']} with"
            f" {format_scaled(spirit_ml, 1000)} L of spirit drops"
            f" base wine to {percent(int(row['base_ml']), total_ml)}%"
            " of the finished volume; aromatised wine keeps at"
            " least 75% base wine"
        )
    with store.write(args.actor):
        store.conn.execute(
            "UPDATE vermouth_batches SET spirit_ml = ?,"
            " spirit_abv_centi = ? WHERE id = ?",
            (spirit_ml, spirit_abv, int(row["id"])),
        )
        _audit(
            store,
            args.actor,
            "batch.fortify",
            "vermouth_batches",
            int(row["id"]),
            code=row["code"],
            spirit_l=format_scaled(spirit_ml, 1000),
            spirit_abv_pct=format_scaled(spirit_abv, 100),
        )
    return {"batch": batch_view(store, get_batch(store, args.code))}


def sweeten(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    row = get_batch(store, args.code)
    if row["status"] not in ("macerating", "strained"):
        raise TransitionError(
            f"batch {row['code']} is {row['status']}; sweetening"
            " happens before resting"
        )
    kind = require_choice(args.kind, "kind", SWEETENERS)
    if kind == "none":
        raise ValidationError("sweetening with none is not sweetening")
    sweetener_ml = (
        None
        if not args.sweetener_l
        else parse_scaled(args.sweetener_l, "sweetener-l", 1000, minimum=1)
    )
    if sweetener_ml is None:
        raise ValidationError("sweetener-l is required")
    sugar = _scaled(args.sugar_g_l, "sugar-g-l", minimum=1, maximum=100000)
    if sugar is None:
        raise ValidationError("sugar-g-l is required")
    sweetener_abv = (
        _scaled(args.sweetener_abv_pct, "sweetener-abv-pct", maximum=4000) or 0
    )
    total_ml = int(row["base_ml"]) + int(row["spirit_ml"] or 0) + sweetener_ml
    if percent(int(row["base_ml"]), total_ml) < BASE_WINE_MIN_PCT:
        raise ConflictError(
            f"sweetening {row['code']} with"
            f" {format_scaled(sweetener_ml, 1000)} L drops base"
            f" wine to {percent(int(row['base_ml']), total_ml)}%"
            " of the finished volume; at least 75% must stay"
            " base wine"
        )
    with store.write(args.actor):
        store.conn.execute(
            "UPDATE vermouth_batches SET sweetener_kind = ?,"
            " sweetener_ml = ?, sweetener_sugar_centi_g_l = ?,"
            " sweetener_abv_centi = ? WHERE id = ?",
            (kind, sweetener_ml, sugar, sweetener_abv, int(row["id"])),
        )
        _audit(
            store,
            args.actor,
            "batch.sweeten",
            "vermouth_batches",
            int(row["id"]),
            code=row["code"],
            kind=kind,
            sweetener_l=format_scaled(sweetener_ml, 1000),
            sugar_g_l=format_scaled(sugar, 100),
        )
    return {"batch": batch_view(store, get_batch(store, args.code))}


def rest(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    row = get_batch(store, args.code)
    if row["status"] != "strained":
        raise TransitionError(
            f"batch {row['code']} is {row['status']}, not strained;"
            " only a strained batch goes to rest"
        )
    resting_on = on_date(args)
    with store.write(args.actor):
        store.conn.execute(
            "UPDATE vermouth_batches SET status = 'resting',"
            " resting_started_on = ? WHERE id = ?",
            (resting_on.isoformat(), int(row["id"])),
        )
        _audit(
            store,
            args.actor,
            "batch.rest",
            "vermouth_batches",
            int(row["id"]),
            code=row["code"],
        )
    return {"batch": batch_view(store, get_batch(store, args.code), resting_on)}


def bottle(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    row = get_batch(store, args.code)
    if row["status"] != "resting":
        raise TransitionError(f"batch {row['code']} is {row['status']}, not resting")
    bottled_on = on_date(args)
    state = batch_state(store, row, bottled_on)
    override = optional_text(args.override)
    if (
        state["resting_days"] is not None
        and state["resting_days"] < state["rest_min_days"]
        and not override
    ):
        raise ValidationError(
            f"a {row['recipe_style']} vermouth rests at least"
            f" {state['rest_min_days']} days; {row['code']} has"
            f" {state['resting_days']} -- record --override to"
            " bottle it young"
        )
    if not state["earns_vermouth_name"] and not override:
        raise ValidationError(
            f"batch {row['code']} does not earn the vermouth name:"
            f" derived ABV {state['derived_abv_pct']}%, base wine"
            f" {state['base_wine_share_pct']}%, thujone estimate"
            f" {state['thujone_estimate_mg_l']} mg/L -- fix the"
            " batch or record --override and sell it as what it is"
        )
    if not state["sugar_in_style_band"] and not override:
        raise ValidationError(
            f"batch {row['code']} derives"
            f" {state['derived_sugar_g_l']} g/L sugar, outside the"
            f" {row['recipe_style']} band; the style is the band"
            " -- adjust or record --override"
        )
    with store.write(args.actor):
        store.conn.execute(
            "UPDATE vermouth_batches SET status = 'bottled',"
            " bottled_on = ?, override_reason = ? WHERE id = ?",
            (bottled_on.isoformat(), override, int(row["id"])),
        )
        _audit(
            store,
            args.actor,
            "batch.bottle",
            "vermouth_batches",
            int(row["id"]),
            code=row["code"],
            derived_abv_pct=state["derived_abv_pct"],
            derived_sugar_g_l=state["derived_sugar_g_l"],
            earns_vermouth_name=state["earns_vermouth_name"],
            override=override or None,
        )
    return {"batch": batch_view(store, get_batch(store, args.code), bottled_on)}


def discard(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    row = get_batch(store, args.code)
    if row["status"] == "bottled":
        raise TransitionError(
            f"batch {row['code']} is bottled; it cannot be discarded"
            " as a batch any more"
        )
    if row["status"] == "discarded":
        raise TransitionError(f"batch {row['code']} is already discarded")
    reason = require_text(args.reason, "reason")
    with store.write(args.actor):
        store.conn.execute(
            "UPDATE vermouth_batches SET status = 'discarded',"
            " discard_reason = ? WHERE id = ?",
            (reason, int(row["id"])),
        )
        _audit(
            store,
            args.actor,
            "batch.discard",
            "vermouth_batches",
            int(row["id"]),
            code=row["code"],
            reason=reason,
        )
    return {"batch": batch_view(store, get_batch(store, args.code))}


def list_batches(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    sql = (
        "SELECT b.*, r.code AS recipe_code, r.style AS recipe_style,"
        " r.target_abv_centi, r.target_sugar_centi_g_l,"
        " l.code AS lot_code, l.status AS lot_status"
        " FROM vermouth_batches b"
        " JOIN vermouth_recipes r ON r.id = b.recipe_id"
        " JOIN wine_lots l ON l.id = b.lot_id WHERE 1 = 1"
    )
    params: list[Any] = []
    if args.status:
        sql += " AND b.status = ?"
        params.append(require_choice(args.status, "status", BATCH_STATUSES))
    if args.recipe:
        sql += " AND b.recipe_id = ?"
        params.append(int(get_recipe(store, args.recipe)["id"]))
    as_of = parse_date(args.as_of, "as-of") if args.as_of else date.today()
    rows = store.all(
        sql + " ORDER BY b.maceration_started_on DESC, b.id DESC",
        tuple(params),
    )
    return {"batches": [batch_view(store, row, as_of) for row in rows]}


def kinds(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    return {
        "botanical_roles": list(BOTANICAL_ROLES),
        "styles": list(STYLES),
        "sugar_bands_g_l": {
            style: [
                format_scaled(low, 100),
                None if high is None else format_scaled(high, 100),
            ]
            for style, (low, high) in SUGAR_BANDS.items()
        },
        "abv_window_pct": [
            format_scaled(ABV_MIN_CENTI, 100),
            format_scaled(ABV_MAX_CENTI, 100),
        ],
        "base_wine_min_pct": BASE_WINE_MIN_PCT,
        "maceration_methods": list(MACERATION_METHODS),
        "maceration_min_days": MACERATION_MIN_DAYS,
        "rest_min_days": REST_MIN_DAYS,
        "thujone_cap_mg_l": format_scaled(THUJONE_CAP_MG_L_CENTI, 100),
    }


def report(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    as_of = parse_date(args.as_of, "as-of") if args.as_of else date.today()
    rows = store.all(
        "SELECT b.*, r.code AS recipe_code, r.style AS recipe_style,"
        " r.target_abv_centi, r.target_sugar_centi_g_l,"
        " l.code AS lot_code, l.status AS lot_status"
        " FROM vermouth_batches b"
        " JOIN vermouth_recipes r ON r.id = b.recipe_id"
        " JOIN wine_lots l ON l.id = b.lot_id"
        " ORDER BY b.maceration_started_on, b.id"
    )
    views = [batch_view(store, row, as_of) for row in rows]
    live = [v for v in views if v["status"] not in ("bottled", "discarded")]
    return {
        "as_of": as_of.isoformat(),
        "batches": len(views),
        "macerating": sum(1 for v in views if v["status"] == "macerating"),
        "strained": sum(1 for v in views if v["status"] == "strained"),
        "resting": sum(1 for v in views if v["status"] == "resting"),
        "bottled": sum(1 for v in views if v["status"] == "bottled"),
        "discarded": sum(1 for v in views if v["status"] == "discarded"),
        "maceration_overdue": [v for v in live if v["maceration_overdue"]],
        "will_not_earn_name": [v for v in live if not v["earns_vermouth_name"]],
        "sugar_out_of_band": [v for v in live if not v["sugar_in_style_band"]],
        "live": live,
        "botanicals": [
            botanical_view(store, row)
            for row in store.all(
                "SELECT * FROM botanicals WHERE status = 'active'"
                " ORDER BY role, code"
            )
        ],
    }


def register(sub: argparse._SubParsersAction[Any]) -> None:
    top = sub.add_parser(
        "vermouth", help="vermouth and aromatised wine"
    ).add_subparsers(dest="vermouth_command", required=True)
    botanical = top.add_parser("botanical", help="botanicals catalogue").add_subparsers(
        dest="botanical_command", required=True
    )
    p = botanical.add_parser("add", help="catalogue a botanical")
    p.add_argument("code")
    p.add_argument("--name", required=True)
    p.add_argument("--role", required=True, choices=BOTANICAL_ROLES)
    p.add_argument("--max-dose-g-l", required=True)
    p.add_argument("--artemisia", action="store_true")
    p.add_argument("--thujone-mg-per-g")
    p.add_argument("--origin")
    p.add_argument("--notes")
    p.set_defaults(handler=add_botanical)
    p = botanical.add_parser("retire", help="retire a botanical")
    p.add_argument("code")
    p.add_argument("--reason", required=True)
    p.set_defaults(handler=retire_botanical)
    p = botanical.add_parser("list", help="list botanicals")
    p.add_argument("--role", choices=BOTANICAL_ROLES)
    p.add_argument("--status", choices=BOTANICAL_STATUSES)
    p.add_argument("--artemisia", action="store_true")
    p.set_defaults(handler=list_botanicals)
    recipe = top.add_parser("recipe", help="vermouth recipes").add_subparsers(
        dest="recipe_command", required=True
    )
    p = recipe.add_parser("add", help="state a recipe with botanical doses")
    p.add_argument("code")
    p.add_argument("--name", required=True)
    p.add_argument("--style", required=True, choices=STYLES)
    p.add_argument("--target-abv-pct", required=True)
    p.add_argument("--target-sugar-g-l", required=True)
    p.add_argument(
        "--botanical",
        action="append",
        required=True,
        help="CODE=DOSE_G_L, repeatable",
    )
    p.add_argument("--notes")
    p.set_defaults(handler=add_recipe)
    p = recipe.add_parser("list", help="list recipes")
    p.add_argument("--style", choices=STYLES)
    p.set_defaults(handler=list_recipes)
    p = top.add_parser("start", help="start macerating a batch")
    p.add_argument("code")
    p.add_argument("--recipe", required=True)
    p.add_argument("--lot", required=True)
    p.add_argument("--maceration-method", required=True, choices=MACERATION_METHODS)
    p.add_argument("--base-l", required=True)
    p.add_argument("--base-abv-pct", required=True)
    p.add_argument("--base-sugar-g-l")
    p.add_argument("--on", help="maceration started YYYY-MM-DD")
    p.add_argument("--notes")
    p.set_defaults(handler=start_batch)
    p = top.add_parser("strain", help="strain a macerated batch")
    p.add_argument("code")
    p.add_argument("--override", help="recorded reason for straining young")
    p.add_argument("--on", help="strained YYYY-MM-DD")
    p.set_defaults(handler=strain)
    p = top.add_parser("fortify", help="fortify with spirit to target ABV")
    p.add_argument("code")
    p.add_argument("--spirit-abv-pct", required=True)
    p.add_argument("--spirit-l", help="default: derived to reach target ABV")
    p.set_defaults(handler=fortify)
    p = top.add_parser("sweeten", help="sweeten with mistelle or syrup")
    p.add_argument("code")
    p.add_argument("--kind", required=True, choices=SWEETENERS)
    p.add_argument("--sweetener-l", required=True)
    p.add_argument("--sugar-g-l", required=True)
    p.add_argument("--sweetener-abv-pct")
    p.set_defaults(handler=sweeten)
    p = top.add_parser("rest", help="put a strained batch to rest")
    p.add_argument("code")
    p.add_argument("--on", help="resting from YYYY-MM-DD")
    p.set_defaults(handler=rest)
    p = top.add_parser("bottle", help="bottle a rested batch")
    p.add_argument("code")
    p.add_argument("--override", help="recorded reason for crossing a rule")
    p.add_argument("--on", help="bottled YYYY-MM-DD")
    p.set_defaults(handler=bottle)
    p = top.add_parser("discard", help="discard a batch")
    p.add_argument("code")
    p.add_argument("--reason", required=True)
    p.set_defaults(handler=discard)
    p = top.add_parser("list", help="list batches")
    p.add_argument("--status", choices=BATCH_STATUSES)
    p.add_argument("--recipe")
    p.add_argument("--as-of")
    p.set_defaults(handler=list_batches)
    p = top.add_parser("kinds", help="styles, bands and windows")
    p.set_defaults(handler=kinds)
    p = top.add_parser("report", help="vermouth across batches")
    p.add_argument("--as-of")
    p.set_defaults(handler=report)
