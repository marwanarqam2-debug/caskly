"""Growers, grape contracts, priced deliveries and fulfilment."""

from __future__ import annotations

from helpers import Cli


def seed(cli: Cli) -> None:
    cli.seed_vineyard()
    cli.ok(
        "grower",
        "add",
        "HILLSIDE",
        "--name",
        "Hillside Vineyards",
        "--region",
        "North valley",
    )
    cli.ok(
        "contract",
        "add",
        "HS-CAB-2023",
        "--grower",
        "HILLSIDE",
        "--variety",
        "Cabernet Sauvignon",
        "--season",
        "2023",
        "--target-kg",
        "10000",
        "--price-per-kg",
        "1.20",
        "--min-brix",
        "23",
        "--max-brix",
        "26",
        "--discount-bp-per-tenth",
        "100",
        "--tolerance-pct",
        "10",
        "--window-start",
        "2023-09-01",
        "--window-end",
        "2023-10-15",
    )
    cli.ok("contract", "activate", "HS-CAB-2023")


def deliver(cli: Cli, on: str, net: str, brix: str | None = "24") -> int:
    argv = [
        "contract",
        "deliver",
        "HS-CAB-2023",
        "--on",
        on,
        "--gross-kg",
        str(float(net) + 2000),
        "--tare-kg",
        "2000",
    ]
    if brix is not None:
        argv += ["--brix", brix]
    return int(cli.ok(*argv)["contract"]["delivery_id"])


def test_delivery_pricing_at_and_below_spec(cli: Cli) -> None:
    seed(cli)
    first = deliver(cli, "2023-09-20", "4000", "24")
    view = cli.ok("contract", "accept", str(first))["contract"]
    assert view["accepted_kg"] == "4000"
    assert view["payable"] == "$4,800.00"
    assert view["warnings"] == []
    # 1.0 Brix below spec at 100bp per tenth = 10% off: $1.08/kg
    second = deliver(cli, "2023-09-27", "3000", "22")
    view = cli.ok("contract", "accept", str(second))["contract"]
    assert any("discounted 10.00%" in w for w in view["warnings"])
    assert view["payable_cents"] == 480000 + 3000 * 108
    assert view["accepted_pct_of_target"] == 70.0
    assert view["weighted_brix"] == "23.1"


def test_below_spec_without_discount_cannot_accept(cli: Cli) -> None:
    cli.seed_vineyard()
    cli.ok("grower", "add", "STRICT", "--name", "Strict Farms")
    cli.ok(
        "contract",
        "add",
        "ST-CH-2023",
        "--grower",
        "STRICT",
        "--variety",
        "Chardonnay",
        "--season",
        "2023",
        "--target-kg",
        "5000",
        "--price-per-kg",
        "0.90",
        "--min-brix",
        "21",
    )
    cli.ok("contract", "activate", "ST-CH-2023")
    view = cli.ok(
        "contract",
        "deliver",
        "ST-CH-2023",
        "--on",
        "2023-09-10",
        "--gross-kg",
        "3000",
        "--tare-kg",
        "1000",
        "--brix",
        "20.5",
    )["contract"]
    delivery_id = view["delivery_id"]
    err = cli.fails(1, "contract", "accept", str(delivery_id))
    assert "allows no discount" in err["message"]
    view = cli.ok(
        "contract",
        "reject",
        str(delivery_id),
        "--reason",
        "under-ripe, returned to grower",
    )["contract"]
    assert view["deliveries"][0]["status"] == "rejected"
    assert view["payable_cents"] == 0
    cli.fails(1, "contract", "accept", str(delivery_id))


def test_over_delivery_ceiling_and_allow_over(cli: Cli) -> None:
    seed(cli)
    first = deliver(cli, "2023-09-20", "10000")
    cli.ok("contract", "accept", str(first))
    second = deliver(cli, "2023-09-25", "1500")
    err = cli.fails(1, "contract", "accept", str(second))
    assert "11000" in err["message"] and "allow-over" in err["message"]
    view = cli.ok("contract", "accept", str(second), "--allow-over")["contract"]
    assert view["accepted_kg"] == "11500"
    assert view["shortfall"] is False


def test_window_and_weight_validation(cli: Cli) -> None:
    seed(cli)
    err = cli.fails(
        2,
        "contract",
        "deliver",
        "HS-CAB-2023",
        "--on",
        "2023-08-20",
        "--gross-kg",
        "3000",
        "--tare-kg",
        "1000",
        "--brix",
        "24",
    )
    assert "before the contract window" in err["message"]
    cli.fails(
        2,
        "contract",
        "deliver",
        "HS-CAB-2023",
        "--on",
        "2023-11-01",
        "--gross-kg",
        "3000",
        "--tare-kg",
        "1000",
        "--brix",
        "24",
    )
    err = cli.fails(
        2,
        "contract",
        "deliver",
        "HS-CAB-2023",
        "--on",
        "2023-09-20",
        "--gross-kg",
        "1000",
        "--tare-kg",
        "1000",
        "--brix",
        "24",
    )
    assert "tare must be less than gross" in err["message"]
    no_brix = deliver(cli, "2023-09-21", "1000", None)
    err = cli.fails(2, "contract", "accept", str(no_brix))
    assert "prices on Brix" in err["message"]


def test_contract_lifecycle_guards(cli: Cli) -> None:
    seed(cli)
    cli.fails(1, "contract", "activate", "HS-CAB-2023")
    err = cli.fails(1, "grower", "deactivate", "HILLSIDE")
    assert "active contracts" in err["message"]
    first = deliver(cli, "2023-09-20", "2000")
    cli.ok("contract", "accept", str(first))
    err = cli.fails(1, "contract", "cancel", "HS-CAB-2023")
    assert "close it instead" in err["message"]
    cli.ok("contract", "close", "HS-CAB-2023")
    cli.fails(
        1,
        "contract",
        "deliver",
        "HS-CAB-2023",
        "--on",
        "2023-09-22",
        "--gross-kg",
        "3000",
        "--tare-kg",
        "1000",
        "--brix",
        "24",
    )
    cli.ok("grower", "deactivate", "HILLSIDE")
    cli.fails(
        1,
        "contract",
        "add",
        "HS-2",
        "--grower",
        "HILLSIDE",
        "--variety",
        "Chardonnay",
        "--season",
        "2024",
        "--target-kg",
        "1000",
        "--price-per-kg",
        "1",
    )
    cli.fails(2, "contract", "show", "NOPE")
    cli.fails(2, "grower", "deactivate", "NOPE")


def test_contract_validation(cli: Cli) -> None:
    cli.seed_vineyard()
    cli.ok("grower", "add", "G1", "--name", "Grower One")
    cli.fails(1, "grower", "add", "g1", "--name", "Dupe")
    err = cli.fails(
        2,
        "contract",
        "add",
        "C1",
        "--grower",
        "G1",
        "--variety",
        "Chardonnay",
        "--season",
        "2023",
        "--target-kg",
        "1000",
        "--price-per-kg",
        "1",
        "--min-brix",
        "24",
        "--max-brix",
        "23",
    )
    assert "max-brix must exceed" in err["message"]
    err = cli.fails(
        2,
        "contract",
        "add",
        "C1",
        "--grower",
        "G1",
        "--variety",
        "Chardonnay",
        "--season",
        "2023",
        "--target-kg",
        "1000",
        "--price-per-kg",
        "1",
        "--discount-bp-per-tenth",
        "50",
    )
    assert "needs a min-brix" in err["message"]


def test_season_report_shortfall_and_payables(cli: Cli) -> None:
    seed(cli)
    first = deliver(cli, "2023-09-20", "6000")
    cli.ok("contract", "accept", str(first))
    cli.ok("grower", "add", "RIVER", "--name", "Riverbend")
    cli.ok(
        "contract",
        "add",
        "RB-CH-2023",
        "--grower",
        "RIVER",
        "--variety",
        "Chardonnay",
        "--season",
        "2023",
        "--target-kg",
        "4000",
        "--price-per-kg",
        "0.80",
    )
    cli.ok("contract", "activate", "RB-CH-2023")
    view = cli.ok(
        "contract",
        "deliver",
        "RB-CH-2023",
        "--on",
        "2023-09-15",
        "--gross-kg",
        "5000",
        "--tare-kg",
        "1000",
    )["contract"]
    cli.ok("contract", "accept", str(view["delivery_id"]))
    report = cli.ok("contract", "report", "--season", "2023")
    assert report["shortfalls"] == ["HS-CAB-2023"]
    assert report["total_payable_cents"] == 6000 * 120 + 4000 * 80
    growers = {g["grower_code"]: g for g in report["by_grower"]}
    assert growers["HILLSIDE"]["payable"] == "$7,200.00"
    listing = cli.ok("contract", "list", "--grower", "RIVER")["contracts"]
    assert [c["code"] for c in listing] == ["RB-CH-2023"]
    assert cli.ok("grower", "list")["growers"]
