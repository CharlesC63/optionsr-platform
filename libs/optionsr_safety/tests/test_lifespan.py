"""Tests for parity_gated_startup — the FastAPI lifespan helper."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from optionsr_safety.lifespan import parity_gated_startup
from optionsr_safety.parity_gate import (
    PARITY_THRESHOLD,
    REQUIRED_INDICATORS,
    ParityGateError,
)


def _all_passing(now: datetime) -> dict:
    return {
        "indicators": [
            {
                "indicator": ind,
                "passed": True,
                "skipped": False,
                "parity_rate": 0.999,
                "fixture_path": f"fixtures/{ind}.csv",
                "test_run_at": now.isoformat(),
                "source_file_mtime": (now - timedelta(hours=1)).isoformat(),
                "note": "ok",
            }
            for ind in REQUIRED_INDICATORS
        ]
    }


@pytest.mark.asyncio
async def test_lifespan_yields_in_backtest_mode(monkeypatch, tmp_path: Path) -> None:
    monkeypatch.setenv("OPTIONSR_RUN_MODE", "backtest")
    monkeypatch.setenv("OPTIONSR_PARITY_STATUS_PATH", str(tmp_path / "missing.json"))
    yielded = False
    async with parity_gated_startup(component_name="x", component_kind="agent"):
        yielded = True
    assert yielded is True


@pytest.mark.asyncio
async def test_lifespan_yields_in_live_mode_when_passing(monkeypatch, tmp_path: Path) -> None:
    status = tmp_path / ".parity_status.json"
    status.write_text(json.dumps(_all_passing(datetime.now(UTC))))
    monkeypatch.setenv("OPTIONSR_RUN_MODE", "live")
    monkeypatch.setenv("OPTIONSR_PARITY_STATUS_PATH", str(status))
    yielded = False
    async with parity_gated_startup(component_name="x", component_kind="service"):
        yielded = True
    assert yielded is True


@pytest.mark.asyncio
async def test_lifespan_raises_in_live_mode_when_blocked(monkeypatch, tmp_path: Path) -> None:
    monkeypatch.setenv("OPTIONSR_RUN_MODE", "live")
    monkeypatch.setenv("OPTIONSR_PARITY_STATUS_PATH", str(tmp_path / "missing.json"))
    with pytest.raises(ParityGateError):
        async with parity_gated_startup(component_name="x", component_kind="agent"):
            pytest.fail("body should not run when gate blocks")


@pytest.mark.asyncio
async def test_lifespan_raises_in_live_shadow_when_skipped(monkeypatch, tmp_path: Path) -> None:
    payload = _all_passing(datetime.now(UTC))
    payload["indicators"][0]["skipped"] = True
    payload["indicators"][0]["passed"] = False
    status = tmp_path / ".parity_status.json"
    status.write_text(json.dumps(payload))
    monkeypatch.setenv("OPTIONSR_RUN_MODE", "live_shadow")
    monkeypatch.setenv("OPTIONSR_PARITY_STATUS_PATH", str(status))
    with pytest.raises(ParityGateError, match="SKIPPED"):
        async with parity_gated_startup(component_name="x", component_kind="service"):
            pytest.fail("body should not run when gate blocks")


def test_threshold_is_99_percent() -> None:
    """Sanity: contract import surface remains stable."""
    assert PARITY_THRESHOLD == 0.99
