"""Label approvals: one wine, one market, one lawful label at a time.

A label that is legal at home can be illegal across a border, and
the differences are arithmetic, not taste. This module keeps each
market's bargain exact:

* A design is one wine and vintage dressed for one market, with
  the declared alcohol, the measured alcohol behind it, net
  contents, allergen declarations, total SO2, and the market's
  extra furniture (ingredients and nutrition with an e-label QR
  for the EU, the government warning for the US, and so on).
* Drafts may be incomplete; submission may not. Submitting runs
  the market checklist: declared alcohol inside the market's
  tolerance of the measured value, a lawful nominal quantity for
  that market, sulfites declared whenever total SO2 passes the
  10 mg/L threshold, and every market-required element present.
* Designs move draft -> in_review -> approved or rejected. A
  rejected design returns to draft with the reason kept, so the
  fix is made against the objection, not from memory.
* A revision is a new version superseding an approved design for
  the same wine, vintage and market; the old version is only
  superseded when the new one is approved, so the estate always
  has exactly one lawful label per market. Retiring an approved
  design with no successor is refused while printed labels of it
  remain on hand -- they would be stranded stock.
* Print runs belong to approved designs only. Labels are drawn
  for bottling or wasted on the line; draws can never pass what
  was printed, and a waste share past a twentieth is flagged,
  because label waste is usually a setup problem wearing a
  consumables costume.
* The report carries designs by status and market, label stock
  and its value, waste share, stale reviews and approved designs
  running low on printed labels.
"""

from __future__ import annotations

import argparse
import sqlite3
from datetime import date
from typing import Any

from caskly.common import entity_auditor, insert_row, int_field, on_date, resolve_ref
from caskly.errors import TransitionError, ValidationError, conflict_or_validation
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
    require_text,
)

STATUSES = ("draft", "in_review", "approved", "rejected", "superseded", "retired")
MARKETS = ("eu", "uk", "us", "ca", "au", "jp", "domestic")
ALLERGENS = ("sulfites", "egg", "milk", "fish", "nuts", "gluten")
# Declared-vs-measured alcohol tolerance in tenths of a percent
# by volume. The US band widens above 14% (see tolerance_x10).
TOLERANCE_X10 = {
    "eu": 5,
    "uk": 5,
    "us": 10,
    "ca": 10,
    "au": 15,
    "jp": 10,
    "domestic": 5,
}
US_HIGH_ABV_X10 = 140
US_HIGH_TOLERANCE_X10 = 15
# Lawful nominal quantities (ml) per market; domestic accepts the
# union the estate bottles in.
NOMINAL_ML = {
    "eu": (100, 187, 250, 375, 500, 750, 1000, 1500, 3000, 5000),
    "uk": (100, 187, 250, 375, 500, 750, 1000, 1500, 3000),
    "us": (100, 187, 250, 355, 375, 500, 750, 1000, 1500, 3000, 4000),
    "ca": (200, 250, 375, 500, 750, 1000, 1500, 3000, 4000),
    "au": (187, 250, 375, 500, 750, 1000, 1500, 2000, 3000),
    "jp": (180, 300, 360, 500, 720, 750, 1000, 1500, 1800),
    "domestic": (100, 187, 250, 375, 500, 750, 1000, 1500, 3000, 5000),
}
# Elements a market demands on the label before submission.
REQUIRED_ELEMENTS = {
    "eu": ("ingredients", "nutrition", "qr"),
    "uk": ("ingredients", "nutrition"),
    "us": ("warning",),
    "ca": ("warning", "bilingual"),
    "au": ("warning", "standard_drinks"),
    "jp": ("importer",),
    "domestic": (),
}
ELEMENTS = (
    "ingredients",
    "nutrition",
    "qr",
    "warning",
    "bilingual",
    "standard_drinks",
    "importer",
)
# Total SO2 (mg/L) above which sulfites must be declared.
SULFITE_THRESHOLD_MG_L = 10
# Waste share past this percent of a design's prints is flagged.
WASTE_FLAG_PCT = 5
# An in-review design older than this many days is stale; an
# approved design with fewer printed labels than this is low.
STALE_REVIEW_DAYS = 30
LOW_STOCK_LABELS = 500
MAX_LABELS = 10_000_000

_audit = entity_auditor("labels")


def _check(condition: bool, message: str) -> None:
    if not condition:
        raise ValidationError(message)


def tolerance_x10(market: str, measured_x10: int) -> int:
    """Alcohol tolerance for a market, in tenths of a percent.

    Pure arithmetic so the bands unit-test without a database:
    the US allows a full point up to 14% and a point and a half
    above it; every other market reads its flat band.
    """
    if market == "us" and measured_x10 > US_HIGH_ABV_X10:
        return US_HIGH_TOLERANCE_X10
    return TOLERANCE_X10[market]


def submission_problems(row: sqlite3.Row) -> list[str]:
    """Every reason a design may not be submitted, in reading order."""
    market = str(row["market"])
    problems: list[str] = []
    declared = int(row["declared_abv_x10"])
    measured = int(row["measured_abv_x10"])
    band = tolerance_x10(market, measured)
    if abs(declared - measured) > band:
        problems.append(
            f"declared {format_scaled(declared, 10)}% is outside the"
            f" {market} tolerance of {format_scaled(band, 10)} points"
            f" around the measured {format_scaled(measured, 10)}%"
        )
    if int(row["net_ml"]) not in NOMINAL_ML[market]:
        problems.append(
            f"net contents {row['net_ml']} ml is not a lawful {market}"
            f" quantity {list(NOMINAL_ML[market])}"
        )
    allergens = [a for a in str(row["allergens"]).split(",") if a]
    if int(row["so2_mg_l"]) > SULFITE_THRESHOLD_MG_L and "sulfites" not in allergens:
        problems.append(
            f"total SO2 {row['so2_mg_l']} mg/L passes"
            f" {SULFITE_THRESHOLD_MG_L} mg/L but sulfites are not declared"
        )
    elements = {e for e in str(row["elements"]).split(",") if e}
    for element in REQUIRED_ELEMENTS[market]:
        if element not in elements:
            problems.append(f"{market} labels require the {element} element")
    if "qr" in REQUIRED_ELEMENTS[market] and not str(row["qr_url"]).strip():
        problems.append("the e-label QR element needs a --qr-url")
    return problems


def get_design(store: Store, ref: str) -> sqlite3.Row:
    return resolve_ref(store, "SELECT * FROM label_designs", ref, "label design")


def _prints(store: Store, design_id: int) -> list[sqlite3.Row]:
    return store.all(
        "SELECT * FROM label_prints WHERE design_id = ? ORDER BY printed_on, id",
        (design_id,),
    )


def _draws(store: Store, design_id: int) -> list[sqlite3.Row]:
    return store.all(
        "SELECT * FROM label_draws WHERE design_id = ? ORDER BY drawn_on, id",
        (design_id,),
    )


def _stock(store: Store, design_id: int) -> tuple[int, int, int, int]:
    """Printed, used, wasted and on-hand label counts."""
    printed = sum(int(p["quantity"]) for p in _prints(store, design_id))
    draws = _draws(store, design_id)
    used = sum(int(d["quantity"]) for d in draws if d["kind"] == "use")
    wasted = sum(int(d["quantity"]) for d in draws if d["kind"] == "waste")
    return printed, used, wasted, printed - used - wasted


def design_view(
    store: Store, row: sqlite3.Row, as_of: date | None = None
) -> dict[str, Any]:
    today = as_of or date.today()
    data = row_dict(row) or {}
    data["declared_abv"] = format_scaled(int(data.pop("declared_abv_x10")), 10)
    data["measured_abv"] = format_scaled(int(data.pop("measured_abv_x10")), 10)
    data["allergens"] = [a for a in str(row["allergens"]).split(",") if a]
    data["elements"] = [e for e in str(row["elements"]).split(",") if e]
    printed, used, wasted, on_hand = _stock(store, int(row["id"]))
    data["labels_printed"] = printed
    data["labels_used"] = used
    data["labels_wasted"] = wasted
    data["labels_on_hand"] = on_hand
    data["waste_pct"] = percent(wasted, printed)
    unit_cost = int(row["last_unit_cost_cents"])
    data["stock_value"] = format_money(on_hand * unit_cost)
    data["submission_problems"] = (
        submission_problems(row) if row["status"] in ("draft", "rejected") else []
    )
    flags: list[str] = []
    if row["status"] == "in_review" and row["submitted_on"]:
        age = (today - parse_date(str(row["submitted_on"]))).days
        if age > STALE_REVIEW_DAYS:
            flags.append("review-stale")
    if row["status"] == "approved" and on_hand < LOW_STOCK_LABELS:
        flags.append("label-stock-low")
    if printed and wasted * 100 > printed * WASTE_FLAG_PCT:
        flags.append("waste-high")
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
            f"UPDATE label_designs SET {assignments} WHERE id = ?",  # noqa: S608
            (*columns.values(), int(row["id"])),
        )
        _audit(
            store,
            args.actor,
            action,
            "label_designs",
            int(row["id"]),
            code=row["code"],
            **(audit or {}),
        )
    return {"design": design_view(store, get_design(store, str(row["code"])), as_of)}


def _parse_list(value: str | None, field: str, allowed: tuple[str, ...]) -> str:
    items = [item.strip() for item in (value or "").split(",") if item.strip()]
    for item in items:
        require_choice(item, field, allowed)
    _check(len(items) == len(set(items)), f"{field} repeats an entry")
    return ",".join(items)


def add_design(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    code = require_code(args.code)
    market = require_choice(args.market, "market", MARKETS)
    vintage = int_field(args.vintage, "vintage", minimum=1900, maximum=2100)
    declared = parse_scaled(
        args.declared_abv, "declared-abv", 10, minimum=0, maximum=300
    )
    measured = parse_scaled(
        args.measured_abv, "measured-abv", 10, minimum=0, maximum=300
    )
    net_ml = int_field(args.net_ml, "net-ml", minimum=1, maximum=30000)
    so2 = int_field(args.so2_mg_l, "so2-mg-l", minimum=0, maximum=1000)
    allergens = _parse_list(args.allergens, "allergens", ALLERGENS)
    elements = _parse_list(args.elements, "elements", ELEMENTS)
    supersedes_id: int | None = None
    version_no = 1
    if args.supersedes:
        old = get_design(store, args.supersedes)
        _check(
            old["status"] == "approved",
            f"design {old['code']} is {old['status']}; only an approved"
            " design is revised",
        )
        _check(
            old["wine"].lower() == args.wine.strip().lower()
            and int(old["vintage"]) == vintage
            and old["market"] == market,
            "a revision keeps the wine, vintage and market of the"
            " design it supersedes",
        )
        supersedes_id = int(old["id"])
        version_no = int(old["version_no"]) + 1
    with store.write(args.actor):
        try:
            design_id = insert_row(
                store,
                "label_designs",
                code=code,
                wine=require_text(args.wine, "wine"),
                vintage=vintage,
                market=market,
                language=require_text(args.language, "language"),
                declared_abv_x10=declared,
                measured_abv_x10=measured,
                net_ml=net_ml,
                allergens=allergens,
                so2_mg_l=so2,
                elements=elements,
                qr_url=optional_text(args.qr_url),
                bottler=optional_text(args.bottler),
                version_no=version_no,
                supersedes_id=supersedes_id,
                notes=optional_text(args.notes),
                created_at=now_iso(),
            )
        except sqlite3.IntegrityError as exc:
            raise conflict_or_validation(
                exc, f"label design {code} already exists"
            ) from exc
        _audit(
            store,
            args.actor,
            "add",
            "label_designs",
            design_id,
            code=code,
            wine=args.wine,
            vintage=vintage,
            market=market,
            version_no=version_no,
        )
    return {"design": design_view(store, get_design(store, code), on_date(args))}


def submit(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    row = get_design(store, args.code)
    if row["status"] not in ("draft", "rejected"):
        raise TransitionError(
            f"design {row['code']} is {row['status']}; only a draft"
            " (or a rejected design, fixed) is submitted"
        )
    problems = submission_problems(row)
    _check(
        not problems,
        "not submittable: " + "; ".join(problems),
    )
    return _save(
        store,
        args,
        row,
        "submit",
        on_date(args),
        status="in_review",
        submitted_on=on_date(args).isoformat(),
        decision_reason="",
    )


def approve(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    row = get_design(store, args.code)
    if row["status"] != "in_review":
        raise TransitionError(
            f"design {row['code']} is {row['status']}; only an in-review"
            " design is approved"
        )
    problems = submission_problems(row)
    _check(not problems, "no longer submittable: " + "; ".join(problems))
    decided = on_date(args)
    with store.write(args.actor):
        store.conn.execute(
            "UPDATE label_designs SET status = 'approved', decided_on = ?"
            " WHERE id = ?",
            (decided.isoformat(), int(row["id"])),
        )
        if row["supersedes_id"]:
            store.conn.execute(
                "UPDATE label_designs SET status = 'superseded'"
                " WHERE id = ? AND status = 'approved'",
                (int(row["supersedes_id"]),),
            )
        _audit(
            store,
            args.actor,
            "approve",
            "label_designs",
            int(row["id"]),
            code=row["code"],
            market=row["market"],
            version_no=int(row["version_no"]),
        )
    return {"design": design_view(store, get_design(store, args.code), decided)}


def reject(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    row = get_design(store, args.code)
    if row["status"] != "in_review":
        raise TransitionError(
            f"design {row['code']} is {row['status']}; only an in-review"
            " design is rejected"
        )
    return _save(
        store,
        args,
        row,
        "reject",
        on_date(args),
        audit={"reason": require_text(args.reason, "reason")},
        status="rejected",
        decided_on=on_date(args).isoformat(),
        decision_reason=require_text(args.reason, "reason"),
    )


def amend(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    """Fix a draft or rejected design against its objection."""
    row = get_design(store, args.code)
    if row["status"] not in ("draft", "rejected"):
        raise TransitionError(
            f"design {row['code']} is {row['status']}; only a draft or"
            " rejected design is amended"
        )
    columns: dict[str, Any] = {}
    if args.declared_abv:
        columns["declared_abv_x10"] = parse_scaled(
            args.declared_abv, "declared-abv", 10, minimum=0, maximum=300
        )
    if args.measured_abv:
        columns["measured_abv_x10"] = parse_scaled(
            args.measured_abv, "measured-abv", 10, minimum=0, maximum=300
        )
    if args.net_ml:
        columns["net_ml"] = int_field(args.net_ml, "net-ml", minimum=1, maximum=30000)
    if args.so2_mg_l:
        columns["so2_mg_l"] = int_field(
            args.so2_mg_l, "so2-mg-l", minimum=0, maximum=1000
        )
    if args.allergens is not None:
        columns["allergens"] = _parse_list(args.allergens, "allergens", ALLERGENS)
    if args.elements is not None:
        columns["elements"] = _parse_list(args.elements, "elements", ELEMENTS)
    if args.qr_url is not None:
        columns["qr_url"] = optional_text(args.qr_url)
    _check(bool(columns), "nothing to amend; name a field to change")
    return _save(store, args, row, "amend", on_date(args), **columns)


def retire(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    row = get_design(store, args.code)
    if row["status"] != "approved":
        raise TransitionError(
            f"design {row['code']} is {row['status']}; only an approved"
            " design retires"
        )
    _, _, _, on_hand = _stock(store, int(row["id"]))
    _check(
        on_hand == 0,
        f"{on_hand} printed labels of {row['code']} remain on hand;"
        " draw or waste them before retiring the design",
    )
    return _save(
        store,
        args,
        row,
        "retire",
        on_date(args),
        audit={"reason": require_text(args.reason, "reason")},
        status="retired",
        decision_reason=require_text(args.reason, "reason"),
    )


def print_labels(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    row = get_design(store, args.code)
    if row["status"] != "approved":
        raise TransitionError(
            f"design {row['code']} is {row['status']}; labels print"
            " only from an approved design"
        )
    quantity = int_field(args.quantity, "quantity", minimum=1, maximum=MAX_LABELS)
    unit_cost = parse_money(args.unit_cost, "unit-cost")
    _check(unit_cost >= 0, "unit-cost cannot be negative")
    printed_on = on_date(args)
    with store.write(args.actor):
        insert_row(
            store,
            "label_prints",
            design_id=int(row["id"]),
            printed_on=printed_on.isoformat(),
            quantity=quantity,
            printer=require_text(args.printer, "printer"),
            unit_cost_cents=unit_cost,
            notes=optional_text(args.notes),
            created_at=now_iso(),
        )
        store.conn.execute(
            "UPDATE label_designs SET last_unit_cost_cents = ? WHERE id = ?",
            (unit_cost, int(row["id"])),
        )
        _audit(
            store,
            args.actor,
            "print",
            "label_designs",
            int(row["id"]),
            code=row["code"],
            quantity=quantity,
            unit_cost=format_money(unit_cost),
        )
    return {"design": design_view(store, get_design(store, args.code), printed_on)}


def draw(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    row = get_design(store, args.code)
    kind = require_choice(args.kind, "kind", ("use", "waste"))
    quantity = int_field(args.quantity, "quantity", minimum=1, maximum=MAX_LABELS)
    _, _, _, on_hand = _stock(store, int(row["id"]))
    _check(
        quantity <= on_hand,
        f"drawing {quantity} labels passes the {on_hand} on hand",
    )
    if kind == "waste":
        require_text(args.reason, "reason")
    drawn_on = on_date(args)
    with store.write(args.actor):
        insert_row(
            store,
            "label_draws",
            design_id=int(row["id"]),
            drawn_on=drawn_on.isoformat(),
            kind=kind,
            quantity=quantity,
            purpose=optional_text(args.purpose),
            reason=optional_text(args.reason),
            created_at=now_iso(),
        )
        _audit(
            store,
            args.actor,
            "draw",
            "label_designs",
            int(row["id"]),
            code=row["code"],
            kind=kind,
            quantity=quantity,
        )
    return {"design": design_view(store, get_design(store, args.code), drawn_on)}


def list_designs(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    sql = "SELECT * FROM label_designs WHERE 1 = 1"
    params: list[Any] = []
    if args.status:
        sql += " AND status = ?"
        params.append(require_choice(args.status, "status", STATUSES))
    if args.market:
        sql += " AND market = ?"
        params.append(require_choice(args.market, "market", MARKETS))
    if args.wine:
        sql += " AND wine = ? COLLATE NOCASE"
        params.append(args.wine)
    as_of = parse_date(args.as_of, "as-of") if args.as_of else date.today()
    rows = store.all(sql + " ORDER BY wine, vintage, market, version_no", tuple(params))
    return {"designs": [design_view(store, row, as_of) for row in rows]}


def show_design(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    row = get_design(store, args.code)
    as_of = parse_date(args.as_of, "as-of") if args.as_of else date.today()
    prints = []
    for item in _prints(store, int(row["id"])):
        entry = row_dict(item) or {}
        entry["unit_cost"] = format_money(int(entry.pop("unit_cost_cents")))
        entry["total_cost"] = format_money(
            int(item["quantity"]) * int(item["unit_cost_cents"])
        )
        prints.append(entry)
    draws = [row_dict(item) or {} for item in _draws(store, int(row["id"]))]
    return {
        "design": design_view(store, row, as_of),
        "prints": prints,
        "draws": draws,
    }


def kinds(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    return {
        "markets": list(MARKETS),
        "allergens": list(ALLERGENS),
        "elements": list(ELEMENTS),
        "tolerance_pct": {
            market: format_scaled(band, 10) for market, band in TOLERANCE_X10.items()
        },
        "us_high_abv_tolerance_pct": format_scaled(US_HIGH_TOLERANCE_X10, 10),
        "nominal_ml": {m: list(sizes) for m, sizes in NOMINAL_ML.items()},
        "required_elements": {
            m: list(elements) for m, elements in REQUIRED_ELEMENTS.items()
        },
        "sulfite_threshold_mg_l": SULFITE_THRESHOLD_MG_L,
        "waste_flag_pct": WASTE_FLAG_PCT,
        "stale_review_days": STALE_REVIEW_DAYS,
        "low_stock_labels": LOW_STOCK_LABELS,
    }


def report(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    as_of = parse_date(args.as_of, "as-of") if args.as_of else date.today()
    rows = store.all(
        "SELECT * FROM label_designs ORDER BY wine, vintage, market, version_no"
    )
    views = [design_view(store, row, as_of) for row in rows]
    printed = sum(v["labels_printed"] for v in views)
    wasted = sum(v["labels_wasted"] for v in views)
    stock_value = sum(
        v["labels_on_hand"] * int(row["last_unit_cost_cents"])
        for v, row in zip(views, rows, strict=True)
    )
    return {
        "as_of": as_of.isoformat(),
        "designs": len(views),
        **{s: sum(1 for v in views if v["status"] == s) for s in STATUSES},
        "by_market": {
            m: sum(1 for v in views if v["market"] == m and v["status"] == "approved")
            for m in MARKETS
        },
        "labels_on_hand": sum(v["labels_on_hand"] for v in views),
        "labels_used": sum(v["labels_used"] for v in views),
        "waste_pct": percent(wasted, printed),
        "stock_value": format_money(stock_value),
        "flagged": [v for v in views if v["flags"]],
    }


def register(sub: argparse._SubParsersAction[Any]) -> None:
    top = sub.add_parser(
        "labels", help="label approvals per market: submit, approve, print"
    ).add_subparsers(dest="labels_command", required=True)
    p = top.add_parser("add", help="draft a label design for one market")
    p.add_argument("code")
    p.add_argument("--wine", required=True)
    p.add_argument("--vintage", required=True)
    p.add_argument("--market", required=True, choices=MARKETS)
    p.add_argument("--language", default="en")
    p.add_argument("--declared-abv", required=True, help="alcohol printed, % vol")
    p.add_argument("--measured-abv", required=True, help="alcohol measured, % vol")
    p.add_argument("--net-ml", default="750")
    p.add_argument("--allergens", help="comma list, e.g. sulfites,egg")
    p.add_argument("--so2-mg-l", default="0", help="total SO2 in the wine")
    p.add_argument("--elements", help="comma list of label elements present")
    p.add_argument("--qr-url", help="e-label QR target")
    p.add_argument("--bottler")
    p.add_argument("--supersedes", help="approved design code this revises")
    p.add_argument("--on", help="drafted YYYY-MM-DD")
    p.add_argument("--notes")
    p.set_defaults(handler=add_design)
    p = top.add_parser("amend", help="fix a draft or rejected design")
    p.add_argument("code")
    p.add_argument("--declared-abv")
    p.add_argument("--measured-abv")
    p.add_argument("--net-ml")
    p.add_argument("--so2-mg-l")
    p.add_argument("--allergens")
    p.add_argument("--elements")
    p.add_argument("--qr-url")
    p.add_argument("--on")
    p.set_defaults(handler=amend)
    p = top.add_parser("submit", help="run the market checklist and submit")
    p.add_argument("code")
    p.add_argument("--on")
    p.set_defaults(handler=submit)
    p = top.add_parser("approve", help="approve an in-review design")
    p.add_argument("code")
    p.add_argument("--on")
    p.set_defaults(handler=approve)
    p = top.add_parser("reject", help="reject an in-review design, with reason")
    p.add_argument("code")
    p.add_argument("--reason", required=True)
    p.add_argument("--on")
    p.set_defaults(handler=reject)
    p = top.add_parser("retire", help="retire an approved design")
    p.add_argument("code")
    p.add_argument("--reason", required=True)
    p.add_argument("--on")
    p.set_defaults(handler=retire)
    p = top.add_parser("print", help="print labels from an approved design")
    p.add_argument("code")
    p.add_argument("--quantity", required=True)
    p.add_argument("--printer", required=True)
    p.add_argument("--unit-cost", required=True, help="cost per label")
    p.add_argument("--on")
    p.add_argument("--notes")
    p.set_defaults(handler=print_labels)
    p = top.add_parser("draw", help="draw labels for bottling or waste")
    p.add_argument("code")
    p.add_argument("--kind", required=True, choices=("use", "waste"))
    p.add_argument("--quantity", required=True)
    p.add_argument("--purpose")
    p.add_argument("--reason", help="required for waste")
    p.add_argument("--on")
    p.set_defaults(handler=draw)
    p = top.add_parser("list", help="list label designs")
    p.add_argument("--status", choices=STATUSES)
    p.add_argument("--market", choices=MARKETS)
    p.add_argument("--wine")
    p.add_argument("--as-of")
    p.set_defaults(handler=list_designs)
    p = top.add_parser("show", help="one design with prints and draws")
    p.add_argument("code")
    p.add_argument("--as-of")
    p.set_defaults(handler=show_design)
    p = top.add_parser("kinds", help="markets, tolerances and checklists")
    p.set_defaults(handler=kinds)
    p = top.add_parser("report", help="label approvals and stock by market")
    p.add_argument("--as-of")
    p.set_defaults(handler=report)
