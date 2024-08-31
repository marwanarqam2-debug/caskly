"""Protein stability: verdict bands, dose ladder, fining gates."""

from __future__ import annotations

from typing import Any

from helpers import Cli


def argv(base: list[str], flags: dict[str, str | None]) -> list[str]:
    out = list(base)
    for flag, value in flags.items():
        if value is None:
            continue
        out.append(f"--{flag.replace('_', '-')}")
        out.append(value)
    return out


def seed(cli: Cli) -> None:
    cli.seed_vineyard()
    cli.ok(
        *argv(
            ["vessel", "add", "T1"],
            {
                "kind": "tank",
                "capacity_l": "5000",
                "material": "stainless",
                "location": "tank hall",
            },
        )
    )
    cli.ok(
        *argv(
            ["lot", "add", "L26-CHA"],
            {
                "name": "North Chardonnay",
                "vintage": "2023",
                "style": "white",
                "variety": "Chardonnay",
                "status": "ageing",
                "volume_l": "2000",
                "vessel": "T1",
                "started_on": "2023-09-20",
            },
        )
    )


def add_lot(
    cli: Cli,
    code: str,
    status: str = "ready",
    volume: str = "1000",
    style: str = "white",
) -> dict[str, Any]:
    return cli.ok(
        *argv(
            ["lot", "add", code],
            {
                "name": f"Lot {code}",
                "vintage": "2023",
                "style": style,
                "status": status,
                "volume_l": volume,
            },
        )
    )["lot"]


def heat_argv(code: str, **flags: str | None) -> list[str]:
    merged: dict[str, str | None] = {
        "lot": "L26-CHA",
        "method": "heat_test",
        "before_ntu": "1.0",
        "heat_temp_c": "80",
        "duration_hours": "2",
        "on": "2023-11-01",
    }
    merged.update(flags)
    return argv(["protein", "test", "add", code], merged)


def heat(
    cli: Cli, code: str, after: str, lot: str = "L26-CHA", on: str = "2023-11-01"
) -> dict[str, Any]:
    return cli.ok(*heat_argv(code, lot=lot, after_ntu=after, on=on))


def trial_argv(code: str, **flags: str | None) -> list[str]:
    merged: dict[str, str | None] = {
        "lot": "L26-CHA",
        "dose_g_l": "0.4",
        "delta_ntu": "1.2",
        "on": "2023-11-03",
    }
    merged.update(flags)
    return argv(["protein", "trial", "add", code], merged)


def treat_argv(code: str, **flags: str | None) -> list[str]:
    merged: dict[str, str | None] = {
        "lot": "L26-CHA",
        "kind": "bentonite",
        "dose_g_l": "0.5",
        "on": "2023-11-05",
    }
    merged.update(flags)
    return argv(["protein", "treat", "plan", code], merged)


def test_heat_test_delta_bands(cli: Cli) -> None:
    seed(cli)
    # Rise of 1.9 NTU: stable. 2.0 and 5.0: borderline. 5.1: unstable.
    result = heat(cli, "PT1", "2.9")
    assert result["test"]["verdict"] == "stable"
    assert result["test"]["turbidity_delta_ntu"] == "1.9"
    assert result["test"]["heat_temp_c"] == "80"
    assert result["stability"] == "stable"
    assert heat(cli, "PT2", "3.0", on="2023-11-02")["test"]["verdict"] == ("borderline")
    assert heat(cli, "PT3", "6.0", on="2023-11-03")["test"]["verdict"] == ("borderline")
    result = heat(cli, "PT4", "6.1", on="2023-11-04")
    assert result["test"]["verdict"] == "unstable"
    assert result["stability"] == "unstable"
    listed = cli.ok("protein", "test", "list", "--lot", "L26-CHA")["tests"]
    assert [t["code"] for t in listed] == ["PT4", "PT3", "PT2", "PT1"]
    unstable = cli.ok("protein", "test", "list", "--verdict", "unstable")["tests"]
    assert [t["code"] for t in unstable] == ["PT4"]
    by_method = cli.ok(
        "protein", "test", "list", "--method", "heat_test", "--include-void"
    )["tests"]
    assert len(by_method) == 4


def test_heat_test_validation(cli: Cli) -> None:
    seed(cli)
    err = cli.fails(2, *heat_argv("PX1", after_ntu="0.5"))
    assert "turbidity fell" in err["message"]
    cli.fails(2, *heat_argv("PX2"))  # after-ntu required
    cli.fails(2, *heat_argv("PX3", after_ntu="2", before_ntu=None))
    err = cli.fails(2, *heat_argv("PX4", after_ntu="2", heat_temp_c="60"))
    assert "70 C or hotter" in err["message"]
    cli.fails(2, *heat_argv("PX5", after_ntu="2", heat_temp_c="105"))
    cli.fails(2, *heat_argv("PX6", after_ntu="2", heat_temp_c=None))
    cli.fails(2, *heat_argv("PX7", after_ntu="2", duration_hours=None))
    cli.fails(2, *heat_argv("PX8", after_ntu="2", duration_hours="0"))
    err = cli.fails(
        2, *heat_argv("PX9", after_ntu="2", precipitate=None), "--precipitate"
    )
    assert "judged by turbidity" in err["message"]
    heat(cli, "PT1", "2.9")
    err = cli.fails(1, *heat_argv("pt1", after_ntu="2.9"))
    assert "already exists" in err["message"]


def test_tca_tests(cli: Cli) -> None:
    seed(cli)
    base = ["protein", "test", "add"]
    result = cli.ok(
        *base,
        "PT1",
        "--lot",
        "L26-CHA",
        "--method",
        "tca_test",
        "--precipitate",
        "--on",
        "2023-11-01",
    )
    assert result["test"]["verdict"] == "unstable"
    assert result["test"]["precipitate_observed"] is True
    assert result["test"]["turbidity_delta_ntu"] is None
    result = cli.ok(
        *base,
        "PT2",
        "--lot",
        "L26-CHA",
        "--method",
        "tca_test",
        "--no-precipitate",
        "--on",
        "2023-11-02",
    )
    assert result["test"]["verdict"] == "stable"
    assert result["stability"] == "stable"
    cli.fails(
        2, *base, "PX1", "--lot", "L26-CHA", "--method", "tca_test"
    )  # precipitate flag required
    err = cli.fails(
        2,
        *base,
        "PX2",
        "--lot",
        "L26-CHA",
        "--method",
        "tca_test",
        "--precipitate",
        "--before-ntu",
        "1",
    )
    assert "judged by precipitate" in err["message"]
    err = cli.fails(
        2,
        *base,
        "PX3",
        "--lot",
        "L26-CHA",
        "--method",
        "tca_test",
        "--precipitate",
        "--heat-temp-c",
        "80",
    )
    assert "not heated" in err["message"]


def test_void_rederives_stability(cli: Cli) -> None:
    seed(cli)
    heat(cli, "PT1", "8.0", on="2023-11-01")
    heat(cli, "PT2", "2.0", on="2023-11-02")
    result = cli.ok("protein", "test", "void", "PT2", "--reason", "wrong lot")
    assert result["test"]["status"] == "void"
    assert result["stability"] == "unstable"
    cli.fails(2, "protein", "test", "void", "PT1", "--reason", "")
    err = cli.fails(1, "protein", "test", "void", "PT2", "--reason", "again")
    assert "already void" in err["message"]
    cli.fails(2, "protein", "test", "void", "NOPE", "--reason", "x")
    listed = cli.ok("protein", "test", "list", "--lot", "L26-CHA")["tests"]
    assert [t["code"] for t in listed] == ["PT1"]
    listed = cli.ok("protein", "test", "list", "--lot", "L26-CHA", "--include-void")[
        "tests"
    ]
    assert len(listed) == 2


def test_trial_ladder_minimum_effective_dose(cli: Cli) -> None:
    seed(cli)
    heat(cli, "PT1", "9.0")
    result = cli.ok(*trial_argv("BT1", dose_g_l="0.2", delta_ntu="6.5", test="PT1"))
    assert result["trial"]["verdict"] == "unstable"
    assert result["trial"]["dose_g_hl"] == "20"
    assert result["minimum_effective_dose_g_l"] is None
    result = cli.ok(*trial_argv("BT2", dose_g_l="0.4", delta_ntu="3.0"))
    assert result["trial"]["verdict"] == "borderline"
    assert result["minimum_effective_dose_g_l"] is None
    result = cli.ok(*trial_argv("BT3", dose_g_l="0.6", delta_ntu="1.2"))
    assert result["trial"]["verdict"] == "stable"
    assert result["minimum_effective_dose_g_l"] == "0.6"
    # A higher stable rung does not move the minimum.
    result = cli.ok(*trial_argv("BT4", dose_g_l="0.8", delta_ntu="0.4"))
    assert result["minimum_effective_dose_g_l"] == "0.6"
    # A lower stable rung does.
    result = cli.ok(
        *trial_argv("BT5", dose_g_l="0.5", delta_ntu="1.8", on="2023-11-04")
    )
    assert result["minimum_effective_dose_g_l"] == "0.5"
    listed = cli.ok("protein", "trial", "list", "--lot", "L26-CHA")["trials"]
    assert [t["dose_g_l"] for t in listed] == ["0.2", "0.4", "0.5", "0.6", "0.8"]
    stable = cli.ok("protein", "trial", "list", "--verdict", "stable")["trials"]
    assert [t["code"] for t in stable] == ["BT5", "BT3", "BT4"]
    # Voiding the lowest stable rung re-derives the minimum.
    result = cli.ok("protein", "trial", "void", "BT5", "--reason", "mislabelled")
    assert result["minimum_effective_dose_g_l"] == "0.6"
    err = cli.fails(1, "protein", "trial", "void", "BT5", "--reason", "again")
    assert "already void" in err["message"]
    cli.fails(2, "protein", "trial", "void", "NOPE", "--reason", "x")
    listed = cli.ok("protein", "trial", "list", "--lot", "L26-CHA", "--include-void")[
        "trials"
    ]
    assert len(listed) == 5


def test_trial_validation_and_anchors(cli: Cli) -> None:
    seed(cli)
    add_lot(cli, "L26-SEM")
    heat(cli, "PT1", "9.0")
    heat(cli, "PT2", "9.0", lot="L26-SEM")
    cli.ok("protein", "test", "void", "PT1", "--reason", "bad sample")
    err = cli.fails(2, *trial_argv("BX1", dose_g_l="2.5"))
    assert "cap" in err["message"]
    cli.fails(2, *trial_argv("BX2", dose_g_l="0"))
    cli.fails(2, *trial_argv("BX3", delta_ntu="-1"))
    err = cli.fails(2, *trial_argv("BX4", test="PT2"))
    assert "belongs to lot" in err["message"]
    cli.fails(2, *trial_argv("BX5", test="NOPE"))
    err = cli.fails(1, *trial_argv("BX6", test="PT1"))
    assert "void" in err["message"]
    cli.ok(*trial_argv("BT1", dose_g_l="0.4"))
    err = cli.fails(2, *trial_argv("BT2", dose_g_l="0.4", delta_ntu="0.9"))
    assert "already fines" in err["message"]
    # Same dose on another day is a new rung, not a duplicate.
    cli.ok(*trial_argv("BT2", dose_g_l="0.4", delta_ntu="0.9", on="2023-11-04"))
    err = cli.fails(1, *trial_argv("bt1", dose_g_l="0.9", on="2023-11-05"))
    assert "already exists" in err["message"]


def test_treatment_dose_caps(cli: Cli) -> None:
    seed(cli)
    caps = {
        "bentonite": "2.01",
        "bentonite_silica": "2.01",
        "casein": "1.01",
        "gelatin": "0.31",
        "isinglass": "0.06",
        "pea_protein": "0.51",
        "other": "2.01",
    }
    for index, (kind, dose) in enumerate(caps.items()):
        err = cli.fails(2, *treat_argv(f"PX{index}", kind=kind, dose_g_l=dose))
        assert "house cap" in err["message"]
    cli.fails(2, *treat_argv("PX9", dose_g_l="0"))
    cli.fails(2, *treat_argv("PX10", budget="-5"))
    cli.fails(2, *treat_argv("PX11", due="2023-11-01"))  # before planned
    result = cli.ok(*treat_argv("PR1", kind="isinglass", dose_g_l="0.05", budget="120"))
    assert result["treatment"]["dose_g_l"] == "0.05"
    assert result["treatment"]["agent_total_g"] == "100"
    err = cli.fails(1, *treat_argv("pr1"))
    assert "already exists" in err["message"]


def test_below_minimum_and_red_lot_gates(cli: Cli) -> None:
    seed(cli)
    add_lot(cli, "L26-CAB", style="red")
    cli.ok(*trial_argv("BT1", dose_g_l="0.6", delta_ntu="1.0"))
    err = cli.fails(2, *treat_argv("PR1", dose_g_l="0.4"))
    assert "below the minimum effective dose" in err["message"]
    result = cli.ok(
        *treat_argv(
            "PR1",
            dose_g_l="0.4",
            override_reason="split fining, second pass planned",
        )
    )
    assert result["treatment"]["override_reason"].startswith("split fining")
    # At the minimum, no override is needed.
    cli.ok(*treat_argv("PR2", dose_g_l="0.6", trial="BT1"))
    # Non-bentonite agents are not bound by the bentonite minimum.
    cli.ok(*treat_argv("PR3", kind="casein", dose_g_l="0.2"))
    err = cli.fails(2, *treat_argv("PR4", lot="L26-CAB", dose_g_l="0.6"))
    assert "strips colour" in err["message"]
    cli.ok(
        *treat_argv(
            "PR4",
            lot="L26-CAB",
            dose_g_l="0.6",
            override_reason="protein haze in barrel sample",
        )
    )
    # Trial anchors must belong to the lot and still stand.
    err = cli.fails(
        2, *treat_argv("PR5", lot="L26-CAB", trial="BT1", override_reason="x")
    )
    assert "belongs to lot" in err["message"]
    cli.fails(2, *treat_argv("PR5", trial="NOPE"))
    cli.ok("protein", "trial", "void", "BT1", "--reason", "wrong wine")
    err = cli.fails(1, *treat_argv("PR5", trial="BT1"))
    assert "void" in err["message"]


def test_treatment_lifecycle_and_unverified_state(cli: Cli) -> None:
    seed(cli)
    heat(cli, "PT1", "9.0", on="2023-11-01")
    cli.ok(*trial_argv("BT1", dose_g_l="0.6", delta_ntu="1.0"))
    cli.ok(
        *treat_argv("PR1", dose_g_l="0.6", budget="300", due="2023-11-10", trial="BT1")
    )
    cli.fails(2, "protein", "treat", "done", "PR1", "--on", "2023-11-01")
    result = cli.ok(
        "protein",
        "treat",
        "done",
        "PR1",
        "--actual-cost",
        "280",
        "--on",
        "2023-11-06",
    )
    treatment = result["treatment"]
    assert treatment["status"] == "done"
    assert treatment["variance"] == "-$20.00"
    assert treatment["agent_total_g"] == "1200"
    assert treatment["agent_total_kg"] == "1.2"
    assert treatment["cost_per_litre"] == "$0.14"
    assert treatment["stripping_risk"] is False
    assert result["stability"] == "treated_unverified"
    err = cli.fails(1, "protein", "treat", "done", "PR1")
    assert "not planned" in err["message"]
    cli.fails(1, "protein", "treat", "cancel", "PR1", "--reason", "x")
    # A retest after fining proves the lot.
    result = heat(cli, "PT2", "2.2", on="2023-11-08")
    assert result["stability"] == "stable"
    cli.ok(*treat_argv("PR2", dose_g_l="1.4", on="2023-11-09"))
    result = cli.ok("protein", "treat", "done", "PR2", "--on", "2023-11-09")
    assert result["treatment"]["stripping_risk"] is True
    assert result["treatment"]["actual_cost"] is None  # no budget recorded
    cli.ok(*treat_argv("PR3", dose_g_l="0.6", budget="100", on="2023-11-10"))
    result = cli.ok("protein", "treat", "done", "PR3", "--on", "2023-11-10")
    assert result["treatment"]["actual_cost"] == "$100.00"  # defaults to budget
    cli.ok(*treat_argv("PR4", dose_g_l="0.6", on="2023-11-11"))
    result = cli.ok("protein", "treat", "cancel", "PR4", "--reason", "lot blended away")
    assert result["treatment"]["status"] == "cancelled"
    cli.fails(2, "protein", "treat", "cancel", "NOPE", "--reason", "x")
    listed = cli.ok("protein", "treat", "list", "--lot", "L26-CHA", "--status", "done")[
        "treatments"
    ]
    assert [t["code"] for t in listed] == ["PR3", "PR2", "PR1"]
    by_kind = cli.ok("protein", "treat", "list", "--kind", "bentonite")["treatments"]
    assert len(by_kind) == 4


def test_closed_lots_refuse_everything(cli: Cli) -> None:
    seed(cli)
    add_lot(cli, "L26-BOT", status="bottled")
    add_lot(cli, "L26-ARC", status="archived")
    for lot in ("L26-BOT", "L26-ARC"):
        err = cli.fails(1, *heat_argv("PX1", lot=lot, after_ntu="2"))
        assert "cannot be protein-tested" in err["message"]
        err = cli.fails(1, *trial_argv("BX1", lot=lot))
        assert "cannot be bentonite-trialled" in err["message"]
        err = cli.fails(1, *treat_argv("PRX", lot=lot))
        assert "cannot be protein-fined" in err["message"]


def test_lot_view(cli: Cli) -> None:
    seed(cli)
    heat(cli, "PT1", "9.0")
    cli.ok(*trial_argv("BT1", dose_g_l="0.4", delta_ntu="3.0"))
    cli.ok(*trial_argv("BT2", dose_g_l="0.6", delta_ntu="1.0"))
    cli.ok(*treat_argv("PR1", dose_g_l="0.6", budget="300"))
    cli.ok("protein", "treat", "done", "PR1", "--on", "2023-11-06")
    cli.ok(*treat_argv("PR2", dose_g_l="0.6", budget="150", on="2023-11-07"))
    view = cli.ok("protein", "lot", "--lot", "L26-CHA")
    assert view["lot"]["code"] == "L26-CHA"
    assert view["lot"]["volume_l"] == "2000"
    assert view["stability"] == "treated_unverified"
    assert view["minimum_effective_dose_g_l"] == "0.6"
    assert view["recommended_dose_g_l"] == "0.6"
    assert view["tests_recorded"] == 1
    assert view["tests_total"] == 1
    assert [t["code"] for t in view["trials"]] == ["BT1", "BT2"]
    assert view["trials_recorded"] == 2
    assert view["treatments_planned"] == 1
    assert view["treatments_done"] == 1
    assert view["spend"] == "$300.00"
    assert view["planned_budget"] == "$150.00"
    assert view["cost_per_litre"] == "$0.15"
    assert view["latest_test"]["code"] == "PT1"
    assert view["latest_treatment"]["code"] == "PR1"


def test_report_across_ageing_and_ready_lots(cli: Cli) -> None:
    seed(cli)
    add_lot(cli, "L26-SEM", volume="500")
    add_lot(cli, "L26-RIE", volume="750")
    add_lot(cli, "L26-BOT", status="bottled")
    heat(cli, "PT1", "9.0")  # L26-CHA unstable
    heat(cli, "PT2", "2.0", lot="L26-SEM")  # stable
    cli.ok(*trial_argv("BT1", dose_g_l="0.4", delta_ntu="4.0"))
    cli.ok(
        *treat_argv(
            "PR1",
            dose_g_l="0.8",
            budget="200",
            due="2023-11-04",
            override_reason="no stable rung yet",
            on="2023-11-03",
        )
    )
    cli.ok("protein", "treat", "done", "PR1", "--on", "2023-11-05")
    cli.ok(
        *treat_argv(
            "PR2",
            lot="L26-RIE",
            dose_g_l="0.5",
            budget="90",
            due="2023-11-04",
            on="2023-11-03",
        )
    )
    report = cli.ok("protein", "report", "--as-of", "2023-11-06")
    assert report["lots_considered"] == 3
    assert report["lots_by_stability"] == {
        "stable": 1,
        "borderline": 0,
        "unstable": 0,
        "treated_unverified": 1,
        "untested": 1,
    }
    assert report["volume_l_by_stability"]["treated_unverified"] == "2000"
    assert [lot["lot_code"] for lot in report["untested_lots"]] == ["L26-RIE"]
    assert report["treated_unverified_lots"][0]["lot_code"] == "L26-CHA"
    assert [lot["lot_code"] for lot in report["trialled_without_stable_dose"]] == [
        "L26-CHA"
    ]
    assert [t["code"] for t in report["overdue_treatments"]] == ["PR2"]
    assert report["tests_recorded"] == 2
    assert report["trials_recorded"] == 1
    assert report["bentonite_treatments_done"] == 1
    assert report["average_bentonite_dose_g_l"] == "0.8"
    assert report["spend"] == "$200.00"
    assert report["planned_budget"] == "$90.00"
