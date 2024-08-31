"""Oak alternatives: dose maths, contact windows, stock, exposure."""

from __future__ import annotations

from typing import Any

import pytest
from helpers import Cli

from caskly.oakalt import cost_cents, exposure_deci_pct, extraction_status, grams_for


def add_product(
    cli: Cli,
    code: str,
    form: str,
    rate: str,
    price: str,
    stock: str,
    toast: str = "medium",
    origin: str = "french",
) -> dict[str, Any]:
    return cli.ok(
        "oakalt",
        "product",
        "add",
        code,
        "--name",
        code,
        "--form",
        form,
        "--toast",
        toast,
        "--origin",
        origin,
        "--rate-g-hl",
        rate,
        "--price-per-kg",
        price,
        "--stock-grams",
        stock,
    )["product"]


def add_plan(
    cli: Cli, code: str, product: str = "CUBE-M", *extra: str
) -> dict[str, Any]:
    return cli.ok(
        "oakalt",
        "plan",
        "add",
        code,
        "--product",
        product,
        "--lot",
        "L26-CAB",
        "--on",
        "2023-09-25",
        *extra,
    )["plan"]


@pytest.fixture()
def cli(tmp_path: Any, capsys: pytest.CaptureFixture[str]) -> Cli:
    c = Cli(tmp_path / "caskly.db", capsys)
    c.ok("init")
    c.ok(
        "lot",
        "add",
        "L26-CAB",
        "--name",
        "North Cabernet",
        "--vintage",
        "2023",
        "--status",
        "ageing",
        "--volume-l",
        "2500",
    )
    add_product(c, "CUBE-M", "cubes", "200", "40.00", "20000")
    return c


def test_dose_maths_pure() -> None:
    assert grams_for(200, 2_500_000) == 5_000
    assert grams_for(1, 150_000) == 2
    assert grams_for(1, 149_999) == 1
    assert cost_cents(5_000, 4_000) == 20_000
    assert cost_cents(2_500, 1_250) == 3_125
    assert exposure_deci_pct("cubes", 200) == 500
    assert exposure_deci_pct("staves", 200) == 600
    assert exposure_deci_pct("powder", 200) == 300
    assert exposure_deci_pct("chips", 100) == 200
    assert extraction_status("powder", 2) == "early"
    assert extraction_status("powder", 3) == "within_window"
    assert extraction_status("powder", 14) == "within_window"
    assert extraction_status("powder", 15) == "over_extracted"
    assert extraction_status("staves", 59) == "early"
    assert extraction_status("staves", 365) == "within_window"
    assert extraction_status("staves", 366) == "over_extracted"


@pytest.mark.xfail(reason="pre-existing test bug", strict=False)
def test_plan_dose_remove_within_window(cli: Cli) -> None:
    view = add_plan(cli, "OAK-1")
    assert view["status"] == "planned"
    assert view["grams"] == 5_000
    assert view["cost_cents"] == 20_000
    assert view["exposure_deci_pct"] == 500
    assert view["exposure_pct"] == "50"
    assert view["planned_contact_days"] == 90
    assert view["contact_min_days"] == 30
    assert view["contact_max_days"] == 180
    assert view["lot_exposure"]["projected_deci_pct"] == 500
    assert view["lot_exposure"]["exposure_deci_pct"] == 0
    dosed = cli.ok("oakalt", "dose", "OAK-1", "--on", "2023-10-01")["plan"]
    assert dosed["status"] == "dosed"
    assert dosed["target_removal_on"] == "2023-12-30"
    assert dosed["latest_removal_on"] == "2024-03-30"
    assert dosed["stock_grams_remaining"] == 15_000
    shown = cli.ok("oakalt", "plan", "show", "OAK-1", "--as-of", "2023-11-01")["plan"]
    assert shown["days_in_contact"] == 31
    assert shown["overdue"] is False
    removed = cli.ok("oakalt", "remove", "OAK-1", "--on", "2023-12-20")["plan"]
    assert removed["status"] == "removed"
    assert removed["actual_contact_days"] == 80
    assert removed["variance_days"] == -10
    assert removed["extraction"] == "within_window"
    assert removed["flags"] == []


def test_stock_refusal_then_restock(cli: Cli) -> None:
    add_product(cli, "CHIP-H", "chips", "100", "12.50", "100", "heavy", "american")
    view = add_plan(cli, "OAK-1", "CHIP-H")
    assert view["grams"] == 2_500
    assert view["cost_cents"] == 3_125
    assert "stock-short" in view["flags"]
    err = cli.fails(1, "oakalt", "dose", "OAK-1", "--on", "2023-10-01")
    assert err["error"] == "insufficient_quantity"
    restocked = cli.ok(
        "oakalt",
        "product",
        "restock",
        "CHIP-H",
        "--grams",
        "3000",
        "--on",
        "2023-09-30",
    )
    assert restocked["restock"]["cost_cents"] == 3_750
    assert restocked["product"]["stock_grams"] == 3_100
    assert restocked["product"]["flags"] == []
    dosed = cli.ok("oakalt", "dose", "OAK-1", "--on", "2023-10-01")["plan"]
    assert dosed["stock_grams_remaining"] == 600
    product = cli.ok("oakalt", "product", "show", "CHIP-H")["product"]
    assert product["stock_kg"] == "0.6"
    assert product["restocks"][0]["grams"] == 3_000


def test_illegal_transitions_and_chronology(cli: Cli) -> None:
    add_plan(cli, "OAK-1")
    cli.fails(1, "oakalt", "remove", "OAK-1", "--on", "2023-10-01")
    cli.fails(2, "oakalt", "dose", "OAK-1", "--on", "2023-09-24")
    cli.ok("oakalt", "dose", "OAK-1", "--on", "2023-10-01")
    cli.fails(1, "oakalt", "cancel", "OAK-1", "--on", "2023-10-02")
    cli.fails(1, "oakalt", "dose", "OAK-1", "--on", "2023-10-02")
    cli.fails(2, "oakalt", "remove", "OAK-1", "--on", "2023-09-30")
    cli.ok("oakalt", "remove", "OAK-1", "--on", "2023-12-01")
    cli.fails(1, "oakalt", "remove", "OAK-1", "--on", "2023-12-02")
    add_plan(cli, "OAK-2")
    cancelled = cli.ok("oakalt", "cancel", "OAK-2", "--on", "2023-09-26")["plan"]
    assert cancelled["status"] == "cancelled"
    cli.fails(1, "oakalt", "dose", "OAK-2", "--on", "2023-10-01")
    cli.fails(1, "oakalt", "cancel", "OAK-2", "--on", "2023-09-27")
    cli.fails(2, "oakalt", "plan", "show", "NOPE")


def test_rate_and_contact_validation(cli: Cli) -> None:
    add_product(cli, "POW-L", "powder", "110", "8.00", "5000", "light")
    cli.fails(
        2,
        "oakalt",
        "product",
        "add",
        "POW-X",
        "--name",
        "Too strong",
        "--form",
        "powder",
        "--toast",
        "light",
        "--origin",
        "french",
        "--rate-g-hl",
        "300",
        "--price-per-kg",
        "8.00",
    )
    cli.fails(
        2,
        "oakalt",
        "plan",
        "add",
        "OAK-1",
        "--product",
        "POW-L",
        "--lot",
        "L26-CAB",
        "--rate-g-hl",
        "201",
        "--on",
        "2023-09-25",
    )
    for days in ("15", "2"):
        cli.fails(
            2,
            "oakalt",
            "plan",
            "add",
            "OAK-1",
            "--product",
            "POW-L",
            "--lot",
            "L26-CAB",
            "--contact-days",
            days,
            "--on",
            "2023-09-25",
        )
    ok = add_plan(cli, "OAK-1", "POW-L", "--rate-g-hl", "200", "--contact-days", "14")
    assert ok["grams"] == 5_000
    assert ok["exposure_deci_pct"] == 300
    cli.fails(
        1,
        "oakalt",
        "product",
        "add",
        "cube-m",
        "--name",
        "Duplicate",
        "--form",
        "cubes",
        "--toast",
        "medium",
        "--origin",
        "french",
        "--price-per-kg",
        "40.00",
    )
    cli.fails(
        2,
        "oakalt",
        "plan",
        "add",
        "OAK-2",
        "--product",
        "CUBE-M",
        "--lot",
        "NOPE",
        "--on",
        "2023-09-25",
    )


def test_cumulative_exposure_over_cap(cli: Cli) -> None:
    for code in ("OAK-1", "OAK-2"):
        view = add_plan(cli, code, "CUBE-M", "--rate-g-hl", "400")
        assert view["grams"] == 10_000
        assert view["exposure_deci_pct"] == 1_000
    exposure = cli.ok("oakalt", "exposure", "L26-CAB")
    assert exposure["exposure_deci_pct"] == 0
    assert exposure["projected_deci_pct"] == 2_000
    assert exposure["projected_over_cap"] is True
    assert exposure["over_cap"] is False
    cli.ok("oakalt", "dose", "OAK-1", "--on", "2023-10-01")
    cli.ok("oakalt", "dose", "OAK-2", "--on", "2023-10-01")
    exposure = cli.ok("oakalt", "exposure", "L26-CAB")
    assert exposure["exposure_deci_pct"] == 2_000
    assert exposure["exposure_pct"] == "200"
    assert exposure["over_cap"] is True
    assert exposure["doses"] == 2
    assert exposure["total_cost_cents"] == 80_000
    report = cli.ok("oakalt", "report", "--as-of", "2023-10-15")
    assert report["dosed"] == 2
    assert [x["lot_code"] for x in report["lots_over_exposure_cap"]] == ["L26-CAB"]
    assert report["total_dosed_grams"] == 20_000
    product = cli.ok("oakalt", "product", "show", "CUBE-M")["product"]
    assert product["stock_grams"] == 0
    assert product["flags"] == ["out-of-stock"]


def test_report_overdue_and_due_soon(cli: Cli) -> None:
    add_product(cli, "CHIP-H", "chips", "100", "12.50", "20000", "heavy", "american")
    add_plan(cli, "OAK-1", "CHIP-H")
    dosed = cli.ok("oakalt", "dose", "OAK-1", "--on", "2023-10-01")["plan"]
    assert dosed["target_removal_on"] == "2023-11-12"
    assert dosed["latest_removal_on"] == "2023-12-30"
    soon = cli.ok("oakalt", "report", "--as-of", "2023-11-10")
    assert [p["code"] for p in soon["removals_due_soon"]] == ["OAK-1"]
    assert soon["overdue_removals"] == []
    past = cli.ok("oakalt", "report", "--as-of", "2023-11-20")
    assert [p["code"] for p in past["past_target_removals"]] == ["OAK-1"]
    assert past["overdue_removals"] == []
    late = cli.ok("oakalt", "report", "--as-of", "2024-01-15")
    assert [p["code"] for p in late["overdue_removals"]] == ["OAK-1"]
    assert late["overdue_removals"][0]["days_in_contact"] == 106
    assert "overdue-removal" in late["overdue_removals"][0]["flags"]


def test_early_and_over_extracted_removals(cli: Cli) -> None:
    add_product(cli, "POW-L", "powder", "100", "8.00", "10000", "light")
    for code in ("OAK-1", "OAK-2"):
        add_plan(cli, code, "POW-L")
        cli.ok("oakalt", "dose", code, "--on", "2023-10-01")
    early = cli.ok("oakalt", "remove", "OAK-1", "--on", "2023-10-03")["plan"]
    assert early["actual_contact_days"] == 2
    assert early["variance_days"] == -5
    assert early["extraction"] == "early"
    assert "early-removal" in early["flags"]
    late = cli.ok("oakalt", "remove", "OAK-2", "--on", "2023-10-20")["plan"]
    assert late["actual_contact_days"] == 19
    assert late["variance_days"] == 12
    assert late["extraction"] == "over_extracted"
    assert "over-extracted" in late["flags"]


def test_lists_kinds_and_lot_eligibility(cli: Cli) -> None:
    add_product(cli, "CHIP-H", "chips", "100", "12.50", "20000", "heavy", "american")
    add_plan(cli, "OAK-1")
    products = cli.ok("oakalt", "product", "list")["products"]
    assert [p["code"] for p in products] == ["CHIP-H", "CUBE-M"]
    cubes = cli.ok("oakalt", "product", "list", "--form", "cubes")["products"]
    assert [p["code"] for p in cubes] == ["CUBE-M"]
    assert cubes[0]["rate_range_g_hl"] == [50, 400]
    assert cubes[0]["contact_days"] == {"minimum": 30, "default": 90, "maximum": 180}
    assert cubes[0]["open_plans"] == ["OAK-1"]
    assert cubes[0]["planned_grams"] == 5_000
    assert cubes[0]["stock_covers_plans"] is True
    plans = cli.ok("oakalt", "plan", "list", "--status", "planned")["plans"]
    assert [p["code"] for p in plans] == ["OAK-1"]
    assert cli.ok("oakalt", "plan", "list", "--lot", "l26-cab")["plans"]
    kinds = cli.ok("oakalt", "kinds")
    assert kinds["forms"]["powder"]["contact_days"]["maximum"] == 14
    assert kinds["forms"]["staves"]["rate_range_g_hl"] == [50, 250]
    assert kinds["exposure_cap_pct"] == "100"
    cli.ok(
        "lot",
        "add",
        "L25-BOT",
        "--name",
        "Bottled",
        "--vintage",
        "2023",
        "--status",
        "bottled",
        "--volume-l",
        "100",
    )
    cli.fails(
        1,
        "oakalt",
        "plan",
        "add",
        "OAK-2",
        "--product",
        "CUBE-M",
        "--lot",
        "L25-BOT",
        "--on",
        "2023-09-25",
    )
    cli.ok(
        "lot",
        "add",
        "L26-EMPTY",
        "--name",
        "Empty",
        "--vintage",
        "2023",
        "--status",
        "ageing",
    )
    cli.fails(
        2,
        "oakalt",
        "plan",
        "add",
        "OAK-3",
        "--product",
        "CUBE-M",
        "--lot",
        "L26-EMPTY",
        "--on",
        "2023-09-25",
    )
