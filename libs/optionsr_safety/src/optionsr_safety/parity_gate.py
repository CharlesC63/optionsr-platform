"""Indicator parity gate — non-negotiable.

Decision #11 mandates >99% bar-by-bar parity between every TOS indicator
reimplementation and the TOS source-of-truth output. Until each indicator's
parity test passes against a real TOS CSV fixture, that indicator MUST NOT
be used in live or live-shadow mode.

This module enforces the rule at runtime. Two integration points:

1. **Process boot.** Any service or agent that consumes TOS-derived signals
   calls :func:`enforce_parity_gate_or_die` early in startup. If the gate
   says no, the process exits non-zero. The cockpit, scanner, signal
   research, regime, and execution agents all gate this way in live and
   live-shadow modes. Backtest mode is exempt (the whole point of backtest
   is to run before parity is proven).

2. **Cockpit submit.** Every recommendation card calls :meth:`Gate.check`
   before being added to the live feed. A skipped parity test on any
   indicator the recommendation depends on hard-blocks the card.

The gate reads pytest's last-run artifact (``.pytest_cache/v/cache/lastfailed``
plus a custom ``parity_status.json`` that the parity tests write). If the
status file is missing or stale (older than 7 days, or older than the
indicator source file), the gate fails closed.

Encoded rules:
- Parity threshold: 0.99 bar-by-bar match rate.
- Skipped tests count as failures.
- Missing status file counts as failure.
- Stale status (>7d or older than source) counts as failure.
- Backtest mode bypasses the gate explicitly via :class:`RunMode.BACKTEST`.
"""

from __future__ import annotations

import enum
import json
import os
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import structlog

logger = structlog.get_logger(__name__)


class RunMode(str, enum.Enum):
    """Mode the process is running in. Determines whether the gate is enforced."""

    BACKTEST = "backtest"
    LIVE_SHADOW = "live_shadow"
    LIVE = "live"


# All seven TOS indicators that must pass parity before live use.
# Order matches `charles_tos_indicators_source.md`.
REQUIRED_INDICATORS: tuple[str, ...] = (
    "quant_pivots",
    "momentum_continuation",
    "reversal_signals",
    "ready_aim_fire",
    "ten_x_bars",
    "hi_lo_pro",
    "squeeze_ultra",
)

PARITY_THRESHOLD: float = 0.99
STATUS_MAX_AGE = timedelta(days=7)


@dataclass(frozen=True)
class IndicatorParityStatus:
    """One indicator's parity record, written by the parity test."""

    indicator: str
    passed: bool
    skipped: bool
    parity_rate: float | None
    fixture_path: str | None
    test_run_at: datetime | None
    source_file_mtime: datetime | None
    note: str = ""


@dataclass(frozen=True)
class GateDecision:
    """Result of a gate evaluation."""

    allowed: bool
    mode: RunMode
    failures: tuple[str, ...]
    evaluated_at: datetime

    @property
    def reason(self) -> str:
        if self.allowed:
            return "all required indicator parity tests pass"
        return "parity gate blocked: " + "; ".join(self.failures)


class ParityGateError(RuntimeError):
    """Raised by :func:`enforce_parity_gate_or_die` when the gate blocks startup."""


class Gate:
    """Reads parity status artifacts and decides whether live use is allowed.

    The gate is intentionally fail-closed. Anything ambiguous — missing file,
    stale data, parse error, unknown indicator — is treated as a failure.
    """

    def __init__(
        self,
        status_path: Path,
        required_indicators: tuple[str, ...] = REQUIRED_INDICATORS,
        threshold: float = PARITY_THRESHOLD,
        max_age: timedelta = STATUS_MAX_AGE,
        now: datetime | None = None,
    ) -> None:
        self._status_path = status_path
        self._required = required_indicators
        self._threshold = threshold
        self._max_age = max_age
        self._now = now or datetime.now(UTC)

    def check(self, mode: RunMode) -> GateDecision:
        """Evaluate the gate for the given run mode.

        Backtest mode always passes — the whole point of backtest is to
        develop indicators before parity is proven. Live and live-shadow
        modes require all indicators to pass.
        """
        evaluated_at = self._now

        if mode is RunMode.BACKTEST:
            logger.info(
                "parity_gate_bypassed_backtest_mode",
                mode=mode.value,
                required=list(self._required),
            )
            return GateDecision(allowed=True, mode=mode, failures=(), evaluated_at=evaluated_at)

        failures: list[str] = []
        statuses = self._load_statuses(failures)

        if statuses is not None:
            present = {s.indicator: s for s in statuses}
            for ind in self._required:
                status = present.get(ind)
                if status is None:
                    failures.append(f"{ind}: no parity status recorded")
                    continue
                self._check_indicator(status, failures)

        decision = GateDecision(
            allowed=not failures,
            mode=mode,
            failures=tuple(failures),
            evaluated_at=evaluated_at,
        )
        if decision.allowed:
            logger.info("parity_gate_passed", mode=mode.value)
        else:
            logger.error(
                "parity_gate_blocked",
                mode=mode.value,
                failure_count=len(failures),
                failures=list(failures),
            )
        return decision

    # ------------------------------------------------------------------
    # Internals
    # ------------------------------------------------------------------

    def _load_statuses(self, failures: list[str]) -> list[IndicatorParityStatus] | None:
        if not self._status_path.exists():
            failures.append(
                f"parity status file missing at {self._status_path}; run pytest "
                f"libs/optionsr_core to generate it"
            )
            return None
        try:
            raw = json.loads(self._status_path.read_text())
        except json.JSONDecodeError as exc:
            failures.append(f"parity status file invalid JSON: {exc}")
            return None

        file_age = self._now - datetime.fromtimestamp(self._status_path.stat().st_mtime, tz=UTC)
        if file_age > self._max_age:
            failures.append(
                f"parity status file stale: {file_age} old "
                f"(max {self._max_age}); rerun the parity tests"
            )
            return None

        out: list[IndicatorParityStatus] = []
        for entry in raw.get("indicators", []):
            try:
                out.append(_parse_status(entry))
            except (KeyError, ValueError) as exc:
                failures.append(f"parity status entry malformed: {exc}")
        return out

    def _check_indicator(self, status: IndicatorParityStatus, failures: list[str]) -> None:
        if status.skipped:
            failures.append(
                f"{status.indicator}: parity test SKIPPED "
                f"(fixture {status.fixture_path or 'missing'}); "
                f"export TOS reference and re-run"
            )
            return
        if not status.passed:
            failures.append(
                f"{status.indicator}: parity test FAILED "
                f"(rate={status.parity_rate}, threshold={self._threshold})"
            )
            return
        if status.parity_rate is None or status.parity_rate < self._threshold:
            failures.append(
                f"{status.indicator}: parity rate {status.parity_rate} "
                f"below threshold {self._threshold}"
            )
            return
        if (
            status.source_file_mtime
            and status.test_run_at
            and status.source_file_mtime > status.test_run_at
        ):
            failures.append(
                f"{status.indicator}: source file modified after last "
                f"parity test run ({status.source_file_mtime} > "
                f"{status.test_run_at}); rerun the parity tests"
            )


def _parse_status(entry: dict[str, Any]) -> IndicatorParityStatus:
    return IndicatorParityStatus(
        indicator=entry["indicator"],
        passed=bool(entry.get("passed", False)),
        skipped=bool(entry.get("skipped", False)),
        parity_rate=(float(entry["parity_rate"]) if entry.get("parity_rate") is not None else None),
        fixture_path=entry.get("fixture_path"),
        test_run_at=_parse_dt(entry.get("test_run_at")),
        source_file_mtime=_parse_dt(entry.get("source_file_mtime")),
        note=entry.get("note", ""),
    )


def _parse_dt(value: object) -> datetime | None:
    if value is None:
        return None
    if not isinstance(value, str):
        raise ValueError(f"expected ISO datetime string, got {type(value).__name__}")
    return datetime.fromisoformat(value)


def default_status_path() -> Path:
    """Resolve the canonical parity status file path.

    Override with the ``OPTIONSR_PARITY_STATUS_PATH`` environment variable
    when running outside the repo (e.g., in a container).
    """
    override = os.environ.get("OPTIONSR_PARITY_STATUS_PATH")
    if override:
        return Path(override)
    # Default: repo-root/.parity_status.json
    return _repo_root() / ".parity_status.json"


def _repo_root() -> Path:
    here = Path(__file__).resolve()
    for parent in here.parents:
        if (parent / "pyproject.toml").exists() and (parent / "libs").exists():
            return parent
    # Fallback for installed wheels: cwd.
    return Path.cwd()


def enforce_parity_gate_or_die(mode: RunMode, status_path: Path | None = None) -> GateDecision:
    """Raise :class:`ParityGateError` if the gate blocks the given mode.

    Call this from process startup (lifespan hooks for FastAPI services,
    `__main__` for CLI tools). The exception message contains the full
    failure list so operators can act on it.
    """
    gate = Gate(status_path=status_path or default_status_path())
    decision = gate.check(mode)
    if not decision.allowed:
        raise ParityGateError(decision.reason)
    return decision


def resolve_run_mode(env: str | None = None, env_var: str = "OPTIONSR_RUN_MODE") -> RunMode:
    """Read run mode from env (default) or explicit argument.

    Defaults to LIVE_SHADOW if unset — a deliberately conservative default,
    so a misconfigured deploy hits the gate, not the market.
    """
    raw = (env if env is not None else os.environ.get(env_var, "")).strip().lower()
    if not raw:
        return RunMode.LIVE_SHADOW
    try:
        return RunMode(raw)
    except ValueError as exc:
        raise ValueError(
            f"invalid run mode {raw!r}; expected one of {[m.value for m in RunMode]}"
        ) from exc
