"""Erosion: RUSLE maths, factor domains, evidence-gated closing."""

from __future__ import annotations

from helpers import Cli


def seed(cli: Cli) -> None:
    cli.seed_vineyard()


def add_feature(cli: Cli, code: str = "ER1", **extra: str) -> dict:
    argv = [
        "erosion",
        "feature",
        "add",
        code,
        "--block",
        "NORTH",
        "--kind",
        "gully",
        "--length-m",
        "40",
        "--width-m",
        "1.2",
        "--depth-m",
        "0.5",
        "--area-ha",
        "0.8",
        "--on",
        "2026-03-01",
    ]
    for flag, value in extra.items():
        argv += [f"--{flag.replace('_', '-')}", value]
    return cli.ok(*argv)["feature"]


def assess(cli: Cli, code: str = "EA1", **extra: str) -> dict:
    argv = [
        "erosion",
        "assess",
        "add",
        code,
        "--feature",
        "ER1",
        "--r-factor",
        "200",
        "--k-factor",
        "0.35",
        "--ls-factor",
        "2.5",
        "--c-factor",
        "0.2",
        "--p-factor",
        "0.6",
        "--on",
        "2026-03-05",
    ]
    for flag, value in extra.items():
        argv += [f"--{flag.replace('_', '-')}", value]
    return cli.ok(*argv)["assessment"]


def test_feature_volume_and_validation(cli: Cli) -> None:
    seed(cli)
    view = add_feature(cli)
    # Half-box channel: 40 x 1.2 x 0.5 / 2 = 12 m3.
    assert view["estimated_volume_m3"] == "12"
    assert view["area_ha"] == "0.8"
    assert view["status"] == "open"
    assert view["latest_assessment"] is None
    # Width without depth is refused; duplicates conflict.
    cli.fails(
        2,
        "erosion",
        "feature",
        "add",
        "BAD",
        "--block",
        "NORTH",
        "--kind",
        "rill",
        "--length-m",
        "10",
        "--width-m",
        "1",
        "--area-ha",
        "0.2",
    )
    cli.fails(
        1,
        "erosion",
        "feature",
        "add",
        "er1",
        "--block",
        "NORTH",
        "--kind",
        "rill",
        "--length-m",
        "10",
        "--area-ha",
        "0.2",
    )
    plain = add_feature(
        cli, "ER2", kind="sheet_wash", width_m="", depth_m="", area_ha="1.5"
    )
    assert plain["estimated_volume_m3"] is None


def test_rusle_maths_and_factor_domains(cli: Cli) -> None:
    seed(cli)
    add_feature(cli)
    view = assess(cli)
    # 200 x 0.35 x 2.5 x 0.2 x 0.6 = 21 t/ha/yr; over 0.8 ha = 16.8 t.
    assert view["soil_loss_t_ha_yr"] == "21"
    assert view["risk"] == "high"
    assert view["annual_loss_t"] == "16.8"
    assert view["k_factor"] == "0.35"
    # A K typed tenfold too large, and a cover factor over 1, are
    # outside the published RUSLE domains and refused.
    cli.fails(
        2,
        "erosion",
        "assess",
        "add",
        "BAD1",
        "--feature",
        "ER1",
        "--r-factor",
        "200",
        "--k-factor",
        "3.5",
        "--ls-factor",
        "2.5",
        "--c-factor",
        "0.2",
        "--p-factor",
        "0.6",
    )
    cli.fails(
        2,
        "erosion",
        "assess",
        "add",
        "BAD2",
        "--feature",
        "ER1",
        "--r-factor",
        "200",
        "--k-factor",
        "0.35",
        "--ls-factor",
        "2.5",
        "--c-factor",
        "1.5",
        "--p-factor",
        "0.6",
    )
    # Assessment cannot predate discovery.
    cli.fails(
        2,
        "erosion",
        "assess",
        "add",
        "BAD3",
        "--feature",
        "ER1",
        "--r-factor",
        "200",
        "--k-factor",
        "0.35",
        "--ls-factor",
        "2.5",
        "--c-factor",
        "0.2",
        "--p-factor",
        "0.6",
        "--on",
        "2026-02-01",
    )
    highs = cli.ok("erosion", "feature", "list", "--min-risk", "high")
    assert [f["code"] for f in highs["features"]] == ["ER1"]


def test_works_and_evidence_gated_close(cli: Cli) -> None:
    seed(cli)
    add_feature(cli)
    assess(cli)
    # No completed work: cannot remediate or close.
    cli.fails(1, "erosion", "feature", "status", "ER1", "--status", "remediated")
    cli.fails(1, "erosion", "feature", "status", "ER1", "--status", "closed")
    work = cli.ok(
        "erosion",
        "work",
        "plan",
        "EW1",
        "--feature",
        "ER1",
        "--kind",
        "check_dam",
        "--budget",
        "2500",
        "--due",
        "2026-04-01",
        "--on",
        "2026-03-10",
    )["work"]
    assert work["budget"] == "$2,500.00"
    report = cli.ok("erosion", "report", "--as-of", "2026-05-01")
    assert report["overdue_works"][0]["code"] == "EW1"
    assert report["unaddressed_high_risk"] == []
    done = cli.ok(
        "erosion", "work", "done", "EW1", "--actual-cost", "2700", "--on", "2026-04-20"
    )["work"]
    assert done["variance"] == "$200.00"
    cli.fails(1, "erosion", "work", "done", "EW1")
    # Work done but latest assessment still high: close still gated.
    cli.fails(1, "erosion", "feature", "status", "ER1", "--status", "closed")
    moved = cli.ok("erosion", "feature", "status", "ER1", "--status", "remediated")[
        "feature"
    ]
    assert moved["status"] == "remediated"
    # Reassess with cover crop in place: C drops, risk tolerable.
    after = assess(cli, "EA2", c_factor="0.03", p_factor="0.5", on="2026-09-01")
    assert after["soil_loss_t_ha_yr"] == "2.63"
    assert after["risk"] == "tolerable"
    closed = cli.ok("erosion", "feature", "status", "ER1", "--status", "closed")[
        "feature"
    ]
    assert closed["status"] == "closed"
    # Closed features take no new assessments or works.
    cli.fails(
        1,
        "erosion",
        "assess",
        "add",
        "EA3",
        "--feature",
        "ER1",
        "--r-factor",
        "200",
        "--k-factor",
        "0.35",
        "--ls-factor",
        "2.5",
        "--c-factor",
        "0.03",
        "--p-factor",
        "0.5",
    )
    cli.fails(
        1, "erosion", "work", "plan", "EW2", "--feature", "ER1", "--kind", "mulching"
    )
    listed = cli.ok("erosion", "feature", "list")
    assert listed["features"] == []


def test_close_override_and_report(cli: Cli) -> None:
    seed(cli)
    add_feature(cli)
    add_feature(cli, "ER2", kind="blocked_drain", area_ha="0.1")
    assess(cli)
    report = cli.ok("erosion", "report", "--as-of", "2026-03-10")
    assert report["open_features"] == 2
    assert report["features_by_risk"] == {"high": 1, "unassessed": 1}
    assert report["estimated_annual_soil_loss_t"] == "16.8"
    assert [f["code"] for f in report["unaddressed_high_risk"]] == ["ER1"]
    assert [f["code"] for f in report["unassessed"]] == ["ER2"]
    # Override close is possible but the reason is kept on the record.
    closed = cli.ok(
        "erosion",
        "feature",
        "status",
        "ER2",
        "--status",
        "closed",
        "--override-reason",
        "drain replaced under roadworks contract",
    )["feature"]
    assert closed["close_override"].startswith("drain replaced")
    # Illegal jumps and repeats are transitions, not edits.
    cli.fails(1, "erosion", "feature", "status", "ER2", "--status", "closed")
    cli.fails(1, "erosion", "feature", "status", "ER2", "--status", "monitored")
    reopened = cli.ok("erosion", "feature", "status", "ER2", "--status", "open")[
        "feature"
    ]
    assert reopened["close_override"] == ""
    code, out, _err = cli.run("erosion", "report", "--as-of", "2026-03-10")
    assert code == 0
    assert "open features" in out
