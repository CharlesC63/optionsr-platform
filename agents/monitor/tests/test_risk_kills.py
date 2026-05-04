"""Tests for §11.3 risk-kill criteria — live DD, sleeve DD, regime, sleeve Sharpe.

Covers ``monitor.risk_kills`` checkers and engine, the Monitor Agent's
``ingest_*`` ingestion methods, and the ``_handle_risk_kill_event``
publication path that emits a terminal ``decay_alert`` plus a
schema-compliant ``circuit_breaker_set`` message.
"""

from __future__ import annotations

import datetime
from typing import Any
from unittest.mock import AsyncMock

import pytest
from monitor.agent import MonitorAgent
from monitor.policies import MonitorSettings
from monitor.risk_kills import (
    LiveDDChecker,
    RegimeAccuracyChecker,
    RiskKillEngine,
    RiskKillEvent,
    SleeveDDChecker,
    SleeveSharpeChecker,
)
from optionsr_agent.config import AgentConfig
from optionsr_agent.redis_client import RedisClient

DAY = datetime.timedelta(days=1)


@pytest.fixture
def agent(
    agent_config: AgentConfig,
    monitor_settings: MonitorSettings,
    redis_client: RedisClient,
) -> MonitorAgent:
    """MonitorAgent wired with fakeredis (no outbox)."""
    a = MonitorAgent(config=agent_config, monitor_settings=monitor_settings)
    a._redis_client = redis_client
    a._hb_watcher._redis = redis_client
    return a


# ---------------------------------------------------------------------------
# 1) LiveDDChecker — portfolio drawdown > 20 %
# ---------------------------------------------------------------------------


class TestLiveDDChecker:
    def test_no_event_within_threshold(self) -> None:
        c = LiveDDChecker(dd_pct=20.0)
        assert c.update(equity_usd=100_000.0, as_of=datetime.date(2026, 1, 1)) is None
        # 10 % drawdown — below threshold.
        assert c.update(equity_usd=90_000.0, as_of=datetime.date(2026, 1, 2)) is None

    def test_fires_above_threshold(self) -> None:
        c = LiveDDChecker(dd_pct=20.0)
        c.update(equity_usd=100_000.0, as_of=datetime.date(2026, 1, 1))
        ev = c.update(equity_usd=79_000.0, as_of=datetime.date(2026, 1, 2))
        assert ev is not None
        assert ev.kill_type == "live_dd_kill"
        assert ev.scope == "portfolio"
        assert ev.severity == "terminal"
        assert ev.recommended_action == "halve_sizing"
        assert ev.metadata["dd_pct"] > 20.0
        assert ev.metadata["threshold_pct"] == 20.0

    def test_idempotent_same_day(self) -> None:
        """Repeated observations on the same breach day fire only once."""
        c = LiveDDChecker(dd_pct=20.0)
        c.update(equity_usd=100_000.0, as_of=datetime.date(2026, 1, 1))
        first = c.update(equity_usd=70_000.0, as_of=datetime.date(2026, 1, 2))
        second = c.update(equity_usd=68_000.0, as_of=datetime.date(2026, 1, 2))
        assert first is not None
        assert second is None

    def test_can_fire_again_next_day(self) -> None:
        """A breach on a new date can fire even after a prior breach."""
        c = LiveDDChecker(dd_pct=20.0)
        c.update(equity_usd=100_000.0, as_of=datetime.date(2026, 1, 1))
        first = c.update(equity_usd=70_000.0, as_of=datetime.date(2026, 1, 2))
        second = c.update(equity_usd=65_000.0, as_of=datetime.date(2026, 1, 3))
        assert first is not None
        assert second is not None

    def test_peak_tracks_high_water(self) -> None:
        """Peak equity must track the running maximum."""
        c = LiveDDChecker(dd_pct=20.0)
        c.update(equity_usd=100_000.0, as_of=datetime.date(2026, 1, 1))
        c.update(equity_usd=120_000.0, as_of=datetime.date(2026, 1, 2))
        c.update(equity_usd=110_000.0, as_of=datetime.date(2026, 1, 3))
        assert c.state.peak_equity == 120_000.0


# ---------------------------------------------------------------------------
# 2) SleeveDDChecker — single-sleeve drawdown > 30 %
# ---------------------------------------------------------------------------


class TestSleeveDDChecker:
    def test_no_event_within_threshold(self) -> None:
        c = SleeveDDChecker(dd_pct=30.0)
        c.update("sleeve-A", 50_000.0, as_of=datetime.date(2026, 1, 1))
        # 20 % drawdown.
        ev = c.update("sleeve-A", 40_000.0, as_of=datetime.date(2026, 1, 2))
        assert ev is None

    def test_fires_per_sleeve(self) -> None:
        c = SleeveDDChecker(dd_pct=30.0)
        c.update("sleeve-A", 50_000.0, as_of=datetime.date(2026, 1, 1))
        ev = c.update("sleeve-A", 30_000.0, as_of=datetime.date(2026, 1, 2))
        assert ev is not None
        assert ev.kill_type == "sleeve_dd_kill"
        assert ev.scope == "sleeve-A"
        assert ev.recommended_action == "mute_sleeve"

    def test_isolation_between_sleeves(self) -> None:
        """Drawdown in one sleeve must not impact another sleeve's state."""
        c = SleeveDDChecker(dd_pct=30.0)
        c.update("sleeve-A", 50_000.0, as_of=datetime.date(2026, 1, 1))
        c.update("sleeve-B", 80_000.0, as_of=datetime.date(2026, 1, 1))
        ev_a = c.update("sleeve-A", 30_000.0, as_of=datetime.date(2026, 1, 2))
        ev_b = c.update("sleeve-B", 70_000.0, as_of=datetime.date(2026, 1, 2))
        assert ev_a is not None
        assert ev_b is None

    def test_idempotent_same_day(self) -> None:
        c = SleeveDDChecker(dd_pct=30.0)
        c.update("sleeve-A", 50_000.0, as_of=datetime.date(2026, 1, 1))
        first = c.update("sleeve-A", 30_000.0, as_of=datetime.date(2026, 1, 2))
        second = c.update("sleeve-A", 28_000.0, as_of=datetime.date(2026, 1, 2))
        assert first is not None
        assert second is None


# ---------------------------------------------------------------------------
# 3) RegimeAccuracyChecker — rolling 60-day accuracy < 70 %
# ---------------------------------------------------------------------------


class TestRegimeAccuracyChecker:
    def test_no_event_until_window_full(self) -> None:
        c = RegimeAccuracyChecker(min_accuracy_pct=70.0, window_days=10)
        d = datetime.date(2026, 1, 1)
        for i in range(9):
            assert c.update(50.0, as_of=d + i * DAY) is None

    def test_fires_when_rolling_avg_below(self) -> None:
        c = RegimeAccuracyChecker(min_accuracy_pct=70.0, window_days=10)
        d = datetime.date(2026, 1, 1)
        last = None
        for i in range(10):
            last = c.update(60.0, as_of=d + i * DAY)
        assert last is not None
        assert last.kill_type == "regime_accuracy_kill"
        assert last.scope == "regime"
        assert last.metadata["rolling_accuracy_pct"] == pytest.approx(60.0)

    def test_no_fire_when_rolling_avg_above(self) -> None:
        c = RegimeAccuracyChecker(min_accuracy_pct=70.0, window_days=10)
        d = datetime.date(2026, 1, 1)
        last = None
        for i in range(10):
            last = c.update(80.0, as_of=d + i * DAY)
        assert last is None

    def test_idempotent_same_day(self) -> None:
        c = RegimeAccuracyChecker(min_accuracy_pct=70.0, window_days=3)
        d = datetime.date(2026, 1, 1)
        c.update(60.0, as_of=d)
        c.update(60.0, as_of=d + DAY)
        first = c.update(60.0, as_of=d + 2 * DAY)
        # Second call on same date must be a no-op (idempotency key).
        second = c.update(50.0, as_of=d + 2 * DAY)
        assert first is not None
        assert second is None


# ---------------------------------------------------------------------------
# 4) SleeveSharpeChecker — 3 consecutive months Sharpe < 0.3
# ---------------------------------------------------------------------------


class TestSleeveSharpeChecker:
    def test_no_event_for_one_bad_month(self) -> None:
        c = SleeveSharpeChecker(min_sharpe=0.3, consecutive_months=3)
        ev = c.update_month("sleeve-A", "2026-01", 0.1)
        assert ev is None

    def test_fires_after_three_consecutive(self) -> None:
        c = SleeveSharpeChecker(min_sharpe=0.3, consecutive_months=3)
        c.update_month("sleeve-A", "2026-01", 0.1)
        c.update_month("sleeve-A", "2026-02", 0.0)
        ev = c.update_month("sleeve-A", "2026-03", -0.2)
        assert ev is not None
        assert ev.kill_type == "sleeve_sharpe_kill"
        assert ev.scope == "sleeve-A"
        assert ev.recommended_action == "full_sleeve_review"
        assert ev.metadata["consecutive_below"] == 3

    def test_streak_resets_on_good_month(self) -> None:
        c = SleeveSharpeChecker(min_sharpe=0.3, consecutive_months=3)
        c.update_month("sleeve-A", "2026-01", 0.1)
        c.update_month("sleeve-A", "2026-02", 0.5)  # resets
        c.update_month("sleeve-A", "2026-03", 0.1)
        ev = c.update_month("sleeve-A", "2026-04", 0.1)
        assert ev is None  # only 2 consecutive after the reset

    def test_idempotent_same_month(self) -> None:
        c = SleeveSharpeChecker(min_sharpe=0.3, consecutive_months=3)
        c.update_month("sleeve-A", "2026-01", 0.1)
        c.update_month("sleeve-A", "2026-02", 0.1)
        first = c.update_month("sleeve-A", "2026-03", 0.1)
        # Re-feeding the same month label should not double-fire.
        second = c.update_month("sleeve-A", "2026-03", 0.05)
        assert first is not None
        assert second is None

    def test_isolation_between_sleeves(self) -> None:
        c = SleeveSharpeChecker(min_sharpe=0.3, consecutive_months=3)
        for m in ("2026-01", "2026-02", "2026-03"):
            c.update_month("sleeve-A", m, 0.1)
            c.update_month("sleeve-B", m, 0.5)
        # B never breaches even though we ran the same months.
        # (We can't observe a "no event" return value retroactively, but
        # state should reflect the streak being zero.)
        s = c.get_state("sleeve-B")
        assert s is not None
        assert s.consecutive_below == 0


# ---------------------------------------------------------------------------
# RiskKillEngine facade
# ---------------------------------------------------------------------------


class TestRiskKillEngineFacade:
    def test_default_thresholds_match_section_11_3(self) -> None:
        """Engine defaults must match Master Plan §11.3."""
        e = RiskKillEngine()
        assert e.live_dd._dd_pct == 20.0  # type: ignore[attr-defined]
        assert e.sleeve_dd._dd_pct == 30.0  # type: ignore[attr-defined]
        assert e.regime._min == 70.0  # type: ignore[attr-defined]
        assert e.regime._window == 60  # type: ignore[attr-defined]
        assert e.sleeve_sharpe._min == 0.3  # type: ignore[attr-defined]
        assert e.sleeve_sharpe._required == 3  # type: ignore[attr-defined]

    def test_engine_holds_all_four_checkers(self) -> None:
        e = RiskKillEngine()
        assert isinstance(e.live_dd, LiveDDChecker)
        assert isinstance(e.sleeve_dd, SleeveDDChecker)
        assert isinstance(e.regime, RegimeAccuracyChecker)
        assert isinstance(e.sleeve_sharpe, SleeveSharpeChecker)


# ---------------------------------------------------------------------------
# Agent ingest_* methods
# ---------------------------------------------------------------------------


class TestMonitorAgentIngest:
    @pytest.mark.asyncio
    async def test_ingest_portfolio_equity_no_event(self, agent: MonitorAgent) -> None:
        agent._handle_risk_kill_event = AsyncMock()  # type: ignore[method-assign]
        await agent.ingest_portfolio_equity(100_000.0, as_of=datetime.date(2026, 1, 1))
        await agent.ingest_portfolio_equity(95_000.0, as_of=datetime.date(2026, 1, 2))
        agent._handle_risk_kill_event.assert_not_called()

    @pytest.mark.asyncio
    async def test_ingest_portfolio_equity_triggers_handler(self, agent: MonitorAgent) -> None:
        agent._handle_risk_kill_event = AsyncMock()  # type: ignore[method-assign]
        await agent.ingest_portfolio_equity(100_000.0, as_of=datetime.date(2026, 1, 1))
        await agent.ingest_portfolio_equity(70_000.0, as_of=datetime.date(2026, 1, 2))
        agent._handle_risk_kill_event.assert_awaited_once()
        ev: RiskKillEvent = agent._handle_risk_kill_event.await_args.args[0]
        assert ev.kill_type == "live_dd_kill"

    @pytest.mark.asyncio
    async def test_ingest_sleeve_equity_triggers(self, agent: MonitorAgent) -> None:
        agent._handle_risk_kill_event = AsyncMock()  # type: ignore[method-assign]
        await agent.ingest_sleeve_equity("sleeve-A", 50_000.0, as_of=datetime.date(2026, 1, 1))
        await agent.ingest_sleeve_equity("sleeve-A", 30_000.0, as_of=datetime.date(2026, 1, 2))
        agent._handle_risk_kill_event.assert_awaited_once()
        ev: RiskKillEvent = agent._handle_risk_kill_event.await_args.args[0]
        assert ev.kill_type == "sleeve_dd_kill"
        assert ev.scope == "sleeve-A"

    @pytest.mark.asyncio
    async def test_ingest_regime_accuracy_triggers(self, agent: MonitorAgent) -> None:
        # Configure a small window for fast-firing test.
        agent._risk_kill_engine = RiskKillEngine(regime_min_accuracy_pct=70.0, regime_window_days=5)
        agent._handle_risk_kill_event = AsyncMock()  # type: ignore[method-assign]
        d = datetime.date(2026, 1, 1)
        for i in range(5):
            await agent.ingest_regime_accuracy(60.0, as_of=d + i * DAY)
        agent._handle_risk_kill_event.assert_awaited_once()
        ev: RiskKillEvent = agent._handle_risk_kill_event.await_args.args[0]
        assert ev.kill_type == "regime_accuracy_kill"

    @pytest.mark.asyncio
    async def test_ingest_sleeve_monthly_sharpe_triggers(self, agent: MonitorAgent) -> None:
        agent._handle_risk_kill_event = AsyncMock()  # type: ignore[method-assign]
        await agent.ingest_sleeve_monthly_sharpe("sleeve-A", "2026-01", 0.1)
        await agent.ingest_sleeve_monthly_sharpe("sleeve-A", "2026-02", 0.0)
        await agent.ingest_sleeve_monthly_sharpe("sleeve-A", "2026-03", 0.05)
        agent._handle_risk_kill_event.assert_awaited_once()
        ev: RiskKillEvent = agent._handle_risk_kill_event.await_args.args[0]
        assert ev.kill_type == "sleeve_sharpe_kill"
        assert ev.scope == "sleeve-A"


# ---------------------------------------------------------------------------
# _handle_risk_kill_event — circuit_breaker_set publication
# ---------------------------------------------------------------------------


class TestHandleRiskKillEventPublishes:
    @pytest.mark.asyncio
    async def test_live_dd_emits_global_halt(self, agent: MonitorAgent) -> None:
        published: list[tuple[str, dict[str, Any]]] = []

        async def fake_publish(channel: str, payload: dict[str, Any]) -> int:
            published.append((channel, payload))
            return 1

        agent._redis_client.publish = fake_publish  # type: ignore[assignment]
        ev = RiskKillEvent(
            kill_type="live_dd_kill",
            scope="portfolio",
            description="DD breach",
            recommended_action="halve_sizing",
        )
        await agent._handle_risk_kill_event(ev)
        cb = next(p for ch, p in published if ch == "events.circuit_breaker")
        assert cb["scope"] == "global"
        assert cb["status"] == "open"
        assert cb["action"] == "halt"
        assert cb["triggered_by"] == "monitor"
        assert "live_dd_kill" in cb["reason"]

    @pytest.mark.asyncio
    async def test_regime_kill_emits_regime_pause(self, agent: MonitorAgent) -> None:
        published: list[tuple[str, dict[str, Any]]] = []

        async def fake_publish(channel: str, payload: dict[str, Any]) -> int:
            published.append((channel, payload))
            return 1

        agent._redis_client.publish = fake_publish  # type: ignore[assignment]
        ev = RiskKillEvent(
            kill_type="regime_accuracy_kill",
            scope="regime",
            description="Regime classifier degraded",
            recommended_action="retrain_regime_hold_sizing",
        )
        await agent._handle_risk_kill_event(ev)
        cb = next(p for ch, p in published if ch == "events.circuit_breaker")
        assert cb["scope"] == "regime"
        assert cb["action"] == "pause"

    @pytest.mark.asyncio
    async def test_sleeve_dd_emits_monitor_halt(self, agent: MonitorAgent) -> None:
        published: list[tuple[str, dict[str, Any]]] = []

        async def fake_publish(channel: str, payload: dict[str, Any]) -> int:
            published.append((channel, payload))
            return 1

        agent._redis_client.publish = fake_publish  # type: ignore[assignment]
        ev = RiskKillEvent(
            kill_type="sleeve_dd_kill",
            scope="sleeve-A",
            description="Sleeve DD breach",
            recommended_action="mute_sleeve",
        )
        await agent._handle_risk_kill_event(ev)
        cb = next(p for ch, p in published if ch == "events.circuit_breaker")
        assert cb["scope"] == "monitor"
        assert cb["action"] == "halt"
        # Per-sleeve identity must survive in the reason string for routing.
        assert "sleeve-A" in cb["reason"]

    @pytest.mark.asyncio
    async def test_sleeve_sharpe_emits_monitor_halt(self, agent: MonitorAgent) -> None:
        published: list[tuple[str, dict[str, Any]]] = []

        async def fake_publish(channel: str, payload: dict[str, Any]) -> int:
            published.append((channel, payload))
            return 1

        agent._redis_client.publish = fake_publish  # type: ignore[assignment]
        ev = RiskKillEvent(
            kill_type="sleeve_sharpe_kill",
            scope="sleeve-B",
            description="Three months sub-threshold",
            recommended_action="full_sleeve_review",
        )
        await agent._handle_risk_kill_event(ev)
        cb = next(p for ch, p in published if ch == "events.circuit_breaker")
        assert cb["scope"] == "monitor"
        assert cb["action"] == "halt"

    @pytest.mark.asyncio
    async def test_circuit_breaker_payload_is_schema_compliant(self, agent: MonitorAgent) -> None:
        """Required circuit_breaker_set.v1 fields must be present and well-typed."""
        published: list[tuple[str, dict[str, Any]]] = []

        async def fake_publish(channel: str, payload: dict[str, Any]) -> int:
            published.append((channel, payload))
            return 1

        agent._redis_client.publish = fake_publish  # type: ignore[assignment]
        ev = RiskKillEvent(
            kill_type="live_dd_kill",
            scope="portfolio",
            description="DD breach",
        )
        await agent._handle_risk_kill_event(ev)
        cb = next(p for ch, p in published if ch == "events.circuit_breaker")
        # Required keys.
        for k in (
            "trace_id",
            "schema_version",
            "emitted_at",
            "scope",
            "status",
            "action",
            "triggered_by",
            "triggered_at",
            "reason",
        ):
            assert k in cb, f"missing key {k}"
        # Enum constraints.
        assert cb["scope"] in {
            "global",
            "orchestrator",
            "regime",
            "hypothesis",
            "signal_research",
            "risk",
            "execution",
            "monitor",
        }
        assert cb["status"] in {"open", "closed", "half_open"}
        assert cb["action"] in {"pause", "halt", "resume", "none"}
        assert cb["schema_version"] == 1


# ---------------------------------------------------------------------------
# Policy-side defaults (§11.3)
# ---------------------------------------------------------------------------


class TestMonitorSettingsRiskKillDefaults:
    def test_defaults_match_section_11_3(self) -> None:
        """MonitorSettings must expose the §11.3 thresholds."""
        s = MonitorSettings()
        assert s.live_dd_kill_pct == 20.0
        assert s.sleeve_dd_kill_pct == 30.0
        assert s.regime_accuracy_min_pct == 70.0
        assert s.regime_accuracy_window_days == 60
        assert s.sleeve_sharpe_min == 0.3
        assert s.sleeve_sharpe_consecutive_months == 3
