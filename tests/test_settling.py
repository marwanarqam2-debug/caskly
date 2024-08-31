"""Settling: method bands, enzyme cap, racking judgement, lees share."""

from __future__ import annotations

from typing import Any

import pytest
from helpers import Cli

from caskly.settling import enzyme_grams, ntu_reduction_pct


@pytest.fixture()
def cli(tmp_path: Any, capsys: pytest.CaptureFixture[str]) -> Cli:
    c = Cli(tmp_path / "caskly.db", capsys)
    c.ok("init")
    c.ok("vessel", "add", "T1", "--kind", "tank", "--capacity-l", "5000")
    c.ok(
        "lot",
        "add",
        "L26-RIE",
        "--name",
        "Riesling",
        "--vintage",
        "2023",
        "--style",
        "white",
        "--vessel",
        "T1",
        "--volume-l",
        "4000",
        "--started-on",
        "2023-09-20",
    )
    return c


def run(
    cli: Cli,
    code: str = "S1",
    method: str = "static",
    temp: str = "8",
    ntu: str = "800",
    enzyme: str | None = "2.0",
    lot: str = "L26-RIE",
) -> dict[str, Any]:
    argv = [
        "settling",
        "run",
        code,
        "--lot",
        lot,
        "--method",
        method,
        "--temp-c",
        temp,
        "--initial-ntu",
        ntu,
        "--on",
        "2023-09-21",
    ]
    if enzyme is not None:
        argv += ["--enzyme-g-per-hl", enzyme]
    return cli.ok(*argv)["run"]


def test_arithmetic_helpers() -> None:
    assert ntu_reduction_pct(800, 200) == 75.0
    assert ntu_reduction_pct(0, 0) == 0.0
    # 4000 L = 40 hL at 2.0 g/hL is 80 g.
    assert enzyme_grams(4_000_000, 20) == "80"
    assert enzyme_grams(1_500_000, 15) == "22.5"


def test_static_run_and_rack(cli: Cli) -> None:
    view = run(cli)
    assert view["status"] == "settling"
    assert view["enzyme_total_g"] == "80"
    assert view["volume_l"] == "4000"
    # One active run per lot.
    cli.fails(
        2,
        "settling",
        "run",
        "S2",
        "--lot",
        "L26-RIE",
        "--method",
        "static",
        "--temp-c",
        "8",
        "--initial-ntu",
        "800",
    )
    # Static settling hurried past twelve hours has not settled.
    cli.fails(
        2,
        "settling",
        "rack",
        "S1",
        "--hours",
        "6",
        "--final-ntu",
        "150",
        "--lees-l",
        "300",
    )
    # No improvement is not settling.
    cli.fails(
        2,
        "settling",
        "rack",
        "S1",
        "--hours",
        "24",
        "--final-ntu",
        "800",
        "--lees-l",
        "300",
    )
    done = cli.ok(
        "settling",
        "rack",
        "S1",
        "--hours",
        "24",
        "--final-ntu",
        "160",
        "--lees-l",
        "320",
    )["run"]
    assert done["status"] == "racked"
    assert done["clear_l"] == "3680"
    assert done["lees_share_pct"] == 8.0
    assert done["ntu_reduction_pct"] == 80.0
    assert done["flags"] == []
    # The lot volume is now the clear volume.
    lot = cli.ok("lot", "show", "L26-RIE")["lot"]
    assert lot["volume_l"] == "3680"
    cli.fails(1, "settling", "cancel", "S1")


def test_method_bands_and_enzyme_rules(cli: Cli) -> None:
    # Static at 20 C would ferment before it settles.
    cli.fails(
        2,
        "settling",
        "run",
        "S1",
        "--lot",
        "L26-RIE",
        "--method",
        "static",
        "--temp-c",
        "20",
        "--initial-ntu",
        "800",
    )
    # Flotation needs warmth.
    cli.fails(
        2,
        "settling",
        "run",
        "S1",
        "--lot",
        "L26-RIE",
        "--method",
        "flotation",
        "--temp-c",
        "8",
        "--initial-ntu",
        "800",
    )
    # Enzyme over the cap.
    cli.fails(
        2,
        "settling",
        "run",
        "S1",
        "--lot",
        "L26-RIE",
        "--method",
        "static",
        "--temp-c",
        "8",
        "--initial-ntu",
        "800",
        "--enzyme-g-per-hl",
        "5.1",
    )
    # A centrifuge takes no enzyme.
    cli.fails(
        2,
        "settling",
        "run",
        "S1",
        "--lot",
        "L26-RIE",
        "--method",
        "centrifuge",
        "--temp-c",
        "12",
        "--initial-ntu",
        "800",
        "--enzyme-g-per-hl",
        "1.0",
    )
    view = run(cli, method="centrifuge", temp="12", enzyme=None)
    assert view["enzyme_total_g"] is None
    done = cli.ok(
        "settling",
        "rack",
        "S1",
        "--hours",
        "0.5",
        "--final-ntu",
        "40",
        "--lees-l",
        "1200",
    )["run"]
    assert "too-clean" in done["flags"]
    assert "high-lees" in done["flags"]


def test_dirty_flag_and_report(cli: Cli) -> None:
    run(cli, method="flotation", temp="15")
    done = cli.ok(
        "settling",
        "rack",
        "S1",
        "--hours",
        "3",
        "--final-ntu",
        "300",
        "--lees-l",
        "200",
    )["run"]
    assert done["flags"] == ["too-dirty"]
    report = cli.ok("settling", "report")
    assert report["racked"] == 1
    assert report["too_dirty"] == ["S1"]
    assert report["by_method"]["flotation"]["ntu_reduction_pct"] == 62.5
    assert report["by_method"]["flotation"]["clear_l"] == "3800"


def test_fermenting_lot_refused_and_cancel(cli: Cli) -> None:
    run(cli)
    cli.ok("settling", "cancel", "S1")
    # After cancellation the lot may settle again.
    run(cli, code="S2")
    cli.ok("lot", "status", "L26-RIE", "fermenting")
    cli.fails(
        1,
        "settling",
        "rack",
        "S2",
        "--hours",
        "24",
        "--final-ntu",
        "100",
        "--lees-l",
        "100",
    )
    cli.fails(
        1,
        "settling",
        "run",
        "S3",
        "--lot",
        "L26-RIE",
        "--method",
        "static",
        "--temp-c",
        "8",
        "--initial-ntu",
        "500",
    )


def test_kinds_and_listing(cli: Cli) -> None:
    kinds = cli.ok("settling", "kinds")
    assert kinds["temp_band_c"]["static"] == ["4", "15"]
    assert kinds["clear_ntu_band"] == [50, 250]
    run(cli)
    listed = cli.ok("settling", "list", "--method", "static")["runs"]
    assert [row["code"] for row in listed] == ["S1"]
    shown = cli.ok("settling", "show", "s1")["run"]
    assert shown["lot_code"] == "L26-RIE"
    cli.fails(2, "settling", "show", "NOPE")
