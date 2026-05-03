"""HypothesisAgent — the Alpha Research Desk.

Inherits :class:`optionsr_agent.base.BaseAgent` (which mixes in
:class:`HeartbeatMixin` and :class:`OTELMixin`).

Responsibilities (Master Plan v2 §2.3):

1. Consume ``regime_update`` (and, when Quant-I ships,
   ``regime_context``) — knows the current regime + allocation overrides.
2. Consume ``signal_research_finding`` (Quant-H, parallel) — knows which
   strategies are TIER_1..TIER_4. Until Quant-H ships, the agent treats
   every sleeve as TIER_1 by default; the Sleeve Fine-Tuning Swarm will
   plug richer logic into the dispatcher's ``sleeve_status`` map.
3. Per market-data tick or scheduled (every 30s during RTH), iterate
   over **active sleeves** for the current regime via
   :class:`hypothesis.dispatcher.Dispatcher`.
4. For each applicable sleeve, run its scanner; collect candidates.
5. Emit a single ``candidate_signal_batch`` v2 message containing every
   candidate from the tick.
6. (Optionally) request deeper research via ``sleeve_research_request``
   v1 when a scanner flags an unusual setup.
7. Persist every candidate to ``candidate_signals`` (migration 0009) for
   replay/audit.

All durable inter-agent messaging uses :class:`OutboxClient` with
explicit ``dedup_key``\\ s — at-most-once-side-effect via dedup,
at-least-once-state via ``ON CONFLICT DO NOTHING``. Trace IDs propagate
from the inbound regime/tick to every outbound message.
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
from collections.abc import Awaitable, Callable, Mapping
from typing import Any

import asyncpg  # type: ignore[import-untyped,unused-ignore]
from opentelemetry import trace
from optionsr_agent.base import BaseAgent
from optionsr_agent.config import AgentConfig
from optionsr_agent.outbox import OutboxClient
from optionsr_agent.schema_loader import SchemaLoader

from optionsr_hypothesis.candidates import Candidate, CandidateBatch, RegimeSnapshot
from optionsr_hypothesis.dispatcher import Dispatcher
from optionsr_hypothesis.persistence import (
    CandidateRecord,
    ResearchRequestRecord,
    insert_candidate,
    insert_research_request,
)
from optionsr_hypothesis.policies import HypothesisSettings
from optionsr_hypothesis.sleeves.base import (
    MarketState,
    RegimeBands,
    SleeveResearchRequest,
)

logger = logging.getLogger(__name__)
_tracer = trace.get_tracer(__name__)
UTC = datetime.UTC


# Redis pub/sub channels (consume path) ------------------------------------
_CH_REGIME = "events.regime"
_CH_REGIME_CONTEXT = "events.regime_context"
_CH_SIGNAL_RESEARCH = "events.signal_research_finding"
_CH_ALLOCATION = "events.allocation"
_CH_SCHEDULE_TICK = "events.schedule_tick"
_CH_SIGNAL_LIBRARY = "events.signal_library"

# Redis pub/sub channels (publish path) ------------------------------------
_CH_CANDIDATE_BATCH = "events.candidate_signal_batch"
_CH_RESEARCH_REQUEST = "events.sleeve_research_request"

# Redis cache keys --------------------------------------------------------
_REDIS_CANDIDATES_KEY_FMT = "signals:candidates:{date}"


class HypothesisAgent(BaseAgent):
    """OptionsR Hypothesis Agent (Master Plan v2 §2.3).

    Args:
        config: Standard agent config; ``agent_name`` should be ``"hypothesis"``.
        hypothesis_settings: Optional explicit settings (defaults to
            env-loaded :class:`HypothesisSettings`).
        pg_pool: Optional pre-built asyncpg pool (for testing).
        dispatcher: Optional pre-built :class:`Dispatcher` (for testing
            with custom scanner registries).
    """

    _BACKOFF_SEQUENCE: tuple[float, ...] = (1.0, 2.0, 5.0, 10.0, 30.0)

    def __init__(
        self,
        config: AgentConfig,
        hypothesis_settings: HypothesisSettings | None = None,
        pg_pool: asyncpg.Pool | None = None,
        dispatcher: Dispatcher | None = None,
    ) -> None:
        super().__init__(config)
        self.hypothesis_settings = hypothesis_settings or HypothesisSettings()
        self._pg_pool_override: asyncpg.Pool | None = pg_pool
        self._pg_pool: asyncpg.Pool | None = None
        self._outbox: OutboxClient | None = None
        self._schema_loader = SchemaLoader()
        self.dispatcher = dispatcher or Dispatcher(
            per_sleeve_max_candidates=self.hypothesis_settings.per_sleeve_max_candidates
        )

        # In-memory state ------------------------------------------------
        self._regime: dict[str, Any] | None = None
        self._regime_context: dict[str, Any] | None = None
        self._aum: float = self.hypothesis_settings.starting_aum
        self._sleeve_overrides: dict[str, float] = {}
        self._signal_research_findings: dict[str, str] = {}
        self._universe: tuple[str, ...] = ("SPY",)

        # Supervisor task counters (Wave-2 pattern)
        self._task_failure_counts: dict[str, int] = defaultdict(int)

        # Stop signal for subscriptions / scheduler
        self._sub_stop = asyncio.Event()

    # ------------------------------------------------------------------
    # Lifecycle
    # ------------------------------------------------------------------

    async def _startup(self) -> None:
        """Open Postgres pool + outbox client; hydrate regime cache."""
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
        # Hydrate the regime cache from Redis ``regime:current`` if present.
        try:
            current = await self._redis_client.get("regime:current")
            if current:
                self._regime = json.loads(current)
        except Exception as exc:
            logger.warning("regime_hydrate_failed", extra={"error": str(exc)})
        self.log.info("hypothesis_agent_startup_complete")

    async def _shutdown(self) -> None:
        """Stop subscriptions and close pool."""
        self._sub_stop.set()
        if self._pg_pool is not None and self._pg_pool_override is None:
            await self._pg_pool.close()  # type: ignore[no-untyped-call,unused-ignore]

    # ------------------------------------------------------------------
    # Supervisor pattern (Wave-2)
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

    # ------------------------------------------------------------------
    # Main loop
    # ------------------------------------------------------------------

    async def run_forever(self) -> None:
        """Spawn supervised subscription tasks + scheduler; run until cancelled."""
        await self._startup()

        task_specs: list[tuple[str, Callable[[], Awaitable[None]]]] = [
            ("sub_regime", self._subscribe_regime),
            ("sub_regime_context", self._subscribe_regime_context),
            ("sub_signal_research", self._subscribe_signal_research),
            ("sub_allocation", self._subscribe_allocation),
            ("sub_signal_library", self._subscribe_signal_library),
            ("scheduler", self._run_scheduler),
        ]

        tasks = [
            asyncio.create_task(
                self._supervised_task(name, factory, self._sub_stop),
                name=f"hypothesis:{name}",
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
                logger.warning("hypothesis_agent_shutdown_timeout")
            await self._shutdown()

    # ------------------------------------------------------------------
    # Subscriptions
    # ------------------------------------------------------------------

    async def _subscribe_regime(self) -> None:
        await self._redis_client.subscribe(_CH_REGIME, self._on_regime, stop_event=self._sub_stop)

    async def _subscribe_regime_context(self) -> None:
        await self._redis_client.subscribe(
            _CH_REGIME_CONTEXT, self._on_regime_context, stop_event=self._sub_stop
        )

    async def _subscribe_signal_research(self) -> None:
        await self._redis_client.subscribe(
            _CH_SIGNAL_RESEARCH, self._on_signal_research_finding, stop_event=self._sub_stop
        )

    async def _subscribe_allocation(self) -> None:
        await self._redis_client.subscribe(
            _CH_ALLOCATION, self._on_allocation_update, stop_event=self._sub_stop
        )

    async def _subscribe_signal_library(self) -> None:
        await self._redis_client.subscribe(
            _CH_SIGNAL_LIBRARY, self._on_signal_library, stop_event=self._sub_stop
        )

    # ------------------------------------------------------------------
    # Scheduled scan loop
    # ------------------------------------------------------------------

    async def _run_scheduler(self) -> None:
        """Run the scan loop at ``scan_interval_s`` cadence."""
        interval = self.hypothesis_settings.scan_interval_s
        while not self._sub_stop.is_set():
            try:
                await self.run_scan_once()
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                logger.error(
                    "hypothesis_scan_cycle_failed",
                    extra={"error": str(exc), "traceback": traceback.format_exc()},
                )
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(self._sub_stop.wait(), timeout=interval)

    # ------------------------------------------------------------------
    # Inbound handlers
    # ------------------------------------------------------------------

    async def _on_regime(self, _channel: str, message: str) -> None:
        try:
            payload = json.loads(message)
        except json.JSONDecodeError as exc:
            logger.warning("regime_decode_failed", extra={"error": str(exc)})
            return
        self.apply_regime_update(payload)

    def apply_regime_update(self, payload: Mapping[str, Any]) -> None:
        """Update the in-memory regime snapshot."""
        self._regime = dict(payload)
        self.log.info(
            "regime_update_applied",
            trend=payload.get("trend"),
            vol_level=payload.get("vol_level"),
        )

    async def _on_regime_context(self, _channel: str, message: str) -> None:
        try:
            payload = json.loads(message)
        except json.JSONDecodeError as exc:
            logger.warning("regime_context_decode_failed", extra={"error": str(exc)})
            return
        self.apply_regime_context(payload)

    def apply_regime_context(self, payload: Mapping[str, Any]) -> None:
        """Apply a Quant-I ``regime_context.v1`` payload.

        The Quant-I schema isn't shipped yet; we accept any dict and copy
        out fields we recognize. The optional ``allocation_overrides``
        block is wired into the dispatcher.
        """
        self._regime_context = dict(payload)
        # Promote fields onto the active regime if present.
        for key in ("trend", "vol_level", "trajectory", "term_structure"):
            if key in payload:
                if self._regime is None:
                    self._regime = {}
                self._regime[key] = payload[key]
        # Allocation overrides may pause sleeves.
        overrides = payload.get("allocation_overrides", {})
        if isinstance(overrides, Mapping):
            self._sleeve_overrides = {str(k): float(v) for k, v in overrides.items()}
            for sid, alloc in self._sleeve_overrides.items():
                status = "paused" if alloc <= 0.0 else "active"
                self.dispatcher.set_sleeve_status(sid, status)

    async def _on_signal_research_finding(self, _channel: str, message: str) -> None:
        try:
            payload = json.loads(message)
        except json.JSONDecodeError as exc:
            logger.warning("signal_research_decode_failed", extra={"error": str(exc)})
            return
        self.apply_signal_research_finding(payload)

    def apply_signal_research_finding(self, payload: Mapping[str, Any]) -> None:
        """Track tier label per strategy (Quant-H output).

        Quant-H emits one finding per ``strategy_id`` with a
        ``confidence_tier`` field ``TIER_1``..``TIER_4`` (see
        ``signal_research_finding.v1.json``). When a finding lands at
        ``TIER_4`` we pause the owning sleeve so the dispatcher stops
        emitting candidates from a degraded research line.

        Wave-4 F-J-02 fix: previously read ``signal_id`` and ``tier`` —
        neither field exists on the v1 schema. The bug silently dropped
        every finding, leaving the TIER_4 sleeve-pause path dead.
        """
        strategy_id = str(payload.get("strategy_id", ""))
        confidence_tier = str(payload.get("confidence_tier", ""))
        sleeve_id = str(payload.get("sleeve_id", ""))
        if not strategy_id or not confidence_tier:
            return
        self._signal_research_findings[strategy_id] = confidence_tier
        # Lock-12 / Quant-H contract: TIER_4 → pause the owning sleeve.
        if confidence_tier == "TIER_4" and sleeve_id:
            self.dispatcher.set_sleeve_status(sleeve_id, "paused")

    async def _on_allocation_update(self, _channel: str, message: str) -> None:
        try:
            payload = json.loads(message)
        except json.JSONDecodeError as exc:
            logger.warning("allocation_decode_failed", extra={"error": str(exc)})
            return
        self.apply_allocation_update(payload)

    def apply_allocation_update(self, payload: Mapping[str, Any]) -> None:
        """Refresh AUM + sleeve status from an ``allocation_update``."""
        with contextlib.suppress(TypeError, ValueError):
            self._aum = float(payload.get("total_capital", self._aum))
        for entry in payload.get("allocations", []):
            sid = str(entry.get("sleeve_id", ""))
            if not sid:
                continue
            status = str(entry.get("status", "active"))
            if status in {"active", "paused", "retired"}:
                self.dispatcher.set_sleeve_status(sid, status)

    async def _on_signal_library(self, _channel: str, message: str) -> None:
        try:
            payload = json.loads(message)
        except json.JSONDecodeError:
            return
        # Pause/retire on signal library updates (mirrors Risk pattern).
        action = str(payload.get("action", ""))
        sleeve_id = str(payload.get("sleeve_id", ""))
        if not sleeve_id:
            return
        if action == "retire":
            self.dispatcher.set_sleeve_status(sleeve_id, "retired")
        elif action == "pause":
            self.dispatcher.set_sleeve_status(sleeve_id, "paused")
        elif action == "resume":
            self.dispatcher.set_sleeve_status(sleeve_id, "active")

    # ------------------------------------------------------------------
    # Scan + emit
    # ------------------------------------------------------------------

    def build_market_state(
        self,
        as_of: datetime.datetime,
        universe: tuple[str, ...] | None = None,
    ) -> MarketState | None:
        """Build a :class:`MarketState` from the current regime cache.

        Returns ``None`` when regime data is missing and
        :pyattr:`HypothesisSettings.regime_required` is True.
        """
        if self._regime is None and self.hypothesis_settings.regime_required:
            return None
        regime_payload = self._regime or {}
        bands = RegimeBands.from_regime_update(regime_payload)
        return MarketState(
            as_of=as_of,
            universe=universe or self._universe,
            regime=bands,
            aum=self._aum,
            features={},
            sleeve_overrides=dict(self._sleeve_overrides),
        )

    def regime_snapshot(self) -> RegimeSnapshot:
        """Render the per-batch regime snapshot."""
        r = self._regime or {}
        return RegimeSnapshot(
            vol_level=str(r.get("vol_level", "normal")),
            term_structure=str(r.get("term_structure", "flat")),
            trajectory=str(r.get("trajectory", "stable")),
            trend=str(r.get("trend", "neutral")),
            state_hmm=int(r.get("state_hmm", 1)),
            confidence=float(r.get("confidence", 0.5)),
            death_cross=bool(r["death_cross"]) if "death_cross" in r else None,
            vix_elevated=bool(r["vix_elevated"]) if "vix_elevated" in r else None,
        )

    def compose_batch(
        self,
        candidates: list[Candidate],
        scan_run_id: uuid.UUID,
        trace_id: uuid.UUID,
        as_of: datetime.datetime | None = None,
    ) -> CandidateBatch:
        """Render the v2 ``candidate_signal_batch`` envelope."""
        if as_of is None:
            as_of = datetime.datetime.now(UTC)
        return CandidateBatch(
            trace_id=trace_id,
            schema_version=2,
            emitted_at=as_of,
            scan_date=as_of.date(),
            scan_run_id=scan_run_id,
            regime_snapshot=self.regime_snapshot(),
            candidates=candidates,
            total_candidates=len(candidates),
        )

    async def run_scan_once(
        self,
        as_of: datetime.datetime | None = None,
        trace_id: uuid.UUID | None = None,
    ) -> CandidateBatch | None:
        """Execute one scan cycle: dispatch, persist, publish.

        Returns the composed batch, or ``None`` if the scan was skipped
        (no regime, no applicable sleeves, or empty candidate list).
        """
        as_of = as_of or datetime.datetime.now(UTC)
        trace_id = trace_id or uuid.uuid4()
        scan_run_id = uuid.uuid4()

        with _tracer.start_as_current_span("hypothesis.run_scan_once") as span:
            span.set_attribute("trace_id", str(trace_id))
            span.set_attribute("scan_run_id", str(scan_run_id))

            state = self.build_market_state(as_of=as_of)
            if state is None:
                self.log.info("scan_skipped_no_regime")
                return None

            candidates, requests = self.dispatcher.dispatch(state)
            span.set_attribute("candidate_count", len(candidates))

            if not candidates:
                self.log.info("scan_no_candidates", regime=str(state.regime))
                return None

            # Truncate to the global ceiling.
            cap = self.hypothesis_settings.candidate_batch_size_max
            if len(candidates) > cap:
                logger.warning(
                    "candidate_batch_truncated",
                    extra={"emitted": len(candidates), "max": cap},
                )
                candidates = candidates[:cap]

            batch = self.compose_batch(
                candidates=candidates,
                scan_run_id=scan_run_id,
                trace_id=trace_id,
                as_of=as_of,
            )

            # Persist every candidate first — durable audit before publish.
            await self._persist_candidates(batch, scan_run_id, trace_id, as_of)

            # Publish the batch (durable outbox + Redis pub/sub).
            await self._publish_batch(batch, trace_id)

            # Optionally publish research requests.
            if self.hypothesis_settings.emit_research_requests and requests:
                await self._publish_research_requests(requests, trace_id, as_of)

            return batch

    # ------------------------------------------------------------------
    # Persistence + publish helpers
    # ------------------------------------------------------------------

    async def _persist_candidates(
        self,
        batch: CandidateBatch,
        scan_run_id: uuid.UUID,
        trace_id: uuid.UUID,
        as_of: datetime.datetime,
    ) -> None:
        """Persist every candidate in *batch* with ON CONFLICT DO NOTHING."""
        if self._pg_pool is None:
            logger.warning("candidate_persist_skipped_no_pool")
            return
        for cand in batch.candidates:
            record = CandidateRecord(
                trade_id=cand.trade_id,
                scan_run_id=scan_run_id,
                candidate=cand,
                regime=batch.regime_snapshot,
                trace_id=trace_id,
                scanned_at=as_of,
                schema_version=int(batch.schema_version),
            )
            try:
                await insert_candidate(self._pg_pool, record)
            except Exception as exc:
                logger.error(
                    "candidate_persist_failed",
                    extra={
                        "trade_id": str(cand.trade_id),
                        "sleeve_id": cand.sleeve_id,
                        "error": str(exc),
                    },
                )
                if self.hypothesis_settings.outbox_publish_required:
                    raise

    async def _publish_batch(
        self,
        batch: CandidateBatch,
        trace_id: uuid.UUID,
    ) -> None:
        """Publish the v2 batch durably to Risk, then push to Redis."""
        wire = batch.to_wire()
        dedup_key = f"candidate_batch|{batch.scan_run_id}"
        if self._outbox is None:
            logger.warning("batch_publish_skipped_no_outbox")
            return
        try:
            # Wave-4 F-J-03 fix: SchemaLoader now also registers the
            # validator under every version listed in the schema body's
            # ``schema_version.enum``, so we pass ``schema_version=2`` to
            # both validate against v2 and stamp the audit ledger row
            # with the on-the-wire payload version.
            await self._outbox.publish(
                agent_to="risk",
                message_type="candidate_signal_batch",
                payload=wire,
                trace_id=trace_id,
                schema_version=2,
                dedup_key=dedup_key,
            )
        except Exception as exc:
            logger.error("batch_outbox_publish_failed", extra={"error": str(exc)})
            if self.hypothesis_settings.outbox_publish_required:
                raise
            return

        # Best-effort Redis fan-out for the live ticker.
        try:
            await self._redis_client.publish(_CH_CANDIDATE_BATCH, wire)
        except Exception as exc:
            logger.warning("batch_redis_publish_failed", extra={"error": str(exc)})

        # Cache the candidate list for this date in Redis (Master Plan §2.8).
        try:
            await self._redis_client.set_with_ttl(
                _REDIS_CANDIDATES_KEY_FMT.format(date=batch.scan_date.isoformat()),
                json.dumps(wire),
                ttl_s=self.hypothesis_settings.candidate_redis_ttl_s,
            )
        except Exception as exc:
            logger.warning("candidate_redis_cache_failed", extra={"error": str(exc)})

    async def _publish_research_requests(
        self,
        requests: list[SleeveResearchRequest],
        trace_id: uuid.UUID,
        as_of: datetime.datetime,
    ) -> None:
        """Persist + durably publish each research request."""
        if self._outbox is None or self._pg_pool is None:
            logger.warning("research_request_publish_skipped")
            return
        for req in requests:
            request_id = uuid.uuid4()
            record = ResearchRequestRecord(
                request_id=request_id,
                trace_id=trace_id,
                request=req,
                emitted_at=as_of,
                regime=self.regime_snapshot(),
                schema_version=1,
            )
            try:
                await insert_research_request(self._pg_pool, record)
            except Exception as exc:
                logger.error(
                    "research_request_persist_failed",
                    extra={"request_id": str(request_id), "error": str(exc)},
                )
                continue
            payload: dict[str, Any] = {
                "trace_id": str(trace_id),
                "schema_version": 1,
                "request_id": str(request_id),
                "emitted_at": as_of.isoformat(),
                "sleeve_id": req.sleeve_id,
                "underlying": req.underlying,
                "scanner_finding_type": req.scanner_finding_type,
                "summary": req.summary,
                "evidence": dict(req.evidence),
                "priority": req.priority,
            }
            if req.suggested_lookbacks is not None:
                payload["suggested_lookbacks"] = list(req.suggested_lookbacks)
            if req.candidate_signal_id is not None:
                payload["candidate_signal_id"] = req.candidate_signal_id
            try:
                await self._outbox.publish(
                    agent_to="signal_research",
                    message_type="sleeve_research_request",
                    payload=payload,
                    trace_id=trace_id,
                    schema_version=1,
                    dedup_key=f"sleeve_research_request|{request_id}",
                )
            except Exception as exc:
                logger.error(
                    "research_request_outbox_publish_failed",
                    extra={"request_id": str(request_id), "error": str(exc)},
                )

    # ------------------------------------------------------------------
    # Test helpers
    # ------------------------------------------------------------------

    @property
    def regime(self) -> dict[str, Any] | None:
        return self._regime

    @property
    def aum(self) -> float:
        return self._aum

    @property
    def signal_research_findings(self) -> dict[str, str]:
        return dict(self._signal_research_findings)

    @property
    def universe(self) -> tuple[str, ...]:
        return self._universe

    def set_universe(self, universe: tuple[str, ...]) -> None:
        """Override the underlying universe (test/utility hook)."""
        self._universe = tuple(universe)

    def set_outbox_for_testing(self, outbox: OutboxClient) -> None:
        """Inject an outbox client (used by e2e tests with mocked pool)."""
        self._outbox = outbox

    def set_pool_for_testing(self, pool: asyncpg.Pool) -> None:
        """Inject an asyncpg pool (used by e2e tests with mocked pool)."""
        self._pg_pool = pool


__all__ = [
    "HypothesisAgent",
    "HypothesisSettings",
]
