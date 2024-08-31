"""Recalls: traceability, quarantine, notification, recovery, closure."""

from __future__ import annotations

from helpers import Cli


def seed(cli: Cli) -> None:
    """100 cases bottled; 20 shipped to REST1, 10 delivered to SHOP1,
    5 reserved by a confirmed order, 65 free on hand."""
    cli.ok("init")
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
        "900",
    )
    cli.ok(
        "bottling",
        "add",
        "BOT1",
        "--lot",
        "EST26",
        "--planned-bottles",
        "1200",
        "--label-lot",
        "LBL-9",
    )
    cli.ok("bottling", "start", "BOT1")
    cli.ok("bottling", "qc", "BOT1", "--fill-ml", "748", "--do-mg-l", "0.60")
    cli.ok("bottling", "complete", "BOT1", "--actual-bottles", "1200")
    for code, name in (
        ("REST1", "Bistro One"),
        ("SHOP1", "Wine Shop"),
        ("BAR1", "Bar None"),
    ):
        cli.ok("customer", "add", code, "--name", name, "--kind", "trade")

    def order(code: str, customer: str, cases: str) -> None:
        cli.ok("order", "add", code, "--customer", customer)
        cli.ok(
            "order",
            "line",
            code,
            "--stock",
            "BOT1",
            "--cases",
            cases,
            "--price-per-case",
            "180",
        )
        cli.ok("order", "confirm", code)

    order("ORD1", "REST1", "20")
    cli.ok("order", "ship", "ORD1", "--on", "2023-12-21")
    order("ORD2", "SHOP1", "10")
    cli.ok("order", "ship", "ORD2", "--on", "2023-12-22")
    cli.ok("order", "deliver", "ORD2", "--on", "2023-12-23")
    order("ORD3", "BAR1", "5")  # confirmed only: reserved, not shipped


def open_recall(cli: Cli, code: str = "REC1", severity: str = "class_ii") -> dict:
    return cli.ok(
        "recall",
        "open",
        code,
        "--stock",
        "BOT1",
        "--reason",
        "glass_fragments",
        "--severity",
        severity,
        "--description",
        "Glass fragments found in two bottles",
        "--regulator-ref",
        "FSA-2023-114",
        "--on",
        "2023-12-28",
    )["recall"]


def test_open_traces_shipped_customers_only(cli: Cli) -> None:
    seed(cli)
    recall = open_recall(cli)
    assert recall["status"] == "open"
    assert recall["cases_shipped"] == 30
    assert recall["cases_on_hand"] == 70
    assert recall["cases_reserved"] == 5
    assert recall["customers_affected"] == 2
    affected = {a["customer"]: a for a in recall["affected"]}
    assert affected["REST1"]["cases_shipped"] == 20
    assert affected["SHOP1"]["cases_shipped"] == 10
    assert "BAR1" not in affected  # reserved is not shipped
    # One live recall per stock lot.
    err = cli.fails(
        1,
        "recall",
        "open",
        "REC2",
        "--stock",
        "BOT1",
        "--reason",
        "other",
        "--description",
        "again",
        "--on",
        "2023-12-29",
    )
    assert "already has live recall" in err["message"]
    cli.fails(
        2,
        "recall",
        "open",
        "REC3",
        "--stock",
        "GHOST",
        "--reason",
        "other",
        "--description",
        "x",
    )
    cli.fails(2, "recall", "show", "NOPE")


def test_contain_quarantines_unreserved_stock(cli: Cli) -> None:
    seed(cli)
    open_recall(cli)
    err = cli.fails(1, "recall", "contain", "REC1", "--cases", "66")
    assert "65 unreserved" in err["message"]
    contained = cli.ok("recall", "contain", "REC1", "--cases", "65")["recall"]
    assert contained["status"] == "contained"
    assert contained["cases_quarantined"] == 65
    assert contained["cases_on_hand"] == 5
    stock = cli.ok("stock", "show", "BOT1")["stock"]
    assert stock["cases_on_hand"] == 5
    assert stock["cases_available"] == 0
    # Nothing unreserved remains to quarantine.
    cli.fails(1, "recall", "contain", "REC1", "--cases", "1")


def test_notify_acknowledge_recover_writeoff(cli: Cli) -> None:
    seed(cli)
    open_recall(cli)
    # Recovery before notification is refused; so is notifying a
    # customer who was never shipped the lot.
    err = cli.fails(
        1,
        "recall",
        "recover",
        "REC1",
        "--customer",
        "REST1",
        "--cases",
        "5",
        "--on",
        "2023-12-29",
    )
    assert "not been notified" in err["message"]
    cli.fails(
        2,
        "recall",
        "notify",
        "REC1",
        "--customer",
        "BAR1",
        "--on",
        "2023-12-29",
    )
    cli.fails(2, "recall", "notify", "REC1", "--on", "2023-12-29")
    cli.fails(
        2,
        "recall",
        "notify",
        "REC1",
        "--customer",
        "REST1",
        "--on",
        "2023-12-27",
    )
    sent = cli.ok(
        "recall",
        "notify",
        "REC1",
        "--customer",
        "REST1",
        "--method",
        "phone",
        "--on",
        "2023-12-29",
    )
    assert sent["notified_now"] == ["REST1"]
    cli.fails(
        1,
        "recall",
        "notify",
        "REC1",
        "--customer",
        "REST1",
        "--on",
        "2023-12-30",
    )
    # Acknowledge needs a notice first and happens once.
    cli.fails(
        1,
        "recall",
        "acknowledge",
        "REC1",
        "--customer",
        "SHOP1",
        "--on",
        "2023-12-30",
    )
    cli.fails(
        2,
        "recall",
        "acknowledge",
        "REC1",
        "--customer",
        "REST1",
        "--on",
        "2023-12-28",
    )
    acked = cli.ok(
        "recall",
        "acknowledge",
        "REC1",
        "--customer",
        "REST1",
        "--on",
        "2023-12-30",
    )["recall"]
    party = {a["customer"]: a for a in acked["affected"]}["REST1"]
    assert party["acknowledged_on"] == "2023-12-30"
    cli.fails(
        1,
        "recall",
        "acknowledge",
        "REC1",
        "--customer",
        "REST1",
        "--on",
        "2023-12-31",
    )
    # Recoveries are capped at what the customer was shipped.
    cli.fails(
        1,
        "recall",
        "recover",
        "REC1",
        "--customer",
        "REST1",
        "--cases",
        "21",
        "--on",
        "2024-01-03",
    )
    got = cli.ok(
        "recall",
        "recover",
        "REC1",
        "--customer",
        "REST1",
        "--cases",
        "17",
        "--condition",
        "sealed",
        "--on",
        "2024-01-03",
    )["recall"]
    assert got["cases_recovered"] == 17
    assert got["cases_outstanding"] == 13
    # The remaining three REST1 cases were sold on: write them off.
    cli.fails(
        1,
        "recall",
        "writeoff",
        "REC1",
        "--customer",
        "REST1",
        "--cases",
        "4",
        "--reason",
        "sold",
    )
    written = cli.ok(
        "recall",
        "writeoff",
        "REC1",
        "--customer",
        "REST1",
        "--cases",
        "3",
        "--reason",
        "Sold to walk-in customers",
    )["recall"]
    assert written["cases_written_off"] == 3
    assert written["cases_outstanding"] == 10
    # Notify-all skips the already-notified customer.
    sent = cli.ok("recall", "notify", "REC1", "--all", "--on", "2024-01-04")
    assert sent["notified_now"] == ["SHOP1"]
    assert sent["recall"]["customers_notified"] == 2


def test_close_requires_full_accounting(cli: Cli) -> None:
    seed(cli)
    open_recall(cli)
    cli.ok("recall", "contain", "REC1", "--cases", "65")
    err = cli.fails(1, "recall", "close", "REC1", "--on", "2024-01-05")
    assert "not yet notified" in err["message"]
    cli.ok("recall", "notify", "REC1", "--all", "--on", "2023-12-29")
    err = cli.fails(1, "recall", "close", "REC1", "--on", "2024-01-05")
    assert "30 shipped case(s)" in err["message"]
    cli.ok(
        "recall",
        "recover",
        "REC1",
        "--customer",
        "REST1",
        "--cases",
        "20",
        "--on",
        "2024-01-03",
    )
    cli.ok(
        "recall",
        "recover",
        "REC1",
        "--customer",
        "SHOP1",
        "--cases",
        "10",
        "--on",
        "2024-01-04",
    )
    err = cli.fails(1, "recall", "close", "REC1", "--on", "2024-01-05")
    assert "quarantined" in err["message"]
    disposed = cli.ok("recall", "dispose", "REC1", "--disposition", "destroyed")[
        "recall"
    ]
    assert disposed["quarantine_disposition"] == "destroyed"
    assert disposed["cases_on_hand"] == 5  # destroyed, not returned
    cli.fails(1, "recall", "dispose", "REC1", "--disposition", "released")
    cli.fails(1, "recall", "contain", "REC1", "--cases", "1")
    cli.ok(
        "recall",
        "cost",
        "REC1",
        "--kind",
        "freight",
        "--amount",
        "850",
        "--ref",
        "INV-F1",
        "--on",
        "2024-01-04",
    )
    cli.ok(
        "recall",
        "cost",
        "REC1",
        "--kind",
        "destruction",
        "--amount",
        "1200.50",
        "--on",
        "2024-01-05",
    )
    cli.fails(2, "recall", "cost", "REC1", "--kind", "freight", "--amount", "0")
    closed = cli.ok("recall", "close", "REC1", "--on", "2024-01-06")["recall"]
    assert closed["status"] == "closed"
    assert closed["closed_on"] == "2024-01-06"
    assert closed["recovery_percent"] == 100.0
    assert closed["costs_cents"] == 205050
    assert len(closed["cost_ledger"]) == 2
    # A closed recall is frozen.
    cli.fails(1, "recall", "cost", "REC1", "--kind", "other", "--amount", "1")
    cli.fails(1, "recall", "close", "REC1")
    # The lot may be recalled again once the first incident closed.
    again = open_recall(cli, code="REC9")
    assert again["status"] == "open"


def test_class_i_quarantine_must_be_destroyed(cli: Cli) -> None:
    seed(cli)
    open_recall(cli, severity="class_i")
    cli.ok("recall", "contain", "REC1", "--cases", "10")
    err = cli.fails(1, "recall", "dispose", "REC1", "--disposition", "released")
    assert "class I" in err["message"]
    cli.ok("recall", "dispose", "REC1", "--disposition", "destroyed")


def test_cancel_false_alarm_restores_stock(cli: Cli) -> None:
    seed(cli)
    open_recall(cli)
    cli.ok("recall", "contain", "REC1", "--cases", "65")
    assert cli.ok("stock", "show", "BOT1")["stock"]["cases_on_hand"] == 5
    cancelled = cli.ok(
        "recall",
        "cancel",
        "REC1",
        "--reason",
        "Lab retest cleared the lot",
    )["recall"]
    assert cancelled["status"] == "cancelled"
    assert cancelled["quarantine_disposition"] == "released"
    assert cli.ok("stock", "show", "BOT1")["stock"]["cases_on_hand"] == 70
    cli.fails(1, "recall", "cancel", "REC1", "--reason", "again")


def test_cancel_refused_after_recovery(cli: Cli) -> None:
    seed(cli)
    open_recall(cli)
    cli.ok("recall", "notify", "REC1", "--all", "--on", "2023-12-29")
    cli.ok(
        "recall",
        "recover",
        "REC1",
        "--customer",
        "REST1",
        "--cases",
        "2",
        "--on",
        "2024-01-02",
    )
    err = cli.fails(1, "recall", "cancel", "REC1", "--reason", "oops")
    assert "close it properly" in err["message"]


def test_release_disposition_returns_stock(cli: Cli) -> None:
    seed(cli)
    open_recall(cli, severity="class_iii")
    cli.ok("recall", "contain", "REC1", "--cases", "65")
    released = cli.ok("recall", "dispose", "REC1", "--disposition", "released")[
        "recall"
    ]
    assert released["cases_on_hand"] == 70
    # Disposal with nothing quarantined is refused on a fresh recall.
    cli.ok("recall", "cancel", "REC1", "--reason", "labelling verified")
    open_recall(cli, code="REC2")
    cli.fails(1, "recall", "dispose", "REC2", "--disposition", "destroyed")


def test_list_and_report(cli: Cli) -> None:
    seed(cli)
    open_recall(cli)
    cli.ok("recall", "notify", "REC1", "--all", "--on", "2023-12-29")
    cli.ok(
        "recall",
        "recover",
        "REC1",
        "--customer",
        "REST1",
        "--cases",
        "15",
        "--on",
        "2024-01-03",
    )
    cli.ok(
        "recall",
        "cost",
        "REC1",
        "--kind",
        "testing",
        "--amount",
        "300",
        "--on",
        "2023-12-30",
    )
    listed = cli.ok("recall", "list", "--status", "open")
    assert [r["code"] for r in listed["recalls"]] == ["REC1"]
    assert listed["recalls"][0]["recovery_percent"] == 50.0
    assert cli.ok("recall", "list", "--severity", "class_i")["count"] == 0
    report = cli.ok("recall", "report")
    assert report["recalls"] == 1
    assert report["by_status"] == {"open": 1}
    assert report["cases_shipped"] == 30
    assert report["cases_recovered"] == 15
    assert report["cases_outstanding"] == 15
    assert report["recovery_percent"] == 50.0
    assert report["total_costs_cents"] == 30000
    assert report["by_severity"]["class_ii"]["recalls"] == 1
    assert report["live"][0]["customers_notified"] == 2
