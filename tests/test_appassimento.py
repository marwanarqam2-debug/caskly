"""Appassimento: style windows, loss arithmetic, mould bands."""

from __future__ import annotations

from typing import Any

import pytest
from helpers import Cli


@pytest.fixture()
def cli(tmp_path: Any, capsys: pytest.CaptureFixture[str]) -> Cli:
    c = Cli(tmp_path / "caskly.db", capsys)
    c.seed_vineyard()
    return c


def room(cli: Cli, code: str = "FRUT1", **over: str) -> dict[str, Any]:
    flags = {
        "--name": "North fruttaio",
        "--kind": "fruttaio",
        "--capacity-kg": "5000",
    }
    flags.update(over)
    argv = ["appassimento", "room", "add", code]
    for flag, value in flags.items():
        if value:
            argv += [flag, value]
    if over.get("--ventilated"):
        argv.append("--ventilated")
    return cli.ok(*argv)["room"]


def lay(cli: Cli, code: str = "DRY1", **over: str) -> dict[str, Any]:
    flags = {
        "--room": "FRUT1",
        "--target-style": "passito",
        "--intake-kg": "1000",
        "--intake-brix": "22",
        "--target-loss-pct": "35",
        "--block": "NORTH",
        "--variety": "Chardonnay",
        "--on": "2026-09-01",
    }
    flags.update(over)
    argv = ["appassimento", "lay-down", code]
    for flag, value in flags.items():
        if value:
            argv += [flag, value]
    return cli.ok(*argv)["lot"]


def weigh(
    cli: Cli, code: str, kg: str, mould: str, on: str, **over: str
) -> dict[str, Any]:
    argv = [
        "appassimento",
        "weigh",
        code,
        "--current-kg",
        kg,
        "--mould-pct",
        mould,
        "--on",
        on,
    ]
    for flag, value in over.items():
        argv += [flag, value]
    return cli.ok(*argv)["lot"]


def test_room_view_derives_occupancy(cli: Cli) -> None:
    view = room(cli)
    assert view["capacity_kg"] == "5000"
    assert view["occupied_kg"] == "0"
    assert view["drying_lots"] == 0
    lay(cli)
    rooms = cli.ok("appassimento", "room", "list")["rooms"]
    assert rooms[0]["occupied_kg"] == "1000"
    assert rooms[0]["free_kg"] == "4000"
    assert rooms[0]["occupancy_pct"] == 20.0


def test_tunnel_without_ventilation_refused(cli: Cli) -> None:
    err = cli.fails(
        2,
        "appassimento",
        "room",
        "add",
        "TUN1",
        "--name",
        "Tunnel",
        "--kind",
        "tunnel",
        "--capacity-kg",
        "2000",
    )
    assert "mould incubator" in str(err)
    ok = cli.ok(
        "appassimento",
        "room",
        "add",
        "TUN1",
        "--name",
        "Tunnel",
        "--kind",
        "tunnel",
        "--capacity-kg",
        "2000",
        "--ventilated",
    )["room"]
    assert ok["ventilated"] is True


def test_straw_mats_have_no_dehumidifier(cli: Cli) -> None:
    err = cli.fails(
        2,
        "appassimento",
        "room",
        "add",
        "MAT1",
        "--name",
        "Mats",
        "--kind",
        "straw_mats",
        "--capacity-kg",
        "500",
        "--dehumidified",
    )
    assert "no dehumidifier" in str(err)


def test_room_capacity_enforced(cli: Cli) -> None:
    room(cli, **{"--capacity-kg": "1200"})
    lay(cli)
    err = cli.fails(
        1,
        "appassimento",
        "lay-down",
        "DRY2",
        "--room",
        "FRUT1",
        "--target-style",
        "passito",
        "--intake-kg",
        "300",
        "--intake-brix",
        "22",
    )
    assert "will not fit" in str(err)


def test_target_loss_must_sit_in_style_band(cli: Cli) -> None:
    room(cli)
    err = cli.fails(
        2,
        "appassimento",
        "lay-down",
        "DRY9",
        "--room",
        "FRUT1",
        "--target-style",
        "vin_santo",
        "--intake-kg",
        "500",
        "--intake-brix",
        "20",
        "--target-loss-pct",
        "20",
    )
    assert "targets 35-55% weight loss" in str(err)


def test_unreachable_target_brix_refused(cli: Cli) -> None:
    room(cli)
    # 22 Brix at 35% loss concentrates to 33.84, not 40.
    err = cli.fails(
        2,
        "appassimento",
        "lay-down",
        "DRY9",
        "--room",
        "FRUT1",
        "--target-style",
        "passito",
        "--intake-kg",
        "500",
        "--intake-brix",
        "22",
        "--target-loss-pct",
        "35",
        "--target-brix",
        "40",
    )
    assert "unreachable" in str(err)
    view = lay(cli, "DRY9", **{"--target-brix": "33"})
    assert view["predicted_brix_at_target"] == "33.84"


def test_loss_arithmetic_and_prediction(cli: Cli) -> None:
    room(cli)
    view = lay(cli)
    assert view["loss_pct"] == "0"
    assert view["predicted_brix"] == "22"
    view = weigh(cli, "DRY1", "800", "1", "2026-09-15")
    assert view["loss_pct"] == "20"
    assert view["predicted_brix"] == "27.5"  # 22 / 0.8
    assert view["mould_band"] == "clean"
    assert view["days_drying"] == 14
    assert view["predicted_ready_on"] is not None


def test_sorted_out_kept_apart_from_water_loss(cli: Cli) -> None:
    room(cli)
    lay(cli)
    view = weigh(
        cli,
        "DRY1",
        "850",
        "6",
        "2026-09-15",
        **{"--sorted-out-kg": "50"},
    )
    # 1000 - 850 - 50 sorted = 100 kg water = 10% loss.
    assert view["loss_pct"] == "10"
    assert view["sorted_out_kg"] == "50"
    assert view["mould_band"] == "sort_required"
    assert view["at_risk"] is True


def test_weight_cannot_go_back_up(cli: Cli) -> None:
    room(cli)
    lay(cli)
    weigh(cli, "DRY1", "800", "1", "2026-09-15")
    err = cli.fails(
        2,
        "appassimento",
        "weigh",
        "DRY1",
        "--current-kg",
        "900",
        "--mould-pct",
        "1",
        "--on",
        "2026-09-20",
    )
    assert "do not gain water back" in str(err)


def test_duplicate_weighing_day_conflicts(cli: Cli) -> None:
    room(cli)
    lay(cli)
    weigh(cli, "DRY1", "900", "1", "2026-09-10")
    err = cli.fails(
        1,
        "appassimento",
        "weigh",
        "DRY1",
        "--current-kg",
        "890",
        "--mould-pct",
        "1",
        "--on",
        "2026-09-10",
    )
    assert "already has a weighing" in str(err)


def ready_lot(cli: Cli) -> None:
    room(cli)
    lay(cli)
    weigh(cli, "DRY1", "850", "1", "2026-09-15")
    weigh(cli, "DRY1", "720", "2", "2026-10-01")
    weigh(cli, "DRY1", "640", "3", "2026-10-15")


def test_press_ready_lot_derives_yield(cli: Cli) -> None:
    ready_lot(cli)
    shown = cli.ok("appassimento", "show", "DRY1", "--as-of", "2026-10-16")["lot"]
    assert shown["ready_to_press"] is True
    assert shown["loss_pct"] == "36"
    assert len(shown["weighing_history"]) == 3
    pressed = cli.ok(
        "appassimento",
        "press",
        "DRY1",
        "--must-l",
        "380",
        "--must-brix",
        "34",
        "--on",
        "2026-10-16",
    )["lot"]
    assert pressed["status"] == "pressed"
    assert pressed["yield_l_per_100kg_intake"] == "38"
    assert pressed["must_brix_variance_flag"] is False
    err = cli.fails(1, "appassimento", "press", "DRY1")
    assert "not drying" in str(err)


def test_press_early_needs_override(cli: Cli) -> None:
    room(cli)
    lay(cli)
    weigh(cli, "DRY1", "900", "1", "2026-09-10")
    err = cli.fails(2, "appassimento", "press", "DRY1", "--on", "2026-09-20")
    assert "weighing" in str(err)
    pressed = cli.ok(
        "appassimento",
        "press",
        "DRY1",
        "--on",
        "2026-09-20",
        "--override",
        "mould pressure, press what we have",
    )["lot"]
    assert pressed["status"] == "pressed"


def test_press_below_target_loss_needs_override(cli: Cli) -> None:
    room(cli)
    lay(cli)
    weigh(cli, "DRY1", "900", "1", "2026-09-15")
    weigh(cli, "DRY1", "820", "1", "2026-10-01")
    weigh(cli, "DRY1", "780", "1", "2026-10-15")
    err = cli.fails(2, "appassimento", "press", "DRY1", "--on", "2026-10-16")
    assert "has lost 22%" in str(err)


def test_mould_past_press_band_and_discard_band(cli: Cli) -> None:
    room(cli)
    lay(cli)
    weigh(cli, "DRY1", "850", "4", "2026-09-15")
    weigh(cli, "DRY1", "720", "8", "2026-10-01")
    view = weigh(cli, "DRY1", "640", "15", "2026-10-15")
    assert view["mould_band"] == "press_override_only"
    err = cli.fails(2, "appassimento", "press", "DRY1", "--on", "2026-10-16")
    assert "past the 10% pressable band" in str(err)
    weigh(cli, "DRY1", "630", "30", "2026-10-20")
    err = cli.fails(
        1,
        "appassimento",
        "press",
        "DRY1",
        "--on",
        "2026-10-21",
        "--override",
        "press anyway",
    )
    assert "discarded, not pressed" in str(err)
    discarded = cli.ok(
        "appassimento",
        "discard",
        "DRY1",
        "--reason",
        "grey mould",
        "--on",
        "2026-10-21",
    )["lot"]
    assert discarded["status"] == "discarded"


def test_turn_due_flag_and_event(cli: Cli) -> None:
    room(cli)
    lay(cli)
    shown = cli.ok("appassimento", "show", "DRY1", "--as-of", "2026-09-20")["lot"]
    assert shown["turn_due"] is True  # passito interval 7 days
    cli.ok(
        "appassimento",
        "event",
        "DRY1",
        "--kind",
        "turn",
        "--crew",
        "cellar team",
        "--on",
        "2026-09-20",
    )
    shown = cli.ok("appassimento", "show", "DRY1", "--as-of", "2026-09-25")["lot"]
    assert shown["turn_due"] is False
    assert shown["events"][0]["kind"] == "turn"


def test_overdue_past_style_max(cli: Cli) -> None:
    room(cli)
    lay(cli, **{"--target-style": "sweet", "--target-loss-pct": "20"})
    shown = cli.ok("appassimento", "show", "DRY1", "--as-of", "2026-12-15")["lot"]
    assert shown["overdue"] is True  # sweet max 90 days


def test_retire_room_blocked_while_drying(cli: Cli) -> None:
    room(cli)
    lay(cli)
    err = cli.fails(
        1,
        "appassimento",
        "room",
        "retire",
        "FRUT1",
        "--reason",
        "roof repair",
    )
    assert "still holds" in str(err)
    cli.ok(
        "appassimento",
        "discard",
        "DRY1",
        "--reason",
        "mould",
        "--on",
        "2026-09-10",
    )
    retired = cli.ok(
        "appassimento",
        "room",
        "retire",
        "FRUT1",
        "--reason",
        "roof repair",
    )["room"]
    assert retired["status"] == "retired"
    err = cli.fails(
        1,
        "appassimento",
        "lay-down",
        "DRY2",
        "--room",
        "FRUT1",
        "--target-style",
        "passito",
        "--intake-kg",
        "100",
        "--intake-brix",
        "22",
    )
    assert "retired" in str(err)


def test_report_and_kinds(cli: Cli) -> None:
    ready_lot(cli)
    report = cli.ok("appassimento", "report", "--as-of", "2026-10-16")
    assert report["lots_drying"] == 1
    assert len(report["ready_to_press"]) == 1
    assert report["rooms"][0]["occupied_kg"] == "1000"
    kinds = cli.ok("appassimento", "kinds")
    assert kinds["style_windows"]["vin_santo"]["min_days"] == 60
    assert kinds["mould_bands_pct"]["discard"] == ">25"
    listed = cli.ok(
        "appassimento",
        "list",
        "--status",
        "drying",
        "--as-of",
        "2026-10-16",
    )["lots"]
    assert [lot["code"] for lot in listed] == ["DRY1"]
