"""Verjus: unripe ceilings, acid floors, settling, pasteurisation."""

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
        "--block": "NORTH",
        "--variety": "Chardonnay",
        "--vessel": "T1",
        "--vintage": "2026",
        "--colour": "white",
        "--fruit-mass-kg": "1000",
        "--pressed-volume-l": "550",
        "--harvest-brix": "11",
        "--acidity-g-l": "24",
        "--ph": "2.9",
        "--on": "2026-08-10",
    }
    base.update(over)
    return base


def start(cli: Cli, code: str = "VJ1", **over: str) -> dict[str, Any]:
    argv = ["verjus", "start", code]
    for key, value in flags(**over).items():
        argv += [key, value]
    return cli.ok(*argv)


def start_fails(cli: Cli, code: str, **over: str) -> None:
    argv = ["verjus", "start", code]
    for key, value in flags(**over).items():
        argv += [key, value]
    cli.fails(2, *argv)


def finish_flags(**over: str) -> dict[str, str]:
    base = {
        "--acidity-g-l": "22",
        "--ph": "3",
        "--brix": "11",
        "--va-g-l": "0.1",
        "--final-volume-l": "520",
        "--on": "2026-09-01",
    }
    base.update(over)
    return base


def finish(cli: Cli, code: str = "VJ1", **over: str) -> dict[str, Any]:
    argv = ["verjus", "finish", code]
    for key, value in finish_flags(**over).items():
        argv += [key, value]
    return cli.ok(*argv)


def finish_fails(cli: Cli, code: str = "VJ1", **over: str) -> None:
    argv = ["verjus", "finish", code]
    for key, value in finish_flags(**over).items():
        argv += [key, value]
    cli.fails(2, *argv)


def pasteurise(cli: Cli, code: str = "VJ1", **over: str) -> dict[str, Any]:
    base = {
        "--temperature-c": "78",
        "--hold-minutes": "10",
        "--on": "2026-08-26",
    }
    base.update(over)
    argv = ["verjus", "pasteurise", code]
    for key, value in base.items():
        argv += [key, value]
    return cli.ok(*argv)


def test_happy_path_white(cli: Cli) -> None:
    lot = start(cli)["lot"]
    assert lot["status"] == "settling"
    # 550 L from a tonne of unripe fruit.
    assert lot["yield_l_per_tonne"] == 550
    assert lot["pasteurised"] is False
    assert lot["min_days"] == 14
    cli.ok(
        "verjus",
        "read",
        "VJ1",
        "--acidity-g-l",
        "23",
        "--ph",
        "2.95",
        "--volume-l",
        "545",
        "--on",
        "2026-08-20",
    )
    lot = pasteurise(cli)["lot"]
    assert lot["pasteurised"] is True
    assert lot["pasteurised_on"] == "2026-08-26"
    lot = finish(cli)["lot"]
    assert lot["status"] == "finished"
    assert lot["days_settling"] == 22
    assert lot["final_acidity_g_l"] == "22"
    assert lot["calendar_earned"] is True


def test_unripe_ceilings_and_acid_floors(cli: Cli) -> None:
    # Riper fruit is wine must, not verjus.
    start_fails(cli, "X1", **{"--harvest-brix": "18"})
    # Green water is not verjus either.
    start_fails(cli, "X2", **{"--harvest-brix": "4"})
    # Acid floor and pH band.
    start_fails(cli, "X3", **{"--acidity-g-l": "12"})
    start_fails(cli, "X4", **{"--ph": "3.6"})
    start_fails(cli, "X5", **{"--ph": "2.1"})
    # Colour follows the fruit.
    start_fails(cli, "X6", **{"--colour": "red"})
    # A bin does not settle verjus.
    start_fails(cli, "X7", **{"--vessel": "BIN1"})
    lot = start(
        cli,
        "VJ2",
        **{"--variety": "Cabernet Sauvignon", "--colour": "rose", "--vessel": "T2"},
    )["lot"]
    assert lot["colour"] == "rose"
    kinds = cli.ok("verjus", "kinds")
    assert kinds["harvest_brix"] == ["6", "14"]
    assert kinds["acidity_floor_g_l"] == "18"
    assert kinds["yield_l_per_tonne"] == [350, 650]
    assert kinds["pasteurisation_c"] == ["72", "85"]


def test_press_yield_and_capacity(cli: Cli) -> None:
    # Ripe-fruit yield from unripe fruit does not add up.
    start_fails(cli, "X1", **{"--pressed-volume-l": "800"})
    # The press never really closed.
    start_fails(cli, "X2", **{"--pressed-volume-l": "250"})
    # Yield in band, juice past the vessel.
    start_fails(
        cli,
        "X3",
        **{"--fruit-mass-kg": "2000", "--pressed-volume-l": "1200"},
    )
    start(cli)
    argv = ["verjus", "start", "VJ1"]
    for key, value in flags().items():
        argv += [key, value]
    cli.fails(1, *argv)


def test_pasteurisation_rules(cli: Cli) -> None:
    start(cli)
    # Before the settling calendar it cooks the sediment in.
    cli.fails(
        2,
        "verjus",
        "pasteurise",
        "VJ1",
        "--temperature-c",
        "78",
        "--hold-minutes",
        "10",
        "--on",
        "2026-08-15",
    )
    # Too cool to stabilise, too hot for freshness, hold too short.
    cli.fails(
        2,
        "verjus",
        "pasteurise",
        "VJ1",
        "--temperature-c",
        "60",
        "--hold-minutes",
        "10",
        "--on",
        "2026-08-26",
    )
    cli.fails(
        2,
        "verjus",
        "pasteurise",
        "VJ1",
        "--temperature-c",
        "95",
        "--hold-minutes",
        "10",
        "--on",
        "2026-08-26",
    )
    cli.fails(
        2,
        "verjus",
        "pasteurise",
        "VJ1",
        "--temperature-c",
        "78",
        "--hold-minutes",
        "1",
        "--on",
        "2026-08-26",
    )
    pasteurise(cli)
    # A second pass dulls what the first saved.
    cli.fails(
        1,
        "verjus",
        "pasteurise",
        "VJ1",
        "--temperature-c",
        "78",
        "--hold-minutes",
        "10",
        "--on",
        "2026-08-28",
    )


def test_finish_gates(cli: Cli) -> None:
    start(cli)
    # Calendar first, then the missing pasteurisation.
    finish_fails(cli, **{"--on": "2026-08-18"})
    finish_fails(cli)
    pasteurise(cli)
    # Faded acid, risen pH, sweet juice, fermented juice, volume.
    finish_fails(cli, **{"--acidity-g-l": "14"})
    finish_fails(cli, **{"--ph": "3.5"})
    finish_fails(cli, **{"--brix": "16"})
    finish_fails(cli, **{"--va-g-l": "0.8"})
    finish_fails(cli, **{"--final-volume-l": "600"})
    # Past the settling ceiling.
    finish_fails(cli, **{"--on": "2026-12-01"})
    lot = finish(
        cli,
        **{
            "--acidity-g-l": "14",
            "--override": "blended into dressing stock, recorded",
        },
    )["lot"]
    assert lot["status"] == "finished"
    cli.fails(1, "verjus", "discard", "VJ1", "--reason", "too late")
    cli.fails(1, "verjus", "read", "VJ1", "--ph", "3", "--on", "2026-09-05")
    cli.fails(
        1,
        "verjus",
        "pasteurise",
        "VJ1",
        "--temperature-c",
        "78",
        "--hold-minutes",
        "10",
        "--on",
        "2026-09-05",
    )


def test_reading_flags_and_duplicates(cli: Cli) -> None:
    start(cli)
    cli.fails(2, "verjus", "read", "VJ1", "--on", "2026-08-12")
    cli.fails(2, "verjus", "read", "VJ1", "--ph", "2.9", "--on", "2026-08-09")
    cli.ok("verjus", "read", "VJ1", "--acidity-g-l", "23", "--on", "2026-08-12")
    cli.fails(1, "verjus", "read", "VJ1", "--acidity-g-l", "22.5", "--on", "2026-08-12")
    lot = cli.ok(
        "verjus",
        "read",
        "VJ1",
        "--acidity-g-l",
        "16",
        "--ph",
        "3.4",
        "--temperature-c",
        "27",
        "--on",
        "2026-08-20",
    )["lot"]
    assert lot["acid_fading_readings"] == 1
    assert lot["ph_rising_readings"] == 1
    assert lot["hot_readings"] == 1
    assert lot["latest_acidity_g_l"] == "16"
    assert lot["latest_ph"] == "3.4"


def test_list_report_and_discard(cli: Cli) -> None:
    start(cli)
    start(
        cli,
        "VJ2",
        **{"--variety": "Cabernet Sauvignon", "--colour": "red", "--vessel": "T2"},
    )
    pasteurise(cli)
    finish(cli)
    lots = cli.ok("verjus", "list", "--status", "settling")["lots"]
    assert [lot["code"] for lot in lots] == ["VJ2"]
    lots = cli.ok("verjus", "list", "--colour", "white")["lots"]
    assert [lot["code"] for lot in lots] == ["VJ1"]
    report = cli.ok("verjus", "report", "--as-of", "2026-09-01")
    assert report["lots"] == 2
    assert report["finished"] == 1
    assert report["finished_by_colour"]["white"] == 1
    assert report["finished_volume_l"] == "520"
    assert [lot["code"] for lot in report["awaiting_pasteurisation"]] == ["VJ2"]
    assert report["ready_to_finish"] == []
    lot = cli.ok("verjus", "discard", "VJ2", "--reason", "fermented")["lot"]
    assert lot["status"] == "discarded"
    cli.fails(1, "verjus", "discard", "VJ2", "--reason", "again")
