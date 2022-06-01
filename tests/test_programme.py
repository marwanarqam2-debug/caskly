"""Spray programmes: withholding vs harvest, rotation, activation."""

from __future__ import annotations

from helpers import Cli


def _programme(cli: Cli, code: str = "PROG-26") -> dict:
    return cli.ok(
        "programme",
        "add",
        code,
        "--block",
        "NORTH",
        "--season",
        "2026",
        "--expected-harvest",
        "2026-09-20",
    )["programme"]


def _step(cli: Cli, code: str = "PROG-26", **over: str) -> dict:
    args = {
        "--on": "2026-04-10",
        "--stage": "budburst",
        "--product": "SulfurFlow",
        "--active-ingredient": "sulfur",
        "--target": "powdery mildew",
        "--rate-l-per-ha": "3.5",
        "--withholding-days": "7",
    }
    args.update(over)
    flat = [item for pair in args.items() for item in pair]
    return cli.ok("programme", "step", code, *flat)["programme"]


def test_steps_clearance_and_rotation_warning(cli: Cli) -> None:
    cli.seed_vineyard()
    _programme(cli)
    prog = _step(cli)
    assert prog["step_count"] == 1
    step = prog["steps"][0]
    assert step["clearance_on"] == "2026-04-17"
    assert step["clears_harvest"] is True
    assert step["rate_l_per_ha"] == "3.5"
    prog = _step(cli, **{"--on": "2026-05-01", "--stage": "shoot_growth"})
    assert any("rotate chemistry" in w for w in prog["warnings"])
    prog = _step(
        cli,
        **{
            "--on": "2026-06-01",
            "--stage": "flowering",
            "--product": "CopperGuard",
            "--active-ingredient": "copper hydroxide",
            "--withholding-days": "21",
        },
    )
    # Rotation warning stays only for the repeated pair.
    assert len([w for w in prog["warnings"] if "rotate" in w]) == 1


def test_step_withholding_must_clear_harvest(cli: Cli) -> None:
    cli.seed_vineyard()
    _programme(cli)
    err = cli.fails(
        2,
        "programme",
        "step",
        "PROG-26",
        "--on",
        "2026-09-10",
        "--stage",
        "ripening",
        "--product",
        "LateSpray",
        "--withholding-days",
        "21",
    )
    assert "after expected harvest" in err["message"]
    cli.fails(
        2,
        "programme",
        "step",
        "PROG-26",
        "--on",
        "2026-10-01",
        "--stage",
        "harvest",
        "--product",
        "TooLate",
        "--withholding-days",
        "0",
    )
    cli.fails(
        2,
        "programme",
        "add",
        "PROG-27",
        "--block",
        "NORTH",
        "--season",
        "2026",
        "--expected-harvest",
        "2027-09-20",
    )


def test_activate_creates_planned_sprays_once(cli: Cli) -> None:
    cli.seed_vineyard()
    _programme(cli)
    _step(cli)
    _step(
        cli,
        **{
            "--on": "2026-06-01",
            "--stage": "flowering",
            "--product": "CopperGuard",
            "--active-ingredient": "copper hydroxide",
            "--withholding-days": "21",
        },
    )
    prog = cli.ok("programme", "activate", "PROG-26")["programme"]
    assert prog["status"] == "active"
    assert len(prog["sprays_created"]) == 2
    sprays = cli.ok("spray", "list", "--block", "NORTH")["sprays"]
    assert len(sprays) == 2
    assert all(s["status"] == "planned" for s in sprays)
    cli.fails(1, "programme", "activate", "PROG-26")
    cli.fails(
        1,
        "programme",
        "step",
        "PROG-26",
        "--on",
        "2026-07-01",
        "--stage",
        "fruit_set",
        "--product",
        "Extra",
        "--withholding-days",
        "7",
    )
    cli.fails(1, "programme", "cancel", "PROG-26")


def test_activation_duplicate_rolls_back(cli: Cli) -> None:
    cli.seed_vineyard()
    cli.ok(
        "spray",
        "plan",
        "--block",
        "NORTH",
        "--on",
        "2026-04-10",
        "--product",
        "SulfurFlow",
        "--withholding-days",
        "7",
    )
    _programme(cli)
    _step(cli)
    err = cli.fails(1, "programme", "activate", "PROG-26")
    assert err["error"] == "conflict"
    shown = cli.ok("programme", "show", "PROG-26")["programme"]
    assert shown["status"] == "draft"
    assert shown["steps"][0]["spray_id"] is None


def test_empty_and_cancelled_programmes(cli: Cli) -> None:
    cli.seed_vineyard()
    _programme(cli)
    cli.fails(2, "programme", "activate", "PROG-26")
    cancelled = cli.ok("programme", "cancel", "PROG-26")["programme"]
    assert cancelled["status"] == "cancelled"
    cli.fails(1, "programme", "cancel", "PROG-26")
    listed = cli.ok("programme", "list", "--status", "cancelled")
    assert len(listed["programmes"]) == 1


def test_duplicate_step_and_report(cli: Cli) -> None:
    cli.seed_vineyard()
    cli.ok("block", "add", "SOUTH", "--name", "South", "--area-ha", "1.2")
    _programme(cli)
    _step(cli)
    cli.fails(
        1,
        "programme",
        "step",
        "PROG-26",
        "--on",
        "2026-04-10",
        "--stage",
        "budburst",
        "--product",
        "sulfurflow",
        "--withholding-days",
        "7",
    )
    cli.ok("programme", "activate", "PROG-26")
    report = cli.ok("programme", "report", "--season", "2026")
    assert report["programmes"][0]["sprays_by_status"] == {"planned": 1}
    assert report["blocks_without_active_programme"] == ["SOUTH"]
    cli.fails(2, "programme", "show", "NOPE")
