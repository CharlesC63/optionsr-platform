"""Parity gate tests — every branch covered.

The gate is fail-closed by design. These tests prove every failure path
blocks live mode and that backtest mode is exempt.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from optionsr_safety.parity_gate import (
    PARITY_THRESHOLD,
    REQUIRED_INDICATORS,
    Gate,
    ParityGateError,
    RunMode,
    default_status_path,
    enforce_parity_gate_or_die,
    resolve_run_mode,
)

NOW = datetime(2026, 5, 1, 0, 0, 0, tzinfo=UTC)


def _all_passing(now: datetime = NOW) -> dict:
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


def _write_status(tmp_path: Path, payload: dict) -> Path:
    p = tmp_path / ".parity_status.json"
    p.write_text(json.dumps(payload))
    return p


class TestBacktestModeBypass:
    def test_backtest_passes_with_no_status_file(self, tmp_path: Path) -> None:
        gate = Gate(status_path=tmp_path / "missing.json", now=NOW)
        decision = gate.check(RunMode.BACKTEST)
        assert decision.allowed is True
        assert decision.failures == ()
        assert "all required" in decision.reason

    def test_backtest_passes_with_failing_statuses(self, tmp_path: Path) -> None:
        payload = _all_passing()
        payload["indicators"][0]["passed"] = False
        path = _write_status(tmp_path, payload)
        gate = Gate(status_path=path, now=NOW)
        assert gate.check(RunMode.BACKTEST).allowed is True


class TestLiveAllPassing:
    def test_live_passes_when_all_indicators_clean(self, tmp_path: Path) -> None:
        path = _write_status(tmp_path, _all_passing())
        gate = Gate(status_path=path, now=NOW)
        decision = gate.check(RunMode.LIVE)
        assert decision.allowed is True
        assert decision.failures == ()

    def test_live_shadow_passes_when_all_indicators_clean(self, tmp_path: Path) -> None:
        path = _write_status(tmp_path, _all_passing())
        gate = Gate(status_path=path, now=NOW)
        assert gate.check(RunMode.LIVE_SHADOW).allowed is True


class TestFailureModes:
    def test_missing_status_file_blocks_live(self, tmp_path: Path) -> None:
        gate = Gate(status_path=tmp_path / "missing.json", now=NOW)
        decision = gate.check(RunMode.LIVE)
        assert decision.allowed is False
        assert any("missing" in f for f in decision.failures)

    def test_invalid_json_blocks_live(self, tmp_path: Path) -> None:
        path = tmp_path / ".parity_status.json"
        path.write_text("{not json")
        gate = Gate(status_path=path, now=NOW)
        decision = gate.check(RunMode.LIVE)
        assert decision.allowed is False
        assert any("invalid JSON" in f for f in decision.failures)

    def test_stale_status_blocks_live(self, tmp_path: Path) -> None:
        path = _write_status(tmp_path, _all_passing())
        # Fast-forward "now" 8 days past the file's actual mtime so the
        # stale-window check fires regardless of when the suite runs.
        file_mtime = datetime.fromtimestamp(path.stat().st_mtime, tz=UTC)
        gate = Gate(status_path=path, now=file_mtime + timedelta(days=8))
        decision = gate.check(RunMode.LIVE)
        assert decision.allowed is False
        assert any("stale" in f for f in decision.failures)

    def test_skipped_indicator_blocks_live(self, tmp_path: Path) -> None:
        payload = _all_passing()
        payload["indicators"][4]["skipped"] = True  # ten_x_bars
        payload["indicators"][4]["passed"] = False
        payload["indicators"][4]["fixture_path"] = "fixtures/spy.csv"
        path = _write_status(tmp_path, payload)
        gate = Gate(status_path=path, now=NOW)
        decision = gate.check(RunMode.LIVE)
        assert decision.allowed is False
        assert any("ten_x_bars: parity test SKIPPED" in f for f in decision.failures)

    def test_skipped_indicator_with_no_fixture_path_blocks(self, tmp_path: Path) -> None:
        payload = _all_passing()
        payload["indicators"][4]["skipped"] = True
        payload["indicators"][4]["passed"] = False
        payload["indicators"][4]["fixture_path"] = None
        path = _write_status(tmp_path, payload)
        gate = Gate(status_path=path, now=NOW)
        decision = gate.check(RunMode.LIVE)
        assert any("missing" in f for f in decision.failures)

    def test_failed_indicator_blocks_live(self, tmp_path: Path) -> None:
        payload = _all_passing()
        payload["indicators"][0]["passed"] = False
        payload["indicators"][0]["parity_rate"] = 0.85
        path = _write_status(tmp_path, payload)
        gate = Gate(status_path=path, now=NOW)
        decision = gate.check(RunMode.LIVE)
        assert decision.allowed is False
        assert any("FAILED" in f for f in decision.failures)

    def test_below_threshold_indicator_blocks_live(self, tmp_path: Path) -> None:
        payload = _all_passing()
        # Mark as passed=True but parity below threshold (defensive coverage).
        payload["indicators"][0]["passed"] = True
        payload["indicators"][0]["parity_rate"] = 0.50
        path = _write_status(tmp_path, payload)
        gate = Gate(status_path=path, now=NOW)
        decision = gate.check(RunMode.LIVE)
        assert decision.allowed is False
        assert any("below threshold" in f for f in decision.failures)

    def test_none_parity_rate_with_passed_blocks(self, tmp_path: Path) -> None:
        payload = _all_passing()
        payload["indicators"][0]["parity_rate"] = None
        path = _write_status(tmp_path, payload)
        gate = Gate(status_path=path, now=NOW)
        decision = gate.check(RunMode.LIVE)
        assert decision.allowed is False
        assert any("below threshold" in f for f in decision.failures)

    def test_missing_indicator_in_status_blocks(self, tmp_path: Path) -> None:
        payload = _all_passing()
        # Drop ten_x_bars entirely.
        payload["indicators"] = [e for e in payload["indicators"] if e["indicator"] != "ten_x_bars"]
        path = _write_status(tmp_path, payload)
        gate = Gate(status_path=path, now=NOW)
        decision = gate.check(RunMode.LIVE)
        assert any("ten_x_bars: no parity status recorded" in f for f in decision.failures)

    def test_source_file_modified_after_test_blocks(self, tmp_path: Path) -> None:
        payload = _all_passing()
        payload["indicators"][0]["test_run_at"] = (NOW - timedelta(hours=2)).isoformat()
        payload["indicators"][0]["source_file_mtime"] = (NOW - timedelta(hours=1)).isoformat()
        path = _write_status(tmp_path, payload)
        gate = Gate(status_path=path, now=NOW)
        decision = gate.check(RunMode.LIVE)
        assert any("source file modified after last" in f for f in decision.failures)

    def test_malformed_entry_recorded_as_failure(self, tmp_path: Path) -> None:
        payload = {"indicators": [{"missing": "indicator key"}]}
        path = _write_status(tmp_path, payload)
        gate = Gate(status_path=path, now=NOW)
        decision = gate.check(RunMode.LIVE)
        # Malformed entry is logged AND every required indicator is missing.
        assert decision.allowed is False
        assert any("malformed" in f for f in decision.failures)

    def test_malformed_test_run_at_type_recorded(self, tmp_path: Path) -> None:
        payload = _all_passing()
        payload["indicators"][0]["test_run_at"] = 1234  # not a string
        path = _write_status(tmp_path, payload)
        gate = Gate(status_path=path, now=NOW)
        decision = gate.check(RunMode.LIVE)
        assert any("malformed" in f for f in decision.failures)


class TestEnforceOrDie:
    def test_raises_on_block(self, tmp_path: Path) -> None:
        with pytest.raises(ParityGateError, match="parity gate blocked"):
            enforce_parity_gate_or_die(RunMode.LIVE, status_path=tmp_path / "missing.json")

    def test_returns_decision_on_pass(self, tmp_path: Path) -> None:
        path = _write_status(tmp_path, _all_passing())
        # Patch default age check to allow the file (file mtime is `now`-ish).
        decision = enforce_parity_gate_or_die(RunMode.BACKTEST, status_path=path)
        assert decision.allowed is True

    def test_uses_default_status_path_when_none(self, monkeypatch, tmp_path: Path) -> None:
        # Point the env var at a missing file and confirm it raises.
        monkeypatch.setenv("OPTIONSR_PARITY_STATUS_PATH", str(tmp_path / "nope.json"))
        with pytest.raises(ParityGateError):
            enforce_parity_gate_or_die(RunMode.LIVE)


class TestResolveRunMode:
    def test_default_is_live_shadow(self, monkeypatch) -> None:
        monkeypatch.delenv("OPTIONSR_RUN_MODE", raising=False)
        assert resolve_run_mode() is RunMode.LIVE_SHADOW

    def test_reads_env_var(self, monkeypatch) -> None:
        monkeypatch.setenv("OPTIONSR_RUN_MODE", "live")
        assert resolve_run_mode() is RunMode.LIVE
        monkeypatch.setenv("OPTIONSR_RUN_MODE", "BACKTEST")
        assert resolve_run_mode() is RunMode.BACKTEST

    def test_explicit_arg_wins(self) -> None:
        assert resolve_run_mode("live") is RunMode.LIVE

    def test_invalid_raises(self) -> None:
        with pytest.raises(ValueError, match="invalid run mode"):
            resolve_run_mode("paper")


class TestDefaultStatusPath:
    def test_env_override(self, monkeypatch, tmp_path: Path) -> None:
        target = tmp_path / "custom.json"
        monkeypatch.setenv("OPTIONSR_PARITY_STATUS_PATH", str(target))
        assert default_status_path() == target

    def test_defaults_to_repo_root_marker(self, monkeypatch) -> None:
        monkeypatch.delenv("OPTIONSR_PARITY_STATUS_PATH", raising=False)
        # Repo root resolves via pyproject.toml + libs/. We assert the path
        # ends with the right filename — exact root depends on cwd.
        path = default_status_path()
        assert path.name == ".parity_status.json"


class TestThresholdConstant:
    def test_threshold_is_99_percent(self) -> None:
        assert PARITY_THRESHOLD == 0.99

    def test_required_indicators_is_seven(self) -> None:
        assert len(REQUIRED_INDICATORS) == 7
        assert "ten_x_bars" in REQUIRED_INDICATORS
        assert "squeeze_ultra" in REQUIRED_INDICATORS


class TestParseDtNoneBranch:
    def test_none_test_run_at_passes_through(self, tmp_path: Path) -> None:
        """Covers the ``value is None`` branch of ``_parse_dt``."""
        payload = _all_passing()
        # Mark all indicators as having no test_run_at — they will still pass
        # the threshold check, but cover the None branch on parse.
        for entry in payload["indicators"]:
            entry["test_run_at"] = None
            entry["source_file_mtime"] = None
        path = _write_status(tmp_path, payload)
        gate = Gate(status_path=path, now=NOW)
        # All indicators still pass (parity_rate=0.999, source_mtime=None
        # means the source-modified-after-test check is skipped).
        decision = gate.check(RunMode.LIVE)
        assert decision.allowed is True


class TestRepoRootFallback:
    def test_default_path_when_no_repo_marker(self, monkeypatch, tmp_path: Path) -> None:
        """Covers the ``Path.cwd()`` fallback in ``_repo_root``.

        When the module is imported from a location that has no
        ``pyproject.toml`` + ``libs/`` ancestor, the fallback is the cwd.
        We exercise this by relocating the module file via a fake
        ``__file__`` and confirming ``default_status_path`` resolves to
        ``cwd / .parity_status.json``.
        """
        monkeypatch.delenv("OPTIONSR_PARITY_STATUS_PATH", raising=False)
        monkeypatch.chdir(tmp_path)
        from optionsr_safety import parity_gate as pg

        original_file = pg.__file__
        # Point the module to a location with no ancestor matching the marker.
        fake_file = tmp_path / "installed" / "parity_gate.py"
        fake_file.parent.mkdir()
        fake_file.write_text("")
        monkeypatch.setattr(pg, "__file__", str(fake_file))
        try:
            assert pg.default_status_path() == tmp_path / ".parity_status.json"
        finally:
            monkeypatch.setattr(pg, "__file__", original_file)
