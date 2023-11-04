"""Pomace: streams, spoilage, mass balance, FIFO sales, disposal."""

from __future__ import annotations

from helpers import Cli

_STREAMS = [
    # code, name, kind, expected kg per tonne crushed, storage days
    ("MARC", "Grape marc", "marc", "180", "5"),
    ("SEEDS", "Grape seeds", "seeds", "40", "30"),
    ("LEES", "Fine lees", "lees", "60", "3"),
]


def _seed(cli: Cli) -> None:
    cli.ok("init")
    for code, name, kind, expected, limit in _STREAMS:
        cli.ok(
            "pomace",
            "stream-add",
            code,
            "--name",
            name,
            "--kind",
            kind,
            "--expected-yield-kg-per-tonne",
            expected,
            "--storage-limit-days",
            limit,
            "--on",
            "2026-09-01",
        )
    cli.ok(
        "pomace",
        "buyer-add",
        "FEEDCO",
        "--name",
        "Feed Co",
        "--contact",
        "orders@feedco.example",
    )
    cli.ok("pomace", "buyer-add", "OILCO", "--name", "Oil Co")


def _receive_marc(cli: Cli, code: str = "MARC-1", on: str = "2026-09-01") -> dict:
    return cli.ok(
        "pomace",
        "batch-receive",
        code,
        "--stream",
        "MARC",
        "--source-ref",
        "CRUSH-2026-014",
        "--quantity-kg",
        "1800",
        "--crush-tonnes",
        "10",
        "--moisture-pct",
        "55",
        "--on",
        on,
    )["batch"]


def _process(
    cli: Cli,
    batch: str,
    product: str,
    input_kg: str,
    output_kg: str,
    loss_kg: str,
    cost: str,
    on: str,
) -> dict:
    return cli.ok(
        "pomace",
        "process-add",
        batch,
        "--product",
        product,
        "--operator",
        "sam",
        "--input-kg",
        input_kg,
        "--output-kg",
        output_kg,
        "--loss-kg",
        loss_kg,
        "--cost",
        cost,
        "--on",
        on,
    )


def _process_marc(cli: Cli) -> tuple[dict, dict]:
    compost = _process(
        cli, "MARC-1", "compost", "1000", "600", "350", "120", "2026-09-03"
    )
    feed = _process(
        cli, "MARC-1", "animal_feed", "800", "500", "300", "80", "2026-09-04"
    )
    return compost, feed


def test_stream_batch_and_expected_yield(cli: Cli) -> None:
    _seed(cli)
    batch = _receive_marc(cli)
    assert batch["status"] == "received"
    assert batch["stream"] == "MARC"
    assert batch["source_ref"] == "CRUSH-2026-014"
    # 10 t crushed at an expected 180 kg/t is exactly the 1,800 kg in.
    assert batch["expected_kg"] == "1800"
    assert batch["received_vs_expected_pct"] == 100.0
    assert batch["moisture_pct"] == "55"
    assert batch["expires_on"] == "2026-09-06"
    assert batch["spoiled"] is False
    assert batch["spoilage_risk"] is True  # five days out, inside seven
    streams = {
        s["code"]: s
        for s in cli.ok("pomace", "stream-list", "--on", "2026-09-01")["streams"]
    }
    assert streams["MARC"]["expected_yield_pct"] == 18.0
    assert streams["MARC"]["remaining_raw_kg"] == "1800"
    # Duplicate codes conflict; unknown references are unusable input.
    err = cli.fails(
        1,
        "pomace",
        "stream-add",
        "MARC",
        "--name",
        "Again",
        "--kind",
        "marc",
        "--storage-limit-days",
        "5",
    )
    assert err["error"] == "conflict"
    cli.fails(
        2,
        "pomace",
        "batch-receive",
        "X-1",
        "--stream",
        "NOPE",
        "--source-ref",
        "CRUSH-1",
        "--quantity-kg",
        "10",
        "--on",
        "2026-09-01",
    )
    cli.fails(
        1,
        "pomace",
        "batch-receive",
        "MARC-1",
        "--stream",
        "MARC",
        "--source-ref",
        "CRUSH-2",
        "--quantity-kg",
        "10",
        "--on",
        "2026-09-01",
    )
    # A retired stream takes no new batches, and cannot retire twice.
    cli.ok("pomace", "stream-status", "LEES", "retired", "--on", "2026-09-01")
    cli.fails(1, "pomace", "stream-status", "LEES", "retired")
    err = cli.fails(
        1,
        "pomace",
        "batch-receive",
        "LEES-1",
        "--stream",
        "LEES",
        "--source-ref",
        "RACK-9",
        "--quantity-kg",
        "100",
        "--on",
        "2026-09-01",
    )
    assert err["error"] == "illegal_transition"
    retired = cli.ok("pomace", "stream-list", "--status", "retired")
    assert retired["count"] == 1


def test_processing_mass_balance_and_lifecycle(cli: Cli) -> None:
    _seed(cli)
    _receive_marc(cli)
    # Output plus loss may not exceed input; nothing is recorded.
    err = cli.fails(
        2,
        "pomace",
        "process-add",
        "MARC-1",
        "--product",
        "compost",
        "--operator",
        "sam",
        "--input-kg",
        "1000",
        "--output-kg",
        "700",
        "--loss-kg",
        "400",
        "--on",
        "2026-09-03",
    )
    assert err["error"] == "validation_error"
    assert cli.ok("pomace", "process-list")["count"] == 0
    # More input than the batch holds is insufficient stock.
    err = cli.fails(
        1,
        "pomace",
        "process-add",
        "MARC-1",
        "--product",
        "compost",
        "--operator",
        "sam",
        "--input-kg",
        "1801",
        "--output-kg",
        "900",
        "--on",
        "2026-09-03",
    )
    assert err["error"] == "insufficient_quantity"
    # A run cannot predate the batch, and litre products need litres.
    cli.fails(
        2,
        "pomace",
        "process-add",
        "MARC-1",
        "--product",
        "compost",
        "--operator",
        "sam",
        "--input-kg",
        "10",
        "--output-kg",
        "5",
        "--on",
        "2026-08-31",
    )
    cli.fails(
        2,
        "pomace",
        "process-add",
        "MARC-1",
        "--product",
        "seed_oil",
        "--operator",
        "sam",
        "--input-kg",
        "100",
        "--output-kg",
        "9",
        "--on",
        "2026-09-03",
    )
    compost, feed = _process_marc(cli)
    run = compost["run"]
    assert run["yield_pct"] == 60.0
    assert run["residual_kg"] == "50"  # input - output - recorded loss
    assert run["on_hand"] == "600"
    assert run["unit"] == "kg"
    assert run["expires_on"] is None  # compost is shelf-stable
    assert compost["batch"]["status"] == "processing"
    assert compost["batch"]["remaining_raw_kg"] == "800"
    # Feed is perishable: it inherits the five-day stream limit.
    assert feed["run"]["expires_on"] == "2026-09-09"
    assert feed["batch"]["status"] == "processed"
    assert feed["batch"]["remaining_raw_kg"] == "0"
    assert feed["batch"]["output_kg"] == "1100"
    assert feed["batch"]["loss_kg"] == "650"
    # Nothing raw remains, so no further runs book against the batch.
    cli.fails(
        1,
        "pomace",
        "process-add",
        "MARC-1",
        "--product",
        "compost",
        "--operator",
        "sam",
        "--input-kg",
        "1",
        "--output-kg",
        "1",
        "--on",
        "2026-09-05",
    )
    runs = cli.ok(
        "pomace", "process-list", "--product", "compost", "--on", "2026-09-05"
    )
    assert runs["count"] == 1
    batches = cli.ok(
        "pomace", "batch-list", "--status", "processed", "--on", "2026-09-05"
    )
    assert batches["count"] == 1


def test_spoilage_blocks_processing_and_disposal(cli: Cli) -> None:
    _seed(cli)
    cli.ok(
        "pomace",
        "batch-receive",
        "LEES-1",
        "--stream",
        "LEES",
        "--source-ref",
        "RACK-2026-003",
        "--quantity-kg",
        "500",
        "--crush-tonnes",
        "10",
        "--on",
        "2026-09-01",
    )
    # On the expiry date itself the batch is still usable...
    batch = cli.ok("pomace", "batch-list", "--on", "2026-09-04")["batches"][0]
    assert batch["expires_on"] == "2026-09-04"
    assert batch["spoiled"] is False
    # ...the day after, it is spoiled and cannot be processed.
    spoiled = cli.ok("pomace", "batch-list", "--spoiled", "--on", "2026-09-05")
    assert spoiled["count"] == 1
    assert spoiled["batches"][0]["code"] == "LEES-1"
    err = cli.fails(
        1,
        "pomace",
        "process-add",
        "LEES-1",
        "--product",
        "tartrate",
        "--operator",
        "sam",
        "--input-kg",
        "500",
        "--output-kg",
        "40",
        "--on",
        "2026-09-05",
    )
    assert err["error"] == "illegal_transition"
    # Disposal is the way out, with reason, method, cost, compliance.
    result = cli.ok(
        "pomace",
        "disposal-add",
        "--batch",
        "LEES-1",
        "--quantity",
        "500",
        "--reason",
        "spoiled",
        "--method",
        "anaerobic_digestion",
        "--cost",
        "45",
        "--compliance-note",
        "waste transfer note WTN-114",
        "--on",
        "2026-09-05",
    )
    assert result["disposal"]["quantity_kg"] == "500"
    assert result["disposal"]["compliance_note"] == "waste transfer note WTN-114"
    assert result["batch"]["status"] == "disposed"
    assert result["batch"]["spoiled"] is False  # nothing raw left to spoil
    # Over-disposal and naming both targets are refused.
    cli.fails(
        1,
        "pomace",
        "disposal-add",
        "--batch",
        "LEES-1",
        "--quantity",
        "1",
        "--reason",
        "spoiled",
        "--method",
        "landfill",
        "--on",
        "2026-09-05",
    )
    cli.fails(
        2,
        "pomace",
        "disposal-add",
        "--batch",
        "LEES-1",
        "--run",
        "1",
        "--quantity",
        "1",
        "--reason",
        "spoiled",
        "--method",
        "landfill",
        "--on",
        "2026-09-05",
    )
    disposals = cli.ok("pomace", "disposal-list", "--reason", "spoiled")
    assert disposals["count"] == 1
    assert disposals["total_cost"] == "$45.00"


def _contract(cli: Cli) -> None:
    cli.ok(
        "pomace",
        "contract-add",
        "FEED-26",
        "--buyer",
        "FEEDCO",
        "--product",
        "animal_feed",
        "--price-per-unit",
        "0.40",
        "--min-lot",
        "100",
        "--ends-on",
        "2026-12-31",
        "--on",
        "2026-09-01",
    )


def test_contract_sale_fifo_and_payments(cli: Cli) -> None:
    _seed(cli)
    _receive_marc(cli)
    _contract(cli)
    # Unprocessed marc is not saleable stock.
    err = cli.fails(
        1,
        "pomace",
        "sale-add",
        "SALE-0",
        "--buyer",
        "FEEDCO",
        "--product",
        "animal_feed",
        "--quantity",
        "100",
        "--contract",
        "FEED-26",
        "--on",
        "2026-09-02",
    )
    assert err["error"] == "insufficient_quantity"
    _, feed = _process_marc(cli)
    # A second, later feed run so FIFO order is observable.
    _receive_marc(cli, code="MARC-2", on="2026-09-02")
    second = cli.ok(
        "pomace",
        "process-add",
        "MARC-2",
        "--product",
        "animal_feed",
        "--operator",
        "lee",
        "--input-kg",
        "400",
        "--output-kg",
        "250",
        "--loss-kg",
        "150",
        "--cost",
        "40",
        "--on",
        "2026-09-05",
    )["run"]
    # Below the contract minimum lot, wrong buyer, and a price
    # alongside a contract are all unusable input.
    cli.fails(
        2,
        "pomace",
        "sale-add",
        "SALE-X",
        "--buyer",
        "FEEDCO",
        "--product",
        "animal_feed",
        "--quantity",
        "50",
        "--contract",
        "FEED-26",
        "--on",
        "2026-09-06",
    )
    cli.fails(
        2,
        "pomace",
        "sale-add",
        "SALE-X",
        "--buyer",
        "OILCO",
        "--product",
        "animal_feed",
        "--quantity",
        "100",
        "--contract",
        "FEED-26",
        "--on",
        "2026-09-06",
    )
    cli.fails(
        2,
        "pomace",
        "sale-add",
        "SALE-X",
        "--buyer",
        "FEEDCO",
        "--product",
        "animal_feed",
        "--quantity",
        "100",
        "--contract",
        "FEED-26",
        "--price-per-unit",
        "0.50",
        "--on",
        "2026-09-06",
    )
    # 600 kg at the contract $0.40/kg: all 500 kg of run one, then
    # 100 kg of run two, oldest first.
    sale = cli.ok(
        "pomace",
        "sale-add",
        "SALE-1",
        "--buyer",
        "FEEDCO",
        "--product",
        "animal_feed",
        "--quantity",
        "600",
        "--contract",
        "FEED-26",
        "--on",
        "2026-09-06",
    )["sale"]
    assert sale["amount"] == "$240.00"
    assert sale["price_per_unit"] == "$0.40"
    assert sale["payment_status"] == "unpaid"
    assert sale["due_on"] == "2026-10-06"
    assert [(a["run_id"], a["quantity"]) for a in sale["allocations"]] == [
        (feed["run"]["id"], "500"),
        (second["id"], "100"),
    ]
    assert [a["batch"] for a in sale["allocations"]] == ["MARC-1", "MARC-2"]
    # Partial then full payment; overpayment and paying a settled
    # sale are refused.
    cli.fails(
        2, "pomace", "sale-pay", "SALE-1", "--amount", "240.01", "--on", "2026-09-07"
    )
    paid = cli.ok(
        "pomace",
        "sale-pay",
        "SALE-1",
        "--amount",
        "90",
        "--method",
        "transfer",
        "--reference",
        "TXN-1",
        "--on",
        "2026-09-07",
    )["sale"]
    assert paid["payment_status"] == "partial"
    assert paid["balance"] == "$150.00"
    unpaid = cli.ok("pomace", "sale-list", "--unpaid", "--on", "2026-10-07")
    assert unpaid["count"] == 1
    assert unpaid["sales"][0]["overdue"] is True
    paid = cli.ok(
        "pomace", "sale-pay", "SALE-1", "--amount", "150", "--on", "2026-10-08"
    )["sale"]
    assert paid["payment_status"] == "paid"
    assert paid["overdue"] is False
    cli.fails(1, "pomace", "sale-pay", "SALE-1", "--amount", "1", "--on", "2026-10-09")
    buyers = {b["code"]: b for b in cli.ok("pomace", "buyer-list")["buyers"]}
    assert buyers["FEEDCO"]["invoiced"] == "$240.00"
    assert buyers["FEEDCO"]["outstanding"] == "$0.00"
    contracts = cli.ok("pomace", "contract-list", "--buyer", "FEEDCO")
    assert contracts["contracts"][0]["min_lot"] == "100"


def test_spoiled_processed_stock_cannot_be_sold(cli: Cli) -> None:
    _seed(cli)
    _receive_marc(cli)
    _, feed = _process_marc(cli)
    # Feed run expires 2026-09-09; on the 10th its stock is spoiled
    # and a sale against it is refused as insufficient saleable stock.
    run = cli.ok("pomace", "process-list", "--on", "2026-09-10")["runs"][1]
    assert run["expired"] is True
    err = cli.fails(
        1,
        "pomace",
        "sale-add",
        "SALE-9",
        "--buyer",
        "FEEDCO",
        "--product",
        "animal_feed",
        "--quantity",
        "10",
        "--price-per-unit",
        "0.40",
        "--on",
        "2026-09-10",
    )
    assert err["error"] == "insufficient_quantity"
    assert "spoiled" in err["message"]
    # Compost from the same batch is shelf-stable and still sells.
    sale = cli.ok(
        "pomace",
        "sale-add",
        "SALE-10",
        "--buyer",
        "FEEDCO",
        "--product",
        "compost",
        "--quantity",
        "600",
        "--price-per-unit",
        "0.10",
        "--on",
        "2026-09-10",
    )["sale"]
    assert sale["amount"] == "$60.00"
    # Dispose of the spoiled feed run; with compost sold and feed
    # disposed, the batch lifecycle ends as sold.
    result = cli.ok(
        "pomace",
        "disposal-add",
        "--run",
        str(feed["run"]["id"]),
        "--quantity",
        "500",
        "--reason",
        "spoiled",
        "--method",
        "composted_on_site",
        "--cost",
        "20",
        "--compliance-note",
        "not for animal consumption after expiry",
        "--on",
        "2026-09-10",
    )
    assert result["disposal"]["product"] == "animal_feed"
    assert result["batch"]["status"] == "sold"


def test_seed_oil_by_the_litre(cli: Cli) -> None:
    _seed(cli)
    cli.ok(
        "pomace",
        "batch-receive",
        "SEED-1",
        "--stream",
        "SEEDS",
        "--source-ref",
        "CRUSH-2026-014",
        "--quantity-kg",
        "400",
        "--crush-tonnes",
        "10",
        "--moisture-pct",
        "12",
        "--on",
        "2026-09-02",
    )
    run = cli.ok(
        "pomace",
        "process-add",
        "SEED-1",
        "--product",
        "seed_oil",
        "--operator",
        "lee",
        "--method",
        "cold press",
        "--input-kg",
        "400",
        "--output-kg",
        "36",
        "--output-l",
        "40",
        "--loss-kg",
        "360",
        "--cost",
        "200",
        "--on",
        "2026-09-10",
    )["run"]
    assert run["unit"] == "l"
    assert run["output"] == "40"
    assert run["output_l"] == "40"
    assert run["yield_pct"] == 9.0
    assert run["residual_kg"] == "4"
    sale = cli.ok(
        "pomace",
        "sale-add",
        "OIL-1",
        "--buyer",
        "OILCO",
        "--product",
        "seed_oil",
        "--quantity",
        "25.5",
        "--price-per-unit",
        "12",
        "--due-days",
        "14",
        "--on",
        "2026-09-12",
    )["sale"]
    assert sale["amount"] == "$306.00"
    assert sale["due_on"] == "2026-09-26"
    assert sale["allocations"][0]["quantity"] == "25.5"
    # Only 14.5 L remain; asking for more is insufficient.
    cli.fails(
        1,
        "pomace",
        "sale-add",
        "OIL-2",
        "--buyer",
        "OILCO",
        "--product",
        "seed_oil",
        "--quantity",
        "15",
        "--price-per-unit",
        "12",
        "--on",
        "2026-09-12",
    )


def test_report_stock_yields_and_margin(cli: Cli) -> None:
    _seed(cli)
    _receive_marc(cli)
    _process_marc(cli)
    _contract(cli)
    cli.ok(
        "pomace",
        "sale-add",
        "SALE-1",
        "--buyer",
        "FEEDCO",
        "--product",
        "animal_feed",
        "--quantity",
        "200",
        "--contract",
        "FEED-26",
        "--on",
        "2026-09-05",
    )
    cli.ok("pomace", "sale-pay", "SALE-1", "--amount", "30", "--on", "2026-09-06")
    cli.ok(
        "pomace",
        "batch-receive",
        "LEES-1",
        "--stream",
        "LEES",
        "--source-ref",
        "RACK-2026-003",
        "--quantity-kg",
        "500",
        "--on",
        "2026-09-03",
    )
    report = cli.ok("pomace", "report", "--on", "2026-09-05")
    products = {p["product"]: p for p in report["products"]}
    assert products["compost"]["on_hand"] == "600"
    assert products["animal_feed"]["produced"] == "500"
    assert products["animal_feed"]["sold"] == "200"
    assert products["animal_feed"]["on_hand"] == "300"
    # Lees received 09-03 with a three-day limit expires 09-06:
    # inside the seven-day spoilage-risk window, not yet spoiled.
    assert [b["code"] for b in report["spoilage_risk"]] == ["LEES-1"]
    assert report["spoiled_batches"] == []
    yields = {y["stream"]: y for y in report["yield_by_stream"]}
    # Marc: 1,100 kg out of 1,800 kg in, against 18% expected.
    assert yields["MARC"]["avg_yield_pct"] == 61.1
    assert yields["MARC"]["expected_yield_pct"] == 18.0
    assert yields["MARC"]["yield_variance_pp"] == 43.1
    assert yields["MARC"]["received_vs_expected_pct"] == 100.0
    assert report["revenue_invoiced"] == "$80.00"
    assert report["revenue_paid"] == "$30.00"
    assert report["outstanding"] == "$50.00"
    assert report["processing_cost"] == "$200.00"
    assert report["disposal_cost"] == "$0.00"
    assert report["margin"] == "-$120.00"
    # A week later the lees batch is spoiled, and disposal of it
    # lands in the report totals by reason.
    cli.ok(
        "pomace",
        "disposal-add",
        "--batch",
        "LEES-1",
        "--quantity",
        "500",
        "--reason",
        "spoiled",
        "--method",
        "land_spread",
        "--cost",
        "25",
        "--on",
        "2026-09-08",
    )
    report = cli.ok("pomace", "report", "--on", "2026-09-08")
    assert report["disposals"] == 1
    assert report["disposal_kg"] == "500"
    assert report["disposals_by_reason"]["spoiled"]["cost"] == "$25.00"
    assert report["margin"] == "-$145.00"
    streams = {s["code"]: s for s in report["streams"]}
    assert streams["LEES"]["remaining_raw_kg"] == "0"
