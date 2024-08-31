"""Pallet hire: FIFO pallet-days, charges and ledger settlement."""

from __future__ import annotations

from typing import Any

import pytest
from helpers import Cli


@pytest.fixture()
def cli(tmp_path: Any, capsys: pytest.CaptureFixture[str]) -> Cli:
    c = Cli(tmp_path / "caskly.db", capsys)
    c.seed_vineyard()
    return c


def open_contract(
    cli: Cli, code: str = "CHEP1", expect: int = 0, **over: str
) -> dict[str, Any]:
    args = {
        "--supplier": "PoolCo",
        "--pallet-type": "euro",
        "--hire-rate": "0.04",
        "--issue-fee": "1.50",
        "--loss-charge": "25",
        "--damage-charge": "8",
        "--free-days": "7",
        "--on": "2023-01-01",
    }
    args.update({("--" + k.replace("_", "-")): v for k, v in over.items()})
    argv = ["pallet", "open", code]
    for key, value in args.items():
        if value:
            argv += [key, value]
    return cli.fails(expect, *argv) if expect else cli.ok(*argv)


def move(
    cli: Cli,
    kind: str,
    pallets: str,
    on: str,
    code: str = "CHEP1",
    expect: int = 0,
) -> dict[str, Any]:
    argv = [
        "pallet",
        kind,
        code,
        "--pallets",
        pallets,
        "--reference",
        f"REF-{kind}-{on}",
        "--on",
        on,
    ]
    return cli.fails(expect, *argv) if expect else cli.ok(*argv)


def test_fifo_pallet_days_and_settlement(cli: Cli) -> None:
    contract = open_contract(cli)["contract"]
    assert contract["balance"] == 0
    assert contract["hire_rate"] == "$0.04"
    move(cli, "issue", "100", "2023-01-01")
    move(cli, "issue", "50", "2023-01-11")
    # Return 120 on Jan 21: FIFO closes all 100 of batch one
    # (20 days held, 13 chargeable) and 20 of batch two
    # (10 days held, 3 chargeable); 30 of batch two stay out.
    view = move(cli, "return", "120", "2023-01-21")["contract"]
    assert view["balance"] == 30
    assert view["open_batches"] == 1
    assert view["oldest_batch_age_days"] == 10
    # Gross: 100*20 + 20*10 + 30*10 = 2500 pallet-days.
    assert view["gross_pallet_days"] == 2500
    # Chargeable: 100*13 + 20*3 + 30*3 = 1450.
    assert view["chargeable_pallet_days"] == 1450
    assert view["hire_accrued"] == "$58.00"  # 1450 * $0.04
    assert view["issue_fees"] == "$225.00"  # 150 * $1.50
    assert view["settlement_due"] == "$283.00"
    assert "settlement-due" in view["flags"]

    # A settlement that does not match the ledger is refused.
    err = cli.fails(
        2,
        "pallet",
        "settle",
        "CHEP1",
        "--amount",
        "280",
        "--reference",
        "SET-1",
        "--on",
        "2023-01-21",
    )
    assert "does not match the ledger" in err["message"]
    settled = cli.ok(
        "pallet",
        "settle",
        "CHEP1",
        "--amount",
        "283",
        "--reference",
        "SET-1",
        "--on",
        "2023-01-21",
    )["contract"]
    assert settled["settled"] == "$283.00"
    assert settled["settlement_due"] == "$0.00"
    assert settled["settlements"] == 1

    # Ten more days on the 30 still out: 300 more chargeable days.
    later = cli.ok("pallet", "list", "--as-of", "2023-01-31")["contracts"][0]
    assert later["chargeable_pallet_days"] == 1750
    assert later["settlement_due"] == "$12.00"


def test_free_days_cover_short_holds(cli: Cli) -> None:
    open_contract(cli)
    move(cli, "issue", "10", "2023-01-01")
    view = move(cli, "return", "10", "2023-01-05")["contract"]
    assert view["gross_pallet_days"] == 40
    assert view["chargeable_pallet_days"] == 0
    assert view["hire_accrued"] == "$0.00"
    assert view["settlement_due"] == "$15.00"  # issue fees only


def test_returns_cannot_pass_balance(cli: Cli) -> None:
    open_contract(cli)
    move(cli, "issue", "10", "2023-01-01")
    err = move(cli, "return", "11", "2023-01-02", expect=2)
    assert "passes the 10 pallets on site" in err["message"]
    err = move(cli, "loss", "11", "2023-01-02", expect=2)
    assert "passes the 10" in err["message"]
    view = move(cli, "loss", "2", "2023-01-02")["contract"]
    assert view["balance"] == 8
    assert view["loss_charges"] == "$50.00"
    assert "pallets-lost" in view["flags"]
    view = move(cli, "damage", "3", "2023-01-03")["contract"]
    assert view["balance"] == 5
    assert view["damage_charges"] == "$24.00"


def test_open_bands_and_duplicates(cli: Cli) -> None:
    err = open_contract(cli, hire_rate="0", expect=2)
    assert "hire-rate must be positive" in err["message"]
    err = open_contract(cli, damage_charge="30", expect=2)
    assert "cannot cost more than one lost" in err["message"]
    err = open_contract(cli, free_days="61", expect=2)
    assert err["error"] == "validation_error"
    open_contract(cli)
    err = open_contract(cli, expect=1)
    assert "already exists" in err["message"]


def test_long_held_flag_and_close_rules(cli: Cli) -> None:
    open_contract(cli)
    move(cli, "issue", "10", "2023-01-01")
    view = cli.ok("pallet", "list", "--as-of", "2023-05-01")["contracts"][0]
    assert view["oldest_batch_age_days"] == 120
    assert view["long_held"] == 10
    assert "long-held-pallets" in view["flags"]
    # Closing strands the meter: refused without an override.
    err = cli.fails(2, "pallet", "close", "CHEP1", "--on", "2023-05-01")
    assert "still on site" in err["message"]
    closed = cli.ok(
        "pallet",
        "close",
        "CHEP1",
        "--on",
        "2023-05-01",
        "--override",
        "pool wrote the balance off",
    )["contract"]
    assert closed["status"] == "closed"
    err = move(cli, "issue", "1", "2023-05-02", expect=1)
    assert err["error"] == "illegal_transition"


def test_suspend_resume_and_report(cli: Cli) -> None:
    open_contract(cli)
    open_contract(cli, code="STD1", pallet_type="standard", supplier="OtherPool")
    move(cli, "issue", "40", "2023-01-01")
    cli.ok("pallet", "suspend", "CHEP1", "--reason", "rate dispute")
    err = move(cli, "return", "1", "2023-01-02", expect=1)
    assert err["error"] == "illegal_transition"
    cli.ok("pallet", "resume", "CHEP1")
    move(cli, "return", "40", "2023-01-02")
    kinds = cli.ok("pallet", "kinds")
    assert "euro" in kinds["pallet_types"]
    assert kinds["long_held_days"] == 90
    report = cli.ok("pallet", "report", "--as-of", "2023-01-02")
    assert report["contracts"] == 2
    assert report["active"] == 2
    assert report["balance"] == 0
    assert report["settlement_due"] == "$60.00"  # 40 issue fees
    listed = cli.ok("pallet", "list", "--supplier", "OtherPool")["contracts"]
    assert [c["code"] for c in listed] == ["STD1"]
