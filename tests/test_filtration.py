"""Filtration: media rules, filterability verdicts, run physics."""

from __future__ import annotations

from typing import Any

import pytest
from helpers import Cli


@pytest.fixture()
def cli(tmp_path: Any, capsys: pytest.CaptureFixture[str]) -> Cli:
    c = Cli(tmp_path / "caskly.db", capsys)
    c.seed_vineyard()
    c.ok(
        "vessel",
        "add",
        "T1",
        "--kind",
        "tank",
        "--capacity-l",
        "5000",
        "--material",
        "stainless",
        "--location",
        "tank hall",
    )
    c.ok(
        "lot",
        "add",
        "L26-CHA",
        "--name",
        "North Chardonnay",
        "--vintage",
        "2026",
        "--style",
        "white",
        "--variety",
        "Chardonnay",
        "--status",
        "ready",
        "--volume-l",
        "2000",
        "--vessel",
        "T1",
        "--started-on",
        "2026-09-20",
    )
    return c


def media(cli: Cli, code: str = "MEM045", **over: str) -> dict[str, Any]:
    flags = {
        "--name": "Sterile membrane 0.45",
        "--kind": "membrane_cartridge",
        "--pore-micron": "0.45",
        "--area-m2": "2.5",
        "--max-dp-bar": "3.5",
    }
    flags.update(over)
    argv = ["filtration", "media", "add", code]
    for flag, value in flags.items():
        if value:
            argv += [flag, value]
    return cli.ok(*argv)["media"]


def earth(cli: Cli, code: str = "DE1") -> dict[str, Any]:
    return cli.ok(
        "filtration",
        "media",
        "add",
        code,
        "--name",
        "Diatomaceous earth",
        "--kind",
        "diatomaceous_earth",
        "--max-dp-bar",
        "4",
        "--unit-cost",
        "1.20",
    )["media"]


def plan(cli: Cli, code: str = "RUN1", **over: str) -> dict[str, Any]:
    flags = {
        "--lot": "L26-CHA",
        "--media": "MEM045",
        "--purpose": "sterile_bottling",
        "--on": "2026-11-01",
    }
    flags.update(over)
    argv = ["filtration", "run", "plan", code]
    for flag, value in flags.items():
        if value:
            argv += [flag, value]
    return cli.ok(*argv)["run"]


def start(cli: Cli, code: str = "RUN1", **over: str) -> dict[str, Any]:
    flags = {"--pre-ntu": "8.5", "--start-dp-bar": "0.8", "--on": "2026-11-02"}
    flags.update(over)
    argv = ["filtration", "run", "start", code]
    for flag, value in flags.items():
        if value:
            argv += [flag, value]
    return cli.ok(*argv)["run"]


def complete(cli: Cli, code: str = "RUN1", **over: str) -> dict[str, Any]:
    flags = {
        "--volume-l": "1800",
        "--duration-min": "120",
        "--post-ntu": "0.4",
        "--end-dp-bar": "1.6",
        "--loss-l": "12",
        "--integrity-kind": "bubble_point",
        "--integrity-result": "pass",
        "--actual-cost": "180",
        "--on": "2026-11-02",
    }
    flags.update(over)
    argv = ["filtration", "run", "complete", code]
    for flag, value in flags.items():
        if value:
            argv += [flag, value]
    return cli.ok(*argv)


def test_media_kind_true_specification(cli: Cli) -> None:
    m = media(cli)
    assert m["sterile_grade"] is True
    assert m["pore_micron"] == "0.45"
    assert m["area_m2"] == "2.5"
    assert m["max_dp_bar"] == "3.5"
    # Depth media may not invent a pore size or an area.
    cli.fails(
        2,
        "filtration",
        "media",
        "add",
        "DE-X",
        "--name",
        "Earth",
        "--kind",
        "diatomaceous_earth",
        "--max-dp-bar",
        "4",
        "--pore-micron",
        "1",
    )
    cli.fails(
        2,
        "filtration",
        "media",
        "add",
        "DE-Y",
        "--name",
        "Earth",
        "--kind",
        "perlite",
        "--max-dp-bar",
        "4",
        "--area-m2",
        "2",
    )
    # Sheet/membrane media must state pore and area.
    cli.fails(
        2,
        "filtration",
        "media",
        "add",
        "PAD1",
        "--name",
        "Pad",
        "--kind",
        "pad_sheet",
        "--max-dp-bar",
        "2.5",
        "--area-m2",
        "4",
    )
    cli.fails(
        2,
        "filtration",
        "media",
        "add",
        "PAD1",
        "--name",
        "Pad",
        "--kind",
        "pad_sheet",
        "--max-dp-bar",
        "2.5",
        "--pore-micron",
        "1.5",
    )
    # A coarse "membrane" is a prefilter, not a membrane.
    cli.fails(
        2,
        "filtration",
        "media",
        "add",
        "MEM2",
        "--name",
        "Coarse",
        "--kind",
        "membrane_cartridge",
        "--pore-micron",
        "2",
        "--area-m2",
        "2",
        "--max-dp-bar",
        "3",
    )
    # Duplicate code conflicts; non-positive rating is unusable.
    cli.fails(
        1,
        "filtration",
        "media",
        "add",
        "MEM045",
        "--name",
        "Again",
        "--kind",
        "membrane_cartridge",
        "--pore-micron",
        "0.45",
        "--area-m2",
        "2.5",
        "--max-dp-bar",
        "3.5",
    )
    cli.fails(
        2,
        "filtration",
        "media",
        "add",
        "BAD",
        "--name",
        "Bad",
        "--kind",
        "cellulose",
        "--max-dp-bar",
        "0",
    )
    pad = media(
        cli,
        "PAD15",
        **{
            "--kind": "pad_sheet",
            "--pore-micron": "1.5",
            "--area-m2": "4",
            "--max-dp-bar": "2.5",
            "--name": "Polishing pad",
        },
    )
    assert pad["sterile_grade"] is False
    earth(cli)
    sterile = cli.ok("filtration", "media", "list", "--sterile-grade")["media"]
    assert [item["code"] for item in sterile] == ["MEM045"]
    by_kind = cli.ok("filtration", "media", "list", "--kind", "diatomaceous_earth")[
        "media"
    ]
    assert [item["code"] for item in by_kind] == ["DE1"]
    assert by_kind[0]["pore_micron"] is None
    assert by_kind[0]["unit_cost"] == "$1.20"


def test_media_retirement_blocked_by_live_run(cli: Cli) -> None:
    media(cli)
    plan(cli)
    cli.fails(1, "filtration", "media", "retire", "MEM045", "--reason", "spent")
    cli.ok("filtration", "run", "cancel", "RUN1", "--reason", "postponed")
    retired = cli.ok("filtration", "media", "retire", "MEM045", "--reason", "spent")[
        "media"
    ]
    assert retired["status"] == "retired"
    cli.fails(1, "filtration", "media", "retire", "MEM045", "--reason", "again")
    cli.fails(
        1,
        "filtration",
        "run",
        "plan",
        "RUN2",
        "--lot",
        "L26-CHA",
        "--media",
        "MEM045",
        "--purpose",
        "polish",
    )


def test_filterability_verdicts_and_prefiltration(cli: Cli) -> None:
    cases = [
        ("FT-EASY", "60", "72", "easy", "none"),
        ("FT-MOD", "60", "120", "moderate", "pad_sheet"),
        ("FT-DIFF", "60", "180", "difficult", "earth_or_pad"),
        ("FT-SEV", "60", "300", "severe", "crossflow_or_earth"),
    ]
    for code, first, second, verdict, prefilter in cases:
        out = cli.ok(
            "filtration",
            "test",
            "add",
            code,
            "--lot",
            "L26-CHA",
            "--pore-micron",
            "0.65",
            "--first-half-sec",
            first,
            "--second-half-sec",
            second,
            "--on",
            "2026-10-30",
        )
        assert out["test"]["verdict"] == verdict
        assert out["test"]["recommended_prefiltration"] == prefilter
    # The second half cannot run faster than the first.
    cli.fails(
        2,
        "filtration",
        "test",
        "add",
        "FT-BAD",
        "--lot",
        "L26-CHA",
        "--pore-micron",
        "0.65",
        "--first-half-sec",
        "90",
        "--second-half-sec",
        "60",
    )
    severe = cli.ok("filtration", "test", "list", "--verdict", "severe")["tests"]
    assert [item["code"] for item in severe] == ["FT-SEV"]
    # Latest test is severe: a direct membrane run needs an override.
    media(cli)
    cli.fails(
        2,
        "filtration",
        "run",
        "plan",
        "RUN1",
        "--lot",
        "L26-CHA",
        "--media",
        "MEM045",
        "--purpose",
        "sterile_bottling",
    )
    run = plan(cli, **{"--override": "bottling truck booked; accepted risk"})
    assert run["status"] == "planned"
    # Voiding the severe test frees the next plan (after cancelling).
    cli.ok("filtration", "run", "cancel", "RUN1", "--reason", "rethink")
    cli.ok("filtration", "test", "void", "FT-SEV", "--reason", "wrong sample")
    cli.fails(1, "filtration", "test", "void", "FT-SEV", "--reason", "again")
    plan(cli, "RUN2")
    listed = cli.ok("filtration", "test", "list", "--lot", "L26-CHA")["tests"]
    assert "FT-SEV" not in [item["code"] for item in listed]
    with_void = cli.ok(
        "filtration", "test", "list", "--lot", "L26-CHA", "--include-void"
    )["tests"]
    assert "FT-SEV" in [item["code"] for item in with_void]


def test_purpose_media_compatibility(cli: Cli) -> None:
    media(cli)
    earth(cli)
    media(
        cli,
        "PAD15",
        **{
            "--kind": "pad_sheet",
            "--pore-micron": "0.45",
            "--area-m2": "4",
            "--max-dp-bar": "2.5",
            "--name": "Fine pad",
        },
    )
    # Earth cannot do a sterile purpose, however fine the claim.
    cli.fails(
        2,
        "filtration",
        "run",
        "plan",
        "R1",
        "--lot",
        "L26-CHA",
        "--media",
        "DE1",
        "--purpose",
        "sterile_bottling",
    )
    # A 0.45 pad is still not a sterile membrane.
    cli.fails(
        2,
        "filtration",
        "run",
        "plan",
        "R1",
        "--lot",
        "L26-CHA",
        "--media",
        "PAD15",
        "--purpose",
        "microbial_stabilisation",
    )
    # Lees recovery blinds pads and membranes alike.
    cli.fails(
        2,
        "filtration",
        "run",
        "plan",
        "R1",
        "--lot",
        "L26-CHA",
        "--media",
        "MEM045",
        "--purpose",
        "lees_recovery",
    )
    run = plan(cli, "R1", **{"--media": "DE1", "--purpose": "lees_recovery"})
    assert run["purpose"] == "lees_recovery"
    cli.ok("filtration", "run", "cancel", "R1", "--reason", "done thinking")
    # Polishing through earth needs a recorded override.
    cli.fails(
        2,
        "filtration",
        "run",
        "plan",
        "R2",
        "--lot",
        "L26-CHA",
        "--media",
        "DE1",
        "--purpose",
        "polish",
    )
    plan(
        cli,
        "R2",
        **{"--media": "DE1", "--purpose": "polish", "--override": "no pads in stock"},
    )
    # One live run per lot.
    cli.fails(
        1,
        "filtration",
        "run",
        "plan",
        "R3",
        "--lot",
        "L26-CHA",
        "--media",
        "MEM045",
        "--purpose",
        "polish",
    )
    # Target volume cannot exceed the lot.
    cli.ok("filtration", "run", "cancel", "R2", "--reason", "reset")
    cli.fails(
        2,
        "filtration",
        "run",
        "plan",
        "R3",
        "--lot",
        "L26-CHA",
        "--media",
        "MEM045",
        "--purpose",
        "polish",
        "--target-volume-l",
        "2500",
    )


def test_run_lifecycle_and_derivations(cli: Cli) -> None:
    media(cli)
    plan(cli, **{"--target-volume-l": "1900"})
    # Cannot complete or abort a planned run; cannot start early.
    cli.fails(
        1,
        "filtration",
        "run",
        "complete",
        "RUN1",
        "--volume-l",
        "10",
        "--duration-min",
        "5",
        "--post-ntu",
        "0.4",
        "--end-dp-bar",
        "1",
    )
    cli.fails(1, "filtration", "run", "abort", "RUN1", "--reason", "no")
    cli.fails(
        2,
        "filtration",
        "run",
        "start",
        "RUN1",
        "--pre-ntu",
        "8.5",
        "--start-dp-bar",
        "0.8",
        "--on",
        "2026-10-31",
    )
    # Opening pressure already past the rating is refused.
    cli.fails(
        2,
        "filtration",
        "run",
        "start",
        "RUN1",
        "--pre-ntu",
        "8.5",
        "--start-dp-bar",
        "3.6",
    )
    running = start(cli)
    assert running["pre_ntu"] == "8.5"
    assert running["status"] == "running"
    cli.fails(
        1,
        "filtration",
        "run",
        "start",
        "RUN1",
        "--pre-ntu",
        "8.5",
        "--start-dp-bar",
        "0.8",
    )
    cli.fails(1, "filtration", "run", "cancel", "RUN1", "--reason", "no")
    out = complete(cli)
    run = out["run"]
    assert out["filtration_state"] == "sterile_filtered"
    assert run["clarity"] == "brilliant"
    assert run["ntu_reduction_pct"] == 95.3
    assert run["dp_rise_pct"] == 100.0
    assert run["blinding"] is True
    assert run["throughput_l_per_m2"] == "720"
    assert run["flux_l_per_m2_h"] == "360"
    assert run["loss_pct"] == 0.7
    assert run["cost_per_litre"] == "$0.10"
    assert run["sterile_evidenced"] is True
    # The recorded loss really left the lot.
    lot = cli.ok("filtration", "lot", "--lot", "L26-CHA")
    assert lot["lot"]["volume_l"] == "1988"
    assert lot["bottling_ready_clarity"] is True
    assert lot["volume_filtered_l"] == "1800"
    assert lot["loss_l"] == "12"
    assert lot["spend"] == "$180.00"
    # Media usage accumulated the run.
    listed = cli.ok("filtration", "media", "list")["media"]
    assert listed[0]["runs_completed"] == 1
    assert listed[0]["volume_filtered_l"] == "1800"
    assert listed[0]["throughput_l_per_m2"] == "720"


def test_completion_refusals(cli: Cli) -> None:
    media(cli)
    plan(cli)
    start(cli)
    base = ["filtration", "run", "complete", "RUN1"]
    # Sterile purpose without passed integrity evidence.
    cli.fails(
        2,
        *base,
        "--volume-l",
        "1800",
        "--duration-min",
        "120",
        "--post-ntu",
        "0.4",
        "--end-dp-bar",
        "1.6",
    )
    cli.fails(
        2,
        *base,
        "--volume-l",
        "1800",
        "--duration-min",
        "120",
        "--post-ntu",
        "0.4",
        "--end-dp-bar",
        "1.6",
        "--integrity-kind",
        "bubble_point",
        "--integrity-result",
        "fail",
    )
    # Integrity result without a kind, and kind without a result.
    cli.fails(
        2,
        *base,
        "--volume-l",
        "1800",
        "--duration-min",
        "120",
        "--post-ntu",
        "0.4",
        "--end-dp-bar",
        "1.6",
        "--integrity-result",
        "pass",
    )
    cli.fails(
        2,
        *base,
        "--volume-l",
        "1800",
        "--duration-min",
        "120",
        "--post-ntu",
        "0.4",
        "--end-dp-bar",
        "1.6",
        "--integrity-kind",
        "water_flow",
    )
    # Worse out than in, and closing past the rating: override only.
    cli.fails(
        2,
        *base,
        "--volume-l",
        "1800",
        "--duration-min",
        "120",
        "--post-ntu",
        "9.5",
        "--end-dp-bar",
        "1.6",
        "--integrity-kind",
        "bubble_point",
        "--integrity-result",
        "pass",
    )
    cli.fails(
        2,
        *base,
        "--volume-l",
        "1800",
        "--duration-min",
        "120",
        "--post-ntu",
        "0.4",
        "--end-dp-bar",
        "3.9",
        "--integrity-kind",
        "bubble_point",
        "--integrity-result",
        "pass",
    )
    # Closing pressure below opening, volume past the lot, loss past
    # the volume filtered.
    cli.fails(
        2,
        *base,
        "--volume-l",
        "1800",
        "--duration-min",
        "120",
        "--post-ntu",
        "0.4",
        "--end-dp-bar",
        "0.5",
        "--integrity-kind",
        "bubble_point",
        "--integrity-result",
        "pass",
    )
    cli.fails(
        2,
        *base,
        "--volume-l",
        "2500",
        "--duration-min",
        "120",
        "--post-ntu",
        "0.4",
        "--end-dp-bar",
        "1.6",
        "--integrity-kind",
        "bubble_point",
        "--integrity-result",
        "pass",
    )
    cli.fails(
        2,
        *base,
        "--volume-l",
        "1800",
        "--duration-min",
        "120",
        "--post-ntu",
        "0.4",
        "--end-dp-bar",
        "1.6",
        "--loss-l",
        "1900",
        "--integrity-kind",
        "bubble_point",
        "--integrity-result",
        "pass",
    )
    out = complete(
        cli, **{"--end-dp-bar": "3.9", "--override": "gauge verified; membrane held"}
    )
    assert out["run"]["dp_over_rating"] is True
    assert out["run"]["override_reason"] == "gauge verified; membrane held"


def test_abort_records_partial_work_and_loss(cli: Cli) -> None:
    media(cli)
    plan(cli)
    start(cli)
    cli.fails(
        2,
        "filtration",
        "run",
        "abort",
        "RUN1",
        "--reason",
        "blinded",
        "--volume-l",
        "100",
        "--loss-l",
        "150",
    )
    out = cli.ok(
        "filtration",
        "run",
        "abort",
        "RUN1",
        "--reason",
        "membrane blinded",
        "--volume-l",
        "400",
        "--loss-l",
        "30",
        "--end-dp-bar",
        "3.4",
        "--on",
        "2026-11-02",
    )
    assert out["run"]["status"] == "aborted"
    lot = cli.ok("filtration", "lot", "--lot", "L26-CHA")
    assert lot["lot"]["volume_l"] == "1970"
    assert lot["filtration_state"] == "never_filtered"
    assert lot["runs_aborted"] == 1
    # After an abort the lot is free for a fresh plan.
    plan(cli, "RUN2", **{"--purpose": "clarification"})


def test_clarity_bands_and_state_progression(cli: Cli) -> None:
    media(
        cli,
        "PAD15",
        **{
            "--kind": "pad_sheet",
            "--pore-micron": "1.5",
            "--area-m2": "4",
            "--max-dp-bar": "2.5",
            "--name": "Pad",
        },
    )
    plan(cli, **{"--media": "PAD15", "--purpose": "clarification"})
    start(cli, **{"--pre-ntu": "40", "--start-dp-bar": "0.5"})
    out = complete(
        cli,
        **{
            "--volume-l": "1900",
            "--post-ntu": "3.2",
            "--end-dp-bar": "1.1",
            "--loss-l": "20",
            "--integrity-kind": "",
            "--integrity-result": "",
            "--actual-cost": "60",
        },
    )
    assert out["run"]["clarity"] == "hazy"
    assert out["filtration_state"] == "filtered_hazy"
    plan(
        cli, "RUN2", **{"--media": "PAD15", "--purpose": "polish", "--on": "2026-11-03"}
    )
    start(
        cli,
        "RUN2",
        **{"--pre-ntu": "3.2", "--start-dp-bar": "0.4", "--on": "2026-11-03"},
    )
    out = complete(
        cli,
        "RUN2",
        **{
            "--volume-l": "1850",
            "--post-ntu": "1.4",
            "--end-dp-bar": "0.9",
            "--loss-l": "10",
            "--integrity-kind": "",
            "--integrity-result": "",
            "--actual-cost": "55",
            "--on": "2026-11-03",
        },
    )
    assert out["run"]["clarity"] == "clear"
    assert out["filtration_state"] == "filtered_clear"
    runs = cli.ok(
        "filtration",
        "run",
        "list",
        "--lot",
        "L26-CHA",
        "--status",
        "completed",
    )["runs"]
    assert len(runs) == 2
    by_media = cli.ok(
        "filtration",
        "run",
        "list",
        "--media",
        "PAD15",
        "--purpose",
        "polish",
    )["runs"]
    assert [item["code"] for item in by_media] == ["RUN2"]


def test_bottled_lot_cannot_be_filtered(cli: Cli) -> None:
    cli.ok(
        "lot",
        "add",
        "L26-BOT",
        "--name",
        "Bottled",
        "--vintage",
        "2026",
        "--style",
        "white",
        "--status",
        "bottled",
        "--volume-l",
        "0",
    )
    media(cli)
    cli.fails(
        1,
        "filtration",
        "run",
        "plan",
        "R1",
        "--lot",
        "L26-BOT",
        "--media",
        "MEM045",
        "--purpose",
        "polish",
    )
    cli.fails(
        1,
        "filtration",
        "test",
        "add",
        "FT1",
        "--lot",
        "L26-BOT",
        "--pore-micron",
        "0.65",
        "--first-half-sec",
        "60",
        "--second-half-sec",
        "70",
    )


def test_kinds_and_report(cli: Cli) -> None:
    kinds = cli.ok("filtration", "kinds")
    assert kinds["sterile_max_pore_micron"] == "0.45"
    assert "sterile_bottling" in kinds["sterile_purposes"]
    media(cli)
    cli.ok(
        "lot",
        "add",
        "L26-RED",
        "--name",
        "Red",
        "--vintage",
        "2026",
        "--style",
        "red",
        "--status",
        "ageing",
        "--volume-l",
        "3000",
    )
    plan(cli)
    start(cli)
    complete(cli)
    report = cli.ok("filtration", "report", "--as-of", "2026-11-05")
    assert report["lots_considered"] == 2
    assert report["lots_by_state"] == {
        "sterile_filtered": 1,
        "never_filtered": 1,
    }
    assert [i["lot_code"] for i in report["never_filtered_lots"]] == ["L26-RED"]
    assert [i["lot_code"] for i in report["bottling_ready_lots"]] == ["L26-CHA"]
    assert report["runs_completed"] == 1
    assert report["volume_filtered_l"] == "1800"
    assert report["loss_pct_of_filtered"] == 0.7
    assert report["by_purpose"]["sterile_bottling"]["completed"] == 1
    assert [i["code"] for i in report["blinding_runs"]] == ["RUN1"]
    assert report["media"][0]["code"] == "MEM045"
