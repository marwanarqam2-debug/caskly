"""Residues: dated MRLs, detection limits, honest verdicts."""

from __future__ import annotations

from typing import Any

import pytest
from helpers import Cli

from caskly.residues import verdict


@pytest.fixture()
def cli(tmp_path: Any, capsys: pytest.CaptureFixture[str]) -> Cli:
    c = Cli(tmp_path / "caskly.db", capsys)
    c.ok("init")
    c.ok("block", "add", "SOUTH", "--name", "South Field", "--area-ha", "1.8")
    # Same analyte, two markets, different limits; EU tightens later.
    c.ok(
        "residue",
        "limit-add",
        "EU-CAP-G",
        "--market",
        "EU",
        "--analyte",
        "captan",
        "--commodity",
        "grapes",
        "--mrl",
        "0.02",
        "--effective-from",
        "2023-01-01",
        "--source",
        "EU register",
    )
    c.ok(
        "residue",
        "limit-add",
        "EU-CAP-G2",
        "--market",
        "EU",
        "--analyte",
        "captan",
        "--commodity",
        "grapes",
        "--mrl",
        "0.01",
        "--effective-from",
        "2023-06-01",
    )
    c.ok(
        "residue",
        "limit-add",
        "US-CAP-G",
        "--market",
        "US",
        "--analyte",
        "captan",
        "--commodity",
        "grapes",
        "--mrl",
        "0.05",
        "--effective-from",
        "2023-01-01",
    )
    return c


def sample(
    cli: Cli, code: str = "SMP1", on: str = "2023-03-01", **over: str
) -> dict[str, Any]:
    args = {
        "--commodity": "grapes",
        "--block": "SOUTH",
        "--lab": "AgriLab",
        "--on": on,
    }
    args.update({("--" + k.replace("_", "-")): v for k, v in over.items()})
    argv = ["residue", "sample-add", code]
    for key, value in args.items():
        if value:
            argv += [key, value]
    return cli.ok(*argv)


def result(
    cli: Cli,
    code: str = "SMP1",
    analyte: str = "captan",
    measured: str | None = "0.015",
    lod: str = "0.005",
    loq: str = "0.01",
    on: str = "2023-03-10",
    expect: int = 0,
) -> dict[str, Any]:
    argv = [
        "residue",
        "result",
        code,
        "--analyte",
        analyte,
        "--lod",
        lod,
        "--loq",
        loq,
        "--on",
        on,
    ]
    if measured is None:
        argv.append("--not-detected")
    else:
        argv += ["--measured", measured]
    return cli.fails(expect, *argv) if expect else cli.ok(*argv)


def test_verdict_arithmetic_is_honest() -> None:
    assert verdict(15, 5, 20) == "pass"
    assert verdict(20, 5, 20) == "pass"  # at the limit is within it
    assert verdict(21, 5, 20) == "fail"
    assert verdict(None, 5, 20) == "pass"  # lab could have seen a breach
    assert verdict(None, 25, 20) == "inconclusive"  # blind test proves nothing
    assert verdict(15, 5, None) == "no-limit"
    assert verdict(None, 5, None) == "no-limit"


def test_same_sample_passes_one_market_fails_another(cli: Cli) -> None:
    sample(cli)
    cli.ok("residue", "receive", "SMP1", "--on", "2023-03-03")
    out = result(cli)
    assert out["sample"]["status"] == "reported"
    assert out["result"]["measured_mg_kg"] == "0.015"
    assert out["result"]["estimated"] is False
    eu = cli.ok("residue", "assess", "SMP1", "--market", "EU")
    # Sampled before the June tightening: judged at 0.02, passes.
    assert eu["overall"] == "compliant"
    assert eu["lines"][0]["mrl_mg_kg"] == "0.02"
    assert eu["lines"][0]["of_mrl_pct"] == 75.0
    # A later sample is judged against the tightened limit and fails
    # the EU while still passing the US.
    sample(cli, "SMP2", on="2023-07-01")
    result(cli, "SMP2", on="2023-07-10")
    eu2 = cli.ok("residue", "assess", "SMP2", "--market", "EU")
    assert eu2["overall"] == "non-compliant"
    assert eu2["lines"][0]["verdict"] == "fail"
    assert eu2["lines"][0]["limit_code"] == "EU-CAP-G2"
    us2 = cli.ok("residue", "assess", "SMP2", "--market", "US")
    assert us2["overall"] == "compliant"


def test_not_detected_needs_a_sensitive_enough_lab(cli: Cli) -> None:
    sample(cli)
    result(cli, measured=None, lod="0.005", loq="0.01")
    assert (
        cli.ok("residue", "assess", "SMP1", "--market", "EU")["overall"] == "compliant"
    )
    sample(cli, "SMP2")
    # LOD above the EU limit: not detected is inconclusive there,
    # still a pass against the looser US limit.
    result(cli, "SMP2", measured=None, lod="0.03", loq="0.05")
    eu = cli.ok("residue", "assess", "SMP2", "--market", "EU")
    assert eu["overall"] == "inconclusive"
    assert eu["lines"][0]["verdict"] == "inconclusive"
    assert (
        cli.ok("residue", "assess", "SMP2", "--market", "US")["overall"] == "compliant"
    )


def test_uncovered_analyte_and_empty_sample(cli: Cli) -> None:
    sample(cli)
    empty = cli.ok("residue", "assess", "SMP1", "--market", "EU")
    assert empty["overall"] == "incomplete"
    result(cli, analyte="glyphosate", measured="0.008", lod="0.002", loq="0.005")
    eu = cli.ok("residue", "assess", "SMP1", "--market", "EU")
    assert eu["overall"] == "inconclusive"
    assert eu["lines"][0]["verdict"] == "no-limit"
    report = cli.ok("residue", "report", "--as-of", "2023-03-15")
    assert report["uncovered_results"] == [{"sample": "SMP1", "analyte": "glyphosate"}]
    assert report["failures"] == []


def test_result_validation_and_duplicates(cli: Cli) -> None:
    sample(cli)
    # Measured below the LOD must be recorded as not detected.
    result(cli, measured="0.003", lod="0.005", expect=2)
    # LOQ below LOD is impossible.
    result(cli, lod="0.02", loq="0.01", expect=2)
    # Below the LOQ the value is flagged an estimate.
    out = result(cli, measured="0.008", lod="0.005", loq="0.01")
    assert out["result"]["estimated"] is True
    # One result per analyte per sample; a retest is a new sample.
    result(cli, expect=1)
    # Reported before sampled is rejected.
    sample(cli, "SMP2", on="2023-03-05")
    result(cli, "SMP2", on="2023-03-01", expect=2)


def test_sample_lifecycle_and_void(cli: Cli) -> None:
    sample(cli)
    cli.ok("residue", "void", "SMP1", "--reason", "broken vial", "--on", "2023-03-02")
    result(cli, expect=1)
    sample(cli, "SMP2")
    result(cli, "SMP2")
    # A reported sample cannot be voided away.
    cli.fails(1, "residue", "void", "SMP2", "--reason", "oops", "--on", "2023-03-11")
    # Orphan samples and duplicate codes are refused.
    cli.fails(
        2,
        "residue",
        "sample-add",
        "SMP3",
        "--commodity",
        "grapes",
        "--lab",
        "AgriLab",
        "--on",
        "2023-03-01",
    )
    cli.fails(
        1,
        "residue",
        "sample-add",
        "SMP2",
        "--commodity",
        "grapes",
        "--block",
        "SOUTH",
        "--lab",
        "AgriLab",
        "--on",
        "2023-03-01",
    )
    cli.fails(
        1,
        "residue",
        "limit-add",
        "EU-CAP-G",
        "--market",
        "EU",
        "--analyte",
        "captan",
        "--commodity",
        "grapes",
        "--mrl",
        "0.02",
        "--effective-from",
        "2023-01-01",
    )
    cli.fails(
        2,
        "residue",
        "limit-add",
        "ZERO",
        "--market",
        "EU",
        "--analyte",
        "captan",
        "--commodity",
        "grapes",
        "--mrl",
        "0",
        "--effective-from",
        "2023-01-01",
    )


def test_report_flags_stale_and_failures(cli: Cli) -> None:
    sample(cli, "OLD1", on="2023-01-01")
    sample(cli, "SMP9", on="2023-07-01")
    result(cli, "SMP9", measured="0.04", on="2023-07-10")
    report = cli.ok("residue", "report", "--as-of", "2023-07-15")
    assert report["samples"] == 2
    assert report["submitted"] == 1 and report["reported"] == 1
    assert [f["code"] for f in report["flagged"]] == ["OLD1"]
    # 0.04 fails the tightened EU limit but passes the US one.
    assert report["failures"] == [
        {
            "sample": "SMP9",
            "analyte": "captan",
            "market": "EU",
            "measured_mg_kg": "0.04",
            "mrl_mg_kg": "0.01",
        }
    ]
    kinds = cli.ok("residue", "kinds")
    assert kinds["markets"] == ["EU", "US"]
    assert kinds["analytes"] == ["captan"]
    listed = cli.ok("residue", "list", "--status", "reported")
    assert [s["code"] for s in listed["samples"]] == ["SMP9"]
    shown = cli.ok("residue", "show", "SMP9")
    assert shown["sample"]["block_code"] == "SOUTH"
    assert shown["results"][0]["detected"] is True
    limits = cli.ok("residue", "limit-list", "--market", "eu")
    assert len(limits["limits"]) == 2
