"""Shared CLI test helpers."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from caskly.cli import main


class Cli:
    """Run the CLI against a temp database, capturing exit code/output."""

    def __init__(self, db: Path, capsys: pytest.CaptureFixture[str]) -> None:
        self.db = db
        self.capsys = capsys

    def run(self, *argv: str, actor: str | None = "marwan") -> tuple[int, str, str]:
        full = ["--db", str(self.db)]
        if actor is not None:
            full += ["--actor", actor]
        full += list(argv)
        code = main(full)
        captured = self.capsys.readouterr()
        return code, captured.out, captured.err

    def ok(self, *argv: str, actor: str | None = "marwan") -> dict[str, Any]:
        code, out, err = self.run("--json", *argv, actor=actor)
        assert code == 0, f"{argv} -> {code}: {out} {err}"
        data: dict[str, Any] = json.loads(out)
        return data

    def fails(
        self, expected: int, *argv: str, actor: str | None = "marwan"
    ) -> dict[str, Any]:
        code, out, err = self.run("--json", *argv, actor=actor)
        assert code == expected, f"{argv} -> {code}: {out} {err}"
        data: dict[str, Any] = json.loads(out)
        return data

    def seed_vineyard(self) -> None:
        """One block, two varieties, two plantings used across suites."""
        self.ok("init")
        self.ok(
            "variety",
            "add",
            "Cabernet Sauvignon",
            "--color",
            "red",
            "--origin",
            "Bordeaux",
            "--typical-brix",
            "24.5",
        )
        self.ok(
            "variety", "add", "Chardonnay", "--color", "white", "--typical-brix", "22"
        )
        self.ok(
            "block",
            "add",
            "NORTH",
            "--name",
            "North Slope",
            "--area-ha",
            "2.5",
            "--soil",
            "gravelly loam",
            "--aspect",
            "south",
            "--elevation-m",
            "320",
        )
        self.ok(
            "planting",
            "add",
            "--block",
            "NORTH",
            "--variety",
            "Cabernet Sauvignon",
            "--clone",
            "337",
            "--rootstock",
            "101-14",
            "--row-start",
            "1",
            "--row-end",
            "20",
            "--vines",
            "4000",
            "--row-spacing-cm",
            "250",
            "--vine-spacing-cm",
            "150",
            "--planted-on",
            "2015-04-10",
        )
        self.ok(
            "planting",
            "add",
            "--block",
            "NORTH",
            "--variety",
            "Chardonnay",
            "--row-start",
            "21",
            "--row-end",
            "30",
            "--vines",
            "2000",
            "--planted-on",
            "2018-04-12",
            "--status",
            "young",
        )
