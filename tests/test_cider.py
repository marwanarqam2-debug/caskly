"""Cider: fruit-class contract, keeving, chaptalisation, carbonation."""

from __future__ import annotations

from typing import Any

import pytest
from helpers import Cli


@pytest.fixture()
def cli(tmp_path: Any, capsys: pytest.CaptureFixture[str]) -> Cli:
    c = Cli(tmp_path / "caskly.db", capsys)
    c.seed_vineyard()
    c.ok("vessel", "add", "T1", "--kind", "tank", "--capacity-l", "1000")
    c.ok("vessel", "add", "T2", "--kind", "tank", "--capacity-l", "1000")
    c.ok("vessel", "add", "BIN1", "--kind", "bin", "--capacity-l", "1000")
    return c


def flags(**over: str) -> dict[str, str]:
    base = {
        "--vessel": "T1",
        "--vintage": "2026",
        "--fruit": "apple",
        "--fruit-class": "bittersharp",
        "--style": "dry",
        "--carbonation": "sparkling",
        "--juice-volume-l": "800",
        "--brix": "12",
        "--ph": "3.4",
        "--ta-g-l": "6",
        "--tannin-g-l": "2.5",
        "--on": "2026-09-01",
    }
    base.update(over)
    return base


def press(cli: Cli, code: str = "CI1", **over: str) -> dict[str, Any]:
    argv = ["cider", "press", code]
    for key, value in flags(**over).items():
        argv += [key, value]
    return cli.ok(*argv)


def press_fails(cli: Cli, code: str, **over: str) -> None:
    argv = ["cider", "press", code]
    for key, value in flags(**over).items():
        argv += [key, value]
    cli.fails(2, *argv)


def rack(cli: Cli, code: str = "CI1", **over: str) -> dict[str, Any]:
    base = {"--brix": "0.5", "--on": "2026-09-25"}
    base.update(over)
    argv = ["cider", "rack", code]
    for key, value in base.items():
        argv += [key, value]
    return cli.ok(*argv)


def finish(cli: Cli, code: str = "CI1", **over: str) -> dict[str, Any]:
    base = {
        "--alcohol-pct": "7",
        "--sugar-g-l": "4",
        "--ta-g-l": "5.5",
        "--va-g-l": "0.4",
        "--final-volume-l": "780",
        "--on": "2026-11-15",
    }
    base.update(over)
    argv = ["cider", "finish", code]
    for key, value in base.items():
        argv += [key, value]
    return cli.ok(*argv)


def finish_fails(cli: Cli, code: str = "CI1", **over: str) -> None:
    base = {
        "--alcohol-pct": "7",
        "--sugar-g-l": "4",
        "--ta-g-l": "5.5",
        "--va-g-l": "0.4",
        "--final-volume-l": "780",
        "--on": "2026-11-15",
    }
    base.update(over)
    argv = ["cider", "finish", code]
    for key, value in base.items():
        argv += [key, value]
    cli.fails(2, *argv)


def test_happy_path_sparkling(cli: Cli) -> None:
    lot = press(cli)["lot"]
    # 12 Brix is about 120 g/L sugar; 120/17 = 7.05% potential.
    assert lot["potential_alcohol_pct"] == "7.05"
    assert lot["sugar_g_l"] == "120"
    assert lot["status"] == "fermenting"
    read = cli.ok(
        "cider",
        "read",
        "CI1",
        "--brix",
        "6",
        "--temperature-c",
        "15",
        "--on",
        "2026-09-10",
    )["lot"]
    assert read["latest_brix"] == "6"
    assert read["hot_readings"] == 0
    aged = rack(cli)["lot"]
    assert aged["status"] == "ageing"
    assert aged["days_fermenting"] == 24
    carbonated = cli.ok(
        "cider",
        "carbonate",
        "CI1",
        "--method",
        "bottle-conditioned",
        "--volumes",
        "2.5",
        "--on",
        "2026-10-20",
    )["lot"]
    # (2.5 - 0.8 residual) volumes x 4 g/L x 800 L of priming sugar.
    assert carbonated["priming_sugar_g"] == "5440"
    done = finish(cli)["lot"]
    assert done["status"] == "finished"
    assert done["final_alcohol_pct"] == "7"
    assert done["carbonate_vol"] == "2.5"


def test_press_contracts(cli: Cli) -> None:
    # Tannin and acidity must sit in the declared fruit-class band.
    press_fails(cli, "X1", **{"--tannin-g-l": "0.5"})
    press_fails(cli, "X2", **{"--ta-g-l": "3"})
    press_fails(cli, "X3", **{"--fruit-class": "sweet"})
    # High-pH juice needs a recorded override.
    press_fails(cli, "X4", **{"--ph": "3.9"})
    press(cli, "X4", **{"--ph": "3.9", "--override": "acidulated at press"})
    # Potential alcohol outside the cider band is refused.
    press_fails(cli, "X5", **{"--vessel": "T2", "--brix": "5"})
    press_fails(cli, "X6", **{"--vessel": "T2", "--brix": "18"})
    # Juice must fit, in a fermenting vessel kind.
    press_fails(cli, "X7", **{"--vessel": "T2", "--juice-volume-l": "1200"})
    press_fails(cli, "X8", **{"--vessel": "BIN1"})
    # A duplicate code conflicts.
    argv = ["cider", "press", "X4"]
    for key, value in flags().items():
        argv += [key, value]
    cli.fails(1, *argv)


def test_keeved_sweet(cli: Cli) -> None:
    press(cli, **{"--style": "sweet", "--carbonation": "still"})
    keeved = cli.ok(
        "cider",
        "keeve",
        "CI1",
        "--cacl2-g",
        "120",
        "--pme-ml",
        "80",
        "--residual-sugar-g-l",
        "45",
        "--on",
        "2026-09-02",
    )["lot"]
    assert keeved["keeved"] is True
    assert keeved["predicted_residual_g_l"] == "45"
    # Only the sugar above the residue ferments: 75/17 = 4.41%.
    assert keeved["predicted_alcohol_pct"] == "4.41"
    # The cap forms once.
    cli.fails(
        1,
        "cider",
        "keeve",
        "CI1",
        "--cacl2-g",
        "10",
        "--pme-ml",
        "10",
        "--residual-sugar-g-l",
        "45",
        "--on",
        "2026-09-03",
    )
    rack(cli, **{"--brix": "4.5"})
    # Keeved lots crawl: ninety days before finishing.
    finish_fails(
        cli, **{"--alcohol-pct": "4.4", "--sugar-g-l": "45", "--on": "2026-11-15"}
    )
    done = finish(
        cli, **{"--alcohol-pct": "4.4", "--sugar-g-l": "45", "--on": "2026-12-10"}
    )["lot"]
    assert done["status"] == "finished"


def test_keeve_gates(cli: Cli) -> None:
    press(cli, **{"--style": "sweet", "--carbonation": "still"})
    # Too late: the gel cap must form within three days.
    cli.fails(
        2,
        "cider",
        "keeve",
        "CI1",
        "--cacl2-g",
        "120",
        "--pme-ml",
        "80",
        "--residual-sugar-g-l",
        "45",
        "--on",
        "2026-09-10",
    )
    # Retained sugar must land in the style band.
    cli.fails(
        2,
        "cider",
        "keeve",
        "CI1",
        "--cacl2-g",
        "120",
        "--pme-ml",
        "80",
        "--residual-sugar-g-l",
        "15",
        "--on",
        "2026-09-02",
    )
    # A dry lot cannot keeve its way to sweetness it never declared.
    press(cli, "CI2", **{"--vessel": "T2"})
    cli.fails(
        2,
        "cider",
        "keeve",
        "CI2",
        "--cacl2-g",
        "120",
        "--pme-ml",
        "80",
        "--residual-sugar-g-l",
        "45",
        "--on",
        "2026-09-02",
    )


def test_chaptalise_cap_and_volume(cli: Cli) -> None:
    press(cli)
    added = cli.ok(
        "cider",
        "chaptalise",
        "CI1",
        "--sugar-kg",
        "10",
        "--on",
        "2026-09-05",
    )["lot"]
    # 10 kg in 800 L is 12.5 g/L, worth 0.73% of potential, and
    # the dissolved sugar itself takes 6.3 L of vessel.
    assert added["chaptalised_pct"] == "0.73"
    assert added["potential_alcohol_pct"] == "7.78"
    assert added["accounted_volume_l"] == "806.3"
    # The cumulative cap refuses a second, larger addition.
    cli.fails(
        2,
        "cider",
        "chaptalise",
        "CI1",
        "--sugar-kg",
        "25",
        "--on",
        "2026-09-07",
    )
    # One chaptalisation a day.
    cli.fails(
        1,
        "cider",
        "chaptalise",
        "CI1",
        "--sugar-kg",
        "1",
        "--on",
        "2026-09-05",
    )
    # An override may cross the cap, on the record.
    over = cli.ok(
        "cider",
        "chaptalise",
        "CI1",
        "--sugar-kg",
        "25",
        "--override",
        "heritage strong cider",
        "--on",
        "2026-09-07",
    )["lot"]
    assert over["override_reason"] == "heritage strong cider"


def test_mlf_exchange(cli: Cli) -> None:
    press(cli, **{"--carbonation": "still"})
    # Malolactic follows the alcoholic ferment.
    cli.fails(
        1,
        "cider",
        "mlf",
        "CI1",
        "--malic-before-g-l",
        "5",
        "--malic-after-g-l",
        "0.5",
        "--ph-before",
        "3.4",
        "--ph-after",
        "3.6",
        "--on",
        "2026-10-01",
    )
    rack(cli)
    converted = cli.ok(
        "cider",
        "mlf",
        "CI1",
        "--malic-before-g-l",
        "5",
        "--malic-after-g-l",
        "0.5",
        "--ph-before",
        "3.4",
        "--ph-after",
        "3.6",
        "--on",
        "2026-10-15",
    )["lot"]
    # 4.5 g/L of malic converted lowers TA by about half: 6 -> 3.8.
    assert converted["mlf_predicted_ta_g_l"] == "3.8"
    # The malic is spent; a second conversion is refused.
    cli.fails(
        1,
        "cider",
        "mlf",
        "CI1",
        "--malic-before-g-l",
        "1",
        "--malic-after-g-l",
        "0.2",
        "--ph-before",
        "3.6",
        "--ph-after",
        "3.7",
        "--on",
        "2026-10-20",
    )


def test_mlf_gates(cli: Cli) -> None:
    press(cli, **{"--carbonation": "still"})
    rack(cli)
    # Malic must actually fall, and pH must rise.
    cli.fails(
        2,
        "cider",
        "mlf",
        "CI1",
        "--malic-before-g-l",
        "5",
        "--malic-after-g-l",
        "5",
        "--ph-before",
        "3.4",
        "--ph-after",
        "3.6",
        "--on",
        "2026-10-15",
    )
    cli.fails(
        2,
        "cider",
        "mlf",
        "CI1",
        "--malic-before-g-l",
        "5",
        "--malic-after-g-l",
        "0.5",
        "--ph-before",
        "3.6",
        "--ph-after",
        "3.4",
        "--on",
        "2026-10-15",
    )


def test_backsweeten_and_carbonate_rules(cli: Cli) -> None:
    press(cli, **{"--style": "medium"})
    rack(cli)
    sweetened = cli.ok(
        "cider",
        "backsweeten",
        "CI1",
        "--concentrate-kg",
        "24",
        "--current-volume-l",
        "780",
        "--stabiliser",
        "sorbate",
        "--on",
        "2026-10-10",
    )["lot"]
    # 24 kg of 65% concentrate in about 798 L lands near 19.5 g/L.
    assert sweetened["backsweetened_sugar_g_l"] == "19.5"
    # Sweetness is decided once.
    cli.fails(
        1,
        "cider",
        "backsweeten",
        "CI1",
        "--concentrate-kg",
        "1",
        "--current-volume-l",
        "798",
        "--stabiliser",
        "sorbate",
        "--on",
        "2026-10-11",
    )
    # Sorbate-stabilised cider cannot bottle-condition.
    cli.fails(
        2,
        "cider",
        "carbonate",
        "CI1",
        "--method",
        "bottle-conditioned",
        "--volumes",
        "2.5",
        "--on",
        "2026-10-20",
    )
    forced = cli.ok(
        "cider",
        "carbonate",
        "CI1",
        "--method",
        "force",
        "--volumes",
        "2.5",
        "--on",
        "2026-10-20",
    )["lot"]
    assert forced["priming_sugar_g"] == "0"
    # Gas is decided once, and volumes stay in the declared band.
    cli.fails(
        1,
        "cider",
        "carbonate",
        "CI1",
        "--method",
        "force",
        "--volumes",
        "2.5",
        "--on",
        "2026-10-21",
    )
    done = finish(
        cli,
        **{"--alcohol-pct": "6.9", "--sugar-g-l": "19.5", "--final-volume-l": "790"},
    )["lot"]
    assert done["status"] == "finished"


def test_carbonate_gates(cli: Cli) -> None:
    press(cli, **{"--carbonation": "still"})
    rack(cli)
    # A still lot stays still.
    cli.fails(
        1,
        "cider",
        "carbonate",
        "CI1",
        "--method",
        "force",
        "--volumes",
        "2.5",
        "--on",
        "2026-10-20",
    )
    press(cli, "CI2", **{"--vessel": "T2", "--carbonation": "petillant"})
    rack(cli, "CI2")
    # Volumes must sit in the declared carbonation band.
    cli.fails(
        2,
        "cider",
        "carbonate",
        "CI2",
        "--method",
        "force",
        "--volumes",
        "4",
        "--on",
        "2026-10-20",
    )
    ok = cli.ok(
        "cider",
        "carbonate",
        "CI2",
        "--method",
        "bottle-conditioned",
        "--volumes",
        "1.8",
        "--on",
        "2026-10-20",
    )["lot"]
    # (1.8 - 0.8) x 4 g/L x 800 L.
    assert ok["priming_sugar_g"] == "3200"


def test_finish_gates(cli: Cli) -> None:
    press(cli)
    rack(cli)
    # Declared sparkling but never carbonated.
    finish_fails(cli)
    cli.ok(
        "cider",
        "carbonate",
        "CI1",
        "--method",
        "force",
        "--volumes",
        "3",
        "--on",
        "2026-10-20",
    )
    # Too young, wrong alcohol, wrong sugar, flabby, volatile,
    # and volume that vanishes or appears from nowhere.
    finish_fails(cli, **{"--on": "2026-10-10"})
    finish_fails(cli, **{"--alcohol-pct": "8.5"})
    finish_fails(cli, **{"--sugar-g-l": "25"})
    finish_fails(cli, **{"--ta-g-l": "1"})
    finish_fails(cli, **{"--va-g-l": "1.4"})
    finish_fails(cli, **{"--final-volume-l": "700"})
    finish_fails(cli, **{"--final-volume-l": "850"})
    done = finish(cli)["lot"]
    assert done["status"] == "finished"
    # A finished lot cannot finish or be discarded again.
    cli.fails(
        1,
        "cider",
        "finish",
        "CI1",
        "--alcohol-pct",
        "7",
        "--sugar-g-l",
        "4",
        "--ta-g-l",
        "5.5",
        "--va-g-l",
        "0.4",
        "--final-volume-l",
        "780",
        "--on",
        "2026-11-16",
    )
    cli.fails(1, "cider", "discard", "CI1", "--reason", "late")


def test_readings_rack_and_discard(cli: Cli) -> None:
    press(cli)
    # A reading must measure something, on or after pressing, once a day.
    cli.fails(2, "cider", "read", "CI1", "--on", "2026-09-05")
    cli.fails(2, "cider", "read", "CI1", "--brix", "8", "--on", "2026-08-01")
    hot = cli.ok(
        "cider",
        "read",
        "CI1",
        "--brix",
        "8",
        "--temperature-c",
        "24",
        "--on",
        "2026-09-05",
    )["lot"]
    assert hot["hot_readings"] == 1
    cli.fails(1, "cider", "read", "CI1", "--brix", "7", "--on", "2026-09-05")
    # Racking too early, or while sugar remains, needs an override.
    cli.fails(2, "cider", "rack", "CI1", "--brix", "0.5", "--on", "2026-09-10")
    cli.fails(2, "cider", "rack", "CI1", "--brix", "5", "--on", "2026-09-25")
    discarded = cli.ok("cider", "discard", "CI1", "--reason", "acetic bloom")["lot"]
    assert discarded["status"] == "discarded"
    cli.fails(1, "cider", "read", "CI1", "--brix", "2", "--on", "2026-09-26")


def test_list_kinds_report(cli: Cli) -> None:
    press(cli)
    press(
        cli,
        "PE1",
        **{
            "--vessel": "T2",
            "--fruit": "perry",
            "--style": "medium",
            "--carbonation": "still",
        },
    )
    rack(cli)
    cli.ok(
        "cider",
        "carbonate",
        "CI1",
        "--method",
        "force",
        "--volumes",
        "3",
        "--on",
        "2026-10-20",
    )
    finish(cli)
    listed = cli.ok("cider", "list", "--status", "finished")["lots"]
    assert [lot["code"] for lot in listed] == ["CI1"]
    perry = cli.ok("cider", "list", "--fruit", "perry")["lots"]
    assert [lot["code"] for lot in perry] == ["PE1"]
    kinds = cli.ok("cider", "kinds")
    assert kinds["fruit_classes"]["bittersharp"]["tannin_g_l"] == ["1.5", "4"]
    assert kinds["carbonations"]["sparkling"]["co2_volumes"] == ["2.5", "6"]
    assert kinds["chaptalise_cap_pct"] == "2"
    report = cli.ok("cider", "report", "--as-of", "2026-11-20")
    assert report["lots"] == 2
    assert report["finished"] == 1
    assert report["finished_by_fruit"]["apple"] == 1
    assert report["finished_volume_l"] == "780"
