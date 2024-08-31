"""Mistelle: mutage blend arithmetic, spirit pairing, calendar."""

from __future__ import annotations

from typing import Any

import pytest
from helpers import Cli


@pytest.fixture()
def cli(tmp_path: Any, capsys: pytest.CaptureFixture[str]) -> Cli:
    c = Cli(tmp_path / "caskly.db", capsys)
    c.seed_vineyard()
    c.ok("vessel", "add", "B1", "--kind", "barrel", "--capacity-l", "600")
    c.ok("vessel", "add", "B2", "--kind", "barrel", "--capacity-l", "600")
    return c


def start(cli: Cli, code: str = "PI1", **over: str) -> dict[str, Any]:
    flags = {
        "--block": "NORTH",
        "--variety": "Chardonnay",
        "--vessel": "B1",
        "--vintage": "2023",
        "--style": "pineau",
        "--must-volume-l": "350",
        "--must-brix": "22",
        "--spirit-kind": "cognac",
        "--spirit-volume-l": "150",
        "--spirit-abv-pct": "70",
        "--on": "2023-09-15",
    }
    flags.update(over)
    argv = ["mistelle", "start", code]
    for key, value in flags.items():
        argv += [key, value]
    return cli.ok(*argv)


def test_happy_path_pineau(cli: Cli) -> None:
    lot = start(cli)["lot"]
    assert lot["status"] == "ageing"
    assert lot["blend_volume_l"] == "500"
    assert lot["spirit_share_pct"] == "30"
    assert lot["predicted_abv_pct"] == "21"
    assert lot["predicted_rs_g_l"] == "154"
    assert lot["min_months"] == 12
    cli.ok(
        "mistelle",
        "read",
        "PI1",
        "--abv-pct",
        "20.8",
        "--residual-sugar-g-l",
        "152",
        "--va-g-l",
        "0.3",
        "--volume-l",
        "495",
        "--on",
        "2024-03-01",
    )
    lot = cli.ok(
        "mistelle",
        "finish",
        "PI1",
        "--final-abv-pct",
        "20.5",
        "--residual-sugar-g-l",
        "150",
        "--va-g-l",
        "0.35",
        "--final-volume-l",
        "490",
        "--on",
        "2024-10-01",
    )["lot"]
    assert lot["status"] == "finished"
    assert lot["months_ageing"] == 12


def test_spirit_pairing_and_floors(cli: Cli) -> None:
    # pineau muted with armagnac has no name
    cli.fails(
        2,
        "mistelle",
        "start",
        "X1",
        "--block",
        "NORTH",
        "--variety",
        "Chardonnay",
        "--vessel",
        "B1",
        "--vintage",
        "2023",
        "--style",
        "pineau",
        "--must-volume-l",
        "350",
        "--must-brix",
        "22",
        "--spirit-kind",
        "armagnac",
        "--spirit-volume-l",
        "150",
        "--spirit-abv-pct",
        "70",
    )
    # thin must
    cli.fails(
        2,
        "mistelle",
        "start",
        "X2",
        "--block",
        "NORTH",
        "--variety",
        "Chardonnay",
        "--vessel",
        "B1",
        "--vintage",
        "2023",
        "--style",
        "pineau",
        "--must-volume-l",
        "350",
        "--must-brix",
        "18",
        "--spirit-kind",
        "cognac",
        "--spirit-volume-l",
        "150",
        "--spirit-abv-pct",
        "70",
    )
    # weak spirit cannot mute
    cli.fails(
        2,
        "mistelle",
        "start",
        "X3",
        "--block",
        "NORTH",
        "--variety",
        "Chardonnay",
        "--vessel",
        "B1",
        "--vintage",
        "2023",
        "--style",
        "pineau",
        "--must-volume-l",
        "350",
        "--must-brix",
        "22",
        "--spirit-kind",
        "cognac",
        "--spirit-volume-l",
        "150",
        "--spirit-abv-pct",
        "40",
    )
    start(cli)
    cli.fails(
        1,
        "mistelle",
        "start",
        "PI1",
        "--block",
        "NORTH",
        "--variety",
        "Chardonnay",
        "--vessel",
        "B1",
        "--vintage",
        "2023",
        "--style",
        "pineau",
        "--must-volume-l",
        "350",
        "--must-brix",
        "22",
        "--spirit-kind",
        "cognac",
        "--spirit-volume-l",
        "150",
        "--spirit-abv-pct",
        "70",
    )


def test_blend_arithmetic_gates(cli: Cli) -> None:
    # spirit share too small: must could still ferment
    cli.fails(
        2,
        "mistelle",
        "start",
        "X1",
        "--block",
        "NORTH",
        "--variety",
        "Chardonnay",
        "--vessel",
        "B1",
        "--vintage",
        "2023",
        "--style",
        "pineau",
        "--must-volume-l",
        "450",
        "--must-brix",
        "22",
        "--spirit-kind",
        "cognac",
        "--spirit-volume-l",
        "50",
        "--spirit-abv-pct",
        "70",
    )
    # predicted alcohol under the band
    cli.fails(
        2,
        "mistelle",
        "start",
        "X2",
        "--block",
        "NORTH",
        "--variety",
        "Chardonnay",
        "--vessel",
        "B1",
        "--vintage",
        "2023",
        "--style",
        "pineau",
        "--must-volume-l",
        "400",
        "--must-brix",
        "22",
        "--spirit-kind",
        "cognac",
        "--spirit-volume-l",
        "100",
        "--spirit-abv-pct",
        "60",
    )
    # predicted sugar past the band: very ripe must, small share
    cli.fails(
        2,
        "mistelle",
        "start",
        "X3",
        "--block",
        "NORTH",
        "--variety",
        "Chardonnay",
        "--vessel",
        "B1",
        "--vintage",
        "2023",
        "--style",
        "floc",
        "--must-volume-l",
        "400",
        "--must-brix",
        "26",
        "--spirit-kind",
        "armagnac",
        "--spirit-volume-l",
        "100",
        "--spirit-abv-pct",
        "85",
    )
    # blend does not fit the vessel
    cli.fails(
        2,
        "mistelle",
        "start",
        "X4",
        "--block",
        "NORTH",
        "--variety",
        "Chardonnay",
        "--vessel",
        "B1",
        "--vintage",
        "2023",
        "--style",
        "pineau",
        "--must-volume-l",
        "500",
        "--must-brix",
        "22",
        "--spirit-kind",
        "cognac",
        "--spirit-volume-l",
        "200",
        "--spirit-abv-pct",
        "60",
    )


def test_floc_and_ratafia(cli: Cli) -> None:
    lot = start(
        cli,
        "FL1",
        **{
            "--style": "floc",
            "--must-volume-l": "375",
            "--must-brix": "21",
            "--spirit-kind": "armagnac",
            "--spirit-volume-l": "125",
            "--spirit-abv-pct": "68",
        },
    )["lot"]
    assert lot["predicted_abv_pct"] == "17"
    assert lot["min_months"] == 6
    kinds = cli.ok("mistelle", "kinds")
    assert kinds["styles"]["ratafia"]["spirits"] == ["marc", "grape_spirit"]
    assert kinds["styles"]["pineau"]["min_months"] == 12


def test_finish_gates(cli: Cli) -> None:
    start(cli)
    # calendar not earned
    cli.fails(
        2,
        "mistelle",
        "finish",
        "PI1",
        "--final-abv-pct",
        "20.5",
        "--residual-sugar-g-l",
        "150",
        "--va-g-l",
        "0.3",
        "--final-volume-l",
        "490",
        "--on",
        "2024-03-01",
    )
    # alcohol drifted too far from the mutage prediction (21)
    cli.fails(
        2,
        "mistelle",
        "finish",
        "PI1",
        "--final-abv-pct",
        "18",
        "--residual-sugar-g-l",
        "150",
        "--va-g-l",
        "0.3",
        "--final-volume-l",
        "490",
        "--on",
        "2024-10-01",
    )
    # VA past ceiling
    cli.fails(
        2,
        "mistelle",
        "finish",
        "PI1",
        "--final-abv-pct",
        "20.5",
        "--residual-sugar-g-l",
        "150",
        "--va-g-l",
        "1.1",
        "--final-volume-l",
        "490",
        "--on",
        "2024-10-01",
    )
    # final volume past the blend
    cli.fails(
        2,
        "mistelle",
        "finish",
        "PI1",
        "--final-abv-pct",
        "20.5",
        "--residual-sugar-g-l",
        "150",
        "--va-g-l",
        "0.3",
        "--final-volume-l",
        "520",
        "--on",
        "2024-10-01",
    )
    lot = cli.ok(
        "mistelle",
        "finish",
        "PI1",
        "--final-abv-pct",
        "18",
        "--residual-sugar-g-l",
        "150",
        "--va-g-l",
        "0.3",
        "--final-volume-l",
        "490",
        "--override",
        "barrel topped with must, recorded",
        "--on",
        "2024-10-01",
    )["lot"]
    assert lot["status"] == "finished"
    cli.fails(1, "mistelle", "discard", "PI1", "--reason", "too late")
    cli.fails(
        1,
        "mistelle",
        "read",
        "PI1",
        "--abv-pct",
        "20",
        "--on",
        "2024-11-01",
    )


def test_reading_flags_and_report(cli: Cli) -> None:
    start(cli)
    cli.fails(2, "mistelle", "read", "PI1", "--on", "2023-10-01")
    cli.fails(
        2,
        "mistelle",
        "read",
        "PI1",
        "--abv-pct",
        "21",
        "--on",
        "2023-09-01",
    )
    lot = cli.ok(
        "mistelle",
        "read",
        "PI1",
        "--va-g-l",
        "0.95",
        "--temperature-c",
        "26",
        "--on",
        "2024-06-01",
    )["lot"]
    assert lot["acetic_readings"] == 1
    assert lot["hot_readings"] == 1
    report = cli.ok("mistelle", "report", "--as-of", "2024-10-01")
    assert report["ageing"] == 1
    assert len(report["calendar_earned"]) == 1
    lots = cli.ok("mistelle", "list", "--style", "pineau")["lots"]
    assert len(lots) == 1
    lot = cli.ok("mistelle", "discard", "PI1", "--reason", "refermented")["lot"]
    assert lot["status"] == "discarded"
