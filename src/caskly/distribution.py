"""Wholesale distribution: distributors, agreements, shipments, rebates.

This module is the wholesale book: who may sell the estate's wine
in which territory, on what margin, discount and minimum-volume
terms, what cases actually shipped to them, how fast those cases
deplete in their market, and what volume rebate the estate owes
when a tier is earned. It is deliberately not the sales module,
which takes orders from customers, nor shipping, which moves
parcels. Sales asks "who ordered what?"; distribution asks "who
holds the territory, are they selling through or warehousing, is
the minimum being met, and what rebate liability has the volume
created?" An order book answers none of that.

* Distributors are the counterparties, with a home territory and
  country; agreements are the contracts. An agreement states its
  territory, exclusivity, term, margin and discount percentages,
  a minimum annual case commitment and up to two rebate tiers.
  The economics are checked as economics: margin plus discount
  may not pass sixty percent (past that the estate is paying to
  be distributed), rebate tiers must actually ascend -- the
  higher threshold earns the higher rate -- and an exclusive
  agreement without a minimum commitment is refused, because
  exclusivity for nothing is just a locked door.
* Exclusivity is enforced where it bites, at activation: an
  exclusive agreement may not activate over a territory where
  another active agreement already runs for an overlapping term,
  and no agreement may activate into a territory an active
  exclusive already holds. Territories match case-insensitively
  with whitespace folded, so "North  Coast" and "north coast"
  are the same ground. The lifecycle runs draft -> active ->
  suspended -> active, with expired and terminated exits; a
  suspended distributor takes no shipments, and expiry is a
  state the report can see coming ninety days out.
* Shipments draw on finished stock exactly the way sales orders
  do, because the cases are the same cases: planning a shipment
  reserves cases (on hand minus reserved is what may be
  promised), shipping draws them down, cancelling a planned
  shipment releases the reservation. A shipment prices itself
  from its list price per case less the agreement discount, in
  integer cents, and states its margin value at the agreement
  margin. Shipments belong to active agreements inside their
  term; a shipment dated outside the term is refused rather
  than backdated into compliance.
* Depletions are the sell-through truth: per agreement, period
  and optionally stock line, how many cases the distributor
  actually sold onward. Cumulative depletions may not pass
  cumulative delivered cases -- a distributor cannot deplete
  wine it never received -- and the difference is the stock
  sitting in their warehouse, which the report states plainly
  next to the shipped figure.
* Rebates are earned, not estimated: for a calendar year, the
  delivered cases select the tier, the year's net shipment value
  is the basis, and the amount derives in integer cents. One
  live rebate per agreement and year -- earning twice is a
  conflict, not a bonus -- and the lifecycle runs earned ->
  approved -> paid with a payment reference, voiding only
  before approval. Unpaid earned and approved rebates are the
  liability the report totals.
* The report folds the wholesale book together: agreements by
  status, agreements expiring within ninety days, cases shipped
  against depleted against sitting at distributors, minimum
  commitment attainment for the year, rebate liability, and
  territories held exclusively.
"""

from __future__ import annotations

import argparse
import sqlite3
from datetime import date
from typing import Any

from caskly.common import entity_auditor, on_date, resolve_ref
from caskly.errors import (
    InsufficientError,
    TransitionError,
    ValidationError,
    conflict_or_validation,
)
from caskly.stock import get_stock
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
    require_code,
    require_int,
    require_text,
)

DISTRIBUTOR_STATUSES = ("active", "suspended", "terminated")
AGREEMENT_STATUSES = ("draft", "active", "suspended", "expired", "terminated")
LIVE_AGREEMENT_STATUSES = ("draft", "active", "suspended")
MAX_MARGIN_PLUS_DISCOUNT_DECI_PCT = 600
MAX_TERM_DAYS = 3653
EXPIRING_SOON_DAYS = 90

SHIPMENT_STATUSES = ("planned", "shipped", "delivered", "cancelled")
DEPLETION_STATUSES = ("recorded", "void")
REBATE_STATUSES = ("earned", "approved", "paid", "void")

_audit = entity_auditor("distribution")


def _int_field(value: str, field: str, *, minimum: int, maximum: int) -> int:
    return require_int(
        parse_scaled(value, field, 1), field, minimum=minimum, maximum=maximum
    )


def _deci_pct(value: str, field: str) -> int:
    return parse_scaled(value, field, 10, minimum=0, maximum=1000)


def _territory_key(territory: str) -> str:
    return " ".join(territory.strip().lower().split())


_DISTRIBUTOR_SELECT = "SELECT * FROM distributors"
_AGREEMENT_SELECT = (
    "SELECT a.*, d.code AS distributor_code, d.name AS distributor_name,"
    " d.status AS distributor_status"
    " FROM distribution_agreements a"
    " JOIN distributors d ON d.id = a.distributor_id"
)
_SHIPMENT_SELECT = (
    "SELECT s.*, a.code AS agreement_code, a.territory AS territory,"
    " a.discount_deci_pct AS agreement_discount_deci_pct,"
    " a.margin_deci_pct AS agreement_margin_deci_pct,"
    " d.code AS distributor_code, st.code AS stock_code,"
    " st.cases_on_hand AS stock_cases_on_hand,"
    " st.cases_reserved AS stock_cases_reserved,"
    " l.code AS lot_code"
    " FROM distribution_shipments s"
    " JOIN distribution_agreements a ON a.id = s.agreement_id"
    " JOIN distributors d ON d.id = a.distributor_id"
    " JOIN finished_stock st ON st.id = s.stock_id"
    " JOIN wine_lots l ON l.id = st.lot_id"
)
_DEPLETION_SELECT = (
    "SELECT x.*, a.code AS agreement_code, d.code AS distributor_code,"
    " st.code AS stock_code"
    " FROM distribution_depletions x"
    " JOIN distribution_agreements a ON a.id = x.agreement_id"
    " JOIN distributors d ON d.id = a.distributor_id"
    " LEFT JOIN finished_stock st ON st.id = x.stock_id"
)
_REBATE_SELECT = (
    "SELECT r.*, a.code AS agreement_code, d.code AS distributor_code"
    " FROM distribution_rebates r"
    " JOIN distribution_agreements a ON a.id = r.agreement_id"
    " JOIN distributors d ON d.id = a.distributor_id"
)


def get_distributor(store: Store, ref: str) -> sqlite3.Row:
    return resolve_ref(store, _DISTRIBUTOR_SELECT, ref, "distributor")


def get_agreement(store: Store, ref: str) -> sqlite3.Row:
    return resolve_ref(
        store, _AGREEMENT_SELECT, ref, "distribution agreement", key="a.code"
    )


def get_shipment(store: Store, ref: str) -> sqlite3.Row:
    return resolve_ref(
        store, _SHIPMENT_SELECT, ref, "distribution shipment", key="s.code"
    )


def get_depletion(store: Store, ref: str) -> sqlite3.Row:
    return resolve_ref(store, _DEPLETION_SELECT, ref, "depletion report", key="x.code")


def get_rebate(store: Store, ref: str) -> sqlite3.Row:
    return resolve_ref(store, _REBATE_SELECT, ref, "rebate", key="r.code")


def _agreement_totals(store: Store, agreement_id: int) -> dict[str, int]:
    row = store.one(
        "SELECT"
        " COALESCE(SUM(CASE WHEN status IN ('shipped', 'delivered')"
        "   THEN cases ELSE 0 END), 0) AS shipped_cases,"
        " COALESCE(SUM(CASE WHEN status = 'delivered'"
        "   THEN cases ELSE 0 END), 0) AS delivered_cases,"
        " COALESCE(SUM(CASE WHEN status = 'planned'"
        "   THEN cases ELSE 0 END), 0) AS planned_cases,"
        " COALESCE(SUM(CASE WHEN status IN ('shipped', 'delivered')"
        "   THEN net_value_cents ELSE 0 END), 0) AS net_value_cents"
        " FROM distribution_shipments WHERE agreement_id = ?",
        (agreement_id,),
    )
    depleted = int(
        store.scalar(
            "SELECT COALESCE(SUM(cases_depleted), 0)"
            " FROM distribution_depletions"
            " WHERE agreement_id = ? AND status = 'recorded'",
            (agreement_id,),
        )
        or 0
    )
    return {
        "shipped_cases": int(row["shipped_cases"]) if row else 0,
        "delivered_cases": int(row["delivered_cases"]) if row else 0,
        "planned_cases": int(row["planned_cases"]) if row else 0,
        "net_value_cents": int(row["net_value_cents"]) if row else 0,
        "depleted_cases": depleted,
        "at_distributor_cases": (int(row["delivered_cases"]) if row else 0) - depleted,
    }


def distributor_view(store: Store, row: sqlite3.Row) -> dict[str, Any]:
    data = row_dict(row) or {}
    agreements = store.all(
        _AGREEMENT_SELECT + " WHERE a.distributor_id = ? ORDER BY a.starts_on, a.id",
        (int(data["id"]),),
    )
    data["agreements"] = len(agreements)
    data["active_agreements"] = sum(
        1 for item in agreements if item["status"] == "active"
    )
    for field in ("contact_email", "suspend_reason", "notes"):
        data[field] = data[field] or None
    return data


def agreement_view(
    store: Store, row: sqlite3.Row, *, as_of: date | None = None
) -> dict[str, Any]:
    data = row_dict(row) or {}
    data["exclusive"] = bool(data["exclusive"])
    margin = int(data.pop("margin_deci_pct"))
    discount = int(data.pop("discount_deci_pct"))
    data["margin_pct"] = format_scaled(margin, 10)
    data["discount_pct"] = format_scaled(discount, 10)
    for tier in (1, 2):
        cases = data.pop(f"rebate_tier{tier}_cases")
        rate = data.pop(f"rebate_tier{tier}_deci_pct")
        data[f"rebate_tier{tier}_cases"] = None if cases is None else int(cases)
        data[f"rebate_tier{tier}_pct"] = (
            None if rate is None else format_scaled(int(rate), 10)
        )
    starts = parse_date(str(data["starts_on"]))
    ends = parse_date(str(data["ends_on"]))
    data["term_days"] = (ends - starts).days + 1
    reference = as_of or date.today()
    data["days_to_expiry"] = (ends - reference).days
    data["expiring_soon"] = bool(
        data["status"] == "active"
        and 0 <= (ends - reference).days <= EXPIRING_SOON_DAYS
    )
    totals = _agreement_totals(store, int(data["id"]))
    data.update(totals)
    data["net_value"] = format_money(totals["net_value_cents"])
    minimum = int(data["min_annual_cases"])
    year_cases = int(
        store.scalar(
            "SELECT COALESCE(SUM(cases), 0) FROM distribution_shipments"
            " WHERE agreement_id = ? AND status IN ('shipped', 'delivered')"
            " AND substr(COALESCE(shipped_on, planned_on), 1, 4) = ?",
            (int(data["id"]), str(reference.year)),
        )
        or 0
    )
    data["cases_this_year"] = year_cases
    data["minimum_attainment_pct"] = percent(year_cases, minimum) if minimum else None
    data["sell_through_pct"] = (
        percent(totals["depleted_cases"], totals["delivered_cases"])
        if totals["delivered_cases"]
        else None
    )
    for field in ("suspend_reason", "end_reason", "notes"):
        data[field] = data[field] or None
    return data


def shipment_view(row: sqlite3.Row) -> dict[str, Any]:
    data = row_dict(row) or {}
    data.pop("stock_cases_on_hand", None)
    data.pop("stock_cases_reserved", None)
    discount = int(data.pop("agreement_discount_deci_pct"))
    margin = int(data.pop("agreement_margin_deci_pct"))
    data["discount_pct"] = format_scaled(discount, 10)
    data["margin_pct"] = format_scaled(margin, 10)
    for source, target in (
        ("list_price_per_case_cents", "list_price_per_case"),
        ("gross_value_cents", "gross_value"),
        ("discount_cents", "discount"),
        ("net_value_cents", "net_value"),
        ("margin_value_cents", "margin_value"),
    ):
        data[target] = format_money(int(data[source]))
    for field in ("cancel_reason", "notes"):
        data[field] = data[field] or None
    return data


def depletion_view(row: sqlite3.Row) -> dict[str, Any]:
    data = row_dict(row) or {}
    for field in ("void_reason", "notes"):
        data[field] = data[field] or None
    return data


def rebate_view(row: sqlite3.Row) -> dict[str, Any]:
    data = row_dict(row) or {}
    rate = int(data.pop("rebate_deci_pct"))
    data["rebate_pct"] = format_scaled(rate, 10)
    data["basis"] = format_money(int(data["basis_cents"]))
    data["amount"] = format_money(int(data["amount_cents"]))
    for field in ("payment_reference", "void_reason", "notes"):
        data[field] = data[field] or None
    return data


def add_distributor(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    code = require_code(args.code)
    name = require_text(args.name, "name")
    territory = require_text(args.territory, "territory", max_len=200)
    country = require_text(args.country, "country", max_len=100)
    email = optional_text(args.contact_email, max_len=200)
    if email and "@" not in email:
        raise ValidationError("contact-email must contain '@'")
    with store.write(args.actor):
        try:
            cur = store.conn.execute(
                "INSERT INTO distributors (code, name, territory,"
                " country, contact_email, notes, created_at)"
                " VALUES (?, ?, ?, ?, ?, ?, ?)",
                (
                    code,
                    name,
                    territory,
                    country,
                    email,
                    optional_text(args.notes),
                    now_iso(),
                ),
            )
        except sqlite3.IntegrityError as exc:
            raise conflict_or_validation(
                exc, f"distributor {code} already exists"
            ) from exc
        _audit(
            store,
            args.actor,
            "distributor.add",
            "distributors",
            int(cur.lastrowid or 0),
            code=code,
            territory=territory,
            country=country,
        )
    return {"distributor": distributor_view(store, get_distributor(store, code))}


def _move_distributor(
    store: Store, args: argparse.Namespace, *, to_status: str
) -> dict[str, Any]:
    row = get_distributor(store, args.code)
    allowed = {
        "suspended": ("active",),
        "active": ("suspended",),
        "terminated": ("active", "suspended"),
    }[to_status]
    if row["status"] not in allowed:
        raise TransitionError(
            f"distributor {row['code']} is {row['status']}; it"
            f" cannot move to {to_status} from there"
        )
    reason = ""
    if to_status != "active":
        reason = require_text(args.reason, "reason", max_len=500)
    with store.write(args.actor):
        store.conn.execute(
            "UPDATE distributors SET status = ?, suspend_reason = ?" " WHERE id = ?",
            (to_status, reason, int(row["id"])),
        )
        _audit(
            store,
            args.actor,
            f"distributor.{to_status}",
            "distributors",
            int(row["id"]),
            code=row["code"],
            reason=reason or None,
        )
    return {"distributor": distributor_view(store, get_distributor(store, args.code))}


def suspend_distributor(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    return _move_distributor(store, args, to_status="suspended")


def reactivate_distributor(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    return _move_distributor(store, args, to_status="active")


def terminate_distributor(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    return _move_distributor(store, args, to_status="terminated")


def show_distributor(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    row = get_distributor(store, args.code)
    agreements = [
        agreement_view(store, item)
        for item in store.all(
            _AGREEMENT_SELECT
            + " WHERE a.distributor_id = ? ORDER BY a.starts_on, a.id",
            (int(row["id"]),),
        )
    ]
    return {
        "distributor": distributor_view(store, row),
        "agreements": agreements,
    }


def list_distributors(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    clauses: list[str] = []
    params: list[Any] = []
    if args.status:
        clauses.append("status = ?")
        params.append(args.status)
    if args.country:
        clauses.append("country = ? COLLATE NOCASE")
        params.append(args.country)
    where = (" WHERE " + " AND ".join(clauses)) if clauses else ""
    return {
        "distributors": [
            distributor_view(store, row)
            for row in store.all(
                _DISTRIBUTOR_SELECT + where + " ORDER BY code",  # noqa: S608
                tuple(params),
            )
        ]
    }


def _exclusivity_conflict(
    store: Store,
    *,
    agreement_id: int,
    territory: str,
    exclusive: bool,
    starts: date,
    ends: date,
) -> sqlite3.Row | None:
    """An active overlapping agreement that blocks activation."""
    key = _territory_key(territory)
    for row in store.all(
        _AGREEMENT_SELECT + " WHERE a.status = 'active' AND a.id != ?",
        (agreement_id,),
    ):
        if _territory_key(str(row["territory"])) != key:
            continue
        other_start = parse_date(str(row["starts_on"]))
        other_end = parse_date(str(row["ends_on"]))
        if other_start > ends or starts > other_end:
            continue
        if exclusive or bool(row["exclusive"]):
            return row
    return None


def add_agreement(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    code = require_code(args.code)
    distributor = get_distributor(store, args.distributor)
    if distributor["status"] == "terminated":
        raise TransitionError(
            f"distributor {distributor['code']} is terminated; no" " new agreements"
        )
    territory = require_text(
        args.territory or str(distributor["territory"]), "territory", max_len=200
    )
    exclusive = bool(args.exclusive)
    starts = parse_date(args.starts_on, "starts-on")
    ends = parse_date(args.ends_on, "ends-on")
    if ends <= starts:
        raise ValidationError("ends-on must sit after starts-on")
    if (ends - starts).days + 1 > MAX_TERM_DAYS:
        raise ValidationError(
            "an agreement term runs at most ten years; longer is a"
            " marriage, not distribution"
        )
    margin = _deci_pct(args.margin_pct, "margin-pct")
    discount = _deci_pct(args.discount_pct, "discount-pct")
    if margin + discount > MAX_MARGIN_PLUS_DISCOUNT_DECI_PCT:
        raise ValidationError(
            f"margin {format_scaled(margin, 10)}% plus discount"
            f" {format_scaled(discount, 10)}% passes sixty percent;"
            " past that the estate pays to be distributed"
        )
    minimum = _int_field(
        args.min_annual_cases or "0",
        "min-annual-cases",
        minimum=0,
        maximum=1000000,
    )
    if exclusive and minimum <= 0:
        raise ValidationError(
            "an exclusive agreement states --min-annual-cases;"
            " exclusivity for nothing is just a locked door"
        )
    tier1_cases = (
        None
        if args.rebate_tier1_cases is None
        else _int_field(
            args.rebate_tier1_cases,
            "rebate-tier1-cases",
            minimum=1,
            maximum=1000000,
        )
    )
    tier1_pct = (
        None
        if args.rebate_tier1_pct is None
        else _deci_pct(args.rebate_tier1_pct, "rebate-tier1-pct")
    )
    tier2_cases = (
        None
        if args.rebate_tier2_cases is None
        else _int_field(
            args.rebate_tier2_cases,
            "rebate-tier2-cases",
            minimum=1,
            maximum=1000000,
        )
    )
    tier2_pct = (
        None
        if args.rebate_tier2_pct is None
        else _deci_pct(args.rebate_tier2_pct, "rebate-tier2-pct")
    )
    if (tier1_cases is None) != (tier1_pct is None):
        raise ValidationError("rebate tier 1 states both cases and percent, or neither")
    if (tier2_cases is None) != (tier2_pct is None):
        raise ValidationError("rebate tier 2 states both cases and percent, or neither")
    if tier2_cases is not None and tier1_cases is None:
        raise ValidationError("rebate tier 2 needs a tier 1 beneath it")
    if (
        tier1_cases is not None
        and tier2_cases is not None
        and tier1_pct is not None
        and tier2_pct is not None
    ):
        if tier2_cases <= tier1_cases:
            raise ValidationError("rebate tier 2 threshold must sit above tier 1")
        if tier2_pct <= tier1_pct:
            raise ValidationError(
                "rebate tier 2 rate must sit above tier 1; a higher"
                " threshold earning less rewards standing still"
            )
    with store.write(args.actor):
        try:
            cur = store.conn.execute(
                "INSERT INTO distribution_agreements (code,"
                " distributor_id, territory, exclusive, starts_on,"
                " ends_on, margin_deci_pct, discount_deci_pct,"
                " min_annual_cases, rebate_tier1_cases,"
                " rebate_tier1_deci_pct, rebate_tier2_cases,"
                " rebate_tier2_deci_pct, notes, created_at)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    code,
                    int(distributor["id"]),
                    territory,
                    1 if exclusive else 0,
                    starts.isoformat(),
                    ends.isoformat(),
                    margin,
                    discount,
                    minimum,
                    tier1_cases,
                    tier1_pct,
                    tier2_cases,
                    tier2_pct,
                    optional_text(args.notes),
                    now_iso(),
                ),
            )
        except sqlite3.IntegrityError as exc:
            raise conflict_or_validation(
                exc, f"distribution agreement {code} already exists"
            ) from exc
        _audit(
            store,
            args.actor,
            "agreement.add",
            "distribution_agreements",
            int(cur.lastrowid or 0),
            code=code,
            distributor=distributor["code"],
            territory=territory,
            exclusive=exclusive,
        )
    return {"agreement": agreement_view(store, get_agreement(store, code))}


def activate_agreement(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    row = get_agreement(store, args.code)
    if row["status"] not in ("draft", "suspended"):
        raise TransitionError(
            f"agreement {row['code']} is {row['status']}; only a"
            " draft or suspended agreement activates"
        )
    if row["distributor_status"] != "active":
        raise TransitionError(
            f"distributor {row['distributor_code']} is"
            f" {row['distributor_status']}; agreements activate"
            " under an active distributor"
        )
    conflict = _exclusivity_conflict(
        store,
        agreement_id=int(row["id"]),
        territory=str(row["territory"]),
        exclusive=bool(row["exclusive"]),
        starts=parse_date(str(row["starts_on"])),
        ends=parse_date(str(row["ends_on"])),
    )
    if conflict is not None:
        raise TransitionError(
            f"territory {row['territory']!r} is held under active"
            f" agreement {conflict['code']}"
            + (" exclusively" if conflict["exclusive"] else "")
            + "; this agreement cannot activate over it"
        )
    with store.write(args.actor):
        store.conn.execute(
            "UPDATE distribution_agreements SET status = 'active',"
            " suspend_reason = '' WHERE id = ?",
            (int(row["id"]),),
        )
        _audit(
            store,
            args.actor,
            "agreement.activate",
            "distribution_agreements",
            int(row["id"]),
            code=row["code"],
            distributor=row["distributor_code"],
            territory=row["territory"],
        )
    return {"agreement": agreement_view(store, get_agreement(store, args.code))}


def _end_agreement(
    store: Store, args: argparse.Namespace, *, to_status: str
) -> dict[str, Any]:
    row = get_agreement(store, args.code)
    allowed = {
        "suspended": ("active",),
        "expired": ("active", "suspended"),
        "terminated": ("draft", "active", "suspended"),
    }[to_status]
    if row["status"] not in allowed:
        raise TransitionError(
            f"agreement {row['code']} is {row['status']}; it cannot"
            f" move to {to_status} from there"
        )
    reason = require_text(args.reason, "reason", max_len=500)
    column = "suspend_reason" if to_status == "suspended" else "end_reason"
    with store.write(args.actor):
        if to_status in ("expired", "terminated"):
            # Planned shipments under a dead agreement release
            # their reserved cases back to the promise pool.
            planned = store.all(
                "SELECT id, stock_id, cases FROM distribution_shipments"
                " WHERE agreement_id = ? AND status = 'planned'",
                (int(row["id"]),),
            )
            for shipment in planned:
                store.conn.execute(
                    "UPDATE finished_stock SET cases_reserved ="
                    " cases_reserved - ? WHERE id = ?",
                    (int(shipment["cases"]), int(shipment["stock_id"])),
                )
                store.conn.execute(
                    "UPDATE distribution_shipments SET"
                    " status = 'cancelled', cancel_reason = ?"
                    " WHERE id = ?",
                    (f"agreement {to_status}: {reason}", int(shipment["id"])),
                )
        store.conn.execute(
            f"UPDATE distribution_agreements SET status = ?, {column} = ?"  # noqa: S608
            " WHERE id = ?",
            (to_status, reason, int(row["id"])),
        )
        _audit(
            store,
            args.actor,
            f"agreement.{to_status}",
            "distribution_agreements",
            int(row["id"]),
            code=row["code"],
            distributor=row["distributor_code"],
            reason=reason,
        )
    return {"agreement": agreement_view(store, get_agreement(store, args.code))}


def suspend_agreement(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    return _end_agreement(store, args, to_status="suspended")


def expire_agreement(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    return _end_agreement(store, args, to_status="expired")


def terminate_agreement(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    return _end_agreement(store, args, to_status="terminated")


def show_agreement(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    row = get_agreement(store, args.code)
    as_of = parse_date(args.as_of, "as-of") if args.as_of else None
    shipments = [
        shipment_view(item)
        for item in store.all(
            _SHIPMENT_SELECT + " WHERE s.agreement_id = ? ORDER BY s.planned_on, s.id",
            (int(row["id"]),),
        )
    ]
    depletions = [
        depletion_view(item)
        for item in store.all(
            _DEPLETION_SELECT
            + " WHERE x.agreement_id = ? ORDER BY x.period_start, x.id",
            (int(row["id"]),),
        )
    ]
    rebates = [
        rebate_view(item)
        for item in store.all(
            _REBATE_SELECT + " WHERE r.agreement_id = ? ORDER BY r.year, r.id",
            (int(row["id"]),),
        )
    ]
    return {
        "agreement": agreement_view(store, row, as_of=as_of),
        "shipments": shipments,
        "depletions": depletions,
        "rebates": rebates,
    }


def list_agreements(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    clauses: list[str] = []
    params: list[Any] = []
    if args.distributor:
        clauses.append("a.distributor_id = ?")
        params.append(int(get_distributor(store, args.distributor)["id"]))
    if args.status:
        clauses.append("a.status = ?")
        params.append(args.status)
    if args.exclusive_only:
        clauses.append("a.exclusive = 1")
    where = (" WHERE " + " AND ".join(clauses)) if clauses else ""
    as_of = parse_date(args.as_of, "as-of") if args.as_of else None
    views = [
        agreement_view(store, row, as_of=as_of)
        for row in store.all(
            _AGREEMENT_SELECT + where + " ORDER BY a.starts_on, a.id",  # noqa: S608
            tuple(params),
        )
    ]
    if args.territory:
        key = _territory_key(args.territory)
        views = [v for v in views if _territory_key(str(v["territory"])) == key]
    if args.expiring_soon:
        views = [v for v in views if v["expiring_soon"]]
    return {"agreements": views}


def plan_shipment(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    code = require_code(args.code)
    agreement = get_agreement(store, args.agreement)
    if agreement["status"] != "active":
        raise TransitionError(
            f"agreement {agreement['code']} is {agreement['status']};"
            " shipments plan under an active agreement"
        )
    stock = get_stock(store, args.stock)
    cases = _int_field(args.cases, "cases", minimum=1, maximum=1000000)
    planned_on = parse_date(args.planned_on, "planned-on")
    starts = parse_date(str(agreement["starts_on"]))
    ends = parse_date(str(agreement["ends_on"]))
    if not starts <= planned_on <= ends:
        raise ValidationError(
            f"planned {planned_on.isoformat()} sits outside agreement"
            f" {agreement['code']}'s term {starts.isoformat()} to"
            f" {ends.isoformat()}; shipments are not backdated into"
            " compliance"
        )
    list_price = parse_money(args.list_price_per_case, "list-price-per-case")
    if list_price <= 0:
        raise ValidationError("list-price-per-case must be positive")
    gross = cases * list_price
    discount_cents = round(gross * int(agreement["discount_deci_pct"]) / 1000)
    net = gross - discount_cents
    margin_value = round(net * int(agreement["margin_deci_pct"]) / 1000)
    with store.write(args.actor):
        fresh = get_stock(store, args.stock)
        available = int(fresh["cases_on_hand"]) - int(fresh["cases_reserved"])
        if cases > available:
            raise InsufficientError(
                f"stock {fresh['code']} has {available} cases"
                f" available (on hand minus reserved); {cases} cases"
                " are required for this shipment"
            )
        try:
            cur = store.conn.execute(
                "INSERT INTO distribution_shipments (code,"
                " agreement_id, stock_id, cases, planned_on,"
                " list_price_per_case_cents, gross_value_cents,"
                " discount_cents, net_value_cents,"
                " margin_value_cents, notes, created_at)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    code,
                    int(agreement["id"]),
                    int(stock["id"]),
                    cases,
                    planned_on.isoformat(),
                    list_price,
                    gross,
                    discount_cents,
                    net,
                    margin_value,
                    optional_text(args.notes),
                    now_iso(),
                ),
            )
        except sqlite3.IntegrityError as exc:
            raise conflict_or_validation(
                exc, f"distribution shipment {code} already exists"
            ) from exc
        store.conn.execute(
            "UPDATE finished_stock SET cases_reserved ="
            " cases_reserved + ? WHERE id = ?",
            (cases, int(stock["id"])),
        )
        _audit(
            store,
            args.actor,
            "shipment.plan",
            "distribution_shipments",
            int(cur.lastrowid or 0),
            code=code,
            agreement=agreement["code"],
            distributor=agreement["distributor_code"],
            stock=stock["code"],
            cases=cases,
            net_value=format_money(net),
        )
    return {"shipment": shipment_view(get_shipment(store, code))}


def _move_shipment(
    store: Store, args: argparse.Namespace, *, to_status: str
) -> dict[str, Any]:
    row = get_shipment(store, args.code)
    allowed = {
        "shipped": ("planned",),
        "delivered": ("shipped",),
        "cancelled": ("planned",),
    }[to_status]
    if row["status"] not in allowed:
        raise TransitionError(
            f"shipment {row['code']} is {row['status']}; it cannot"
            f" move to {to_status} from there"
        )
    on = on_date(args)
    reason = ""
    if to_status == "cancelled":
        reason = require_text(args.reason, "reason", max_len=500)
    if to_status == "shipped":
        agreement = get_agreement(store, str(row["agreement_code"]))
        if agreement["status"] != "active":
            raise TransitionError(
                f"agreement {agreement['code']} is"
                f" {agreement['status']}; a suspended distributor"
                " takes no shipments"
            )
        if on < parse_date(str(row["planned_on"])):
            raise ValidationError("a shipment cannot ship before it was planned")
    if to_status == "delivered" and row["shipped_on"]:
        if on < parse_date(str(row["shipped_on"])):
            raise ValidationError("delivery cannot predate shipping")
    with store.write(args.actor):
        fresh = get_shipment(store, args.code)
        if fresh["status"] not in allowed:
            raise TransitionError(
                f"shipment {row['code']} is {fresh['status']}; it"
                f" cannot move to {to_status} from there"
            )
        if to_status == "shipped":
            store.conn.execute(
                "UPDATE finished_stock SET cases_on_hand ="
                " cases_on_hand - ?, cases_reserved ="
                " cases_reserved - ? WHERE id = ?",
                (int(fresh["cases"]), int(fresh["cases"]), int(fresh["stock_id"])),
            )
            store.conn.execute(
                "UPDATE distribution_shipments SET status = 'shipped',"
                " shipped_on = ? WHERE id = ?",
                (on.isoformat(), int(fresh["id"])),
            )
        elif to_status == "delivered":
            store.conn.execute(
                "UPDATE distribution_shipments SET status = 'delivered',"
                " delivered_on = ? WHERE id = ?",
                (on.isoformat(), int(fresh["id"])),
            )
        else:
            store.conn.execute(
                "UPDATE finished_stock SET cases_reserved ="
                " cases_reserved - ? WHERE id = ?",
                (int(fresh["cases"]), int(fresh["stock_id"])),
            )
            store.conn.execute(
                "UPDATE distribution_shipments SET status = 'cancelled',"
                " cancel_reason = ? WHERE id = ?",
                (reason, int(fresh["id"])),
            )
        _audit(
            store,
            args.actor,
            f"shipment.{to_status}",
            "distribution_shipments",
            int(fresh["id"]),
            code=fresh["code"],
            agreement=fresh["agreement_code"],
            distributor=fresh["distributor_code"],
            cases=int(fresh["cases"]),
        )
    return {"shipment": shipment_view(get_shipment(store, args.code))}


def ship_shipment(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    return _move_shipment(store, args, to_status="shipped")


def deliver_shipment(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    return _move_shipment(store, args, to_status="delivered")


def cancel_shipment(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    return _move_shipment(store, args, to_status="cancelled")


def list_shipments(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    clauses: list[str] = []
    params: list[Any] = []
    if args.agreement:
        clauses.append("s.agreement_id = ?")
        params.append(int(get_agreement(store, args.agreement)["id"]))
    if args.status:
        clauses.append("s.status = ?")
        params.append(args.status)
    if args.stock:
        clauses.append("s.stock_id = ?")
        params.append(int(get_stock(store, args.stock)["id"]))
    where = (" WHERE " + " AND ".join(clauses)) if clauses else ""
    shipments = [
        shipment_view(row)
        for row in store.all(
            _SHIPMENT_SELECT + where + " ORDER BY s.planned_on, s.id",  # noqa: S608
            tuple(params),
        )
    ]
    return {
        "shipments": shipments,
        "total_cases": sum(int(s["cases"]) for s in shipments),
        "total_net_value_cents": sum(int(s["net_value_cents"]) for s in shipments),
    }


def add_depletion(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    code = require_code(args.code)
    agreement = get_agreement(store, args.agreement)
    if agreement["status"] in ("draft", "terminated"):
        raise TransitionError(
            f"agreement {agreement['code']} is {agreement['status']};"
            " depletions report against a live or expired agreement"
        )
    period_start = parse_date(args.period_start, "period-start")
    period_end = parse_date(args.period_end, "period-end")
    if period_end < period_start:
        raise ValidationError("period-end sits before period-start")
    if period_end > date.today():
        raise ValidationError("a depletion period cannot end in the future")
    cases = _int_field(
        args.cases_depleted, "cases-depleted", minimum=0, maximum=1000000
    )
    stock: sqlite3.Row | None = None
    if args.stock:
        stock = get_stock(store, args.stock)
    with store.write(args.actor):
        if stock is not None:
            delivered = int(
                store.scalar(
                    "SELECT COALESCE(SUM(cases), 0)"
                    " FROM distribution_shipments"
                    " WHERE agreement_id = ? AND stock_id = ?"
                    " AND status = 'delivered'",
                    (int(agreement["id"]), int(stock["id"])),
                )
                or 0
            )
            already = int(
                store.scalar(
                    "SELECT COALESCE(SUM(cases_depleted), 0)"
                    " FROM distribution_depletions"
                    " WHERE agreement_id = ? AND stock_id = ?"
                    " AND status = 'recorded'",
                    (int(agreement["id"]), int(stock["id"])),
                )
                or 0
            )
            scope = f" of stock {stock['code']}"
        else:
            totals = _agreement_totals(store, int(agreement["id"]))
            delivered = totals["delivered_cases"]
            already = totals["depleted_cases"]
            scope = ""
        if already + cases > delivered:
            raise ValidationError(
                f"depleting {cases} more cases{scope} takes"
                f" depletions to {already + cases}, past the"
                f" {delivered} cases delivered under agreement"
                f" {agreement['code']}; a distributor cannot deplete"
                " wine it never received"
            )
        try:
            cur = store.conn.execute(
                "INSERT INTO distribution_depletions (code,"
                " agreement_id, stock_id, period_start, period_end,"
                " cases_depleted, notes, created_at)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    code,
                    int(agreement["id"]),
                    None if stock is None else int(stock["id"]),
                    period_start.isoformat(),
                    period_end.isoformat(),
                    cases,
                    optional_text(args.notes),
                    now_iso(),
                ),
            )
        except sqlite3.IntegrityError as exc:
            raise conflict_or_validation(
                exc,
                f"depletion report {code} already exists, or"
                f" agreement {agreement['code']} already reports"
                " this period" + (f" for stock {stock['code']}" if stock else ""),
            ) from exc
        _audit(
            store,
            args.actor,
            "depletion.add",
            "distribution_depletions",
            int(cur.lastrowid or 0),
            code=code,
            agreement=agreement["code"],
            distributor=agreement["distributor_code"],
            cases_depleted=cases,
        )
    view = depletion_view(get_depletion(store, code))
    view["agreement_totals"] = _agreement_totals(store, int(agreement["id"]))
    return {"depletion": view}


def void_depletion(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    row = get_depletion(store, args.code)
    if row["status"] == "void":
        raise TransitionError(f"depletion report {row['code']} is already void")
    reason = require_text(args.reason, "reason", max_len=500)
    with store.write(args.actor):
        store.conn.execute(
            "UPDATE distribution_depletions SET status = 'void',"
            " void_reason = ? WHERE id = ?",
            (reason, int(row["id"])),
        )
        _audit(
            store,
            args.actor,
            "depletion.void",
            "distribution_depletions",
            int(row["id"]),
            code=row["code"],
            agreement=row["agreement_code"],
            reason=reason,
        )
    return {"depletion": depletion_view(get_depletion(store, args.code))}


def list_depletions(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    clauses: list[str] = []
    params: list[Any] = []
    if not args.include_void:
        clauses.append("x.status = 'recorded'")
    if args.agreement:
        clauses.append("x.agreement_id = ?")
        params.append(int(get_agreement(store, args.agreement)["id"]))
    where = (" WHERE " + " AND ".join(clauses)) if clauses else ""
    return {
        "depletions": [
            depletion_view(row)
            for row in store.all(
                _DEPLETION_SELECT + where + " ORDER BY x.period_start, x.id",  # noqa: S608
                tuple(params),
            )
        ]
    }


def earn_rebate(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    code = require_code(args.code)
    agreement = get_agreement(store, args.agreement)
    year = _int_field(args.year, "year", minimum=1900, maximum=2100)
    if agreement["rebate_tier1_cases"] is None:
        raise ValidationError(
            f"agreement {agreement['code']} states no rebate tiers;"
            " there is nothing to earn"
        )
    row = store.one(
        "SELECT COALESCE(SUM(cases), 0) AS cases,"
        " COALESCE(SUM(net_value_cents), 0) AS basis"
        " FROM distribution_shipments"
        " WHERE agreement_id = ? AND status = 'delivered'"
        " AND substr(delivered_on, 1, 4) = ?",
        (int(agreement["id"]), str(year)),
    )
    delivered_cases = int(row["cases"]) if row else 0
    basis = int(row["basis"]) if row else 0
    tier = 0
    rate = 0
    if agreement["rebate_tier2_cases"] is not None and delivered_cases >= int(
        agreement["rebate_tier2_cases"]
    ):
        tier = 2
        rate = int(agreement["rebate_tier2_deci_pct"])
    elif delivered_cases >= int(agreement["rebate_tier1_cases"]):
        tier = 1
        rate = int(agreement["rebate_tier1_deci_pct"])
    if tier == 0:
        raise TransitionError(
            f"agreement {agreement['code']} delivered"
            f" {delivered_cases} cases in {year}, under the tier 1"
            f" threshold of {agreement['rebate_tier1_cases']} cases;"
            " no rebate is earned"
        )
    amount = round(basis * rate / 1000)
    with store.write(args.actor):
        try:
            cur = store.conn.execute(
                "INSERT INTO distribution_rebates (code,"
                " agreement_id, year, tier, delivered_cases,"
                " basis_cents, rebate_deci_pct, amount_cents,"
                " notes, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    code,
                    int(agreement["id"]),
                    year,
                    tier,
                    delivered_cases,
                    basis,
                    rate,
                    amount,
                    optional_text(args.notes),
                    now_iso(),
                ),
            )
        except sqlite3.IntegrityError as exc:
            raise conflict_or_validation(
                exc,
                f"rebate {code} already exists, or agreement"
                f" {agreement['code']} already has a live rebate"
                f" for {year}; earning twice is not a bonus",
            ) from exc
        _audit(
            store,
            args.actor,
            "rebate.earn",
            "distribution_rebates",
            int(cur.lastrowid or 0),
            code=code,
            agreement=agreement["code"],
            distributor=agreement["distributor_code"],
            year=year,
            tier=tier,
            amount=format_money(amount),
        )
    return {"rebate": rebate_view(get_rebate(store, code))}


def _move_rebate(
    store: Store, args: argparse.Namespace, *, to_status: str
) -> dict[str, Any]:
    row = get_rebate(store, args.code)
    allowed = {
        "approved": ("earned",),
        "paid": ("approved",),
        "void": ("earned",),
    }[to_status]
    if row["status"] not in allowed:
        raise TransitionError(
            f"rebate {row['code']} is {row['status']}; it cannot"
            f" move to {to_status} from there"
        )
    reference = ""
    reason = ""
    if to_status == "paid":
        reference = require_text(
            args.payment_reference, "payment-reference", max_len=200
        )
    if to_status == "void":
        reason = require_text(args.reason, "reason", max_len=500)
    with store.write(args.actor):
        if to_status == "paid":
            store.conn.execute(
                "UPDATE distribution_rebates SET status = 'paid',"
                " payment_reference = ?, paid_on = ? WHERE id = ?",
                (reference, on_date(args).isoformat(), int(row["id"])),
            )
        elif to_status == "void":
            store.conn.execute(
                "UPDATE distribution_rebates SET status = 'void',"
                " void_reason = ? WHERE id = ?",
                (reason, int(row["id"])),
            )
        else:
            store.conn.execute(
                "UPDATE distribution_rebates SET status = 'approved'" " WHERE id = ?",
                (int(row["id"]),),
            )
        _audit(
            store,
            args.actor,
            f"rebate.{to_status}",
            "distribution_rebates",
            int(row["id"]),
            code=row["code"],
            agreement=row["agreement_code"],
            amount=format_money(int(row["amount_cents"])),
        )
    return {"rebate": rebate_view(get_rebate(store, args.code))}


def approve_rebate(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    return _move_rebate(store, args, to_status="approved")


def pay_rebate(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    return _move_rebate(store, args, to_status="paid")


def void_rebate(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    return _move_rebate(store, args, to_status="void")


def list_rebates(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    clauses: list[str] = []
    params: list[Any] = []
    if args.agreement:
        clauses.append("r.agreement_id = ?")
        params.append(int(get_agreement(store, args.agreement)["id"]))
    if args.status:
        clauses.append("r.status = ?")
        params.append(args.status)
    if args.year:
        clauses.append("r.year = ?")
        params.append(_int_field(args.year, "year", minimum=1900, maximum=2100))
    where = (" WHERE " + " AND ".join(clauses)) if clauses else ""
    rebates = [
        rebate_view(row)
        for row in store.all(
            _REBATE_SELECT + where + " ORDER BY r.year, r.id",  # noqa: S608
            tuple(params),
        )
    ]
    return {
        "rebates": rebates,
        "liability_cents": sum(
            int(r["amount_cents"])
            for r in rebates
            if r["status"] in ("earned", "approved")
        ),
    }


def list_kinds(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    return {
        "distributor_statuses": list(DISTRIBUTOR_STATUSES),
        "agreement_statuses": list(AGREEMENT_STATUSES),
        "shipment_statuses": list(SHIPMENT_STATUSES),
        "rebate_statuses": list(REBATE_STATUSES),
        "max_margin_plus_discount_pct": format_scaled(
            MAX_MARGIN_PLUS_DISCOUNT_DECI_PCT, 10
        ),
        "expiring_soon_days": EXPIRING_SOON_DAYS,
    }


def report(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    as_of = parse_date(args.as_of, "as-of") if args.as_of else date.today()
    year = as_of.year
    if args.year:
        year = _int_field(args.year, "year", minimum=1900, maximum=2100)
    agreements = [
        agreement_view(store, row, as_of=as_of)
        for row in store.all(_AGREEMENT_SELECT + " ORDER BY a.starts_on, a.id")
    ]
    by_status = {status: 0 for status in AGREEMENT_STATUSES}
    for item in agreements:
        by_status[str(item["status"])] += 1
    expiring = [
        {
            "agreement": item["code"],
            "distributor": item["distributor_code"],
            "territory": item["territory"],
            "ends_on": item["ends_on"],
            "days_to_expiry": item["days_to_expiry"],
        }
        for item in agreements
        if item["expiring_soon"]
    ]
    rebates = [
        rebate_view(row) for row in store.all(_REBATE_SELECT + " ORDER BY r.year, r.id")
    ]
    liability = sum(
        int(r["amount_cents"]) for r in rebates if r["status"] in ("earned", "approved")
    )
    paid = sum(int(r["amount_cents"]) for r in rebates if r["status"] == "paid")
    shipped = sum(int(a["shipped_cases"]) for a in agreements)
    delivered = sum(int(a["delivered_cases"]) for a in agreements)
    depleted = sum(int(a["depleted_cases"]) for a in agreements)
    attainment = [
        {
            "agreement": item["code"],
            "distributor": item["distributor_code"],
            "min_annual_cases": item["min_annual_cases"],
            "cases_this_year": item["cases_this_year"],
            "minimum_attainment_pct": item["minimum_attainment_pct"],
        }
        for item in agreements
        if item["status"] == "active" and int(item["min_annual_cases"]) > 0
    ]
    return {
        "as_of": as_of.isoformat(),
        "year": year,
        "distributors": int(store.scalar("SELECT COUNT(*) FROM distributors") or 0),
        "agreements": len(agreements),
        "agreements_by_status": by_status,
        "exclusive_territories": sorted(
            {
                str(item["territory"])
                for item in agreements
                if item["exclusive"] and item["status"] == "active"
            }
        ),
        "expiring_soon": expiring,
        "shipped_cases": shipped,
        "delivered_cases": delivered,
        "depleted_cases": depleted,
        "at_distributor_cases": delivered - depleted,
        "sell_through_pct": percent(depleted, delivered) if delivered else None,
        "net_shipment_value_cents": sum(int(a["net_value_cents"]) for a in agreements),
        "minimum_attainment": attainment,
        "rebates_earned": sum(1 for r in rebates if r["status"] != "void"),
        "rebate_liability_cents": liability,
        "rebate_liability": format_money(liability),
        "rebates_paid_cents": paid,
        "rebates_paid": format_money(paid),
    }


def register(sub: argparse._SubParsersAction[Any]) -> None:
    top = sub.add_parser(
        "distribution", help="distributors, agreements, shipments, rebates"
    ).add_subparsers(dest="distribution_command", required=True)
    distributor = top.add_parser("distributor", help="distributors").add_subparsers(
        dest="distributor_command", required=True
    )
    p = distributor.add_parser("add", help="catalogue a distributor")
    p.add_argument("code")
    p.add_argument("--name", required=True)
    p.add_argument("--territory", required=True)
    p.add_argument("--country", required=True)
    p.add_argument("--contact-email")
    p.add_argument("--notes")
    p.set_defaults(handler=add_distributor)
    p = distributor.add_parser("show", help="one distributor and agreements")
    p.add_argument("code")
    p.set_defaults(handler=show_distributor)
    p = distributor.add_parser("list", help="list distributors")
    p.add_argument("--status", choices=DISTRIBUTOR_STATUSES)
    p.add_argument("--country")
    p.set_defaults(handler=list_distributors)
    p = distributor.add_parser("suspend", help="suspend a distributor")
    p.add_argument("code")
    p.add_argument("--reason", required=True)
    p.set_defaults(handler=suspend_distributor)
    p = distributor.add_parser("reactivate", help="reactivate a distributor")
    p.add_argument("code")
    p.set_defaults(handler=reactivate_distributor)
    p = distributor.add_parser("terminate", help="terminate a distributor")
    p.add_argument("code")
    p.add_argument("--reason", required=True)
    p.set_defaults(handler=terminate_distributor)
    agreement = top.add_parser("agreement", help="agreements").add_subparsers(
        dest="agreement_command", required=True
    )
    p = agreement.add_parser("add", help="draft an agreement")
    p.add_argument("code")
    p.add_argument("--distributor", required=True)
    p.add_argument("--territory", help="defaults to distributor territory")
    p.add_argument("--exclusive", action="store_true")
    p.add_argument("--starts-on", required=True, help="YYYY-MM-DD")
    p.add_argument("--ends-on", required=True, help="YYYY-MM-DD")
    p.add_argument("--margin-pct", required=True)
    p.add_argument("--discount-pct", required=True)
    p.add_argument("--min-annual-cases")
    p.add_argument("--rebate-tier1-cases")
    p.add_argument("--rebate-tier1-pct")
    p.add_argument("--rebate-tier2-cases")
    p.add_argument("--rebate-tier2-pct")
    p.add_argument("--notes")
    p.set_defaults(handler=add_agreement)
    p = agreement.add_parser("activate", help="activate an agreement")
    p.add_argument("code")
    p.set_defaults(handler=activate_agreement)
    p = agreement.add_parser("suspend", help="suspend an agreement")
    p.add_argument("code")
    p.add_argument("--reason", required=True)
    p.set_defaults(handler=suspend_agreement)
    p = agreement.add_parser("expire", help="expire an agreement")
    p.add_argument("code")
    p.add_argument("--reason", required=True)
    p.set_defaults(handler=expire_agreement)
    p = agreement.add_parser("terminate", help="terminate an agreement")
    p.add_argument("code")
    p.add_argument("--reason", required=True)
    p.set_defaults(handler=terminate_agreement)
    p = agreement.add_parser("show", help="one agreement with its records")
    p.add_argument("code")
    p.add_argument("--as-of", help="judge expiry at YYYY-MM-DD")
    p.set_defaults(handler=show_agreement)
    p = agreement.add_parser("list", help="list agreements")
    p.add_argument("--distributor")
    p.add_argument("--status", choices=AGREEMENT_STATUSES)
    p.add_argument("--territory")
    p.add_argument("--exclusive-only", action="store_true")
    p.add_argument("--expiring-soon", action="store_true")
    p.add_argument("--as-of", help="judge expiry at YYYY-MM-DD")
    p.set_defaults(handler=list_agreements)
    shipment = top.add_parser("shipment", help="shipments").add_subparsers(
        dest="shipment_command", required=True
    )
    p = shipment.add_parser("plan", help="plan a shipment, reserving cases")
    p.add_argument("code")
    p.add_argument("--agreement", required=True)
    p.add_argument("--stock", required=True)
    p.add_argument("--cases", required=True)
    p.add_argument("--planned-on", required=True, help="YYYY-MM-DD")
    p.add_argument("--list-price-per-case", required=True)
    p.add_argument("--notes")
    p.set_defaults(handler=plan_shipment)
    p = shipment.add_parser("ship", help="ship a planned shipment")
    p.add_argument("code")
    p.add_argument("--on", help="shipped YYYY-MM-DD")
    p.set_defaults(handler=ship_shipment)
    p = shipment.add_parser("deliver", help="mark a shipment delivered")
    p.add_argument("code")
    p.add_argument("--on", help="delivered YYYY-MM-DD")
    p.set_defaults(handler=deliver_shipment)
    p = shipment.add_parser("cancel", help="cancel a planned shipment")
    p.add_argument("code")
    p.add_argument("--reason", required=True)
    p.add_argument("--on", help="cancelled YYYY-MM-DD")
    p.set_defaults(handler=cancel_shipment)
    p = shipment.add_parser("list", help="list shipments")
    p.add_argument("--agreement")
    p.add_argument("--status", choices=SHIPMENT_STATUSES)
    p.add_argument("--stock")
    p.set_defaults(handler=list_shipments)
    depletion = top.add_parser("depletion", help="depletion reports").add_subparsers(
        dest="depletion_command", required=True
    )
    p = depletion.add_parser("add", help="report cases depleted")
    p.add_argument("code")
    p.add_argument("--agreement", required=True)
    p.add_argument("--period-start", required=True, help="YYYY-MM-DD")
    p.add_argument("--period-end", required=True, help="YYYY-MM-DD")
    p.add_argument("--cases-depleted", required=True)
    p.add_argument("--stock")
    p.add_argument("--notes")
    p.set_defaults(handler=add_depletion)
    p = depletion.add_parser("void", help="void a mistaken report")
    p.add_argument("code")
    p.add_argument("--reason", required=True)
    p.set_defaults(handler=void_depletion)
    p = depletion.add_parser("list", help="list depletion reports")
    p.add_argument("--agreement")
    p.add_argument("--include-void", action="store_true")
    p.set_defaults(handler=list_depletions)
    rebate = top.add_parser("rebate", help="volume rebates").add_subparsers(
        dest="rebate_command", required=True
    )
    p = rebate.add_parser("earn", help="earn a year's rebate")
    p.add_argument("code")
    p.add_argument("--agreement", required=True)
    p.add_argument("--year", required=True)
    p.add_argument("--notes")
    p.set_defaults(handler=earn_rebate)
    p = rebate.add_parser("approve", help="approve an earned rebate")
    p.add_argument("code")
    p.set_defaults(handler=approve_rebate)
    p = rebate.add_parser("pay", help="pay an approved rebate")
    p.add_argument("code")
    p.add_argument("--payment-reference", required=True)
    p.add_argument("--on", help="paid YYYY-MM-DD")
    p.set_defaults(handler=pay_rebate)
    p = rebate.add_parser("void", help="void an earned rebate")
    p.add_argument("code")
    p.add_argument("--reason", required=True)
    p.set_defaults(handler=void_rebate)
    p = rebate.add_parser("list", help="list rebates")
    p.add_argument("--agreement")
    p.add_argument("--status", choices=REBATE_STATUSES)
    p.add_argument("--year")
    p.set_defaults(handler=list_rebates)
    p = top.add_parser("kinds", help="statuses and limits")
    p.set_defaults(handler=list_kinds)
    p = top.add_parser("report", help="wholesale distribution summary")
    p.add_argument("--as-of", help="judge expiry at YYYY-MM-DD")
    p.add_argument("--year")
    p.set_defaults(handler=report)
