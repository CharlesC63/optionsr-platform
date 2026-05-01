"""OrchestratorAgent — The GP / CIO for OptionsR.

Inherits BaseAgent (which wires HeartbeatMixin + OTELMixin).
Pulls all config from AgentConfig + OrchestratorSettings.
Does NOT trade, does NOT generate signals, does NOT size positions.

Responsibilities implemented here:
1. Schedule loop — drives MarketScheduler every 60s; publishes schedule_tick.
2. Message drain loop — drains orchestrator inbox from outbox table.
3. Circuit breaker monitor — evaluates breakers on every fill/slippage/P&L.
4. Execution context republisher — on every regime_update, rebuilds and
   republishes execution_context_update.
5. Allocation engine — quarterly + ratchet reallocation, publishes
   allocation_update.
6. Heartbeat staleness monitor — checks all agents' heartbeat keys in Redis
   every 60s; fires circuit_breaker_set halt if any 2x stale.
7. Postgres state persistence — writes allocation + circuit-breaker history.

All outbox publishes use OutboxClient (Postgres + trace_id propagation).
Redis is used for circuit:status (TTL 120s) and context:current (TTL 60s)
broadcast as required by Master Plan §2.8.
"""

from __future__ import annotations

import asyncio
import contextlib
import datetime
import json
import logging
import uuid
from typing import Any

import asyncpg
from optionsr_agent.base import BaseAgent
from optionsr_agent.config import AgentConfig
from optionsr_agent.outbox import OutboxClient
from optionsr_agent.schema_loader import SchemaLoader

from orchestrator.allocation import AllocationEngine, SleeveStats
from orchestrator.circuit_breakers import CircuitBreakerManager
from orchestrator.execution_context import (
    build_execution_context_from_regime,
    build_execution_context_manual_halt,
)
from orchestrator.policies import OrchestratorSettings
from orchestrator.schedule import MarketScheduler, build_schedule_tick_payload

logger = logging.getLogger(__name__)
UTC = datetime.UTC

# ---------------------------------------------------------------------------
# Agents and known targets
# ---------------------------------------------------------------------------

DOWNSTREAM_AGENTS = ["regime", "hypothesis", "signal_research", "risk", "execution", "monitor"]


class OrchestratorAgent(BaseAgent):
    """Orchestrator Agent — capital allocation, circuit breakers, schedule.

    Attributes:
        orch_settings: Orchestrator-specific policy knobs.
        _breakers: CircuitBreakerManager instance.
        _scheduler: MarketScheduler instance.
        _allocation_engine: AllocationEngine instance.
        _sleeves: Current sleeve performance stats (populated from messages).
        _total_aum: Fund AUM estimate (USD).
        _pg_pool: asyncpg pool; None until startup.
        _outbox: OutboxClient; None until startup.
        _schema_loader: JSON schema validator.
        _last_allocation_date: Date of last allocation_update emission.
    """

    def __init__(
        self,
        config: AgentConfig,
        orch_settings: OrchestratorSettings | None = None,
        pg_pool: asyncpg.Pool | None = None,
    ) -> None:
        """Initialise the Orchestrator Agent.

        Args:
            config: Standard agent config (agent_name must be "orchestrator").
            orch_settings: Optional Orchestrator-specific settings.
                Loaded from env if not provided.
            pg_pool: Optional pre-built asyncpg pool (for testing).
        """
        super().__init__(config)
        self.orch_settings = orch_settings or OrchestratorSettings()
        self._pg_pool_override: asyncpg.Pool | None = pg_pool
        self._pg_pool: asyncpg.Pool | None = None
        self._outbox: OutboxClient | None = None
        self._schema_loader = SchemaLoader()
        self._breakers = CircuitBreakerManager(self.orch_settings)
        self._scheduler = MarketScheduler(self.orch_settings)
        self._allocation_engine = AllocationEngine(self.orch_settings)
        self._sleeves: dict[str, SleeveStats] = {}
        self._total_aum = 10_000.0
        self._last_allocation_date: datetime.date | None = None
        self._last_quarterly_check: str | None = None
        self._drain_stop = asyncio.Event()

    # ------------------------------------------------------------------
    # Lifecycle
    # ------------------------------------------------------------------

    async def _startup(self) -> None:
        """Initialise Postgres pool and outbox client."""
        if self._pg_pool_override is not None:
            self._pg_pool = self._pg_pool_override
        else:
            self._pg_pool = await asyncpg.create_pool(  # type: ignore[no-untyped-call,unused-ignore]
                self.config.postgres_url,
                min_size=self.config.pg_pool_min_size,
                max_size=self.config.pg_pool_max_size,
            )
        self._outbox = OutboxClient(
            pool=self._pg_pool,
            agent_from="orchestrator",
            schema_loader=self._schema_loader,
        )
        self.log.info("orchestrator_startup_complete")

    async def _shutdown(self) -> None:
        """Stop drain loop and close pool."""
        self._drain_stop.set()
        if self._pg_pool is not None and self._pg_pool_override is None:
            await self._pg_pool.close()  # type: ignore[no-untyped-call,unused-ignore]

    # ------------------------------------------------------------------
    # Main loop
    # ------------------------------------------------------------------

    async def run_forever(self) -> None:
        """Run the Orchestrator main loop indefinitely.

        1. Start-up: open pool, wire outbox.
        2. Start background drain loop (asyncio task).
        3. Enter 60s tick loop: run schedule + heartbeat staleness check.
        """
        await self._startup()

        drain_task = asyncio.create_task(
            self._drain_loop(),
            name="orchestrator:drain",
        )

        try:
            async for _ in self._tick(interval_s=self.orch_settings.schedule_tick_interval_s):
                now_utc = datetime.datetime.now(tz=UTC)
                await self._run_schedule_tick(now_utc)
                await self._check_heartbeat_staleness(now_utc)
                await self._maybe_quarterly_allocation(now_utc.date())
        finally:
            drain_task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await drain_task
            await self._shutdown()

    # ------------------------------------------------------------------
    # Schedule loop
    # ------------------------------------------------------------------

    async def _run_schedule_tick(self, now_utc: datetime.datetime) -> None:
        """Evaluate the market scheduler and publish due schedule_tick messages.

        Args:
            now_utc: Current UTC time.
        """
        if self._outbox is None:
            return

        due = self._scheduler.due_cadences(now_utc)
        for cadence, targets in due:
            for target_agent in targets:
                trace_id = uuid.uuid4()
                payload = build_schedule_tick_payload(
                    target_agent=target_agent,
                    cadence=cadence,
                    now_utc=now_utc,
                    trace_id=trace_id,
                )
                dedup = f"schedule:{cadence}:{target_agent}:{now_utc.strftime('%Y%m%dT%H%M')}"
                try:
                    await self._outbox.publish(
                        agent_to=target_agent,
                        message_type="schedule_tick",
                        payload=payload,
                        trace_id=trace_id,
                        dedup_key=dedup,
                    )
                    # Also broadcast via Redis pub/sub
                    await self._redis_client.publish(
                        "events.schedule",
                        payload,
                    )
                    self.log.debug(
                        "schedule_tick_emitted",
                        extra={"cadence": cadence, "target": target_agent},
                    )
                except Exception as exc:
                    self.log.warning(
                        "schedule_tick_publish_failed",
                        extra={"cadence": cadence, "target": target_agent, "error": str(exc)},
                    )

    # ------------------------------------------------------------------
    # Heartbeat staleness
    # ------------------------------------------------------------------

    async def _check_heartbeat_staleness(self, now_utc: datetime.datetime) -> None:
        """Check all downstream agent heartbeats; trip availability breaker if stale.

        Master Plan §2.1: if any agent exceeds expected cadence by 2x,
        fire PagerDuty alert and halt entries.

        Uses record_agent_staleness() (not record_rejection()) so the availability
        breaker fires rather than the consecutive_rejects trade breaker (F-D-03).
        Per-agent dedup prevents re-firing within the stale_dedup_window.

        Args:
            now_utc: Current UTC time.
        """
        stale_threshold_s = self.config.heartbeat_ttl_s * self.orch_settings.agent_stale_multiplier
        for agent_name in DOWNSTREAM_AGENTS:
            key = f"heartbeat:{agent_name}"
            val = await self._redis_client.get(key)
            if val is None:
                self.log.warning(
                    "heartbeat_missing",
                    extra={"agent": agent_name, "stale_threshold_s": stale_threshold_s},
                )
                # F-D-03: Use availability breaker, not consecutive_rejects
                events = self._breakers.record_agent_staleness(agent_name, now_utc)
                await self._handle_breaker_events(events, now_utc)
            else:
                # Agent is alive — clear any staleness dedup for it
                recovery_events = self._breakers.clear_agent_staleness(agent_name, now_utc)
                if recovery_events:
                    await self._handle_breaker_events(recovery_events, now_utc)

    # ------------------------------------------------------------------
    # Drain loop (message consumption)
    # ------------------------------------------------------------------

    async def _drain_loop(self) -> None:
        """Continuously drain the orchestrator's outbox inbox.

        Runs at 5s intervals until ``_drain_stop`` is set.
        """
        while not self._drain_stop.is_set():
            try:
                await self._drain_batch()
            except Exception as exc:
                self.log.warning(
                    "drain_loop_error",
                    extra={"error": str(exc)},
                )
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(
                    self._drain_stop.wait(),
                    timeout=5.0,
                )

    async def _drain_batch(self) -> None:
        """Drain one batch of messages from the outbox."""
        if self._outbox is None:
            return
        await self._outbox.drain(
            agent_id="orchestrator",
            batch_size=self.orch_settings.allocation_drain_batch_size,
            handler=self._handle_message,
        )

    # ------------------------------------------------------------------
    # Message handler dispatch
    # ------------------------------------------------------------------

    async def _handle_message(self, record: dict[str, Any]) -> None:
        """Route an inbound outbox record to the correct handler.

        Args:
            record: Raw outbox row dict from ``OutboxClient.drain``.
        """
        msg_type: str = record.get("message_type", "")
        payload: dict[str, Any] = record.get("payload", {})
        if isinstance(payload, str):
            payload = json.loads(payload)

        handlers = {
            "agent_health_report": self._on_agent_health_report,
            "regime_update": self._on_regime_update,
            "fill_report": self._on_fill_report,
            "trade_rejection": self._on_trade_rejection,
            "slippage_report": self._on_slippage_report,
            "position_delta": self._on_position_delta,
            "reconciliation_report": self._on_reconciliation_report,
            "signal_library_update": self._on_signal_library_update,
            "cemetery_entry": self._on_cemetery_entry,
            "decay_alert": self._on_decay_alert,
            "hypothesis_proposal": self._on_noop,
            "candidate_signal_batch": self._on_noop,
            "trade_approval": self._on_noop,
        }
        handler = handlers.get(msg_type, self._on_unknown_message)
        await handler(payload)

    async def _on_regime_update(self, payload: dict[str, Any]) -> None:
        """Handle regime_update: rebuild and publish execution context."""
        ctx = build_execution_context_from_regime(payload)
        ctx_payload = ctx.to_outbox_payload()

        # Write to Redis context:current (TTL 60s)
        await self._redis_client.set_with_ttl(
            "context:current",
            json.dumps(ctx_payload),
            ttl_s=self.orch_settings.context_redis_ttl_s,
        )

        # Publish via outbox to all agents + Redis channel
        if self._outbox is not None:
            for agent in DOWNSTREAM_AGENTS:
                dedup = f"ctx:{ctx.bar_close_ts.isoformat()}:{agent}"
                await self._outbox.publish(
                    agent_to=agent,
                    message_type="execution_context_update",
                    payload=ctx_payload,
                    trace_id=ctx.trace_id,
                    dedup_key=dedup,
                )

        await self._redis_client.publish("events.context", ctx_payload)
        self.log.debug(
            "execution_context_published",
            extra={"is_stressed": ctx.is_stressed, "scalar": ctx.effective_sizing_scalar},
        )

    async def _on_fill_report(self, payload: dict[str, Any]) -> None:
        """Handle fill_report: reset consecutive reject counter."""
        events = self._breakers.record_fill()
        await self._handle_breaker_events(events, datetime.datetime.now(tz=UTC))

        # Update P&L tracking
        try:
            slippage_str = payload.get("slippage_dollars", "0.00")
            slippage = float(str(slippage_str))
            today = datetime.date.today()
            events2 = self._breakers.record_pnl(-slippage, today)
            await self._handle_breaker_events(events2, datetime.datetime.now(tz=UTC))
        except (ValueError, TypeError):
            pass

    async def _on_trade_rejection(self, payload: dict[str, Any]) -> None:
        """Handle trade_rejection: increment consecutive reject counter."""
        now = datetime.datetime.now(tz=UTC)
        events = self._breakers.record_rejection(now)
        await self._handle_breaker_events(events, now)

    async def _on_slippage_report(self, payload: dict[str, Any]) -> None:
        """Handle slippage_report: update P&L running total."""
        try:
            slippage = float(str(payload.get("total_slippage_dollars", "0.00")))
            today = datetime.date.today()
            events = self._breakers.record_pnl(-slippage, today)
            await self._handle_breaker_events(events, datetime.datetime.now(tz=UTC))
        except (ValueError, TypeError):
            pass

    async def _on_position_delta(self, payload: dict[str, Any]) -> None:
        """Handle position_delta: update AUM estimate and P&L."""
        try:
            pnl = float(str(payload.get("unrealized_pnl_dollars", "0.00")))
            today = datetime.date.today()
            events = self._breakers.record_pnl(pnl, today)
            await self._handle_breaker_events(events, datetime.datetime.now(tz=UTC))
        except (ValueError, TypeError):
            pass

    async def _on_signal_library_update(self, payload: dict[str, Any]) -> None:
        """Handle signal_library_update: update sleeve EV stats for ratchet.

        Supports both schema v1 (ev_per_dollar, n_live_trades, sharpe_rolling_63d
        absent) and v2 (fields present).  Missing fields are treated as None and
        the ratchet trigger is skipped for that update.
        """
        sleeve_id: str = str(payload.get("sleeve_id", ""))
        if not sleeve_id:
            return
        # v2 fields: present in schema v2, absent (None) in v1
        ev = payload.get("ev_per_dollar")  # None in v1 payloads
        n_trades = payload.get("n_live_trades")  # None in v1 payloads
        sharpe = payload.get("sharpe_rolling_63d")  # None in v1 payloads

        if sleeve_id not in self._sleeves:
            self._sleeves[sleeve_id] = SleeveStats(sleeve_id=sleeve_id)
        s = self._sleeves[sleeve_id]
        if ev is not None:
            with contextlib.suppress(ValueError, TypeError):
                s.ev_per_dollar = float(str(ev))
        if n_trades is not None:
            with contextlib.suppress(ValueError, TypeError):
                s.n_live_trades = int(n_trades)
        if sharpe is not None:
            with contextlib.suppress(ValueError, TypeError):
                s.sharpe_rolling_63d = float(str(sharpe))

        # Check ratchet
        if self._allocation_engine.evaluate_ratchet(list(self._sleeves.values())):
            today = datetime.date.today()
            await self._emit_allocation(today, ratchet=True)

    async def _on_agent_health_report(self, payload: dict[str, Any]) -> None:
        """Handle agent_health_report: log but no action needed from Orchestrator."""
        agent_id = payload.get("agent_id", "unknown")
        status = payload.get("overall_status", "unknown")
        self.log.info(
            "agent_health_report_received",
            extra={"agent_id": agent_id, "status": status},
        )

    async def _on_reconciliation_report(self, payload: dict[str, Any]) -> None:
        """Handle reconciliation_report: log reconciliation data."""
        self.log.info(
            "reconciliation_report_received",
            extra={"payload_keys": list(payload.keys())},
        )

    async def _on_cemetery_entry(self, payload: dict[str, Any]) -> None:
        """Handle cemetery_entry: note signal retirement for next allocation review."""
        signal_id = payload.get("signal_id", "unknown")
        self.log.info(
            "cemetery_entry_received",
            extra={"signal_id": signal_id},
        )

    async def _on_decay_alert(self, payload: dict[str, Any]) -> None:
        """Handle decay_alert: may trigger execution context stress update."""
        signal_id = payload.get("signal_id", "unknown")
        self.log.warning(
            "decay_alert_received",
            extra={"signal_id": signal_id},
        )

    async def _on_noop(self, payload: dict[str, Any]) -> None:
        """No-op handler for message types Orchestrator passively receives."""

    async def _on_unknown_message(self, payload: dict[str, Any]) -> None:
        """Log unrecognised message types."""
        self.log.warning(
            "unknown_message_type",
            extra={"payload_keys": list(payload.keys())},
        )

    # ------------------------------------------------------------------
    # Circuit breaker event handling
    # ------------------------------------------------------------------

    async def _handle_breaker_events(
        self,
        events: list[Any],
        now_utc: datetime.datetime,
    ) -> None:
        """Publish circuit_breaker_set messages for any breaker state changes.

        Args:
            events: List of ``CircuitBreakerEvent`` objects.
            now_utc: Current UTC time.
        """
        for event in events:
            payload = event.to_outbox_payload(triggered_by="orchestrator")
            trace_id = event.trace_id

            # Write to Redis circuit:status hash (TTL 120s per field)
            # F-D-05: Use HSET so each breaker has its own field;
            # preserves concurrent multi-breaker state.
            await self._redis_client.hset_with_ttl(
                "circuit:status",
                event.breaker_name,
                json.dumps(payload),
                ttl_s=self.orch_settings.circuit_redis_ttl_s,
            )

            # Persist to Postgres history table
            await self._persist_breaker_event(event, now_utc)

            # Publish to all agents via outbox + Redis channel
            if self._outbox is not None:
                for agent in [*DOWNSTREAM_AGENTS, "orchestrator"]:
                    dedup = f"cb:{event.breaker_name}:{event.status}:{now_utc.isoformat()}"
                    try:
                        await self._outbox.publish(
                            agent_to=agent,
                            message_type="circuit_breaker_set",
                            payload=payload,
                            trace_id=trace_id,
                            dedup_key=dedup,
                        )
                    except Exception as exc:
                        self.log.warning(
                            "circuit_breaker_publish_failed",
                            extra={"agent": agent, "error": str(exc)},
                        )

            await self._redis_client.publish("events.circuit", payload)

            # If halt, also publish a stressed execution context
            if event.action == "halt" and self._outbox is not None:
                stress_ctx = build_execution_context_manual_halt(
                    reason=event.reason,
                    override_type="circuit_halt",
                    trace_id=trace_id,
                )
                ctx_payload = stress_ctx.to_outbox_payload()
                await self._redis_client.set_with_ttl(
                    "context:current",
                    json.dumps(ctx_payload),
                    ttl_s=self.orch_settings.context_redis_ttl_s,
                )
                await self._redis_client.publish("events.context", ctx_payload)

            self.log.warning(
                "circuit_breaker_event",
                extra={
                    "breaker": event.breaker_name,
                    "status": event.status,
                    "action": event.action,
                    "reason": event.reason,
                },
            )

    # ------------------------------------------------------------------
    # Allocation
    # ------------------------------------------------------------------

    async def _maybe_quarterly_allocation(self, today: datetime.date) -> None:
        """Emit allocation_update at the start of each new quarter.

        Args:
            today: Current trading date.
        """
        q = f"{today.year}Q{(today.month - 1) // 3 + 1}"
        if self._last_quarterly_check == q:
            return
        self._last_quarterly_check = q

        # First trading day of new quarter check
        if today.month in (1, 4, 7, 10) and today.day <= 3:
            await self._emit_allocation(today, ratchet=False)

    async def _emit_allocation(
        self,
        as_of: datetime.date,
        ratchet: bool = False,
    ) -> None:
        """Compute and publish an allocation_update message.

        Args:
            as_of: Effective date for the allocation.
            ratchet: True if this is a mid-quarter ratchet.
        """
        if not self._sleeves:
            self.log.info("no_sleeves_to_allocate")
            return

        result = self._allocation_engine.compute_allocation(
            sleeves=list(self._sleeves.values()),
            total_capital=self._total_aum,
            as_of=as_of,
            ratchet_triggered=ratchet,
        )
        payload = result.to_outbox_payload(
            per_name_cap_pct=self.orch_settings.per_name_cap_pct,
            per_day_risk_cap_pct=self.orch_settings.per_day_risk_cap_pct,
        )

        # Persist to history table
        await self._persist_allocation(result)

        if self._outbox is not None:
            # F-D-02: Fan out to both risk and monitor in the same logical transaction
            for fan_out_agent in ("risk", "monitor"):
                dedup = f"alloc:{result.review_quarter}:{as_of.isoformat()}:{'ratchet' if ratchet else 'quarterly'}:{fan_out_agent}"
                await self._outbox.publish(
                    agent_to=fan_out_agent,
                    message_type="allocation_update",
                    payload=payload,
                    trace_id=result.trace_id,
                    dedup_key=dedup,
                )
            await self._redis_client.publish("events.allocation", payload)
            self._last_allocation_date = as_of
            self.log.info(
                "allocation_published",
                extra={
                    "quarter": result.review_quarter,
                    "ratchet": ratchet,
                    "n_sleeves": len(result.lines),
                },
            )

    # ------------------------------------------------------------------
    # Postgres persistence helpers
    # ------------------------------------------------------------------

    async def _persist_allocation(self, result: Any) -> None:
        """Write allocation result to orchestrator_allocation_history.

        Args:
            result: AllocationResult from AllocationEngine.
        """
        if self._pg_pool is None:
            return
        try:
            payload_json = json.dumps(result.to_outbox_payload())
            async with self._pg_pool.acquire() as conn:  # type: ignore[no-untyped-call,unused-ignore]
                await conn.execute(
                    """
                    INSERT INTO orchestrator_allocation_history
                        (trace_id, review_quarter, effective_date, total_capital,
                         n_sleeves, ratchet_triggered, payload_json, created_at)
                    VALUES ($1, $2, $3, $4, $5, $6, $7, NOW())
                    ON CONFLICT (trace_id) DO NOTHING
                    """,
                    str(result.trace_id),
                    result.review_quarter,
                    result.effective_date,
                    result.total_capital,
                    len(result.lines),
                    result.ratchet_triggered,
                    payload_json,
                )
        except Exception as exc:
            self.log.warning(
                "persist_allocation_failed",
                extra={"error": str(exc)},
            )

    async def _persist_breaker_event(
        self,
        event: Any,
        now_utc: datetime.datetime,
    ) -> None:
        """Write a circuit breaker event to orchestrator_circuit_breaker_history.

        Args:
            event: CircuitBreakerEvent.
            now_utc: Current UTC time.
        """
        if self._pg_pool is None:
            return
        try:
            async with self._pg_pool.acquire() as conn:  # type: ignore[no-untyped-call,unused-ignore]
                await conn.execute(
                    """
                    INSERT INTO orchestrator_circuit_breaker_history
                        (trace_id, breaker_name, scope, status, action,
                         reason, triggered_at, auto_reset_at, created_at)
                    VALUES ($1, $2, $3, $4, $5, $6, $7, $8, NOW())
                    ON CONFLICT (trace_id, breaker_name) DO NOTHING
                    """,
                    str(event.trace_id),
                    event.breaker_name,
                    event.scope,
                    event.status,
                    event.action,
                    event.reason,
                    event.triggered_at,
                    event.auto_reset_at,
                )
        except Exception as exc:
            self.log.warning(
                "persist_breaker_event_failed",
                extra={"error": str(exc)},
            )
