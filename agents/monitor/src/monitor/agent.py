"""MonitorAgent — the Operations / COO agent.

Inherits BaseAgent.  Wires HeartbeatMixin (10s) + OTELMixin.

Responsibilities (§2.7):
- Watch all agent heartbeats via Redis polling.
- Reconcile broker state vs internal position book (every 5 minutes).
- Monitor signal/sleeve decay (CUSUM, Page-Hinkley, SPRT, rolling Sharpe).
- Run kill criteria (velocity, concentration, capacity).
- Write signal cemetery on retirement.
- Publish: agent_health_report (60s), cemetery_entry, decay_alert,
  reconciliation_report (hourly or on-demand).
- Consume: heartbeat (implicit via Redis), fill_report, position_delta,
  slippage_report, signal_library_update, circuit_breaker_set.

Persistence: all events persisted to Postgres via the outbox + direct inserts
into monitor_* tables (migration 0004).
"""

from __future__ import annotations

import asyncio
import contextlib
import datetime
import json
import logging
import traceback
import uuid
from collections import defaultdict
from typing import Any

import asyncpg
from opentelemetry import trace
from optionsr_agent.base import BaseAgent
from optionsr_agent.config import AgentConfig
from optionsr_agent.outbox import OutboxClient
from optionsr_agent.schema_loader import SchemaLoader

from monitor.cemetery import CemeteryEntry, CemeteryWriter
from monitor.decay import DecayDetector, DecayDetectorState, DecayEvent
from monitor.heartbeat_watcher import HeartbeatWatcher
from monitor.kill_criteria import KillCriteriaEngine, KillEvent
from monitor.policies import MonitorSettings
from monitor.reconciliation import BrokerSnapshot, ReconciliationEngine
from monitor.risk_kills import RiskKillEngine, RiskKillEvent

logger = logging.getLogger(__name__)
_tracer = trace.get_tracer(__name__)

# Redis channels Monitor publishes to
_CHANNEL_HEALTH = "events.health"
_CHANNEL_CEMETERY = "events.cemetery"
_CHANNEL_DECAY = "events.decay"
_CHANNEL_RECONCILIATION = "events.reconciliation"

# Redis channels Monitor consumes from (pub/sub subscriptions)
_CHANNEL_FILL_REPORT = "events.fill_report"
_CHANNEL_POSITION_DELTA = "events.position_delta"
_CHANNEL_SLIPPAGE_REPORT = "events.slippage_report"
_CHANNEL_SIGNAL_LIBRARY = "events.signal_library"
_CHANNEL_CIRCUIT_BREAKER = "events.circuit_breaker"
_CHANNEL_SCHEDULE = "events.schedule"


class MonitorAgent(BaseAgent):
    """OptionsR Monitor / Reconcile Agent.

    Args:
        config: Base agent configuration.
        monitor_settings: Monitor-specific settings.  Defaults to
            MonitorSettings() (reads env vars with OPTIONSR_ prefix).
        pg_pool: Optional pre-built asyncpg pool (for testing).
    """

    def __init__(
        self,
        config: AgentConfig,
        monitor_settings: MonitorSettings | None = None,
        pg_pool: asyncpg.Pool | None = None,
    ) -> None:
        super().__init__(config)
        self._ms = monitor_settings or MonitorSettings()
        self._pg_pool: asyncpg.Pool | None = pg_pool
        self._schema_loader = SchemaLoader()
        self._outbox: OutboxClient | None = None

        # Sub-components
        self._hb_watcher = HeartbeatWatcher(
            redis_client=self._redis_client,
            staleness_threshold_s=self._ms.heartbeat_staleness_s,
            pagerduty_alert=self._ms.pagerduty_alert_on_stale,
        )
        self._reconciliation = ReconciliationEngine(
            divergence_threshold_usd=self._ms.reconciliation_divergence_usd,
        )
        self._decay_detector = DecayDetector(
            cusum_k=self._ms.cusum_threshold_k,
            cusum_h=self._ms.cusum_threshold_h,
            ph_delta=self._ms.page_hinkley_delta,
            ph_threshold=self._ms.page_hinkley_threshold,
            sprt_alpha=self._ms.sprt_alpha,
            sprt_beta=self._ms.sprt_beta,
            sharpe_63d_warn=self._ms.rolling_sharpe_63d_warn,
            sharpe_21d_warn=self._ms.rolling_sharpe_21d_warn,
        )
        self._kill_engine = KillCriteriaEngine(
            velocity_min_annual_pct=self._ms.velocity_kill_min_annual_pct,
            velocity_quarters=self._ms.velocity_kill_quarters,
            concentration_max_pct=self._ms.concentration_kill_pnl_pct,
            concentration_months=self._ms.concentration_kill_months,
            capacity_max_ratio=self._ms.capacity_kill_slippage_ratio,
            capacity_days=self._ms.capacity_kill_days,
        )
        # §11.3 risk-kill engine (live DD / sleeve DD / regime / sleeve Sharpe)
        self._risk_kill_engine = RiskKillEngine(
            live_dd_pct=self._ms.live_dd_kill_pct,
            sleeve_dd_pct=self._ms.sleeve_dd_kill_pct,
            regime_min_accuracy_pct=self._ms.regime_accuracy_min_pct,
            regime_window_days=self._ms.regime_accuracy_window_days,
            sleeve_sharpe_min=self._ms.sleeve_sharpe_min,
            sleeve_sharpe_consecutive_months=self._ms.sleeve_sharpe_consecutive_months,
        )
        self._cemetery: CemeteryWriter | None = None  # initialised in lifespan

        # Decay state registry: signal_id → DecayDetectorState
        self._decay_states: dict[str, DecayDetectorState] = {}

        # Active circuit breakers
        self._active_circuit_breakers: list[str] = []

        # Pending daily slippage accumulation: sleeve_id → list of reports
        self._daily_slippage_reports: dict[str, list[dict[str, Any]]] = {}

        # Subscription stop event
        self._sub_stop = asyncio.Event()

        # Per-task failure counters for supervisor pattern (F-01)
        self._task_failure_counts: dict[str, int] = defaultdict(int)

    # ------------------------------------------------------------------
    # BaseAgent interface
    # ------------------------------------------------------------------

    # ------------------------------------------------------------------
    # Supervisor helpers (F-01)
    # ------------------------------------------------------------------

    # Exponential backoff sequence for task restarts (seconds)
    _BACKOFF_SEQUENCE: tuple[float, ...] = (1.0, 2.0, 5.0, 10.0, 30.0)

    async def _supervised_task(
        self,
        name: str,
        coro_factory: Any,
        stop_event: asyncio.Event,
    ) -> None:
        """Run *coro_factory()* under a supervisor loop with exponential backoff.

        On exception (other than CancelledError), logs with task name + traceback,
        increments the per-task failure counter, and restarts after a backoff delay.
        On cancellation (graceful shutdown), exits cleanly.

        Args:
            name: Human-readable task name for logging.
            coro_factory: Zero-arg callable returning a fresh coroutine.
            stop_event: Set by the main loop to request graceful shutdown.
        """
        attempt = 0
        while not stop_event.is_set():
            try:
                await coro_factory()
                return  # clean exit (e.g. stop_event fired)
            except asyncio.CancelledError:
                logger.info("supervisor_task_cancelled", extra={"task": name})
                raise
            except Exception as exc:
                self._task_failure_counts[name] += 1
                backoff = self._BACKOFF_SEQUENCE[min(attempt, len(self._BACKOFF_SEQUENCE) - 1)]
                attempt += 1
                logger.error(
                    "supervisor_task_failed",
                    extra={
                        "task": name,
                        "failure_count": self._task_failure_counts[name],
                        "backoff_s": backoff,
                        "error": str(exc),
                        "traceback": traceback.format_exc(),
                    },
                )
                # Wait for backoff (interruptible by cancellation)
                with contextlib.suppress(TimeoutError):
                    await asyncio.wait_for(stop_event.wait(), timeout=backoff)
                # If stop was set during backoff, exit
                if stop_event.is_set():
                    return
                logger.info(
                    "supervisor_task_restarting",
                    extra={"task": name, "attempt": attempt},
                )

    async def run_forever(self) -> None:
        """Main loop: spawn supervised sub-tasks for health, reconciliation, subscriptions.

        Each of the 7 tasks runs under a supervisor wrapper that catches exceptions,
        logs them with task name + traceback, and restarts with exponential backoff
        (1s, 2s, 5s, 10s, 30s capped). On graceful shutdown via CancelledError,
        all tasks are cancelled and given 5s to settle.
        """
        # Initialise cemetery (needs Redis)
        self._cemetery = CemeteryWriter(redis_client=self._redis_client)

        # Initialise outbox client if we have a pool
        if self._pg_pool is not None:
            self._outbox = OutboxClient(
                pool=self._pg_pool,
                agent_from=self.config.agent_name,
                schema_loader=self._schema_loader,
            )

        # Restore heartbeat watcher state from Redis
        await self._hb_watcher.load_state_from_redis()

        self.log.info("monitor_agent_starting", agent=self.config.agent_name)

        # Define task specifications: (name, coro_factory)
        task_specs = [
            ("health_report", self._health_report_loop),
            ("reconciliation", self._reconciliation_loop),
            ("sub_fill", self._subscribe_fill_reports),
            ("sub_pos", self._subscribe_position_deltas),
            ("sub_slip", self._subscribe_slippage_reports),
            ("sub_signal", self._subscribe_signal_library),
            ("sub_cb", self._subscribe_circuit_breaker),
            ("sub_schedule", self._subscribe_schedule),
        ]

        # Spawn each task under its own supervisor
        tasks = [
            asyncio.create_task(
                self._supervised_task(name, factory, self._sub_stop),
                name=name,
            )
            for name, factory in task_specs
        ]

        try:
            await asyncio.gather(*tasks, return_exceptions=True)
        except (asyncio.CancelledError, KeyboardInterrupt):
            pass
        finally:
            # Graceful shutdown: signal stop and wait up to 5s
            self._sub_stop.set()
            for task in tasks:
                task.cancel()
            try:
                await asyncio.wait_for(
                    asyncio.gather(*tasks, return_exceptions=True),
                    timeout=5.0,
                )
            except TimeoutError:
                logger.warning("monitor_agent_shutdown_timeout")

    # ------------------------------------------------------------------
    # Health report loop (every health_report_interval_s)
    # ------------------------------------------------------------------

    async def _health_report_loop(self) -> None:
        """Publish agent_health_report once per minute."""
        async for _ in self._tick(interval_s=self._ms.health_report_interval_s):
            try:
                await self._publish_health_report()
            except Exception as exc:
                logger.warning("health_report_failed", extra={"error": str(exc)})

    async def _publish_health_report(self) -> None:
        """Build and publish an agent_health_report message."""
        with _tracer.start_as_current_span("monitor.health_report") as span:
            trace_id = self._get_trace_id(span)

            health_snapshot = await self._hb_watcher.get_health_snapshot()
            overall_status = self._hb_watcher.get_overall_status()

            now = datetime.datetime.now(tz=datetime.UTC)
            payload: dict[str, Any] = {
                "trace_id": trace_id,
                "schema_version": 1,
                "emitted_at": now.isoformat(),
                "agent_id": "monitor",
                "overall_status": overall_status,
                "report_date": now.date().isoformat(),
                "report_hour_utc": now.hour,
                "build_version": self.config.build_version,
                "subsystems": {
                    agent["agent_id"]: {
                        "status": self._map_heartbeat_status(agent["status"]),
                        "last_ok_at": agent.get("last_seen_at"),
                    }
                    for agent in health_snapshot
                },
                "redis_status": "ok",
                "outbox_pending_count": None,
                "last_successful_run_at": now.isoformat(),
                "degraded_reasons": [
                    f"Agent {a} is stale" for a in self._hb_watcher.get_stale_agents()
                ],
            }

            # Publish to Redis pub/sub
            try:
                await self._redis_client.publish(_CHANNEL_HEALTH, payload)
            except Exception as exc:
                logger.warning("health_report_redis_publish_failed", extra={"error": str(exc)})

            # Persist to Postgres outbox (durable)
            if self._outbox is not None:
                try:
                    await self._outbox.publish(
                        agent_to="broadcast",
                        message_type="agent_health_report",
                        payload=payload,
                        trace_id=uuid.UUID(trace_id),
                        schema_version=1,
                        dedup_key=f"health:{now.strftime('%Y-%m-%dT%H:%M')}",
                    )
                except Exception as exc:
                    logger.warning("health_report_outbox_failed", extra={"error": str(exc)})

    # ------------------------------------------------------------------
    # Reconciliation loop (every reconciliation_interval_s)
    # ------------------------------------------------------------------

    async def _reconciliation_loop(self) -> None:
        """Run reconciliation on schedule."""
        async for _ in self._tick(interval_s=self._ms.reconciliation_interval_s):
            try:
                await self._run_reconciliation()
            except Exception as exc:
                logger.warning("reconciliation_failed", extra={"error": str(exc)})

    async def _run_reconciliation(
        self,
        cadence: str = "interval",
        inbound_trace_id: str | None = None,
    ) -> None:
        """Execute one reconciliation run and publish the report.

        Args:
            cadence: Tag identifying which trigger drove this run
                (``"interval"`` for the 5-minute internal loop,
                ``"eod_reconcile"`` for the 17:00 ET orchestrator tick).
            inbound_trace_id: Optional trace_id from the upstream
                ``schedule_tick`` to preserve cross-agent trace continuity
                (§2.4). When None, a fresh trace_id is minted.
        """
        with _tracer.start_as_current_span("monitor.reconciliation") as span:
            trace_id = inbound_trace_id or self._get_trace_id(span)

            result = await self._reconciliation.run(broker=BrokerSnapshot(), trace_id=trace_id)
            payload = result.to_schema_payload(
                trace_id=trace_id,
                circuit_breakers_active=self._active_circuit_breakers,
            )
            payload["cadence"] = cadence

            # Publish to Redis pub/sub
            try:
                await self._redis_client.publish(_CHANNEL_RECONCILIATION, payload)
            except Exception as exc:
                logger.warning("reconciliation_redis_publish_failed", extra={"error": str(exc)})

            # Persist to Postgres outbox
            if self._outbox is not None:
                try:
                    now = datetime.datetime.now(tz=datetime.UTC)
                    await self._outbox.publish(
                        agent_to="broadcast",
                        message_type="reconciliation_report",
                        payload=payload,
                        trace_id=uuid.UUID(trace_id),
                        schema_version=1,
                        dedup_key=f"recon:{cadence}:{now.strftime('%Y-%m-%dT%H:%M')}",
                    )
                except Exception as exc:
                    logger.warning("reconciliation_outbox_failed", extra={"error": str(exc)})

            logger.info(
                "reconciliation_completed",
                extra={
                    "cadence": cadence,
                    "status": result.reconciliation_status,
                    "divergent": result.positions_divergent,
                    "total": result.total_positions,
                    "trace_id": trace_id,
                },
            )

    # ------------------------------------------------------------------
    # Pub/sub subscription handlers
    # ------------------------------------------------------------------

    async def _subscribe_fill_reports(self) -> None:
        """Subscribe to fill_report channel and ingest into reconciliation."""
        await self._redis_client.subscribe(
            _CHANNEL_FILL_REPORT,
            self._handle_fill_report,
            stop_event=self._sub_stop,
        )

    async def _handle_fill_report(self, channel: str, message: str) -> None:
        """Ingest a fill_report message.

        Args:
            channel: Redis channel name.
            message: JSON-encoded fill_report payload.
        """
        try:
            msg: dict[str, Any] = json.loads(message)
            self._reconciliation.ingest_fill_report(msg)
        except (json.JSONDecodeError, Exception) as exc:
            logger.warning(
                "fill_report_ingest_failed",
                extra={"channel": channel, "error": str(exc)},
            )

    async def _subscribe_position_deltas(self) -> None:
        """Subscribe to position_delta channel."""
        await self._redis_client.subscribe(
            _CHANNEL_POSITION_DELTA,
            self._handle_position_delta,
            stop_event=self._sub_stop,
        )

    async def _handle_position_delta(self, channel: str, message: str) -> None:
        """Ingest a position_delta message.

        Args:
            channel: Redis channel name.
            message: JSON-encoded position_delta payload.
        """
        try:
            msg: dict[str, Any] = json.loads(message)
            self._reconciliation.ingest_position_delta(msg)
        except (json.JSONDecodeError, Exception) as exc:
            logger.warning(
                "position_delta_ingest_failed",
                extra={"channel": channel, "error": str(exc)},
            )

    async def _subscribe_slippage_reports(self) -> None:
        """Subscribe to slippage_report channel for capacity kill monitoring."""
        await self._redis_client.subscribe(
            _CHANNEL_SLIPPAGE_REPORT,
            self._handle_slippage_report,
            stop_event=self._sub_stop,
        )

    async def _handle_slippage_report(self, channel: str, message: str) -> None:
        """Accumulate daily slippage and check capacity kill criterion.

        Args:
            channel: Redis channel name.
            message: JSON-encoded slippage_report payload.
        """
        try:
            msg: dict[str, Any] = json.loads(message)
            sleeve_id = str(msg.get("sleeve_id", "unknown"))
            if sleeve_id not in self._daily_slippage_reports:
                self._daily_slippage_reports[sleeve_id] = []
            self._daily_slippage_reports[sleeve_id].append(msg)

            # Also feed decay detector if pnl_return is available
            signal_id = str(msg.get("signal_id", ""))
            if signal_id and sleeve_id:
                await self._maybe_run_capacity_kill(sleeve_id, msg)
        except (json.JSONDecodeError, Exception) as exc:
            logger.warning(
                "slippage_report_ingest_failed",
                extra={"channel": channel, "error": str(exc)},
            )

    async def _maybe_run_capacity_kill(self, sleeve_id: str, msg: dict[str, Any]) -> None:
        """Check capacity kill for a sleeve after receiving a slippage report."""
        reports = self._daily_slippage_reports.get(sleeve_id, [])
        realized, modeled = self._kill_engine.capacity.compute_daily_slippage(reports)
        today = datetime.date.today()
        kill_event = self._kill_engine.capacity.update_day(
            sleeve_id=sleeve_id,
            date=today,
            realized_slippage=realized,
            modeled_slippage=modeled,
        )
        if kill_event is not None:
            await self._handle_kill_event(kill_event)

    async def _subscribe_signal_library(self) -> None:
        """Subscribe to signal_library_update channel for decay tracking."""
        await self._redis_client.subscribe(
            _CHANNEL_SIGNAL_LIBRARY,
            self._handle_signal_library_update,
            stop_event=self._sub_stop,
        )

    async def _handle_signal_library_update(self, channel: str, message: str) -> None:
        """Handle signal_library_update — manage decay state for all signal transitions.

        Status transitions handled:
        - → validated / live / research: initialise decay state if not present.
        - → live (from paused): reset rolling-window state so a revived signal
          does not inherit stale decay measurements.
        - → paused / retired: freeze rolling window (state retained but not updated).
        - → cemetery / deprecated / hypothesis_retracted: delete decay state.

        Args:
            channel: Redis channel name.
            message: JSON-encoded signal_library_update payload.
        """
        try:
            msg: dict[str, Any] = json.loads(message)
            signal_id = str(msg.get("signal_id", ""))
            sleeve_id = str(msg.get("sleeve_id", ""))
            new_status = str(msg.get("new_status", ""))
            previous_status = str(msg.get("previous_status", ""))

            if not signal_id:
                return

            if new_status in ("validated", "live", "research"):
                if signal_id not in self._decay_states:
                    self._decay_states[signal_id] = DecayDetectorState(
                        signal_id=signal_id, sleeve_id=sleeve_id
                    )
                    logger.info(
                        "decay_state_initialised",
                        extra={"signal_id": signal_id, "status": new_status},
                    )
                elif new_status == "live" and previous_status in ("paused", "research"):
                    # Reactivation: reset rolling-window state to avoid stale decay
                    self._decay_states[signal_id] = DecayDetectorState(
                        signal_id=signal_id, sleeve_id=sleeve_id
                    )
                    logger.info(
                        "decay_state_reset_on_reactivation",
                        extra={
                            "signal_id": signal_id,
                            "previous_status": previous_status,
                            "new_status": new_status,
                        },
                    )

            elif new_status in ("paused",):
                # Freeze: retain existing state but log the pause
                logger.info(
                    "decay_state_frozen_on_pause",
                    extra={"signal_id": signal_id},
                )

            elif (
                new_status in ("cemetery", "deprecated", "hypothesis_retracted")
                and signal_id in self._decay_states
            ):
                del self._decay_states[signal_id]
                logger.info(
                    "decay_state_removed",
                    extra={"signal_id": signal_id, "new_status": new_status},
                )

        except (json.JSONDecodeError, Exception) as exc:
            logger.warning(
                "signal_library_update_failed",
                extra={"channel": channel, "error": str(exc)},
            )

    async def _subscribe_schedule(self) -> None:
        """Subscribe to ``events.schedule`` to receive orchestrator ticks.

        Drives the 17:00 ET ``eod_reconcile`` daily reconciliation report
        (§2.7). The orchestrator publishes ``schedule_tick`` messages on
        ``events.schedule`` for every cadence — we filter for ones that
        target this agent or carry the ``eod_reconcile`` cadence.
        """
        await self._redis_client.subscribe(
            _CHANNEL_SCHEDULE,
            self._handle_schedule_tick,
            stop_event=self._sub_stop,
        )

    async def _handle_schedule_tick(self, channel: str, message: str) -> None:
        """Handle an inbound ``schedule_tick`` message.

        Args:
            channel: Redis channel name.
            message: JSON-encoded ``schedule_tick.v1`` payload.
        """
        try:
            msg: dict[str, Any] = json.loads(message)
        except json.JSONDecodeError as exc:
            logger.warning(
                "schedule_tick_decode_failed",
                extra={"channel": channel, "error": str(exc)},
            )
            return

        target_agent = str(msg.get("target_agent", ""))
        cadence = str(msg.get("cadence", ""))
        if target_agent and target_agent != "monitor":
            return  # tick was for a different agent on the broadcast channel

        inbound_trace_id = str(msg.get("trace_id", "")) or None

        if cadence == "eod_reconcile":
            try:
                await self._run_reconciliation(
                    cadence="eod_reconcile",
                    inbound_trace_id=inbound_trace_id,
                )
            except Exception as exc:
                logger.warning(
                    "eod_reconcile_run_failed",
                    extra={"error": str(exc), "trace_id": inbound_trace_id},
                )
        else:
            logger.debug(
                "schedule_tick_ignored",
                extra={"cadence": cadence, "target": target_agent},
            )

    async def _subscribe_circuit_breaker(self) -> None:
        """Subscribe to circuit_breaker_set channel (informational)."""
        await self._redis_client.subscribe(
            _CHANNEL_CIRCUIT_BREAKER,
            self._handle_circuit_breaker,
            stop_event=self._sub_stop,
        )

    async def _handle_circuit_breaker(self, channel: str, message: str) -> None:
        """Track active circuit breakers for reconciliation reports.

        Args:
            channel: Redis channel name.
            message: JSON-encoded circuit_breaker_set payload.
        """
        try:
            msg: dict[str, Any] = json.loads(message)
            scope = str(msg.get("scope", ""))
            status = str(msg.get("status", "closed"))
            if status == "open" and scope and scope not in self._active_circuit_breakers:
                self._active_circuit_breakers.append(scope)
                logger.info(
                    "circuit_breaker_opened",
                    extra={"scope": scope, "triggered_by": msg.get("triggered_by")},
                )
            elif status == "closed" and scope in self._active_circuit_breakers:
                self._active_circuit_breakers.remove(scope)
                logger.info("circuit_breaker_closed", extra={"scope": scope})
        except (json.JSONDecodeError, Exception) as exc:
            logger.warning(
                "circuit_breaker_handle_failed",
                extra={"channel": channel, "error": str(exc)},
            )

    # ------------------------------------------------------------------
    # Decay alert publishing
    # ------------------------------------------------------------------

    async def process_trade_outcome(
        self,
        signal_id: str,
        sleeve_id: str,
        pnl_return: float,
        is_win: bool,
    ) -> None:
        """Feed a trade outcome into the decay detectors.

        Args:
            signal_id: Signal that produced the trade.
            sleeve_id: Sleeve.
            pnl_return: Normalised per-trade P&L return.
            is_win: True if the trade was profitable.
        """
        if signal_id not in self._decay_states:
            self._decay_states[signal_id] = DecayDetectorState(
                signal_id=signal_id, sleeve_id=sleeve_id
            )

        state = self._decay_states[signal_id]
        new_state, events = self._decay_detector.update(state, pnl_return, is_win)
        self._decay_states[signal_id] = new_state

        for event in events:
            await self._publish_decay_alert(event)
            if event.severity == "terminal" and self._cemetery is not None:
                await self._retire_signal_from_decay(event)

    async def _publish_decay_alert(self, event: DecayEvent) -> None:
        """Build and publish a decay_alert message.

        Args:
            event: DecayEvent from the detector.
        """
        with _tracer.start_as_current_span("monitor.decay_alert") as span:
            trace_id = self._get_trace_id(span)
            today = datetime.date.today()
            payload: dict[str, Any] = {
                "trace_id": trace_id,
                "schema_version": 1,
                "emitted_at": datetime.datetime.now(tz=datetime.UTC).isoformat(),
                "signal_id": event.signal_id,
                "sleeve_id": event.sleeve_id,
                "detector": event.detector,
                "severity": event.severity,
                "alert_date": today.isoformat(),
                "description": event.description,
                "detector_value": event.detector_value,
                "detector_threshold": event.detector_threshold,
                "sharpe_rolling_63d": event.sharpe_63d,
                "sharpe_rolling_21d": event.sharpe_21d,
                "recommended_action": event.recommended_action,
                "n_live_trades_to_date": event.n_live_trades,
            }

            try:
                await self._redis_client.publish(_CHANNEL_DECAY, payload)
            except Exception as exc:
                logger.warning("decay_alert_publish_failed", extra={"error": str(exc)})

            if self._outbox is not None:
                try:
                    await self._outbox.publish(
                        agent_to="broadcast",
                        message_type="decay_alert",
                        payload=payload,
                        trace_id=uuid.UUID(trace_id),
                        schema_version=1,
                    )
                except Exception as exc:
                    logger.warning("decay_alert_outbox_failed", extra={"error": str(exc)})

    async def _retire_signal_from_decay(self, event: DecayEvent) -> None:
        """Retire a signal to the cemetery following a terminal decay event.

        Args:
            event: Terminal DecayEvent.
        """
        assert self._cemetery is not None
        state = self._decay_states.get(event.signal_id)
        n_trades = state.n_live_trades if state is not None else None

        entry = await self._cemetery.retire_signal(
            signal_id=event.signal_id,
            sleeve_id=event.sleeve_id,
            retirement_reason=event.description,
            triggering_detector=event.detector,
            total_live_trades=n_trades,
        )
        await self._publish_cemetery_entry(entry)

    async def _publish_cemetery_entry(self, entry: CemeteryEntry) -> None:
        """Build and publish a cemetery_entry message.

        Args:
            entry: The CemeteryEntry to publish.
        """
        with _tracer.start_as_current_span("monitor.cemetery_entry") as span:
            trace_id = self._get_trace_id(span)
            payload = entry.to_schema_payload(trace_id=trace_id)

            try:
                await self._redis_client.publish(_CHANNEL_CEMETERY, payload)
            except Exception as exc:
                logger.warning("cemetery_entry_redis_failed", extra={"error": str(exc)})

            if self._outbox is not None:
                try:
                    await self._outbox.publish(
                        agent_to="broadcast",
                        message_type="cemetery_entry",
                        payload=payload,
                        trace_id=uuid.UUID(trace_id),
                        schema_version=1,
                        dedup_key=f"cemetery:{entry.signal_id}:{entry.retirement_date.isoformat()}",
                    )
                except Exception as exc:
                    logger.warning("cemetery_entry_outbox_failed", extra={"error": str(exc)})

    # ------------------------------------------------------------------
    # Kill event handling
    # ------------------------------------------------------------------

    async def _handle_kill_event(self, event: KillEvent) -> None:
        """Process a kill event — publish a decay alert with terminal severity
        and publish a circuit_breaker_set message upstream to orchestrator.

        Args:
            event: KillEvent from the kill criteria engine.
        """
        decay_event = DecayEvent(
            signal_id=event.signal_id,
            sleeve_id=event.sleeve_id,
            detector=event.kill_type,
            severity="terminal",
            description=event.description,
            recommended_action=event.recommended_action,
        )
        await self._publish_decay_alert(decay_event)

        # Publish circuit_breaker_set to orchestrator via durable outbox (F-06)
        await self._publish_kill_circuit_breaker(event)

        # Retire to cemetery if it's a velocity kill (direct signal retirement)
        if event.kill_type == "velocity_kill" and event.signal_id and self._cemetery is not None:
            try:
                entry = await self._cemetery.retire_signal(
                    signal_id=event.signal_id,
                    sleeve_id=event.sleeve_id,
                    retirement_reason=event.description,
                    triggering_detector=event.kill_type,
                )
                await self._publish_cemetery_entry(entry)
            except Exception as exc:
                logger.warning(
                    "kill_event_cemetery_retire_failed",
                    extra={"signal_id": event.signal_id, "error": str(exc)},
                )

    async def _publish_kill_circuit_breaker(self, event: KillEvent) -> None:
        """Publish a circuit_breaker_set message to orchestrator when a kill fires.

        Uses the durable Postgres outbox so the Orchestrator receives it even
        if it restarts.  Validates the payload against the schema before inserting.

        Args:
            event: KillEvent that triggered the circuit breaker notification.
        """
        with _tracer.start_as_current_span("monitor.kill_circuit_breaker") as span:
            trace_id = self._get_trace_id(span)
            now = datetime.datetime.now(tz=datetime.UTC)

            # Map kill type to a crisp reason string
            kill_type_map = {
                "velocity_kill": "Velocity kill triggered",
                "concentration_kill": "Concentration kill triggered",
                "capacity_kill": "Capacity kill triggered",
            }
            reason = (
                f"{kill_type_map.get(event.kill_type, event.kill_type)}: "
                f"sleeve={event.sleeve_id!r} — {event.description}"
            )

            payload: dict[str, Any] = {
                "trace_id": trace_id,
                "schema_version": 1,
                "emitted_at": now.isoformat(),
                "scope": "monitor",
                "status": "open",
                "action": "halt",
                "triggered_by": "monitor",
                "triggered_at": now.isoformat(),
                "reason": reason,
                "auto_reset_at": None,
            }

            # Publish to Redis pub/sub
            try:
                await self._redis_client.publish(_CHANNEL_CIRCUIT_BREAKER, payload)
            except Exception as exc:
                logger.warning("kill_cb_redis_publish_failed", extra={"error": str(exc)})

            # Persist to outbox (durable delivery to orchestrator)
            if self._outbox is not None:
                try:
                    await self._outbox.publish(
                        agent_to="orchestrator",
                        message_type="circuit_breaker_set",
                        payload=payload,
                        trace_id=uuid.UUID(trace_id),
                        schema_version=1,
                        dedup_key=f"kill_cb:{event.kill_type}:{event.sleeve_id}:{now.strftime('%Y%m%dT%H%M')}",
                    )
                    logger.warning(
                        "kill_circuit_breaker_published",
                        extra={
                            "kill_type": event.kill_type,
                            "sleeve_id": event.sleeve_id,
                            "trace_id": trace_id,
                        },
                    )
                except Exception as exc:
                    logger.warning("kill_cb_outbox_publish_failed", extra={"error": str(exc)})

    # ------------------------------------------------------------------
    # §11.3 risk-kill ingestion (live DD / sleeve DD / regime / Sharpe)
    # ------------------------------------------------------------------

    async def ingest_portfolio_equity(
        self,
        equity_usd: float,
        as_of: datetime.date | None = None,
    ) -> None:
        """Feed a daily portfolio equity observation into the live-DD checker.

        Args:
            equity_usd: Current portfolio equity in dollars.
            as_of: Date of the observation (defaults to today UTC).
        """
        event = self._risk_kill_engine.live_dd.update(equity_usd=equity_usd, as_of=as_of)
        if event is not None:
            await self._handle_risk_kill_event(event)

    async def ingest_sleeve_equity(
        self,
        sleeve_id: str,
        equity_usd: float,
        as_of: datetime.date | None = None,
    ) -> None:
        """Feed a daily sleeve equity observation into the sleeve-DD checker.

        Args:
            sleeve_id: Sleeve identifier.
            equity_usd: Sleeve equity in dollars.
            as_of: Date of the observation (defaults to today UTC).
        """
        event = self._risk_kill_engine.sleeve_dd.update(
            sleeve_id=sleeve_id, equity_usd=equity_usd, as_of=as_of
        )
        if event is not None:
            await self._handle_risk_kill_event(event)

    async def ingest_regime_accuracy(
        self,
        accuracy_pct: float,
        as_of: datetime.date | None = None,
    ) -> None:
        """Feed a daily regime classifier accuracy reading into the regime kill.

        Args:
            accuracy_pct: Today's regime classifier accuracy in percent.
            as_of: Date of the observation (defaults to today UTC).
        """
        event = self._risk_kill_engine.regime.update(accuracy_pct=accuracy_pct, as_of=as_of)
        if event is not None:
            await self._handle_risk_kill_event(event)

    async def ingest_sleeve_monthly_sharpe(
        self,
        sleeve_id: str,
        month_label: str,
        live_sharpe: float,
    ) -> None:
        """Feed a sleeve's monthly live Sharpe into the sleeve-Sharpe kill.

        Args:
            sleeve_id: Sleeve identifier.
            month_label: Month label (e.g. ``"2026-04"``).
            live_sharpe: Annualised live Sharpe for the month.
        """
        event = self._risk_kill_engine.sleeve_sharpe.update_month(
            sleeve_id=sleeve_id,
            month_label=month_label,
            live_sharpe=live_sharpe,
        )
        if event is not None:
            await self._handle_risk_kill_event(event)

    async def _handle_risk_kill_event(self, event: RiskKillEvent) -> None:
        """Publish a §11.3 risk-kill event as a terminal decay alert plus circuit breaker.

        Mirrors :meth:`_handle_kill_event` for the growth-fund kills so the
        downstream alerting / orchestrator pathways are uniform.

        Args:
            event: RiskKillEvent from :class:`RiskKillEngine`.
        """
        # Reuse the decay-alert envelope: scope flows into ``sleeve_id`` for
        # routing (“portfolio” / “regime” / sleeve_id) and detector identifies
        # the kill type.
        decay_event = DecayEvent(
            signal_id="",
            sleeve_id=event.scope,
            detector=event.kill_type,
            severity="terminal",
            description=event.description,
            recommended_action=event.recommended_action,
        )
        await self._publish_decay_alert(decay_event)

        # Publish a circuit_breaker_set so the orchestrator can react.
        with _tracer.start_as_current_span("monitor.risk_kill_circuit_breaker") as span:
            trace_id = self._get_trace_id(span)
            now = datetime.datetime.now(tz=datetime.UTC)

            # Map to circuit_breaker_set.v1 enum scopes (global / regime / monitor).
            # Per-sleeve scoping is conveyed through the ``reason`` field because
            # the schema does not have a sleeve scope.
            scope_for_cb = (
                "global"
                if event.kill_type == "live_dd_kill"
                else "regime"
                if event.kill_type == "regime_accuracy_kill"
                else "monitor"
            )
            # Schema action enum: {pause, halt, resume, none}.
            action = "pause" if event.kill_type == "regime_accuracy_kill" else "halt"
            payload: dict[str, Any] = {
                "trace_id": trace_id,
                "schema_version": 1,
                "emitted_at": now.isoformat(),
                "scope": scope_for_cb,
                "status": "open",
                "action": action,
                "triggered_by": "monitor",
                "triggered_at": now.isoformat(),
                "reason": (f"{event.kill_type}: scope={event.scope!r} — {event.description}"),
                "auto_reset_at": None,
            }
            try:
                await self._redis_client.publish(_CHANNEL_CIRCUIT_BREAKER, payload)
            except Exception as exc:
                logger.warning("risk_kill_cb_redis_publish_failed", extra={"error": str(exc)})
            if self._outbox is not None:
                try:
                    await self._outbox.publish(
                        agent_to="orchestrator",
                        message_type="circuit_breaker_set",
                        payload=payload,
                        trace_id=uuid.UUID(trace_id),
                        schema_version=1,
                        dedup_key=f"risk_kill:{event.kill_type}:{event.scope}:{now.strftime('%Y%m%dT%H%M')}",
                    )
                except Exception as exc:
                    logger.warning("risk_kill_cb_outbox_publish_failed", extra={"error": str(exc)})

    # ------------------------------------------------------------------
    # Helpers
    # ------------------------------------------------------------------

    @staticmethod
    def _get_trace_id(span: Any) -> str:
        """Extract trace ID from an OTEL span, falling back to uuid4."""
        ctx = span.get_span_context()
        if ctx.is_valid:
            return str(uuid.UUID(int=ctx.trace_id))
        return str(uuid.uuid4())

    @staticmethod
    def _map_heartbeat_status(hb_status: str) -> str:
        """Map heartbeat status to subsystem health status.

        Args:
            hb_status: Status from AgentHealthState.

        Returns:
            One of 'ok', 'degraded', 'critical', 'unavailable'.
        """
        mapping = {
            "ok": "ok",
            "starting": "ok",
            "stopping": "degraded",
            "degraded": "degraded",
            "stale": "critical",
            "unknown": "unavailable",
        }
        return mapping.get(hb_status, "unavailable")
