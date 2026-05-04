"""RiskAgent — the Risk Desk.

Inherits :class:`optionsr_agent.base.BaseAgent` (which mixes in
:class:`HeartbeatMixin` and :class:`OTELMixin`).

Responsibilities (Master Plan §2.5):

1. Consume ``candidate_signal_batch`` from Signal Research and process
   each candidate through:

   - sleeve / signal status (paused / retired)
   - active circuit breakers
   - execution context (stale or stressed)
   - regime alignment
   - the six pre-trade EV gates
   - Quarter-Kelly tier sizing (per Lock 12)
   - book-level caps

2. On pass: publish ``trade_approval`` durably to Execution.
3. On fail: publish ``trade_rejection`` durably to Execution AND
   ``no_trade_logged`` durably to Monitor, AND insert into
   ``risk_no_trade_ledger``.

4. Consume ``fill_report`` to update :class:`PortfolioState` and emit
   ``position_delta`` durably to Monitor + Orchestrator.

5. Consume ``circuit_breaker_set`` (HSET ``circuit:status``) to gate.

6. Consume ``allocation_update`` to refresh per-sleeve allocations.

7. Consume ``execution_context_update`` for intraday stress.

8. Consume ``regime_update`` for the daily regime snapshot.

9. Consume ``signal_library_update`` (v2) to track paused / retired
   signals.

All durable inter-agent messaging uses :class:`OutboxClient` with explicit
``dedup_key``s — at-most-once-side-effect via dedup, at-least-once-state
via ``ON CONFLICT DO NOTHING``.

Trace IDs propagate from the inbound batch's ``trace_id`` to every
outbound message generated for its candidates.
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
from collections.abc import Awaitable, Callable
from typing import Any

import asyncpg  # type: ignore[import-untyped,unused-ignore]
from opentelemetry import trace
from optionsr_agent.base import BaseAgent
from optionsr_agent.config import AgentConfig
from optionsr_agent.outbox import OutboxClient
from optionsr_agent.schema_loader import SchemaLoader

from risk import no_trade_ledger
from risk.kelly_sizing import (
    RegimeSnapshot,
    SleeveAllocation,
    compute_size,
    kelly_fraction_str,
    sizing_scalar_str,
)
from risk.policies import RejectionReason, RiskSettings
from risk.portfolio_state import PortfolioState
from risk.pre_trade_checks import (
    CheckResult,
    check_circuit_breakers,
    check_execution_context,
    check_regime_band,
    check_sleeve_status,
    run_book_caps,
    run_six_gates,
)

logger = logging.getLogger(__name__)
_tracer = trace.get_tracer(__name__)
UTC = datetime.UTC

# Redis pub/sub channels (publish path) -------------------------------------
_CH_TRADE_APPROVAL = "events.trade_approval"
_CH_TRADE_REJECTION = "events.trade_rejection"
_CH_NO_TRADE_LOGGED = "events.no_trade_logged"
_CH_POSITION_DELTA = "events.position_delta"
_CH_ORDER_REJECTED = "events.order_rejected"

# Redis pub/sub channels (consume path) -------------------------------------
_CH_CANDIDATE_BATCH = "events.candidate_signal_batch"
_CH_ALLOCATION = "events.allocation"
_CH_CIRCUIT_BREAKER = "events.circuit"
_CH_EXEC_CONTEXT = "events.execution_context"
_CH_REGIME = "events.regime"
_CH_FILL_REPORT = "events.fill_report"
_CH_SIGNAL_LIBRARY = "events.signal_library"


class RiskAgent(BaseAgent):
    """OptionsR Risk Agent.

    Args:
        config: Standard agent config (``agent_name`` should be ``"risk"``).
        risk_settings: Optional explicit settings (defaults to env-loaded).
        pg_pool: Optional pre-built asyncpg pool (for testing).
    """

    _BACKOFF_SEQUENCE: tuple[float, ...] = (1.0, 2.0, 5.0, 10.0, 30.0)

    def __init__(
        self,
        config: AgentConfig,
        risk_settings: RiskSettings | None = None,
        pg_pool: asyncpg.Pool | None = None,
    ) -> None:
        super().__init__(config)
        self.risk_settings = risk_settings or RiskSettings()
        self._pg_pool_override: asyncpg.Pool | None = pg_pool
        self._pg_pool: asyncpg.Pool | None = None
        self._outbox: OutboxClient | None = None
        self._schema_loader = SchemaLoader()

        # In-memory state -------------------------------------------------
        self._portfolio = PortfolioState(aum=self.risk_settings.starting_aum)
        self._sleeve_allocations: dict[str, SleeveAllocation] = {}
        self._sleeve_status: dict[str, str] = {}
        self._regime: dict[str, Any] | None = None
        self._exec_context: dict[str, Any] | None = None
        self._active_breakers: dict[str, str] = {}
        self._paused_signals: set[str] = set()
        self._retired_signals: set[str] = set()
        self._global_per_name_cap_pct: float | None = None
        self._global_per_day_risk_cap_pct: float | None = None

        # Supervisor task counters (Wave-2 pattern)
        self._task_failure_counts: dict[str, int] = defaultdict(int)

        # Stop signal for subscriptions
        self._sub_stop = asyncio.Event()

    # ------------------------------------------------------------------
    # Lifecycle
    # ------------------------------------------------------------------

    async def _startup(self) -> None:
        """Open Postgres pool + outbox client."""
        if self._pg_pool_override is not None:
            self._pg_pool = self._pg_pool_override
        else:  # pragma: no cover - real asyncpg pool only opened in deployed agents
            self._pg_pool = await asyncpg.create_pool(  # type: ignore[no-untyped-call,unused-ignore]
                self.config.postgres_url,
                min_size=self.config.pg_pool_min_size,
                max_size=self.config.pg_pool_max_size,
            )
        self._outbox = OutboxClient(
            pool=self._pg_pool,
            agent_from=self.config.agent_name,
            schema_loader=self._schema_loader,
        )
        # Hydrate breaker state from Redis HSET (Wave-2 F-D-05)
        try:
            breakers = await self._redis_client.hgetall(self.risk_settings.circuit_redis_key)
            self._active_breakers = dict(breakers)
        except Exception as exc:
            logger.warning("breaker_hydrate_failed", extra={"error": str(exc)})
        self.log.info("risk_agent_startup_complete")

    async def _shutdown(self) -> None:
        """Stop subscriptions and close pool."""
        self._sub_stop.set()
        if self._pg_pool is not None and self._pg_pool_override is None:
            await self._pg_pool.close()  # type: ignore[no-untyped-call,unused-ignore]

    # ------------------------------------------------------------------
    # Supervisor pattern (Wave-2 F-01)
    # ------------------------------------------------------------------

    async def _supervised_task(
        self,
        name: str,
        coro_factory: Callable[[], Awaitable[None]],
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
        """Spawn supervised subscription tasks and run until cancelled."""
        await self._startup()

        task_specs: list[tuple[str, Callable[[], Awaitable[None]]]] = [
            ("sub_candidates", self._subscribe_candidate_batches),
            ("sub_allocation", self._subscribe_allocation),
            ("sub_circuit", self._subscribe_circuit_breaker),
            ("sub_context", self._subscribe_execution_context),
            ("sub_regime", self._subscribe_regime),
            ("sub_fill", self._subscribe_fill_reports),
            ("sub_signal_library", self._subscribe_signal_library),
        ]

        tasks = [
            asyncio.create_task(
                self._supervised_task(name, factory, self._sub_stop),
                name=f"risk:{name}",
            )
            for name, factory in task_specs
        ]

        try:
            await asyncio.gather(*tasks, return_exceptions=True)
        except (asyncio.CancelledError, KeyboardInterrupt):
            pass
        finally:
            self._sub_stop.set()
            for t in tasks:
                t.cancel()
            try:
                await asyncio.wait_for(
                    asyncio.gather(*tasks, return_exceptions=True),
                    timeout=5.0,
                )
            except TimeoutError:  # pragma: no cover - shutdown timeout race
                logger.warning("risk_agent_shutdown_timeout")
            await self._shutdown()

    # ------------------------------------------------------------------
    # Pub/sub subscription wiring
    # ------------------------------------------------------------------

    async def _subscribe_candidate_batches(self) -> None:
        await self._redis_client.subscribe(
            _CH_CANDIDATE_BATCH,
            self._on_candidate_batch,
            stop_event=self._sub_stop,
        )

    async def _subscribe_allocation(self) -> None:
        await self._redis_client.subscribe(
            _CH_ALLOCATION,
            self._on_allocation_update,
            stop_event=self._sub_stop,
        )

    async def _subscribe_circuit_breaker(self) -> None:
        await self._redis_client.subscribe(
            _CH_CIRCUIT_BREAKER,
            self._on_circuit_breaker,
            stop_event=self._sub_stop,
        )

    async def _subscribe_execution_context(self) -> None:
        await self._redis_client.subscribe(
            _CH_EXEC_CONTEXT,
            self._on_execution_context,
            stop_event=self._sub_stop,
        )

    async def _subscribe_regime(self) -> None:
        await self._redis_client.subscribe(
            _CH_REGIME,
            self._on_regime,
            stop_event=self._sub_stop,
        )

    async def _subscribe_fill_reports(self) -> None:
        await self._redis_client.subscribe(
            _CH_FILL_REPORT,
            self._on_fill_report,
            stop_event=self._sub_stop,
        )

    async def _subscribe_signal_library(self) -> None:
        await self._redis_client.subscribe(
            _CH_SIGNAL_LIBRARY,
            self._on_signal_library,
            stop_event=self._sub_stop,
        )

    # ------------------------------------------------------------------
    # Allocation / regime / context handlers
    # ------------------------------------------------------------------

    async def _on_allocation_update(self, _channel: str, message: str) -> None:
        try:
            payload = json.loads(message)
        except json.JSONDecodeError as exc:
            logger.warning("allocation_decode_failed", extra={"error": str(exc)})
            return
        await self.apply_allocation_update(payload)

    async def apply_allocation_update(self, payload: dict[str, Any]) -> None:
        """Refresh sleeve allocations and AUM from an ``allocation_update``.

        Public so :class:`RiskAgent` tests and the e2e suite can call it
        directly without bouncing through Redis.
        """
        try:
            total_capital = float(payload.get("total_capital", self._portfolio.aum()))
        except (TypeError, ValueError):
            total_capital = self._portfolio.aum()
        self._portfolio.set_aum(total_capital)
        for entry in payload.get("allocations", []):
            sid = str(entry.get("sleeve_id", ""))
            if not sid:
                continue
            try:
                kf = float(entry.get("kelly_fraction", 0.25))
                cap_pct = float(entry.get("max_capital_pct", 0.25))
            except (TypeError, ValueError):
                continue
            self._sleeve_allocations[sid] = SleeveAllocation(
                sleeve_id=sid,
                kelly_tier=str(entry.get("kelly_tier", "validated")),
                kelly_fraction=kf,
                max_capital_pct=cap_pct,
                status=str(entry.get("status", "active")),
            )
            self._sleeve_status[sid] = str(entry.get("status", "active"))
        # Global caps (optional)
        try:
            if (gv := payload.get("global_per_name_cap_pct")) is not None:
                self._global_per_name_cap_pct = float(gv)
            if (gv := payload.get("global_per_day_risk_cap_pct")) is not None:
                self._global_per_day_risk_cap_pct = float(gv)
        except (TypeError, ValueError):
            pass
        logger.info(
            "allocation_applied",
            extra={"sleeves": list(self._sleeve_allocations.keys()), "aum": total_capital},
        )

    async def _on_circuit_breaker(self, _channel: str, message: str) -> None:
        try:
            payload = json.loads(message)
        except json.JSONDecodeError:
            return
        scope = str(payload.get("scope", ""))
        status = str(payload.get("status", "closed"))
        if not scope:
            return
        if status == "open":
            self._active_breakers[scope] = json.dumps(payload)
        else:
            self._active_breakers.pop(scope, None)

    async def _on_execution_context(self, _channel: str, message: str) -> None:
        try:
            payload = json.loads(message)
        except json.JSONDecodeError:
            return
        self._exec_context = payload

    async def _on_regime(self, _channel: str, message: str) -> None:
        try:
            payload = json.loads(message)
        except json.JSONDecodeError:
            return
        self._regime = payload

    async def _on_signal_library(self, _channel: str, message: str) -> None:
        try:
            payload = json.loads(message)
        except json.JSONDecodeError:
            return
        signal_id = str(payload.get("signal_id", ""))
        if not signal_id:
            return
        new_status = str(payload.get("new_status", ""))
        if new_status in ("paused",):
            self._paused_signals.add(signal_id)
            self._retired_signals.discard(signal_id)
        elif new_status in ("cemetery", "deprecated", "hypothesis_retracted"):
            self._retired_signals.add(signal_id)
            self._paused_signals.discard(signal_id)
        elif new_status in ("validated", "live", "candidate", "research"):
            self._paused_signals.discard(signal_id)
            self._retired_signals.discard(signal_id)

    # ------------------------------------------------------------------
    # Candidate batch handling
    # ------------------------------------------------------------------

    async def _on_candidate_batch(self, _channel: str, message: str) -> None:
        try:
            payload = json.loads(message)
        except json.JSONDecodeError as exc:
            logger.warning("candidate_batch_decode_failed", extra={"error": str(exc)})
            return
        await self.process_candidate_batch(payload)

    async def process_candidate_batch(self, batch: dict[str, Any]) -> dict[str, int]:
        """Process every candidate in *batch*.

        Returns:
            Stats dict with ``approved`` and ``rejected`` counts. Useful for
            tests and future per-batch summary metrics.
        """
        stats: dict[str, int] = {"approved": 0, "rejected": 0}
        try:
            trace_id = uuid.UUID(str(batch.get("trace_id", uuid.uuid4())))
        except (ValueError, TypeError):
            trace_id = uuid.uuid4()
        regime_snapshot = batch.get("regime_snapshot")

        for candidate in batch.get("candidates", []):
            try:
                approved = await self._handle_candidate(
                    candidate=candidate,
                    trace_id=trace_id,
                    regime_snapshot=regime_snapshot,
                )
                if approved:
                    stats["approved"] += 1
                else:
                    stats["rejected"] += 1
            except Exception as exc:
                logger.exception(
                    "candidate_processing_failed",
                    extra={"signal_id": candidate.get("signal_id"), "error": str(exc)},
                )
                # Best effort: still record an internal rejection
                with contextlib.suppress(Exception):
                    await self._reject(
                        candidate=candidate,
                        reason=RejectionReason.INVALID_CANDIDATE,
                        detail=f"processing error: {exc}",
                        trace_id=trace_id,
                        regime_snapshot=regime_snapshot,
                    )
                stats["rejected"] += 1
        logger.info("candidate_batch_processed", extra=stats)
        return stats

    async def _handle_candidate(
        self,
        *,
        candidate: dict[str, Any],
        trace_id: uuid.UUID,
        regime_snapshot: dict[str, Any] | None,
    ) -> bool:
        """Run the full check + size + emit pipeline for one candidate.

        Returns:
            True on approval, False on rejection.
        """
        with _tracer.start_as_current_span("risk.handle_candidate"):
            sleeve_id = str(candidate.get("sleeve_id", ""))
            signal_id = str(candidate.get("signal_id", ""))
            underlying = str(candidate.get("underlying", ""))

            # 1. Operational gates ---------------------------------------------
            cb = check_circuit_breakers(self._active_breakers)
            if not cb.ok:
                await self._reject(
                    candidate=candidate,
                    reason=cb.reason or RejectionReason.CIRCUIT_BREAKER_TRIPPED,
                    detail=cb.detail,
                    trace_id=trace_id,
                    regime_snapshot=regime_snapshot,
                    gate_value=cb.gate_value,
                    gate_threshold=cb.gate_threshold,
                )
                return False

            ctx_ok = check_execution_context(self._exec_context, self.risk_settings)
            if not ctx_ok.ok:
                await self._reject(
                    candidate=candidate,
                    reason=ctx_ok.reason or RejectionReason.CONTEXT_STRESSED,
                    detail=ctx_ok.detail,
                    trace_id=trace_id,
                    regime_snapshot=regime_snapshot,
                    gate_value=ctx_ok.gate_value,
                    gate_threshold=ctx_ok.gate_threshold,
                )
                return False

            sleeve_ok = check_sleeve_status(
                sleeve_id=sleeve_id,
                sleeve_statuses=self._sleeve_status,
                signal_id=signal_id,
                paused_signals=self._paused_signals,
                retired_signals=self._retired_signals,
            )
            if not sleeve_ok.ok:
                await self._reject(
                    candidate=candidate,
                    reason=sleeve_ok.reason or RejectionReason.SLEEVE_PAUSED,
                    detail=sleeve_ok.detail,
                    trace_id=trace_id,
                    regime_snapshot=regime_snapshot,
                    gate_value=sleeve_ok.gate_value,
                    gate_threshold=sleeve_ok.gate_threshold,
                )
                return False

            regime_ok = check_regime_band(regime_snapshot, self._regime)
            if not regime_ok.ok:
                await self._reject(
                    candidate=candidate,
                    reason=regime_ok.reason or RejectionReason.OUTSIDE_REGIME_BAND,
                    detail=regime_ok.detail,
                    trace_id=trace_id,
                    regime_snapshot=regime_snapshot,
                    gate_value=regime_ok.gate_value,
                    gate_threshold=regime_ok.gate_threshold,
                )
                return False

            # 2. Six EV gates --------------------------------------------------
            gates = run_six_gates(candidate, self.risk_settings)
            if not gates.ok:
                await self._reject(
                    candidate=candidate,
                    reason=gates.reason or RejectionReason.GATE_4_EV,
                    detail=gates.detail,
                    trace_id=trace_id,
                    regime_snapshot=regime_snapshot,
                    gate_value=gates.gate_value,
                    gate_threshold=gates.gate_threshold,
                )
                return False

            # 3. Lookup sleeve allocation -------------------------------------
            sleeve_alloc = self._sleeve_allocations.get(sleeve_id)
            if sleeve_alloc is None:
                await self._reject(
                    candidate=candidate,
                    reason=RejectionReason.SLEEVE_NOT_ALLOCATED,
                    detail=f"sleeve {sleeve_id} has no active allocation",
                    trace_id=trace_id,
                    regime_snapshot=regime_snapshot,
                )
                return False

            # 4. Sizing --------------------------------------------------------
            regime = self._build_regime_snapshot(regime_snapshot)
            ev = float(candidate.get("expected_ev_per_dollar", "0") or 0)
            p_win = float(candidate.get("p_win_base", "0") or 0)
            debit_per_contract = float(candidate.get("debit_per_contract", 1.0) or 1.0)
            multiplier = float(candidate.get("contract_multiplier", 100.0) or 100.0)

            # F-F-03: candidate_signal_batch.v2 declares delta_per_contract,
            # vega_per_contract, bid_ask_spread_pct, debit_per_contract, and
            # contract_multiplier. Under strict schema enforcement a v1
            # producer would omit them and Risk's gates silently degrade to
            # zero. Emit a structured WARN so we can spot v1-only producers.
            _v2_required = (
                "delta_per_contract",
                "vega_per_contract",
                "bid_ask_spread_pct",
                "debit_per_contract",
                "contract_multiplier",
            )
            _missing = [k for k in _v2_required if candidate.get(k) is None]
            if _missing:
                logger.warning(
                    "candidate_signal_v2_fields_missing",
                    extra={
                        "signal_id": signal_id,
                        "missing": _missing,
                        "candidate_schema_version": candidate.get("schema_version"),
                    },
                )
            snapshot = self._portfolio.snapshot()

            sizing = compute_size(
                candidate_ev=ev,
                candidate_p_win=p_win,
                debit_per_contract=debit_per_contract,
                contract_multiplier=multiplier,
                sleeve_alloc=sleeve_alloc,
                regime=regime,
                aum=snapshot.aum,
                sleeve_used_dollars=snapshot.per_sleeve_dollars.get(sleeve_id, 0.0),
                name_used_dollars=snapshot.per_underlying_dollars.get(underlying.upper(), 0.0),
                bp_remaining_dollars=snapshot.bp_remaining_dollars,
                settings=self.risk_settings,
            )
            if sizing.contracts <= 0:
                await self._reject(
                    candidate=candidate,
                    reason=RejectionReason.SIZING_ZERO_CONTRACTS,
                    detail=(
                        f"sized to 0 contracts (capped_by={sizing.capped_by}); "
                        f"rationale={sizing.rationale}"
                    ),
                    trace_id=trace_id,
                    regime_snapshot=regime_snapshot,
                )
                return False

            # 5. Book-level caps ----------------------------------------------
            proposed_dollars = sizing.notional_dollars
            proposed_delta = float(candidate.get("delta_per_contract", 0.0)) * sizing.contracts
            proposed_vega = float(candidate.get("vega_per_contract", 0.0)) * sizing.contracts
            book_ok = run_book_caps(
                underlying=underlying,
                sleeve_id=sleeve_id,
                proposed_dollars=proposed_dollars,
                proposed_delta=proposed_delta,
                proposed_vega=proposed_vega,
                snapshot=snapshot,
                settings=self.risk_settings,
                sleeve_max_capital_pct=sleeve_alloc.max_capital_pct,
                # F-F-01: forward live global overrides set by Orchestrator's
                # allocation_update so per-name / per-day caps reflect the
                # operator's most recent guardrail tightening.
                global_per_name_cap_pct=self._global_per_name_cap_pct,
                global_per_day_risk_cap_pct=self._global_per_day_risk_cap_pct,
            )
            if not book_ok.ok:
                await self._reject(
                    candidate=candidate,
                    reason=book_ok.reason or RejectionReason.PER_NAME_CAP,
                    detail=book_ok.detail,
                    trace_id=trace_id,
                    regime_snapshot=regime_snapshot,
                    gate_value=book_ok.gate_value,
                    gate_threshold=book_ok.gate_threshold,
                )
                return False

            # 6. Approve -------------------------------------------------------
            await self._approve(
                candidate=candidate,
                trace_id=trace_id,
                contracts=sizing.contracts,
                limit_price=debit_per_contract,
                ev=ev,
                kelly_fraction_used=sizing.kelly_fraction_used,
                sizing_scalar=sizing.sizing_scalar_applied,
                regime_snapshot=regime_snapshot,
                proposed_dollars=proposed_dollars,
                proposed_delta_per_contract=float(candidate.get("delta_per_contract", 0.0)),
                proposed_vega_per_contract=float(candidate.get("vega_per_contract", 0.0)),
            )
            return True

    def _build_regime_snapshot(self, candidate_regime: dict[str, Any] | None) -> RegimeSnapshot:
        """Combine current regime + intraday context into a sizing snapshot."""
        base = self._regime or candidate_regime or {}
        sizing_scalar = 1.0
        try:
            if "sizing_scalar" in base and base["sizing_scalar"] is not None:
                sizing_scalar = float(base["sizing_scalar"])
        except (TypeError, ValueError):
            sizing_scalar = 1.0
        # Intraday context override (Regime sometimes stamps an effective scalar)
        if self._exec_context:
            try:
                eff = self._exec_context.get("effective_sizing_scalar")
                if eff is not None:
                    sizing_scalar = float(eff)
            except (TypeError, ValueError):
                pass
        return RegimeSnapshot(
            sizing_scalar=sizing_scalar,
            death_cross=bool(base.get("death_cross", False)),
            vix_elevated=bool(base.get("vix_elevated", False)),
            is_stressed_intraday=bool(
                (self._exec_context or {}).get("is_stressed_intraday", False)
            ),
        )

    # ------------------------------------------------------------------
    # Approval emit path
    # ------------------------------------------------------------------

    async def _approve(
        self,
        *,
        candidate: dict[str, Any],
        trace_id: uuid.UUID,
        contracts: int,
        limit_price: float,
        ev: float,
        kelly_fraction_used: float,
        sizing_scalar: float,
        regime_snapshot: dict[str, Any] | None,
        proposed_dollars: float,
        proposed_delta_per_contract: float,
        proposed_vega_per_contract: float,
    ) -> None:
        """Emit a ``trade_approval`` durable to Execution + reserve BP."""
        trade_id = uuid.uuid4()
        now = datetime.datetime.now(tz=UTC)
        underlying = str(candidate.get("underlying", ""))
        sleeve_id = str(candidate.get("sleeve_id", ""))
        signal_id = str(candidate.get("signal_id", ""))

        legs = self._build_combo_legs(candidate)
        action = self._infer_combo_action(candidate)
        p_win_haircut_str = self._haircut_string(candidate)

        payload: dict[str, Any] = {
            "trace_id": str(trace_id),
            "schema_version": 1,
            "emitted_at": now.isoformat(),
            "trade_id": str(trade_id),
            "signal_id": signal_id,
            "sleeve_id": sleeve_id,
            "underlying": underlying,
            "strategy_type": str(candidate.get("strategy_type", "debit_spread")),
            "legs": legs,
            "action": action,
            "quantity": int(contracts),
            "limit_price": f"{limit_price:.4f}",
            "currency": "USD",
            "ev_per_dollar": f"{max(ev, 0.0):.4f}",
            "p_win_haircut": p_win_haircut_str,
            "kelly_fraction_used": kelly_fraction_str(kelly_fraction_used),
            "regime_snapshot": regime_snapshot or {},
            "sizing_scalar_applied": sizing_scalar_str(sizing_scalar),
            "approved_at": now.isoformat(),
            "gates_summary": {"six_gates": "passed", "book_caps": "passed"},
        }

        # F-F-04: Reserve BP and publish to outbox atomically. If the durable
        # publish fails (Postgres down, contract validation error, etc.) we
        # MUST release the reservation -- otherwise BP leaks permanently and
        # the operator sees a ghost pending trade with no corresponding
        # ``trade_approval`` reaching Execution.
        self._portfolio.reserve_pending(
            trade_id=str(trade_id),
            signal_id=signal_id,
            sleeve_id=sleeve_id,
            underlying=underlying,
            contracts=int(contracts),
            cost_basis=proposed_dollars,
        )

        # Redis pub/sub (fast path) -- not authoritative, suppress errors.
        with contextlib.suppress(Exception):
            await self._redis_client.publish(_CH_TRADE_APPROVAL, payload)

        # Durable outbox to Execution -- authoritative; release on failure.
        outbox_ok = True
        if self._outbox is not None:
            try:
                await self._outbox.publish(
                    agent_to="execution",
                    message_type="trade_approval",
                    payload=payload,
                    trace_id=trace_id,
                    schema_version=1,
                    dedup_key=f"trade_approval:{trade_id}",
                )
            except Exception as exc:
                outbox_ok = False
                logger.error(
                    "trade_approval_outbox_failed_releasing_reservation",
                    extra={"trade_id": str(trade_id), "error": str(exc)},
                )
                # F-F-04: roll back the local BP reservation so we don't leak.
                with contextlib.suppress(Exception):
                    self._portfolio.release_pending(str(trade_id))
        # Persist decision for audit. F-F-04: when the durable outbox publish
        # failed and we rolled back the BP reservation, the trade did NOT
        # reach Execution -- record that as ``internal_reason`` so audit
        # readers can distinguish a successful approval from a rolled-back
        # one without breaking the ``decision IN ('approved','rejected')``
        # check constraint on ``risk_decisions``.
        await self._persist_decision(
            decision_id=trade_id,
            trace_id=trace_id,
            signal_id=signal_id,
            sleeve_id=sleeve_id,
            underlying=underlying,
            decision="approved",
            payload=payload,
            now=now,
            internal_reason=None if outbox_ok else "outbox_publish_failed_reservation_released",
        )
        logger.info(
            "trade_approved" if outbox_ok else "trade_approved_outbox_failed",
            extra={"trade_id": str(trade_id), "signal_id": signal_id, "qty": contracts},
        )

    def _build_combo_legs(self, candidate: dict[str, Any]) -> list[dict[str, Any]]:
        """Render combo legs from the candidate's ``signal_legs_hint``.

        Falls back to a single placeholder leg if no hints are present —
        Execution will refine with live quotes anyway. The wire schema only
        requires ``minItems: 1``.
        """
        underlying = str(candidate.get("underlying", "SPY"))
        expiry = str(candidate.get("expiry_date") or "20260101").replace("-", "")
        if len(expiry) != 8:
            expiry = "20260101"
        hints = candidate.get("signal_legs_hint") or []
        out: list[dict[str, Any]] = []
        for hint in hints:
            try:
                strike_val = float(hint.get("strike_hint", "0") or 0)
                strike_str = f"{max(strike_val, 0.01):.2f}"
                out.append(
                    {
                        "symbol": underlying,
                        "sec_type": "OPT",
                        "expiry": expiry,
                        "right": str(hint.get("right", "C")),
                        "strike": strike_str,
                        "action": str(hint.get("action", "buy")).upper(),
                        "ratio": int(hint.get("ratio", 1) or 1),
                    }
                )
            except (TypeError, ValueError):
                continue
        if not out:
            out.append(
                {
                    "symbol": underlying,
                    "sec_type": "OPT",
                    "expiry": expiry,
                    "right": "C",
                    "strike": "100.00",
                    "action": "BUY",
                    "ratio": 1,
                }
            )
        return out

    def _infer_combo_action(self, candidate: dict[str, Any]) -> str:
        """Heuristic — derive ``"buy"``/``"sell"`` from strategy type or legs."""
        strategy = str(candidate.get("strategy_type", "")).lower()
        if "credit" in strategy or "covered" in strategy:
            return "sell"
        return "buy"

    def _haircut_string(self, candidate: dict[str, Any]) -> str:
        """Render p_win_haircut for the wire schema.

        F-F-05: standardize ``p_win_haircut`` as a fraction in [0.0, 1.0].
        The wire schema specifies a probability, but in practice some
        Signal-Research producers emit a percentage (e.g. ``"55"`` instead
        of ``"0.55"``). Detect anything > 1.0 and normalize by dividing by
        100, with a structured WARN. Anything still out of range after
        normalization is clamped to [0, 1] and logged.
        """
        h = candidate.get("p_win_haircut")
        parsed: float | None = None
        if isinstance(h, str) and h:
            try:
                parsed = float(h)
            except ValueError:
                parsed = None
        elif isinstance(h, int | float):
            parsed = float(h)

        if parsed is None:
            try:
                base = float(candidate.get("p_win_base", "0") or 0)
            except (TypeError, ValueError):
                base = 0.0
            parsed = max(0.0, base - self.risk_settings.gate_5_haircut_pp)

        # Normalize percentage form to fraction.
        if parsed > 1.0:
            logger.warning(
                "p_win_haircut_percentage_form_normalized",
                extra={
                    "signal_id": candidate.get("signal_id"),
                    "original": parsed,
                },
            )
            parsed = parsed / 100.0
        # Clamp to wire-valid range.
        if parsed < 0.0 or parsed > 1.0:
            logger.warning(
                "p_win_haircut_out_of_range_clamped",
                extra={
                    "signal_id": candidate.get("signal_id"),
                    "original": parsed,
                },
            )
            parsed = max(0.0, min(parsed, 1.0))
        return f"{min(parsed, 0.9999):.4f}"

    # ------------------------------------------------------------------
    # Rejection emit path
    # ------------------------------------------------------------------

    async def _reject(
        self,
        *,
        candidate: dict[str, Any],
        reason: RejectionReason,
        detail: str,
        trace_id: uuid.UUID,
        regime_snapshot: dict[str, Any] | None,
        gate_value: str | None = None,
        gate_threshold: str | None = None,
    ) -> None:
        """Emit ``trade_rejection``, ``no_trade_logged``, and persist the row."""
        record = no_trade_ledger.build_record(
            candidate=candidate,
            reason=reason,
            detail=detail,
            trace_id=trace_id,
            gate_value=gate_value,
            gate_threshold=gate_threshold,
            regime_snapshot=regime_snapshot,
        )
        rej_payload = no_trade_ledger.to_trade_rejection_payload(record)
        ntl_payload = no_trade_ledger.to_no_trade_logged_payload(record)

        # Redis pub/sub
        with contextlib.suppress(Exception):
            await self._redis_client.publish(_CH_TRADE_REJECTION, rej_payload)
            await self._redis_client.publish(_CH_NO_TRADE_LOGGED, ntl_payload)

        # Postgres durable inserts
        if self._pg_pool is not None:
            try:
                await no_trade_ledger.persist(self._pg_pool, record)
            except Exception as exc:
                logger.error(
                    "no_trade_ledger_persist_failed",
                    extra={"signal_id": record.signal_id, "error": str(exc)},
                )

        # Outbox: Execution must see the rejection so it doesn't expect a
        # trade_approval; Monitor consumes no_trade_logged for quarterly review.
        if self._outbox is not None:
            try:
                await self._outbox.publish(
                    agent_to="execution",
                    message_type="trade_rejection",
                    payload=rej_payload,
                    trace_id=record.trace_id,
                    schema_version=1,
                    dedup_key=f"trade_rejection:{record.no_trade_id}",
                )
            except Exception as exc:
                logger.error(
                    "trade_rejection_outbox_failed",
                    extra={"signal_id": record.signal_id, "error": str(exc)},
                )
            try:
                await self._outbox.publish(
                    agent_to="monitor",
                    message_type="no_trade_logged",
                    payload=ntl_payload,
                    trace_id=record.trace_id,
                    schema_version=1,
                    dedup_key=f"no_trade_logged:{record.no_trade_id}",
                )
            except Exception as exc:
                logger.error(
                    "no_trade_logged_outbox_failed",
                    extra={"signal_id": record.signal_id, "error": str(exc)},
                )

        await self._persist_decision(
            decision_id=record.no_trade_id,
            trace_id=record.trace_id,
            signal_id=record.signal_id,
            sleeve_id=record.sleeve_id,
            underlying=record.underlying,
            decision="rejected",
            payload=rej_payload,
            now=record.rejected_at,
            internal_reason=record.reason.value,
        )

        logger.info(
            "trade_rejected",
            extra={
                "no_trade_id": str(record.no_trade_id),
                "signal_id": record.signal_id,
                "internal_reason": record.reason.value,
                "schema_reason": record.reason.to_schema_value(),
            },
        )

    # ------------------------------------------------------------------
    # Fill report path → position_delta + portfolio update
    # ------------------------------------------------------------------

    async def _on_fill_report(self, _channel: str, message: str) -> None:
        try:
            payload = json.loads(message)
        except json.JSONDecodeError:
            return
        await self.apply_fill_report(payload)

    async def apply_fill_report(self, payload: dict[str, Any]) -> None:
        """Update :class:`PortfolioState` and emit ``position_delta``.

        F-F-02: when the producer is on ``fill_report.v2`` (greeks-per-leg),
        roll up the per-leg greeks into combo-level ``delta_per_contract``
        and ``vega_per_contract`` and forward them to
        :meth:`PortfolioState.apply_fill` so book-level greek totals stay
        accurate post-fill.
        """
        try:
            trade_id = str(payload["trade_id"])
            signal_id = str(payload.get("signal_id", ""))
            sleeve_id = str(payload.get("sleeve_id", ""))
            underlying = str(payload.get("underlying", ""))
            fill_qty = int(payload.get("fill_quantity", 0))
            fill_price = float(payload.get("fill_price", "0") or 0)
            fill_status = str(payload.get("fill_status", "filled"))
        except (KeyError, ValueError, TypeError) as exc:
            logger.warning("fill_report_malformed", extra={"error": str(exc)})
            return

        # F-F-02: aggregate per-leg greeks (fill_report.v2) into combo totals.
        delta_pc = 0.0
        vega_pc = 0.0
        for leg in payload.get("legs_filled", []) or []:
            if not isinstance(leg, dict):
                continue
            try:
                leg_ratio = float(leg.get("ratio", 1) or 1)
                if (d := leg.get("delta")) is not None:
                    delta_pc += float(d) * leg_ratio
                if (v := leg.get("vega")) is not None:
                    vega_pc += float(v) * leg_ratio
            except (TypeError, ValueError):
                continue

        self._portfolio.apply_fill(
            trade_id=trade_id,
            signal_id=signal_id,
            sleeve_id=sleeve_id,
            underlying=underlying,
            fill_quantity=fill_qty,
            fill_price=fill_price,
            delta_per_contract=delta_pc,
            vega_per_contract=vega_pc,
        )
        await self._emit_position_delta(
            trade_id=trade_id,
            signal_id=signal_id,
            sleeve_id=sleeve_id,
            underlying=underlying,
            delta_type=fill_status if fill_status in {"filled", "partial_fill"} else "filled",
            new_status=fill_status if fill_status in {"filled", "partial_fill"} else "filled",
            fill_price=fill_price,
            fill_quantity=fill_qty,
            broker_order_id=str(payload.get("broker_order_id"))
            if payload.get("broker_order_id")
            else None,
            trace_id=str(payload.get("trace_id", uuid.uuid4())),
        )

    async def _emit_position_delta(
        self,
        *,
        trade_id: str,
        signal_id: str,
        sleeve_id: str,
        underlying: str,
        delta_type: str,
        new_status: str,
        fill_price: float,
        fill_quantity: int,
        broker_order_id: str | None,
        trace_id: str,
    ) -> None:
        """Build and publish a ``position_delta`` durably to Monitor + Orchestrator."""
        now = datetime.datetime.now(tz=UTC)
        try:
            tid = uuid.UUID(trace_id)
        except (ValueError, TypeError):
            tid = uuid.uuid4()
        # F-G-04: omit None-valued optional fields rather than emitting explicit
        # ``null`` -- consumers prefer absent keys and it keeps payloads tidy.
        payload: dict[str, Any] = {
            "trace_id": str(tid),
            "schema_version": 1,
            "emitted_at": now.isoformat(),
            "trade_id": trade_id,
            "signal_id": signal_id,
            "sleeve_id": sleeve_id,
            "underlying": underlying,
            "delta_type": delta_type,
            "new_status": new_status,
            "event_ts": now.isoformat(),
        }
        if broker_order_id is not None:
            payload["broker_order_id"] = broker_order_id
        # fill_price / fill_quantity are always populated on this code path
        # (called from fill_report handler with concrete values) so include
        # them unconditionally; unrealized_pnl + position_market_value are
        # only known by Monitor so we drop them entirely here.
        payload["fill_price"] = f"{fill_price:.4f}"
        payload["fill_quantity"] = int(fill_quantity)
        with contextlib.suppress(Exception):
            await self._redis_client.publish(_CH_POSITION_DELTA, payload)
        if self._outbox is not None:
            for agent in ("monitor", "orchestrator"):
                try:
                    await self._outbox.publish(
                        agent_to=agent,
                        message_type="position_delta",
                        payload=payload,
                        trace_id=tid,
                        schema_version=1,
                        dedup_key=f"position_delta:{trade_id}:{delta_type}:{now.isoformat()}",
                    )
                except Exception as exc:
                    logger.warning(
                        "position_delta_outbox_failed",
                        extra={"agent": agent, "trade_id": trade_id, "error": str(exc)},
                    )

    # ------------------------------------------------------------------
    # Postgres persistence helpers
    # ------------------------------------------------------------------

    async def _persist_decision(
        self,
        *,
        decision_id: uuid.UUID,
        trace_id: uuid.UUID,
        signal_id: str,
        sleeve_id: str,
        underlying: str,
        decision: str,
        payload: dict[str, Any],
        now: datetime.datetime,
        internal_reason: str | None = None,
    ) -> None:
        """Insert into ``risk_decisions`` (idempotent on ``trace_id+decision_id``)."""
        if self._pg_pool is None:
            return
        sql = """
        INSERT INTO risk_decisions
            (decision_id, trace_id, signal_id, sleeve_id, underlying,
             decision, internal_reason, payload, decided_at)
        VALUES ($1, $2, $3, $4, $5, $6, $7, $8::jsonb, $9)
        ON CONFLICT (trace_id, decision_id) DO NOTHING
        """
        try:
            async with self._pg_pool.acquire() as conn:  # type: ignore[no-untyped-call,unused-ignore]
                await conn.execute(
                    sql,
                    decision_id,
                    trace_id,
                    signal_id,
                    sleeve_id,
                    underlying,
                    decision,
                    internal_reason,
                    json.dumps(payload, default=str),
                    now,
                )
        except Exception as exc:
            logger.warning(
                "risk_decisions_insert_failed",
                extra={"decision_id": str(decision_id), "error": str(exc)},
            )

    # ------------------------------------------------------------------
    # Read-only accessors (test surface)
    # ------------------------------------------------------------------

    @property
    def portfolio(self) -> PortfolioState:
        """The in-memory portfolio (read-only access for tests)."""
        return self._portfolio

    @property
    def sleeve_allocations(self) -> dict[str, SleeveAllocation]:
        return dict(self._sleeve_allocations)

    @property
    def active_breakers(self) -> dict[str, str]:
        return dict(self._active_breakers)

    @property
    def paused_signals(self) -> set[str]:
        return set(self._paused_signals)

    @property
    def retired_signals(self) -> set[str]:
        return set(self._retired_signals)

    def set_outbox_for_testing(self, outbox: OutboxClient) -> None:
        """Inject an outbox client (used by e2e tests with mocked pool)."""
        self._outbox = outbox

    def set_pool_for_testing(self, pool: asyncpg.Pool) -> None:
        """Inject an asyncpg pool (used by e2e tests with mocked pool)."""
        self._pg_pool = pool


# Re-export checking utilities so import paths stay stable for tests
__all__ = [
    "CheckResult",
    "RegimeSnapshot",
    "RiskAgent",
    "SleeveAllocation",
]
