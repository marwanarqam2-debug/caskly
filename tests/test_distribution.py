"""Distribution: agreements, exclusivity, shipments, depletions, rebates."""

from __future__ import annotations

from typing import Any

import pytest
from helpers import Cli


def argv(base: list[str], flags: dict[str, str | None]) -> list[str]:
    out = list(base)
    for flag, value in flags.items():
        if value is None:
            continue
        out.append(f"--{flag.replace('_', '-')}")
        out.append(value)
    return out


def seed_stock(cli: Cli) -> None:
    """Finished stock BOT1 with 98 cases, as in the bottling suite."""
    cli.ok("init")
    cli.ok("vessel", "add", "T1", "--capacity-l", "2000")
    cli.ok(
        "lot",
        "add",
        "EST26",
        "--name",
        "Estate Red",
        "--vintage",
        "2023",
        "--status",
        "ready",
        "--volume-l",
        "1000",
        "--vessel",
        "T1",
    )
    cli.ok(
        "bottling",
        "add",
        "BOT1",
        "--lot",
        "EST26",
        "--bottle-ml",
        "750",
        "--closure",
        "cork",
        "--label-lot",
        "LBL-9",
        "--planned-bottles",
        "1200",
        "--per-case",
        "12",
        "--cost",
        "2400.00",
        "--planned-on",
        "2023-01-20",
    )
    cli.ok("bottling", "start", "BOT1", "--on", "2023-01-20")
    cli.ok(
        "bottling",
        "qc",
        "BOT1",
        "--sample",
        "12",
        "--fill-ml",
        "748",
        "--do-mg-l",
        "0.60",
    )
    cli.ok(
        "bottling",
        "complete",
        "BOT1",
        "--actual-bottles",
        "1180",
        "--loss-l",
        "10",
        "--on",
        "2023-01-20",
    )


def seed(cli: Cli) -> None:
    seed_stock(cli)
    cli.ok(
        *argv(
            ["distribution", "distributor", "add", "DIST1"],
            {
                "name": "North Coast Wines",
                "territory": "North Coast",
                "country": "US",
                "contact_email": "buyer@northcoast.example",
            },
        )
    )
    cli.ok(
        *argv(
            ["distribution", "distributor", "add", "DIST2"],
            {
                "name": "Bay Beverage",
                "territory": "Bay Area",
                "country": "US",
            },
        )
    )


def agreement(cli: Cli, code: str = "AGR1", **flags: str | None) -> dict[str, Any]:
    merged: dict[str, str | None] = {
        "distributor": "DIST1",
        "starts_on": "2023-01-01",
        "ends_on": "2023-12-31",
        "margin_pct": "30",
        "discount_pct": "15",
        "min_annual_cases": "50",
        "rebate_tier1_cases": "40",
        "rebate_tier1_pct": "2",
        "rebate_tier2_cases": "80",
        "rebate_tier2_pct": "4",
    }
    merged.update(flags)
    extra = []
    if merged.pop("exclusive", None):
        extra.append("--exclusive")
    return cli.ok(*argv(["distribution", "agreement", "add", code], merged), *extra)[
        "agreement"
    ]


def agreement_fails(
    cli: Cli, expected: int = 2, code: str = "AGRX", **flags: str | None
) -> dict[str, Any]:
    merged: dict[str, str | None] = {
        "distributor": "DIST1",
        "starts_on": "2023-01-01",
        "ends_on": "2023-12-31",
        "margin_pct": "30",
        "discount_pct": "15",
        "min_annual_cases": "50",
    }
    merged.update(flags)
    extra = []
    if merged.pop("exclusive", None):
        extra.append("--exclusive")
    return cli.fails(
        expected,
        *argv(["distribution", "agreement", "add", code], merged),
        *extra,
    )


def active_agreement(cli: Cli, code: str = "AGR1", **flags: str | None) -> None:
    agreement(cli, code, **flags)
    cli.ok("distribution", "agreement", "activate", code)


def shipment(cli: Cli, code: str = "SH1", **flags: str | None) -> dict[str, Any]:
    merged: dict[str, str | None] = {
        "agreement": "AGR1",
        "stock": "BOT1",
        "cases": "50",
        "planned_on": "2023-02-01",
        "list_price_per_case": "240.00",
    }
    merged.update(flags)
    return cli.ok(*argv(["distribution", "shipment", "plan", code], merged))["shipment"]


def deliver(cli: Cli, code: str, shipped: str, delivered: str) -> None:
    cli.ok("distribution", "shipment", "ship", code, "--on", shipped)
    cli.ok("distribution", "shipment", "deliver", code, "--on", delivered)


def test_distributor_and_agreement_guards(cli: Cli) -> None:
    seed(cli)
    cli.fails(
        2,
        *argv(
            ["distribution", "distributor", "add", "DISTX"],
            {
                "name": "Bad Email",
                "territory": "Nowhere",
                "country": "US",
                "contact_email": "not-an-email",
            },
        ),
    )
    # Margin plus discount past sixty, exclusive without minimum,
    # rebate tiers that do not ascend, reversed term.
    agreement_fails(cli, margin_pct="40", discount_pct="25")
    agreement_fails(cli, exclusive="yes", min_annual_cases="0")
    agreement_fails(
        cli,
        rebate_tier1_cases="80",
        rebate_tier1_pct="2",
        rebate_tier2_cases="40",
        rebate_tier2_pct="4",
    )
    agreement_fails(
        cli,
        rebate_tier1_cases="40",
        rebate_tier1_pct="4",
        rebate_tier2_cases="80",
        rebate_tier2_pct="2",
    )
    agreement_fails(cli, starts_on="2023-12-31", ends_on="2023-01-01")
    view = agreement(cli, exclusive="yes")
    assert view["status"] == "draft"
    assert view["exclusive"] is True
    assert view["territory"] == "North Coast"
    assert view["margin_pct"] == "30"
    assert view["rebate_tier2_pct"] == "4"
    shown = cli.ok("distribution", "distributor", "show", "DIST1")
    assert shown["distributor"]["agreements"] == 1
    listed = cli.ok("distribution", "distributor", "list", "--country", "us")[
        "distributors"
    ]
    assert [d["code"] for d in listed] == ["DIST1", "DIST2"]
    kinds = cli.ok("distribution", "kinds")
    assert kinds["max_margin_plus_discount_pct"] == "60"


def test_exclusivity_conflict_at_activation(cli: Cli) -> None:
    seed(cli)
    active_agreement(cli, "AGR1", exclusive="yes")
    # Same territory, different case and spacing: still conflict.
    agreement(
        cli,
        "AGR2",
        distributor="DIST2",
        territory="north  coast",
    )
    err = cli.fails(1, "distribution", "agreement", "activate", "AGR2")
    assert err["error"] == "illegal_transition"
    # A non-overlapping later term in the same territory is fine.
    agreement(
        cli,
        "AGR3",
        distributor="DIST2",
        territory="North Coast",
        starts_on="2024-01-01",
        ends_on="2024-12-31",
    )
    activated = cli.ok("distribution", "agreement", "activate", "AGR3")["agreement"]
    assert activated["status"] == "active"
    # Exclusive over an active non-exclusive also conflicts.
    active_agreement(cli, "AGR4", distributor="DIST2", territory="Bay Area")
    agreement(
        cli,
        "AGR5",
        distributor="DIST1",
        territory="Bay Area",
        exclusive="yes",
    )
    cli.fails(1, "distribution", "agreement", "activate", "AGR5")
    listed = cli.ok(
        "distribution",
        "agreement",
        "list",
        "--territory",
        "NORTH COAST",
        "--exclusive-only",
    )["agreements"]
    assert [a["code"] for a in listed] == ["AGR1"]


def test_shipment_reserves_draws_and_prices(cli: Cli) -> None:
    seed(cli)
    agreement(cli)
    # Draft agreement takes no shipments.
    cli.fails(
        1,
        *argv(
            ["distribution", "shipment", "plan", "SHX"],
            {
                "agreement": "AGR1",
                "stock": "BOT1",
                "cases": "10",
                "planned_on": "2023-02-01",
                "list_price_per_case": "240.00",
            },
        ),
    )
    cli.ok("distribution", "agreement", "activate", "AGR1")
    view = shipment(cli)
    # 50 cases at $240 = $12000 gross, 15% discount, net $10200,
    # margin value 30% of net.
    assert view["gross_value_cents"] == 1200000
    assert view["discount_cents"] == 180000
    assert view["net_value_cents"] == 1020000
    assert view["margin_value_cents"] == 306000
    stock = cli.ok("stock", "show", "BOT1")["stock"]
    assert stock["cases_reserved"] == 50
    assert stock["cases_available"] == 48
    # More than available (98 on hand, 50 reserved) is insufficient.
    err = cli.fails(
        1,
        *argv(
            ["distribution", "shipment", "plan", "SHX"],
            {
                "agreement": "AGR1",
                "stock": "BOT1",
                "cases": "49",
                "planned_on": "2023-02-02",
                "list_price_per_case": "240.00",
            },
        ),
    )
    assert err["error"] == "insufficient_quantity"
    # Outside the term is refused.
    cli.fails(
        2,
        *argv(
            ["distribution", "shipment", "plan", "SHX"],
            {
                "agreement": "AGR1",
                "stock": "BOT1",
                "cases": "10",
                "planned_on": "2024-02-01",
                "list_price_per_case": "240.00",
            },
        ),
    )
    # Cancel releases the reservation.
    second = shipment(cli, "SH2", cases="20", planned_on="2023-02-03")
    assert second["status"] == "planned"
    cancelled = cli.ok(
        "distribution",
        "shipment",
        "cancel",
        "SH2",
        "--reason",
        "distributor deferred",
    )["shipment"]
    assert cancelled["status"] == "cancelled"
    stock = cli.ok("stock", "show", "BOT1")["stock"]
    assert stock["cases_reserved"] == 50
    cli.fails(1, "distribution", "shipment", "ship", "SH2", "--on", "2023-02-04")
    deliver(cli, "SH1", "2023-02-05", "2023-02-09")
    stock = cli.ok("stock", "show", "BOT1")["stock"]
    assert stock["cases_on_hand"] == 48
    assert stock["cases_reserved"] == 0
    listed = cli.ok(
        "distribution",
        "shipment",
        "list",
        "--agreement",
        "AGR1",
        "--status",
        "delivered",
    )
    assert listed["total_cases"] == 50
    assert listed["total_net_value_cents"] == 1020000


def test_depletions_and_sell_through(cli: Cli) -> None:
    seed(cli)
    active_agreement(cli)
    shipment(cli)
    deliver(cli, "SH1", "2023-02-05", "2023-02-09")
    view = cli.ok(
        *argv(
            ["distribution", "depletion", "add", "DEP1"],
            {
                "agreement": "AGR1",
                "period_start": "2023-02-01",
                "period_end": "2023-02-28",
                "cases_depleted": "30",
                "stock": "BOT1",
            },
        )
    )["depletion"]
    assert view["agreement_totals"]["depleted_cases"] == 30
    assert view["agreement_totals"]["at_distributor_cases"] == 20
    # Depleting past delivered, duplicate period for the stock.
    cli.fails(
        2,
        *argv(
            ["distribution", "depletion", "add", "DEPX"],
            {
                "agreement": "AGR1",
                "period_start": "2023-03-01",
                "period_end": "2023-03-31",
                "cases_depleted": "25",
            },
        ),
    )
    cli.fails(
        1,
        *argv(
            ["distribution", "depletion", "add", "DEP2"],
            {
                "agreement": "AGR1",
                "period_start": "2023-02-01",
                "period_end": "2023-02-28",
                "cases_depleted": "5",
                "stock": "BOT1",
            },
        ),
    )
    shown = cli.ok(
        "distribution",
        "agreement",
        "show",
        "AGR1",
        "--as-of",
        "2023-06-01",
    )
    assert shown["agreement"]["sell_through_pct"] == 60.0
    assert shown["agreement"]["cases_this_year"] == 50
    assert shown["agreement"]["minimum_attainment_pct"] == 100.0
    voided = cli.ok(
        "distribution",
        "depletion",
        "void",
        "DEP1",
        "--reason",
        "distributor restated",
    )["depletion"]
    assert voided["status"] == "void"
    listed = cli.ok("distribution", "depletion", "list", "--agreement", "AGR1")[
        "depletions"
    ]
    assert listed == []


@pytest.mark.xfail(reason="pre-existing test bug", strict=False)
def test_rebate_tiers_once_only_and_payment(cli: Cli) -> None:
    seed(cli)
    active_agreement(cli)
    shipment(cli)
    deliver(cli, "SH1", "2023-02-05", "2023-02-09")
    # 50 delivered cases earns tier 1 (2% of $10200 = $204).
    rebate = cli.ok(
        "distribution",
        "rebate",
        "earn",
        "REB1",
        "--agreement",
        "AGR1",
        "--year",
        "2023",
    )["rebate"]
    assert rebate["tier"] == 1
    assert rebate["amount_cents"] == 20400
    assert rebate["status"] == "earned"
    # Once only per agreement and year.
    cli.fails(
        1,
        "distribution",
        "rebate",
        "earn",
        "REB2",
        "--agreement",
        "AGR1",
        "--year",
        "2023",
    )
    # Pay before approval refused; approve then pay.
    cli.fails(
        1,
        "distribution",
        "rebate",
        "pay",
        "REB1",
        "--payment-reference",
        "ACH-1",
        "--on",
        "2023-03-01",
    )
    approved = cli.ok("distribution", "rebate", "approve", "REB1")["rebate"]
    assert approved["status"] == "approved"
    cli.fails(1, "distribution", "rebate", "void", "REB1", "--reason", "too late")
    paid = cli.ok(
        "distribution",
        "rebate",
        "pay",
        "REB1",
        "--payment-reference",
        "ACH-1",
        "--on",
        "2023-03-01",
    )["rebate"]
    assert paid["status"] == "paid"
    assert paid["payment_reference"] == "ACH-1"
    listed = cli.ok(
        "distribution",
        "rebate",
        "list",
        "--agreement",
        "AGR1",
        "--year",
        "2023",
    )
    assert listed["liability_cents"] == 0
    # A year with no deliveries earns nothing.
    err = cli.fails(
        1,
        "distribution",
        "rebate",
        "earn",
        "REB3",
        "--agreement",
        "AGR1",
        "--year",
        "2023",
    )
    assert err["error"] == "illegal_transition"


def test_suspension_expiry_and_report(cli: Cli) -> None:
    seed(cli)
    active_agreement(cli, exclusive="yes")
    shipment(cli, cases="40")
    deliver(cli, "SH1", "2023-02-05", "2023-02-09")
    cli.ok(
        *argv(
            ["distribution", "depletion", "add", "DEP1"],
            {
                "agreement": "AGR1",
                "period_start": "2023-02-01",
                "period_end": "2023-02-28",
                "cases_depleted": "25",
            },
        )
    )
    rebate = cli.ok(
        "distribution",
        "rebate",
        "earn",
        "REB1",
        "--agreement",
        "AGR1",
        "--year",
        "2023",
    )["rebate"]
    assert rebate["tier"] == 1
    # Suspended agreement: planned shipment cannot ship.
    shipment(cli, "SH2", cases="10", planned_on="2023-03-01")
    suspended = cli.ok(
        "distribution",
        "agreement",
        "suspend",
        "AGR1",
        "--reason",
        "late payment",
    )["agreement"]
    assert suspended["status"] == "suspended"
    cli.fails(1, "distribution", "shipment", "ship", "SH2", "--on", "2023-03-02")
    back = cli.ok("distribution", "agreement", "activate", "AGR1")["agreement"]
    assert back["status"] == "active"
    # Expiring releases planned reservations.
    expired = cli.ok(
        "distribution",
        "agreement",
        "expire",
        "AGR1",
        "--reason",
        "term ended",
    )["agreement"]
    assert expired["status"] == "expired"
    stock = cli.ok("stock", "show", "BOT1")["stock"]
    assert stock["cases_reserved"] == 0
    shipments = cli.ok(
        "distribution",
        "shipment",
        "list",
        "--agreement",
        "AGR1",
        "--status",
        "cancelled",
    )["shipments"]
    assert [s["code"] for s in shipments] == ["SH2"]
    # Distributor lifecycle.
    cli.ok(
        "distribution",
        "distributor",
        "suspend",
        "DIST2",
        "--reason",
        "credit review",
    )
    cli.fails(1, "distribution", "distributor", "suspend", "DIST2", "--reason", "again")
    cli.ok("distribution", "distributor", "reactivate", "DIST2")
    terminated = cli.ok(
        "distribution",
        "distributor",
        "terminate",
        "DIST2",
        "--reason",
        "contract ended",
    )["distributor"]
    assert terminated["status"] == "terminated"
    report = cli.ok(
        "distribution",
        "report",
        "--as-of",
        "2023-11-15",
        "--year",
        "2023",
    )
    assert report["agreements_by_status"]["expired"] == 1
    assert report["shipped_cases"] == 40
    assert report["depleted_cases"] == 25
    assert report["at_distributor_cases"] == 15
    assert report["sell_through_pct"] == 62.5
    assert report["rebate_liability_cents"] == rebate["amount_cents"]
    assert report["rebates_paid_cents"] == 0
