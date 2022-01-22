"""Pytest fixtures for the Caskly suite."""

from __future__ import annotations

from pathlib import Path

import pytest
from helpers import Cli


@pytest.fixture()
def cli(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> Cli:
    return Cli(tmp_path / "estate.db", capsys)
