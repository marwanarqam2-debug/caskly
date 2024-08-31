"""Enrichment: zone caps, sugar arithmetic, cumulative lift."""

from __future__ import annotations

from typing import Any

import pytest
from helpers import Cli

from caskly.enrichment import lift_deci_for, sugar_grams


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


def plan(
    cli: Cli,
    code: str,
    current: str = "9.5",
    target: str = "11.5",
    zone: str = "cool",
    method: str = "sucrose",
    extra: tuple[str, ...] = (),
) -> dict[str, Any]:
    return cli.ok(
        "enrichment",
        "plan",
        code,
        "--lot",
        "L26-RIE",
        "--zone",
        zone,
        "--method",
        method,
        "--current-pct",
        current,
        "--target-pct",
        target,
        *extra,
    )


def test_sugar_arithmetic() -> None:
    # 4000 L, lift 2.0% vol at 17 g/L per % -> 136 kg.
    assert sugar_grams(4_000_000, 20) == 136_000
    assert lift_deci_for(4_000_000, 136_000) == 20
    assert lift_deci_for(4_000_000, 0) == 0


def test_plan_approve_add_verify(cli: Cli) -> None:
    out = plan(cli, "E1")
    assert out["plan"]["planned_sugar_kg"] == "136"
    assert out["plan"]["lift_pct"] == "2"
    assert out["plan"]["cap_pct"] == "3"
    # Cannot add before approval.
    cli.fails(1, "enrichment", "add", "E1", "--actual-kg", "136")
    cli.ok("enrichment", "approve", "E1")
    out = cli.ok("enrichment", "add", "E1", "--actual-kg", "136", "--on", "2023-09-21")
    assert out["plan"]["achieved_lift_pct"] == "2"
    out = cli.ok("enrichment", "verify", "E1", "--measured-pct", "11.4")
    assert out["plan"]["status"] == "verified"
    assert out["plan"]["flags"] == []


def test_zone_cap_and_cumulative(cli: Cli) -> None:
    # Warm zone caps at 1.5: a 2.0 lift is refused at planning.
    cli.fails(
        1,
        "enrichment",
        "plan",
        "E0",
        "--lot",
        "L26-RIE",
        "--zone",
        "warm",
        "--method",
        "sucrose",
        "--current-pct",
        "9.5",
        "--target-pct",
        "11.5",
    )
    # Hot zone permits no enrichment at all.
    cli.fails(
        2,
        "enrichment",
        "plan",
        "E0",
        "--lot",
        "L26-RIE",
        "--zone",
        "hot",
        "--method",
        "sucrose",
        "--current-pct",
        "9.5",
        "--target-pct",
        "10",
    )
    plan(cli, "E1")
    cli.ok("enrichment", "approve", "E1")
    cli.ok("enrichment", "add", "E1", "--actual-kg", "136")
    # Another 1.5 on top of 2.0 passes the cool cap of 3.0.
    cli.fails(
        1,
        "enrichment",
        "plan",
        "E2",
        "--lot",
        "L26-RIE",
        "--zone",
        "cool",
        "--method",
        "sucrose",
        "--current-pct",
        "11.5",
        "--target-pct",
        "13",
    )
    # But 1.0 more is exactly at cap and lawful.
    plan(cli, "E2", current="11.5", target="12.5")
    cli.ok("enrichment", "approve", "E2")
    # Adding more than planned breaches the cap in fact.
    cli.fails(1, "enrichment", "add", "E2", "--actual-kg", "80")
    out = cli.ok("enrichment", "add", "E2", "--actual-kg", "68")
    assert out["plan"]["cumulative_lift_pct"] == "3"
    assert "at-cap" in out["plan"]["flags"]


def test_concentrated_must_volume_and_report(cli: Cli) -> None:
    out = plan(
        cli,
        "E1",
        target="10.5",
        method="rectified-concentrated-must",
        extra=("--concentration-g-l", "850"),
    )
    # 68 kg sugar at 850 g/L is 80 L of RCM.
    assert out["plan"]["planned_sugar_kg"] == "68"
    assert out["plan"]["added_volume_l"] == "80"
    cli.ok("enrichment", "approve", "E1")
    out = cli.ok("enrichment", "add", "E1", "--actual-l", "80")
    assert out["plan"]["actual_sugar_kg"] == "68"
    lot = cli.ok("lot", "show", "L26-RIE")
    assert lot["lot"]["volume_l"] == "4080"
    # Sugar in the must cannot be cancelled.
    cli.fails(1, "enrichment", "cancel", "E1")
    report = cli.ok("enrichment", "report")
    assert report["added_sugar_kg"] == "68"
    assert report["by_zone"]["cool"]["additions"] == 1
    kinds = cli.ok("enrichment", "kinds")
    assert kinds["zones"]["cool"] == "3"


def test_window_closes_after_fermentation(cli: Cli) -> None:
    plan(cli, "E1", target="10.5")
    cli.ok("lot", "status", "L26-RIE", "fermenting")
    cli.ok("lot", "status", "L26-RIE", "ageing")
    cli.ok("enrichment", "approve", "E1")
    cli.fails(1, "enrichment", "add", "E1", "--actual-kg", "68")
    cli.fails(
        1,
        "enrichment",
        "plan",
        "E2",
        "--lot",
        "L26-RIE",
        "--zone",
        "cool",
        "--method",
        "sucrose",
        "--current-pct",
        "10",
        "--target-pct",
        "11",
    )
    out = cli.ok("enrichment", "cancel", "E1")
    assert out["plan"]["status"] == "cancelled"
