"""Crop insurance: cover caps, double-insurance, claims and payouts."""

from __future__ import annotations

from helpers import Cli


def seed(cli: Cli) -> None:
    cli.seed_vineyard()
    cli.ok("block", "add", "SOUTH", "--name", "South Field", "--area-ha", "1.8")


def policy(
    cli: Cli,
    code: str = "POL1",
    peril: str = "hail",
    limit: str = "100000",
    deductible: str = "5000",
    starts: str = "2023-01-01",
    ends: str = "2023-12-31",
) -> dict:
    return cli.ok(
        "insurance",
        "policy-add",
        code,
        "--insurer",
        "AgriShield",
        "--peril",
        peril,
        "--starts",
        starts,
        "--ends",
        ends,
        "--premium",
        "4200",
        "--deductible",
        deductible,
        "--limit",
        limit,
    )["policy"]


def active_policy(cli: Cli, code: str = "POL1", **kw: str) -> dict:
    policy(cli, code, **kw)
    cli.ok(
        "insurance",
        "cover",
        code,
        "--block",
        "NORTH",
        "--insured-value",
        "60000",
    )
    cli.ok(
        "insurance",
        "cover",
        code,
        "--block",
        "SOUTH",
        "--insured-value",
        "40000",
    )
    return cli.ok("insurance", "activate", code)["policy"]


def claim(
    cli: Cli,
    code: str = "CLM1",
    block: str = "NORTH",
    peril: str = "hail",
    incident: str = "2023-06-10",
    claimed: str = "30000",
    filed: str = "2023-06-15",
    policy_code: str = "POL1",
) -> dict:
    return cli.ok(
        "insurance",
        "claim-file",
        code,
        "--policy",
        policy_code,
        "--block",
        block,
        "--peril",
        peril,
        "--incident-on",
        incident,
        "--claimed-loss",
        claimed,
        "--description",
        "Hail stripped fruit across the block",
        "--on",
        filed,
    )["claim"]


def test_policy_validation_and_cover_caps(cli: Cli) -> None:
    seed(cli)
    err = cli.fails(
        2,
        "insurance",
        "policy-add",
        "BAD",
        "--insurer",
        "X",
        "--peril",
        "hail",
        "--starts",
        "2023-12-31",
        "--ends",
        "2023-01-01",
        "--premium",
        "100",
        "--limit",
        "1000",
    )
    assert "after" in err["message"]
    cli.fails(
        2,
        "insurance",
        "policy-add",
        "BAD",
        "--insurer",
        "X",
        "--peril",
        "hail",
        "--starts",
        "2023-01-01",
        "--ends",
        "2023-12-31",
        "--premium",
        "0",
        "--limit",
        "1000",
    )
    cli.fails(
        2,
        "insurance",
        "policy-add",
        "BAD",
        "--insurer",
        "X",
        "--peril",
        "hail",
        "--starts",
        "2023-01-01",
        "--ends",
        "2023-12-31",
        "--premium",
        "100",
        "--deductible",
        "1000",
        "--limit",
        "1000",
    )
    made = policy(cli)
    assert made["status"] == "draft"
    assert made["premium_cents"] == 420000
    cli.fails(
        1,
        "insurance",
        "policy-add",
        "POL1",
        "--insurer",
        "Y",
        "--peril",
        "frost",
        "--starts",
        "2023-01-01",
        "--ends",
        "2023-12-31",
        "--premium",
        "100",
        "--limit",
        "1000",
    )
    # Activation needs covered blocks.
    err = cli.fails(1, "insurance", "activate", "POL1")
    assert "covers no blocks" in err["message"]
    cli.ok(
        "insurance",
        "cover",
        "POL1",
        "--block",
        "NORTH",
        "--insured-value",
        "60000",
    )
    # Duplicate cover and aggregate-limit breach are both refused.
    cli.fails(
        1,
        "insurance",
        "cover",
        "POL1",
        "--block",
        "NORTH",
        "--insured-value",
        "1000",
    )
    err = cli.fails(
        1,
        "insurance",
        "cover",
        "POL1",
        "--block",
        "SOUTH",
        "--insured-value",
        "40001",
    )
    assert "aggregate limit" in err["message"]
    cli.fails(
        2,
        "insurance",
        "cover",
        "POL1",
        "--block",
        "GHOST",
        "--insured-value",
        "1000",
    )
    cli.ok(
        "insurance",
        "cover",
        "POL1",
        "--block",
        "SOUTH",
        "--insured-value",
        "40000",
    )
    shown = cli.ok("insurance", "activate", "POL1")["policy"]
    assert shown["status"] == "active"
    assert shown["insured_total_cents"] == 10000000
    assert [b["block"] for b in shown["blocks"]] == ["NORTH", "SOUTH"]
    # Cover is frozen once active.
    cli.fails(
        1,
        "insurance",
        "cover",
        "POL1",
        "--block",
        "SOUTH",
        "--insured-value",
        "1",
    )
    cli.fails(1, "insurance", "activate", "POL1")
    cli.fails(2, "insurance", "show", "NOPE")


def test_double_insurance_refused_but_other_peril_allowed(cli: Cli) -> None:
    seed(cli)
    active_policy(cli)
    policy(cli, "POL2", peril="hail", limit="50000")
    cli.ok(
        "insurance",
        "cover",
        "POL2",
        "--block",
        "NORTH",
        "--insured-value",
        "50000",
    )
    err = cli.fails(1, "insurance", "activate", "POL2")
    assert "already insured" in err["message"]
    # A different peril on the same block is fine.
    policy(cli, "POL3", peril="frost", limit="50000")
    cli.ok(
        "insurance",
        "cover",
        "POL3",
        "--block",
        "NORTH",
        "--insured-value",
        "50000",
    )
    assert cli.ok("insurance", "activate", "POL3")["policy"]["status"] == "active"
    # Multi-peril overlaps everything.
    policy(cli, "POL4", peril="multi_peril", limit="50000")
    cli.ok(
        "insurance",
        "cover",
        "POL4",
        "--block",
        "SOUTH",
        "--insured-value",
        "50000",
    )
    cli.fails(1, "insurance", "activate", "POL4")
    # Non-overlapping term is fine even for the same peril.
    policy(
        cli,
        "POL5",
        peril="hail",
        limit="50000",
        starts="2024-01-01",
        ends="2024-12-31",
    )
    cli.ok(
        "insurance",
        "cover",
        "POL5",
        "--block",
        "NORTH",
        "--insured-value",
        "50000",
    )
    assert cli.ok("insurance", "activate", "POL5")["policy"]["status"] == "active"
    listed = cli.ok("insurance", "list", "--status", "active")
    assert [p["code"] for p in listed["policies"]] == ["POL1", "POL3", "POL5"]
    listed = cli.ok("insurance", "list", "--peril", "frost")
    assert [p["code"] for p in listed["policies"]] == ["POL3"]


def test_retired_block_cannot_be_covered(cli: Cli) -> None:
    seed(cli)
    cli.ok("block", "status", "SOUTH", "retired")
    policy(cli)
    err = cli.fails(
        1,
        "insurance",
        "cover",
        "POL1",
        "--block",
        "SOUTH",
        "--insured-value",
        "1000",
    )
    assert "retired" in err["message"]


def test_claim_filing_rules(cli: Cli) -> None:
    seed(cli)
    policy(cli)  # still a draft
    err = cli.fails(
        1,
        "insurance",
        "claim-file",
        "CLM1",
        "--policy",
        "POL1",
        "--block",
        "NORTH",
        "--peril",
        "hail",
        "--incident-on",
        "2023-06-10",
        "--claimed-loss",
        "1000",
        "--description",
        "storm",
        "--on",
        "2023-06-15",
    )
    assert "draft" in err["message"]
    cli.ok(
        "insurance",
        "cover",
        "POL1",
        "--block",
        "NORTH",
        "--insured-value",
        "60000",
    )
    cli.ok("insurance", "activate", "POL1")
    base = (
        "insurance",
        "claim-file",
        "CLM1",
        "--policy",
        "POL1",
        "--block",
        "NORTH",
        "--description",
        "storm",
    )
    # Wrong peril, incident outside term, filing before incident,
    # uncovered block, claim above insured value.
    cli.fails(
        2,
        *base,
        "--peril",
        "frost",
        "--incident-on",
        "2023-06-10",
        "--claimed-loss",
        "1000",
        "--on",
        "2023-06-15",
    )
    cli.fails(
        2,
        *base,
        "--peril",
        "hail",
        "--incident-on",
        "2023-12-31",
        "--claimed-loss",
        "1000",
        "--on",
        "2023-01-05",
    )
    cli.fails(
        2,
        *base,
        "--peril",
        "hail",
        "--incident-on",
        "2023-06-10",
        "--claimed-loss",
        "1000",
        "--on",
        "2023-06-09",
    )
    cli.fails(
        2,
        "insurance",
        "claim-file",
        "CLM1",
        "--policy",
        "POL1",
        "--block",
        "SOUTH",
        "--peril",
        "hail",
        "--incident-on",
        "2023-06-10",
        "--claimed-loss",
        "1000",
        "--description",
        "storm",
        "--on",
        "2023-06-15",
    )
    err = cli.fails(
        2,
        *base,
        "--peril",
        "hail",
        "--incident-on",
        "2023-06-10",
        "--claimed-loss",
        "60001",
        "--on",
        "2023-06-15",
    )
    assert "insured value" in err["message"]
    # Filed more than ninety days after the term ends.
    err = cli.fails(
        1,
        *base,
        "--peril",
        "hail",
        "--incident-on",
        "2023-12-20",
        "--claimed-loss",
        "1000",
        "--on",
        "2024-04-15",
    )
    assert "90 days" in err["message"]
    made = claim(cli)
    assert made["status"] == "filed"
    assert made["claimed_loss_cents"] == 3000000
    # Same block and incident cannot be claimed twice.
    err = cli.fails(
        1,
        "insurance",
        "claim-file",
        "CLM2",
        "--policy",
        "POL1",
        "--block",
        "NORTH",
        "--peril",
        "hail",
        "--incident-on",
        "2023-06-10",
        "--claimed-loss",
        "5000",
        "--description",
        "again",
        "--on",
        "2023-06-16",
    )
    assert "already covers" in err["message"]


def test_assess_approve_pay_flow(cli: Cli) -> None:
    seed(cli)
    active_policy(cli)
    claim(cli)
    # Cannot approve or pay before assessment.
    cli.fails(1, "insurance", "claim-approve", "CLM1")
    cli.fails(1, "insurance", "claim-pay", "CLM1", "--amount", "100")
    # Assessment may not exceed the claim.
    cli.fails(
        2,
        "insurance",
        "claim-assess",
        "CLM1",
        "--assessed-loss",
        "30001",
        "--assessor",
        "Loss Adjusters Ltd",
    )
    assessed = cli.ok(
        "insurance",
        "claim-assess",
        "CLM1",
        "--assessed-loss",
        "28000",
        "--assessor",
        "Loss Adjusters Ltd",
    )["claim"]
    assert assessed["status"] == "assessed"
    cli.fails(
        1,
        "insurance",
        "claim-assess",
        "CLM1",
        "--assessed-loss",
        "1",
        "--assessor",
        "X",
    )
    approved = cli.ok("insurance", "claim-approve", "CLM1")["claim"]
    # 28,000 assessed less 5,000 deductible.
    assert approved["payout_cents"] == 2300000
    assert approved["outstanding_cents"] == 2300000
    cli.fails(1, "insurance", "claim-deny", "CLM1", "--reason", "late")
    cli.fails(1, "insurance", "claim-withdraw", "CLM1")
    # Tranches capped at the payout.
    cli.fails(
        1,
        "insurance",
        "claim-pay",
        "CLM1",
        "--amount",
        "23001",
        "--on",
        "2023-07-01",
    )
    cli.fails(
        2,
        "insurance",
        "claim-pay",
        "CLM1",
        "--amount",
        "100",
        "--on",
        "2023-06-01",
    )
    part = cli.ok(
        "insurance",
        "claim-pay",
        "CLM1",
        "--amount",
        "10000",
        "--ref",
        "WIRE-1",
        "--on",
        "2023-07-01",
    )["claim"]
    assert part["status"] == "partially_paid"
    assert part["paid_cents"] == 1000000
    done = cli.ok(
        "insurance",
        "claim-pay",
        "CLM1",
        "--amount",
        "13000",
        "--method",
        "cheque",
        "--on",
        "2023-07-20",
    )["claim"]
    assert done["status"] == "paid"
    assert done["outstanding_cents"] == 0
    assert len(done["payments"]) == 2
    cli.fails(
        1,
        "insurance",
        "claim-pay",
        "CLM1",
        "--amount",
        "1",
        "--on",
        "2023-07-21",
    )
    shown = cli.ok("insurance", "claim-show", "CLM1")["claim"]
    assert shown["policy"] == "POL1" and shown["block"] == "NORTH"
    listed = cli.ok("insurance", "claims", "--status", "paid")
    assert [c["code"] for c in listed["claims"]] == ["CLM1"]
    listed = cli.ok("insurance", "claims", "--policy", "POL1", "--peril", "hail")
    assert listed["count"] == 1


def test_below_deductible_must_be_denied(cli: Cli) -> None:
    seed(cli)
    active_policy(cli)
    claim(cli, claimed="4000")
    cli.ok(
        "insurance",
        "claim-assess",
        "CLM1",
        "--assessed-loss",
        "4000",
        "--assessor",
        "Adjuster",
    )
    err = cli.fails(1, "insurance", "claim-approve", "CLM1")
    assert "deductible" in err["message"]
    denied = cli.ok(
        "insurance",
        "claim-deny",
        "CLM1",
        "--reason",
        "Below the policy deductible",
    )["claim"]
    assert denied["status"] == "denied"
    assert denied["denial_reason"] == "Below the policy deductible"
    # After denial the same incident may be re-filed with new evidence.
    again = claim(cli, code="CLM2", claimed="20000")
    assert again["status"] == "filed"
    withdrawn = cli.ok("insurance", "claim-withdraw", "CLM2")["claim"]
    assert withdrawn["status"] == "withdrawn"
    cli.fails(1, "insurance", "claim-withdraw", "CLM2")


def test_aggregate_limit_caps_later_claims(cli: Cli) -> None:
    seed(cli)
    # Limit 100k; NORTH insured 60k, SOUTH 40k, deductible 0.
    active_policy(cli, deductible="0")
    claim(cli, claimed="60000")
    cli.ok(
        "insurance",
        "claim-assess",
        "CLM1",
        "--assessed-loss",
        "60000",
        "--assessor",
        "A",
    )
    assert (
        cli.ok("insurance", "claim-approve", "CLM1")["claim"]["payout_cents"] == 6000000
    )
    claim(
        cli,
        code="CLM2",
        block="SOUTH",
        incident="2023-07-01",
        claimed="40000",
        filed="2023-07-05",
    )
    cli.ok(
        "insurance",
        "claim-assess",
        "CLM2",
        "--assessed-loss",
        "40000",
        "--assessor",
        "A",
    )
    assert (
        cli.ok("insurance", "claim-approve", "CLM2")["claim"]["payout_cents"] == 4000000
    )
    shown = cli.ok("insurance", "show", "POL1")["policy"]
    assert shown["remaining_limit_cents"] == 0
    assert shown["claims_by_status"] == {"approved": 2}
    # A third loss finds the aggregate exhausted.
    claim(
        cli,
        code="CLM3",
        incident="2023-08-01",
        claimed="10000",
        filed="2023-08-05",
    )
    cli.ok(
        "insurance",
        "claim-assess",
        "CLM3",
        "--assessed-loss",
        "10000",
        "--assessor",
        "A",
    )
    err = cli.fails(1, "insurance", "claim-approve", "CLM3")
    assert "exhausted" in err["message"]


def test_cancel_and_expire_sweep(cli: Cli) -> None:
    seed(cli)
    active_policy(cli)
    claim(cli)
    err = cli.fails(1, "insurance", "cancel", "POL1", "--reason", "sold the estate")
    assert "open claim" in err["message"]
    swept = cli.ok("insurance", "expire-sweep", "--as-of", "2024-01-15")
    assert swept["expired"] == []
    assert swept["skipped"] == [{"code": "POL1", "open_claims": 1}]
    cli.ok("insurance", "claim-withdraw", "CLM1")
    swept = cli.ok("insurance", "expire-sweep", "--as-of", "2024-01-15")
    assert swept["expired"] == ["POL1"]
    assert cli.ok("insurance", "show", "POL1")["policy"]["status"] == "expired"
    # Incident inside the term can still be claimed after expiry,
    # inside the ninety-day filing window.
    late = claim(
        cli,
        code="CLM9",
        incident="2023-12-20",
        claimed="9000",
        filed="2024-02-01",
    )
    assert late["status"] == "filed"
    cli.fails(1, "insurance", "cancel", "POL1", "--reason", "x")
    policy(cli, "POLX", peril="fire", limit="10000")
    cancelled = cli.ok("insurance", "cancel", "POLX", "--reason", "changed insurer")[
        "policy"
    ]
    assert cancelled["status"] == "cancelled"
    assert cancelled["cancel_reason"] == "changed insurer"


def test_report_totals(cli: Cli) -> None:
    seed(cli)
    active_policy(cli)
    claim(cli)
    cli.ok(
        "insurance",
        "claim-assess",
        "CLM1",
        "--assessed-loss",
        "28000",
        "--assessor",
        "A",
    )
    cli.ok("insurance", "claim-approve", "CLM1")
    cli.ok(
        "insurance",
        "claim-pay",
        "CLM1",
        "--amount",
        "23000",
        "--on",
        "2023-07-01",
    )
    claim(
        cli,
        code="CLM2",
        block="SOUTH",
        incident="2023-07-02",
        claimed="5000",
        filed="2023-07-06",
    )
    report = cli.ok("insurance", "report")
    assert report["policies"] == 1
    assert report["policies_by_status"] == {"active": 1}
    assert report["premium_cents"] == 420000
    assert report["claims"] == 2
    assert report["claims_by_status"] == {"paid": 1, "filed": 1}
    assert report["paid_cents"] == 2300000
    assert report["outstanding"] == "$0.00"
    assert report["loss_ratio_percent"] == round(2300000 * 100 / 420000, 1)
    assert report["by_peril"]["hail"] == {
        "claims": 2,
        "paid_cents": 2300000,
        "paid": "$23,000.00",
    }
    assert [c["code"] for c in report["open_claims"]] == ["CLM2"]
    assert report["active_remaining_limit"] == "$77,000.00"
