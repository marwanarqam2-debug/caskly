"""Excise bonded warehouses, movements, shortage duty and guarantee."""

from __future__ import annotations

from helpers import Cli


def seed(cli: Cli) -> None:
    cli.ok("init")
    cli.ok(
        "excise",
        "warehouse-add",
        "BOND-A",
        "--name",
        "Estate Bond",
        "--licence-no",
        "LIC-001",
        "--capacity-l",
        "10000",
        "--guarantee",
        "5000",
        "--opened",
        "2026-01-01",
    )
    cli.ok(
        "excise",
        "warehouse-add",
        "BOND-B",
        "--name",
        "Port Bond",
        "--licence-no",
        "LIC-002",
        "--capacity-l",
        "2000",
        "--guarantee",
        "1000",
        "--opened",
        "2026-01-01",
    )


def receipt(cli: Cli, code: str, volume: str = "4000") -> None:
    cli.ok(
        "excise",
        "movement-add",
        code,
        "--kind",
        "receipt",
        "--to",
        "BOND-A",
        "--wine",
        "Cabernet 2025",
        "--volume-l",
        volume,
        "--abv",
        "13.5",
        "--duty-rate-cents",
        "300",
    )
    cli.ok("excise", "receive", code, "--on", "2026-02-01")


def test_warehouse_add_list_show_and_duplicates(cli: Cli) -> None:
    seed(cli)
    shown = cli.ok("excise", "warehouse-show", "bond-a")["warehouse"]
    assert shown["status"] == "active"
    assert shown["balance_l"] == "0"
    assert shown["guarantee_cents"] == 500000
    assert cli.ok("excise", "warehouses")["count"] == 2
    assert cli.ok("excise", "warehouses", "--status", "active")["count"] == 2
    dup_code = cli.fails(
        1,
        "excise",
        "warehouse-add",
        "BOND-A",
        "--name",
        "Copy",
        "--licence-no",
        "LIC-999",
        "--capacity-l",
        "100",
        "--guarantee",
        "100",
    )
    assert dup_code["error"] == "conflict"
    dup_licence = cli.fails(
        2,
        "excise",
        "warehouse-add",
        "BOND-C",
        "--name",
        "Copy",
        "--licence-no",
        "lic-001",
        "--capacity-l",
        "100",
        "--guarantee",
        "100",
    )
    assert "already belongs" in dup_licence["message"]
    cli.fails(2, "excise", "warehouse-show", "NOPE")
    cli.fails(
        2,
        "excise",
        "warehouse-add",
        "BOND-D",
        "--name",
        "Neg",
        "--licence-no",
        "LIC-003",
        "--capacity-l",
        "100",
        "--guarantee",
        "-5",
    )


def test_receipt_credits_balance_and_capacity(cli: Cli) -> None:
    seed(cli)
    receipt(cli, "RCPT-1")
    shown = cli.ok("excise", "warehouse-show", "BOND-A")["warehouse"]
    assert shown["balance_l"] == "4000"
    assert shown["capacity_used_percent"] == 40.0
    movement = cli.ok("excise", "movement-show", "RCPT-1")["movement"]
    assert movement["status"] == "received"
    assert movement["duty_cents"] == 0
    # A second receipt that overflows bonded capacity is refused.
    cli.ok(
        "excise",
        "movement-add",
        "RCPT-2",
        "--kind",
        "receipt",
        "--to",
        "BOND-A",
        "--wine",
        "Merlot",
        "--volume-l",
        "7000",
        "--abv",
        "13",
        "--duty-rate-cents",
        "300",
    )
    over = cli.fails(1, "excise", "receive", "RCPT-2")
    assert over["error"] == "insufficient_quantity"
    # Receiving more than dispatched, and re-receiving, both fail.
    cli.ok(
        "excise",
        "movement-add",
        "RCPT-3",
        "--kind",
        "receipt",
        "--to",
        "BOND-A",
        "--wine",
        "Merlot",
        "--volume-l",
        "100",
        "--abv",
        "13",
        "--duty-rate-cents",
        "300",
    )
    cli.fails(2, "excise", "receive", "RCPT-3", "--received-l", "101")
    cli.fails(1, "excise", "receive", "RCPT-1")
    cli.fails(1, "excise", "dispatch", "RCPT-3")


def test_movement_shape_validation(cli: Cli) -> None:
    seed(cli)
    base = ["excise", "movement-add"]
    tail = [
        "--wine",
        "Syrah",
        "--volume-l",
        "100",
        "--abv",
        "14",
        "--duty-rate-cents",
        "300",
    ]
    cli.fails(
        2, *base, "M1", "--kind", "receipt", "--from", "BOND-A", "--to", "BOND-B", *tail
    )
    cli.fails(2, *base, "M2", "--kind", "transfer", "--to", "BOND-B", *tail)
    cli.fails(2, *base, "M3", "--kind", "receipt", *tail)
    cli.fails(
        2,
        *base,
        "M4",
        "--kind",
        "removal_domestic",
        "--from",
        "BOND-A",
        "--to",
        "BOND-B",
        *tail,
    )
    cli.fails(
        2,
        *base,
        "M5",
        "--kind",
        "transfer",
        "--from",
        "BOND-A",
        "--to",
        "bond-a",
        *tail,
    )
    cli.fails(2, *base, "M6", "--kind", "removal_export", "--from", "BOND-A", *tail)
    cli.fails(
        2, *base, "M7", "--kind", "removal_destruction", "--from", "BOND-A", *tail
    )
    ok = cli.ok(
        *base,
        "M8",
        "--kind",
        "removal_export",
        "--from",
        "BOND-A",
        "--reference",
        "EXP-2026-41",
        *tail,
    )
    assert ok["movement"]["reference"] == "EXP-2026-41"
    cli.fails(1, *base, "M8", "--kind", "receipt", "--to", "BOND-A", *tail)


def test_transfer_shortage_allowance_and_duty(cli: Cli) -> None:
    seed(cli)
    receipt(cli, "RCPT-1")
    cli.ok(
        "excise",
        "movement-add",
        "TRF-1",
        "--kind",
        "transfer",
        "--from",
        "BOND-A",
        "--to",
        "BOND-B",
        "--wine",
        "Cabernet 2025",
        "--volume-l",
        "1000",
        "--abv",
        "13.5",
        "--duty-rate-cents",
        "300",
    )
    dispatched = cli.ok("excise", "dispatch", "TRF-1", "--on", "2026-03-01")
    assert dispatched["movement"]["status"] == "dispatched"
    source = cli.ok("excise", "warehouse-show", "BOND-A")["warehouse"]
    assert source["balance_l"] == "3000"
    assert source["in_transit_l"] == "1000"
    # Potential duty on 1000 l at 13.5% and 300c/l alcohol = $405.00.
    assert source["exposure_cents"] == 40500
    # 20 l short: 5 l allowance, 15 l chargeable ->
    # 15 * 0.135 * 300c = 607.5c, half-up to 608c.
    received = cli.ok(
        "excise",
        "receive",
        "TRF-1",
        "--received-l",
        "980",
        "--on",
        "2026-03-03",
    )["movement"]
    assert received["shortage_l"] == "20"
    assert received["duty_cents"] == 608
    dest = cli.ok("excise", "warehouse-show", "BOND-B")["warehouse"]
    assert dest["balance_l"] == "980"
    # A shortage inside the allowance is duty-free.
    cli.ok(
        "excise",
        "movement-add",
        "TRF-2",
        "--kind",
        "transfer",
        "--from",
        "BOND-A",
        "--to",
        "BOND-B",
        "--wine",
        "Cabernet 2025",
        "--volume-l",
        "100",
        "--abv",
        "13.5",
        "--duty-rate-cents",
        "300",
    )
    cli.ok("excise", "dispatch", "TRF-2")
    small = cli.ok("excise", "receive", "TRF-2", "--received-l", "99.6")
    assert small["movement"]["duty_cents"] == 0


def test_domestic_removal_duty_and_payment(cli: Cli) -> None:
    seed(cli)
    receipt(cli, "RCPT-1")
    cli.ok(
        "excise",
        "movement-add",
        "REM-1",
        "--kind",
        "removal_domestic",
        "--from",
        "BOND-A",
        "--wine",
        "Cabernet 2025",
        "--volume-l",
        "500",
        "--abv",
        "13.5",
        "--duty-rate-cents",
        "300",
    )
    removed = cli.ok("excise", "dispatch", "REM-1")["movement"]
    # 500 * 0.135 * 300c = 20250c.
    assert removed["duty_cents"] == 20250
    assert removed["duty_outstanding_cents"] == 20250
    cli.fails(1, "excise", "receive", "REM-1")
    cli.fails(2, "excise", "duty-pay", "REM-1", "--amount", "300")
    cli.fails(2, "excise", "duty-pay", "REM-1", "--amount", "0")
    paid = cli.ok("excise", "duty-pay", "REM-1", "--amount", "100")
    assert paid["movement"]["duty_outstanding_cents"] == 10250
    paid = cli.ok("excise", "duty-pay", "REM-1", "--amount", "102.50")
    assert paid["movement"]["duty_outstanding_cents"] == 0
    cli.fails(1, "excise", "duty-pay", "REM-1", "--amount", "1")
    owing = cli.ok("excise", "movements", "--duty-outstanding")
    assert owing["count"] == 0


def test_export_and_destruction_are_duty_free(cli: Cli) -> None:
    seed(cli)
    receipt(cli, "RCPT-1")
    for code, kind, ref in (
        ("EXP-1", "removal_export", "EXP-DECL-9"),
        ("DES-1", "removal_destruction", "CERT-DEST-2"),
    ):
        cli.ok(
            "excise",
            "movement-add",
            code,
            "--kind",
            kind,
            "--from",
            "BOND-A",
            "--wine",
            "Cabernet 2025",
            "--volume-l",
            "200",
            "--abv",
            "13.5",
            "--duty-rate-cents",
            "300",
            "--reference",
            ref,
        )
        out = cli.ok("excise", "dispatch", code)["movement"]
        assert out["duty_cents"] == 0
    shown = cli.ok("excise", "warehouse-show", "BOND-A")["warehouse"]
    assert shown["balance_l"] == "3600"


def test_guarantee_caps_exposure(cli: Cli) -> None:
    cli.ok("init")
    cli.ok(
        "excise",
        "warehouse-add",
        "SMALL",
        "--name",
        "Small Bond",
        "--licence-no",
        "LIC-S",
        "--capacity-l",
        "10000",
        "--guarantee",
        "100",
        "--opened",
        "2026-01-01",
    )
    cli.ok(
        "excise",
        "movement-add",
        "R1",
        "--kind",
        "receipt",
        "--to",
        "SMALL",
        "--wine",
        "Port",
        "--volume-l",
        "2000",
        "--abv",
        "20",
        "--duty-rate-cents",
        "300",
    )
    cli.ok("excise", "receive", "R1")
    cli.ok(
        "excise",
        "movement-add",
        "REM-1",
        "--kind",
        "removal_domestic",
        "--from",
        "SMALL",
        "--wine",
        "Port",
        "--volume-l",
        "200",
        "--abv",
        "20",
        "--duty-rate-cents",
        "300",
    )
    # Duty would be 200 * 0.20 * 300c = $120, past the $100 guarantee.
    blocked = cli.fails(1, "excise", "dispatch", "REM-1")
    assert "guarantee" in blocked["message"]
    cli.ok(
        "excise",
        "movement-add",
        "REM-2",
        "--kind",
        "removal_domestic",
        "--from",
        "SMALL",
        "--wine",
        "Port",
        "--volume-l",
        "100",
        "--abv",
        "20",
        "--duty-rate-cents",
        "300",
    )
    cli.ok("excise", "dispatch", "REM-2")  # $60 duty, inside guarantee
    # Now only $40 headroom: the $120 removal is still refused,
    # and so is a second $60 one until duty is paid.
    cli.fails(1, "excise", "dispatch", "REM-1")
    cli.ok(
        "excise",
        "movement-add",
        "REM-3",
        "--kind",
        "removal_domestic",
        "--from",
        "SMALL",
        "--wine",
        "Port",
        "--volume-l",
        "100",
        "--abv",
        "20",
        "--duty-rate-cents",
        "300",
    )
    cli.fails(1, "excise", "dispatch", "REM-3")
    cli.ok("excise", "duty-pay", "REM-2", "--amount", "60")
    cli.ok("excise", "dispatch", "REM-3")


def test_dispatch_beyond_balance_and_capacity(cli: Cli) -> None:
    seed(cli)
    receipt(cli, "RCPT-1", volume="500")
    cli.ok(
        "excise",
        "movement-add",
        "REM-1",
        "--kind",
        "removal_domestic",
        "--from",
        "BOND-A",
        "--wine",
        "Cabernet",
        "--volume-l",
        "600",
        "--abv",
        "13.5",
        "--duty-rate-cents",
        "300",
    )
    short = cli.fails(1, "excise", "dispatch", "REM-1")
    assert short["error"] == "insufficient_quantity"
    # Transfer larger than destination capacity (2000 l) is refused
    # even though the source balance would cover a smaller one.
    receipt(cli, "RCPT-2", volume="3000")
    cli.ok(
        "excise",
        "movement-add",
        "TRF-1",
        "--kind",
        "transfer",
        "--from",
        "BOND-A",
        "--to",
        "BOND-B",
        "--wine",
        "Cabernet",
        "--volume-l",
        "2500",
        "--abv",
        "13.5",
        "--duty-rate-cents",
        "300",
    )
    cli.fails(1, "excise", "dispatch", "TRF-1")


def test_suspended_and_closed_warehouse_rules(cli: Cli) -> None:
    seed(cli)
    receipt(cli, "RCPT-1", volume="100")
    cli.ok("excise", "warehouse-suspend", "BOND-A")
    cli.fails(1, "excise", "warehouse-suspend", "BOND-A")
    cli.ok(
        "excise",
        "movement-add",
        "REM-1",
        "--kind",
        "removal_domestic",
        "--from",
        "BOND-A",
        "--wine",
        "Cabernet",
        "--volume-l",
        "50",
        "--abv",
        "13.5",
        "--duty-rate-cents",
        "300",
    )
    cli.fails(1, "excise", "dispatch", "REM-1")
    # Closing with stock in bond is refused.
    cli.fails(1, "excise", "warehouse-close", "BOND-A")
    cli.ok("excise", "warehouse-reinstate", "BOND-A")
    cli.fails(1, "excise", "warehouse-reinstate", "BOND-A")
    cli.ok("excise", "dispatch", "REM-1")
    # Still 50 l left and duty outstanding: close refused either way.
    cli.fails(1, "excise", "warehouse-close", "BOND-A")
    cli.ok(
        "excise",
        "movement-add",
        "REM-2",
        "--kind",
        "removal_export",
        "--from",
        "BOND-A",
        "--wine",
        "Cabernet",
        "--volume-l",
        "50",
        "--abv",
        "13.5",
        "--duty-rate-cents",
        "300",
        "--reference",
        "EXP-1",
    )
    cli.ok("excise", "dispatch", "REM-2")
    cli.fails(1, "excise", "warehouse-close", "BOND-A")  # duty owed
    owing = cli.ok("excise", "movements", "--duty-outstanding")["movements"]
    assert len(owing) == 1
    amount = owing[0]["duty_outstanding_cents"] / 100
    cli.ok("excise", "duty-pay", "REM-1", "--amount", f"{amount:.2f}")
    closed = cli.ok("excise", "warehouse-close", "BOND-A")["warehouse"]
    assert closed["status"] == "closed"
    cli.fails(1, "excise", "warehouse-close", "BOND-A")


def test_cancel_and_list_filters(cli: Cli) -> None:
    seed(cli)
    receipt(cli, "RCPT-1", volume="100")
    cli.ok(
        "excise",
        "movement-add",
        "TRF-1",
        "--kind",
        "transfer",
        "--from",
        "BOND-A",
        "--to",
        "BOND-B",
        "--wine",
        "Cabernet",
        "--volume-l",
        "50",
        "--abv",
        "13.5",
        "--duty-rate-cents",
        "300",
    )
    cancelled = cli.ok("excise", "cancel", "TRF-1")["movement"]
    assert cancelled["status"] == "cancelled"
    cli.fails(1, "excise", "cancel", "TRF-1")
    cli.fails(1, "excise", "dispatch", "TRF-1")
    assert cli.ok("excise", "movements")["count"] == 2
    assert cli.ok("excise", "movements", "--kind", "receipt")["count"] == 1
    assert cli.ok("excise", "movements", "--status", "cancelled")["count"] == 1
    assert cli.ok("excise", "movements", "--warehouse", "BOND-B")["count"] == 1
    cli.fails(2, "excise", "movements", "--kind", "bogus")
    cli.fails(2, "excise", "movement-show", "NOPE")


def test_report_totals(cli: Cli) -> None:
    seed(cli)
    receipt(cli, "RCPT-1")
    cli.ok(
        "excise",
        "movement-add",
        "TRF-1",
        "--kind",
        "transfer",
        "--from",
        "BOND-A",
        "--to",
        "BOND-B",
        "--wine",
        "Cabernet",
        "--volume-l",
        "1000",
        "--abv",
        "13.5",
        "--duty-rate-cents",
        "300",
    )
    cli.ok("excise", "dispatch", "TRF-1")
    cli.ok("excise", "receive", "TRF-1", "--received-l", "980")
    cli.ok(
        "excise",
        "movement-add",
        "REM-1",
        "--kind",
        "removal_domestic",
        "--from",
        "BOND-A",
        "--wine",
        "Cabernet",
        "--volume-l",
        "500",
        "--abv",
        "13.5",
        "--duty-rate-cents",
        "300",
    )
    cli.ok("excise", "dispatch", "REM-1")
    report = cli.ok("excise", "report")
    assert report["total_balance_l"] == "3480"
    assert report["shortage_l"] == "20"
    assert report["duty_cents"] == 608 + 20250
    assert report["duty_outstanding_cents"] == 608 + 20250
    assert report["by_kind"]["transfer"]["movements"] == 1
    assert report["by_kind"]["receipt"]["volume_l"] == "4000"
    cli.ok("excise", "duty-pay", "REM-1", "--amount", "202.50")
    report = cli.ok("excise", "report")
    assert report["duty_outstanding_cents"] == 608


def test_excise_requires_actor(cli: Cli) -> None:
    seed(cli)
    code, _out, _err = cli.run(
        "--json", "excise", "warehouse-suspend", "BOND-A", actor=None
    )
    assert code == 2
