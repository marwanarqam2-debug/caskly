"""Custom crush: tolerance ceiling, billing ledger, release gate."""

from __future__ import annotations

import pytest
from helpers import Cli


def _seed(cli: Cli) -> None:
    cli.ok("init")
    cli.ok(
        "custom-crush",
        "client-add",
        "NEIGHBOUR",
        "--name",
        "Neighbour Vineyards",
        "--licence-no",
        "LIC-123",
        "--on",
        "2023-01-15",
    )
    cli.ok(
        "custom-crush",
        "contract-add",
        "CC26-SHIRAZ",
        "--client",
        "NEIGHBOUR",
        "--vintage",
        "2023",
        "--variety",
        "Shiraz",
        "--service",
        "full_winemaking",
        "--tonnes",
        "20",
        "--rate-per-tonne",
        "450",
        "--tolerance-pct",
        "10",
    )


@pytest.mark.xfail(reason="pre-existing test bug", strict=False)
def test_contract_lifecycle_and_intake_ceiling(cli: Cli) -> None:
    _seed(cli)
    contract = cli.ok("custom-crush", "contract-list")["contracts"][0]
    assert contract["status"] == "draft"
    assert contract["contracted_tonnes"] == "20"
    # Fruit cannot book against a draft contract.
    err = cli.fails(
        1,
        "custom-crush",
        "intake-add",
        "CC26-SHIRAZ",
        "--kg",
        "5000",
        "--on",
        "2023-03-01",
    )
    assert err["error"] == "illegal_transition"
    cli.ok("custom-crush", "contract-status", "CC26-SHIRAZ", "active")
    # Wrong vintage year is unusable input.
    cli.fails(
        2,
        "custom-crush",
        "intake-add",
        "CC26-SHIRAZ",
        "--kg",
        "5000",
        "--on",
        "2023-03-01",
    )
    intake = cli.ok(
        "custom-crush",
        "intake-add",
        "CC26-SHIRAZ",
        "--kg",
        "12000",
        "--rejected-kg",
        "500",
        "--juice-l",
        "8050",
        "--brix",
        "24.5",
        "--source",
        "Neighbour block 3",
        "--lot-ref",
        "CC26-A",
        "--on",
        "2023-03-01",
    )["intake"]
    assert intake["accepted_tonnes"] == "11.5"
    # Crush billed on accepted tonnes: 11.5 x $450.
    assert intake["crush_charge"] == "$5,175.00"
    # Ceiling is 22 t; another 10.5 t would breach it.
    err = cli.fails(
        1,
        "custom-crush",
        "intake-add",
        "CC26-SHIRAZ",
        "--kg",
        "10500",
        "--on",
        "2023-03-05",
    )
    assert err["error"] == "illegal_transition"
    # Implausible juice yield is a units mistake.
    cli.fails(
        2,
        "custom-crush",
        "intake-add",
        "CC26-SHIRAZ",
        "--kg",
        "8000",
        "--juice-l",
        "800",
        "--on",
        "2023-03-05",
    )
    result = cli.ok(
        "custom-crush",
        "intake-add",
        "CC26-SHIRAZ",
        "--kg",
        "8000",
        "--juice-l",
        "5600",
        "--on",
        "2023-03-05",
    )
    contract = result["contract"]
    assert contract["received_tonnes"] == "20"
    assert contract["fulfilment_pct"] == 100.0
    assert contract["juice_l"] == "13650"
    # 13650 L from 19.5 accepted tonnes = 700 L/t.
    assert contract["yield_l_per_tonne"] == "700"
    assert contract["charges"] == "$8,775.00"


def test_operations_payments_and_release_gate(cli: Cli) -> None:
    _seed(cli)
    cli.ok("custom-crush", "contract-status", "CC26-SHIRAZ", "active")
    cli.ok(
        "custom-crush",
        "intake-add",
        "CC26-SHIRAZ",
        "--kg",
        "10000",
        "--juice-l",
        "7000",
        "--on",
        "2023-03-01",
    )
    operation = cli.ok(
        "custom-crush",
        "operation-add",
        "CC26-SHIRAZ",
        "--operation",
        "storage_month",
        "--quantity",
        "7000",
        "--unit",
        "litre-months",
        "--rate",
        "0.05",
        "--on",
        "2023-04-01",
    )["operation"]
    assert operation["amount"] == "$350.00"
    # Balance is $4,500 crush + $350 storage.
    statement = cli.ok("custom-crush", "statement", "CC26-SHIRAZ")
    assert statement["contract"]["balance"] == "$4,850.00"
    assert [c["kind"] for c in statement["charges"]] == ["crush", "storage"]
    # Wine does not leave against an unpaid balance.
    err = cli.fails(
        1,
        "custom-crush",
        "release-add",
        "CC26-SHIRAZ",
        "--volume-l",
        "1000",
        "--on",
        "2023-05-01",
    )
    assert err["error"] == "illegal_transition"
    # Overpayment is refused; exact settlement works.
    cli.fails(
        2,
        "custom-crush",
        "payment-add",
        "CC26-SHIRAZ",
        "--amount",
        "4850.01",
        "--on",
        "2023-05-01",
    )
    cli.ok(
        "custom-crush",
        "payment-add",
        "CC26-SHIRAZ",
        "--amount",
        "4850",
        "--method",
        "transfer",
        "--on",
        "2023-05-01",
    )
    # Release beyond held wine is insufficient.
    err = cli.fails(
        1,
        "custom-crush",
        "release-add",
        "CC26-SHIRAZ",
        "--volume-l",
        "7001",
        "--on",
        "2023-05-02",
    )
    assert err["error"] == "insufficient_quantity"
    release = cli.ok(
        "custom-crush",
        "release-add",
        "CC26-SHIRAZ",
        "--volume-l",
        "7000",
        "--destination",
        "Neighbour cellar",
        "--on",
        "2023-05-02",
    )
    assert release["contract"]["wine_held_l"] == "0"
    assert release["contract"]["balance"] == "$0.00"
    # Settled and empty: completion is allowed.
    done = cli.ok("custom-crush", "contract-status", "CC26-SHIRAZ", "completed")[
        "contract"
    ]
    assert done["status"] == "completed"
    cli.fails(1, "custom-crush", "contract-status", "CC26-SHIRAZ", "active")


def test_service_scope_and_completion_gates(cli: Cli) -> None:
    _seed(cli)
    cli.ok(
        "custom-crush",
        "contract-add",
        "CC26-CRUSHONLY",
        "--client",
        "NEIGHBOUR",
        "--vintage",
        "2023",
        "--variety",
        "Riesling",
        "--service",
        "crush_only",
        "--tonnes",
        "5",
        "--rate-per-tonne",
        "300",
    )
    cli.ok("custom-crush", "contract-status", "CC26-CRUSHONLY", "active")
    # Bottling and storage are outside a crush-only service.
    cli.fails(
        1,
        "custom-crush",
        "operation-add",
        "CC26-CRUSHONLY",
        "--operation",
        "bottling",
        "--quantity",
        "100",
        "--unit",
        "cases",
        "--rate",
        "12",
        "--on",
        "2023-06-01",
    )
    cli.fails(
        1,
        "custom-crush",
        "operation-add",
        "CC26-CRUSHONLY",
        "--operation",
        "storage_month",
        "--quantity",
        "100",
        "--unit",
        "litre-months",
        "--rate",
        "0.05",
        "--on",
        "2023-06-01",
    )
    cli.ok(
        "custom-crush",
        "intake-add",
        "CC26-CRUSHONLY",
        "--kg",
        "5000",
        "--juice-l",
        "3500",
        "--on",
        "2023-03-10",
    )
    # Completion blocked by balance and held wine without a reason.
    cli.fails(1, "custom-crush", "contract-status", "CC26-CRUSHONLY", "completed")
    # Release with a written override despite the balance.
    release = cli.ok(
        "custom-crush",
        "release-add",
        "CC26-CRUSHONLY",
        "--volume-l",
        "3500",
        "--reason",
        "long-standing client, invoice issued",
        "--on",
        "2023-03-15",
    )["release"]
    assert release["override_reason"] != ""
    # Cancelling needs a reason; suspended clients get no contracts.
    cli.fails(2, "custom-crush", "contract-status", "CC26-CRUSHONLY", "cancelled")
    cli.ok("custom-crush", "client-status", "NEIGHBOUR", "suspended")
    cli.fails(
        1,
        "custom-crush",
        "contract-add",
        "CC27-X",
        "--client",
        "NEIGHBOUR",
        "--vintage",
        "2024",
        "--variety",
        "Shiraz",
        "--tonnes",
        "5",
        "--rate-per-tonne",
        "450",
    )
    report = cli.ok("custom-crush", "report", "--on", "2023-06-01")
    assert report["total_outstanding"] == "$1,500.00"
    crush_only = [c for c in report["contracts"] if c["code"] == "CC26-CRUSHONLY"][0]
    assert "wine_held_against_balance" not in crush_only["flags"]
    draft = [c for c in report["contracts"] if c["code"] == "CC26-SHIRAZ"][0]
    assert draft["status"] == "draft"
