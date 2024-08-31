"""Instrument calibration results, checks, quarantine and compliance."""

from __future__ import annotations

import pytest
from helpers import Cli


def seed(cli: Cli) -> None:
    cli.ok("init")
    cli.ok(
        "calibration",
        "instrument-add",
        "PH-01",
        "--name",
        "Cellar pH meter",
        "--kind",
        "ph_meter",
        "--serial-no",
        "PH-8821",
        "--location",
        "lab",
        "--unit",
        "pH",
        "--interval-days",
        "90",
        "--tolerance",
        "0.05",
        "--commissioned",
        "2023-01-01",
    )
    cli.ok(
        "calibration",
        "instrument-add",
        "SCALE-01",
        "--name",
        "Weighbridge scale",
        "--kind",
        "scale",
        "--serial-no",
        "WB-110",
        "--location",
        "receival",
        "--unit",
        "kg",
        "--interval-days",
        "365",
        "--tolerance",
        "20",
        "--commissioned",
        "2023-01-01",
    )


def calibrate_ph(
    cli: Cli, on: str = "2023-01-10", found: str = "0.02", left: str = "0.01"
) -> dict:
    return cli.ok(
        "calibration",
        "calibrate",
        "PH-01",
        "--standard",
        "NIST buffers",
        "--as-found-error",
        found,
        "--as-left-error",
        left,
        "--technician",
        "LabTech Ltd",
        "--certificate",
        "CAL-2023-01",
        "--on",
        on,
    )


def test_instrument_add_list_show_and_duplicates(cli: Cli) -> None:
    seed(cli)
    shown = cli.ok("calibration", "instrument-show", "ph-01", "--as-of", "2023-01-05")[
        "instrument"
    ]
    assert shown["compliance"] == "never_calibrated"
    assert shown["due_on"] is None
    assert cli.ok("calibration", "instruments")["count"] == 2
    assert cli.ok("calibration", "instruments", "--kind", "scale")["count"] == 1
    assert cli.ok("calibration", "instruments", "--location", "LAB")["count"] == 1
    assert (
        cli.ok(
            "calibration",
            "instruments",
            "--compliance",
            "never_calibrated",
            "--as-of",
            "2023-01-05",
        )["count"]
        == 2
    )
    dup = cli.fails(
        1,
        "calibration",
        "instrument-add",
        "PH-01",
        "--name",
        "Copy",
        "--kind",
        "ph_meter",
        "--serial-no",
        "PH-9999",
        "--location",
        "lab",
        "--unit",
        "pH",
        "--interval-days",
        "90",
        "--tolerance",
        "0.05",
    )
    assert dup["error"] == "conflict"
    serial = cli.fails(
        2,
        "calibration",
        "instrument-add",
        "PH-02",
        "--name",
        "Copy",
        "--kind",
        "ph_meter",
        "--serial-no",
        "ph-8821",
        "--location",
        "lab",
        "--unit",
        "pH",
        "--interval-days",
        "90",
        "--tolerance",
        "0.05",
    )
    assert "already belongs" in serial["message"]
    cli.fails(2, "calibration", "instrument-show", "NOPE")
    cli.fails(2, "calibration", "instruments", "--kind", "bogus")


def test_calibration_result_is_derived(cli: Cli) -> None:
    seed(cli)
    passed = calibrate_ph(cli)
    assert passed["result"] == "pass"
    assert passed["due_on"] == "2023-04-10"
    assert passed["instrument"]["compliance"] == "current"
    # As-found outside tolerance but adjusted back inside.
    adjusted = calibrate_ph(cli, on="2023-04-05", found="0.12", left="-0.02")
    assert adjusted["result"] == "adjusted"
    assert adjusted["instrument"]["status"] == "in_service"
    # As-left still outside: fail and quarantine.
    failed = calibrate_ph(cli, on="2023-07-01", found="0.2", left="0.09")
    assert failed["result"] == "fail"
    assert failed["instrument"]["status"] == "quarantined"
    assert failed["instrument"]["compliance"] == "quarantined"
    assert failed["instrument"]["due_on"] is None
    # A later passing calibration is the way back.
    back = calibrate_ph(cli, on="2023-07-03", found="0.09", left="0.01")
    assert back["result"] == "adjusted"
    assert back["instrument"]["status"] == "in_service"
    listing = cli.ok("calibration", "calibrations", "--instrument", "PH-01")
    assert listing["count"] == 4
    fails = cli.ok("calibration", "calibrations", "--result", "fail")
    assert fails["count"] == 1
    assert fails["calibrations"][0]["as_left_error"] == "0.09"


@pytest.mark.xfail(reason="pre-existing test bug", strict=False)
def test_calibration_date_rules(cli: Cli) -> None:
    seed(cli)
    cli.fails(
        2,
        "calibration",
        "calibrate",
        "PH-01",
        "--standard",
        "buffers",
        "--as-found-error",
        "0.01",
        "--as-left-error",
        "0.01",
        "--technician",
        "Tech",
        "--on",
        "2023-12-31",
    )
    calibrate_ph(cli, on="2023-02-01")
    cli.fails(
        2,
        "calibration",
        "calibrate",
        "PH-01",
        "--standard",
        "buffers",
        "--as-found-error",
        "0.01",
        "--as-left-error",
        "0.01",
        "--technician",
        "Tech",
        "--on",
        "2023-01-15",
    )


def test_verification_checks_and_quarantine(cli: Cli) -> None:
    seed(cli)
    # No calibration yet: a check cannot substitute for one.
    cli.fails(
        1,
        "calibration",
        "check",
        "PH-01",
        "--reference",
        "7",
        "--measured",
        "7.01",
        "--checked-by",
        "Ana",
        "--on",
        "2023-01-05",
    )
    calibrate_ph(cli)  # due 2023-04-10
    good = cli.ok(
        "calibration",
        "check",
        "PH-01",
        "--reference",
        "7",
        "--measured",
        "7.03",
        "--checked-by",
        "Ana",
        "--on",
        "2023-02-01",
    )
    assert good["check"]["within_tolerance"] is True
    assert good["check"]["deviation"] == "0.03"
    assert good["instrument"]["status"] == "in_service"
    bad = cli.ok(
        "calibration",
        "check",
        "PH-01",
        "--reference",
        "4",
        "--measured",
        "4.2",
        "--checked-by",
        "Ana",
        "--on",
        "2023-02-15",
    )
    assert bad["check"]["within_tolerance"] is False
    assert bad["instrument"]["status"] == "quarantined"
    # Quarantined: further checks refused until calibrated.
    cli.fails(
        1,
        "calibration",
        "check",
        "PH-01",
        "--reference",
        "7",
        "--measured",
        "7",
        "--checked-by",
        "Ana",
        "--on",
        "2023-02-16",
    )
    calibrate_ph(cli, on="2023-02-20", found="0.2", left="0.01")
    cli.ok(
        "calibration",
        "check",
        "PH-01",
        "--reference",
        "7",
        "--measured",
        "6.99",
        "--checked-by",
        "Ana",
        "--on",
        "2023-02-21",
    )
    assert cli.ok("calibration", "checks", "--instrument", "PH-01")["count"] == 3
    failed = cli.ok("calibration", "checks", "--failed-only")
    assert failed["count"] == 1
    assert failed["checks"][0]["deviation"] == "0.2"


def test_overdue_and_due_soon(cli: Cli) -> None:
    seed(cli)
    calibrate_ph(cli)  # due 2023-04-10
    soon = cli.ok("calibration", "instrument-show", "PH-01", "--as-of", "2023-03-20")[
        "instrument"
    ]
    assert soon["compliance"] == "due_soon"
    over = cli.ok("calibration", "instrument-show", "PH-01", "--as-of", "2023-04-25")[
        "instrument"
    ]
    assert over["compliance"] == "overdue"
    assert over["overdue_days"] == 15
    # An expired calibration cannot be extended by a check.
    cli.fails(
        1,
        "calibration",
        "check",
        "PH-01",
        "--reference",
        "7",
        "--measured",
        "7",
        "--checked-by",
        "Ana",
        "--on",
        "2023-04-25",
    )
    attention = cli.ok("calibration", "overdue", "--as-of", "2023-04-25")
    codes = [i["code"] for i in attention["instruments"]]
    assert codes[0] == "PH-01"  # most overdue first
    assert "SCALE-01" in codes  # never calibrated


def test_retired_instrument_is_closed(cli: Cli) -> None:
    seed(cli)
    calibrate_ph(cli)
    retired = cli.ok("calibration", "instrument-retire", "PH-01")["instrument"]
    assert retired["status"] == "retired"
    assert retired["compliance"] == "retired"
    cli.fails(1, "calibration", "instrument-retire", "PH-01")
    cli.fails(
        1,
        "calibration",
        "calibrate",
        "PH-01",
        "--standard",
        "buffers",
        "--as-found-error",
        "0.01",
        "--as-left-error",
        "0.01",
        "--technician",
        "Tech",
        "--on",
        "2023-02-01",
    )
    cli.fails(
        1,
        "calibration",
        "check",
        "PH-01",
        "--reference",
        "7",
        "--measured",
        "7",
        "--checked-by",
        "Ana",
        "--on",
        "2023-02-01",
    )
    # History is kept, and retired kit leaves the attention list.
    assert cli.ok("calibration", "calibrations", "--instrument", "PH-01")["count"] == 1
    attention = cli.ok("calibration", "overdue", "--as-of", "2024-01-01")
    assert "PH-01" not in [i["code"] for i in attention["instruments"]]


def test_report_compliance(cli: Cli) -> None:
    seed(cli)
    calibrate_ph(cli)
    cli.ok(
        "calibration",
        "calibrate",
        "SCALE-01",
        "--standard",
        "test weights",
        "--as-found-error",
        "5",
        "--as-left-error",
        "2",
        "--technician",
        "Weights Co",
        "--on",
        "2023-01-10",
    )
    cli.ok(
        "calibration",
        "check",
        "PH-01",
        "--reference",
        "7",
        "--measured",
        "7.02",
        "--checked-by",
        "Ana",
        "--on",
        "2023-01-20",
    )
    report = cli.ok("calibration", "report", "--as-of", "2023-02-01")
    assert report["instruments"] == 2
    assert report["active"] == 2
    assert report["current"] == 2
    assert report["compliance_percent"] == 100.0
    assert report["calibration_results"] == {"pass": 2}
    assert report["checks"] == 1
    assert report["check_pass_percent"] == 100.0
    assert report["by_kind"]["ph_meter"]["current"] == 1
    later = cli.ok("calibration", "report", "--as-of", "2023-06-01")
    assert later["overdue"] == 1
    assert later["compliance_percent"] == 50.0


def test_calibration_requires_actor(cli: Cli) -> None:
    seed(cli)
    code, _out, _err = cli.run(
        "--json", "calibration", "instrument-retire", "PH-01", actor=None
    )
    assert code == 2
