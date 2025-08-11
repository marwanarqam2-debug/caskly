"""Dealcoholisation: claim bands, method limits, label honesty."""

from __future__ import annotations

from typing import Any

import pytest
from helpers import Cli


@pytest.fixture()
def cli(tmp_path: Any, capsys: pytest.CaptureFixture[str]) -> Cli:
    c = Cli(tmp_path / "caskly.db", capsys)
    c.ok("init")
    c.ok(
        "lot",
        "add",
        "WHITE26",
        "--name",
        "Estate White",
        "--vintage",
        "2026",
        "--status",
        "ready",
        "--volume-l",
        "4000",
    )
    c.ok(
        "lot",
        "add",
        "MUST26",
        "--name",
        "Young Must",
        "--vintage",
        "2026",
        "--status",
        "must",
        "--volume-l",
        "1000",
    )
    return c


def start(cli: Cli, code: str = "RO1", **over: str) -> dict[str, Any]:
    flags = {
        "--lot": "WHITE26",
        "--method": "reverse_osmosis",
        "--claim": "alcohol_free",
        "--source-abv-pct": "12.5",
        "--target-abv-pct": "0.5",
        "--input-l": "2000",
        "--on": "2027-01-10",
    }
    flags.update(over)
    argv = ["dealcohol", "start", code]
    for key, value in flags.items():
        argv += [key, value]
    return cli.ok(*argv)


def test_happy_path_reverse_osmosis(cli: Cli) -> None:
    run = start(cli)["run"]
    assert run["status"] == "running"
    assert run["claim_holds_now"] is False
    passes = [
        ("10.2", "1920", "80"),
        ("7.9", "1850", "70"),
        ("5.6", "1780", "70"),
        ("3.4", "1720", "60"),
        ("1.4", "1670", "50"),
        ("0.4", "1630", "40"),
    ]
    for abv, volume, stream in passes:
        run = cli.ok(
            "dealcohol",
            "pass",
            "RO1",
            "--abv-after-pct",
            abv,
            "--volume-after-l",
            volume,
            "--stream-l",
            stream,
            "--on",
            "2027-01-20",
        )["run"]
    assert run["passes"] == 6
    assert run["points_removed"] == "12.1"
    assert run["reduction_pct"] == 96.8
    assert run["volume_loss_pct"] == 18.5
    # Ethanol out: 2000x12.5% - 1630x0.4% = 250 - 6.52 litres.
    assert run["ethanol_removed_l"] == "243.48"
    assert run["claim_holds_now"] is True
    finished = cli.ok(
        "dealcohol",
        "finish",
        "RO1",
        "--achieved-abv-pct",
        "0.45",
        "--label-abv-pct",
        "0.5",
        "--final-l",
        "1620",
        "--permeate-disposition",
        "distilled",
        "--on",
        "2027-02-01",
    )["run"]
    assert finished["status"] == "finished"
    assert finished["permeate_disposition"] == "distilled"


def test_start_claim_bands(cli: Cli) -> None:
    # A 2% target does not earn alcohol-free.
    err = cli.fails(
        2,
        "dealcohol",
        "start",
        "ROX",
        "--lot",
        "WHITE26",
        "--method",
        "reverse_osmosis",
        "--claim",
        "alcohol_free",
        "--source-abv-pct",
        "12.5",
        "--target-abv-pct",
        "2",
        "--input-l",
        "1000",
    )
    assert "does not earn" in err["message"]
    # Reduced-alcohol needs 30% under the source, not just under 8.5.
    cli.fails(
        2,
        "dealcohol",
        "start",
        "ROY",
        "--lot",
        "WHITE26",
        "--method",
        "vacuum_distillation",
        "--claim",
        "reduced_alcohol",
        "--source-abv-pct",
        "10",
        "--target-abv-pct",
        "8",
        "--input-l",
        "1000",
    )
    start(
        cli,
        "RED1",
        **{
            "--method": "vacuum_distillation",
            "--claim": "reduced_alcohol",
            "--source-abv-pct": "12",
            "--target-abv-pct": "8",
            "--input-l": "1000",
        },
    )
    # Must is not finished wine; input cannot exceed the lot.
    cli.fails(
        1,
        "dealcohol",
        "start",
        "ROZ",
        "--lot",
        "MUST26",
        "--method",
        "reverse_osmosis",
        "--claim",
        "partial",
        "--source-abv-pct",
        "12",
        "--target-abv-pct",
        "9",
        "--input-l",
        "500",
    )
    cli.fails(
        2,
        "dealcohol",
        "start",
        "ROW",
        "--lot",
        "WHITE26",
        "--method",
        "reverse_osmosis",
        "--claim",
        "partial",
        "--source-abv-pct",
        "12",
        "--target-abv-pct",
        "9",
        "--input-l",
        "9000",
    )


def test_pass_method_limits(cli: Cli) -> None:
    start(cli)
    # One RO pass cannot honestly take 3.5 points.
    cli.fails(
        2,
        "dealcohol",
        "pass",
        "RO1",
        "--abv-after-pct",
        "9",
        "--volume-after-l",
        "1920",
        "--stream-l",
        "80",
        "--on",
        "2027-01-20",
    )
    # Alcohol does not climb across a pass.
    cli.fails(
        2,
        "dealcohol",
        "pass",
        "RO1",
        "--abv-after-pct",
        "12.6",
        "--volume-after-l",
        "1920",
        "--stream-l",
        "80",
        "--on",
        "2027-01-20",
    )
    # Volume loss past the RO per-pass ceiling.
    cli.fails(
        2,
        "dealcohol",
        "pass",
        "RO1",
        "--abv-after-pct",
        "10.5",
        "--volume-after-l",
        "1600",
        "--stream-l",
        "400",
        "--on",
        "2027-01-20",
    )
    # The stream must account for the volume lost.
    cli.fails(
        2,
        "dealcohol",
        "pass",
        "RO1",
        "--abv-after-pct",
        "10.5",
        "--volume-after-l",
        "1900",
        "--stream-l",
        "10",
        "--on",
        "2027-01-20",
    )
    run = cli.ok(
        "dealcohol",
        "pass",
        "RO1",
        "--abv-after-pct",
        "10.5",
        "--volume-after-l",
        "1900",
        "--stream-l",
        "100",
        "--on",
        "2027-01-20",
    )["run"]
    assert run["current_abv_pct"] == "10.5"
    # Vacuum distillation may take what RO may not.
    start(
        cli,
        "VAC1",
        **{
            "--method": "vacuum_distillation",
            "--claim": "low_alcohol",
            "--target-abv-pct": "1",
            "--input-l": "1000",
        },
    )
    run = cli.ok(
        "dealcohol",
        "pass",
        "VAC1",
        "--abv-after-pct",
        "7",
        "--volume-after-l",
        "950",
        "--stream-l",
        "50",
        "--on",
        "2027-01-20",
    )["run"]
    assert run["points_removed"] == "5.5"


def test_finish_gates(cli: Cli) -> None:
    start(cli)
    # Nothing removed yet.
    cli.fails(
        1,
        "dealcohol",
        "finish",
        "RO1",
        "--achieved-abv-pct",
        "0.5",
        "--label-abv-pct",
        "0.5",
        "--final-l",
        "2000",
        "--permeate-disposition",
        "discarded",
        "--on",
        "2027-02-01",
    )
    for abv, volume, stream in (
        ("10.2", "1920", "80"),
        ("7.9", "1850", "70"),
        ("5.6", "1780", "70"),
        ("3.4", "1720", "60"),
        ("1.4", "1670", "50"),
    ):
        cli.ok(
            "dealcohol",
            "pass",
            "RO1",
            "--abv-after-pct",
            abv,
            "--volume-after-l",
            volume,
            "--stream-l",
            stream,
            "--on",
            "2027-01-20",
        )
    base = [
        "dealcohol",
        "finish",
        "RO1",
        "--achieved-abv-pct",
        "1.4",
        "--label-abv-pct",
        "1.4",
        "--final-l",
        "1660",
        "--permeate-disposition",
        "distilled",
        "--on",
        "2027-02-01",
    ]
    # 1.4% does not earn alcohol-free; label drift; achieved drift;
    # permeate unaccounted for.
    cli.fails(2, *base)
    cli.fails(2, *base[:6], "0.5", *base[7:], "--override", "sold as low-alcohol")
    cli.fails(2, *base[:4], "0.9", *base[5:], "--override", "sold as low-alcohol")
    cli.fails(2, *base[:9], "--on", "2027-02-01", "--override", "sold as low-alcohol")
    finished = cli.ok(
        *base,
        "--override",
        "sold as low-alcohol, claim dropped",
    )["run"]
    assert finished["status"] == "finished"
    assert finished["claim_holds_now"] is False


def test_spinning_cone_aroma_and_listing(cli: Cli) -> None:
    start(
        cli,
        "CONE1",
        **{
            "--method": "spinning_cone",
            "--claim": "low_alcohol",
            "--target-abv-pct": "1",
            "--input-l": "1000",
        },
    )
    for abv, volume, stream in (
        ("8", "940", "60"),
        ("4", "900", "40"),
        ("0.9", "870", "30"),
    ):
        cli.ok(
            "dealcohol",
            "pass",
            "CONE1",
            "--abv-after-pct",
            abv,
            "--volume-after-l",
            volume,
            "--stream-l",
            stream,
            "--on",
            "2027-01-20",
        )
    base = [
        "dealcohol",
        "finish",
        "CONE1",
        "--achieved-abv-pct",
        "0.9",
        "--label-abv-pct",
        "1",
        "--final-l",
        "865",
        "--on",
        "2027-02-01",
    ]
    cli.fails(2, *base)  # aroma recovery unrecorded
    cli.fails(2, *base, "--aroma-recovery-pct", "30")
    finished = cli.ok(*base, "--aroma-recovery-pct", "72")["run"]
    assert finished["aroma_recovery_pct"] == 72
    kinds = cli.ok("dealcohol", "kinds")
    assert kinds["claims"]["alcohol_free"] == "0.5"
    assert kinds["claims"]["low_alcohol"] == "1.2"
    listed = cli.ok("dealcohol", "list", "--method", "spinning_cone")["runs"]
    assert [run["code"] for run in listed] == ["CONE1"]
    report = cli.ok("dealcohol", "report", "--as-of", "2027-02-02")
    assert report["finished_by_claim"]["low_alcohol"] == 1
    assert report["finished_by_method"]["spinning_cone"] == 1
    cli.fails(1, "dealcohol", "discard", "CONE1", "--reason", "too late")
