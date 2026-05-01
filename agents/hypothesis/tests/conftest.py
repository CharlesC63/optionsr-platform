"""Shared test fixtures for the Hypothesis Agent.

Pattern mirrors ``agents/risk/tests/conftest.py``:

- ``hypothesis_settings`` — :class:`HypothesisSettings` with test-friendly knobs.
- ``agent_config``  — :class:`AgentConfig` with stub Postgres / Redis URLs.
- ``mock_pool``     — :class:`MagicMock` asyncpg pool with async-context-manager
  ``acquire`` returning a connection whose ``execute`` / ``fetchrow`` are
  :class:`AsyncMock`.
- ``mock_redis_client`` / ``mock_outbox`` — mocks compatible with the
  agent's published methods.
- ``hypothesis_agent`` — :class:`HypothesisAgent` with all external deps mocked.
"""

from __future__ import annotations

import datetime
import uuid
from collections.abc import Iterable, Mapping
from unittest.mock import AsyncMock, MagicMock

import pytest
from optionsr_agent.config import AgentConfig, Environment
from optionsr_agent.outbox import OutboxClient
from optionsr_agent.redis_client import RedisClient
from optionsr_hypothesis.agent import HypothesisAgent
from optionsr_hypothesis.candidates import Candidate, LegHint, RegimeSnapshot
from optionsr_hypothesis.policies import HypothesisSettings
from optionsr_hypothesis.sleeves.base import (
    MarketState,
    RegimeBands,
    SleeveResearchRequest,
    SleeveScanResult,
)

UTC = datetime.UTC


# ---------------------------------------------------------------------------
# Settings + config
# ---------------------------------------------------------------------------


@pytest.fixture()
def hypothesis_settings() -> HypothesisSettings:
    """HypothesisSettings with test-friendly thresholds."""
    return HypothesisSettings(
        scan_interval_s=0.05,
        candidate_batch_size_max=200,
        per_sleeve_max_candidates=25,
        regime_required=True,
        starting_aum=100_000.0,
        candidate_redis_ttl_s=60,
        outbox_publish_required=False,
        emit_research_requests=False,
        per_name_cap_pct=0.05,
    )


@pytest.fixture()
def agent_config() -> AgentConfig:
    """Minimal AgentConfig for tests."""
    return AgentConfig(
        agent_name="hypothesis",
        postgres_url="postgresql://optionsr:optionsr@127.0.0.1:5432/optionsr",
        redis_url="redis://127.0.0.1:6379/0",
        otel_endpoint="http://localhost:4318",
        env=Environment.dev,
        port=8003,
    )


# ---------------------------------------------------------------------------
# Async-friendly mocks
# ---------------------------------------------------------------------------


@pytest.fixture()
def mock_pool() -> MagicMock:
    """A mock asyncpg pool with async-context-manager acquire().

    ``fetchrow`` returns a synthetic dict (matching ``RETURNING trade_id``)
    so :func:`hypothesis.persistence.insert_candidate` returns True.
    """
    pool = MagicMock()
    conn = MagicMock()
    conn.execute = AsyncMock(return_value=None)
    conn.fetchrow = AsyncMock(return_value={"trade_id": "stub"})
    conn.fetch = AsyncMock(return_value=[])
    pool.acquire = MagicMock()
    pool.acquire.return_value.__aenter__ = AsyncMock(return_value=conn)
    pool.acquire.return_value.__aexit__ = AsyncMock(return_value=None)
    pool.close = AsyncMock(return_value=None)
    return pool


@pytest.fixture()
def mock_redis_client() -> MagicMock:
    """A mock RedisClient with all async methods stubbed."""
    redis = MagicMock(spec=RedisClient)
    redis.set_with_ttl = AsyncMock(return_value=None)
    redis.hset_with_ttl = AsyncMock(return_value=None)
    redis.hgetall = AsyncMock(return_value={})
    redis.get = AsyncMock(return_value=None)
    redis.publish = AsyncMock(return_value=1)
    redis.subscribe = AsyncMock(return_value=None)
    redis.aclose = AsyncMock(return_value=None)
    return redis


@pytest.fixture()
def mock_outbox() -> MagicMock:
    """A mock OutboxClient."""
    outbox = MagicMock(spec=OutboxClient)
    outbox.publish = AsyncMock(return_value=42)
    outbox.drain = AsyncMock(return_value={"processed": 0, "failed": []})
    return outbox


# ---------------------------------------------------------------------------
# Agent fixture
# ---------------------------------------------------------------------------


@pytest.fixture()
def hypothesis_agent(
    agent_config: AgentConfig,
    hypothesis_settings: HypothesisSettings,
    mock_pool: MagicMock,
    mock_redis_client: MagicMock,
    mock_outbox: MagicMock,
) -> HypothesisAgent:
    """HypothesisAgent with all external deps mocked."""
    agt = HypothesisAgent(
        config=agent_config,
        hypothesis_settings=hypothesis_settings,
        pg_pool=mock_pool,
    )
    agt._redis_client = mock_redis_client
    agt.set_outbox_for_testing(mock_outbox)
    agt.set_pool_for_testing(mock_pool)
    return agt


# ---------------------------------------------------------------------------
# Common domain fixtures
# ---------------------------------------------------------------------------


@pytest.fixture()
def neutral_regime_payload() -> dict[str, object]:
    """A neutral regime_update.v1 payload."""
    return {
        "trend": "neutral",
        "vol_level": "normal",
        "term_structure": "flat",
        "trajectory": "stable",
        "state_hmm": 1,
        "confidence": 0.6,
    }


@pytest.fixture()
def bull_regime_payload() -> dict[str, object]:
    """A bull / expanding-breadth payload that activates Sleeve A."""
    return {
        "trend": "bull",
        "vol_level": "normal",
        "term_structure": "contango",
        "trajectory": "expanding",
        "breadth": "expanding",
        "gex": "positive",
        "state_hmm": 2,
        "confidence": 0.75,
    }


@pytest.fixture()
def bear_regime_payload() -> dict[str, object]:
    """A bear / contracting payload that activates Sleeve A2 + QB."""
    return {
        "trend": "bear",
        "vol_level": "normal",
        "term_structure": "backwardation",
        "trajectory": "contracting",
        "breadth": "contracting",
        "gex": "negative",
        "state_hmm": 4,
        "confidence": 0.7,
    }


@pytest.fixture()
def panic_regime_payload() -> dict[str, object]:
    """An extreme-vol payload that activates Sleeve B3."""
    return {
        "trend": "bear",
        "vol_level": "extreme",
        "term_structure": "backwardation",
        "trajectory": "contracting",
        "breadth": "contracting",
        "gex": "negative",
        "state_hmm": 5,
        "confidence": 0.9,
    }


@pytest.fixture()
def regime_snapshot() -> RegimeSnapshot:
    """A valid RegimeSnapshot model."""
    return RegimeSnapshot(
        vol_level="normal",
        term_structure="flat",
        trajectory="stable",
        trend="neutral",
        state_hmm=1,
        confidence=0.6,
    )


def _candidate(**overrides: object) -> Candidate:
    """Build a passing Candidate model — drop-in replacement for
    risk/tests/conftest._candidate but using the Hypothesis Pydantic model.
    """
    base: dict[str, object] = {
        "signal_id": "sig-001",
        "sleeve_id": "A",
        "underlying": "SPY",
        "strategy_type": "debit_spread",
        "expected_ev_per_dollar": "0.1000",
        "p_win_base": "0.6000",
        "ensemble_score": "12.0000",
        "rank": 1,
        "expiry_date": datetime.date(2026, 6, 19),
        "target_dte": 45,
        "p_win_haircut": "0.5500",
        "ema_stack_aligned": True,
        "tenor_matched": True,
        "delta_per_contract": "0.3000",
        "vega_per_contract": "0.0500",
        "bid_ask_spread_pct": "0.0500",
        "debit_per_contract": "1.2500",
        "contract_multiplier": 100,
        "kelly_fraction": "0.2000",
        "expected_mid": "1.2500",
        "n_live_trades": 0,
        "signal_legs_hint": [
            LegHint(strike_hint="550", right="C", action="buy", ratio=1),
            LegHint(strike_hint="555", right="C", action="sell", ratio=1),
        ],
    }
    base.update(overrides)
    return Candidate(**base)  # type: ignore[arg-type]


@pytest.fixture()
def candidate_factory():
    """Factory for building Candidate models with overrides."""
    return _candidate


@pytest.fixture()
def passing_candidate() -> Candidate:
    """A Candidate that passes every gate."""
    return _candidate()


# ---------------------------------------------------------------------------
# Synthetic scanners (used in dispatcher unit tests)
# ---------------------------------------------------------------------------


class _FakeScanner:
    """Test scanner that returns a fixed candidate list under any regime."""

    def __init__(
        self,
        sleeve_id: str,
        regimes: tuple[RegimeBands, ...],
        candidates: tuple[Candidate, ...] = (),
        research_requests: tuple[SleeveResearchRequest, ...] = (),
        raises: type[Exception] | None = None,
    ) -> None:
        self._id = sleeve_id
        self._regimes = regimes
        self._candidates = candidates
        self._research = research_requests
        self._raises = raises

    @property
    def id(self) -> str:
        return self._id

    @property
    def applicable_regimes(self) -> tuple[RegimeBands, ...]:
        return self._regimes

    def scan(self, _state: MarketState) -> SleeveScanResult:
        if self._raises is not None:
            raise self._raises("synthetic-scan-failure")
        return SleeveScanResult(
            candidates=self._candidates,
            research_requests=self._research,
        )


@pytest.fixture()
def fake_scanner_factory():
    """Factory that returns _FakeScanner — used to feed Dispatcher."""
    return _FakeScanner


@pytest.fixture()
def market_state(neutral_regime_payload: Mapping[str, object]) -> MarketState:
    """Build a neutral-regime MarketState for direct scanner invocations."""
    return MarketState(
        as_of=datetime.datetime(2026, 5, 1, 14, 30, tzinfo=UTC),
        universe=("SPY",),
        regime=RegimeBands.from_regime_update(neutral_regime_payload),
        aum=100_000.0,
        features={},
        sleeve_overrides={},
    )


@pytest.fixture()
def bull_market_state(bull_regime_payload: Mapping[str, object]) -> MarketState:
    """Bull / expanding state — activates A, B1, etc."""
    return MarketState(
        as_of=datetime.datetime(2026, 5, 1, 14, 30, tzinfo=UTC),
        universe=("SPY",),
        regime=RegimeBands.from_regime_update(bull_regime_payload),
        aum=100_000.0,
        features={},
        sleeve_overrides={},
    )


def _new_trade_id() -> uuid.UUID:
    return uuid.uuid4()


@pytest.fixture()
def new_trade_id():
    """Factory for fresh UUID4 trade ids."""
    return _new_trade_id


@pytest.fixture()
def all_sleeve_ids() -> Iterable[str]:
    """Canonical 12 sleeve IDs."""
    return (
        "A",
        "A2",
        "B1",
        "B3",
        "B4",
        "MR",
        "0DTE",
        "I39",
        "I78",
        "D",
        "QB",
        "M",
    )
