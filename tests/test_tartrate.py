"""Tartrate stability: verdict bands, treatment rules, derived state."""

from __future__ import annotations

from typing import Any

from helpers import Cli


def argv(base: list[str], flags: dict[str, str | None]) -> list[str]:
    out = list(base)
    for flag, value in flags.items():
        out.append(f"--{flag.replace('_', '-')}")
        if value is not None:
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
    cli: Cli, code: str, status: str = "ready", volume: str = "1000"
) -> dict[str, Any]:
    return cli.ok(
        *argv(
            ["lot", "add", code],
            {
                "name": f"Lot {code}",
                "vintage": "2023",
                "style": "white",
                "status": status,
                "volume_l": volume,
            },
        )
    )["lot"]


def make_test_argv(code: str, **flags: str | None) -> list[str]:
    merged: dict[str, str | None] = {"lot": "L26-CHA", "method": "conductivity"}
    merged.update(flags)
    return argv(["tartrate", "test", "add", code], merged)


def cond(
    cli: Cli, code: str, after: str, lot: str = "L26-CHA", on: str = "2023-11-01"
) -> dict[str, Any]:
    return cli.ok(
        *make_test_argv(
            code, lot=lot, before_us="1000", after_us=after, tester="lab", on=on
        )
    )


def treat_argv(code: str, **flags: str | None) -> list[str]:
    merged: dict[str, str | None] = {"lot": "L26-CHA", "on": "2023-11-02"}
    merged.update(flags)
    return argv(["tartrate", "treat", "plan", code], merged)


def plan(cli: Cli, code: str, kind: str, **flags: str | None) -> dict[str, Any]:
    return cli.ok(*treat_argv(code, kind=kind, **flags))["treatment"]


def lot_view(cli: Cli, lot: str = "L26-CHA") -> dict[str, Any]:
    return cli.ok("tartrate", "lot", "--lot", lot)


def test_conductivity_drop_bands(cli: Cli) -> None:
    seed(cli)
    cases = [
        ("TT1", "971", 2.9, "stable", "2023-11-01"),
        ("TT2", "970", 3.0, "borderline", "2023-11-02"),
        ("TT3", "950", 5.0, "borderline", "2023-11-03"),
        ("TT4", "949", 5.1, "unstable", "2023-11-04"),
        ("TT5", "1000", 0.0, "stable", "2023-11-05"),
    ]
    for code, after, drop, verdict, on in cases:
        result = cond(cli, code, after, on=on)
        assert result["test"]["conductivity_drop_pct"] == drop
        assert result["test"]["verdict"] == verdict
        assert result["test"]["crystals_observed"] is None
        assert result["stability"] == verdict
    lot = lot_view(cli, "l26-cha")
    assert lot["stability"] == "stable"
    assert lot["latest_test"]["code"] == "TT5"
    assert lot["tests_recorded"] == 5
    tests = cli.ok("tartrate", "test", "list", "--lot", "L26-CHA")["tests"]
    assert [t["code"] for t in tests] == ["TT5", "TT4", "TT3", "TT2", "TT1"]
    unstable = cli.ok("tartrate", "test", "list", "--verdict", "unstable")
    assert [t["code"] for t in unstable["tests"]] == ["TT4"]


def test_conductivity_validation(cli: Cli) -> None:
    seed(cli)
    # Rising conductivity is a misreading, not a verdict.
    err = cli.fails(2, *make_test_argv("TX1", before_us="900", after_us="950"))
    assert err["error"] == "validation_error"
    cli.fails(2, *make_test_argv("TX2", before_us="900"))  # after required
    cli.fails(2, *make_test_argv("TX3", after_us="900"))  # before required
    cli.fails(2, *make_test_argv("TX4", before_us="0", after_us="0"))
    # Judged by the drop, not by crystals.
    cli.fails(2, *make_test_argv("TX5", before_us="900", after_us="880", crystals=None))
    cond(cli, "TT1", "980")
    err = cli.fails(1, *make_test_argv("tt1", before_us="1000", after_us="980"))
    assert err["error"] == "conflict"  # duplicate, case-insensitive
    err = cli.fails(
        2, *make_test_argv("TT9", lot="NOPE", before_us="1000", after_us="980")
    )
    assert err["error"] == "not_found"


def test_cold_and_freeze_tests(cli: Cli) -> None:
    seed(cli)
    cold = cli.ok(
        *make_test_argv(
            "TC1",
            method="cold_test",
            temp_c="-2",
            duration_hours="72",
            crystals=None,
            on="2023-11-01",
        )
    )
    assert cold["test"]["verdict"] == "unstable"
    assert cold["test"]["crystals_observed"] is True
    assert cold["test"]["test_temp_c"] == "-2"
    assert cold["test"]["conductivity_drop_pct"] is None
    freeze = cli.ok(
        *make_test_argv(
            "TF1",
            method="freeze_test",
            temp_c="-6.5",
            no_crystals=None,
            on="2023-11-03",
        )
    )
    assert freeze["test"]["verdict"] == "stable"
    assert freeze["test"]["crystals_observed"] is False
    assert freeze["test"]["duration_hours"] is None
    assert freeze["stability"] == "stable"
    refusals: list[dict[str, str | None]] = [
        {
            "method": "cold_test",
            "temp_c": "1",
            "duration_hours": "72",
            "crystals": None,
        },  # above freezing proves nothing
        {
            "method": "cold_test",
            "temp_c": "-2",
            "duration_hours": "23",
            "no_crystals": None,
        },  # under 24 hours
        {"method": "cold_test", "temp_c": "-2", "duration_hours": "72"},
        {"method": "cold_test", "duration_hours": "72", "crystals": None},
        {"method": "freeze_test", "temp_c": "-3.9", "no_crystals": None},
        {
            "method": "cold_test",
            "temp_c": "-2",
            "duration_hours": "72",
            "crystals": None,
            "before_us": "1000",
        },
    ]
    for index, flags in enumerate(refusals):
        err = cli.fails(2, *make_test_argv(f"TX{index}", **flags))
        assert err["error"] == "validation_error", flags
    # Exactly 0 C for exactly 24 hours is a valid cold test.
    edge = cli.ok(
        *make_test_argv(
            "TC2",
            method="cold_test",
            temp_c="0",
            duration_hours="24",
            no_crystals=None,
            on="2023-11-04",
        )
    )
    assert edge["test"]["verdict"] == "stable"
    by_method = cli.ok("tartrate", "test", "list", "--method", "cold_test")
    assert [t["code"] for t in by_method["tests"]] == ["TC2", "TC1"]


def test_closed_lots_refuse_tests_and_treatments(cli: Cli) -> None:
    seed(cli)
    add_lot(cli, "L-BOT", status="bottled", volume="0")
    add_lot(cli, "L-ARC", status="archived", volume="0")
    for code in ("L-BOT", "L-ARC"):
        err = cli.fails(
            1, *make_test_argv(f"T-{code}", lot=code, before_us="1000", after_us="980")
        )
        assert err["error"] == "illegal_transition"
        err = cli.fails(
            1, *treat_argv(f"TR-{code}", lot=code, kind="cmc", dose_g_l="0.05")
        )
        assert err["error"] == "illegal_transition"


def test_void_rederives_stability(cli: Cli) -> None:
    seed(cli)
    cond(cli, "TT1", "980", on="2023-11-01")  # stable
    cond(cli, "TT2", "900", on="2023-11-05")  # unstable
    assert lot_view(cli)["stability"] == "unstable"
    cli.fails(2, "tartrate", "test", "void", "TT2", "--reason", "")
    voided = cli.ok("tartrate", "test", "void", "TT2", "--reason", "sample swapped")
    assert voided["test"]["status"] == "void"
    assert voided["stability"] == "stable"
    err = cli.fails(1, "tartrate", "test", "void", "TT2", "--reason", "again")
    assert err["error"] == "illegal_transition"
    cli.ok("tartrate", "test", "void", "TT1", "--reason", "bad meter")
    lot = lot_view(cli)
    assert lot["stability"] == "untested"
    assert lot["latest_test"] is None
    assert (lot["tests_recorded"], lot["tests_total"]) == (0, 2)
    assert cli.ok("tartrate", "test", "list", "--lot", "L26-CHA")["tests"] == []
    listed = cli.ok("tartrate", "test", "list", "--lot", "L26-CHA", "--include-void")[
        "tests"
    ]
    assert [t["code"] for t in listed] == ["TT2", "TT1"]
    err = cli.fails(2, "tartrate", "test", "void", "NOPE", "--reason", "x")
    assert err["error"] == "not_found"


def test_treatment_kind_validation(cli: Cli) -> None:
    seed(cli)
    cond(cli, "TT1", "900")  # unstable, anchors plans
    cold = plan(
        cli,
        "TR1",
        "cold_stabilisation",
        test="TT1",
        temp_c="-4",
        budget="600",
        due="2023-11-20",
    )
    assert cold["temp_c"] == "-4"
    assert cold["test_code"] == "TT1"
    assert cold["budget"] == "$600.00"
    assert cold["treated_volume_l"] == "2000"
    assert plan(cli, "TR2", "contact_process", temp_c="2")["temp_c"] == "2"
    cmc = plan(cli, "TR3", "cmc", dose_g_l="0.08")
    assert cmc["dose_g_l"] == "0.08"
    assert cmc["additive_total_g"] == "160"  # 0.08 g/L over 2000 L
    plan(cli, "TR4", "cmc", dose_g_l="0.1")  # exactly at the cap
    plan(cli, "TR5", "metatartaric", dose_g_l="0.1")
    plan(cli, "TR6", "mannoprotein", dose_g_l="0.3")
    electro = plan(cli, "TR7", "electrodialysis", volume_l="2000")
    assert electro["volume_l"] == "2000"  # exactly the lot volume
    refusals: list[dict[str, str | None]] = [
        {"kind": "cold_stabilisation"},  # temperature required
        {"kind": "cold_stabilisation", "temp_c": "-8.1"},
        {"kind": "contact_process", "temp_c": "2.1"},
        {"kind": "cmc"},  # dose required
        {"kind": "cmc", "dose_g_l": "0.11"},  # over the 0.1 legal cap
        {"kind": "metatartaric", "dose_g_l": "0.2"},
        {"kind": "mannoprotein", "dose_g_l": "0.31"},
        {"kind": "cmc", "dose_g_l": "0"},
        {"kind": "electrodialysis"},  # volume required
        {"kind": "ion_exchange", "volume_l": "2000.001"},  # more than held
        {"kind": "ion_exchange", "volume_l": "0"},
        {"kind": "cmc", "dose_g_l": "0.05", "temp_c": "-4"},  # irrelevant
        {"kind": "cold_stabilisation", "temp_c": "-4", "dose_g_l": "0.05"},
        {"kind": "electrodialysis", "volume_l": "500", "dose_g_l": "0.05"},
    ]
    for index, flags in enumerate(refusals):
        err = cli.fails(2, *treat_argv(f"TX{index}", **flags))
        assert err["error"] == "validation_error", flags
    cli.fails(
        2,
        *treat_argv(
            "TXD", kind="cmc", dose_g_l="0.05", on="2023-11-10", due="2023-11-09"
        ),
    )
    err = cli.fails(1, *treat_argv("tr1", kind="cmc", dose_g_l="0.05"))
    assert err["error"] == "conflict"


def test_treatment_test_anchor_rules(cli: Cli) -> None:
    seed(cli)
    add_lot(cli, "L-OTHER")
    cond(cli, "TT1", "900")
    cond(cli, "TT2", "900", lot="L-OTHER")
    anchor = {"kind": "cmc", "dose_g_l": "0.05"}
    err = cli.fails(2, *treat_argv("TR1", test="TT2", **anchor))
    assert err["error"] == "validation_error"  # belongs to another lot
    err = cli.fails(2, *treat_argv("TR1", test="NOPE", **anchor))
    assert err["error"] == "not_found"
    cli.ok("tartrate", "test", "void", "TT1", "--reason", "mislabelled")
    err = cli.fails(1, *treat_argv("TR1", test="TT1", **anchor))
    assert err["error"] == "illegal_transition"  # void cannot anchor


def test_treatment_lifecycle_and_unverified_state(cli: Cli) -> None:
    seed(cli)
    cond(cli, "TT1", "900", on="2023-11-01")  # unstable
    plan(
        cli,
        "TR1",
        "cold_stabilisation",
        test="TT1",
        temp_c="-4",
        budget="600",
        on="2023-11-02",
    )
    assert lot_view(cli)["stability"] == "unstable"  # planned: no change
    cli.fails(2, "tartrate", "treat", "done", "TR1", "--on", "2023-11-01")
    done = cli.ok("tartrate", "treat", "done", "TR1", "--on", "2023-11-09")
    assert done["treatment"]["status"] == "done"
    assert done["treatment"]["actual_cost"] == "$600.00"  # defaults to budget
    assert done["treatment"]["variance"] == "$0.00"
    assert done["treatment"]["cost_per_litre"] == "$0.30"
    assert done["stability"] == "treated_unverified"
    err = cli.fails(1, "tartrate", "treat", "done", "TR1")
    assert err["error"] == "illegal_transition"
    err = cli.fails(1, "tartrate", "treat", "cancel", "TR1", "--reason", "too late")
    assert err["error"] == "illegal_transition"
    verified = cond(cli, "TT2", "985", on="2023-11-12")
    assert verified["stability"] == "stable"  # later test verifies
    voided = cli.ok("tartrate", "test", "void", "TT2", "--reason", "wrong lot sampled")
    assert voided["stability"] == "treated_unverified"
    plan(cli, "TR2", "cmc", dose_g_l="0.05", budget="120")
    cli.fails(2, "tartrate", "treat", "cancel", "TR2", "--reason", "")
    cancelled = cli.ok(
        "tartrate",
        "treat",
        "cancel",
        "TR2",
        "--reason",
        "cold stabilisation already booked",
    )["treatment"]
    assert cancelled["status"] == "cancelled"
    assert cancelled["cancel_reason"] == "cold stabilisation already booked"
    planned = cli.ok(
        "tartrate", "treat", "list", "--lot", "L26-CHA", "--status", "planned"
    )["treatments"]
    assert planned == []
    by_kind = cli.ok("tartrate", "treat", "list", "--kind", "cold_stabilisation")[
        "treatments"
    ]
    assert [t["code"] for t in by_kind] == ["TR1"]
    err = cli.fails(2, "tartrate", "treat", "done", "NOPE")
    assert err["error"] == "not_found"


def test_lot_spend_and_cost_per_litre(cli: Cli) -> None:
    seed(cli)
    cond(cli, "TT1", "900", on="2023-11-01")
    plan(cli, "TR1", "electrodialysis", volume_l="1000", budget="500", on="2023-11-02")
    done = cli.ok(
        "tartrate", "treat", "done", "TR1", "--actual-cost", "450", "--on", "2023-11-05"
    )["treatment"]
    assert done["variance"] == "-$50.00"
    assert done["cost_per_litre"] == "$0.45"
    plan(cli, "TR2", "cold_stabilisation", temp_c="-4", budget="600", on="2023-11-06")
    cli.ok("tartrate", "treat", "done", "TR2", "--on", "2023-11-13")
    plan(cli, "TR3", "cmc", dose_g_l="0.05", budget="120")
    lot = lot_view(cli)
    assert lot["lot"]["volume_l"] == "2000"
    assert lot["lot"]["variety_name"] == "Chardonnay"
    assert lot["spend"] == "$1,050.00"
    assert lot["planned_budget"] == "$120.00"
    # 1000 L electrodialysis + whole 2000 L cold treatment.
    assert lot["treated_volume_l"] == "3000"
    assert lot["cost_per_litre_treated"] == "$0.35"
    assert (lot["treatments_done"], lot["treatments_planned"]) == (2, 1)
    assert lot["stability"] == "treated_unverified"
    assert lot["latest_treatment"]["code"] == "TR2"
    err = cli.fails(2, "tartrate", "lot", "--lot", "NOPE")
    assert err["error"] == "not_found"


def test_report_across_ageing_and_ready_lots(cli: Cli) -> None:
    seed(cli)
    add_lot(cli, "L-STABLE", volume="1000")
    add_lot(cli, "L-TREATED", volume="500")
    add_lot(cli, "L-BORDER", volume="800")
    add_lot(cli, "L-UNTESTED", status="ageing", volume="600")
    add_lot(cli, "L-MUST", status="must", volume="900")
    cond(cli, "TT1", "900", on="2023-11-01")  # CHA unstable
    cond(cli, "TT2", "990", lot="L-STABLE", on="2023-11-01")
    cond(cli, "TT3", "960", lot="L-BORDER", on="2023-11-01")
    cond(cli, "TT4", "900", lot="L-TREATED", on="2023-11-01")
    plan(
        cli,
        "TR1",
        "cmc",
        dose_g_l="0.05",
        budget="80",
        lot="L-TREATED",
        on="2023-11-02",
    )
    cli.ok(
        "tartrate", "treat", "done", "TR1", "--actual-cost", "75", "--on", "2023-11-04"
    )
    plan(
        cli,
        "TR2",
        "cold_stabilisation",
        temp_c="-4",
        budget="600",
        due="2023-12-01",
        on="2023-11-20",
    )
    report = cli.ok("tartrate", "report", "--as-of", "2023-12-10")
    assert report["as_of"] == "2023-12-10"
    assert report["lots_considered"] == 5  # the must lot is excluded
    assert report["lots_by_stability"] == {
        "stable": 1,
        "borderline": 1,
        "unstable": 1,
        "treated_unverified": 1,
        "untested": 1,
    }
    assert report["volume_l_by_stability"]["unstable"] == "2000"
    assert report["volume_l_by_stability"]["stable"] == "1000"
    assert [x["lot_code"] for x in report["unstable_lots"]] == ["L26-CHA"]
    assert report["unstable_lots"][0]["latest_verdict"] == "unstable"
    assert [x["lot_code"] for x in report["borderline_lots"]] == ["L-BORDER"]
    treated = report["treated_unverified_lots"]
    assert [x["lot_code"] for x in treated] == ["L-TREATED"]
    assert [x["lot_code"] for x in report["untested_lots"]] == ["L-UNTESTED"]
    assert [t["code"] for t in report["overdue_treatments"]] == ["TR2"]
    assert report["tests_recorded"] == 4
    assert report["spend"] == "$75.00"
    assert report["planned_budget"] == "$600.00"
    early = cli.ok("tartrate", "report", "--as-of", "2023-11-25")
    assert early["overdue_treatments"] == []  # before the due date
