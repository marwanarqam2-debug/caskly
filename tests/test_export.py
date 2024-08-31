"""Export consignments: document gating and case reservation."""

from __future__ import annotations

from helpers import Cli

STANDARD = (
    "commercial_invoice",
    "packing_list",
    "certificate_of_origin",
    "bill_of_lading",
)


def stocked(cli: Cli, cases: int = 100) -> None:
    """Ready lot bottled into ``cases`` cases of stock BOT1.

    Copied from tests/test_sales.py: the finished stock code is the
    bottling run code, so the stock line is BOT1.
    """
    bottles = cases * 12
    volume_l = bottles * 750 // 1000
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
        str(volume_l),
    )
    cli.ok(
        "bottling",
        "add",
        "BOT1",
        "--lot",
        "EST26",
        "--planned-bottles",
        str(bottles),
        "--label-lot",
        "LBL-9",
    )
    cli.ok("bottling", "start", "BOT1")
    cli.ok("bottling", "qc", "BOT1", "--fill-ml", "748", "--do-mg-l", "0.60")
    cli.ok("bottling", "complete", "BOT1", "--actual-bottles", str(bottles))


def second_stock(cli: Cli, cases: int = 50) -> None:
    """A second ready lot bottled into stock BOT2."""
    bottles = cases * 12
    volume_l = bottles * 750 // 1000
    cli.ok(
        "lot",
        "add",
        "EST27",
        "--name",
        "Estate White",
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
        "BOT2",
        "--lot",
        "EST27",
        "--planned-bottles",
        str(bottles),
        "--label-lot",
        "LBL-10",
    )
    cli.ok("bottling", "start", "BOT2")
    cli.ok("bottling", "qc", "BOT2", "--fill-ml", "749", "--do-mg-l", "0.55")
    cli.ok("bottling", "complete", "BOT2", "--actual-bottles", str(bottles))


def trade_customer(cli: Cli, code: str = "REST1") -> None:
    cli.ok(
        "customer",
        "add",
        code,
        "--name",
        "Importer One",
        "--kind",
        "trade",
        "--email",
        "orders@importer.example",
    )


def consignment(
    cli: Cli,
    code: str = "EXP1",
    market: str = "Japan",
    incoterm: str = "cif",
    freight: str | None = "1200",
) -> dict:
    argv = [
        "consignment",
        "add",
        code,
        "--customer",
        "REST1",
        "--market",
        market,
        "--incoterm",
        incoterm,
    ]
    if freight is not None:
        argv += ["--freight", freight]
    return cli.ok(*argv)["consignment"]


def line(
    cli: Cli,
    code: str = "EXP1",
    stock: str = "BOT1",
    cases: str = "40",
    price: str = "210",
) -> dict:
    return cli.ok(
        "consignment",
        "line",
        code,
        "--stock",
        stock,
        "--cases",
        cases,
        "--price-per-case",
        price,
    )["consignment"]


def issue(cli: Cli, code: str, kind: str) -> dict:
    return cli.ok(
        "consignment",
        "document",
        code,
        "--kind",
        kind,
        "--reference",
        f"REF-{kind}",
        "--on",
        "2023-12-20",
    )["consignment"]


def issue_standard(cli: Cli, code: str = "EXP1") -> None:
    for kind in STANDARD:
        issue(cli, code, kind)


def test_checklist_totals_and_reservation(cli: Cli) -> None:
    stocked(cli)
    trade_customer(cli)
    created = consignment(cli)
    assert created["status"] == "draft"
    assert created["customer_code"] == "REST1"
    assert created["incoterm"] == "cif"
    # The standard required checklist is created with the consignment.
    docs = {doc["kind"]: doc for doc in created["documents"]}
    assert set(docs) == set(STANDARD)
    assert all(doc["required"] for doc in docs.values())
    assert all(doc["status"] == "pending" for doc in docs.values())
    assert sorted(created["missing_documents"]) == sorted(STANDARD)
    assert created["documents_required"] == 4
    assert created["documents_issued"] == 0
    assert created["total_cases"] == 0
    assert created["landed_per_case"] is None
    assert any("no cases" in warning for warning in created["warnings"])

    packed = line(cli)  # 40 cases at $210, freight $1200
    assert packed["status"] == "packing"  # first line moves draft -> packing
    assert packed["total_cases"] == 40
    assert packed["total_bottles"] == 480
    assert packed["goods_value_cents"] == 840_000
    assert packed["goods_value"] == "$8,400.00"
    assert packed["freight_cents"] == 120_000
    assert packed["total_value_cents"] == 960_000
    assert packed["landed_per_case_cents"] == 24_000  # (8400+1200)/40
    assert packed["landed_per_case"] == "$240.00"
    shown_line = packed["lines"][0]
    assert shown_line["stock_code"] == "BOT1"
    assert shown_line["lot_code"] == "EST26"
    assert shown_line["value_cents"] == 840_000

    stock = cli.ok("stock", "show", "BOT1")["stock"]
    assert stock["cases_on_hand"] == 100
    assert stock["cases_reserved"] == 40
    assert stock["cases_available"] == 60

    # The same stock twice is a conflict: remove the line first.
    err = cli.fails(
        1,
        "consignment",
        "line",
        "EXP1",
        "--stock",
        "BOT1",
        "--cases",
        "1",
        "--price-per-case",
        "210",
    )
    assert err["error"] == "conflict"
    assert "unline" in err["message"]


def test_reserve_beyond_available_refused(cli: Cli) -> None:
    stocked(cli, cases=30)
    trade_customer(cli)
    consignment(cli)
    line(cli, cases="25")
    consignment(cli, code="EXP2", market="Germany", freight=None)
    # Only 5 cases remain available (30 on hand - 25 reserved).
    err = cli.fails(
        1,
        "consignment",
        "line",
        "EXP2",
        "--stock",
        "BOT1",
        "--cases",
        "10",
        "--price-per-case",
        "180",
    )
    assert err["error"] == "insufficient_quantity"
    assert "only 5 are available" in err["message"]
    packed = line(cli, code="EXP2", cases="5", price="180")
    assert packed["total_cases"] == 5
    stock = cli.ok("stock", "show", "BOT1")["stock"]
    assert stock["cases_reserved"] == 30
    assert stock["cases_available"] == 0


def test_unline_releases_reservation(cli: Cli) -> None:
    stocked(cli, cases=30)
    trade_customer(cli)
    consignment(cli)
    line(cli, cases="30")
    consignment(cli, code="EXP2", market="Germany", freight=None)
    cli.fails(
        1,
        "consignment",
        "line",
        "EXP2",
        "--stock",
        "BOT1",
        "--cases",
        "1",
        "--price-per-case",
        "180",
    )
    released = cli.ok("consignment", "unline", "EXP1", "--stock", "BOT1")["consignment"]
    assert released["status"] == "draft"  # last line gone: back to draft
    assert released["total_cases"] == 0
    stock = cli.ok("stock", "show", "BOT1")["stock"]
    assert stock["cases_reserved"] == 0
    assert stock["cases_available"] == 30
    # Another consignment can now take the cases.
    packed = line(cli, code="EXP2", cases="30", price="180")
    assert packed["status"] == "packing"
    # Removing a line that is not there is an unknown reference.
    err = cli.fails(2, "consignment", "unline", "EXP1", "--stock", "BOT1")
    assert err["error"] == "not_found"


def test_ready_gated_by_documents_then_dispatch_and_arrive(cli: Cli) -> None:
    stocked(cli)
    trade_customer(cli)
    consignment(cli)
    # A draft (no lines) cannot be readied or dispatched.
    err = cli.fails(1, "consignment", "ready", "EXP1")
    assert err["error"] == "illegal_transition"
    line(cli)
    err = cli.fails(1, "consignment", "dispatch", "EXP1")
    assert err["error"] == "illegal_transition"
    err = cli.fails(1, "consignment", "arrive", "EXP1")
    assert err["error"] == "illegal_transition"
    # Ready is blocked while required documents are pending, by name.
    err = cli.fails(1, "consignment", "ready", "EXP1")
    assert err["error"] == "conflict"
    for kind in STANDARD:
        assert kind in err["message"]
    for kind in STANDARD[:3]:
        issue(cli, "EXP1", kind)
    err = cli.fails(1, "consignment", "ready", "EXP1")
    assert "bill_of_lading" in err["message"]
    assert "commercial_invoice" not in err["message"]
    issued = issue(cli, "EXP1", "bill_of_lading")
    assert issued["missing_documents"] == []
    assert issued["documents_issued"] == 4
    docs = {doc["kind"]: doc for doc in issued["documents"]}
    assert docs["bill_of_lading"]["reference"] == "REF-bill_of_lading"
    assert docs["bill_of_lading"]["issued_on"] == "2023-12-20"
    # Issuing the same document twice is a conflict.
    err = cli.fails(1, "consignment", "document", "EXP1", "--kind", "bill_of_lading")
    assert err["error"] == "conflict"
    assert "already" in err["message"]

    ready = cli.ok("consignment", "ready", "EXP1")["consignment"]
    assert ready["status"] == "ready"
    # Lines freeze once ready.
    err = cli.fails(
        1,
        "consignment",
        "line",
        "EXP1",
        "--stock",
        "BOT1",
        "--cases",
        "1",
        "--price-per-case",
        "210",
    )
    assert err["error"] == "illegal_transition"
    err = cli.fails(1, "consignment", "unline", "EXP1", "--stock", "BOT1")
    assert err["error"] == "illegal_transition"

    dispatched = cli.ok("consignment", "dispatch", "EXP1", "--on", "2023-12-21")[
        "consignment"
    ]
    assert dispatched["status"] == "dispatched"
    assert dispatched["dispatched_on"] == "2023-12-21"
    stock = cli.ok("stock", "show", "BOT1")["stock"]
    assert stock["cases_on_hand"] == 60  # 100 - 40 shipped
    assert stock["cases_reserved"] == 0
    # Paperwork and cancellation close at dispatch.
    err = cli.fails(
        1, "consignment", "document", "EXP1", "--kind", "commercial_invoice"
    )
    assert err["error"] == "illegal_transition"
    err = cli.fails(1, "consignment", "cancel", "EXP1", "--reason", "too late")
    assert err["error"] == "illegal_transition"
    # Arrival cannot precede dispatch.
    err = cli.fails(2, "consignment", "arrive", "EXP1", "--on", "2023-12-20")
    assert err["error"] == "validation_error"
    arrived = cli.ok("consignment", "arrive", "EXP1", "--on", "2024-01-15")[
        "consignment"
    ]
    assert arrived["status"] == "arrived"
    assert arrived["arrived_on"] == "2024-01-15"
    err = cli.fails(1, "consignment", "arrive", "EXP1")
    assert err["error"] == "illegal_transition"


def test_extra_required_document_blocks_ready_and_dispatch(cli: Cli) -> None:
    stocked(cli)
    trade_customer(cli)
    consignment(cli, market="China")
    line(cli, cases="10")
    # A kind not on the checklist cannot be issued until required.
    err = cli.fails(
        2, "consignment", "document", "EXP1", "--kind", "health_certificate"
    )
    assert err["error"] == "not_found"
    assert "require-doc" in err["message"]
    added = cli.ok(
        "consignment", "require-doc", "EXP1", "--kind", "health_certificate"
    )["consignment"]
    assert "health_certificate" in added["missing_documents"]
    assert added["documents_required"] == 5
    err = cli.fails(
        1, "consignment", "require-doc", "EXP1", "--kind", "health_certificate"
    )
    assert err["error"] == "conflict"
    issue_standard(cli)
    err = cli.fails(1, "consignment", "ready", "EXP1")
    assert "health_certificate" in err["message"]
    issue(cli, "EXP1", "health_certificate")
    cli.ok("consignment", "ready", "EXP1")
    # A document demanded after ready still stops dispatch.
    cli.ok("consignment", "require-doc", "EXP1", "--kind", "phytosanitary")
    err = cli.fails(1, "consignment", "dispatch", "EXP1")
    assert err["error"] == "conflict"
    assert "phytosanitary" in err["message"]
    issue(cli, "EXP1", "phytosanitary")
    dispatched = cli.ok("consignment", "dispatch", "EXP1")["consignment"]
    assert dispatched["status"] == "dispatched"
    err = cli.fails(1, "consignment", "require-doc", "EXP1", "--kind", "lab_analysis")
    assert err["error"] == "illegal_transition"


def test_cancel_releases_every_reservation(cli: Cli) -> None:
    stocked(cli, cases=50)
    trade_customer(cli)
    consignment(cli)
    line(cli, cases="20")
    cancelled = cli.ok("consignment", "cancel", "EXP1", "--reason", "buyer withdrew")[
        "consignment"
    ]
    assert cancelled["status"] == "cancelled"
    assert cancelled["cancel_reason"] == "buyer withdrew"
    stock = cli.ok("stock", "show", "BOT1")["stock"]
    assert stock["cases_on_hand"] == 50
    assert stock["cases_reserved"] == 0
    assert stock["cases_available"] == 50
    err = cli.fails(1, "consignment", "cancel", "EXP1", "--reason", "again")
    assert err["error"] == "illegal_transition"
    err = cli.fails(
        1,
        "consignment",
        "line",
        "EXP1",
        "--stock",
        "BOT1",
        "--cases",
        "1",
        "--price-per-case",
        "210",
    )
    assert err["error"] == "illegal_transition"
    # The released cases can be promised to a fresh consignment.
    consignment(cli, code="EXP2", freight=None)
    packed = line(cli, code="EXP2", cases="50")
    assert packed["total_cases"] == 50


def test_multiple_lines_and_freight_warning(cli: Cli) -> None:
    stocked(cli)
    second_stock(cli)
    trade_customer(cli)
    consignment(cli, freight="100")
    line(cli, cases="10", price="200")
    packed = line(cli, stock="BOT2", cases="10", price="150")
    assert packed["total_cases"] == 20
    assert packed["total_bottles"] == 240
    assert packed["goods_value_cents"] == 350_000
    assert packed["total_value_cents"] == 360_000
    assert packed["landed_per_case_cents"] == 18_000
    assert [entry["stock_code"] for entry in packed["lines"]] == [
        "BOT1",
        "BOT2",
    ]
    # CIF with no freight recorded warns; FOB does not.
    warned = consignment(cli, code="EXP2", freight=None)
    assert any("freight" in warning for warning in warned["warnings"])
    fob = consignment(cli, code="EXP3", incoterm="fob", freight=None)
    assert not any("freight" in warning for warning in fob["warnings"])
    report = cli.ok("consignment", "report")
    assert report["freight_warnings"] == ["EXP2"]


def test_report_by_market_and_status(cli: Cli) -> None:
    stocked(cli)
    trade_customer(cli)
    # Japan: 40 cases dispatched. Japan again: 5 packing.
    # Germany: 10 packing. France: 5 cancelled (value excluded).
    consignment(cli)
    line(cli)
    issue_standard(cli)
    cli.ok("consignment", "ready", "EXP1")
    cli.ok("consignment", "dispatch", "EXP1", "--on", "2023-12-21")
    consignment(cli, code="EXP2", market="Germany", freight=None)
    line(cli, code="EXP2", cases="10", price="180")
    consignment(cli, code="EXP3", market="Japan", freight=None)
    line(cli, code="EXP3", cases="5", price="200")
    consignment(cli, code="EXP4", market="France", freight="500")
    line(cli, code="EXP4", cases="5", price="200")
    cli.ok("consignment", "cancel", "EXP4", "--reason", "market closed")

    report = cli.ok("consignment", "report")
    assert report["consignments"] == 4
    assert report["by_status"]["dispatched"] == 1
    assert report["by_status"]["packing"] == 2
    assert report["by_status"]["cancelled"] == 1
    assert report["by_status"]["arrived"] == 0
    by_market = {entry["market"]: entry for entry in report["by_market"]}
    japan = by_market["Japan"]
    assert japan["consignments"] == 2
    assert japan["dispatched_cases"] == 40
    assert japan["dispatched_value_cents"] == 840_000
    assert japan["in_preparation_cases"] == 5
    assert japan["in_preparation_value_cents"] == 100_000
    assert japan["total_cases"] == 45
    assert japan["total_value_cents"] == 940_000
    germany = by_market["Germany"]
    assert germany["in_preparation_cases"] == 10
    assert germany["in_preparation_value_cents"] == 180_000
    assert germany["dispatched_cases"] == 0
    france = by_market["France"]
    assert france["cancelled"] == 1
    assert france["total_cases"] == 0
    assert france["total_value_cents"] == 0
    missing = {
        entry["code"]: entry["missing_documents"]
        for entry in report["missing_document_consignments"]
    }
    assert set(missing) == {"EXP2", "EXP3"}
    assert sorted(missing["EXP2"]) == sorted(STANDARD)
    totals = report["totals"]
    assert totals["total_cases"] == 55
    assert totals["goods_value_cents"] == 1_120_000
    assert totals["freight_cents"] == 120_000  # cancelled freight excluded
    assert totals["in_preparation_cases"] == 15
    assert totals["in_preparation_value_cents"] == 280_000
    assert totals["dispatched_cases"] == 40
    assert totals["dispatched_value_cents"] == 840_000
    assert totals["reserved_cases"] == 15

    japan_only = cli.ok("consignment", "report", "--market", "japan")
    assert japan_only["consignments"] == 2
    assert japan_only["totals"]["total_cases"] == 45
    listed = cli.ok("consignment", "list", "--status", "packing")["consignments"]
    assert {entry["code"] for entry in listed} == {"EXP2", "EXP3"}
    listed = cli.ok("consignment", "list", "--market", "Japan")["consignments"]
    assert {entry["code"] for entry in listed} == {"EXP1", "EXP3"}


def test_unknown_refs_and_validation(cli: Cli) -> None:
    stocked(cli, cases=10)
    trade_customer(cli)
    err = cli.fails(
        2,
        "consignment",
        "add",
        "EXP1",
        "--customer",
        "NOPE",
        "--market",
        "Japan",
    )
    assert err["error"] == "not_found"
    err = cli.fails(2, "consignment", "show", "NOPE")
    assert err["error"] == "not_found"
    err = cli.fails(
        2,
        "consignment",
        "add",
        "EXP1",
        "--customer",
        "REST1",
        "--market",
        "Japan",
        "--freight",
        "-5",
    )
    assert err["error"] == "validation_error"
    consignment(cli, freight=None)
    err = cli.fails(
        1, "consignment", "add", "exp1", "--customer", "REST1", "--market", "Japan"
    )
    assert err["error"] == "conflict"  # codes are case-insensitive
    err = cli.fails(
        2,
        "consignment",
        "line",
        "EXP1",
        "--stock",
        "NOPE",
        "--cases",
        "1",
        "--price-per-case",
        "210",
    )
    assert err["error"] == "not_found"
    err = cli.fails(
        2,
        "consignment",
        "line",
        "EXP1",
        "--stock",
        "BOT1",
        "--cases",
        "0",
        "--price-per-case",
        "210",
    )
    assert err["error"] == "validation_error"
    err = cli.fails(
        2,
        "consignment",
        "line",
        "EXP1",
        "--stock",
        "BOT1",
        "--cases",
        "1",
        "--price-per-case",
        "-1",
    )
    assert err["error"] == "validation_error"
    # A suspended customer cannot open a consignment.
    trade_customer(cli, code="IMP2")
    cli.ok("customer", "status", "IMP2", "suspended")
    err = cli.fails(
        1,
        "consignment",
        "add",
        "EXP9",
        "--customer",
        "IMP2",
        "--market",
        "Japan",
    )
    assert err["error"] == "illegal_transition"
    assert "suspended" in err["message"]
