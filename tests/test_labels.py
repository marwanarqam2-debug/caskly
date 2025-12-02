"""Label approvals: market checklists, tolerances, print stock."""

from __future__ import annotations

from typing import Any

import pytest
from helpers import Cli

from caskly.labels import tolerance_x10


@pytest.fixture()
def cli(tmp_path: Any, capsys: pytest.CaptureFixture[str]) -> Cli:
    c = Cli(tmp_path / "caskly.db", capsys)
    c.ok("init")
    return c


def draft(
    cli: Cli, code: str = "LBL-EU-1", expect: int = 0, **over: str
) -> dict[str, Any]:
    args = {
        "--wine": "Estate Cabernet",
        "--vintage": "2021",
        "--market": "eu",
        "--language": "en",
        "--declared-abv": "13.5",
        "--measured-abv": "13.7",
        "--net-ml": "750",
        "--allergens": "sulfites",
        "--so2-mg-l": "85",
        "--elements": "ingredients,nutrition,qr",
        "--qr-url": "https://estate.example/wines/cabernet-2021",
        "--on": "2026-01-05",
    }
    args.update({("--" + k.replace("_", "-")): v for k, v in over.items()})
    argv = ["labels", "add", code]
    for key, value in args.items():
        if value:
            argv += [key, value]
    return cli.fails(expect, *argv) if expect else cli.ok(*argv)


def approved(cli: Cli, code: str = "LBL-EU-1", **over: str) -> dict[str, Any]:
    draft(cli, code, **over)
    cli.ok("labels", "submit", code, "--on", "2026-01-06")
    return cli.ok("labels", "approve", code, "--on", "2026-01-20")


def test_tolerance_bands_are_pure_arithmetic() -> None:
    assert tolerance_x10("eu", 137) == 5
    assert tolerance_x10("us", 140) == 10  # at 14% the narrow band holds
    assert tolerance_x10("us", 141) == 15  # above it, a point and a half
    assert tolerance_x10("au", 150) == 15


def test_draft_may_be_incomplete_but_submission_may_not(cli: Cli) -> None:
    design = draft(cli, elements="", qr_url="", allergens="")["design"]
    assert design["status"] == "draft"
    problems = " ".join(design["submission_problems"])
    assert "sulfites are not declared" in problems
    assert "ingredients" in problems
    assert "qr-url" in problems
    err = cli.fails(2, "labels", "submit", "LBL-EU-1")
    assert "not submittable" in err["message"]
    cli.ok(
        "labels",
        "amend",
        "LBL-EU-1",
        "--allergens",
        "sulfites",
        "--elements",
        "ingredients,nutrition,qr",
        "--qr-url",
        "https://estate.example/wines/cabernet-2021",
    )
    submitted = cli.ok("labels", "submit", "LBL-EU-1", "--on", "2026-01-06")
    assert submitted["design"]["status"] == "in_review"
    assert submitted["design"]["submission_problems"] == []


def test_alcohol_tolerance_is_the_markets_not_the_estates(cli: Cli) -> None:
    # 13.5 declared against 14.2 measured: outside the EU half point.
    draft(cli, measured_abv="14.2")
    err = cli.fails(2, "labels", "submit", "LBL-EU-1")
    assert "outside the eu tolerance" in err["message"]
    cli.ok("labels", "amend", "LBL-EU-1", "--declared-abv", "14")
    assert cli.ok("labels", "submit", "LBL-EU-1")["design"]["status"] == "in_review"
    # The same gap is lawful in the US above 14%.
    design = approved(
        cli,
        "LBL-US-1",
        market="us",
        language="en",
        elements="warning",
        qr_url="",
        declared_abv="14",
        measured_abv="15.4",
    )["design"]
    assert design["status"] == "approved"


def test_nominal_quantity_must_be_lawful_in_that_market(cli: Cli) -> None:
    draft(cli, "LBL-JP-1", market="jp", elements="importer", qr_url="", net_ml="720")
    assert cli.ok("labels", "submit", "LBL-JP-1")["design"]["status"] == "in_review"
    draft(cli, net_ml="720")  # a Japanese size is not an EU size
    err = cli.fails(2, "labels", "submit", "LBL-EU-1")
    assert "not a lawful eu quantity" in err["message"]


def test_sulfite_declaration_follows_the_so2_threshold(cli: Cli) -> None:
    draft(cli, allergens="", so2_mg_l="10")  # at the threshold, no duty
    assert cli.ok("labels", "submit", "LBL-EU-1")["design"]["status"] == "in_review"
    draft(cli, "LBL-EU-2", allergens="", so2_mg_l="11")
    err = cli.fails(2, "labels", "submit", "LBL-EU-2")
    assert "sulfites are not declared" in err["message"]


def test_rejection_keeps_the_objection_and_allows_a_fix(cli: Cli) -> None:
    draft(cli)
    cli.ok("labels", "submit", "LBL-EU-1", "--on", "2026-01-06")
    rejected = cli.ok(
        "labels",
        "reject",
        "LBL-EU-1",
        "--reason",
        "nutrition panel rounds energy the wrong way",
        "--on",
        "2026-01-15",
    )["design"]
    assert rejected["status"] == "rejected"
    assert "nutrition panel" in rejected["decision_reason"]
    err = cli.fails(1, "labels", "approve", "LBL-EU-1")
    assert "only an in-review" in err["message"]
    cli.ok("labels", "amend", "LBL-EU-1", "--declared-abv", "13.5")
    cli.ok("labels", "submit", "LBL-EU-1", "--on", "2026-01-16")
    assert cli.ok("labels", "approve", "LBL-EU-1")["design"]["status"] == "approved"


def test_revision_supersedes_only_on_approval(cli: Cli) -> None:
    approved(cli)
    err = draft(cli, "LBL-EU-1B", expect=2, supersedes="LBL-EU-1", vintage="2022")
    assert "keeps the wine, vintage and market" in err["message"]
    revision = draft(cli, "LBL-EU-1B", supersedes="LBL-EU-1", declared_abv="13.5")[
        "design"
    ]
    assert revision["version_no"] == 2
    shown = cli.ok("labels", "show", "LBL-EU-1")["design"]
    assert shown["status"] == "approved"  # still the lawful label
    cli.ok("labels", "submit", "LBL-EU-1B", "--on", "2026-02-01")
    cli.ok("labels", "approve", "LBL-EU-1B", "--on", "2026-02-10")
    assert cli.ok("labels", "show", "LBL-EU-1")["design"]["status"] == "superseded"
    assert cli.ok("labels", "show", "LBL-EU-1B")["design"]["status"] == "approved"


def test_prints_and_draws_keep_exact_stock(cli: Cli) -> None:
    draft(cli)
    err = cli.fails(
        1,
        "labels",
        "print",
        "LBL-EU-1",
        "--quantity",
        "1000",
        "--printer",
        "LabelCo",
        "--unit-cost",
        "0.12",
    )
    assert "only from an approved" in err["message"]
    cli.ok("labels", "submit", "LBL-EU-1")
    cli.ok("labels", "approve", "LBL-EU-1")
    printed = cli.ok(
        "labels",
        "print",
        "LBL-EU-1",
        "--quantity",
        "10000",
        "--printer",
        "LabelCo",
        "--unit-cost",
        "0.12",
        "--on",
        "2026-01-25",
    )["design"]
    assert printed["labels_on_hand"] == 10000
    assert printed["stock_value"] == "$1,200.00"
    err = cli.fails(
        2,
        "labels",
        "draw",
        "LBL-EU-1",
        "--kind",
        "use",
        "--quantity",
        "10001",
    )
    assert "passes the 10000 on hand" in err["message"]
    err = cli.fails(
        2,
        "labels",
        "draw",
        "LBL-EU-1",
        "--kind",
        "waste",
        "--quantity",
        "10",
    )
    assert "reason" in err["message"]
    drawn = cli.ok(
        "labels",
        "draw",
        "LBL-EU-1",
        "--kind",
        "use",
        "--quantity",
        "9400",
        "--purpose",
        "bottling run B-114",
    )["design"]
    assert drawn["labels_on_hand"] == 600
    wasted = cli.ok(
        "labels",
        "draw",
        "LBL-EU-1",
        "--kind",
        "waste",
        "--quantity",
        "600",
        "--reason",
        "applicator misfeed",
    )["design"]
    assert wasted["labels_on_hand"] == 0
    assert wasted["waste_pct"] == 6.0
    assert "waste-high" in wasted["flags"]
    assert "label-stock-low" in wasted["flags"]


def test_retire_refuses_stranded_printed_labels(cli: Cli) -> None:
    approved(cli)
    cli.ok(
        "labels",
        "print",
        "LBL-EU-1",
        "--quantity",
        "2000",
        "--printer",
        "LabelCo",
        "--unit-cost",
        "0.10",
    )
    err = cli.fails(2, "labels", "retire", "LBL-EU-1", "--reason", "market exited")
    assert "remain on hand" in err["message"]
    cli.ok(
        "labels",
        "draw",
        "LBL-EU-1",
        "--kind",
        "waste",
        "--quantity",
        "2000",
        "--reason",
        "market exited, labels destroyed",
    )
    retired = cli.ok("labels", "retire", "LBL-EU-1", "--reason", "market exited")[
        "design"
    ]
    assert retired["status"] == "retired"


def test_report_counts_markets_stock_and_stale_reviews(cli: Cli) -> None:
    approved(cli)
    cli.ok(
        "labels",
        "print",
        "LBL-EU-1",
        "--quantity",
        "5000",
        "--printer",
        "LabelCo",
        "--unit-cost",
        "0.12",
    )
    cli.ok(
        "labels",
        "draw",
        "LBL-EU-1",
        "--kind",
        "use",
        "--quantity",
        "4000",
    )
    draft(cli, "LBL-US-1", market="us", elements="warning", qr_url="")
    cli.ok("labels", "submit", "LBL-US-1", "--on", "2026-01-06")
    report = cli.ok("labels", "report", "--as-of", "2026-03-01")
    assert report["designs"] == 2
    assert report["approved"] == 1
    assert report["in_review"] == 1
    assert report["by_market"]["eu"] == 1
    assert report["labels_on_hand"] == 1000
    assert report["labels_used"] == 4000
    assert report["stock_value"] == "$120.00"
    flagged = {v["code"]: v["flags"] for v in report["flagged"]}
    assert "review-stale" in flagged["LBL-US-1"]
    kinds = cli.ok("labels", "kinds")
    assert kinds["tolerance_pct"]["eu"] == "0.5"
    assert kinds["required_elements"]["eu"] == ["ingredients", "nutrition", "qr"]
    listed = cli.ok("labels", "list", "--market", "eu")["designs"]
    assert [d["code"] for d in listed] == ["LBL-EU-1"]
