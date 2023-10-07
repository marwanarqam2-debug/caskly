"""Wine faults: confirmation rules, dose caps, step order, clearance."""

from __future__ import annotations

from helpers import Cli


def _seed(cli: Cli) -> None:
    cli.ok("init")
    seeded = cli.ok("faults", "catalogue-seed")
    assert seeded["count"] == 11
    # Seeding is idempotent.
    assert cli.ok("faults", "catalogue-seed")["count"] == 0


def _open_va(cli: Cli, code: str = "F26-VA1", lot: str = "TANK-7") -> None:
    cli.ok(
        "faults",
        "case-open",
        code,
        "--fault",
        "VA",
        "--lot-ref",
        lot,
        "--vintage",
        "2026",
        "--variety",
        "Shiraz",
        "--volume-l",
        "1000",
        "--on",
        "2026-04-01",
    )


def test_confirmation_needs_lab_or_two_independent_observers(cli: Cli) -> None:
    _seed(cli)
    _open_va(cli)
    # A duplicate open case for the same lot/fault/vintage is refused.
    err = cli.fails(
        1,
        "faults",
        "case-open",
        "F26-VA2",
        "--fault",
        "VA",
        "--lot-ref",
        "TANK-7",
        "--vintage",
        "2026",
        "--variety",
        "Shiraz",
        "--volume-l",
        "500",
    )
    assert err["error"] == "illegal_transition"
    # Sensory suspect reading: still only suspected.
    result = cli.ok(
        "faults",
        "observe",
        "F26-VA1",
        "--kind",
        "sensory",
        "--reading",
        "0.8",
        "--observer",
        "Amina",
        "--on",
        "2026-04-02",
    )
    assert result["observation"]["level"] == "suspect"
    assert result["case"]["status"] == "suspected"
    # The same observer again is not independent confirmation.
    result = cli.ok(
        "faults",
        "observe",
        "F26-VA1",
        "--kind",
        "sensory",
        "--reading",
        "0.9",
        "--observer",
        "amina",
        "--on",
        "2026-04-03",
    )
    assert result["case"]["status"] == "suspected"
    # A second, independent observer at suspect level confirms.
    result = cli.ok(
        "faults",
        "observe",
        "F26-VA1",
        "--kind",
        "sensory",
        "--reading",
        "0.7",
        "--observer",
        "Karim",
        "--on",
        "2026-04-03",
    )
    assert result["case"]["status"] == "confirmed"
    assert result["observation"]["confirmation_basis"] == (
        "two independent observations"
    )
    assert result["case"]["confirmed_on"] == "2026-04-03"


def test_lab_confirm_and_supporting_marker_and_bad_input(cli: Cli) -> None:
    _seed(cli)
    cli.ok(
        "faults",
        "case-open",
        "F26-H2S1",
        "--fault",
        "H2S",
        "--lot-ref",
        "BARREL-12",
        "--vintage",
        "2026",
        "--variety",
        "Chardonnay",
        "--volume-l",
        "225",
        "--on",
        "2026-04-01",
    )
    # A non-primary marker supports but never confirms.
    result = cli.ok(
        "faults",
        "observe",
        "F26-H2S1",
        "--kind",
        "lab",
        "--marker",
        "dissolved_o2",
        "--reading",
        "9",
        "--observer",
        "lab",
        "--on",
        "2026-04-02",
    )
    assert result["observation"]["level"] == "supporting"
    assert result["case"]["status"] == "suspected"
    # One lab reading past the confirm threshold confirms at once.
    result = cli.ok(
        "faults",
        "observe",
        "F26-H2S1",
        "--kind",
        "lab",
        "--reading",
        "4.5",
        "--observer",
        "lab",
        "--on",
        "2026-04-02",
    )
    assert result["observation"]["level"] == "confirm"
    assert result["case"]["status"] == "confirmed"
    assert result["case"]["severity"] == "high"
    # Unusable input is exit 2: negative reading, unknown case/fault.
    cli.fails(
        2,
        "faults",
        "observe",
        "F26-H2S1",
        "--reading",
        "-1",
        "--observer",
        "lab",
    )
    cli.fails(
        2,
        "faults",
        "observe",
        "NOPE",
        "--reading",
        "1",
        "--observer",
        "lab",
    )
    cli.fails(
        2,
        "faults",
        "case-open",
        "F26-X",
        "--fault",
        "NOPE",
        "--lot-ref",
        "TANK-1",
        "--vintage",
        "2026",
        "--variety",
        "Shiraz",
        "--volume-l",
        "100",
    )
    # An implausible vintage is unusable input.
    cli.fails(
        2,
        "faults",
        "case-open",
        "F26-BAD",
        "--fault",
        "VA",
        "--lot-ref",
        "TANK-2",
        "--vintage",
        "1800",
        "--variety",
        "Shiraz",
        "--volume-l",
        "100",
    )


def test_dose_math_caps_and_step_order(cli: Cli) -> None:
    _seed(cli)
    _open_va(cli)
    # Plans are for confirmed faults only.
    cli.fails(1, "faults", "plan-add", "PLAN-1", "--case", "F26-VA1")
    cli.ok(
        "faults",
        "observe",
        "F26-VA1",
        "--kind",
        "lab",
        "--reading",
        "1.4",
        "--observer",
        "lab",
        "--on",
        "2026-04-02",
    )
    cli.ok("faults", "plan-add", "PLAN-1", "--case", "F26-VA1", "--on", "2026-04-03")
    # One active plan per case.
    cli.fails(1, "faults", "plan-add", "PLAN-2", "--case", "F26-VA1")
    # SO2 dose math: 30 mg/L over the 1000 L case volume is 30 g.
    step = cli.ok(
        "faults",
        "step-add",
        "PLAN-1",
        "--treatment",
        "so2_addition",
        "--dose-mg-l",
        "30",
    )["step"]
    assert step["planned_dose_g"] == "30"
    # Copper above the 0.50 mg/L legal cap is refused outright.
    err = cli.fails(
        1,
        "faults",
        "step-add",
        "PLAN-1",
        "--treatment",
        "copper_fining",
        "--dose-mg-l",
        "0.6",
    )
    assert err["error"] == "illegal_transition"
    assert "legal cap" in err["message"]
    # A dosed treatment without a dose is unusable input.
    cli.fails(2, "faults", "step-add", "PLAN-1", "--treatment", "copper_fining")
    # Copper at the cap over 1000 L: 0.5 mg/L x 1000 L = 0.5 g.
    step = cli.ok(
        "faults",
        "step-add",
        "PLAN-1",
        "--treatment",
        "copper_fining",
        "--dose-mg-l",
        "0.5",
        "--optional",
    )["step"]
    assert step["planned_dose_g"] == "0.5"
    cli.ok("faults", "step-add", "PLAN-1", "--treatment", "sterile_filtration")
    # Required step 1 cannot be skipped to run step 3.
    err = cli.fails(
        1,
        "faults",
        "treat",
        "PLAN-1",
        "3",
        "--operator",
        "Amina",
        "--on",
        "2026-04-04",
    )
    assert "required step 1" in err["message"]
    # Treating more volume than the case covers is insufficient.
    err = cli.fails(
        1,
        "faults",
        "treat",
        "PLAN-1",
        "1",
        "--operator",
        "Amina",
        "--volume-l",
        "1001",
        "--on",
        "2026-04-04",
    )
    assert err["error"] == "insufficient_quantity"
    # Execute in order; the optional copper step is passed over and
    # recorded skipped when filtration runs.
    treated = cli.ok(
        "faults",
        "treat",
        "PLAN-1",
        "1",
        "--operator",
        "Amina",
        "--cost",
        "12.50",
        "--on",
        "2026-04-04",
    )
    assert treated["treatment"]["dose_g"] == "30"
    assert treated["treatment"]["cost"] == "$12.50"
    treated = cli.ok(
        "faults",
        "treat",
        "PLAN-1",
        "3",
        "--operator",
        "Karim",
        "--cost",
        "180",
        "--on",
        "2026-04-05",
    )
    statuses = {s["step_no"]: s["status"] for s in treated["plan"]["steps"]}
    assert statuses == {1: "done", 2: "skipped", 3: "done"}
    assert treated["plan"]["status"] == "completed"
    assert treated["case"]["treatment_cost"] == "$192.50"


def test_retest_resolution_escalation_and_clearance_gate(cli: Cli) -> None:
    _seed(cli)
    _open_va(cli)
    # Suspected only: clearance passes with a warning.
    cleared = cli.ok("faults", "clearance", "--lot-ref", "TANK-7")
    assert cleared["cleared"] is True
    assert len(cleared["warnings"]) == 1
    cli.ok(
        "faults",
        "observe",
        "F26-VA1",
        "--kind",
        "lab",
        "--reading",
        "1.4",
        "--observer",
        "lab",
        "--on",
        "2026-04-02",
    )
    # Confirmed and unresolved: clearance is a negative answer.
    err = cli.fails(1, "faults", "clearance", "--lot-ref", "TANK-7")
    assert "F26-VA1" in err["message"]
    assert "confirmed VA" in err["message"]
    # Re-test before any treatment is refused.
    cli.fails(1, "faults", "retest", "F26-VA1", "--reading", "0.5")
    cli.ok("faults", "plan-add", "PLAN-1", "--case", "F26-VA1", "--on", "2026-04-03")
    cli.ok(
        "faults",
        "step-add",
        "PLAN-1",
        "--treatment",
        "blending_away",
    )
    cli.ok(
        "faults",
        "treat",
        "PLAN-1",
        "1",
        "--operator",
        "Amina",
        "--cost",
        "40",
        "--on",
        "2026-04-04",
    )
    # Still over the resolve threshold: severity escalates, case
    # stays confirmed and blocking, a fresh plan may be written.
    result = cli.ok(
        "faults", "retest", "F26-VA1", "--reading", "0.9", "--on", "2026-04-06"
    )
    assert result["retest"]["result"] == "still_over"
    assert result["case"]["status"] == "confirmed"
    assert result["case"]["severity"] == "severe"
    cli.fails(1, "faults", "clearance", "--lot-ref", "TANK-7")
    cli.ok("faults", "plan-add", "PLAN-2", "--case", "F26-VA1", "--on", "2026-04-07")
    cli.ok("faults", "step-add", "PLAN-2", "--treatment", "filtration")
    cli.ok(
        "faults",
        "treat",
        "PLAN-2",
        "1",
        "--operator",
        "Karim",
        "--cost",
        "90",
        "--on",
        "2026-04-08",
    )
    # Back under threshold: resolved, and the lot clears.
    result = cli.ok(
        "faults", "retest", "F26-VA1", "--reading", "0.55", "--on", "2026-04-10"
    )
    assert result["retest"]["result"] == "resolved"
    assert result["case"]["status"] == "resolved"
    assert result["case"]["closed_on"] == "2026-04-10"
    cleared = cli.ok("faults", "clearance", "--lot-ref", "TANK-7")
    assert cleared["cleared"] is True
    assert cleared["warnings"] == []
    # A resolved case takes no further observations.
    cli.fails(
        1,
        "faults",
        "observe",
        "F26-VA1",
        "--reading",
        "0.4",
        "--observer",
        "lab",
    )


def test_below_direction_downgrade_and_report(cli: Cli) -> None:
    _seed(cli)
    cli.ok(
        "faults",
        "case-open",
        "F26-SO2",
        "--fault",
        "LOW-SO2",
        "--lot-ref",
        "TANK-9",
        "--vintage",
        "2025",
        "--variety",
        "Riesling",
        "--volume-l",
        "2000",
        "--on",
        "2026-03-01",
    )
    # Free SO2 at 8 mg/L is past the below-direction confirm line.
    result = cli.ok(
        "faults",
        "observe",
        "F26-SO2",
        "--kind",
        "lab",
        "--reading",
        "8",
        "--observer",
        "lab",
        "--on",
        "2026-03-02",
    )
    assert result["case"]["status"] == "confirmed"
    cli.ok("faults", "plan-add", "PLAN-SO2", "--case", "F26-SO2", "--on", "2026-03-03")
    # 25 mg/L over 2000 L is 50 g of SO2.
    step = cli.ok(
        "faults",
        "step-add",
        "PLAN-SO2",
        "--treatment",
        "so2_addition",
        "--dose-mg-l",
        "25",
    )["step"]
    assert step["planned_dose_g"] == "50"
    cli.ok(
        "faults",
        "treat",
        "PLAN-SO2",
        "1",
        "--operator",
        "Amina",
        "--cost",
        "6",
        "--on",
        "2026-03-04",
    )
    # Resolve needs free SO2 back at or above 25 mg/L.
    result = cli.ok(
        "faults", "retest", "F26-SO2", "--reading", "28", "--on", "2026-03-06"
    )
    assert result["case"]["status"] == "resolved"
    # A second lot is downgraded rather than resolved.
    _open_va(cli, code="F26-VA9", lot="TANK-11")
    cli.ok(
        "faults",
        "observe",
        "F26-VA9",
        "--kind",
        "lab",
        "--reading",
        "2.6",
        "--observer",
        "lab",
        "--on",
        "2026-04-02",
    )
    cli.ok("faults", "plan-add", "PLAN-9", "--case", "F26-VA9", "--on", "2026-04-03")
    cli.ok("faults", "step-add", "PLAN-9", "--treatment", "downgrade")
    treated = cli.ok(
        "faults",
        "treat",
        "PLAN-9",
        "1",
        "--operator",
        "Karim",
        "--cost",
        "0",
        "--on",
        "2026-04-05",
    )
    assert treated["case"]["status"] == "downgraded"
    # Downgraded wine no longer blocks its lot, but is not resolved.
    assert cli.ok("faults", "clearance", "--lot-ref", "TANK-11")["cleared"] is True
    report = cli.ok("faults", "report", "--on", "2026-05-01")
    assert report["cases"] == 2
    assert report["open"] == 0
    assert report["resolved"] == 1
    assert report["closed"] == 2
    assert report["resolution_rate_pct"] == 50.0
    assert report["treatment_cost"] == "$6.00"
    assert report["lots_blocked"] == []
    assert report["by_status"]["downgraded"] == 1


def test_report_open_ageing_and_blocked_lots(cli: Cli) -> None:
    _seed(cli)
    _open_va(cli)
    cli.ok(
        "faults",
        "observe",
        "F26-VA1",
        "--kind",
        "lab",
        "--reading",
        "1.4",
        "--observer",
        "lab",
        "--on",
        "2026-04-02",
    )
    report = cli.ok("faults", "report", "--on", "2026-05-20")
    assert report["open"] == 1
    assert report["open_by_category"]["microbial"] == 1
    assert report["open_by_severity"]["high"] == 1
    assert report["open_ageing"]["31-90d"] == 1
    assert report["oldest_open_days"] == 49
    assert report["lots_blocked"] == ["TANK-7"]
    assert report["resolution_rate_pct"] == 0.0
    catalogue = cli.ok("faults", "catalogue-list", "--category", "reductive")
    assert {f["code"] for f in catalogue["fault_types"]} == {"H2S", "MERCAPTAN"}
