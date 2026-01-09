"""Provenance: custody chains, feature checks, counterfeit serials."""

from __future__ import annotations

from typing import Any

import pytest
from helpers import Cli

from caskly.provenance import authenticity_score


@pytest.fixture()
def cli(tmp_path: Any, capsys: pytest.CaptureFixture[str]) -> Cli:
    c = Cli(tmp_path / "caskly.db", capsys)
    c.ok("init")
    c.ok(
        "provenance",
        "issue",
        "BTL-001",
        "--wine",
        "Estate Cabernet",
        "--vintage",
        "2010",
        "--bottled-on",
        "2012-05-01",
        "--custodian",
        "Estate",
        "--location",
        "Library cellar",
        "--closure",
        "natural cork",
    )
    return c


def check(
    cli: Cli,
    kind: str,
    result: str = "pass",
    code: str = "BTL-001",
    on: str = "2026-01-10",
    expect: int = 0,
) -> dict[str, Any]:
    argv = (
        "provenance",
        "check",
        code,
        "--kind",
        kind,
        "--result",
        result,
        "--checker",
        "Head Winemaker",
        "--on",
        on,
    )
    return cli.fails(expect, *argv) if expect else cli.ok(*argv)


def test_score_arithmetic() -> None:
    assert authenticity_score(6, 0, 0, 100, 0) == 100
    assert authenticity_score(0, 0, 0, 100, 0) == 50
    assert authenticity_score(6, 0, 1, 100, 0) == 0  # one fail zeroes it
    assert authenticity_score(3, 1, 0, 100, 0) == 65
    assert authenticity_score(6, 0, 0, 730 + 365 * 3, 0) == 85
    assert authenticity_score(6, 0, 0, 100, 2) == 80
    assert authenticity_score(0, 5, 0, 99999, 9) == 0


def test_custody_only_moves_from_the_holder(cli: Cli) -> None:
    out = cli.ok(
        "provenance",
        "transfer",
        "BTL-001",
        "--from",
        "Estate",
        "--to",
        "Collector A",
        "--on",
        "2020-03-01",
    )
    assert out["bottle"]["status"] == "in_circulation"
    assert out["bottle"]["custodian"] == "Collector A"
    # The estate no longer holds it and cannot sell it again.
    cli.fails(
        2,
        "provenance",
        "transfer",
        "BTL-001",
        "--from",
        "Estate",
        "--to",
        "Collector B",
        "--on",
        "2021-01-01",
    )
    # No transfer to oneself, none backwards in time.
    cli.fails(
        2,
        "provenance",
        "transfer",
        "BTL-001",
        "--from",
        "Collector A",
        "--to",
        "collector a",
        "--on",
        "2021-01-01",
    )
    cli.fails(
        2,
        "provenance",
        "transfer",
        "BTL-001",
        "--from",
        "Collector A",
        "--to",
        "Collector B",
        "--on",
        "2019-01-01",
    )
    out = cli.ok(
        "provenance",
        "transfer",
        "BTL-001",
        "--from",
        "collector a",
        "--to",
        "Collector B",
        "--on",
        "2024-06-01",
    )
    assert out["bottle"]["transfers"] == 2
    # 2020-03 to 2024-06 undocumented: custody gap flagged.
    assert "custody-gap" in out["bottle"]["flags"]


def test_storage_attestation_and_warm_flag(cli: Cli) -> None:
    cli.fails(
        2,
        "provenance",
        "storage",
        "BTL-001",
        "--custodian",
        "Someone Else",
        "--location",
        "Garage",
        "--temp-c",
        "22",
        "--on",
        "2026-01-01",
    )
    out = cli.ok(
        "provenance",
        "storage",
        "BTL-001",
        "--custodian",
        "Estate",
        "--location",
        "Library cellar",
        "--temp-c",
        "13.5",
        "--on",
        "2026-01-01",
    )
    assert "poor-storage" not in out["bottle"]["flags"]
    out = cli.ok(
        "provenance",
        "storage",
        "BTL-001",
        "--custodian",
        "Estate",
        "--location",
        "Warm cupboard",
        "--temp-c",
        "24",
        "--on",
        "2026-02-01",
    )
    assert "poor-storage" in out["bottle"]["flags"]


def test_verification_needs_three_features(cli: Cli) -> None:
    out = check(cli, "capsule")
    assert out["bottle"]["status"] == "cellared"
    out = check(cli, "label")
    assert out["bottle"]["status"] == "cellared"
    out = check(cli, "glass")
    assert out["bottle"]["status"] == "verified"
    assert out["bottle"]["features_passed"] == 3
    # A suspect finding demotes a verified bottle to flagged.
    out = check(cli, "fill", "suspect", on="2026-02-01")
    assert out["bottle"]["status"] == "flagged"
    assert "suspect-features" in out["bottle"]["flags"]
    # A later pass on the same feature supersedes the suspect.
    out = check(cli, "fill", "pass", on="2026-02-15")
    assert out["bottle"]["status"] == "verified"


def test_fail_disputes_freezes_and_counterfeit_retires(cli: Cli) -> None:
    for kind in ("capsule", "label", "glass"):
        check(cli, kind)
    out = check(cli, "etching", "fail", on="2026-03-01")
    assert out["bottle"]["status"] == "disputed"
    assert out["bottle"]["authenticity_score"] == 0
    cli.fails(
        1,
        "provenance",
        "transfer",
        "BTL-001",
        "--from",
        "Estate",
        "--to",
        "Collector A",
        "--on",
        "2026-03-02",
    )
    out = cli.ok(
        "provenance",
        "resolve",
        "BTL-001",
        "--outcome",
        "counterfeit",
        "--checker",
        "Head Winemaker",
        "--reason",
        "etching font wrong",
        "--on",
        "2026-03-05",
    )
    assert out["bottle"]["status"] == "retired"
    # The serial is dead: no checks, no reissue.
    check(cli, "cork", expect=1)
    cli.fails(
        1,
        "provenance",
        "issue",
        "BTL-001",
        "--wine",
        "Estate Cabernet",
        "--vintage",
        "2010",
        "--bottled-on",
        "2012-05-01",
        "--custodian",
        "Estate",
    )


def test_genuine_resolution_clears_findings(cli: Cli) -> None:
    check(cli, "capsule")
    check(cli, "label")
    out = check(cli, "glass", "fail")
    assert out["bottle"]["status"] == "disputed"
    out = cli.ok(
        "provenance",
        "resolve",
        "BTL-001",
        "--outcome",
        "genuine",
        "--checker",
        "Head Winemaker",
        "--reason",
        "glass mould variant documented for 2010",
        "--on",
        "2026-02-01",
    )
    # Two passes plus the cleared glass makes three: verified.
    assert out["bottle"]["status"] == "verified"
    shown = cli.ok("provenance", "show", "BTL-001")
    # The original fail stays in history; the clearance supersedes it.
    results = [c["result"] for c in shown["checks"]]
    assert results == ["pass", "pass", "fail", "pass"]
    assert shown["chain"][-1]["kind"] == "resolution"
    # Nothing to resolve on a verified bottle.
    cli.fails(
        1,
        "provenance",
        "resolve",
        "BTL-001",
        "--outcome",
        "genuine",
        "--checker",
        "Head Winemaker",
        "--reason",
        "again",
        "--on",
        "2026-02-02",
    )


def test_issue_validation_and_report(cli: Cli) -> None:
    cli.fails(
        2,
        "provenance",
        "issue",
        "BTL-002",
        "--wine",
        "Estate Cabernet",
        "--vintage",
        "2015",
        "--bottled-on",
        "2014-01-01",
        "--custodian",
        "Estate",
    )
    cli.fails(
        2,
        "provenance",
        "issue",
        "BTL-002",
        "--wine",
        "Estate Cabernet",
        "--vintage",
        "2010",
        "--format-ml",
        "700",
        "--bottled-on",
        "2012-05-01",
        "--custodian",
        "Estate",
    )
    report = cli.ok("provenance", "report", "--as-of", "2026-01-15")
    assert report["bottles"] == 1
    assert report["cellared"] == 1
    assert report["verified_pct"] == 0.0
    # Bottled 2012, never verified, silent since issue: both flags.
    flags = report["flagged"][0]["flags"]
    assert "custody-gap" in flags and "old-unverified" in flags
    kinds = cli.ok("provenance", "kinds")
    assert kinds["verify_features"] == 3
    listed = cli.ok("provenance", "list", "--wine", "estate cabernet")
    assert [b["code"] for b in listed["bottles"]] == ["BTL-001"]
