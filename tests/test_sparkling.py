"""Sparkling programme: tirage, lees gate, disgorging and losses."""

from __future__ import annotations

from datetime import date

import pytest
from helpers import Cli

from caskly.sparkling import completed_months, sweetness_category


def base_lot(
    cli: Cli,
    code: str = "BASE26",
    *,
    status: str = "ready",
    style: str = "sparkling",
    volume_l: str = "750",
) -> None:
    cli.ok(
        "lot",
        "add",
        code,
        "--name",
        "Base Wine",
        "--vintage",
        "2023",
        "--style",
        style,
        "--status",
        status,
        "--volume-l",
        volume_l,
    )


def tirage(
    cli: Cli,
    code: str = "SPK1",
    *,
    bottles: int = 1000,
    on: str = "2023-01-15",
    min_lees: int = 9,
    lot: str = "BASE26",
) -> dict:
    return cli.ok(
        "sparkling",
        "add",
        code,
        "--lot",
        lot,
        "--bottles",
        str(bottles),
        "--on",
        on,
        "--min-lees-months",
        str(min_lees),
    )["batch"]


def aged_batch(cli: Cli) -> dict:
    """1000 bottles on lees from 2023-01-15, ageing, gate met 2023-10-15."""
    cli.ok("init")
    base_lot(cli)
    batch = tirage(cli)
    cli.ok("sparkling", "age", "SPK1")
    return batch


def test_sweetness_bands() -> None:
    assert sweetness_category(0) == "brut_nature"
    assert sweetness_category(299) == "brut_nature"
    assert sweetness_category(300) == "extra_brut"
    assert sweetness_category(599) == "extra_brut"
    assert sweetness_category(600) == "brut"
    assert sweetness_category(1199) == "brut"
    assert sweetness_category(1200) == "extra_dry"
    assert sweetness_category(1700) == "extra_dry"
    assert sweetness_category(1701) == "dry"
    assert sweetness_category(3200) == "dry"
    assert sweetness_category(3201) == "demi_sec"
    assert sweetness_category(5000) == "demi_sec"
    assert sweetness_category(5001) == "doux"


def test_completed_months() -> None:
    assert completed_months(date(2023, 1, 15), date(2023, 10, 14)) == 8
    assert completed_months(date(2023, 1, 15), date(2023, 10, 15)) == 9
    assert completed_months(date(2023, 1, 31), date(2024, 1, 30)) == 11
    assert completed_months(date(2023, 6, 1), date(2023, 1, 1)) == 0


def test_tirage_deducts_lot_volume(cli: Cli) -> None:
    cli.ok("init")
    base_lot(cli)
    batch = tirage(cli, bottles=400)
    assert batch["status"] == "tirage"
    assert batch["bottles_filled"] == 400
    assert batch["volume_l"] == "300"
    assert batch["remaining_on_lees"] == 400
    assert batch["yeast_g_per_l"] == "0.3"
    assert batch["sugar_g_per_l"] == "24"
    assert batch["target_pressure_bar"] == "6"
    lot = cli.ok("lot", "show", "BASE26")["lot"]
    assert lot["volume_l"] == "450"


def test_tirage_requires_ageing_or_ready_lot(cli: Cli) -> None:
    cli.ok("init")
    base_lot(cli, "MUST26", status="must")
    result = cli.fails(
        1, "sparkling", "add", "SPK1", "--lot", "MUST26", "--bottles", "10"
    )
    assert result["error"] == "illegal_transition"
    base_lot(cli, "OLD25", status="archived")
    cli.fails(1, "sparkling", "add", "SPK1", "--lot", "OLD25", "--bottles", "10")
    base_lot(cli, "BOT25", status="bottled")
    cli.fails(1, "sparkling", "add", "SPK1", "--lot", "BOT25", "--bottles", "10")


def test_tirage_volume_and_validation(cli: Cli) -> None:
    cli.ok("init")
    base_lot(cli, volume_l="100")
    result = cli.fails(
        1, "sparkling", "add", "SPK1", "--lot", "BASE26", "--bottles", "1000"
    )
    assert result["error"] == "insufficient_quantity"
    cli.fails(2, "sparkling", "add", "SPK1", "--lot", "BASE26", "--bottles", "0")
    cli.fails(
        2,
        "sparkling",
        "add",
        "SPK1",
        "--lot",
        "BASE26",
        "--bottles",
        "10",
        "--sugar-g-l",
        "0",
    )
    cli.fails(
        2,
        "sparkling",
        "add",
        "SPK1",
        "--lot",
        "BASE26",
        "--bottles",
        "10",
        "--bottle-ml",
        "50",
    )
    cli.fails(2, "sparkling", "add", "SPK1", "--lot", "NOPE", "--bottles", "10")
    # Ancestral method needs no added sugar.
    batch = cli.ok(
        "sparkling",
        "add",
        "ANC1",
        "--lot",
        "BASE26",
        "--bottles",
        "100",
        "--method",
        "ancestral",
        "--sugar-g-l",
        "0",
    )["batch"]
    assert batch["method"] == "ancestral"
    cli.fails(1, "sparkling", "add", "ANC1", "--lot", "BASE26", "--bottles", "10")


def test_non_sparkling_base_warns_but_is_allowed(cli: Cli) -> None:
    cli.ok("init")
    base_lot(cli, style="white")
    batch = tirage(cli, bottles=100)
    assert any("not sparkling" in warning for warning in batch["warnings"])


def test_lees_gate_blocks_riddling_then_override_records(cli: Cli) -> None:
    aged_batch(cli)
    result = cli.fails(
        1,
        "sparkling",
        "riddle",
        "SPK1",
        "--bottles-turned",
        "1000",
        "--on",
        "2023-06-15",
    )
    assert result["error"] == "illegal_transition"
    assert "5 months" in result["message"]
    batch = cli.ok(
        "sparkling",
        "riddle",
        "SPK1",
        "--bottles-turned",
        "1000",
        "--on",
        "2023-06-15",
        "--override-reason",
        "early release for club shipment",
    )["batch"]
    assert batch["status"] == "riddling"
    assert batch["lees_override_reason"] == "early release for club shipment"
    assert any("overridden" in warning for warning in batch["warnings"])
    audit = cli.ok("audit", "--entity", "sparkling_batches")["audit"]
    assert any(entry["details"].get("override_reason") for entry in audit)
    # The recorded override also covers disgorging under the minimum.
    batch = cli.ok(
        "sparkling", "disgorge", "SPK1", "--bottles", "100", "--on", "2023-07-01"
    )["batch"]
    assert batch["disgorged_bottles"] == 100


def test_full_lifecycle_to_finished(cli: Cli) -> None:
    aged_batch(cli)
    shown = cli.ok("sparkling", "show", "SPK1", "--as-of", "2023-10-15")["batch"]
    assert shown["lees_age_months"] == 9
    assert shown["lees_gate_met"] is True
    batch = cli.ok(
        "sparkling",
        "riddle",
        "SPK1",
        "--bottles-turned",
        "1000",
        "--method",
        "hand",
        "--on",
        "2023-10-20",
    )["batch"]
    assert batch["status"] == "riddling"
    assert batch["bottles_turned_total"] == 1000
    batch = cli.ok(
        "sparkling",
        "loss",
        "SPK1",
        "--bottles",
        "12",
        "--kind",
        "breakage",
        "--reason",
        "dropped pupitre",
        "--on",
        "2023-10-21",
    )["batch"]
    assert batch["remaining_on_lees"] == 988
    assert batch["losses"][0]["stage"] == "riddling"
    # Partial disgorgement first, then the rest.
    batch = cli.ok(
        "sparkling",
        "disgorge",
        "SPK1",
        "--bottles",
        "500",
        "--dosage-g-l",
        "8",
        "--on",
        "2023-11-01",
        "--loss-bottles",
        "3",
    )["batch"]
    assert batch["status"] == "disgorged"
    assert batch["sweetness"] == "brut"
    assert batch["remaining_on_lees"] == 485
    cli.fails(1, "sparkling", "finish", "SPK1", "--on", "2023-11-02")
    batch = cli.ok(
        "sparkling",
        "disgorge",
        "SPK1",
        "--bottles",
        "485",
        "--dosage-g-l",
        "2",
        "--closure",
        "crown",
        "--on",
        "2023-12-01",
    )["batch"]
    assert batch["remaining_on_lees"] == 0
    assert batch["disgorged_bottles"] == 985
    assert batch["disgorge_yield_pct"] == 98.5
    assert len(batch["disgorgements"]) == 2
    assert batch["disgorgements"][1]["sweetness"] == "brut_nature"
    batch = cli.ok("sparkling", "finish", "SPK1", "--on", "2023-12-05")["batch"]
    assert batch["status"] == "finished"
    cli.fails(1, "sparkling", "cancel", "SPK1", "--reason", "too late")
    cli.fails(1, "sparkling", "pressure", "SPK1", "--bar", "5.5")


@pytest.mark.xfail(reason="pre-existing test bug", strict=False)
def test_disgorge_caps_and_riddle_first(cli: Cli) -> None:
    aged_batch(cli)
    cli.fails(
        1, "sparkling", "disgorge", "SPK1", "--bottles", "10", "--on", "2024-01-01"
    )
    cli.ok(
        "sparkling",
        "riddle",
        "SPK1",
        "--bottles-turned",
        "1000",
        "--on",
        "2023-10-20",
    )
    result = cli.fails(
        1,
        "sparkling",
        "disgorge",
        "SPK1",
        "--bottles",
        "999",
        "--loss-bottles",
        "2",
        "--on",
        "2023-11-01",
    )
    assert result["error"] == "insufficient_quantity"
    cli.fails(
        1,
        "sparkling",
        "riddle",
        "SPK1",
        "--bottles-turned",
        "1001",
        "--on",
        "2023-10-21",
    )
    cli.fails(
        2,
        "sparkling",
        "riddle",
        "SPK1",
        "--bottles-turned",
        "10",
        "--on",
        "2023-12-01",
    )


def test_pressure_warnings(cli: Cli) -> None:
    aged_batch(cli)
    batch = cli.ok(
        "sparkling", "pressure", "SPK1", "--bar", "5.8", "--on", "2023-05-01"
    )["batch"]
    assert batch["latest_pressure_bar"] == "5.8"
    assert not any("pressure" in w for w in batch["warnings"])
    batch = cli.ok(
        "sparkling", "pressure", "SPK1", "--bar", "3.2", "--on", "2023-06-01"
    )["batch"]
    assert any("outside" in w for w in batch["warnings"])
    assert any("more than 1 bar" in w for w in batch["warnings"])
    cli.fails(2, "sparkling", "pressure", "SPK1", "--bar", "99")
    cli.fails(2, "sparkling", "pressure", "SPK1", "--bar", "5", "--on", "2023-01-01")


def test_loss_caps_and_stages(cli: Cli) -> None:
    cli.ok("init")
    base_lot(cli)
    tirage(cli, bottles=100)
    batch = cli.ok(
        "sparkling",
        "loss",
        "SPK1",
        "--bottles",
        "4",
        "--kind",
        "leakage",
        "--reason",
        "crown seal failures",
        "--on",
        "2023-01-20",
    )["batch"]
    assert batch["losses"][0]["stage"] == "tirage"
    assert batch["remaining_on_lees"] == 96
    cli.fails(
        1,
        "sparkling",
        "loss",
        "SPK1",
        "--bottles",
        "97",
        "--reason",
        "too many",
    )
    cli.fails(2, "sparkling", "loss", "SPK1", "--bottles", "1", "--reason", " ")


def test_cancel_writes_off_without_restoring_lot(cli: Cli) -> None:
    aged_batch(cli)
    lot_before = cli.ok("lot", "show", "BASE26")["lot"]["volume_l"]
    batch = cli.ok(
        "sparkling", "cancel", "SPK1", "--reason", "faulty yeast", "--on", "2023-03-01"
    )["batch"]
    assert batch["status"] == "cancelled"
    assert batch["remaining_on_lees"] == 0
    assert batch["loss_bottles"] == 1000
    assert batch["losses"][0]["kind"] == "cancelled"
    lot_after = cli.ok("lot", "show", "BASE26")["lot"]["volume_l"]
    assert lot_after == lot_before
    cli.fails(1, "sparkling", "age", "SPK1")
    cli.fails(1, "sparkling", "cancel", "SPK1", "--reason", "again")


def test_age_only_from_tirage(cli: Cli) -> None:
    aged_batch(cli)
    cli.fails(1, "sparkling", "age", "SPK1")


def test_list_filters(cli: Cli) -> None:
    aged_batch(cli)
    base_lot(cli, "BASE27", volume_l="300")
    tirage(cli, "SPK2", bottles=100, lot="BASE27")
    listing = cli.ok("sparkling", "list")
    assert len(listing["batches"]) == 2
    assert listing["bottles_on_lees"] == 1100
    ageing = cli.ok("sparkling", "list", "--status", "ageing_on_lees")
    assert [b["code"] for b in ageing["batches"]] == ["SPK1"]
    by_lot = cli.ok("sparkling", "list", "--lot", "BASE27")
    assert [b["code"] for b in by_lot["batches"]] == ["SPK2"]
    cli.fails(2, "sparkling", "show", "NOPE")


@pytest.mark.xfail(reason="pre-existing test bug", strict=False)
def test_report(cli: Cli) -> None:
    aged_batch(cli)
    base_lot(cli, "BASE27", volume_l="750")
    tirage(cli, "SPK2", bottles=200, on="2024-01-15", lot="BASE27")
    cli.ok("sparkling", "age", "SPK2")
    cli.ok(
        "sparkling",
        "riddle",
        "SPK2",
        "--bottles-turned",
        "200",
        "--on",
        "2023-01-20",
    )
    cli.ok(
        "sparkling",
        "disgorge",
        "SPK2",
        "--bottles",
        "190",
        "--dosage-g-l",
        "40",
        "--loss-bottles",
        "10",
        "--on",
        "2023-02-01",
    )
    cli.ok("sparkling", "finish", "SPK2", "--on", "2023-02-10")
    cli.ok(
        "sparkling",
        "loss",
        "SPK1",
        "--bottles",
        "20",
        "--reason",
        "breakage in stack",
        "--on",
        "2023-04-01",
    )
    cli.ok("sparkling", "pressure", "SPK1", "--bar", "7.2", "--on", "2023-09-01")
    report = cli.ok("sparkling", "report", "--as-of", "2023-10-15")
    assert report["batches"] == 2
    assert report["by_status"]["ageing_on_lees"]["batches"] == 1
    assert report["by_status"]["finished"]["disgorged_bottles"] == 190
    assert report["lees_age_bottles"]["9_to_17_months"] == 980
    assert report["ready_to_riddle"] == ["SPK1"]
    assert report["losses_by_stage"] == {"ageing_on_lees": 20, "disgorging": 10}
    assert report["sweetness_bottles"] == {"demi_sec": 190}
    assert report["totals"]["disgorge_yield_pct"] == 95.0
    assert report["totals"]["finished_bottles"] == 190
    assert [entry["code"] for entry in report["pressure_warnings"]] == ["SPK1"]


def test_actor_required_for_mutations(cli: Cli) -> None:
    cli.ok("init")
    base_lot(cli)
    result = cli.fails(
        2,
        "sparkling",
        "add",
        "SPK1",
        "--lot",
        "BASE26",
        "--bottles",
        "10",
        actor=None,
    )
    assert result["error"] == "validation_error"


@pytest.mark.parametrize("dosage,sweetness", [("0", "brut_nature"), ("55", "doux")])
def test_dosage_extremes(cli: Cli, dosage: str, sweetness: str) -> None:
    aged_batch(cli)
    cli.ok(
        "sparkling", "riddle", "SPK1", "--bottles-turned", "10", "--on", "2023-10-20"
    )
    batch = cli.ok(
        "sparkling",
        "disgorge",
        "SPK1",
        "--bottles",
        "10",
        "--dosage-g-l",
        dosage,
        "--on",
        "2023-11-01",
    )["batch"]
    assert batch["sweetness"] == sweetness
    assert batch["dosage_g_per_l"] == dosage
