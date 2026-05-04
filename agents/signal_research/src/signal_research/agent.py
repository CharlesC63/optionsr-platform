"""SignalResearchAgent — the Quant Research Desk.

Inherits :class:`optionsr_agent.base.BaseAgent` (which mixes in
:class:`HeartbeatMixin` and :class:`OTELMixin`).

Responsibilities (Master Plan §2.4):

1. Consume ``signal_library_update`` (v2) — refresh the in-memory map of
   live signals.  When a signal is promoted to ``candidate`` we run a
   harness against it; when retired we record a retirement audit note.

2. Consume ``regime_context`` — refresh the regime filter used by the
   harness so research re-runs against the *current* regime label.

3. Consume ``sleeve_research_request`` — Hypothesis-issued ablation
   request.  We run a harness over the requested sleeve / strategy /
   lookback set and emit a :file:`signal_research_finding` per result.

4. For every finding emitted we **also** publish to:
    - ``hypothesis`` (lifecycle bookkeeping)
    - ``monitor`` (decay-context for already-validated signals)
    - ``orchestrator`` (allocation history)

   Each publish carries the same ``trace_id`` and is keyed off the same
   dedup key, so a replay collapses onto a single row in each consumer.

All durable inter-agent messaging uses :class:`OutboxClient` with explicit
``dedup_key``s.  Trace IDs propagate from the inbound message; when an
inbound message lacks a trace_id we synthesise one and log a structured
WARN with ``synthetic=True`` so observability can flag the path.

Lock-13 outside-in seam: the harnesses are deterministic mocks (Wave-4).
Quant-K plumbs the real harness in Wave-5; this agent's wire contract
does not change.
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
from optionsr_agent.exceptions import ContractValidationError
from optionsr_agent.outbox import OutboxClient
from optionsr_agent.schema_loader import SchemaLoader

from signal_research import findings_persistence
from signal_research.findings_persistence import FindingRecord
from signal_research.harnesses import HarnessRequest, HarnessResult, run_walk_forward
from signal_research.policies import (
    ConfidenceTier,
    RecommendedStatus,
    SignalResearchSettings,
    cap_kelly_fraction,
    classify_tier,
    recommend_status,
)

logger = logging.getLogger(__name__)
_tracer = trace.get_tracer(__name__)
UTC = datetime.UTC

# Redis pub/sub channels (consume path) -------------------------------------
_CH_SIGNAL_LIBRARY = "events.signal_library"
_CH_REGIME_CONTEXT = "events.regime_context"
_CH_SLEEVE_REQUEST = "events.sleeve_research_request"

# Redis pub/sub channels (publish path; outbox is the *durable* path) ------
_CH_FINDING = "events.signal_research_finding"

# Downstream consumers of every finding (Master Plan §2.4)
_FINDING_CONSUMERS: tuple[str, ...] = ("hypothesis", "monitor", "orchestrator")


class SignalResearchAgent(BaseAgent):
    """OptionsR Signal Research Agent.

    Args:
        config: Standard agent config (``agent_name`` should be
            ``"signal_research"``).
        settings: Optional explicit :class:`SignalResearchSettings`
            (defaults to env-loaded).
        pg_pool: Optional pre-built asyncpg pool (for testing).
    """

    _BACKOFF_SEQUENCE: tuple[float, ...] = (1.0, 2.0, 5.0, 10.0, 30.0)

    def __init__(
        self,
        config: AgentConfig,
        settings: SignalResearchSettings | None = None,
        pg_pool: asyncpg.Pool | None = None,
    ) -> None:
        super().__init__(config)
        self.settings = settings or SignalResearchSettings()
        self._pg_pool_override: asyncpg.Pool | None = pg_pool
        self._pg_pool: asyncpg.Pool | None = None
        self._outbox: OutboxClient | None = None
        self._schema_loader = SchemaLoader()

        # In-memory state ------------------------------------------------
        # Map signal_id -> last library status. We *do not* mutate
        # external lifecycle state from this agent; we only read it to
        # decide whether a new harness should be launched on receipt.
        self._signal_status: dict[str, str] = {}
        self._signal_to_sleeve: dict[str, str] = {}
        self._signal_to_strategy: dict[str, str] = {}
        # Latest regime context — drives the regime_filter on findings
        # when a request omits an explicit one.
        self._regime: dict[str, Any] | None = None
        # Stop signal for subscriptions
        self._sub_stop = asyncio.Event()
        # Supervisor task counters (Wave-2 pattern)
        self._task_failure_counts: dict[str, int] = defaultdict(int)
        # Last-emitted findings for inspection (test hook)
        self._last_findings: list[FindingRecord] = []

    # ------------------------------------------------------------------
    # Lifecycle
    # ------------------------------------------------------------------

    async def _startup(self) -> None:
        """Open Postgres pool + outbox client."""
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
            agent_from=self.config.agent_name,
            schema_loader=self._schema_loader,
        )
        self.log.info("signal_research_agent_startup_complete")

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
            ("sub_signal_library", self._subscribe_signal_library),
            ("sub_regime_context", self._subscribe_regime_context),
            ("sub_sleeve_request", self._subscribe_sleeve_request),
        ]

        tasks = [
            asyncio.create_task(
                self._supervised_task(name, factory, self._sub_stop),
                name=f"signal_research:{name}",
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
            except TimeoutError:
                logger.warning("signal_research_agent_shutdown_timeout")
            await self._shutdown()

    # ------------------------------------------------------------------
    # Pub/sub subscription wiring
    # ------------------------------------------------------------------

    async def _subscribe_signal_library(self) -> None:
        await self._redis_client.subscribe(
            _CH_SIGNAL_LIBRARY,
            self._on_signal_library,
            stop_event=self._sub_stop,
        )

    async def _subscribe_regime_context(self) -> None:
        await self._redis_client.subscribe(
            _CH_REGIME_CONTEXT,
            self._on_regime_context,
            stop_event=self._sub_stop,
        )

    async def _subscribe_sleeve_request(self) -> None:
        await self._redis_client.subscribe(
            _CH_SLEEVE_REQUEST,
            self._on_sleeve_request,
            stop_event=self._sub_stop,
        )

    # ------------------------------------------------------------------
    # Inbound handlers
    # ------------------------------------------------------------------

    async def _on_signal_library(self, _channel: str, message: str) -> None:
        try:
            payload = json.loads(message)
        except json.JSONDecodeError as exc:
            logger.warning("signal_library_decode_failed", extra={"error": str(exc)})
            return
        await self.apply_signal_library_update(payload)

    async def _on_regime_context(self, _channel: str, message: str) -> None:
        try:
            payload = json.loads(message)
        except json.JSONDecodeError as exc:
            logger.warning("regime_context_decode_failed", extra={"error": str(exc)})
            return
        self._regime = payload

    async def _on_sleeve_request(self, _channel: str, message: str) -> None:
        try:
            payload = json.loads(message)
        except json.JSONDecodeError as exc:
            logger.warning("sleeve_research_request_decode_failed", extra={"error": str(exc)})
            return
        await self.process_sleeve_research_request(payload)

    # ------------------------------------------------------------------
    # Public message-handling APIs
    # ------------------------------------------------------------------

    async def apply_signal_library_update(self, payload: dict[str, Any]) -> None:
        """Refresh in-memory signal-library state from a ``signal_library_update``.

        Public so tests can drive the agent without bouncing through Redis.
        """
        signal_id = str(payload.get("signal_id", "")).strip()
        if not signal_id:
            return
        new_status = str(payload.get("new_status", "")).strip()
        sleeve_id = str(payload.get("sleeve_id", "")).strip()
        if new_status:
            self._signal_status[signal_id] = new_status
        if sleeve_id:
            self._signal_to_sleeve[signal_id] = sleeve_id
        # We treat the signal_id itself as the strategy_id. Real Hypothesis
        # payloads carry distinct identifiers, but for Wave-4 bookkeeping
        # the identity mapping is sufficient and stable.
        self._signal_to_strategy[signal_id] = signal_id

        logger.info(
            "signal_library_applied",
            extra={
                "signal_id": signal_id,
                "sleeve_id": sleeve_id,
                "new_status": new_status,
            },
        )

    async def process_sleeve_research_request(
        self, request_payload: dict[str, Any]
    ) -> list[FindingRecord]:
        """Handle one ``sleeve_research_request`` and emit findings.

        For each lookback in ``suggested_lookbacks`` (or the configured
        default lookback when the field is empty) we run the harness and
        emit a :file:`signal_research_finding` to the durable outbox plus
        Redis pub/sub.

        Returns:
            The list of :class:`FindingRecord` instances that were emitted
            (one per lookback). Public for testability.
        """
        with _tracer.start_as_current_span("signal_research.sleeve_request") as span:
            # F-H-02: validate inbound request BEFORE doing any work, so a
            # malformed payload (e.g. empty sleeve_id) is rejected with a
            # WARN at the boundary instead of producing a phantom finding
            # that succeeds at persist but silently fails at outbox publish.
            try:
                inbound_version = int(request_payload.get("schema_version", 1))
            except (TypeError, ValueError):
                inbound_version = 1
            try:
                self._schema_loader.validate(
                    "sleeve_research_request",
                    request_payload,
                    inbound_version,
                )
            except ContractValidationError as exc:
                logger.warning(
                    "sleeve_research_request_invalid",
                    extra={
                        "error": str(exc),
                        "schema_version": inbound_version,
                        "trace_id": str(request_payload.get("trace_id")),
                    },
                )
                return []
            trace_id = self._trace_or_synthetic(
                request_payload.get("trace_id"), context="sleeve_research_request"
            )
            sleeve_id = str(request_payload.get("sleeve_id", "")).strip()
            request_id = (
                str(request_payload["request_id"]) if request_payload.get("request_id") else None
            )
            # F-H-03: bind correlation IDs as span attributes so traces in
            # the OTEL backend can be filtered by trace_id / sleeve / request.
            span.set_attribute("trace_id", str(trace_id))
            span.set_attribute("sleeve_id", sleeve_id)
            if request_id is not None:
                span.set_attribute("request_id", request_id)
            hypothesis_id = (
                str(request_payload["candidate_signal_id"])
                if request_payload.get("candidate_signal_id")
                else None
            )
            strategy_id = (
                str(request_payload["candidate_signal_id"])
                if request_payload.get("candidate_signal_id")
                else f"{sleeve_id}.adhoc.v1"
            )
            evidence = json.dumps(
                request_payload.get("evidence") or {},
                sort_keys=True,
                default=str,
            )
            regime_filter = self._derive_regime_filter(request_payload)

            lookbacks = self._derive_lookbacks(request_payload)

            emitted: list[FindingRecord] = []
            for lookback in lookbacks:
                try:
                    record = await self._run_and_emit(
                        sleeve_id=sleeve_id,
                        strategy_id=strategy_id,
                        regime_filter=regime_filter,
                        lookback_days=lookback,
                        evidence=evidence,
                        trace_id=trace_id,
                        request_id=request_id,
                        hypothesis_id=hypothesis_id,
                        notes=request_payload.get("summary"),
                    )
                    emitted.append(record)
                except Exception as exc:
                    logger.exception(
                        "sleeve_research_request_emit_failed",
                        extra={
                            "request_id": request_id,
                            "lookback_days": lookback,
                            "error": str(exc),
                        },
                    )

            self._last_findings = emitted
            logger.info(
                "sleeve_research_request_processed",
                extra={
                    "request_id": request_id,
                    "sleeve_id": sleeve_id,
                    "n_findings": len(emitted),
                },
            )
            return emitted

    # ------------------------------------------------------------------
    # Internal helpers
    # ------------------------------------------------------------------

    def _trace_or_synthetic(self, inbound_trace_id: Any, *, context: str) -> uuid.UUID:
        """Return *inbound_trace_id* parsed, or synthesise a new UUID4.

        A WARN with ``synthetic=True`` is logged when synthesis happens so
        observability can flag the path.
        """
        if inbound_trace_id:
            try:
                return uuid.UUID(str(inbound_trace_id))
            except (ValueError, TypeError):
                logger.warning(
                    "trace_id_invalid_synthesising",
                    extra={
                        "context": context,
                        "raw": str(inbound_trace_id),
                        "synthetic": True,
                    },
                )
        else:
            logger.warning(
                "trace_id_missing_synthesising",
                extra={"context": context, "synthetic": True},
            )
        return uuid.uuid4()

    def _derive_regime_filter(self, request_payload: dict[str, Any]) -> str:
        """Pick a regime filter string for the finding.

        Priority:
        1. Inline ``regime_snapshot.regime_label`` on the request.
        2. Last seen ``regime_context.regime_label``.
        3. ``"unconditional"``.
        """
        snap = request_payload.get("regime_snapshot")
        if isinstance(snap, dict) and snap.get("regime_label"):
            return str(snap["regime_label"])
        if self._regime and self._regime.get("regime_label"):
            return str(self._regime["regime_label"])
        return "unconditional"

    def _derive_lookbacks(self, request_payload: dict[str, Any]) -> list[int]:
        """Resolve the lookback set the harness should run over."""
        suggested = request_payload.get("suggested_lookbacks")
        if isinstance(suggested, list) and suggested:
            out: list[int] = []
            for raw in suggested:
                try:
                    val = int(raw)
                    if val >= 1:
                        out.append(val)
                except (TypeError, ValueError):
                    continue
            if out:
                return out
        return [self.settings.default_lookback_days]

    async def _run_and_emit(
        self,
        *,
        sleeve_id: str,
        strategy_id: str,
        regime_filter: str,
        lookback_days: int,
        evidence: str,
        trace_id: uuid.UUID,
        request_id: str | None,
        hypothesis_id: str | None,
        notes: str | None,
    ) -> FindingRecord:
        """Run a harness and emit a finding (durable outbox + Redis fast path).

        Returns:
            The :class:`FindingRecord` that was emitted (so callers and
            tests can inspect the metrics post-hoc).
        """
        # F-H-03: per-finding span with full correlation context.
        with _tracer.start_as_current_span("signal_research.run_and_emit") as span:
            span.set_attribute("trace_id", str(trace_id))
            span.set_attribute("sleeve_id", sleeve_id)
            span.set_attribute("strategy_id", strategy_id)
            span.set_attribute("lookback_days", lookback_days)
            if request_id is not None:
                span.set_attribute("request_id", request_id)
            return await self._run_and_emit_inner(
                sleeve_id=sleeve_id,
                strategy_id=strategy_id,
                regime_filter=regime_filter,
                lookback_days=lookback_days,
                evidence=evidence,
                trace_id=trace_id,
                request_id=request_id,
                hypothesis_id=hypothesis_id,
                notes=notes,
            )

    async def _run_and_emit_inner(
        self,
        *,
        sleeve_id: str,
        strategy_id: str,
        regime_filter: str,
        lookback_days: int,
        evidence: str,
        trace_id: uuid.UUID,
        request_id: str | None,
        hypothesis_id: str | None,
        notes: str | None,
    ) -> FindingRecord:
        """Inner body of :meth:`_run_and_emit` (no span).

        Split out so the OTEL span wraps a single function rather than
        the whole method body, keeping stack traces compact when the
        harness itself raises.
        """
        request = HarnessRequest(
            sleeve_id=sleeve_id,
            strategy_id=strategy_id,
            regime_filter=regime_filter,
            lookback_days=lookback_days,
            evidence=evidence,
        )
        # Wave-4 uses walk_forward as the canonical path so the haircut
        # is baked in. Quant-K can splice in an ensemble at the call site
        # without changing the wire contract.
        result: HarnessResult = run_walk_forward(request)

        kelly = cap_kelly_fraction(result.kelly_fraction, self.settings)
        clamped_result = HarnessResult(
            n_trades=result.n_trades,
            win_rate=result.win_rate,
            avg_R=result.avg_R,
            sharpe=result.sharpe,
            max_dd=result.max_dd,
            kelly_fraction=kelly,
            deflated_sharpe=result.deflated_sharpe,
            pbo=result.pbo,
            harness_id=result.harness_id,
        )
        tier: ConfidenceTier = classify_tier(
            sharpe=clamped_result.sharpe,
            win_rate=clamped_result.win_rate,
            n_trades=clamped_result.n_trades,
            settings=self.settings,
        )
        rec_status: RecommendedStatus = recommend_status(
            tier=tier,
            sharpe=clamped_result.sharpe,
            max_dd=clamped_result.max_dd,
            n_trades=clamped_result.n_trades,
            settings=self.settings,
        )
        evidence_digest = findings_persistence.compute_evidence_digest(
            sleeve_id=sleeve_id,
            strategy_id=strategy_id,
            lookback_days=lookback_days,
            regime_filter=regime_filter,
            evidence=evidence,
        )
        record = FindingRecord(
            finding_id=uuid.uuid4(),
            trace_id=trace_id,
            emitted_at=datetime.datetime.now(tz=UTC),
            sleeve_id=sleeve_id,
            strategy_id=strategy_id,
            regime_filter=regime_filter,
            lookback_days=lookback_days,
            result=clamped_result,
            confidence_tier=tier,
            recommended_status=rec_status,
            harness_id=clamped_result.harness_id,
            request_id=request_id,
            hypothesis_id=hypothesis_id,
            notes=notes,
            # Wave-4 F-H-01: deterministic dedup discriminator.
            evidence_digest=evidence_digest,
        )
        await self._emit_finding(record)
        return record

    async def _emit_finding(self, record: FindingRecord) -> None:
        """Emit one finding: persist + outbox to N consumers + Redis pub/sub.

        Failure of the durable outbox is logged but does NOT prevent the
        Postgres INSERT — the INSERT is the audit-grade source of truth
        and the outbox can be re-driven from it on recovery.
        """
        payload = findings_persistence.to_wire_payload(record)
        dedup_key = findings_persistence.dedup_key_for(record)

        # F-H-02: validate the wire payload BEFORE persist + publish, so a
        # malformed finding can't produce a divergent state where the DB
        # has the row but no consumer ever received the message.
        try:
            self._schema_loader.validate("signal_research_finding", payload, 1)
        except ContractValidationError as exc:
            logger.error(
                "finding_payload_invalid",
                extra={
                    "finding_id": str(record.finding_id),
                    "sleeve_id": record.sleeve_id,
                    "strategy_id": record.strategy_id,
                    "trace_id": str(record.trace_id),
                    "error": str(exc),
                },
            )
            return

        # 1. Durable persist (idempotent on UNIQUE constraint).
        if self._pg_pool is not None:
            try:
                await findings_persistence.persist(self._pg_pool, record)
            except Exception as exc:
                logger.exception(
                    "finding_persist_failed",
                    extra={"finding_id": str(record.finding_id), "error": str(exc)},
                )

        # 2. Durable outbox publish to each downstream consumer.
        if self._outbox is not None:
            for consumer in _FINDING_CONSUMERS:
                try:
                    await self._outbox.publish(
                        agent_to=consumer,
                        message_type="signal_research_finding",
                        payload=payload,
                        trace_id=record.trace_id,
                        schema_version=1,
                        dedup_key=f"{dedup_key}:to_{consumer}",
                    )
                except Exception as exc:
                    logger.error(
                        "finding_outbox_publish_failed",
                        extra={
                            "consumer": consumer,
                            "finding_id": str(record.finding_id),
                            "error": str(exc),
                        },
                    )

        # 3. Redis pub/sub fast path — best-effort, not authoritative.
        with contextlib.suppress(Exception):
            await self._redis_client.publish(_CH_FINDING, payload)

        logger.info(
            "signal_research_finding_emitted",
            extra={
                "finding_id": str(record.finding_id),
                "sleeve_id": record.sleeve_id,
                "strategy_id": record.strategy_id,
                "tier": record.confidence_tier.value,
                "recommended_status": record.recommended_status.value,
                "lookback_days": record.lookback_days,
            },
        )

    # ------------------------------------------------------------------
    # Test hooks
    # ------------------------------------------------------------------

    def set_outbox_for_testing(self, outbox: OutboxClient) -> None:
        """Inject an outbox client (used by e2e tests with mocked pool)."""
        self._outbox = outbox

    def set_pool_for_testing(self, pool: asyncpg.Pool) -> None:
        """Inject an asyncpg pool (used by e2e tests with mocked pool)."""
        self._pg_pool = pool

    @property
    def signal_status(self) -> dict[str, str]:
        return dict(self._signal_status)

    @property
    def regime(self) -> dict[str, Any] | None:
        return None if self._regime is None else dict(self._regime)

    @property
    def last_findings(self) -> list[FindingRecord]:
        return list(self._last_findings)


__all__ = [
    "ConfidenceTier",
    "FindingRecord",
    "HarnessRequest",
    "HarnessResult",
    "RecommendedStatus",
    "SignalResearchAgent",
    "SignalResearchSettings",
]
