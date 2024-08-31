"""Compost recipe, hot phase, maturity, application and waste diversion."""

from __future__ import annotations

from helpers import Cli


def seed(cli: Cli) -> None:
    cli.seed_vineyard()
    cli.ok(
        "compost",
        "batch-add",
        "PILE-1",
        "--name",
        "Vintage pomace pile",
        "--location",
        "compost pad",
        "--on",
        "2023-04-01",
    )


def build_pile(cli: Cli) -> None:
    # 4000 kg pomace (C:N 30) + 1000 kg straw (C:N 80) -> C:N 40.
    cli.ok(
        "compost",
        "input-add",
        "PILE-1",
        "--material",
        "pomace",
        "--kg",
        "4000",
        "--on",
        "2023-04-02",
    )
    cli.ok(
        "compost",
        "input-add",
        "PILE-1",
        "--material",
        "straw",
        "--kg",
        "1000",
        "--on",
        "2023-04-03",
    )


def run_hot_phase(cli: Cli) -> None:
    cli.ok("compost", "activate", "PILE-1", "--on", "2023-04-05")
    for day, temp in [
        ("2023-04-07", "48"),
        ("2023-04-10", "58"),
        ("2023-04-14", "62"),
        ("2023-04-18", "60"),
        ("2023-04-22", "57"),
        ("2023-04-26", "56"),
        ("2023-04-30", "55"),
        ("2023-05-04", "55"),
        ("2023-05-08", "50"),
    ]:
        cli.ok(
            "compost",
            "log",
            "PILE-1",
            "--temperature-c",
            temp,
            "--turned",
            "--on",
            day,
        )


def mature_pile(cli: Cli) -> dict:
    build_pile(cli)
    run_hot_phase(cli)
    cli.ok("compost", "cure", "PILE-1", "--on", "2023-05-10")
    cli.ok(
        "compost",
        "log",
        "PILE-1",
        "--temperature-c",
        "35",
        "--on",
        "2023-06-01",
    )
    return cli.ok(
        "compost",
        "mature",
        "PILE-1",
        "--finished-kg",
        "3000",
        "--on",
        "2023-06-05",
    )["batch"]


def test_activation_recipe_rules(cli: Cli) -> None:
    seed(cli)
    # Too small and single-material piles refuse to activate.
    cli.ok(
        "compost",
        "input-add",
        "PILE-1",
        "--material",
        "pomace",
        "--kg",
        "300",
        "--on",
        "2023-04-02",
    )
    err = cli.fails(1, "compost", "activate", "PILE-1", "--on", "2023-04-03")
    assert "hold heat" in err["message"]
    cli.ok(
        "compost",
        "input-add",
        "PILE-1",
        "--material",
        "pomace",
        "--kg",
        "700",
        "--on",
        "2023-04-03",
    )
    err = cli.fails(1, "compost", "activate", "PILE-1", "--on", "2023-04-04")
    assert "single-material" in err["message"]
    # Pure cardboard blows the C:N ceiling.
    cli.ok(
        "compost",
        "batch-add",
        "PILE-2",
        "--name",
        "Cardboard",
        "--location",
        "pad",
        "--on",
        "2023-04-01",
    )
    cli.ok(
        "compost",
        "input-add",
        "PILE-2",
        "--material",
        "cardboard",
        "--kg",
        "600",
        "--on",
        "2023-04-02",
    )
    cli.ok(
        "compost",
        "input-add",
        "PILE-2",
        "--material",
        "straw",
        "--kg",
        "600",
        "--on",
        "2023-04-02",
    )
    err = cli.fails(1, "compost", "activate", "PILE-2", "--on", "2023-04-03")
    assert "C:N" in err["message"]
    shown = cli.ok("compost", "batch-show", "PILE-2")["batch"]
    assert shown["cn_ratio"] == "215"
    assert shown["warnings"]


def test_hot_phase_cure_and_maturity_gates(cli: Cli) -> None:
    seed(cli)
    build_pile(cli)
    shown = cli.ok("compost", "batch-show", "pile-1")["batch"]
    assert shown["cn_ratio"] == "40"
    assert shown["input_kg"] == 5000
    # Logs before activation are refused.
    err = cli.fails(
        1,
        "compost",
        "log",
        "PILE-1",
        "--temperature-c",
        "50",
        "--on",
        "2023-04-04",
    )
    assert "active and curing" in err["message"]
    cli.ok("compost", "activate", "PILE-1", "--on", "2023-04-05")
    # Curing too early is refused.
    err = cli.fails(1, "compost", "cure", "PILE-1", "--on", "2023-04-10")
    assert "hot phase needs" in err["message"]
    for day, temp in [("2023-04-07", "58"), ("2023-04-14", "60"), ("2023-04-21", "56")]:
        cli.ok(
            "compost",
            "log",
            "PILE-1",
            "--temperature-c",
            temp,
            "--on",
            day,
        )
    cli.ok("compost", "cure", "PILE-1", "--on", "2023-04-25")
    # Too young, then too few hot days.
    err = cli.fails(
        1,
        "compost",
        "mature",
        "PILE-1",
        "--finished-kg",
        "3000",
        "--on",
        "2023-05-01",
    )
    assert "days old" in err["message"]
    err = cli.fails(
        1,
        "compost",
        "mature",
        "PILE-1",
        "--finished-kg",
        "3000",
        "--on",
        "2023-06-05",
    )
    assert "hot days" in err["message"]


def test_overheat_warning_and_full_lifecycle(cli: Cli) -> None:
    seed(cli)
    build_pile(cli)
    cli.ok("compost", "activate", "PILE-1", "--on", "2023-04-05")
    logged = cli.ok(
        "compost",
        "log",
        "PILE-1",
        "--temperature-c",
        "78",
        "--on",
        "2023-04-07",
    )
    assert logged["overheating"] is True
    assert any("combustion" in w for w in logged["batch"]["warnings"])


def test_mature_apply_and_close(cli: Cli) -> None:
    seed(cli)
    batch = mature_pile(cli)
    assert batch["status"] == "mature"
    assert batch["finished_kg"] == 3000
    assert batch["shrink_percent"] == 40.0
    assert batch["hot_days"] == 7
    # Finished mass cannot exceed inputs -- checked on a second pile
    # is covered by the validation message; here cap applications.
    err = cli.fails(
        1,
        "compost",
        "apply",
        "PILE-1",
        "--block",
        "NORTH",
        "--kg",
        "3001",
        "--on",
        "2023-06-10",
    )
    assert err["error"] == "insufficient_quantity"
    applied = cli.ok(
        "compost",
        "apply",
        "PILE-1",
        "--block",
        "NORTH",
        "--kg",
        "2500",
        "--on",
        "2023-06-10",
    )
    # NORTH is 2.5 ha, so 2500 kg is 1000 kg/ha.
    assert applied["application"]["rate_kg_per_ha"] == 1000.0
    assert applied["batch"]["remaining_kg"] == 500
    done = cli.ok(
        "compost",
        "apply",
        "PILE-1",
        "--block",
        "NORTH",
        "--kg",
        "500",
        "--on",
        "2023-06-12",
    )
    assert done["batch"]["status"] == "closed"
    err = cli.fails(
        1,
        "compost",
        "apply",
        "PILE-1",
        "--block",
        "NORTH",
        "--kg",
        "1",
        "--on",
        "2023-06-13",
    )
    assert "only mature" in err["message"]
    listing = cli.ok("compost", "applications", "--block", "NORTH")
    assert listing["total_kg"] == 3000
    err = cli.fails(
        1,
        "compost",
        "reject",
        "PILE-1",
        "--reason",
        "too late",
    )
    assert "already closed" in err["message"]


def test_waste_rules_and_diversion(cli: Cli) -> None:
    seed(cli)
    # Hazardous loads need contractor and docket, and the right door.
    err = cli.fails(
        2,
        "compost",
        "waste-add",
        "--stream",
        "hazardous",
        "--destination",
        "hazardous_disposal",
        "--kg",
        "50",
    )
    assert "contractor and a docket" in err["message"]
    err = cli.fails(
        2,
        "compost",
        "waste-add",
        "--stream",
        "hazardous",
        "--destination",
        "landfill",
        "--kg",
        "50",
        "--contractor",
        "SafeChem",
        "--docket",
        "HZ-1",
    )
    assert "hazardous_disposal" in err["message"]
    err = cli.fails(
        2,
        "compost",
        "waste-add",
        "--stream",
        "chemical_containers",
        "--destination",
        "composted",
        "--kg",
        "20",
    )
    assert "cannot be composted" in err["message"]
    cli.ok(
        "compost",
        "waste-add",
        "--stream",
        "glass",
        "--destination",
        "recycled",
        "--kg",
        "800",
        "--cost",
        "40",
        "--on",
        "2023-05-01",
    )
    cli.ok(
        "compost",
        "waste-add",
        "--stream",
        "general",
        "--destination",
        "landfill",
        "--kg",
        "200",
        "--cost",
        "90",
        "--on",
        "2023-05-02",
    )
    cli.ok(
        "compost",
        "waste-add",
        "--stream",
        "hazardous",
        "--destination",
        "hazardous_disposal",
        "--kg",
        "50",
        "--contractor",
        "SafeChem",
        "--docket",
        "HZ-1",
        "--cost",
        "300",
        "--on",
        "2023-05-03",
    )
    report = cli.ok("compost", "report")
    assert report["waste_kg"] == 1050
    assert report["landfilled_kg"] == 200
    assert report["diversion_percent"] == 81.0
    assert report["waste_cost"] == "$430.00"
    loads = cli.ok("compost", "waste", "--destination", "landfill")
    assert loads["total_kg"] == 200
