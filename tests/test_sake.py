"""Sake: polishing grades, sandan shikomi build, pressing, warimizu."""

from __future__ import annotations

from typing import Any

import pytest
from helpers import Cli


@pytest.fixture()
def cli(tmp_path: Any, capsys: pytest.CaptureFixture[str]) -> Cli:
    c = Cli(tmp_path / "caskly.db", capsys)
    c.seed_vineyard()
    c.ok("vessel", "add", "T1", "--kind", "tank", "--capacity-l", "1000")
    c.ok("vessel", "add", "T2", "--kind", "tank", "--capacity-l", "1000")
    c.ok("vessel", "add", "BIN1", "--kind", "bin", "--capacity-l", "1000")
    return c


def flags(**over: str) -> dict[str, str]:
    base = {
        "--vessel": "T1",
        "--vintage": "2023",
        "--grade": "junmai",
        "--style": "balanced",
        "--seimaibuai-pct": "65",
        "--rice-kg": "500",
        "--koji-rice-kg": "100",
        "--moto-rice-kg": "35",
        "--water-l": "600",
        "--on": "2023-01-05",
    }
    base.update(over)
    return base


def start(cli: Cli, code: str = "SA1", **over: str) -> dict[str, Any]:
    argv = ["sake", "start", code]
    for key, value in flags(**over).items():
        argv += [key, value]
    return cli.ok(*argv)


def start_fails(cli: Cli, code: str, **over: str) -> None:
    argv = ["sake", "start", code]
    for key, value in flags(**over).items():
        argv += [key, value]
    cli.fails(2, *argv)


def build(cli: Cli, code: str = "SA1") -> dict[str, Any]:
    cli.ok(
        "sake",
        "add",
        code,
        "--stage",
        "hatsuzoe",
        "--rice-kg",
        "75",
        "--on",
        "2023-01-19",
    )
    cli.ok(
        "sake",
        "add",
        code,
        "--stage",
        "nakazoe",
        "--rice-kg",
        "155",
        "--on",
        "2023-01-21",
    )
    return cli.ok(
        "sake",
        "add",
        code,
        "--stage",
        "tomezoe",
        "--rice-kg",
        "235",
        "--on",
        "2023-01-22",
    )


def press(cli: Cli, code: str = "SA1", **over: str) -> dict[str, Any]:
    base = {
        "--method": "yabuta",
        "--volume-l": "1100",
        "--kasu-kg": "125",
        "--genshu-alcohol-pct": "18",
        "--on": "2023-02-15",
    }
    base.update(over)
    argv = ["sake", "press", code]
    for key, value in base.items():
        argv += [key, value]
    return cli.ok(*argv)


def press_fails(cli: Cli, code: str = "SA1", **over: str) -> None:
    base = {
        "--method": "yabuta",
        "--volume-l": "1100",
        "--kasu-kg": "125",
        "--genshu-alcohol-pct": "18",
        "--on": "2023-02-15",
    }
    base.update(over)
    argv = ["sake", "press", code]
    for key, value in base.items():
        argv += [key, value]
    cli.fails(2, *argv)


def finish(cli: Cli, code: str = "SA1", **over: str) -> dict[str, Any]:
    base = {
        "--pasteurisation": "hi-ire-twice",
        "--alcohol-pct": "15",
        "--smv": "0",
        "--acidity": "1.5",
        "--final-volume-l": "1300",
        "--on": "2023-03-01",
    }
    base.update(over)
    argv = ["sake", "finish", code]
    for key, value in base.items():
        argv += [key, value]
    return cli.ok(*argv)


def finish_fails(cli: Cli, code: str = "SA1", **over: str) -> None:
    base = {
        "--pasteurisation": "hi-ire-twice",
        "--alcohol-pct": "15",
        "--smv": "0",
        "--acidity": "1.5",
        "--final-volume-l": "1300",
        "--on": "2023-03-01",
    }
    base.update(over)
    argv = ["sake", "finish", code]
    for key, value in base.items():
        argv += [key, value]
    cli.fails(2, *argv)


def test_happy_path_junmai(cli: Cli) -> None:
    lot = start(cli)["lot"]
    assert lot["status"] == "building"
    assert lot["rice_in_mash_pct"] == 7
    built = build(cli)["lot"]
    assert built["status"] == "fermenting"
    assert built["rice_in_mash_kg"] == "500"
    assert built["stages_added"] == ["hatsuzoe", "nakazoe", "tomezoe"]
    read = cli.ok(
        "sake",
        "read",
        "SA1",
        "--temperature-c",
        "12",
        "--baume",
        "3",
        "--on",
        "2023-02-01",
    )["lot"]
    assert read["hot_readings"] == 0
    pressed = press(cli)["lot"]
    assert pressed["status"] == "pressed"
    assert pressed["predicted_alcohol_pct"] == "18"
    diluted = cli.ok(
        "sake",
        "dilute",
        "SA1",
        "--target-alcohol-pct",
        "15",
        "--on",
        "2023-02-20",
    )["lot"]
    # 1100 L at 18% spread to 15% is 1320 L; water makes up 220 L.
    assert diluted["diluted_volume_l"] == "1320"
    assert diluted["dilution_water_l"] == "220"
    assert diluted["predicted_alcohol_pct"] == "15"
    done = finish(cli)["lot"]
    assert done["status"] == "finished"
    assert done["final_alcohol_pct"] == "15"


def test_start_contracts(cli: Cli) -> None:
    # Grade is a polishing contract.
    start_fails(cli, "X1", **{"--grade": "daiginjo"})
    start_fails(cli, "X2", **{"--seimaibuai-pct": "75"})
    # Koji and moto are ratios, and kyusui bounds the water.
    start_fails(cli, "X3", **{"--koji-rice-kg": "50"})
    start_fails(cli, "X4", **{"--koji-rice-kg": "150"})
    start_fails(cli, "X5", **{"--moto-rice-kg": "100"})
    start_fails(cli, "X6", **{"--water-l": "400"})
    start_fails(cli, "X7", **{"--water-l": "800"})
    # Moromi ferments in a tank, not a bin.
    start_fails(cli, "X8", **{"--vessel": "BIN1"})
    start(cli)
    argv = ["sake", "start", "SA1"]
    for key, value in flags().items():
        argv += [key, value]
    cli.fails(1, *argv)


def test_build_order_and_shares(cli: Cli) -> None:
    start(cli)
    # Sandan shikomi goes in order.
    cli.fails(
        1,
        "sake",
        "add",
        "SA1",
        "--stage",
        "nakazoe",
        "--rice-kg",
        "155",
        "--on",
        "2023-01-19",
    )
    # Each stage carries its declared share of the rice.
    cli.fails(
        2,
        "sake",
        "add",
        "SA1",
        "--stage",
        "hatsuzoe",
        "--rice-kg",
        "150",
        "--on",
        "2023-01-19",
    )
    cli.ok(
        "sake",
        "add",
        "SA1",
        "--stage",
        "hatsuzoe",
        "--rice-kg",
        "75",
        "--on",
        "2023-01-19",
    )
    # The odori rest: nakazoe waits two days after hatsuzoe.
    cli.fails(
        2,
        "sake",
        "add",
        "SA1",
        "--stage",
        "nakazoe",
        "--rice-kg",
        "155",
        "--on",
        "2023-01-20",
    )
    cli.ok(
        "sake",
        "add",
        "SA1",
        "--stage",
        "nakazoe",
        "--rice-kg",
        "155",
        "--on",
        "2023-01-21",
    )
    # Tomezoe closes the account exactly.
    cli.fails(
        2,
        "sake",
        "add",
        "SA1",
        "--stage",
        "tomezoe",
        "--rice-kg",
        "230",
        "--on",
        "2023-01-22",
    )
    built = cli.ok(
        "sake",
        "add",
        "SA1",
        "--stage",
        "tomezoe",
        "--rice-kg",
        "235",
        "--on",
        "2023-01-22",
    )["lot"]
    assert built["rice_in_mash_pct"] == 100
    # No fourth addition.
    cli.fails(
        1,
        "sake",
        "add",
        "SA1",
        "--stage",
        "tomezoe",
        "--rice-kg",
        "10",
        "--on",
        "2023-01-23",
    )


def test_press_gates(cli: Cli) -> None:
    start(cli)
    # An unbuilt mash cannot be pressed.
    cli.fails(
        1,
        "sake",
        "press",
        "SA1",
        "--method",
        "yabuta",
        "--volume-l",
        "1100",
        "--kasu-kg",
        "125",
        "--genshu-alcohol-pct",
        "18",
        "--on",
        "2023-02-15",
    )
    build(cli)
    # Too young for the grade, impossible yield, kasu out of band,
    # genshu out of band.
    press_fails(cli, **{"--on": "2023-01-20"})
    press_fails(cli, **{"--volume-l": "1600"})
    press_fails(cli, **{"--volume-l": "600"})
    press_fails(cli, **{"--kasu-kg": "250"})
    press_fails(cli, **{"--genshu-alcohol-pct": "13"})
    # Junmai forbids added alcohol outright.
    press_fails(cli, **{"--added-alcohol-l": "20"})
    pressed = press(cli)["lot"]
    assert pressed["press_method"] == "yabuta"


def test_aruten_cap(cli: Cli) -> None:
    start(cli, **{"--grade": "honjozo", "--seimaibuai-pct": "70"})
    build(cli)
    # Aruten alcohol is capped at a tenth of the rice weight:
    # 500 kg of rice allows 50 L.
    press_fails(cli, **{"--added-alcohol-l": "60"})
    pressed = press(cli, **{"--added-alcohol-l": "40"})["lot"]
    assert pressed["added_alcohol_l"] == "40"


def test_dilute_rules(cli: Cli) -> None:
    start(cli)
    build(cli)
    # Warimizu follows pressing.
    cli.fails(
        1,
        "sake",
        "dilute",
        "SA1",
        "--target-alcohol-pct",
        "15",
        "--on",
        "2023-02-10",
    )
    press(cli)
    # Drinking strength band, and dilution never raises alcohol.
    cli.fails(
        2,
        "sake",
        "dilute",
        "SA1",
        "--target-alcohol-pct",
        "10",
        "--on",
        "2023-02-20",
    )
    cli.fails(
        2,
        "sake",
        "dilute",
        "SA1",
        "--target-alcohol-pct",
        "18",
        "--on",
        "2023-02-20",
    )
    cli.ok(
        "sake",
        "dilute",
        "SA1",
        "--target-alcohol-pct",
        "15",
        "--on",
        "2023-02-20",
    )
    # Strength is decided once.
    cli.fails(
        1,
        "sake",
        "dilute",
        "SA1",
        "--target-alcohol-pct",
        "14",
        "--on",
        "2023-02-21",
    )


def test_finish_gates(cli: Cli) -> None:
    start(cli)
    build(cli)
    press(cli)
    cli.ok(
        "sake",
        "dilute",
        "SA1",
        "--target-alcohol-pct",
        "15",
        "--on",
        "2023-02-20",
    )
    # Alcohol drift, SMV outside the style band, acidity out of
    # band, and volume from nowhere.
    finish_fails(cli, **{"--alcohol-pct": "16"})
    finish_fails(cli, **{"--smv": "6"})
    finish_fails(cli, **{"--smv": "-5"})
    finish_fails(cli, **{"--acidity": "3"})
    finish_fails(cli, **{"--final-volume-l": "1400"})
    done = finish(cli)["lot"]
    assert done["status"] == "finished"
    cli.fails(1, "sake", "discard", "SA1", "--reason", "late")


def test_genshu_finish_and_hot_readings(cli: Cli) -> None:
    start(cli, **{"--grade": "daiginjo", "--seimaibuai-pct": "45", "--style": "dry"})
    build(cli)
    # Daiginjo moromi ferments cold; 13 C is flagged hot.
    read = cli.ok(
        "sake",
        "read",
        "SA1",
        "--temperature-c",
        "13",
        "--on",
        "2023-02-01",
    )["lot"]
    assert read["hot_readings"] == 1
    cli.fails(
        1,
        "sake",
        "read",
        "SA1",
        "--temperature-c",
        "9",
        "--on",
        "2023-02-01",
    )
    # Daiginjo needs its thirty days.
    press_fails(cli, **{"--on": "2023-01-25"})
    press(cli, **{"--method": "fune"})
    # Undiluted genshu finishes at genshu strength.
    done = finish(
        cli,
        **{
            "--pasteurisation": "nama",
            "--alcohol-pct": "18",
            "--smv": "5",
            "--final-volume-l": "1080",
        },
    )["lot"]
    assert done["status"] == "finished"
    assert done["pasteurisation"] == "nama"


def test_discard_list_kinds_report(cli: Cli) -> None:
    start(cli)
    start(
        cli,
        "SA2",
        **{"--vessel": "T2", "--grade": "futsu", "--seimaibuai-pct": "90"},
    )
    discarded = cli.ok("sake", "discard", "SA2", "--reason", "hiochi contamination")[
        "lot"
    ]
    assert discarded["status"] == "discarded"
    build(cli)
    press(cli)
    cli.ok(
        "sake",
        "dilute",
        "SA1",
        "--target-alcohol-pct",
        "15",
        "--on",
        "2023-02-20",
    )
    finish(cli)
    listed = cli.ok("sake", "list", "--grade", "junmai")["lots"]
    assert [lot["code"] for lot in listed] == ["SA1"]
    kinds = cli.ok("sake", "kinds")
    assert kinds["grades"]["daiginjo"]["seimaibuai_ceiling_pct"] == 50
    assert kinds["grades"]["junmai"]["added_alcohol_allowed"] is False
    assert kinds["stages"]["tomezoe"]["rice_share_pct"] == [40, 55]
    report = cli.ok("sake", "report", "--as-of", "2023-03-05")
    assert report["lots"] == 2
    assert report["finished"] == 1
    assert report["finished_by_grade"]["junmai"] == 1
    assert report["finished_volume_l"] == "1300"
