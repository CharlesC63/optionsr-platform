"""Smoke tests — Phase 0 just verifies imports."""

from __future__ import annotations

import optionsr_ml


def test_version_present() -> None:
    assert optionsr_ml.__version__ == "0.0.1"
