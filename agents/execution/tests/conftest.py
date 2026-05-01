"""Shared fixtures for component tests.

Sets ``OPTIONSR_RUN_MODE=backtest`` for all tests so the FastAPI lifespan
(and its parity gate) does not block the test client. Backtest mode is the
correct mode for unit tests by definition — no live trading is happening.
"""

from __future__ import annotations

import pytest


@pytest.fixture(autouse=True)
def _backtest_mode_for_tests(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("OPTIONSR_RUN_MODE", "backtest")
