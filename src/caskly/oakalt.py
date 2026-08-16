"""Oak alternatives: chips, cubes, staves and the dose that flavours.

Not every lot earns a new barrel. Oak alternatives -- powder,
chips, cubes, spirals, staves -- put toasted oak into tank wine
at a fraction of barrel cost, but they extract fast and they do
not forgive inattention: powder gives up its flavour in days and
then only tannin, while a stave needs months and punishes the
impatient with raw wood. So a dose here is a plan with a clock:

* A product registers its form, toast and origin, a recommended
  dose rate in grams per hectolitre inside the band its form
  allows (powder is potent and fine, staves are slow and
  coarse), a price per kilogram and the grams on hand.
* A plan binds a product to a wine lot at a chosen rate. The
  grams are exact integer arithmetic from the lot's volume --
  rate times millilitres over the 100,000 ml in a hectolitre,
  half-up -- and the cost is those grams at the product's price
  per kilogram, in integer cents. The plan also fixes a contact
  window: each form has a minimum contact before extraction is
  worth having and a maximum past which the wine over-extracts.
* Dosing draws the grams out of stock (a dose the shelf cannot
  cover is refused, not part-filled) and starts the clock.
  Removal records the actual contact days against the plan:
  pulled before the minimum is an early removal, left past the
  maximum is over-extracted, and both stay on the record.
* Every dose contributes a new-oak-equivalent exposure estimate
  for its lot -- rate scaled by how efficiently the form gives
  up its oak -- so cumulative exposure across doses can be
  judged against a 100% new-oak cap before the wine tastes
  like a plank.

The state machine is planned -> dosed -> removed, with cancel
allowed only before dosing: once oak is in the wine, the only
way out is a recorded removal.
"""

from __future__ import annotations

import argparse
import sqlite3
from datetime import date, timedelta
from typing import Any

from caskly.common import by_code, entity_auditor, insert_row, int_field, on_date
from caskly.errors import (
    InsufficientError,
    TransitionError,
    ValidationError,
    conflict_or_validation,
)
from caskly.store import Store, row_dict
from caskly.values import (
    div_half_up,
    format_money,
    format_scaled,
    now_iso,
    optional_text,
    parse_date,
    parse_money,
    require_choice,
    require_code,
    require_text,
)

FORMS = ("powder", "chips", "cubes", "spirals", "staves")
TOASTS = ("untoasted", "light", "medium", "medium_plus", "heavy")
ORIGINS = ("french", "american", "hungarian", "slavonian", "spanish", "other")
PLAN_STATUSES = ("planned", "dosed", "removed", "cancelled")
# Dose-rate band per form, grams per hectolitre. Fine forms are
# dosed lighter: powder at chips rates would bury the wine.
RATE_RANGE_G_HL: dict[str, tuple[int, int]] = {
    "powder": (20, 200),
    "chips": (50, 500),
    "cubes": (50, 400),
    "spirals": (50, 300),
    "staves": (50, 250),
}
# Contact window per form, days: (minimum, default, maximum).
# Surface area drives speed -- powder in days, staves in months.
CONTACT_DAYS: dict[str, tuple[int, int, int]] = {
    "powder": (3, 7, 14),
    "chips": (14, 42, 90),
    "cubes": (30, 90, 180),
    "spirals": (21, 56, 120),
    "staves": (60, 180, 365),
}
# How efficiently a form gives up its oak, permille of cubes.
# Powder extracts nearly everything at once but much of it is
# harsh tannin rather than flavour; staves mimic barrel staves.
FORM_FACTOR_PERMILLE: dict[str, int] = {
    "powder": 600,
    "chips": 800,
    "cubes": 1000,
    "spirals": 900,
    "staves": 1200,
}
# 200 g/hL of cubes (factor 1000) reads as 50.0% new oak, so
# exposure in deci-percent is rate * factor / 400.
EXPOSURE_DIVISOR = 400
EXPOSURE_CAP_DECI_PCT = 1000  # 100.0% new-oak equivalent
ML_PER_HL = 100_000
MAX_STOCK_GRAMS = 10_000_000
MAX_PRICE_CENTS_PER_KG = 10_000_000
# A dosed plan this close to its target removal is due soon.
DUE_SOON_DAYS = 7

_audit = entity_auditor("oakalt")


def _check(condition: bool, message: str) -> None:
    if not condition:
        raise ValidationError(message)


def grams_for(rate_g_hl: int, volume_ml: int) -> int:
    """Grams to dose ``volume_ml`` at ``rate_g_hl``, half-up.

    Exact integer arithmetic: rate (g/hL) times volume (ml)
    over the millilitres in a hectolitre. A 2,500 L lot at
    200 g/hL takes exactly 5,000 g.
    """
    return div_half_up(rate_g_hl * volume_ml, ML_PER_HL)


def cost_cents(grams: int, price_cents_per_kg: int) -> int:
    """Cost of ``grams`` at a per-kilogram price, integer cents."""
    return div_half_up(grams * price_cents_per_kg, 1000)


def exposure_deci_pct(form: str, rate_g_hl: int) -> int:
    """New-oak-equivalent exposure of one dose, deci-percent.

    500 means the dose flavours the lot like 50.0% new oak.
    """
    return div_half_up(rate_g_hl * FORM_FACTOR_PERMILLE[form], EXPOSURE_DIVISOR)


def extraction_status(form: str, contact_days: int) -> str:
    """Judge actual contact against the form's window."""
    minimum, _default, maximum = CONTACT_DAYS[form]
    if contact_days < minimum:
        return "early"
    if contact_days > maximum:
        return "over_extracted"
    return "within_window"


def _rate_checked(form: str, rate: int) -> int:
    low, high = RATE_RANGE_G_HL[form]
    _check(
        low <= rate <= high,
        f"{form} dose rate must be {low}-{high} g/hL, not {rate}",
    )
    return rate


def get_product(store: Store, ref: str) -> sqlite3.Row:
    return by_code(store, "oakalt_products", ref, "oak alternative product")


def get_plan(store: Store, ref: str) -> sqlite3.Row:
    return by_code(store, "oakalt_plans", ref, "oak dose plan")


def get_lot(store: Store, ref: str) -> sqlite3.Row:
    return by_code(store, "wine_lots", ref, "wine lot")


def _plan_join(store: Store, plan_id: int) -> sqlite3.Row:
    row = store.one(
        "SELECT p.*, pr.code AS product_code, pr.form AS form,"
        " pr.toast AS toast, pr.origin AS origin,"
        " pr.stock_grams AS product_stock_grams,"
        " l.code AS lot_code, l.volume_ml AS lot_volume_ml,"
        " l.status AS lot_status"
        " FROM oakalt_plans p"
        " JOIN oakalt_products pr ON pr.id = p.product_id"
        " JOIN wine_lots l ON l.id = p.lot_id"
        " WHERE p.id = ?",
        (plan_id,),
    )
    if row is None:  # pragma: no cover - FK guarantees the joins
        raise ValidationError(f"oak dose plan {plan_id} is missing")
    return row


def product_view(store: Store, row: sqlite3.Row) -> dict[str, Any]:
    data = row_dict(row) or {}
    form = str(row["form"])
    low, high = RATE_RANGE_G_HL[form]
    minimum, default, maximum = CONTACT_DAYS[form]
    data["rate_range_g_hl"] = [low, high]
    data["contact_days"] = {
        "minimum": minimum,
        "default": default,
        "maximum": maximum,
    }
    data["stock_kg"] = format_scaled(int(row["stock_grams"]), 1000)
    data["price_per_kg"] = format_money(int(row["price_cents_per_kg"]))
    open_plans = store.all(
        "SELECT code, grams FROM oakalt_plans"
        " WHERE product_id = ? AND status = 'planned' ORDER BY code",
        (int(row["id"]),),
    )
    planned_grams = sum(int(plan["grams"]) for plan in open_plans)
    data["open_plans"] = [str(plan["code"]) for plan in open_plans]
    data["planned_grams"] = planned_grams
    data["stock_covers_plans"] = int(row["stock_grams"]) >= planned_grams
    flags: list[str] = []
    if int(row["stock_grams"]) == 0:
        flags.append("out-of-stock")
    elif not data["stock_covers_plans"]:
        flags.append("stock-short")
    data["flags"] = flags
    return data


def plan_view(row: sqlite3.Row, as_of: date | None = None) -> dict[str, Any]:
    """One plan joined to its product and lot, judged as of a date."""
    today = as_of or date.today()
    data = row_dict(row) or {}
    form = str(row["form"])
    minimum, _default, maximum = CONTACT_DAYS[form]
    data["contact_min_days"] = minimum
    data["contact_max_days"] = maximum
    data["exposure_pct"] = format_scaled(int(row["exposure_deci_pct"]), 10)
    data["cost"] = format_money(int(row["cost_cents"]))
    data["volume_l"] = format_scaled(int(row["volume_ml"]), 1000)
    flags: list[str] = []
    data["target_removal_on"] = None
    data["latest_removal_on"] = None
    data["days_in_contact"] = None
    data["overdue"] = False
    if row["dosed_on"] is not None:
        dosed = parse_date(str(row["dosed_on"]))
        target = dosed + timedelta(days=int(row["planned_contact_days"]))
        latest = dosed + timedelta(days=maximum)
        data["target_removal_on"] = target.isoformat()
        data["latest_removal_on"] = latest.isoformat()
        if row["status"] == "dosed":
            days = (today - dosed).days
            data["days_in_contact"] = days
            data["overdue"] = today > latest
            if data["overdue"]:
                flags.append("overdue-removal")
            elif today > target:
                flags.append("past-target-removal")
            elif (target - today).days <= DUE_SOON_DAYS:
                flags.append("removal-due-soon")
            if days < minimum:
                flags.append("still-extracting")
    if row["status"] == "planned" and int(row["grams"]) > int(
        row["product_stock_grams"]
    ):
        flags.append("stock-short")
    if row["status"] == "removed":
        verdict = extraction_status(form, int(row["actual_contact_days"]))
        data["extraction"] = verdict
        if verdict == "early":
            flags.append("early-removal")
        elif verdict == "over_extracted":
            flags.append("over-extracted")
    else:
        data["extraction"] = None
    data["flags"] = flags
    return data


def _lot_exposure(store: Store, lot_id: int) -> dict[str, Any]:
    """Cumulative exposure of one lot across its oak doses.

    Dosed and removed plans have flavoured the wine and count;
    planned ones are reported separately as projected, cancelled
    ones never happened.
    """
    rows = store.all(
        "SELECT p.*, pr.code AS product_code, pr.form AS form"
        " FROM oakalt_plans p"
        " JOIN oakalt_products pr ON pr.id = p.product_id"
        " WHERE p.lot_id = ? AND p.status != 'cancelled'"
        " ORDER BY p.code",
        (lot_id,),
    )
    counted = [r for r in rows if r["status"] in ("dosed", "removed")]
    planned = [r for r in rows if r["status"] == "planned"]
    total = sum(int(r["exposure_deci_pct"]) for r in counted)
    projected = total + sum(int(r["exposure_deci_pct"]) for r in planned)
    return {
        "doses": len(counted),
        "planned_doses": len(planned),
        "exposure_deci_pct": total,
        "exposure_pct": format_scaled(total, 10),
        "projected_deci_pct": projected,
        "projected_pct": format_scaled(projected, 10),
        "cap_deci_pct": EXPOSURE_CAP_DECI_PCT,
        "over_cap": total > EXPOSURE_CAP_DECI_PCT,
        "projected_over_cap": projected > EXPOSURE_CAP_DECI_PCT,
        "total_cost_cents": sum(int(r["cost_cents"]) for r in counted),
        "active_doses": [str(r["code"]) for r in counted if r["status"] == "dosed"],
    }


def add_product(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    code = require_code(args.code)
    form = require_choice(args.form, "form", FORMS)
    toast = require_choice(args.toast, "toast", TOASTS)
    origin = require_choice(args.origin, "origin", ORIGINS)
    low, high = RATE_RANGE_G_HL[form]
    rate = (
        _rate_checked(
            form, int_field(args.rate_g_hl, "rate-g-hl", minimum=1, maximum=500)
        )
        if args.rate_g_hl
        else (low + high) // 2
    )
    price = parse_money(args.price_per_kg, "price-per-kg")
    _check(
        0 < price <= MAX_PRICE_CENTS_PER_KG,
        "price-per-kg must be a positive amount",
    )
    stock = (
        int_field(args.stock_grams, "stock-grams", minimum=0, maximum=MAX_STOCK_GRAMS)
        if args.stock_grams
        else 0
    )
    with store.write(args.actor):
        try:
            product_id = insert_row(
                store,
                "oakalt_products",
                code=code,
                name=require_text(args.name, "name"),
                form=form,
                toast=toast,
                origin=origin,
                recommended_rate_g_hl=rate,
                price_cents_per_kg=price,
                stock_grams=stock,
                supplier=optional_text(args.supplier),
                notes=optional_text(args.notes),
                created_at=now_iso(),
            )
        except sqlite3.IntegrityError as exc:
            raise conflict_or_validation(
                exc, f"oak alternative product {code} already exists"
            ) from exc
        _audit(
            store,
            args.actor,
            "product_add",
            "oakalt_products",
            product_id,
            code=code,
            form=form,
            toast=toast,
            stock_grams=stock,
        )
    return {"product": product_view(store, get_product(store, code))}


def restock_product(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    product = get_product(store, args.code)
    grams = int_field(args.grams, "grams", minimum=1, maximum=MAX_STOCK_GRAMS)
    on = on_date(args)
    price = int(product["price_cents_per_kg"])
    if args.price_per_kg:
        price = parse_money(args.price_per_kg, "price-per-kg")
        _check(
            0 < price <= MAX_PRICE_CENTS_PER_KG,
            "price-per-kg must be a positive amount",
        )
    spent = cost_cents(grams, price)
    with store.write(args.actor):
        store.conn.execute(
            "UPDATE oakalt_products SET stock_grams = stock_grams + ?,"
            " price_cents_per_kg = ? WHERE id = ?",
            (grams, price, int(product["id"])),
        )
        restock_id = insert_row(
            store,
            "oakalt_restocks",
            product_id=int(product["id"]),
            grams=grams,
            price_cents_per_kg=price,
            cost_cents=spent,
            on_date=on.isoformat(),
            notes=optional_text(args.notes),
            created_at=now_iso(),
        )
        _audit(
            store,
            args.actor,
            "product_restock",
            "oakalt_products",
            int(product["id"]),
            code=product["code"],
            grams=grams,
            cost_cents=spent,
        )
    view = product_view(store, get_product(store, args.code))
    return {
        "product": view,
        "restock": {
            "id": restock_id,
            "grams": grams,
            "cost_cents": spent,
            "on_date": on.isoformat(),
        },
    }


def add_plan(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    code = require_code(args.code)
    product = get_product(store, args.product)
    lot = get_lot(store, args.lot)
    form = str(product["form"])
    if str(lot["status"]) in ("bottled", "archived"):
        raise TransitionError(
            f"lot {lot['code']} is {lot['status']}; oak alternatives"
            " go into wine still in the cellar"
        )
    volume_ml = int(lot["volume_ml"])
    _check(volume_ml > 0, f"lot {lot['code']} holds no wine to dose")
    rate = (
        _rate_checked(
            form, int_field(args.rate_g_hl, "rate-g-hl", minimum=1, maximum=500)
        )
        if args.rate_g_hl
        else int(product["recommended_rate_g_hl"])
    )
    minimum, default, maximum = CONTACT_DAYS[form]
    contact = (
        int_field(args.contact_days, "contact-days", minimum=1, maximum=365)
        if args.contact_days
        else default
    )
    _check(
        minimum <= contact <= maximum,
        f"{form} contact must be {minimum}-{maximum} days, not {contact}",
    )
    grams = grams_for(rate, volume_ml)
    _check(
        grams >= 1,
        f"at {rate} g/hL this lot needs under a gram; raise the rate",
    )
    planned_on = on_date(args)
    exposure = exposure_deci_pct(form, rate)
    spent = cost_cents(grams, int(product["price_cents_per_kg"]))
    with store.write(args.actor):
        try:
            plan_id = insert_row(
                store,
                "oakalt_plans",
                code=code,
                product_id=int(product["id"]),
                lot_id=int(lot["id"]),
                rate_g_hl=rate,
                volume_ml=volume_ml,
                grams=grams,
                cost_cents=spent,
                exposure_deci_pct=exposure,
                planned_contact_days=contact,
                status="planned",
                planned_on=planned_on.isoformat(),
                dosed_on=None,
                removed_on=None,
                actual_contact_days=None,
                variance_days=None,
                notes=optional_text(args.notes),
                created_at=now_iso(),
            )
        except sqlite3.IntegrityError as exc:
            raise conflict_or_validation(
                exc, f"oak dose plan {code} already exists"
            ) from exc
        _audit(
            store,
            args.actor,
            "plan_add",
            "oakalt_plans",
            plan_id,
            code=code,
            product=product["code"],
            lot=lot["code"],
            grams=grams,
            rate_g_hl=rate,
        )
    view = plan_view(_plan_join(store, plan_id), planned_on)
    view["lot_exposure"] = _lot_exposure(store, int(lot["id"]))
    return {"plan": view}


def dose_plan(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    plan = get_plan(store, args.code)
    if plan["status"] != "planned":
        raise TransitionError(
            f"plan {plan['code']} is {plan['status']}; only a planned"
            " dose can go into the wine"
        )
    joined = _plan_join(store, int(plan["id"]))
    if str(joined["lot_status"]) in ("bottled", "archived"):
        raise TransitionError(
            f"lot {joined['lot_code']} is {joined['lot_status']};"
            " it can no longer be dosed"
        )
    on = on_date(args)
    _check(
        on >= parse_date(str(plan["planned_on"])),
        "a dose cannot go in before its plan was made",
    )
    # The lot may have been racked or topped since planning; the
    # dose is judged on the wine actually there today, so grams,
    # cost and exposure are recomputed from the current volume.
    volume_ml = int(joined["lot_volume_ml"])
    _check(volume_ml > 0, f"lot {joined['lot_code']} holds no wine to dose")
    grams = grams_for(int(plan["rate_g_hl"]), volume_ml)
    _check(grams >= 1, "at this rate the lot needs under a gram of oak")
    product = get_product(store, str(plan["product_id"]))
    stock = int(product["stock_grams"])
    if grams > stock:
        raise InsufficientError(
            f"product {product['code']} has {stock} g on hand;"
            f" this dose needs {grams} g -- restock or lower the rate"
        )
    spent = cost_cents(grams, int(product["price_cents_per_kg"]))
    with store.write(args.actor):
        store.conn.execute(
            "UPDATE oakalt_products SET stock_grams = stock_grams - ?" " WHERE id = ?",
            (grams, int(product["id"])),
        )
        store.conn.execute(
            "UPDATE oakalt_plans SET status = 'dosed', dosed_on = ?,"
            " volume_ml = ?, grams = ?, cost_cents = ? WHERE id = ?",
            (on.isoformat(), volume_ml, grams, spent, int(plan["id"])),
        )
        _audit(
            store,
            args.actor,
            "dose",
            "oakalt_plans",
            int(plan["id"]),
            code=plan["code"],
            product=product["code"],
            lot=joined["lot_code"],
            grams=grams,
            cost_cents=spent,
        )
    view = plan_view(_plan_join(store, int(plan["id"])), on)
    view["stock_grams_remaining"] = stock - grams
    return {"plan": view}


def remove_plan(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    plan = get_plan(store, args.code)
    if plan["status"] != "dosed":
        raise TransitionError(
            f"plan {plan['code']} is {plan['status']}; only oak in"
            " the wine can be removed"
        )
    on = on_date(args)
    dosed = parse_date(str(plan["dosed_on"]))
    _check(on >= dosed, "oak cannot come out before it went in")
    actual = (on - dosed).days
    variance = actual - int(plan["planned_contact_days"])
    joined = _plan_join(store, int(plan["id"]))
    verdict = extraction_status(str(joined["form"]), actual)
    with store.write(args.actor):
        store.conn.execute(
            "UPDATE oakalt_plans SET status = 'removed', removed_on = ?,"
            " actual_contact_days = ?, variance_days = ? WHERE id = ?",
            (on.isoformat(), actual, variance, int(plan["id"])),
        )
        _audit(
            store,
            args.actor,
            "remove",
            "oakalt_plans",
            int(plan["id"]),
            code=plan["code"],
            actual_contact_days=actual,
            variance_days=variance,
            extraction=verdict,
        )
    return {"plan": plan_view(_plan_join(store, int(plan["id"])), on)}


def cancel_plan(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    plan = get_plan(store, args.code)
    if plan["status"] != "planned":
        raise TransitionError(
            f"plan {plan['code']} is {plan['status']}; only a planned"
            " dose can be cancelled -- dosed oak must be removed"
        )
    on = on_date(args)
    with store.write(args.actor):
        store.conn.execute(
            "UPDATE oakalt_plans SET status = 'cancelled' WHERE id = ?",
            (int(plan["id"]),),
        )
        _audit(
            store,
            args.actor,
            "cancel",
            "oakalt_plans",
            int(plan["id"]),
            code=plan["code"],
            on_date=on.isoformat(),
        )
    return {"plan": plan_view(_plan_join(store, int(plan["id"])), on)}


def list_products(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    sql = "SELECT * FROM oakalt_products WHERE 1 = 1"
    params: list[Any] = []
    if args.form:
        sql += " AND form = ?"
        params.append(require_choice(args.form, "form", FORMS))
    rows = store.all(sql + " ORDER BY code", tuple(params))
    return {"products": [product_view(store, row) for row in rows]}


def show_product(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    product = get_product(store, args.code)
    view = product_view(store, product)
    restocks = store.all(
        "SELECT * FROM oakalt_restocks WHERE product_id = ?" " ORDER BY on_date, id",
        (int(product["id"]),),
    )
    view["restocks"] = [row_dict(row) or {} for row in restocks]
    return {"product": view}


def list_plans(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    as_of = parse_date(args.as_of, "as-of") if args.as_of else None
    sql = (
        "SELECT p.id FROM oakalt_plans p"
        " JOIN wine_lots l ON l.id = p.lot_id WHERE 1 = 1"
    )
    params: list[Any] = []
    if args.status:
        sql += " AND p.status = ?"
        params.append(require_choice(args.status, "status", PLAN_STATUSES))
    if args.lot:
        sql += " AND l.code = ? COLLATE NOCASE"
        params.append(args.lot)
    rows = store.all(sql + " ORDER BY p.code", tuple(params))
    return {"plans": [plan_view(_plan_join(store, int(r["id"])), as_of) for r in rows]}


def show_plan(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    as_of = parse_date(args.as_of, "as-of") if args.as_of else None
    plan = get_plan(store, args.code)
    view = plan_view(_plan_join(store, int(plan["id"])), as_of)
    view["lot_exposure"] = _lot_exposure(store, int(plan["lot_id"]))
    return {"plan": view}


def lot_exposure(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    lot = get_lot(store, args.lot)
    as_of = parse_date(args.as_of, "as-of") if args.as_of else None
    rows = store.all(
        "SELECT id FROM oakalt_plans WHERE lot_id = ? ORDER BY code",
        (int(lot["id"]),),
    )
    return {
        "lot_code": lot["code"],
        "lot_status": lot["status"],
        "volume_l": format_scaled(int(lot["volume_ml"]), 1000),
        **_lot_exposure(store, int(lot["id"])),
        "plans": [plan_view(_plan_join(store, int(r["id"])), as_of) for r in rows],
    }


def kinds(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    return {
        "forms": {
            form: {
                "rate_range_g_hl": list(RATE_RANGE_G_HL[form]),
                "contact_days": {
                    "minimum": CONTACT_DAYS[form][0],
                    "default": CONTACT_DAYS[form][1],
                    "maximum": CONTACT_DAYS[form][2],
                },
                "form_factor_permille": FORM_FACTOR_PERMILLE[form],
            }
            for form in FORMS
        },
        "toasts": list(TOASTS),
        "origins": list(ORIGINS),
        "exposure_cap_pct": format_scaled(EXPOSURE_CAP_DECI_PCT, 10),
    }


def report(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    as_of = parse_date(args.as_of, "as-of") if args.as_of else date.today()
    rows = store.all("SELECT id FROM oakalt_plans ORDER BY code")
    plans = [plan_view(_plan_join(store, int(r["id"])), as_of) for r in rows]
    dosed = [p for p in plans if p["status"] == "dosed"]
    overdue = [p for p in dosed if p["overdue"]]
    past_target = [p for p in dosed if "past-target-removal" in p["flags"]]
    due_soon = [p for p in dosed if "removal-due-soon" in p["flags"]]
    lot_rows = store.all(
        "SELECT DISTINCT l.id, l.code FROM wine_lots l"
        " JOIN oakalt_plans p ON p.lot_id = l.id"
        " WHERE p.status IN ('dosed', 'removed') ORDER BY l.code"
    )
    over_cap = []
    for lot in lot_rows:
        exposure = _lot_exposure(store, int(lot["id"]))
        if exposure["over_cap"]:
            over_cap.append({"lot_code": lot["code"], **exposure})
    products = [
        product_view(store, row)
        for row in store.all("SELECT * FROM oakalt_products ORDER BY code")
    ]
    counted = [p for p in plans if p["status"] in ("dosed", "removed")]
    return {
        "as_of": as_of.isoformat(),
        "products": len(products),
        **{
            status: sum(1 for p in plans if p["status"] == status)
            for status in PLAN_STATUSES
        },
        "overdue_removals": overdue,
        "past_target_removals": past_target,
        "removals_due_soon": due_soon,
        "lots_over_exposure_cap": over_cap,
        "stock_short_products": [p for p in products if p["flags"]],
        "total_dosed_grams": sum(int(p["grams"]) for p in counted),
        "total_cost_cents": sum(int(p["cost_cents"]) for p in counted),
        "flagged": [p for p in plans if p["flags"]],
    }


def register(sub: argparse._SubParsersAction[Any]) -> None:
    top = sub.add_parser(
        "oakalt", help="oak alternatives dosing for wine lots"
    ).add_subparsers(dest="oakalt_command", required=True)
    product = top.add_parser("product", help="oak alternative products")
    product_sub = product.add_subparsers(dest="oakalt_product_command", required=True)
    p = product_sub.add_parser("add", help="register an oak product")
    p.add_argument("code")
    p.add_argument("--name", required=True)
    p.add_argument("--form", required=True, choices=FORMS)
    p.add_argument("--toast", required=True, choices=TOASTS)
    p.add_argument("--origin", required=True, choices=ORIGINS)
    p.add_argument("--rate-g-hl")
    p.add_argument("--price-per-kg", required=True)
    p.add_argument("--stock-grams")
    p.add_argument("--supplier")
    p.add_argument("--notes")
    p.set_defaults(handler=add_product)
    p = product_sub.add_parser("list", help="list oak products and stock")
    p.add_argument("--form", choices=FORMS)
    p.set_defaults(handler=list_products)
    p = product_sub.add_parser("show", help="one product with restocks")
    p.add_argument("code")
    p.set_defaults(handler=show_product)
    p = product_sub.add_parser("restock", help="add grams to product stock")
    p.add_argument("code")
    p.add_argument("--grams", required=True)
    p.add_argument("--price-per-kg")
    p.add_argument("--on")
    p.add_argument("--notes")
    p.set_defaults(handler=restock_product)
    plan = top.add_parser("plan", help="oak dose plans")
    plan_sub = plan.add_subparsers(dest="oakalt_plan_command", required=True)
    p = plan_sub.add_parser("add", help="plan a dose for a wine lot")
    p.add_argument("code")
    p.add_argument("--product", required=True)
    p.add_argument("--lot", required=True)
    p.add_argument("--rate-g-hl")
    p.add_argument("--contact-days")
    p.add_argument("--on")
    p.add_argument("--notes")
    p.set_defaults(handler=add_plan)
    p = plan_sub.add_parser("list", help="list dose plans")
    p.add_argument("--status", choices=PLAN_STATUSES)
    p.add_argument("--lot")
    p.add_argument("--as-of")
    p.set_defaults(handler=list_plans)
    p = plan_sub.add_parser("show", help="one dose plan in detail")
    p.add_argument("code")
    p.add_argument("--as-of")
    p.set_defaults(handler=show_plan)
    p = top.add_parser("dose", help="put a planned dose into the wine")
    p.add_argument("code")
    p.add_argument("--on")
    p.set_defaults(handler=dose_plan)
    p = top.add_parser("remove", help="record removing dosed oak")
    p.add_argument("code")
    p.add_argument("--on")
    p.set_defaults(handler=remove_plan)
    p = top.add_parser("cancel", help="cancel a planned dose")
    p.add_argument("code")
    p.add_argument("--on")
    p.set_defaults(handler=cancel_plan)
    p = top.add_parser("exposure", help="cumulative oak exposure of a lot")
    p.add_argument("lot")
    p.add_argument("--as-of")
    p.set_defaults(handler=lot_exposure)
    p = top.add_parser("kinds", help="forms, rate bands and contact windows")
    p.set_defaults(handler=kinds)
    p = top.add_parser("report", help="overdue removals, cap and stock")
    p.add_argument("--as-of")
    p.set_defaults(handler=report)
