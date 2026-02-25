"""Lab proficiency: blind rounds, z-scores, corrective actions, bias."""

from __future__ import annotations

from typing import Any

import pytest
from helpers import Cli

from caskly.proficiency import classify, en_score_centi, z_score_centi


@pytest.fixture()
def cli(tmp_path: Any, capsys: pytest.CaptureFixture[str]) -> Cli:
    c = Cli(tmp_path / "caskly.db", capsys)
    c.ok("init")
    c.ok(
        "proficiency",
        "scheme-add",
        "WINECHEM",
        "--provider",
        "Interlab Wine",
        "--kind",
        "chemistry",
    )
    return c


def round_add(
    cli: Cli,
    code: str,
    analyte: str = "volatile-acidity",
    assigned: str = "0.60",
    sdpa: str = "0.05",
) -> dict[str, Any]:
    return cli.ok(
        "proficiency",
        "round-add",
        code,
        "--scheme",
        "WINECHEM",
        "--analyte",
        analyte,
        "--unit",
        "g/L",
        "--assigned",
        assigned,
        "--sdpa",
        sdpa,
        "--received-on",
        "2026-03-01",
        "--due-on",
        "2026-03-20",
    )


def test_z_and_en_arithmetic() -> None:
    assert z_score_centi(700, 600, 50) == 200
    assert z_score_centi(450, 600, 50) == -300
    assert classify(200) == "satisfactory"
    assert classify(-201) == "warning"
    assert classify(301) == "action"
    # Difference 0.10, uncertainties 0.06 and 0.08 -> combined 0.10.
    assert en_score_centi(700, 600, 60, 80) == 100


def test_blind_round_and_satisfactory(cli: Cli) -> None:
    out = round_add(cli, "R1")
    # Blind: assigned value hidden until the lab reports.
    assert out["round"]["assigned"] is None
    assert out["round"]["z_score"] is None
    out = cli.ok(
        "proficiency",
        "report-result",
        "R1",
        "--result",
        "0.65",
        "--uncertainty",
        "0.06",
        "--on",
        "2026-03-10",
    )
    assert out["round"]["assigned"] == "0.6"
    assert out["round"]["z_score"] == "1"
    assert out["round"]["classification"] == "satisfactory"
    # A reported result stands.
    cli.fails(1, "proficiency", "report-result", "R1", "--result", "0.60")


def test_action_opens_corrective_action_and_blocks_next(cli: Cli) -> None:
    round_add(cli, "R1")
    out = cli.ok(
        "proficiency",
        "report-result",
        "R1",
        "--result",
        "0.80",
        "--on",
        "2026-03-10",
    )
    assert out["round"]["z_score"] == "4"
    assert out["round"]["classification"] == "action"
    shown = cli.ok("proficiency", "show", "R1")
    assert shown["actions"][0]["status"] == "open"
    # Next VA round cannot report until the action closes.
    round_add(cli, "R2")
    cli.fails(1, "proficiency", "report-result", "R2", "--result", "0.61")
    out = cli.ok(
        "proficiency",
        "close-action",
        "R1",
        "--cause",
        "calibration",
        "--change",
        "recalibrated cash still against fresh standard",
        "--on",
        "2026-03-15",
    )
    assert out["round"]["status"] == "closed"
    out = cli.ok(
        "proficiency",
        "report-result",
        "R2",
        "--result",
        "0.61",
        "--on",
        "2026-03-16",
    )
    assert out["round"]["classification"] == "satisfactory"
    # No open action to close twice.
    cli.fails(
        1,
        "proficiency",
        "close-action",
        "R2",
        "--cause",
        "method",
        "--change",
        "none",
    )


def test_report_bias_and_overdue(cli: Cli) -> None:
    # Two VA rounds both high: mean z +1.5 reads as bias.
    round_add(cli, "R1")
    cli.ok("proficiency", "report-result", "R1", "--result", "0.675")
    round_add(cli, "R2")
    cli.ok("proficiency", "report-result", "R2", "--result", "0.675")
    round_add(cli, "R3", analyte="ph", assigned="3.40", sdpa="0.05")
    report = cli.ok("proficiency", "report", "--as-of", "2026-04-01")
    assert report["scored"] == 2
    assert report["satisfactory"] == 2
    assert report["bias_by_analyte"]["volatile-acidity"]["bias"] == "high"
    assert report["overdue"] == ["R3"]
    kinds = cli.ok("proficiency", "kinds")
    assert kinds["bands"]["action"] == "|z| > 3"
    listed = cli.ok("proficiency", "list", "--analyte", "ph")
    assert [r["code"] for r in listed["rounds"]] == ["R3"]


def test_warning_en_fail_and_validation(cli: Cli) -> None:
    round_add(cli, "R1")
    out = cli.ok(
        "proficiency",
        "report-result",
        "R1",
        "--result",
        "0.725",
        "--uncertainty",
        "0.02",
        "--on",
        "2026-03-10",
    )
    assert out["round"]["classification"] == "warning"
    assert "warning" in out["round"]["flags"]
    assert "en-fail" in out["round"]["flags"]
    # Duplicate codes and impossible dates are refused.
    cli.fails(
        1,
        "proficiency",
        "scheme-add",
        "WINECHEM",
        "--provider",
        "X",
        "--kind",
        "chemistry",
    )
    round_add(cli, "R2", analyte="ph", assigned="3.40", sdpa="0.05")
    cli.fails(
        2,
        "proficiency",
        "report-result",
        "R2",
        "--result",
        "3.40",
        "--on",
        "2026-02-01",
    )
    cli.fails(
        2,
        "proficiency",
        "round-add",
        "R3",
        "--scheme",
        "WINECHEM",
        "--analyte",
        "ph",
        "--unit",
        "pH",
        "--assigned",
        "3.4",
        "--sdpa",
        "0",
        "--received-on",
        "2026-03-01",
        "--due-on",
        "2026-03-20",
    )
    cli.fails(
        2,
        "proficiency",
        "round-add",
        "R3",
        "--scheme",
        "WINECHEM",
        "--analyte",
        "ph",
        "--unit",
        "pH",
        "--assigned",
        "3.4",
        "--sdpa",
        "0.05",
        "--received-on",
        "2026-03-20",
        "--due-on",
        "2026-03-01",
    )
