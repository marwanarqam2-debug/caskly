"""Pressing: capacity, fraction ceilings, yield physics, mass balance."""

from __future__ import annotations

from typing import Any

import pytest
from helpers import Cli

from caskly.pressing import litres_per_tonne, yield_ml_per_kg


@pytest.fixture()
def cli(tmp_path: Any, capsys: pytest.CaptureFixture[str]) -> Cli:
    c = Cli(tmp_path / "caskly.db", capsys)
    c.seed_vineyard()
    c.ok(
        "pressing",
        "press-add",
        "P1",
        "--kind",
        "pneumatic",
        "--capacity-kg",
        "4000",
    )
    return c


def pick(cli: Cli, kg: str = "6000") -> int:
    result = cli.ok(
        "harvest",
        "add",
        "--block",
        "NORTH",
        "--planting",
        "1",
        "--on",
        "2026-09-20",
        "--kg",
        kg,
    )
    return int(result["pick"]["id"])


def load(
    cli: Cli,
    code: str,
    pick_id: int,
    kg: str = "4000",
    start: str = "6",
    on: str = "2026-09-20",
) -> dict[str, Any]:
    return cli.ok(
        "pressing",
        "load",
        code,
        "--press",
        "P1",
        "--pick",
        str(pick_id),
        "--fruit-kg",
        kg,
        "--on",
        on,
        "--start-hour",
        start,
        "--est-minutes",
        "180",
    )["load"]


def cycle(
    cli: Cli,
    code: str,
    fraction: str,
    bar: str,
    litres: str,
    ntu: str | None = None,
) -> dict[str, Any]:
    argv = [
        "pressing",
        "cycle",
        code,
        "--fraction",
        fraction,
        "--pressure-bar",
        bar,
        "--minutes",
        "45",
        "--volume-l",
        litres,
    ]
    if ntu is not None:
        argv += ["--turbidity-ntu", ntu]
    return cli.ok(*argv)["load"]


def test_yield_arithmetic_is_exact() -> None:
    assert yield_ml_per_kg(2_600_000, 4_000_000) == 650
    assert yield_ml_per_kg(1, 3) == 333
    assert yield_ml_per_kg(0, 0) == 0
    assert litres_per_tonne(2_600_000, 4_000_000) == "650"


def test_full_press_run(cli: Cli) -> None:
    pick_id = pick(cli)
    planned = load(cli, "L1", pick_id)
    assert planned["status"] == "planned"
    assert planned["fruit_kg"] == "4000"
    cli.fails(
        1,
        "pressing",
        "cycle",
        "L1",
        "--fraction",
        "cuvee",
        "--pressure-bar",
        "0.8",
        "--minutes",
        "45",
        "--volume-l",
        "100",
    )
    cli.ok("pressing", "start", "L1")
    cycle(cli, "L1", "cuvee", "0.8", "1800", ntu="120")
    view = cycle(cli, "L1", "taille", "1.6", "600", ntu="280")
    assert view["juice_l"] == "2400"
    assert view["fractions_l"] == {
        "cuvee": "1800",
        "taille": "600",
        "rebeches": "0",
    }
    assert view["yield_l_per_tonne"] == "600"
    assert view["fraction_share_pct"]["cuvee"] == 75.0
    # Volume-weighted: (1800*120 + 600*280) / 2400 = 160.
    assert view["turbidity_ntu"] == 160
    assert view["flags"] == []
    done = cli.ok("pressing", "finish", "L1", "--cake-kg", "1500")["load"]
    assert done["status"] == "finished"
    assert done["cake_kg"] == "1500"
    report = cli.ok("pressing", "report")
    assert report["finished"] == 1
    assert report["by_press"]["P1"]["yield_l_per_tonne"] == "600"
    assert report["flagged"] == []


def test_load_guards(cli: Cli) -> None:
    pick_id = pick(cli, kg="5000")
    # Over press capacity.
    cli.fails(
        2,
        "pressing",
        "load",
        "LX",
        "--press",
        "P1",
        "--pick",
        str(pick_id),
        "--fruit-kg",
        "4001",
    )
    load(cli, "L1", pick_id, kg="4000")
    # Only 1000 kg of the pick remains unpressed.
    cli.fails(
        2,
        "pressing",
        "load",
        "L2",
        "--press",
        "P1",
        "--pick",
        str(pick_id),
        "--fruit-kg",
        "1001",
        "--start-hour",
        "12",
    )
    # Same press, overlapping window.
    cli.fails(
        2,
        "pressing",
        "load",
        "L2",
        "--press",
        "P1",
        "--pick",
        str(pick_id),
        "--fruit-kg",
        "1000",
        "--on",
        "2026-09-20",
        "--start-hour",
        "7",
    )
    # Cancelling frees both the fruit and the window.
    cli.ok("pressing", "cancel", "L1")
    load(cli, "L2", pick_id, kg="4000")
    cli.ok("pressing", "start", "L2")
    cli.fails(1, "pressing", "cancel", "L2")


def test_rejected_pick_and_maintenance_press(cli: Cli) -> None:
    pick_id = pick(cli, kg="1000")
    cli.ok("harvest", "status", str(pick_id), "rejected")
    cli.fails(
        1,
        "pressing",
        "load",
        "L1",
        "--press",
        "P1",
        "--pick",
        str(pick_id),
        "--fruit-kg",
        "500",
    )
    other = pick(cli, kg="1000")
    cli.ok("pressing", "press-status", "P1", "maintenance")
    cli.fails(
        1,
        "pressing",
        "load",
        "L1",
        "--press",
        "P1",
        "--pick",
        str(other),
        "--fruit-kg",
        "500",
    )
    cli.ok("pressing", "press-status", "P1", "active")
    load(cli, "L1", other, kg="500")
    cli.ok("pressing", "start", "L1")
    # A press mid-load cannot leave service.
    cli.fails(2, "pressing", "press-status", "P1", "retired")


def test_cycle_rules(cli: Cli) -> None:
    pick_id = pick(cli)
    load(cli, "L1", pick_id)
    cli.ok("pressing", "start", "L1")
    # Cuvee past its ceiling is refused, not relabelled.
    cli.fails(
        2,
        "pressing",
        "cycle",
        "L1",
        "--fraction",
        "cuvee",
        "--pressure-bar",
        "1.21",
        "--minutes",
        "45",
        "--volume-l",
        "100",
    )
    cycle(cli, "L1", "taille", "1.5", "500")
    # Fractions do not regress and pressure does not fall.
    cli.fails(
        2,
        "pressing",
        "cycle",
        "L1",
        "--fraction",
        "cuvee",
        "--pressure-bar",
        "1.6",
        "--minutes",
        "45",
        "--volume-l",
        "100",
    )
    cli.fails(
        2,
        "pressing",
        "cycle",
        "L1",
        "--fraction",
        "rebeches",
        "--pressure-bar",
        "1.4",
        "--minutes",
        "45",
        "--volume-l",
        "100",
    )
    # Yield physics: 4000 kg cannot give more than 3400 L.
    cli.fails(
        2,
        "pressing",
        "cycle",
        "L1",
        "--fraction",
        "rebeches",
        "--pressure-bar",
        "2.2",
        "--minutes",
        "45",
        "--volume-l",
        "2901",
    )
    view = cycle(cli, "L1", "rebeches", "2.2", "2600", ntu="900")
    assert view["yield_l_per_tonne"] == "775"
    assert "hard-pressed" in view["flags"]
    assert "taille-heavy" in view["flags"]
    assert "rough-juice" in view["flags"]


def test_finish_mass_balance(cli: Cli) -> None:
    pick_id = pick(cli)
    load(cli, "L1", pick_id)
    cli.ok("pressing", "start", "L1")
    cli.fails(2, "pressing", "finish", "L1", "--cake-kg", "1000")
    cycle(cli, "L1", "cuvee", "1.0", "2600")
    # 2600 L juice + 1700 kg cake outweighs 4000 kg fruit by >5%.
    cli.fails(2, "pressing", "finish", "L1", "--cake-kg", "1700")
    cli.fails(2, "pressing", "finish", "L1", "--cake-kg", "4000")
    done = cli.ok("pressing", "finish", "L1", "--cake-kg", "1300")["load"]
    assert done["status"] == "finished"
    cli.fails(1, "pressing", "finish", "L1", "--cake-kg", "1300")


def test_kinds_and_listing(cli: Cli) -> None:
    kinds = cli.ok("pressing", "kinds")
    assert kinds["fraction_ceiling_bar"]["cuvee"] == "1.2"
    assert kinds["max_yield_ml_per_kg"] == 850
    presses = cli.ok("pressing", "presses")["presses"]
    assert presses[0]["capacity_kg"] == "4000"
    pick_id = pick(cli)
    load(cli, "L1", pick_id, kg="1000")
    listed = cli.ok("pressing", "list", "--status", "planned")["loads"]
    assert [row["code"] for row in listed] == ["L1"]
    shown = cli.ok("pressing", "show", "l1")["load"]
    assert shown["press_code"] == "P1"
    cli.fails(2, "pressing", "show", "NOPE")
