"""Blind sensory panels: masking, consensus, faults and calibration."""

from __future__ import annotations

from helpers import Cli


def seed_lots(cli: Cli) -> None:
    cli.seed_vineyard()
    cli.ok(
        "lot",
        "add",
        "L26-CAB",
        "--name",
        "North Cabernet",
        "--vintage",
        "2023",
        "--variety",
        "Cabernet Sauvignon",
    )
    cli.ok(
        "lot",
        "add",
        "L26-CHA",
        "--name",
        "North Chardonnay",
        "--vintage",
        "2023",
        "--variety",
        "Chardonnay",
        "--style",
        "white",
    )


def score(
    cli: Cli,
    session: str,
    blind: str,
    taster: str,
    total_parts: tuple[int, int, int, int],
    verdict: str = "ready",
    faults: str | None = None,
) -> dict:
    argv = [
        "sensory",
        "score",
        session,
        blind,
        "--taster",
        taster,
        "--appearance",
        str(total_parts[0]),
        "--aroma",
        str(total_parts[1]),
        "--palate",
        str(total_parts[2]),
        "--finish",
        str(total_parts[3]),
        "--verdict",
        verdict,
    ]
    if faults:
        argv += ["--faults", faults]
    return cli.ok(*argv)


def test_blind_panel_lifecycle_and_consensus(cli: Cli) -> None:
    seed_lots(cli)
    session = cli.ok(
        "sensory", "add", "PANEL-1", "--on", "2023-11-01", "--purpose", "release"
    )["session"]
    assert session["status"] == "planned"
    assert session["min_tasters"] == 3
    first = cli.ok("sensory", "sample", "PANEL-1", "--lot", "L26-CAB")["sample"]
    assert first["blind_code"] == "S1"
    assert first["lot_code"] is None  # masked while blind
    cli.ok(
        "sensory",
        "sample",
        "PANEL-1",
        "--benchmark",
        "Neighbour estate 2024",
        "--blind-code",
        "REF",
    )
    err = cli.fails(1, "sensory", "sample", "PANEL-1", "--lot", "L26-CAB")
    assert "already a sample" in err["message"]
    cli.fails(2, "sensory", "sample", "PANEL-1", "--lot", "L26-CHA", "--benchmark", "x")
    # scores need an open session
    cli.fails(
        1,
        "sensory",
        "score",
        "PANEL-1",
        "S1",
        "--taster",
        "Ana",
        "--appearance",
        "12",
        "--aroma",
        "25",
        "--palate",
        "34",
        "--finish",
        "12",
    )
    cli.ok("sensory", "open", "PANEL-1")
    cli.fails(1, "sensory", "sample", "PANEL-1", "--lot", "L26-CHA")
    score(cli, "PANEL-1", "S1", "Ana", (12, 25, 34, 12))  # 83
    score(cli, "PANEL-1", "S1", "Ben", (13, 27, 36, 13))  # 89
    dup = cli.fails(
        1,
        "sensory",
        "score",
        "PANEL-1",
        "S1",
        "--taster",
        "ana",
        "--appearance",
        "1",
        "--aroma",
        "1",
        "--palate",
        "1",
        "--finish",
        "1",
    )
    assert "already scored" in dup["message"]
    # panel incomplete: REF unscored, S1 short of three tasters
    err = cli.fails(1, "sensory", "close", "PANEL-1")
    assert "panel is not complete" in err["message"]
    cli.fails(1, "sensory", "reveal", "PANEL-1")
    score(cli, "PANEL-1", "S1", "Cid", (12, 26, 35, 12))  # 85
    for taster in ("Ana", "Ben", "Cid"):
        score(cli, "PANEL-1", "REF", taster, (10, 20, 28, 10), verdict="hold")
    shown = cli.ok("sensory", "show", "PANEL-1")["session"]
    sample = shown["samples"][0]
    assert sample["lot_code"] is None
    assert sample["consensus"]["mean"] == 85.7
    assert sample["consensus"]["median"] == 85
    assert sample["consensus"]["spread"] == 6
    assert sample["consensus"]["recommendation"] == "ready"
    cli.ok("sensory", "close", "PANEL-1")
    cli.fails(
        1,
        "sensory",
        "score",
        "PANEL-1",
        "S1",
        "--taster",
        "Dee",
        "--appearance",
        "1",
        "--aroma",
        "1",
        "--palate",
        "1",
        "--finish",
        "1",
    )
    revealed = cli.ok("sensory", "reveal", "PANEL-1")["session"]
    assert revealed["samples"][0]["lot_code"] == "L26-CAB"
    assert revealed["samples"][1]["benchmark_name"] == "Neighbour estate 2024"


def test_faults_drive_recommendation(cli: Cli) -> None:
    seed_lots(cli)
    cli.ok(
        "sensory",
        "add",
        "FAULTS",
        "--on",
        "2023-11-02",
        "--purpose",
        "quality",
        "--min-tasters",
        "2",
    )
    cli.ok("sensory", "sample", "FAULTS", "--lot", "L26-CHA")
    cli.ok("sensory", "open", "FAULTS")
    warned = score(
        cli,
        "FAULTS",
        "S1",
        "Ana",
        (13, 27, 36, 13),
        verdict="ready",
        faults="corked",
    )
    assert any("severe fault" in w for w in warned["warnings"])
    score(
        cli,
        "FAULTS",
        "S1",
        "Ben",
        (13, 27, 36, 13),
        verdict="reject",
        faults="corked,hazy",
    )
    shown = cli.ok("sensory", "show", "FAULTS")["session"]
    consensus = shown["samples"][0]["consensus"]
    # generous scores, but a majority called it corked
    assert consensus["mean"] == 89.0
    assert consensus["faults"] == {"corked": 2, "hazy": 1}
    assert consensus["recommendation"] == "reject"
    err = cli.fails(
        2,
        "sensory",
        "score",
        "FAULTS",
        "S1",
        "--taster",
        "Cid",
        "--appearance",
        "99",
        "--aroma",
        "1",
        "--palate",
        "1",
        "--finish",
        "1",
    )
    assert "appearance" in err["message"]
    err = cli.fails(
        2,
        "sensory",
        "score",
        "FAULTS",
        "S1",
        "--taster",
        "Cid",
        "--appearance",
        "1",
        "--aroma",
        "1",
        "--palate",
        "1",
        "--finish",
        "1",
        "--faults",
        "musty",
    )
    assert "unknown faults" in err["message"]
    cli.fails(
        2,
        "sensory",
        "score",
        "FAULTS",
        "ZZ",
        "--taster",
        "Cid",
        "--appearance",
        "1",
        "--aroma",
        "1",
        "--palate",
        "1",
        "--finish",
        "1",
    )


def test_report_calibration_and_lot_history(cli: Cli) -> None:
    seed_lots(cli)
    for code, day, parts in (
        ("EARLY", "2023-06-01", (10, 20, 28, 10)),  # 68
        ("LATE", "2023-12-01", (13, 27, 36, 13)),  # 89
    ):
        cli.ok("sensory", "add", code, "--on", day, "--min-tasters", "2")
        cli.ok("sensory", "sample", code, "--lot", "L26-CAB")
        cli.ok("sensory", "open", code)
        score(cli, code, "S1", "Generous", parts, verdict="hold")
        harsh = (parts[0] - 3, parts[1] - 6, parts[2] - 8, parts[3] - 3)
        score(cli, code, "S1", "Harsh", harsh, verdict="hold")
        cli.ok("sensory", "close", code)
    report = cli.ok("sensory", "report", "--lot", "L26-CAB")
    assert report["closed_sessions"] == 2
    history = report["lot"]["history"]
    assert [h["session_code"] for h in history] == ["EARLY", "LATE"]
    assert report["lot"]["mean_delta"] == 21.0
    calibration = {c["taster"]: c for c in report["taster_calibration"]}
    assert calibration["Generous"]["flag"] == "lenient"
    assert calibration["Harsh"]["flag"] == "harsh"
    assert calibration["Harsh"]["cards"] == 2
    listing = cli.ok("sensory", "list", "--status", "closed")["sessions"]
    assert len(listing) == 2
    assert listing[0]["score_count"] == 2


def test_session_guards(cli: Cli) -> None:
    seed_lots(cli)
    cli.ok("sensory", "add", "EMPTY", "--on", "2023-11-03")
    err = cli.fails(1, "sensory", "open", "EMPTY")
    assert "no samples" in err["message"]
    cli.fails(1, "sensory", "add", "empty", "--on", "2023-11-04")
    cli.ok("sensory", "cancel", "EMPTY")
    cli.fails(1, "sensory", "open", "EMPTY")
    cli.fails(2, "sensory", "show", "NOPE")
    cli.ok("sensory", "add", "SCORED", "--on", "2023-11-05", "--min-tasters", "1")
    cli.ok("sensory", "sample", "SCORED", "--lot", "L26-CAB")
    cli.ok("sensory", "open", "SCORED")
    score(cli, "SCORED", "S1", "Ana", (12, 25, 34, 12))
    err = cli.fails(1, "sensory", "cancel", "SCORED")
    assert "close it" in err["message"]
