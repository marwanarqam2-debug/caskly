"""Kombucha: SCOBY acidification, flavouring, second-ferment pressure."""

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
    c.ok("vessel", "add", "AM1", "--kind", "amphora", "--capacity-l", "500")
    c.ok("vessel", "add", "BIN1", "--kind", "bin", "--capacity-l", "1000")
    c.ok("vessel", "add", "BAR1", "--kind", "barrel", "--capacity-l", "1000")
    return c


def call(
    cli: Cli, argv: list[str], base: str, expect: int, over: dict[str, str]
) -> dict[str, Any]:
    """Run a command with flag defaults; overrides use flag names
    with underscores (starter_volume_l) and '' drops a flag."""
    parts = base.split()
    flags = dict(zip(parts[::2], parts[1::2], strict=True))
    flags.update({"--" + k.replace("_", "-"): v for k, v in over.items()})
    for key, value in flags.items():
        if value:
            argv += [key, value]
    return cli.fails(expect, *argv) if expect else cli.ok(*argv)


def start(cli: Cli, code: str = "KB1", expect: int = 0, **over: str) -> dict[str, Any]:
    base = (
        "--vessel T1 --tea black --claim soft --style balanced"
        " --volume-l 800 --sugar-g-l 70 --tea-g-l 6 --starter-volume-l 100"
        " --starter-ph 3.2 --initial-ph 4 --scoby-generation 5"
        " --on 2023-01-05"
    )
    return call(cli, ["kombucha", "start", code], base, expect, over)


def reading(
    cli: Cli, code: str = "KB1", expect: int = 0, **over: str
) -> dict[str, Any]:
    base = (
        "--ph 3.2 --ta-g-l 5.5 --residual-sugar-g-l 25 --alcohol-pct 0.2"
        " --temperature-c 24 --on 2023-01-12"
    )
    return call(cli, ["kombucha", "read", code], base, expect, over)


def flavour(
    cli: Cli, code: str = "KB1", expect: int = 0, **over: str
) -> dict[str, Any]:
    base = (
        "--kind fruit --name raspberry --volume-l 40 --sugar-g-l 100"
        " --pellicle hotel --on 2023-01-13"
    )
    return call(cli, ["kombucha", "flavour", code], base, expect, over)


def condition(
    cli: Cli, code: str = "KB1", expect: int = 0, **over: str
) -> dict[str, Any]:
    base = (
        "--package glass-bottle --method natural --carbonation petillant"
        " --target-co2-vol 1.8 --priming-sugar-g-l 4 --temperature-c 20"
        " --on 2023-01-16"
    )
    return call(cli, ["kombucha", "condition", code], base, expect, over)


def finish(cli: Cli, code: str = "KB1", expect: int = 0, **over: str) -> dict[str, Any]:
    base = (
        "--storage ambient --ph 3 --ta-g-l 6.5 --residual-sugar-g-l 12"
        " --alcohol-pct 0.45 --co2-vol 1.7 --final-volume-l 830"
        " --on 2023-01-24"
    )
    return call(cli, ["kombucha", "finish", code], base, expect, over)


def stabilise(
    cli: Cli, code: str = "KB1", expect: int = 0, **over: str
) -> dict[str, Any]:
    base = "--method pasteurised --temperature-c 65 --minutes 10 --on 2023-01-23"
    return call(cli, ["kombucha", "stabilise", code], base, expect, over)


def to_flavouring(cli: Cli, code: str = "KB1", **start_over: str) -> dict[str, Any]:
    """A soft lot brewed, acidified, flavoured and re-measured."""
    start(cli, code, **start_over)
    reading(
        cli,
        code,
        ph="3.6",
        ta_g_l="3",
        residual_sugar_g_l="45",
        alcohol_pct="0.1",
        on="2023-01-08",
    )
    reading(cli, code)
    flavour(cli, code)
    return reading(
        cli,
        code,
        ph="3.1",
        ta_g_l="6",
        residual_sugar_g_l="18",
        alcohol_pct="0.25",
        temperature_c="22",
        on="2023-01-15",
    )


def test_happy_path_soft(cli: Cli) -> None:
    lot = start(cli)["lot"]
    assert lot["status"] == "brewing"
    # 70 g/L in the tea, diluted by 100 L of starter in 800 L.
    assert lot["effective_sugar_g_l"] == "61.2"
    reading(
        cli,
        ph="3.6",
        ta_g_l="3",
        residual_sugar_g_l="45",
        alcohol_pct="0.1",
        on="2023-01-08",
    )
    read = reading(cli)["lot"]
    assert read["sugar_consumed_pct"] == 59
    flavoured = flavour(cli)["lot"]
    assert flavoured["status"] == "flavouring"
    # (25 g/L x 800 L + 100 g/L x 40 L) / 840 L of blended sugar.
    assert flavoured["blended_volume_l"] == "840"
    assert flavoured["blended_sugar_g_l"] == "28.5"
    reading(
        cli,
        ph="3.1",
        ta_g_l="6",
        residual_sugar_g_l="18",
        alcohol_pct="0.25",
        temperature_c="22",
        on="2023-01-15",
    )
    conditioned = condition(cli)["lot"]
    assert conditioned["status"] == "conditioning"
    # 0.8 vol dissolved at 20 C + 4 g/L priming at 4 g/L per vol;
    # the same dose adds 4/17 of a percent to the 0.25% measured.
    assert conditioned["predicted_co2_vol"] == "1.8"
    assert conditioned["predicted_alcohol_pct"] == "0.48"
    assert conditioned["priming_sugar_total_g"] == "3360"
    assert "soft-claim-near-cap" in conditioned["flags"]
    stabilised = stabilise(cli)["lot"]
    # 10 minutes at 65 C is 10 x 1.393^5 pasteurisation units.
    assert stabilised["pasteurisation_units"] == "52.5"
    done = finish(cli)["lot"]
    assert done["status"] == "finished"
    assert done["final_alcohol_pct"] == "0.45"
    assert done["days_brewing"] == 8
    assert done["days_conditioning"] == 8


def test_start_contracts(cli: Cli) -> None:
    # A SCOBY ferments aerobically in a tank or amphora, with headspace.
    start(cli, "X1", expect=2, vessel="BIN1")
    start(cli, "X2", expect=2, vessel="BAR1")
    start(cli, "X3", expect=2, volume_l="950")
    # Sweet-tea ratios: sugar, leaf, starter share.
    start(cli, "X4", expect=2, sugar_g_l="40")
    start(cli, "X5", expect=2, sugar_g_l="100")
    start(cli, "X6", expect=2, tea_g_l="2")
    start(cli, "X7", expect=2, starter_volume_l="40")
    start(cli, "X8", expect=2, starter_volume_l="200")
    # Starter must already be acid; the pitch starts out of danger.
    start(cli, "X9", expect=2, starter_ph="3.8")
    start(cli, "X10", expect=2, initial_ph="4.6")
    start(cli, "X11", expect=2, initial_ph="3.2")
    # An old pellicle drifts without a recorded reason.
    start(cli, "X12", expect=2, scoby_generation="25")
    old = start(
        cli,
        "KB9",
        vessel="T2",
        scoby_generation="25",
        override="mother culture, tasted clean",
    )["lot"]
    assert old["scoby_generation"] == 25
    start(cli)
    start(cli, expect=1)  # duplicate code is a conflict


def test_reading_rules(cli: Cli) -> None:
    start(cli)
    reading(
        cli,
        ph="3.6",
        ta_g_l="3",
        residual_sugar_g_l="45",
        alcohol_pct="0.45",
        on="2023-01-08",
    )
    reading(cli, expect=1, on="2023-01-08", alcohol_pct="0.45")
    # Acidification moves one way: pH, acidity, sugar, alcohol.
    reading(cli, expect=2, ph="4")
    reading(cli, expect=2, ta_g_l="1")
    reading(cli, expect=2, residual_sugar_g_l="60")
    reading(cli, expect=2, alcohol_pct="0")
    # A soft lot already past 0.5% needs a reason to keep measuring.
    reading(cli, expect=2, alcohol_pct="0.8")
    # A hot reading is recorded and flagged, not refused.
    hot = reading(cli, temperature_c="32", alcohol_pct="0.45")["lot"]
    assert hot["hot_readings"] == 1
    # A reversal with a recorded reason is accepted and kept.
    explained = reading(
        cli,
        ph="3.7",
        ta_g_l="5",
        residual_sugar_g_l="20",
        alcohol_pct="0.3",
        on="2023-01-14",
        override="topped up with fresh sweet tea",
    )["lot"]
    assert explained["latest_ph"] == "3.7"


def test_flavour_gates(cli: Cli) -> None:
    start(cli)
    flavour(cli, expect=2)  # no reading, no flavouring decision
    reading(
        cli,
        ph="3.8",
        ta_g_l="3",
        residual_sugar_g_l="40",
        alcohol_pct="0.1",
        on="2023-01-08",
    )
    # Not yet safely acid; an override does not make it so.
    flavour(cli, expect=2, on="2023-01-10")
    flavour(cli, expect=2, on="2023-01-10", override="tastes tart enough")
    reading(cli)  # 2023-01-12, pH 3.2
    flavour(cli, expect=2, on="2023-01-20")  # stale reading
    # The addition seasons: at most a fifth of the lot, and named.
    flavour(cli, expect=2, volume_l="200")
    flavour(cli, expect=2, name="")
    flavour(cli, expect=2, kind="plain")
    flavoured = flavour(cli)["lot"]
    assert flavoured["flavour_name"] == "raspberry"
    assert flavoured["pellicle"] == "hotel"
    flavour(cli, expect=1, on="2023-01-14")  # flavouring happens once


def test_condition_arithmetic_and_safety(cli: Cli) -> None:
    to_flavouring(cli)
    condition(cli, expect=2, on="2023-01-14")  # flavouring must marry
    # The dose must predict the target carbonation.
    condition(cli, expect=2, priming_sugar_g_l="8")
    condition(cli, expect=2, target_co2_vol="2.5", carbonation="sparkling")
    # 6 g/L primes to target but predicts 0.6% alcohol: past soft.
    condition(
        cli,
        expect=2,
        priming_sugar_g_l="6",
        target_co2_vol="2.3",
        carbonation="sparkling",
    )
    # 12 g/L predicts 3.8 volumes: past the glass safety cap.
    condition(
        cli,
        expect=2,
        priming_sugar_g_l="12",
        target_co2_vol="3.8",
        carbonation="sparkling",
    )
    # A live lot is not force carbonated into glass, and force
    # carbonation takes no priming sugar.
    condition(
        cli,
        expect=2,
        method="force",
        priming_sugar_g_l="",
        target_co2_vol="2.4",
        carbonation="sparkling",
    )
    condition(cli, expect=2, method="force")
    conditioned = condition(cli)["lot"]
    assert conditioned["package"] == "glass-bottle"
    condition(cli, expect=1, on="2023-01-17")  # conditioning seals once


def test_stabilise_and_force_carbonation(cli: Cli) -> None:
    start(cli, "KB2", vessel="T2")
    # Stabilising in first ferment would kill the culture at work.
    stabilise(
        cli,
        "KB2",
        expect=1,
        method="sorbate",
        temperature_c="",
        minutes="",
        sorbate_mg_l="150",
        on="2023-01-08",
    )
    reading(cli, "KB2")
    flavour(
        cli,
        "KB2",
        kind="plain",
        name="",
        volume_l="",
        sugar_g_l="",
        pellicle="retained",
    )
    reading(
        cli,
        "KB2",
        ph="3.1",
        ta_g_l="6",
        residual_sugar_g_l="15",
        alcohol_pct="0.3",
        on="2023-01-15",
    )
    # Each method is judged on its own scale.
    stabilise(cli, "KB2", expect=2, temperature_c="60", on="2023-01-16")
    stabilise(
        cli,
        "KB2",
        expect=2,
        method="sterile-filtered",
        temperature_c="",
        minutes="",
        pore_micron="0.65",
        on="2023-01-16",
    )
    stabilise(
        cli,
        "KB2",
        expect=2,
        method="sorbate",
        temperature_c="",
        minutes="",
        sorbate_mg_l="250",
        on="2023-01-16",
    )
    stabilised = stabilise(
        cli,
        "KB2",
        method="sorbate",
        temperature_c="",
        minutes="",
        sorbate_mg_l="150",
        on="2023-01-16",
    )["lot"]
    assert stabilised["stabiliser"] == "sorbate"
    stabilise(
        cli,
        "KB2",
        expect=1,
        method="sorbate",
        temperature_c="",
        minutes="",
        sorbate_mg_l="100",
        on="2023-01-17",
    )
    # A stabilised lot cannot carbonate naturally; force it instead.
    condition(cli, "KB2", expect=2)
    conditioned = condition(
        cli,
        "KB2",
        method="force",
        priming_sugar_g_l="",
        carbonation="sparkling",
        target_co2_vol="2.4",
    )["lot"]
    assert conditioned["predicted_co2_vol"] == "2.4"
    assert conditioned["predicted_alcohol_pct"] == "0.3"
    done = finish(
        cli,
        "KB2",
        alcohol_pct="0.3",
        co2_vol="2.3",
        final_volume_l="790",
        on="2023-01-18",
    )["lot"]
    assert done["status"] == "finished"
    assert done["storage"] == "ambient"  # stabilised, so ambient is safe


def test_finish_gates(cli: Cli) -> None:
    to_flavouring(cli)
    condition(cli)
    stabilise(cli)
    # Too young, not safely acid, sugar outside the style band.
    finish(cli, expect=2, on="2023-01-20")
    finish(cli, expect=2, ph="3.8")
    finish(cli, expect=2, residual_sugar_g_l="25")
    # The label claim and the priming prediction both bind.
    finish(cli, expect=2, alcohol_pct="0.6")
    finish(cli, expect=2, alcohol_pct="0.1")
    # Measured pressure past the glass cap never leaves.
    finish(cli, expect=2, co2_vol="3.6")
    finish(cli, expect=2, co2_vol="1")
    finish(cli, expect=2, final_volume_l="900")  # volume from nowhere
    done = finish(cli)["lot"]
    assert done["status"] == "finished"
    cli.fails(1, "kombucha", "discard", "KB1", "--reason", "late")


def test_hard_kombucha(cli: Cli) -> None:
    start(
        cli,
        "KB3",
        vessel="AM1",
        tea="green",
        claim="hard",
        style="dry",
        volume_l="400",
        sugar_g_l="80",
        starter_volume_l="50",
        starter_ph="3.1",
        initial_ph="3.9",
        scoby_generation="3",
    )
    reading(
        cli, "KB3", ph="3.1", ta_g_l="6", residual_sugar_g_l="20", alcohol_pct="3.8"
    )
    flavoured = flavour(
        cli,
        "KB3",
        kind="ginger",
        name="fresh ginger",
        volume_l="20",
        sugar_g_l="50",
        pellicle="retained",
    )["lot"]
    # (20 g/L x 400 L + 50 g/L x 20 L) / 420 L of blended sugar.
    assert flavoured["blended_sugar_g_l"] == "21.4"
    reading(
        cli,
        "KB3",
        ph="3",
        ta_g_l="6.5",
        residual_sugar_g_l="15",
        alcohol_pct="4.2",
        on="2023-01-15",
    )
    conditioned = condition(
        cli,
        "KB3",
        package="keg",
        carbonation="sparkling",
        target_co2_vol="2.8",
        priming_sugar_g_l="8",
    )["lot"]
    # 0.8 vol dissolved + 8/4 vol primed; alcohol 4.2 + 8/17 percent.
    assert conditioned["predicted_co2_vol"] == "2.8"
    assert conditioned["predicted_alcohol_pct"] == "4.67"
    # A hard lot finishing under its band is mislabelled.
    finish(
        cli,
        "KB3",
        expect=2,
        storage="refrigerated",
        ta_g_l="7",
        residual_sugar_g_l="5",
        alcohol_pct="2.5",
        co2_vol="2.7",
        final_volume_l="410",
    )
    done = finish(
        cli,
        "KB3",
        storage="refrigerated",
        ta_g_l="7",
        residual_sugar_g_l="5",
        alcohol_pct="4.6",
        co2_vol="2.7",
        final_volume_l="410",
    )["lot"]
    assert done["status"] == "finished"
    assert done["claim"] == "hard"


def test_residual_sugar_sealing(cli: Cli) -> None:
    start(cli)
    reading(cli)
    flavour(cli)
    # Sweet juice leaves 30 g/L in the flavoured lot.
    reading(
        cli,
        ph="3.1",
        ta_g_l="6",
        residual_sugar_g_l="30",
        alcohol_pct="0.25",
        on="2023-01-15",
    )
    dose = {"priming_sugar_g_l": "2", "target_co2_vol": "1.3"}
    # Sealing that live in glass is refused, override or not.
    condition(cli, expect=2, **dose)
    condition(cli, expect=2, override="strong bottles", **dose)
    # A keg can be vented, but the risk is still recorded.
    condition(cli, expect=2, package="keg", **dose)
    conditioned = condition(
        cli, package="keg", override="kegged cold, vented daily", **dose
    )["lot"]
    assert conditioned["package"] == "keg"
    # A live lot with sugar left does not finish to ambient storage.
    finish(
        cli,
        expect=2,
        residual_sugar_g_l="30",
        alcohol_pct="0.35",
        co2_vol="1.3",
        override="sweet style after all",
    )


def test_discard_list_kinds_report(cli: Cli) -> None:
    to_flavouring(cli)
    condition(cli)
    stabilise(cli)
    finish(cli)
    start(cli, "KB2", vessel="T2", tea="green")
    discarded = cli.ok(
        "kombucha", "discard", "KB2", "--reason", "mould on the pellicle"
    )["lot"]
    assert discarded["status"] == "discarded"
    # A third lot left brewing past three weeks is flagged.
    start(cli, "KB3", vessel="AM1", volume_l="400", starter_volume_l="50")
    listed = cli.ok("kombucha", "list", "--claim", "soft", "--tea", "black")["lots"]
    assert [lot["code"] for lot in listed] == ["KB3", "KB1"]
    brewing = cli.ok("kombucha", "list", "--status", "brewing")["lots"]
    assert [lot["code"] for lot in brewing] == ["KB3"]
    kinds = cli.ok("kombucha", "kinds")
    assert kinds["claims"]["soft"]["alcohol_pct"] == ["0", "0.5"]
    assert kinds["claims"]["hard"]["alcohol_pct"] == ["3", "8"]
    assert kinds["packages"]["glass-bottle"]["co2_vol_cap"] == "3.5"
    assert kinds["priming"]["g_per_co2_vol"] == 4
    assert kinds["min_pasteurisation_units"] == "30"
    report = cli.ok("kombucha", "report", "--as-of", "2023-02-10")
    assert report["lots"] == 3
    assert report["finished"] == 1
    assert report["discarded"] == 1
    assert report["finished_by_claim"]["soft"] == 1
    assert report["finished_volume_l"] == "830"
    flagged = {lot["code"]: lot["flags"] for lot in report["flagged"]}
    assert "over-acidifying" in flagged["KB3"]
