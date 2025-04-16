"""Cold soak: molecular SO2, cold band, warming to inoculation."""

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
    c.ok("vessel", "add", "B1", "--kind", "barrel", "--capacity-l", "1000")
    return c


def flags(**over: str) -> dict[str, str]:
    base = {
        "--vessel": "T1",
        "--vintage": "2026",
        "--purpose": "colour",
        "--must-volume-l": "800",
        "--temperature-c": "8",
        "--free-so2-mg-l": "40",
        "--ph": "3.5",
        "--brix": "24",
        "--on": "2026-09-01",
    }
    base.update(over)
    return base


def start(cli: Cli, code: str = "CS1", **over: str) -> dict[str, Any]:
    argv = ["coldsoak", "start", code]
    for key, value in flags(**over).items():
        argv += [key, value]
    return cli.ok(*argv)


def start_fails(cli: Cli, code: str, **over: str) -> None:
    argv = ["coldsoak", "start", code]
    for key, value in flags(**over).items():
        argv += [key, value]
    cli.fails(2, *argv)


def readings(cli: Cli, code: str = "CS1") -> None:
    cli.ok(
        "coldsoak",
        "read",
        code,
        "--temperature-c",
        "8",
        "--anthocyanin-mg-l",
        "200",
        "--on",
        "2026-09-02",
    )
    cli.ok(
        "coldsoak",
        "read",
        code,
        "--temperature-c",
        "9",
        "--anthocyanin-mg-l",
        "320",
        "--va-g-l",
        "0.3",
        "--on",
        "2026-09-05",
    )


def inoculate(cli: Cli, code: str = "CS1", **over: str) -> dict[str, Any]:
    base = {
        "--temperature-c": "19",
        "--yeast": "rc212",
        "--on": "2026-09-06",
    }
    base.update(over)
    argv = ["coldsoak", "inoculate", code]
    for key, value in base.items():
        argv += [key, value]
    return cli.ok(*argv)


def inoculate_fails(cli: Cli, code: str = "CS1", **over: str) -> None:
    base = {
        "--temperature-c": "19",
        "--yeast": "rc212",
        "--on": "2026-09-06",
    }
    base.update(over)
    argv = ["coldsoak", "inoculate", code]
    for key, value in base.items():
        argv += [key, value]
    cli.fails(2, *argv)


def finish(cli: Cli, code: str = "CS1", **over: str) -> dict[str, Any]:
    base = {
        "--brix": "21",
        "--va-g-l": "0.4",
        "--final-volume-l": "790",
        "--on": "2026-09-08",
    }
    base.update(over)
    argv = ["coldsoak", "finish", code]
    for key, value in base.items():
        argv += [key, value]
    return cli.ok(*argv)


def finish_fails(cli: Cli, code: str = "CS1", **over: str) -> None:
    base = {
        "--brix": "21",
        "--va-g-l": "0.4",
        "--final-volume-l": "790",
        "--on": "2026-09-08",
    }
    base.update(over)
    argv = ["coldsoak", "finish", code]
    for key, value in base.items():
        argv += [key, value]
    cli.fails(2, *argv)


def test_happy_path_colour(cli: Cli) -> None:
    lot = start(cli)["lot"]
    assert lot["status"] == "soaking"
    # 40 mg/L free at pH 3.5 is about 0.8 mg/L molecular.
    assert lot["molecular_so2_mg_l"] == "0.8"
    readings(cli)
    lot = inoculate(cli)["lot"]
    assert lot["status"] == "inoculated"
    assert lot["days_soaking"] == 5
    assert lot["anthocyanin_gain_pct"] == 60
    lot = finish(cli)["lot"]
    assert lot["status"] == "finished"
    assert lot["days_since_inoculated"] == 2


def test_start_contracts(cli: Cli) -> None:
    start_fails(cli, "C1", **{"--vessel": "B1"})
    start_fails(cli, "C2", **{"--temperature-c": "15"})
    start_fails(cli, "C3", **{"--must-volume-l": "1200"})
    # Same dose, high pH: the molecular fraction collapses.
    start_fails(cli, "C4", **{"--free-so2-mg-l": "20", "--ph": "3.9"})
    # Heavy dose at low pH overshoots the molecular band.
    start_fails(cli, "C5", **{"--free-so2-mg-l": "60", "--ph": "3.1"})
    start(cli, "C6")
    argv = ["coldsoak", "start", "C6"]
    for key, value in flags().items():
        argv += [key, value]
    cli.fails(1, *argv)


def test_inoculate_gates(cli: Cli) -> None:
    start(cli)
    # No readings: an unmonitored must.
    inoculate_fails(cli)
    readings(cli)
    # Colour calendar not yet earned.
    inoculate_fails(cli, **{"--on": "2026-09-03"})
    # Pitched cold.
    inoculate_fails(cli, **{"--temperature-c": "13"})
    lot = inoculate(cli)["lot"]
    assert lot["status"] == "inoculated"
    cli.fails(
        1,
        "coldsoak",
        "inoculate",
        "CS1",
        "--temperature-c",
        "19",
        "--yeast",
        "rc212",
    )


def test_warm_and_acetic_soak_needs_override(cli: Cli) -> None:
    start(cli)
    cli.ok(
        "coldsoak",
        "read",
        "CS1",
        "--temperature-c",
        "16",
        "--anthocyanin-mg-l",
        "200",
        "--on",
        "2026-09-02",
    )
    lot = cli.ok(
        "coldsoak",
        "read",
        "CS1",
        "--temperature-c",
        "17",
        "--anthocyanin-mg-l",
        "320",
        "--va-g-l",
        "0.8",
        "--on",
        "2026-09-05",
    )["lot"]
    assert lot["warm_readings"] == 2
    inoculate_fails(cli)
    lot = inoculate(cli, **{"--override": "jacket failed, pitched anyway"})["lot"]
    assert lot["status"] == "inoculated"


def test_colour_must_be_gained(cli: Cli) -> None:
    start(cli)
    cli.ok(
        "coldsoak",
        "read",
        "CS1",
        "--anthocyanin-mg-l",
        "300",
        "--on",
        "2026-09-02",
    )
    cli.ok(
        "coldsoak",
        "read",
        "CS1",
        "--anthocyanin-mg-l",
        "310",
        "--on",
        "2026-09-05",
    )
    inoculate_fails(cli)


def test_aroma_soak_is_shorter(cli: Cli) -> None:
    start(cli, "AR1", **{"--vessel": "T2", "--purpose": "aroma"})
    cli.ok("coldsoak", "read", "AR1", "--temperature-c", "7", "--on", "2026-09-02")
    lot = inoculate(cli, "AR1", **{"--on": "2026-09-03", "--yeast": "qa23"})["lot"]
    assert lot["status"] == "inoculated"
    assert lot["days_soaking"] == 2


def test_finish_gates(cli: Cli) -> None:
    start(cli)
    cli.fails(
        1,
        "coldsoak",
        "finish",
        "CS1",
        "--brix",
        "21",
        "--va-g-l",
        "0.4",
        "--final-volume-l",
        "790",
    )
    readings(cli)
    inoculate(cli)
    # Yeast has barely eaten.
    finish_fails(cli, **{"--brix": "23.5"})
    # Handover window missed.
    finish_fails(cli, **{"--on": "2026-09-20"})
    finish_fails(cli, **{"--va-g-l": "1.2"})
    finish_fails(cli, **{"--final-volume-l": "850"})
    finish_fails(cli, **{"--final-volume-l": "700"})
    lot = finish(cli, **{"--va-g-l": "1.2", "--override": "watch closely"})["lot"]
    assert lot["status"] == "finished"
    cli.fails(1, "coldsoak", "discard", "CS1", "--reason", "late")


def test_readings_and_discard(cli: Cli) -> None:
    start(cli)
    cli.fails(2, "coldsoak", "read", "CS1", "--on", "2026-09-02")
    cli.ok("coldsoak", "read", "CS1", "--temperature-c", "8", "--on", "2026-09-02")
    cli.fails(
        1, "coldsoak", "read", "CS1", "--temperature-c", "8", "--on", "2026-09-02"
    )
    lot = cli.ok("coldsoak", "discard", "CS1", "--reason", "wild ferment")["lot"]
    assert lot["status"] == "discarded"
    cli.fails(
        1, "coldsoak", "read", "CS1", "--temperature-c", "8", "--on", "2026-09-03"
    )


def test_list_kinds_report(cli: Cli) -> None:
    start(cli)
    start(cli, "AR1", **{"--vessel": "T2", "--purpose": "aroma"})
    readings(cli)
    inoculate(cli)
    finish(cli)
    lots = cli.ok("coldsoak", "list", "--purpose", "aroma")["lots"]
    assert [entry["code"] for entry in lots] == ["AR1"]
    kinds = cli.ok("coldsoak", "kinds")
    assert kinds["purposes"]["colour"]["soak_days"] == [3, 10]
    assert kinds["molecular_so2_mg_l"] == ["0.4", "1"]
    report = cli.ok("coldsoak", "report", "--as-of", "2026-09-10")
    assert report["finished"] == 1
    assert report["finished_by_purpose"]["colour"] == 1
    assert report["finished_volume_l"] == "790"
