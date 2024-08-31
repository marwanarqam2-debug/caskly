"""Cellarage: insured cap, monthly accrual, arrears gate, closing."""

from __future__ import annotations

from helpers import Cli


def seed(cli: Cli) -> None:
    cli.ok("init")
    cli.ok(
        "cellarage",
        "add",
        "SMITH",
        "--owner",
        "J. Smith",
        "--fee-per-case",
        "2.50",
        "--insured-cap",
        "600",
        "--grace-days",
        "30",
        "--opened",
        "2023-01-01",
    )


def test_deposit_cap_and_monthly_billing(cli: Cli) -> None:
    seed(cli)
    cli.fails(
        2,
        "cellarage",
        "deposit",
        "SMITH",
        "--wine",
        "Reserve Cab",
        "--vintage",
        "2019",
        "--cases",
        "10",
        "--declared-value",
        "601",
        "--on",
        "2023-01-15",
    )
    account = cli.ok(
        "cellarage",
        "deposit",
        "SMITH",
        "--wine",
        "Reserve Cab",
        "--vintage",
        "2019",
        "--cases",
        "10",
        "--declared-value",
        "500",
        "--on",
        "2023-01-15",
    )["account"]
    assert account["cases_on_hand"] == 10
    assert account["insured_value_stored"] == "$5,000.00"
    # Three whole months to 2023-04-15: 3 x 10 x $2.50.
    account = cli.ok("cellarage", "bill", "SMITH", "--on", "2023-04-15")["account"]
    assert account["billed_now"] == "$75.00"
    assert account["balance_owed"] == "$75.00"
    # Billing again the same month charges nothing.
    cli.fails(1, "cellarage", "bill", "SMITH", "--on", "2023-04-20")
    account = cli.ok(
        "cellarage", "pay", "SMITH", "--amount", "75", "--on", "2023-04-21"
    )["account"]
    assert account["balance_owed"] == "$0.00"
    cli.fails(1, "cellarage", "pay", "SMITH", "--amount", "1", "--on", "2023-04-22")


def test_arrears_blocks_withdrawal(cli: Cli) -> None:
    seed(cli)
    account = cli.ok(
        "cellarage",
        "deposit",
        "SMITH",
        "--wine",
        "Estate Syrah",
        "--vintage",
        "2020",
        "--cases",
        "4",
        "--declared-value",
        "300",
        "--on",
        "2023-01-01",
    )["account"]
    deposit_id = str(account["deposit_id"])
    cli.ok("cellarage", "bill", "SMITH", "--on", "2023-03-01")  # 2 x 4 x 2.50
    cli.fails(
        1,
        "cellarage",
        "withdraw",
        "SMITH",
        "--deposit",
        deposit_id,
        "--cases",
        "5",
        "--on",
        "2023-03-10",
    )
    # Past the 30-day grace period the cellar door closes.
    cli.fails(
        1,
        "cellarage",
        "withdraw",
        "SMITH",
        "--deposit",
        deposit_id,
        "--cases",
        "1",
        "--on",
        "2023-04-15",
    )
    account = cli.ok(
        "cellarage",
        "withdraw",
        "SMITH",
        "--deposit",
        deposit_id,
        "--cases",
        "1",
        "--override-reason",
        "owner travelling",
        "--on",
        "2023-04-15",
    )["account"]
    assert account["cases_on_hand"] == 3
    assert account["in_arrears"] is True
    arrears = cli.ok("cellarage", "list", "--arrears", "--on", "2023-04-15")
    assert arrears["count"] == 1


def test_close_requires_empty_and_settled(cli: Cli) -> None:
    seed(cli)
    account = cli.ok(
        "cellarage",
        "deposit",
        "SMITH",
        "--wine",
        "Estate Syrah",
        "--vintage",
        "2020",
        "--cases",
        "2",
        "--declared-value",
        "300",
        "--on",
        "2023-01-01",
    )["account"]
    deposit_id = str(account["deposit_id"])
    cli.fails(1, "cellarage", "close", "SMITH", "--on", "2023-01-10")
    cli.ok(
        "cellarage",
        "withdraw",
        "SMITH",
        "--deposit",
        deposit_id,
        "--cases",
        "2",
        "--on",
        "2023-01-20",
    )
    account = cli.ok("cellarage", "close", "SMITH", "--on", "2023-01-21")["account"]
    assert account["status"] == "closed"
    cli.fails(
        1,
        "cellarage",
        "deposit",
        "SMITH",
        "--wine",
        "X",
        "--vintage",
        "2021",
        "--cases",
        "1",
        "--on",
        "2023-01-22",
    )
    shown = cli.ok("cellarage", "show", "SMITH", "--on", "2023-02-01")
    assert shown["deposits"][0]["status"] == "empty"


def test_report_and_validation(cli: Cli) -> None:
    seed(cli)
    cli.ok(
        "cellarage",
        "deposit",
        "SMITH",
        "--wine",
        "Old Vine Zin",
        "--vintage",
        "1998",
        "--cases",
        "6",
        "--declared-value",
        "450",
        "--on",
        "2023-01-01",
    )
    report = cli.ok("cellarage", "report", "--on", "2023-06-01")
    assert report["cases_stored"] == 6
    assert report["monthly_fee_run_rate"] == "$15.00"
    assert report["oldest_wine_stored"]["vintage"] == 1998
    cli.fails(
        1,
        "cellarage",
        "add",
        "SMITH",
        "--owner",
        "Other",
        "--fee-per-case",
        "1",
        "--insured-cap",
        "100",
    )
    cli.fails(2, "cellarage", "show", "NOPE")
