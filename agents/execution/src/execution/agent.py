"""ExecutionAgent — turns trade_approval into broker orders, reports fills.

Inherits :class:`BaseAgent` (which wires HeartbeatMixin (10s) + OTELMixin).
Pulls config from :class:`AgentConfig` + :class:`ExecutionSettings`.

Responsibilities (Master Plan §2.6):

1. Drain the durable inbox for ``trade_approval`` messages (dedup_key=trade_id).
2. Convert each approval into a combo BAG order (or single-leg) and submit via
   the :class:`BrokerProtocol` (mock by default, ib_async in production).
3. Track parent + children in :class:`OrderBook`, persist snapshots to
   ``execution_order_book``.
4. Pump broker events (FILL / PARTIAL / REJECT / CANCELLED / SUBMITTED) and:
     - On fill → publish ``fill_report`` + ``slippage_report`` + ``position_delta``.
     - On partial fill → cancel remainder after the configured grace window.
     - On reject → publish ``order_rejected`` + ``position_delta`` (rejected).
5. React to ``circuit_breaker_set`` (any blocking breaker → cancel all working
   orders, refuse new submissions).
6. React to ``execution_context_update`` (halt / stress overrides → flush
   working orders).
7. Publish a periodic order-book snapshot to Postgres for crash recovery.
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
from decimal import ROUND_HALF_EVEN, Decimal, InvalidOperation
from typing import Any

from opentelemetry import trace
from optionsr_agent.base import BaseAgent
from optionsr_agent.config import AgentConfig
from optionsr_agent.outbox import OutboxClient
from optionsr_agent.schema_loader import SchemaLoader

from execution.broker import (
    BrokerEvent,
    BrokerEventType,
    BrokerProtocol,
    MockBroker,
)
from execution.combo_orders import ComboValidationError, from_trade_approval
from execution.order_book import Order, OrderBook, OrderStatus
from execution.policies import ExecutionSettings
from execution.reconciliation_outbound import OutboundReconciler
from execution.slippage import SlippageTracker, build_measurement

logger = logging.getLogger(__name__)
UTC = datetime.UTC

# F-G-06: OTEL tracer for execution-side spans (handle_trade_approval,
# place_order, cancel_order, fill/slippage emission). The repo-wide
# OTEL provider is wired by ``BaseAgent`` via ``OTELMixin``; we just
# need a tracer handle scoped to this module.
_tracer = trace.get_tracer(__name__)

# Redis circuit-breaker hash key (see Quant-D F-D-05 fix)
_CIRCUIT_HASH_KEY = "circuit:status"
_CONTEXT_KEY = "context:current"

# Statuses that block trading entirely
_BLOCKING_BREAKER_STATUSES: frozenset[str] = frozenset({"open"})
_BLOCKING_BREAKER_ACTIONS: frozenset[str] = frozenset({"halt", "pause"})


class ExecutionAgent(BaseAgent):
    """Execution Agent — broker routing, fill tracking, slippage reporting."""

    # Backoff sequence for supervised tasks (Wave-2 F-01)
    _BACKOFF_SEQUENCE: tuple[float, ...] = (1.0, 2.0, 5.0, 10.0, 30.0)

    def __init__(
        self,
        config: AgentConfig,
        exec_settings: ExecutionSettings | None = None,
        broker: BrokerProtocol | None = None,
        pg_pool: Any = None,
    ) -> None:
        """Initialise the ExecutionAgent.

        Args:
            config: Resolved :class:`AgentConfig` (agent_name must be ``execution``).
            exec_settings: Optional pre-built :class:`ExecutionSettings`.
            broker: Optional pre-built broker (for testing). When None and
                ``exec_settings.broker_mode == 'mock'``, a fresh
                :class:`MockBroker` is constructed.
            pg_pool: Optional asyncpg pool (for tests).
        """
        super().__init__(config)
        self.exec_settings = exec_settings or ExecutionSettings()
        self._schema_loader = SchemaLoader()
        self._pg_pool = pg_pool
        self._outbox: OutboxClient | None = None
        # Broker
        if broker is not None:
            self._broker: BrokerProtocol = broker
        elif self.exec_settings.broker_mode == "mock":
            self._broker = MockBroker()
        elif self.exec_settings.broker_mode == "ib_async":
            from execution.ibkr_broker import IBKRBroker

            self._broker = IBKRBroker(
                host=self.exec_settings.ibkr_host,
                port=self.exec_settings.ibkr_port,
                client_id=self.exec_settings.ibkr_client_id,
                account=self.exec_settings.ibkr_account,
                connect_timeout_s=self.exec_settings.ibkr_connect_timeout_s,
                order_timeout_s=self.exec_settings.ibkr_order_timeout_s,
                is_paper=self.exec_settings.ibkr_is_paper,
                logger=self.log,
            )
        else:
            raise RuntimeError(f"broker_mode={self.exec_settings.broker_mode!r} is not supported")
        # State
        self.order_book = OrderBook()
        self.slippage_tracker = SlippageTracker(
            window_size=self.exec_settings.slippage_window_size,
        )
        self._reconciler: OutboundReconciler | None = None
        # Multi-breaker state mirrored from Redis (per-scope status)
        self._breakers: dict[str, dict[str, Any]] = {}
        self._is_halted = False
        # Latest execution context (None until first message)
        self._context: dict[str, Any] | None = None
        # Supervisor failure counts
        self._task_failure_counts: dict[str, int] = defaultdict(int)
        self._stop_event = asyncio.Event()
        # Tracks orders pending cancel-remainder grace timers
        self._partial_grace_tasks: dict[str, asyncio.Task[None]] = {}

    # ------------------------------------------------------------------
    # Lifecycle
    # ------------------------------------------------------------------

    async def _startup(self) -> None:
        """Wire outbox + reconciler.  Called from :meth:`run_forever`."""
        connect = getattr(self._broker, "connect", None)
        if callable(connect):
            await connect()
        if self._pg_pool is not None and self._outbox is None:
            self._outbox = OutboxClient(
                pool=self._pg_pool,
                agent_from=self.config.agent_name,
                schema_loader=self._schema_loader,
            )
        self._reconciler = OutboundReconciler(
            outbox=self._outbox,
            redis_client=self._redis_client,
            agent_targets_for_fill=self.exec_settings.agent_targets_for_fill,
            agent_targets_for_slippage=self.exec_settings.agent_targets_for_slippage,
            agent_targets_for_rejection=self.exec_settings.agent_targets_for_rejection,
            agent_targets_for_position_delta=(self.exec_settings.agent_targets_for_position_delta),
            pg_pool=self._pg_pool,
        )
        # F-G-01: hydrate breaker state and execution context from Redis on
        # startup so a process restart does not silently re-enable trading
        # while breakers/halt overrides are still active.
        await self._hydrate_breakers_from_redis()
        await self._hydrate_context_from_redis()
        self.log.info(
            "execution_startup_complete",
            extra={
                "hydrated_breakers": list(self._breakers.keys()),
                "is_halted": self._is_halted,
            },
        )

    async def _hydrate_breakers_from_redis(self) -> None:
        """Restore the multi-breaker dict from Redis ``circuit:status``.

        Each HSET field stores the original ``circuit_breaker_set`` payload as
        a JSON string. We replay them through the same in-memory dict the
        live consumer fills, then recompute :attr:`_is_halted`.
        """
        if self._redis_client is None:
            return
        try:
            raw = await self._redis_client.hgetall(_CIRCUIT_HASH_KEY)
        except Exception as exc:  # pragma: no cover — defensive
            self.log.warning(
                "breaker_hydrate_failed",
                extra={"error": str(exc)},
            )
            return
        for scope, payload_str in raw.items():
            try:
                payload = json.loads(payload_str)
            except (TypeError, ValueError):
                continue
            self._breakers[str(scope)] = {
                "status": str(payload.get("status", "closed")),
                "action": str(payload.get("action", "none")),
                "raw": payload,
            }
        self._is_halted = self._any_blocking_breaker_active()

    async def _hydrate_context_from_redis(self) -> None:
        """Restore the latest execution context snapshot from Redis on startup."""
        if self._redis_client is None:
            return
        try:
            raw = await self._redis_client.get(_CONTEXT_KEY)
        except Exception as exc:  # pragma: no cover — defensive
            self.log.warning(
                "context_hydrate_failed",
                extra={"error": str(exc)},
            )
            return
        if not raw:
            return
        try:
            payload = json.loads(raw)
        except (TypeError, ValueError):
            return
        self._context = payload
        regime_override = payload.get("regime_override")
        if regime_override in {"circuit_halt", "news_halt"} or bool(
            payload.get("is_stressed_intraday")
        ):
            self._is_halted = True

    async def _shutdown(self) -> None:
        """Cancel grace timers on shutdown."""
        for task in self._partial_grace_tasks.values():
            task.cancel()
        with contextlib.suppress(asyncio.CancelledError, RuntimeError):
            await asyncio.gather(*self._partial_grace_tasks.values(), return_exceptions=True)
        disconnect = getattr(self._broker, "disconnect", None)
        if callable(disconnect):
            with contextlib.suppress(Exception):
                await disconnect()

    # ------------------------------------------------------------------
    # Supervisor (Wave 2 F-01)
    # ------------------------------------------------------------------

    async def _supervised_task(
        self,
        name: str,
        coro_factory: Any,
        stop_event: asyncio.Event,
    ) -> None:
        """Run *coro_factory()* with exponential-backoff restart on failure."""
        attempt = 0
        while not stop_event.is_set():
            try:
                await coro_factory()
                return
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
                with contextlib.suppress(TimeoutError):
                    await asyncio.wait_for(stop_event.wait(), timeout=backoff)
                if stop_event.is_set():
                    return
                logger.info(
                    "supervisor_task_restarting",
                    extra={"task": name, "attempt": attempt},
                )

    # ------------------------------------------------------------------
    # Main loop
    # ------------------------------------------------------------------

    async def run_forever(self) -> None:
        """Spawn the supervised tasks and run forever."""
        await self._startup()

        task_specs: list[tuple[str, Any]] = [
            ("inbox_drain", self._drain_inbox_loop),
            ("broker_event_pump", self._broker_event_pump),
        ]

        tasks = [
            asyncio.create_task(
                self._supervised_task(name, factory, self._stop_event),
                name=f"execution:{name}",
            )
            for name, factory in task_specs
        ]
        try:
            await asyncio.gather(*tasks, return_exceptions=True)
        except (asyncio.CancelledError, KeyboardInterrupt):
            pass
        finally:
            self._stop_event.set()
            for task in tasks:
                task.cancel()
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(
                    asyncio.gather(*tasks, return_exceptions=True),
                    timeout=5.0,
                )
            await self._shutdown()

    # ------------------------------------------------------------------
    # Inbox drain
    # ------------------------------------------------------------------

    async def _drain_inbox_loop(self) -> None:
        """Continuously drain the durable inbox."""
        while not self._stop_event.is_set():
            try:
                await self._drain_once()
            except Exception as exc:
                logger.warning("drain_loop_error", extra={"error": str(exc)})
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(
                    self._stop_event.wait(),
                    timeout=self.exec_settings.drain_interval_s,
                )

    async def _drain_once(self) -> None:
        """Drain a single batch from the outbox."""
        if self._outbox is None:
            return
        await self._outbox.drain(
            agent_id=self.config.agent_name,
            batch_size=self.exec_settings.drain_batch_size,
            handler=self._handle_message,
        )

    async def _handle_message(self, record: dict[str, Any]) -> None:
        """Route an inbound outbox message to the correct handler."""
        msg_type: str = record.get("message_type", "")
        payload: Any = record.get("payload", {})
        if isinstance(payload, str):
            payload = json.loads(payload)

        handlers = {
            "trade_approval": self._on_trade_approval,
            "trade_rejection": self._on_trade_rejection,
            "circuit_breaker_set": self._on_circuit_breaker,
            "execution_context_update": self._on_execution_context,
            "position_delta": self._on_noop,
        }
        handler = handlers.get(msg_type, self._on_unknown)
        await handler(payload)

    # ------------------------------------------------------------------
    # Message handlers
    # ------------------------------------------------------------------

    async def _on_trade_approval(self, payload: dict[str, Any]) -> None:
        """Convert + submit an approved trade.

        Idempotent: if ``trade_id`` is already in the order book this is a
        no-op (the durable outbox dedup_key already prevents re-delivery; this
        is belt-and-braces for in-process re-runs).

        F-G-06: wrapped in an OTEL span so we get end-to-end traces from
        Risk approval through broker submission.
        """
        with _tracer.start_as_current_span("execution.handle_trade_approval") as span:
            span.set_attribute("trade_id", str(payload.get("trade_id", "")))
            span.set_attribute("trace_id", str(payload.get("trace_id", "")))
            await self._handle_trade_approval_inner(payload)

    async def _handle_trade_approval_inner(self, payload: dict[str, Any]) -> None:
        if self._is_halted:
            self.log.warning(
                "trade_approval_dropped_halted",
                extra={"trade_id": payload.get("trade_id")},
            )
            return
        try:
            req = from_trade_approval(payload, trace_id=str(payload.get("trace_id", "")))
        except (ComboValidationError, KeyError, ValueError) as exc:
            self.log.warning(
                "trade_approval_invalid",
                extra={"trade_id": payload.get("trade_id"), "error": str(exc)},
            )
            return

        trade_id = req.trade_id
        if trade_id in self.order_book:
            self.log.info("trade_approval_duplicate_ignored", extra={"trade_id": trade_id})
            return
        order = self.order_book.add_pending(
            trade_id=trade_id,
            request=req,
            signal_id=str(payload.get("signal_id", "")),
            sleeve_id=str(payload.get("sleeve_id", "")),
            trace_id=str(payload.get("trace_id", "")),
        )

        # Pre-submission: tolerance check (uses expected_mid if provided)
        if not self._passes_midpoint_tolerance(req.limit_price, req.expected_mid):
            self.log.warning(
                "midpoint_tolerance_breached_pre_submit",
                extra={
                    "trade_id": trade_id,
                    "limit_price": req.limit_price,
                    "expected_mid": req.expected_mid,
                },
            )
            await self._publish_pre_submit_rejection(
                order=order,
                error_code=110,  # IBKR price out of range
                error_msg="midpoint tolerance breached at submission",
            )
            return

        # Submit
        try:
            qualified = await self._broker.qualify_contracts(req.legs)
            assert len(qualified) == len(req.legs)
            # F-G-06: span around the actual broker RPC so we can attribute
            # latency/errors to the broker boundary distinctly from our own
            # bookkeeping.
            with _tracer.start_as_current_span("execution.place_order") as ps:
                ps.set_attribute("trade_id", trade_id)
                ps.set_attribute("underlying", req.underlying)
                ps.set_attribute("n_legs", len(req.legs))
                order_id = await self._broker.place_order(req)
                ps.set_attribute("broker_order_id", str(order_id))
            self.order_book.mark_submitted(trade_id, order_id)
            now = datetime.datetime.now(tz=UTC)
            assert self._reconciler is not None
            await self._reconciler.publish_position_delta(
                order=order,
                delta_type="submitted",
                new_status="submitted",
                event_ts=now,
            )
            await self._persist_order_book_row(order)
        except Exception as exc:
            logger.exception("place_order_failed", extra={"trade_id": trade_id})
            await self._publish_pre_submit_rejection(
                order=order,
                error_code=0,
                error_msg=f"place_order error: {exc}",
            )

    async def _on_trade_rejection(self, payload: dict[str, Any]) -> None:
        """Advisory only: Risk reported a rejection; no action required."""
        self.log.debug(
            "trade_rejection_received",
            extra={"signal_id": payload.get("signal_id")},
        )

    async def _on_circuit_breaker(self, payload: dict[str, Any]) -> None:
        """Track multi-breaker state (Redis HSET pattern, F-D-05).

        F-G-11: key by ``(scope, triggered_by, reason)`` so two distinct
        breakers sharing a scope (e.g. ``daily_loss`` and ``weekly_loss``
        both at ``scope="global"``) do not overwrite each other.
        """
        scope = str(payload.get("scope", ""))
        status = str(payload.get("status", "closed"))
        action = str(payload.get("action", "none"))
        triggered_by = str(payload.get("triggered_by", ""))
        reason = str(payload.get("reason", ""))
        breaker_key = f"{scope}|{triggered_by}|{reason}" if (triggered_by or reason) else scope
        self._breakers[breaker_key] = {
            "status": status,
            "action": action,
            "raw": payload,
        }

        was_halted = self._is_halted
        self._is_halted = self._any_blocking_breaker_active()

        if self._is_halted and not was_halted:
            self.log.warning(
                "circuit_breaker_engaged",
                extra={"scope": scope, "status": status, "action": action},
            )
            await self._cancel_all_working("circuit_breaker_set")
        elif was_halted and not self._is_halted:
            self.log.info("circuit_breaker_cleared")

    async def _on_execution_context(self, payload: dict[str, Any]) -> None:
        """Track execution context; flush working orders on halt overrides."""
        self._context = payload
        is_stressed = bool(payload.get("is_stressed_intraday"))
        regime_override = payload.get("regime_override")
        if regime_override in {"circuit_halt", "news_halt"} or is_stressed:
            self.log.warning(
                "execution_context_halt",
                extra={
                    "regime_override": regime_override,
                    "is_stressed": is_stressed,
                },
            )
            self._is_halted = True
            await self._cancel_all_working("execution_context_update")
        elif regime_override == "none" and not self._any_blocking_breaker_active():
            self._is_halted = False

    async def _on_noop(self, payload: dict[str, Any]) -> None:
        """No-op handler for messages we passively receive."""

    async def _on_unknown(self, payload: dict[str, Any]) -> None:
        self.log.warning(
            "unknown_message_type",
            extra={"payload_keys": list(payload.keys())},
        )

    # ------------------------------------------------------------------
    # Broker event pump
    # ------------------------------------------------------------------

    async def _broker_event_pump(self) -> None:
        """Pump async broker events into the order book + outbound publishes."""
        while not self._stop_event.is_set():
            event = await self._broker.poll_event(timeout_s=0.0)
            if event is None:
                with contextlib.suppress(TimeoutError):
                    await asyncio.wait_for(self._stop_event.wait(), timeout=0.1)
                continue
            try:
                await self._dispatch_broker_event(event)
            except Exception as exc:
                logger.exception(
                    "broker_event_handler_failed",
                    extra={"event": event.event_type.value, "error": str(exc)},
                )

    async def _dispatch_broker_event(self, event: BrokerEvent) -> None:
        """Apply *event* to the order book and emit outbound messages."""
        order = self.order_book.get_by_order_id(event.order_id)
        if order is None and event.event_type is BrokerEventType.SUBMITTED:
            return  # SUBMITTED before mark_submitted is in flight; ignore.

        if event.event_type is BrokerEventType.SUBMITTED:
            return  # already published position_delta in submit path

        if event.event_type is BrokerEventType.FILL:
            await self._handle_fill_event(event, partial=False)
        elif event.event_type is BrokerEventType.PARTIAL_FILL:
            await self._handle_fill_event(event, partial=True)
        elif event.event_type is BrokerEventType.REJECT:
            await self._handle_reject_event(event)
        elif event.event_type is BrokerEventType.CANCELLED:
            await self._handle_cancel_event(event)
        elif event.event_type is BrokerEventType.TIMEOUT:
            await self._handle_timeout_event(event)

    async def _handle_fill_event(self, event: BrokerEvent, *, partial: bool) -> None:
        """Apply a fill / partial-fill, publish reports + slippage.

        F-G-06: wrapped in an OTEL span so emission of fill_report,
        slippage_report and position_delta is observable as a single unit
        of work tied back to the broker fill event.
        """
        with _tracer.start_as_current_span("execution.handle_fill") as span:
            span.set_attribute("order_id", str(event.order_id))
            span.set_attribute("partial", partial)
            await self._handle_fill_event_inner(event, partial=partial)

    async def _handle_fill_event_inner(self, event: BrokerEvent, *, partial: bool) -> None:
        assert event.fill_price is not None and event.fill_quantity is not None
        order = self.order_book.get_by_order_id(event.order_id)
        if order is None:
            self.log.warning(
                "fill_for_unknown_order",
                extra={"order_id": event.order_id},
            )
            return
        # F-G-01: re-check fresh breaker / context state from Redis before
        # accepting a fill into the durable book. This prevents a stale
        # in-memory state (e.g. just after a process restart, or while a
        # circuit_breaker_set is in flight on the bus) from letting fills
        # publish through.
        if not await self._check_fill_acceptance_context(event=event, order=order):
            return
        order = self.order_book.record_fill(
            order_id=event.order_id,
            fill_price=event.fill_price,
            fill_quantity=event.fill_quantity,
            occurred_at=event.occurred_at,
            perm_id=event.perm_id,
        )

        assert self._reconciler is not None
        # 1) fill_report
        await self._reconciler.publish_fill(order=order, event=event)
        # 2) slippage_report — uses expected_mid if available, else limit_price
        expected_mid = order.request.expected_mid or order.request.limit_price
        side = "buy" if order.request.action.value == "BUY" else "sell"
        m = build_measurement(
            trade_id=order.trade_id,
            sleeve_id=order.sleeve_id,
            underlying=order.request.underlying,
            fill_price=event.fill_price,
            expected_mid=expected_mid,
            side=side,  # type: ignore[arg-type]
            quantity=event.fill_quantity,
            fill_exchange_ts=event.occurred_at,
            bid_ask_spread_at_fill=event.bid_ask_spread,
        )
        self.slippage_tracker.record(m)
        await self._reconciler.publish_slippage_for_order(order=order, m=m)
        # 3) position_delta
        await self._reconciler.publish_position_delta(
            order=order,
            delta_type="partial_fill" if partial else "filled",
            new_status="partial_fill" if partial else "filled",
            event_ts=event.occurred_at,
            fill_price=event.fill_price,
            fill_quantity=event.fill_quantity,
        )
        await self._persist_order_book_row(order)

        # On partial fill: schedule grace-period cancel of remainder
        if partial and order.status is OrderStatus.PARTIAL:
            self._schedule_partial_cancel(order)

    async def _handle_reject_event(self, event: BrokerEvent) -> None:
        """Apply a reject and publish ``order_rejected``."""
        order = self.order_book.get_by_order_id(event.order_id)
        if order is None:
            self.log.warning(
                "reject_for_unknown_order",
                extra={"order_id": event.order_id},
            )
            return
        order = self.order_book.mark_rejected(
            trade_id=order.trade_id,
            error_code=event.error_code or 0,
            error_msg=event.error_msg or "rejected",
            occurred_at=event.occurred_at,
        )
        assert self._reconciler is not None
        await self._reconciler.publish_rejection(
            order=order,
            error_code=event.error_code or 0,
            error_msg=event.error_msg or "rejected",
            rejected_at=event.occurred_at,
        )
        await self._reconciler.publish_position_delta(
            order=order,
            delta_type="rejected",
            new_status="rejected",
            event_ts=event.occurred_at,
        )
        await self._persist_order_book_row(order)

    async def _handle_cancel_event(self, event: BrokerEvent) -> None:
        """Apply a cancel and publish a ``position_delta`` of type=cancelled."""
        order = self.order_book.get_by_order_id(event.order_id)
        if order is None:
            return
        order = self.order_book.mark_cancelled(
            order_id=event.order_id,
            occurred_at=event.occurred_at,
        )
        assert self._reconciler is not None
        await self._reconciler.publish_position_delta(
            order=order,
            delta_type="cancelled",
            new_status="cancelled",
            event_ts=event.occurred_at,
        )
        await self._persist_order_book_row(order)

    async def _handle_timeout_event(self, event: BrokerEvent) -> None:
        """Treat broker submission timeouts as a soft reject."""
        order = self.order_book.get_by_order_id(event.order_id)
        if order is None:
            return
        order = self.order_book.mark_rejected(
            trade_id=order.trade_id,
            error_code=1100,  # connection_lost-ish bucket
            error_msg="broker submission timeout",
            occurred_at=event.occurred_at,
        )
        assert self._reconciler is not None
        await self._reconciler.publish_rejection(
            order=order,
            error_code=1100,
            error_msg="broker submission timeout",
            rejected_at=event.occurred_at,
        )
        await self._reconciler.publish_position_delta(
            order=order,
            delta_type="rejected",
            new_status="rejected",
            event_ts=event.occurred_at,
        )

    # ------------------------------------------------------------------
    # Cancel paths
    # ------------------------------------------------------------------

    def _schedule_partial_cancel(self, order: Order) -> None:
        """Schedule a cancel of the remainder after the grace window."""
        trade_id = order.trade_id
        if trade_id in self._partial_grace_tasks:
            return  # already scheduled
        delay = self.exec_settings.partial_fill_cancel_after_s

        async def _grace() -> None:
            try:
                await asyncio.sleep(delay)
                if order.status is OrderStatus.PARTIAL and order.order_id is not None:
                    self.log.info(
                        "partial_fill_grace_expired_cancelling",
                        extra={"trade_id": trade_id, "order_id": order.order_id},
                    )
                    # F-G-06: span around cancel_order so we can attribute
                    # broker cancellation latency in traces.
                    with _tracer.start_as_current_span("execution.cancel_order") as cs:
                        cs.set_attribute("trade_id", trade_id)
                        cs.set_attribute("broker_order_id", str(order.order_id))
                        cs.set_attribute("reason", "partial_fill_grace_expired")
                        await self._broker.cancel_order(order.order_id)
            finally:
                self._partial_grace_tasks.pop(trade_id, None)

        self._partial_grace_tasks[trade_id] = asyncio.create_task(
            _grace(), name=f"partial-grace:{trade_id}"
        )

    async def _cancel_all_working(self, reason: str) -> None:
        """Cancel every working order. Used on circuit-breaker / context halt."""
        n = await self._broker.cancel_all()
        # Ensure book transitions for any orders that did not get a CANCELLED
        # event back from the broker (edge case in the mock when a trade never
        # made it past place_order).
        for order in self.order_book.working_orders():
            order.status = OrderStatus.CANCELLED
            order.last_event_at = datetime.datetime.now(tz=UTC)
        self.log.warning("cancel_all_working", extra={"reason": reason, "count": n})

    async def _publish_pre_submit_rejection(
        self,
        *,
        order: Order,
        error_code: int,
        error_msg: str,
    ) -> None:
        """Publish a rejection for an order that never made it to the broker."""
        now = datetime.datetime.now(tz=UTC)
        self.order_book.mark_rejected(
            trade_id=order.trade_id,
            error_code=error_code,
            error_msg=error_msg,
            occurred_at=now,
        )
        if self._reconciler is None:
            return
        await self._reconciler.publish_rejection(
            order=order,
            error_code=error_code,
            error_msg=error_msg,
            rejected_at=now,
        )
        await self._reconciler.publish_position_delta(
            order=order,
            delta_type="rejected",
            new_status="rejected",
            event_ts=now,
        )

    # ------------------------------------------------------------------
    # Helpers
    # ------------------------------------------------------------------

    async def _check_fill_acceptance_context(
        self,
        *,
        event: BrokerEvent,
        order: Order,
    ) -> bool:
        """Block fill acceptance when Redis breakers / context indicate halt.

        Reads ``circuit:status`` (HASH) and ``context:current`` directly from
        Redis on every fill so a recently-tripped breaker never sees a fill
        sneak through the in-memory mirror. On block we publish an
        ``order_rejected`` with rejection_category=``breaker_tripped`` and a
        ``position_delta`` of type=``rejected`` so downstream agents (Risk,
        Monitor) reconcile their state.
        """
        if self._redis_client is None:
            return True
        try:
            raw_breakers = await self._redis_client.hgetall(_CIRCUIT_HASH_KEY)
        except Exception as exc:  # pragma: no cover — defensive
            self.log.warning(
                "fill_breaker_check_redis_failed",
                extra={"error": str(exc)},
            )
            return True
        blocking_scope: str | None = None
        for scope, raw in raw_breakers.items():
            try:
                payload = json.loads(raw)
            except (TypeError, ValueError):
                continue
            status = str(payload.get("status", "closed"))
            action = str(payload.get("action", "none"))
            if status in _BLOCKING_BREAKER_STATUSES or action in _BLOCKING_BREAKER_ACTIONS:
                blocking_scope = str(scope)
                # Mirror to the in-memory dict so subsequent in-process
                # checks stay consistent.
                self._breakers[str(scope)] = {
                    "status": status,
                    "action": action,
                    "raw": payload,
                }
                break
        if blocking_scope is not None:
            self._is_halted = True
            self.log.warning(
                "fill_rejected_breaker_tripped",
                extra={
                    "trade_id": order.trade_id,
                    "order_id": event.order_id,
                    "scope": blocking_scope,
                },
            )
            assert self._reconciler is not None
            await self._reconciler.publish_rejection(
                order=order,
                error_code=0,
                error_msg=f"breaker_tripped scope={blocking_scope}",
                rejected_at=event.occurred_at,
                rejection_category_override="breaker_tripped",
            )
            await self._reconciler.publish_position_delta(
                order=order,
                delta_type="rejected",
                new_status="rejected",
                event_ts=event.occurred_at,
            )
            order.status = OrderStatus.REJECTED
            return False
        # Context: explicit halt overrides also block fill acceptance
        try:
            ctx_raw = await self._redis_client.get(_CONTEXT_KEY)
        except Exception as exc:  # pragma: no cover — defensive
            self.log.warning(
                "fill_context_check_redis_failed",
                extra={"error": str(exc)},
            )
            return True
        if not ctx_raw:
            return True
        try:
            ctx_payload = json.loads(ctx_raw)
        except (TypeError, ValueError):
            return True
        regime_override = ctx_payload.get("regime_override")
        if regime_override in {"circuit_halt", "news_halt"}:
            self._is_halted = True
            self.log.warning(
                "fill_rejected_context_halt",
                extra={
                    "trade_id": order.trade_id,
                    "order_id": event.order_id,
                    "regime_override": regime_override,
                },
            )
            assert self._reconciler is not None
            await self._reconciler.publish_rejection(
                order=order,
                error_code=0,
                error_msg=f"breaker_tripped regime_override={regime_override}",
                rejected_at=event.occurred_at,
                rejection_category_override="breaker_tripped",
            )
            await self._reconciler.publish_position_delta(
                order=order,
                delta_type="rejected",
                new_status="rejected",
                event_ts=event.occurred_at,
            )
            order.status = OrderStatus.REJECTED
            return False
        return True

    def _passes_midpoint_tolerance(self, limit_price: str, expected_mid: str | None) -> bool:
        """Return True if |limit-mid|/|mid| ≤ tolerance, or no mid available.

        F-G-07: switched from float to :class:`Decimal` for price math so we
        don't accumulate IEEE-754 rounding error on tight (e.g. 0.5%) tolerance
        windows. Inputs are decimal strings (schema-enforced 2-4dp); we
        quantize to 4dp before comparing.
        """
        if expected_mid is None:
            return True
        four_dp = Decimal("0.0001")
        try:
            limit_d = Decimal(limit_price).quantize(four_dp, rounding=ROUND_HALF_EVEN)
            mid_d = Decimal(expected_mid).quantize(four_dp, rounding=ROUND_HALF_EVEN)
        except (InvalidOperation, ValueError):
            return False
        if mid_d == 0:
            return False
        tolerance = Decimal(str(self.exec_settings.midpoint_price_tolerance_pct))
        diff_pct = abs(limit_d - mid_d) / abs(mid_d)
        return diff_pct <= tolerance

    def _any_blocking_breaker_active(self) -> bool:
        """Return True if any tracked breaker is in an open/halt/pause state."""
        for entry in self._breakers.values():
            if entry.get("status") in _BLOCKING_BREAKER_STATUSES:
                return True
            if entry.get("action") in _BLOCKING_BREAKER_ACTIONS:
                return True
        return False

    async def _persist_order_book_row(self, order: Order) -> None:
        """Upsert a single order row into ``execution_order_book``."""
        if self._pg_pool is None:
            return
        try:
            async with self._pg_pool.acquire() as conn:
                await conn.execute(
                    """
                    INSERT INTO execution_order_book
                        (trade_id, order_id, signal_id, sleeve_id, underlying,
                         action, quantity, limit_price, status, cumulative_filled,
                         submitted_at, last_event_at, rejection_code, rejection_msg,
                         trace_id, schema_version, payload_json, created_at, updated_at)
                    VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11, $12,
                            $13, $14, $15, $16, $17, NOW(), NOW())
                    ON CONFLICT (trade_id) DO UPDATE
                       SET order_id = EXCLUDED.order_id,
                           status = EXCLUDED.status,
                           cumulative_filled = EXCLUDED.cumulative_filled,
                           last_event_at = EXCLUDED.last_event_at,
                           rejection_code = EXCLUDED.rejection_code,
                           rejection_msg = EXCLUDED.rejection_msg,
                           payload_json = EXCLUDED.payload_json,
                           updated_at = NOW()
                    """,
                    order.trade_id,
                    order.order_id,
                    order.signal_id,
                    order.sleeve_id,
                    order.request.underlying,
                    order.request.action.value,
                    order.quantity,
                    order.request.limit_price,
                    order.status.value,
                    order.cumulative_filled,
                    order.submitted_at,
                    order.last_event_at,
                    order.rejection_code,
                    order.rejection_msg,
                    order.trace_id or str(uuid.uuid4()),
                    1,
                    json.dumps(self._order_to_dict(order)),
                )
        except Exception as exc:  # pragma: no cover — defensive
            self.log.warning("persist_order_book_failed", extra={"error": str(exc)})

    @staticmethod
    def _order_to_dict(order: Order) -> dict[str, Any]:
        """Return a JSON-serialisable dict representation of an order."""
        return {
            "trade_id": order.trade_id,
            "order_id": order.order_id,
            "underlying": order.request.underlying,
            "action": order.request.action.value,
            "quantity": order.quantity,
            "limit_price": order.request.limit_price,
            "status": order.status.value,
            "cumulative_filled": order.cumulative_filled,
            "n_legs": len(order.legs),
            "n_children": len(order.children),
            "average_fill_price": order.average_fill_price(),
        }


__all__ = ["ExecutionAgent"]
