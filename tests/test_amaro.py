"""Amaro: style contracts, maceration, dilution arithmetic."""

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
        "--vintage": "2023",
        "--style": "digestivo",
        "--base": "grape-spirit",
        "--botanicals": "24",
        "--base-volume-l": "500",
        "--base-alcohol-pct": "40",
        "--on": "2023-09-01",
    }
    base.update(over)
    return base


def start(cli: Cli, code: str = "AM1", **over: str) -> dict[str, Any]:
    argv = ["amaro", "start", code]
    for key, value in flags(**over).items():
        argv += [key, value]
    return cli.ok(*argv)


def start_fails(cli: Cli, code: str, **over: str) -> None:
    argv = ["amaro", "start", code]
    for key, value in flags(**over).items():
        argv += [key, value]
    cli.fails(2, *argv)


def sweeten(cli: Cli, code: str = "AM1", **over: str) -> dict[str, Any]:
    base = {
        "--final-volume-l": "1000",
        "--sugar-g-l": "220",
        "--on": "2023-10-15",
    }
    base.update(over)
    argv = ["amaro", "sweeten", code]
    for key, value in base.items():
        argv += [key, value]
    return cli.ok(*argv)


def sweeten_fails(cli: Cli, code: str = "AM1", **over: str) -> None:
    base = {
        "--final-volume-l": "1000",
        "--sugar-g-l": "220",
        "--on": "2023-10-15",
    }
    base.update(over)
    argv = ["amaro", "sweeten", code]
    for key, value in base.items():
        argv += [key, value]
    cli.fails(2, *argv)


def finish(cli: Cli, code: str = "AM1", **over: str) -> dict[str, Any]:
    base = {
        "--alcohol-pct": "20.2",
        "--sugar-g-l": "215",
        "--bitterness": "30",
        "--final-volume-l": "980",
        "--on": "2023-12-01",
    }
    base.update(over)
    argv = ["amaro", "finish", code]
    for key, value in base.items():
        argv += [key, value]
    return cli.ok(*argv)


def finish_fails(cli: Cli, code: str = "AM1", **over: str) -> None:
    base = {
        "--alcohol-pct": "20.2",
        "--sugar-g-l": "215",
        "--bitterness": "30",
        "--final-volume-l": "980",
        "--on": "2023-12-01",
    }
    base.update(over)
    argv = ["amaro", "finish", code]
    for key, value in base.items():
        argv += [key, value]
    cli.fails(2, *argv)


def test_happy_path_digestivo(cli: Cli) -> None:
    lot = start(cli)["lot"]
    assert lot["status"] == "macerating"
    assert lot["predicted_alcohol_pct"] is None
    lot = cli.ok(
        "amaro",
        "read",
        "AM1",
        "--bitterness",
        "18",
        "--temperature-c",
        "19",
        "--colour",
        "7",
        "--on",
        "2023-09-20",
    )["lot"]
    assert lot["latest_bitterness"] == "18"
    lot = sweeten(cli)["lot"]
    assert lot["status"] == "resting"
    # Alcohol conserved: 500 L at 40% diluted to 1000 L is 20%.
    assert lot["predicted_alcohol_pct"] == "20"
    assert lot["days_macerating"] == 44
    lot = finish(cli)["lot"]
    assert lot["status"] == "finished"
    assert lot["days_resting"] == 47


def test_start_contracts(cli: Cli) -> None:
    start_fails(cli, "A1", **{"--vessel": "B1"})
    start_fails(cli, "A2", **{"--botanicals": "3"})
    start_fails(cli, "A3", **{"--botanicals": "80"})
    # Base must start stronger than the style may finish.
    start_fails(cli, "A4", **{"--base-alcohol-pct": "24"})
    start_fails(cli, "A5", **{"--base-volume-l": "1200"})
    start(cli, "A6")
    argv = ["amaro", "start", "A6"]
    for key, value in flags().items():
        argv += [key, value]
    cli.fails(1, *argv)


def test_fernet_is_strong_and_barely_sweet(cli: Cli) -> None:
    start(
        cli,
        "FE1",
        **{
            "--style": "fernet",
            "--base": "neutral-spirit",
            "--base-alcohol-pct": "70",
            "--base-volume-l": "600",
        },
    )
    # Sugar past the fernet band is refused at sweetening.
    sweeten_fails(
        cli,
        "FE1",
        **{"--final-volume-l": "1000", "--sugar-g-l": "120", "--on": "2023-11-01"},
    )
    lot = sweeten(
        cli,
        "FE1",
        **{"--final-volume-l": "1000", "--sugar-g-l": "30", "--on": "2023-11-01"},
    )["lot"]
    assert lot["predicted_alcohol_pct"] == "42"


def test_sweeten_gates(cli: Cli) -> None:
    start(cli)
    # Maceration calendar not earned.
    sweeten_fails(cli, **{"--on": "2023-09-20"})
    # Syrup only adds volume.
    sweeten_fails(cli, **{"--final-volume-l": "450"})
    # Sugar outside the style band.
    sweeten_fails(cli, **{"--sugar-g-l": "400"})
    # Dilution landing outside the alcohol band.
    sweeten_fails(cli, **{"--final-volume-l": "600"})
    lot = sweeten(cli, **{"--on": "2023-09-20", "--override": "house recipe"})["lot"]
    assert lot["status"] == "resting"
    cli.fails(
        1,
        "amaro",
        "sweeten",
        "AM1",
        "--final-volume-l",
        "1000",
        "--sugar-g-l",
        "220",
    )


def test_readings_flag_falls_and_heat(cli: Cli) -> None:
    start(cli)
    cli.fails(2, "amaro", "read", "AM1", "--on", "2023-09-10")
    cli.ok(
        "amaro",
        "read",
        "AM1",
        "--bitterness",
        "22",
        "--temperature-c",
        "20",
        "--on",
        "2023-09-15",
    )
    cli.fails(1, "amaro", "read", "AM1", "--bitterness", "22", "--on", "2023-09-15")
    lot = cli.ok(
        "amaro",
        "read",
        "AM1",
        "--bitterness",
        "19",
        "--temperature-c",
        "31",
        "--on",
        "2023-09-29",
    )["lot"]
    assert lot["bitterness_falls"] == 1
    assert lot["hot_readings"] == 1
    sweeten(cli)
    cli.fails(1, "amaro", "read", "AM1", "--bitterness", "25", "--on", "2023-10-20")


def test_finish_gates(cli: Cli) -> None:
    start(cli)
    cli.fails(
        1,
        "amaro",
        "finish",
        "AM1",
        "--alcohol-pct",
        "20",
        "--sugar-g-l",
        "220",
        "--bitterness",
        "30",
        "--final-volume-l",
        "980",
    )
    sweeten(cli)
    finish_fails(cli, **{"--on": "2023-11-01"})
    finish_fails(cli, **{"--alcohol-pct": "28"})
    # More than half a point from the dilution prediction.
    finish_fails(cli, **{"--alcohol-pct": "21"})
    finish_fails(cli, **{"--sugar-g-l": "90"})
    finish_fails(cli, **{"--bitterness": "12"})
    finish_fails(cli, **{"--final-volume-l": "1050"})
    finish_fails(cli, **{"--final-volume-l": "800"})
    lot = finish(cli, **{"--bitterness": "12", "--override": "gentle batch"})["lot"]
    assert lot["status"] == "finished"
    cli.fails(1, "amaro", "discard", "AM1", "--reason", "late")


def test_discard_list_kinds_report(cli: Cli) -> None:
    start(cli)
    start(
        cli,
        "AM2",
        **{"--vessel": "T2", "--style": "aperitivo", "--base-alcohol-pct": "30"},
    )
    sweeten(cli)
    finish(cli)
    lot = cli.ok("amaro", "discard", "AM2", "--reason", "corked")["lot"]
    assert lot["status"] == "discarded"
    lots = cli.ok("amaro", "list", "--style", "digestivo")["lots"]
    assert [entry["code"] for entry in lots] == ["AM1"]
    kinds = cli.ok("amaro", "kinds")
    assert kinds["styles"]["fernet"]["min_maceration_days"] == 45
    assert kinds["styles"]["aperitivo"]["alcohol_pct"] == ["11", "16"]
    report = cli.ok("amaro", "report", "--as-of", "2023-12-15")
    assert report["finished"] == 1
    assert report["finished_by_style"]["digestivo"] == 1
    assert report["finished_volume_l"] == "980"
