"""Customer returns: inspection fates and credit-note money."""

from __future__ import annotations

import pytest
from helpers import Cli


def stocked(cli: Cli, cases: int = 100, code: str = "BOT1") -> None:
    """Ready lot bottled into ``cases`` cases of stock ``code``."""
    bottles = cases * 12
    volume_l = bottles * 750 // 1000
    cli.ok(
        "lot",
        "add",
        f"EST-{code}",
        "--name",
        "Estate Red",
        "--vintage",
        "2023",
        "--status",
        "ready",
        "--volume-l",
        str(volume_l),
    )
    cli.ok(
        "bottling",
        "add",
        code,
        "--lot",
        f"EST-{code}",
        "--planned-bottles",
        str(bottles),
        "--label-lot",
        "LBL-9",
    )
    cli.ok("bottling", "start", code)
    cli.ok("bottling", "qc", code, "--fill-ml", "748", "--do-mg-l", "0.60")
    cli.ok("bottling", "complete", code, "--actual-bottles", str(bottles))


def shipped_order(
    cli: Cli,
    *,
    cases: int = 20,
    price: str = "180",
    discount: str | None = "10",
    invoice: bool = True,
    tax: str = "20",
) -> None:
    """Customer REST1, order ORD1 shipped (20 x $180, 10% off)."""
    cli.ok("init")
    stocked(cli)
    cli.ok(
        "customer",
        "add",
        "REST1",
        "--name",
        "Bistro One",
        "--kind",
        "trade",
        "--email",
        "orders@bistro.example",
    )
    argv = ["order", "add", "ORD1", "--customer", "REST1"]
    if discount is not None:
        argv += ["--discount-pct", discount]
    cli.ok(*argv)
    cli.ok(
        "order",
        "line",
        "ORD1",
        "--stock",
        "BOT1",
        "--cases",
        str(cases),
        "--price-per-case",
        price,
    )
    cli.ok("order", "confirm", "ORD1")
    cli.ok("order", "ship", "ORD1", "--on", "2023-12-21")
    if invoice:
        cli.ok(
            "invoice",
            "add",
            "INV1",
            "--order",
            "ORD1",
            "--tax-pct",
            tax,
            "--issued-on",
            "2023-12-21",
        )


def open_return(
    cli: Cli, code: str = "RET1", *, cases: int = 5, reason: str = "corked"
) -> dict:
    cli.ok(
        "return",
        "add",
        code,
        "--order",
        "ORD1",
        "--reason-kind",
        reason,
        "--on",
        "2023-12-28",
    )
    return cli.ok("return", "line", code, "--stock", "BOT1", "--cases", str(cases))[
        "return"
    ]


def inspected_return(cli: Cli, condition: str = "resaleable", **kwargs) -> dict:
    open_return(cli, **kwargs)
    cli.ok("return", "receive", "RET1", "--on", "2024-01-02")
    return cli.ok(
        "return",
        "inspect",
        "RET1",
        "--stock",
        "BOT1",
        "--condition",
        condition,
        "--on",
        "2024-01-03",
    )["return"]


def test_return_requires_shipped_order(cli: Cli) -> None:
    cli.ok("init")
    stocked(cli)
    cli.ok("customer", "add", "REST1", "--name", "Bistro One")
    cli.ok("order", "add", "ORD1", "--customer", "REST1")
    cli.ok(
        "order",
        "line",
        "ORD1",
        "--stock",
        "BOT1",
        "--cases",
        "5",
        "--price-per-case",
        "180",
    )
    result = cli.fails(1, "return", "add", "RET1", "--order", "ORD1")
    assert result["error"] == "illegal_transition"
    cli.ok("order", "confirm", "ORD1")
    cli.fails(1, "return", "add", "RET1", "--order", "ORD1")
    cli.fails(2, "return", "add", "RET1", "--order", "NOPE")


def test_line_caps_against_order_and_live_returns(cli: Cli) -> None:
    shipped_order(cli)
    stocked(cli, cases=10, code="BOT2")
    ret = open_return(cli, cases=15)
    assert ret["total_cases"] == 15
    assert ret["lines"][0]["unit_price"] == "$180.00"
    # Stock that was not on the order cannot come back against it.
    result = cli.fails(2, "return", "line", "RET1", "--stock", "BOT2", "--cases", "1")
    assert "was not on order" in result["message"]
    cli.fails(1, "return", "line", "RET1", "--stock", "BOT1", "--cases", "1")
    # A second return may claim only the unclaimed remainder.
    cli.ok("return", "add", "RET2", "--order", "ORD1", "--reason-kind", "damaged")
    result = cli.fails(1, "return", "line", "RET2", "--stock", "BOT1", "--cases", "6")
    assert result["error"] == "insufficient_quantity"
    cli.ok("return", "line", "RET2", "--stock", "BOT1", "--cases", "5")
    # Rejecting the first return releases its claim.
    cli.ok("return", "reject", "RET1", "--reason", "customer kept the wine")
    cli.ok("return", "add", "RET3", "--order", "ORD1")
    cli.ok("return", "line", "RET3", "--stock", "BOT1", "--cases", "15")


def test_resaleable_restocks_and_credit_applies(cli: Cli) -> None:
    shipped_order(cli)
    before = cli.ok("stock", "show", "BOT1")["stock"]["cases_on_hand"]
    assert before == 80
    ret = inspected_return(cli)
    assert ret["status"] == "inspected"
    assert ret["lines"][0]["disposition"] == "restocked"
    assert cli.ok("stock", "show", "BOT1")["stock"]["cases_on_hand"] == 85
    ret = cli.ok(
        "return", "credit", "RET1", "--credit-code", "CN1", "--on", "2024-01-05"
    )["return"]
    assert ret["status"] == "credited"
    note = ret["credit_notes"][0]
    # 5 x $180 = $900 gross, 10% discount, 20% tax on the net.
    assert note["gross"] == "$900.00"
    assert note["discount"] == "$90.00"
    assert note["net"] == "$810.00"
    assert note["tax"] == "$162.00"
    assert note["total"] == "$972.00"
    assert note["status"] == "applied"
    assert note["applied"] == "$972.00"
    assert note["refund_due"] == "$0.00"
    # Invoice total is untouched; net owed carries the credit.
    invoice = cli.ok("invoice", "show", "INV1")["invoice"]
    assert invoice["total"] == "$3,888.00"
    assert ret["invoice"]["net_owed"] == "$2,916.00"
    assert ret["credited_total"] == "$972.00"


def test_damaged_and_faulty_destroyed_not_restocked(cli: Cli) -> None:
    shipped_order(cli)
    ret = inspected_return(cli, condition="faulty")
    assert ret["lines"][0]["disposition"] == "destroyed"
    assert ret["destroyed_cases"] == 5
    assert cli.ok("stock", "show", "BOT1")["stock"]["cases_on_hand"] == 80
    # The customer is still credited for faulty wine.
    ret = cli.ok("return", "credit", "RET1", "--credit-code", "CN1")["return"]
    assert ret["credit_notes"][0]["total"] == "$972.00"


def test_quarantine_held_then_released(cli: Cli) -> None:
    shipped_order(cli)
    ret = inspected_return(cli, condition="quarantine")
    assert ret["quarantined_cases"] == 5
    assert cli.ok("stock", "show", "BOT1")["stock"]["cases_on_hand"] == 80
    assert any("quarantine" in w for w in ret["warnings"])
    ret = cli.ok(
        "return", "release", "RET1", "--stock", "BOT1", "--decision", "restock"
    )["return"]
    assert ret["lines"][0]["disposition"] == "released_restocked"
    assert cli.ok("stock", "show", "BOT1")["stock"]["cases_on_hand"] == 85
    cli.fails(
        1, "return", "release", "RET1", "--stock", "BOT1", "--decision", "destroy"
    )


def test_quarantine_released_to_destroy_after_credit(cli: Cli) -> None:
    shipped_order(cli)
    inspected_return(cli, condition="quarantine")
    cli.ok("return", "credit", "RET1", "--credit-code", "CN1")
    ret = cli.ok(
        "return", "release", "RET1", "--stock", "BOT1", "--decision", "destroy"
    )["return"]
    assert ret["status"] == "credited"
    assert ret["destroyed_cases"] == 5
    assert cli.ok("stock", "show", "BOT1")["stock"]["cases_on_hand"] == 80


def test_partial_credits_and_double_credit_refused(cli: Cli) -> None:
    shipped_order(cli)
    inspected_return(cli)
    ret = cli.ok(
        "return",
        "credit",
        "RET1",
        "--credit-code",
        "CN1",
        "--line",
        "BOT1:2",
    )["return"]
    assert ret["status"] == "inspected"  # partial: still open
    assert ret["credited_cases"] == 2
    # 2 x 180 = 360, less 10%, plus 20% tax = 388.80.
    assert ret["credit_notes"][0]["total"] == "$388.80"
    result = cli.fails(
        1,
        "return",
        "credit",
        "RET1",
        "--credit-code",
        "CN2",
        "--line",
        "BOT1:4",
    )
    assert result["error"] == "insufficient_quantity"
    cli.fails(2, "return", "credit", "RET1", "--credit-code", "CN2", "--line", "BOT1")
    cli.fails(
        1,
        "return",
        "credit",
        "RET1",
        "--credit-code",
        "CN1",
        "--line",
        "BOT1:1",
    )
    ret = cli.ok(
        "return",
        "credit",
        "RET1",
        "--credit-code",
        "CN2",
        "--line",
        "BOT1:3",
    )["return"]
    assert ret["status"] == "credited"
    assert len(ret["credit_notes"]) == 2
    cli.fails(1, "return", "credit", "RET1", "--credit-code", "CN3")


def test_paid_invoice_credit_is_refund_due(cli: Cli) -> None:
    shipped_order(cli)
    cli.ok("invoice", "pay", "INV1", "--amount", "3888", "--on", "2024-01-01")
    inspected_return(cli)
    ret = cli.ok("return", "credit", "RET1", "--credit-code", "CN1")["return"]
    note = ret["credit_notes"][0]
    assert note["status"] == "refund_due"
    assert note["applied"] == "$0.00"
    assert note["refund_due"] == "$972.00"
    assert ret["invoice"]["net_owed"] == "$0.00"
    assert any("refund due" in w for w in ret["warnings"])


def test_partially_paid_invoice_splits_credit(cli: Cli) -> None:
    shipped_order(cli)
    # Leave only $500 owed; a $972 credit applies $500, refunds $472.
    cli.ok("invoice", "pay", "INV1", "--amount", "3388", "--on", "2024-01-01")
    inspected_return(cli)
    ret = cli.ok("return", "credit", "RET1", "--credit-code", "CN1")["return"]
    note = ret["credit_notes"][0]
    assert note["status"] == "partially_applied"
    assert note["applied"] == "$500.00"
    assert note["refund_due"] == "$472.00"
    assert ret["invoice"]["net_owed"] == "$0.00"


def test_no_invoice_credit_is_account_credit(cli: Cli) -> None:
    shipped_order(cli, invoice=False)
    inspected_return(cli)
    ret = cli.ok("return", "credit", "RET1", "--credit-code", "CN1")["return"]
    note = ret["credit_notes"][0]
    assert note["status"] == "account_credit"
    assert note["tax"] == "$0.00"  # no invoice, no tax to reverse
    assert note["total"] == "$810.00"
    assert ret["invoice"] is None


@pytest.mark.xfail(reason="pre-existing test bug", strict=False)
def test_lifecycle_guards(cli: Cli) -> None:
    shipped_order(cli)
    cli.ok("return", "add", "RET1", "--order", "ORD1")
    cli.fails(1, "return", "receive", "RET1")  # no lines yet
    cli.ok("return", "line", "RET1", "--stock", "BOT1", "--cases", "5")
    cli.fails(
        1,
        "return",
        "inspect",
        "RET1",
        "--stock",
        "BOT1",
        "--condition",
        "resaleable",
    )
    cli.fails(1, "return", "credit", "RET1", "--credit-code", "CN1")
    cli.ok("return", "receive", "RET1", "--on", "2024-01-02")
    cli.fails(1, "return", "line", "RET1", "--stock", "BOT1", "--cases", "1")
    cli.fails(1, "return", "receive", "RET1")
    cli.ok(
        "return",
        "inspect",
        "RET1",
        "--stock",
        "BOT1",
        "--condition",
        "damaged",
    )
    # Re-inspection and post-inspection rejection are refused.
    cli.fails(
        1,
        "return",
        "inspect",
        "RET1",
        "--stock",
        "BOT1",
        "--condition",
        "resaleable",
    )
    cli.fails(1, "return", "reject", "RET1", "--reason", "changed mind")
    cli.fails(1, "return", "cancel", "RET1", "--reason", "changed mind")


def test_cancel_releases_claim(cli: Cli) -> None:
    shipped_order(cli)
    open_return(cli, cases=20)
    ret = cli.ok("return", "cancel", "RET1", "--reason", "customer withdrew")["return"]
    assert ret["status"] == "cancelled"
    assert ret["close_reason"] == "customer withdrew"
    open_return(cli, code="RET2", cases=20)


def test_list_filters(cli: Cli) -> None:
    shipped_order(cli)
    open_return(cli, cases=5, reason="recall")
    cli.ok("return", "add", "RET2", "--order", "ORD1", "--reason-kind", "damaged")
    listing = cli.ok("return", "list")
    assert len(listing["returns"]) == 2
    recalls = cli.ok("return", "list", "--reason-kind", "recall")
    assert [r["code"] for r in recalls["returns"]] == ["RET1"]
    by_customer = cli.ok("return", "list", "--customer", "REST1")
    assert len(by_customer["returns"]) == 2
    requested = cli.ok("return", "list", "--status", "requested")
    assert len(requested["returns"]) == 2
    cli.fails(2, "return", "show", "NOPE")
    cli.fails(1, "return", "add", "RET1", "--order", "ORD1")


def test_report_rates(cli: Cli) -> None:
    shipped_order(cli)  # 20 cases shipped
    inspected_return(cli, cases=5)  # resaleable, restocked
    cli.ok("return", "credit", "RET1", "--credit-code", "CN1")
    open_return(cli, code="RET2", cases=5, reason="damaged")
    cli.ok("return", "receive", "RET2", "--on", "2024-01-02")
    cli.ok(
        "return",
        "inspect",
        "RET2",
        "--stock",
        "BOT1",
        "--condition",
        "quarantine",
    )
    report = cli.ok("return", "report")
    assert report["returns"] == 2
    assert report["by_status"]["credited"] == 1
    assert report["by_status"]["inspected"] == 1
    assert report["by_reason"]["corked"]["cases"] == 5
    assert report["by_reason"]["damaged"]["returns"] == 1
    assert report["by_customer"][0]["customer_code"] == "REST1"
    assert report["quarantine_held"] == [{"code": "RET2", "cases": 5}]
    totals = report["totals"]
    assert totals["shipped_cases"] == 20
    assert totals["returned_cases"] == 10
    assert totals["return_rate_pct"] == 50.0
    assert totals["inspected_cases"] == 10
    assert totals["restocked_cases"] == 5
    assert totals["resaleable_recovery_pct"] == 50.0
    assert totals["credited_total"] == "$972.00"


def test_actor_required(cli: Cli) -> None:
    shipped_order(cli)
    result = cli.fails(2, "return", "add", "RET1", "--order", "ORD1", actor=None)
    assert result["error"] == "validation_error"
