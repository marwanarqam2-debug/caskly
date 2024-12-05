"""Carbonic maceration: method honesty, blanket, press gates."""

from __future__ import annotations

from typing import Any

import pytest
from helpers import Cli


@pytest.fixture()
def cli(tmp_path: Any, capsys: pytest.CaptureFixture[str]) -> Cli:
    c = Cli(tmp_path / "caskly.db", capsys)
    c.seed_vineyard()
    c.ok(
        "vessel",
        "add",
        "T1",
        "--kind",
        "tank",
        "--capacity-l",
        "5000",
        "--material",
        "stainless",
        "--location",
        "tank hall",
    )
    c.ok(
        "lot",
        "add",
        "L26-GAM",
        "--name",
        "Gamay whole bunch",
        "--vintage",
        "2026",
        "--style",
        "red",
        "--variety",
        "Cabernet Sauvignon",
        "--status",
        "ready",
        "--volume-l",
        "2000",
        "--vessel",
        "T1",
        "--started-on",
        "2026-09-20",
    )
    return c


def setup(cli: Cli) -> None:
    cli.ok(
        "carbonic",
        "tank",
        "add",
        "SEAL1",
        "--name",
        "Sealed tank 1",
        "--kind",
        "stainless_sealed",
        "--capacity-l",
        "5000",
        "--co2-inlet",
        "--temperature-control",
    )
    cli.ok(
        "carbonic",
        "tank",
        "add",
        "EGG1",
        "--name",
        "Concrete egg",
        "--kind",
        "concrete_egg",
        "--capacity-l",
        "1600",
    )


def start(cli: Cli, code: str = "CM1", **over: str) -> dict[str, Any]:
    flags = {
        "--tank": "SEAL1",
        "--lot": "L26-GAM",
        "--method": "full_carbonic",
        "--whole-bunch-pct": "100",
        "--fruit-kg": "2000",
        "--starting-brix": "22",
        "--malic-before-g-l": "4",
        "--on": "2026-09-25",
    }
    flags.update(over)
    argv = ["carbonic", "start", code]
    for key, value in flags.items():
        argv += [key, value]
    return cli.ok(*argv)


def test_full_carbonic_happy_path(cli: Cli) -> None:
    setup(cli)
    batch = start(cli)["batch"]
    assert batch["status"] == "sealed"
    assert batch["potential_abv_pct"] == "12.1"
    assert batch["min_sealed_days"] == 7
    assert batch["predicted_press_on"] == "2026-10-02"
    read = cli.ok(
        "carbonic",
        "read",
        "CM1",
        "--co2-pct",
        "98",
        "--temperature-c",
        "30",
        "--berry-integrity-pct",
        "80",
        "--juice-brix",
        "18",
        "--on",
        "2026-09-29",
    )["batch"]
    assert read["brix_consumed"] == "4"
    assert read["intracellular_abv_pct"] == "2.2"
    assert read["oxidation_risk"] is False
    assert read["stalled"] is False
    pressed = cli.ok(
        "carbonic",
        "press",
        "CM1",
        "--press-volume-l",
        "1200",
        "--on",
        "2026-10-03",
    )["batch"]
    assert pressed["status"] == "pressed"
    assert pressed["days_sealed"] == 8
    assert pressed["press_yield_l_per_kg"] == "0.6"
    finished = cli.ok(
        "carbonic",
        "finish",
        "CM1",
        "--final-abv-pct",
        "11.8",
        "--residual-sugar-g-l",
        "1.5",
        "--malic-after-g-l",
        "2.2",
        "--on",
        "2026-10-20",
    )["batch"]
    assert finished["status"] == "finished"
    assert finished["malic_degraded_pct"] == 45.0


def test_method_honesty(cli: Cli) -> None:
    setup(cli)
    # Full carbonic in a tank with no CO2 inlet.
    cli.fails(
        2,
        "carbonic",
        "start",
        "CMX",
        "--tank",
        "EGG1",
        "--lot",
        "L26-GAM",
        "--method",
        "full_carbonic",
        "--whole-bunch-pct",
        "100",
        "--fruit-kg",
        "500",
        "--starting-brix",
        "22",
    )
    # Whole-bunch share outside the method's band.
    for method, whole in (
        ("full_carbonic", "80"),
        ("semi_carbonic", "95"),
        ("semi_carbonic", "40"),
        ("whole_cluster", "20"),
    ):
        cli.fails(
            2,
            "carbonic",
            "start",
            "CMX",
            "--tank",
            "SEAL1",
            "--lot",
            "L26-GAM",
            "--method",
            method,
            "--whole-bunch-pct",
            whole,
            "--crushed-bottom-pct",
            "5",
            "--fruit-kg",
            "500",
            "--starting-brix",
            "22",
        )
    # Semi-carbonic without its crushed bottom layer.
    cli.fails(
        2,
        "carbonic",
        "start",
        "CMX",
        "--tank",
        "EGG1",
        "--lot",
        "L26-GAM",
        "--method",
        "semi_carbonic",
        "--whole-bunch-pct",
        "70",
        "--fruit-kg",
        "500",
        "--starting-brix",
        "22",
    )
    # Whole-cluster with no stems, and stems past whole bunches.
    cli.fails(
        2,
        "carbonic",
        "start",
        "CMX",
        "--tank",
        "SEAL1",
        "--lot",
        "L26-GAM",
        "--method",
        "whole_cluster",
        "--whole-bunch-pct",
        "50",
        "--fruit-kg",
        "500",
        "--starting-brix",
        "22",
    )
    cli.fails(
        2,
        "carbonic",
        "start",
        "CMX",
        "--tank",
        "SEAL1",
        "--lot",
        "L26-GAM",
        "--method",
        "whole_cluster",
        "--whole-bunch-pct",
        "50",
        "--stem-pct",
        "60",
        "--fruit-kg",
        "500",
        "--starting-brix",
        "22",
    )
    # Whole plus crushed past the fruit.
    cli.fails(
        2,
        "carbonic",
        "start",
        "CMX",
        "--tank",
        "EGG1",
        "--lot",
        "L26-GAM",
        "--method",
        "semi_carbonic",
        "--whole-bunch-pct",
        "80",
        "--crushed-bottom-pct",
        "30",
        "--fruit-kg",
        "500",
        "--starting-brix",
        "22",
    )


def test_tank_occupancy_and_retire(cli: Cli) -> None:
    setup(cli)
    start(cli)
    tanks = cli.ok("carbonic", "tank", "list")["tanks"]
    seal = next(t for t in tanks if t["code"] == "SEAL1")
    assert seal["occupied_l"] == "3200"
    assert seal["occupancy_pct"] == 64.0
    # 2000 kg more whole bunches will not fit under the lid.
    cli.fails(
        1,
        "carbonic",
        "start",
        "CM2",
        "--tank",
        "SEAL1",
        "--lot",
        "L26-GAM",
        "--method",
        "full_carbonic",
        "--whole-bunch-pct",
        "100",
        "--fruit-kg",
        "2000",
        "--starting-brix",
        "22",
    )
    # A tank holding a sealed batch cannot retire.
    cli.fails(1, "carbonic", "tank", "retire", "SEAL1", "--reason", "sold")
    cli.ok("carbonic", "discard", "CM1", "--reason", "volatile")
    retired = cli.ok("carbonic", "tank", "retire", "SEAL1", "--reason", "sold")["tank"]
    assert retired["status"] == "retired"
    cli.fails(1, "carbonic", "tank", "retire", "SEAL1", "--reason", "again")
    # Duplicate tank code conflicts.
    cli.fails(
        1,
        "carbonic",
        "tank",
        "add",
        "EGG1",
        "--name",
        "Egg again",
        "--kind",
        "concrete_egg",
        "--capacity-l",
        "1000",
    )


def test_reading_rules_and_flags(cli: Cli) -> None:
    setup(cli)
    start(cli)
    cli.ok(
        "carbonic",
        "read",
        "CM1",
        "--co2-pct",
        "85",
        "--temperature-c",
        "18",
        "--berry-integrity-pct",
        "70",
        "--juice-brix",
        "19",
        "--on",
        "2026-09-28",
    )
    report = cli.ok("carbonic", "report", "--as-of", "2026-09-28")
    assert [b["code"] for b in report["oxidation_risk"]] == ["CM1"]
    assert [b["code"] for b in report["stalled"]] == ["CM1"]
    # Integrity and Brix do not climb back up.
    cli.fails(
        2,
        "carbonic",
        "read",
        "CM1",
        "--berry-integrity-pct",
        "90",
        "--on",
        "2026-09-29",
    )
    cli.fails(
        2,
        "carbonic",
        "read",
        "CM1",
        "--juice-brix",
        "21",
        "--on",
        "2026-09-29",
    )
    # Duplicate reading date conflicts; empty reading is unusable.
    cli.fails(
        1,
        "carbonic",
        "read",
        "CM1",
        "--co2-pct",
        "90",
        "--on",
        "2026-09-28",
    )
    cli.fails(2, "carbonic", "read", "CM1", "--on", "2026-09-29")
    # Cooking flag past 35 C.
    hot = cli.ok(
        "carbonic",
        "read",
        "CM1",
        "--temperature-c",
        "37",
        "--co2-pct",
        "97",
        "--on",
        "2026-09-30",
    )["batch"]
    assert hot["cooking"] is True
    assert hot["oxidation_risk"] is False


def test_press_gates(cli: Cli) -> None:
    setup(cli)
    start(cli)
    # Too early without an override.
    cli.fails(
        2,
        "carbonic",
        "press",
        "CM1",
        "--press-volume-l",
        "1200",
        "--on",
        "2026-09-28",
    )
    cli.ok(
        "carbonic",
        "read",
        "CM1",
        "--co2-pct",
        "80",
        "--on",
        "2026-10-01",
    )
    # Blanket under 90% CO2 needs an override even when old enough.
    cli.fails(
        2,
        "carbonic",
        "press",
        "CM1",
        "--press-volume-l",
        "1200",
        "--on",
        "2026-10-03",
    )
    # Yield past the physical ceiling is refused outright.
    cli.fails(
        2,
        "carbonic",
        "press",
        "CM1",
        "--press-volume-l",
        "1600",
        "--override",
        "air leak accepted",
        "--on",
        "2026-10-03",
    )
    pressed = cli.ok(
        "carbonic",
        "press",
        "CM1",
        "--press-volume-l",
        "1100",
        "--override",
        "air leak accepted, fruit sound",
        "--on",
        "2026-10-03",
    )["batch"]
    assert pressed["status"] == "pressed"
    # Readings and re-pressing belong to the sealed phase.
    cli.fails(1, "carbonic", "read", "CM1", "--co2-pct", "99", "--on", "2026-10-04")
    cli.fails(
        1,
        "carbonic",
        "press",
        "CM1",
        "--press-volume-l",
        "10",
        "--on",
        "2026-10-04",
    )


def test_finish_gates(cli: Cli) -> None:
    setup(cli)
    start(cli)
    cli.fails(
        1,
        "carbonic",
        "finish",
        "CM1",
        "--final-abv-pct",
        "11",
        "--on",
        "2026-10-03",
    )
    cli.ok(
        "carbonic",
        "press",
        "CM1",
        "--press-volume-l",
        "1200",
        "--on",
        "2026-10-03",
    )
    # Alcohol past the sugar's potential.
    cli.fails(
        2,
        "carbonic",
        "finish",
        "CM1",
        "--final-abv-pct",
        "14",
        "--on",
        "2026-10-20",
    )
    # Sweet finish without an override.
    cli.fails(
        2,
        "carbonic",
        "finish",
        "CM1",
        "--final-abv-pct",
        "10",
        "--residual-sugar-g-l",
        "25",
        "--on",
        "2026-10-20",
    )
    # Malic acid does not rise.
    cli.fails(
        2,
        "carbonic",
        "finish",
        "CM1",
        "--final-abv-pct",
        "11.5",
        "--malic-after-g-l",
        "5",
        "--on",
        "2026-10-20",
    )
    finished = cli.ok(
        "carbonic",
        "finish",
        "CM1",
        "--final-abv-pct",
        "10",
        "--residual-sugar-g-l",
        "25",
        "--override",
        "nouveau left off-dry on purpose",
        "--on",
        "2026-10-20",
    )["batch"]
    assert finished["status"] == "finished"
    cli.fails(1, "carbonic", "discard", "CM1", "--reason", "too late")


def test_semi_carbonic_and_listing(cli: Cli) -> None:
    setup(cli)
    batch = cli.ok(
        "carbonic",
        "start",
        "CM-SEMI",
        "--tank",
        "EGG1",
        "--lot",
        "L26-GAM",
        "--method",
        "semi_carbonic",
        "--whole-bunch-pct",
        "70",
        "--crushed-bottom-pct",
        "30",
        "--fruit-kg",
        "800",
        "--starting-brix",
        "21",
        "--on",
        "2026-09-25",
    )["batch"]
    assert batch["min_sealed_days"] == 5
    listed = cli.ok(
        "carbonic", "list", "--method", "semi_carbonic", "--as-of", "2026-10-01"
    )["batches"]
    assert [b["code"] for b in listed] == ["CM-SEMI"]
    assert listed[0]["ready_to_press"] is True
    kinds = cli.ok("carbonic", "kinds")
    assert kinds["anaerobic_co2_pct"] == 90
    assert kinds["whole_bunch_range_pct"]["full_carbonic"] == [90, 100]
    report = cli.ok("carbonic", "report", "--as-of", "2026-10-01")
    assert report["sealed"] == 1
    assert [b["code"] for b in report["ready_to_press"]] == ["CM-SEMI"]
    # Duplicate batch code conflicts.
    cli.fails(
        1,
        "carbonic",
        "start",
        "CM-SEMI",
        "--tank",
        "EGG1",
        "--lot",
        "L26-GAM",
        "--method",
        "semi_carbonic",
        "--whole-bunch-pct",
        "70",
        "--crushed-bottom-pct",
        "30",
        "--fruit-kg",
        "100",
        "--starting-brix",
        "21",
    )
