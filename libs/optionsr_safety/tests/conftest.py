"""Shared fixtures for optionsr_safety tests."""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import pytest


@pytest.fixture
def tmp_log_path(tmp_path: Path) -> Iterator[Path]:
    yield tmp_path / "shadow.jsonl"
