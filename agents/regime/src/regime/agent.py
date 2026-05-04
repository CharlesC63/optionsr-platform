"""RegimeAgent — Wave-4 Quant-I deliverable.

Subclasses :class:`optionsr_agent.base.BaseAgent` (Master Plan v2 §2.2) and
implements the four-band regime classification loop:

1. Tick at 60s during regular trading hours, 300s off-hours (cadence
   configurable via :class:`RegimeSettings`).
2. Pull a feature snapshot from a :class:`FeatureProvider` adapter
   (Massive + Unusual Whales in production; static / mocked in tests).
3. Classify using the pure-function rubric in :mod:`regime.classifiers`.
4. Persist the snapshot to ``regime_snapshots`` (idempotent on
   ``UNIQUE(snapshot_ts, regime_label)``).
5. Write the canonical context payload to Redis ``regime:context:current`` with
   ``TTL=context_ttl_s`` so Risk + Execution stay in sync.
6. Publish ``regime_context`` durably to every downstream agent.
7. **Only on regime label flips**, additionally publish ``regime_change``
   durably so Orchestrator + Risk re-evaluate sleeve allocations.

Wave-2 supervised-task pattern (mirrors RiskAgent): every long-running
loop is wrapped in :meth:`_supervised_task` with the canonical exponential
backoff sequence ``(1, 2, 5, 10, 30)`` so a transient feed outage cannot
crash the agent.

Lock 13 outside-in: every persisted row carries a ``trace_id`` UUID that
flows into every downstream message generated from that snapshot.

Lock 15 OTEL: each major step is wrapped in a span so the audit trail
shows the classification → persist → publish chain.

Lock 16 Postgres: persistence uses asyncpg with `ON CONFLICT DO NOTHING`
on `(snapshot_ts, regime_label)` for at-most-once-side-effect semantics.

Lock 17 review-friendly: this file mirrors the structure of
``agents/risk/src/risk/agent.py`` so reviewers can diff the two with low
cognitive load.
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
from typing import Any, cast
from zoneinfo import ZoneInfo

import asyncpg  # type: ignore[import-untyped,unused-ignore]
from opentelemetry import trace
from optionsr_agent.base import BaseAgent
from optionsr_agent.config import AgentConfig
from optionsr_agent.outbox import OutboxClient
from optionsr_agent.schema_loader import SchemaLoader

from regime.classifiers import (
    RegimeFeatures,
    classify_breadth,
    classify_regime_label,
    classify_term_structure,
    classify_transition,
    classify_vol_level,
    compute_allocation_overrides,
    compute_intraday_stress,
    compute_sizing_scalar,
)
from regime.data_adapters import FeatureProvider, MassiveUnusualWhalesAdapter
from regime.hmm_classifier import HMMClassifier
from regime.policies import (
    LABEL_SEVERITY,
    ClassifierKind,
    RegimeLabel,
    RegimeSettings,
    SnapshotKind,
    TransitionKind,
)
from regime.redis_writer import (
    CONTEXT_PUBSUB_CHANNEL,
    REGIME_CONTEXT_MESSAGE_TYPE,
    RedisContextWriter,
)

logger = logging.getLogger(__name__)
_tracer = trace.get_tracer(__name__)
UTC = datetime.UTC
NY = ZoneInfo("America/New_York")

# Outbox + pub/sub fan-out -------------------------------------------------
DOWNSTREAM_AGENTS: tuple[str, ...] = (
    "hypothesis",
    "signal_research",
    "risk",
    "execution",
    "monitor",
    "orchestrator",
)
"""Default outbox fan-out set for context + change broadcasts."""

REGIME_CHANGE_MESSAGE_TYPE = "regime_change"
"""Schema key emitted on label flips."""

# Decimal-formatting helpers (string serialisation matches schema patterns).
_PRICE_FMT = "{:.2f}"
_RV_FMT = "{:.4f}"
_SLOPE_FMT = "{:.4f}"
_RETURN_FMT = "{:.6f}"
_SCALAR_FMT = "{:.2f}"
_SENTIMENT_FMT = "{:.2f}"


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _fmt(value: float | None, fmt: str) -> str | None:
    """Format *value* with *fmt* or return ``None``."""
    if value is None:
        return None
    return fmt.format(value)


def is_rth(now: datetime.datetime) -> bool:
    """Return True if *now* is within US regular trading hours.

    NYSE/CBOE RTH = 09:30-16:00 New York time, Mon-Fri. Holidays are not
    considered (the agent ticks off-hours cadence on holidays without
    breaking; the slower cadence is the conservative default).

    Args:
        now: Aware datetime in any timezone.

    Returns:
        True if *now* is during RTH.
    """
    ny = now.astimezone(NY)
    if ny.weekday() >= 5:  # Sat/Sun
        return False
    minutes = ny.hour * 60 + ny.minute
    return 9 * 60 + 30 <= minutes < 16 * 60


def snapshot_kind_for(now: datetime.datetime) -> SnapshotKind:
    """Return the snapshot cadence kind for *now*."""
    return SnapshotKind.rth_minute if is_rth(now) else SnapshotKind.off_hours_5min


# ---------------------------------------------------------------------------
# Agent
# ---------------------------------------------------------------------------


class RegimeAgent(BaseAgent):
    """OptionsR Regime Agent.

    Args:
        config: Standard :class:`AgentConfig` (``agent_name`` should be
            ``"regime"``).
        regime_settings: Optional explicit :class:`RegimeSettings`. If
            ``None``, settings are loaded from the environment.
        feature_provider: Optional injected :class:`FeatureProvider`. If
            ``None``, the production :class:`MassiveUnusualWhalesAdapter`
            is constructed.
        pg_pool: Optional pre-built asyncpg pool (used by tests).
    """

    _BACKOFF_SEQUENCE: tuple[float, ...] = (1.0, 2.0, 5.0, 10.0, 30.0)

    def __init__(
        self,
        config: AgentConfig,
        regime_settings: RegimeSettings | None = None,
        feature_provider: FeatureProvider | None = None,
        pg_pool: asyncpg.Pool | None = None,
        hmm_classifier: HMMClassifier | None = None,
    ) -> None:
        super().__init__(config)
        self.settings = regime_settings or RegimeSettings()
        self._feature_provider: FeatureProvider = feature_provider or MassiveUnusualWhalesAdapter()
        self._pg_pool_override: asyncpg.Pool | None = pg_pool
        self._pg_pool: asyncpg.Pool | None = None
        self._hmm_classifier: HMMClassifier | None = hmm_classifier
        self._outbox: OutboxClient | None = None
        self._schema_loader = SchemaLoader()
        self._context_writer = RedisContextWriter(
            schema_loader=self._schema_loader,
            ttl_s=self.settings.context_ttl_s,
        )

        # In-memory state -------------------------------------------------
        self._prior_label: RegimeLabel | None = None
        self._last_snapshot_ts: datetime.datetime | None = None

        # Supervisor task counters
        self._task_failure_counts: dict[str, int] = defaultdict(int)
        self._stop = asyncio.Event()

    # ------------------------------------------------------------------
    # Lifecycle
    # ------------------------------------------------------------------

    async def _startup(self) -> None:
        """Open the asyncpg pool and outbox client."""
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
        # F-I-02: hydrate the in-memory ``_prior_label`` from the most
        # recent regime_snapshots row so a restart that lands on the
        # same regime label does NOT spuriously emit a regime_change,
        # and a restart that lands on a *different* label DOES emit
        # the change as if no restart had happened.
        await self._hydrate_prior_label()
        self.log.info(
            "regime_agent_startup_complete",
            prior_label=(self._prior_label.value if self._prior_label is not None else None),
        )

    async def _hydrate_prior_label(self) -> None:
        """Read the latest persisted snapshot and seed ``_prior_label``.

        Wave-4 F-I-02: without this, the agent always boots with
        ``_prior_label=None``, so the first tick after a restart never
        emits ``regime_change`` even when the label has flipped relative
        to the last persisted snapshot. This breaks the contract that
        Orchestrator sees every regime transition.
        """
        if self._pg_pool is None:
            return
        try:
            async with self._pg_pool.acquire() as conn:  # type: ignore[no-untyped-call]
                row = await conn.fetchrow(
                    "SELECT regime_label FROM regime_snapshots ORDER BY snapshot_ts DESC LIMIT 1"
                )
        except Exception as exc:
            # A hydration miss is non-fatal: the agent will simply not
            # emit the very first regime_change after restart. We log
            # so ops can see when this happens.
            self.log.warning(
                "regime_prior_label_hydrate_failed",
                error=str(exc),
            )
            return
        if row is None:
            return
        try:
            self._prior_label = RegimeLabel(row["regime_label"])
        except (KeyError, ValueError) as exc:
            self.log.warning(
                "regime_prior_label_hydrate_invalid",
                stored_value=row.get("regime_label"),
                error=str(exc),
            )
            self._prior_label = None

    async def _shutdown(self) -> None:
        """Stop tasks and close the pool."""
        self._stop.set()
        if self._pg_pool is not None and self._pg_pool_override is None:
            await self._pg_pool.close()  # type: ignore[no-untyped-call,unused-ignore]

    # ------------------------------------------------------------------
    # Supervisor pattern (Wave-2 F-01) — copy of RiskAgent semantics
    # ------------------------------------------------------------------

    async def _supervised_task(
        self,
        name: str,
        coro_factory: Callable[[], Awaitable[None]],
        stop_event: asyncio.Event,
    ) -> None:
        """Run *coro_factory* with exponential-backoff restart on failure."""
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
        """Spawn the supervised tick loop and run until cancelled."""
        await self._startup()

        task_specs: list[tuple[str, Callable[[], Awaitable[None]]]] = [
            ("regime_tick", self._tick_loop),
        ]
        tasks = [
            asyncio.create_task(
                self._supervised_task(name, factory, self._stop),
                name=f"regime:{name}",
            )
            for name, factory in task_specs
        ]

        try:
            await asyncio.gather(*tasks, return_exceptions=True)
        except (asyncio.CancelledError, KeyboardInterrupt):
            pass
        finally:
            self._stop.set()
            for t in tasks:
                t.cancel()
            try:
                await asyncio.wait_for(
                    asyncio.gather(*tasks, return_exceptions=True),
                    timeout=5.0,
                )
            except TimeoutError:
                logger.warning("regime_agent_shutdown_timeout")
            await self._shutdown()

    async def _tick_loop(self) -> None:
        """Tick loop: classify on cadence and emit context + changes."""
        while not self._stop.is_set():
            now = datetime.datetime.now(tz=UTC)
            interval = (
                self.settings.rth_tick_interval_s
                if is_rth(now)
                else self.settings.off_hours_tick_interval_s
            )
            try:
                await self.classify_and_emit(now=now)
            except Exception as exc:
                # Log + reraise — supervisor will restart with backoff.
                self.log.error("regime_tick_failed", error=str(exc))
                raise

            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(self._stop.wait(), timeout=interval)

    # ------------------------------------------------------------------
    # Classifier dispatch
    # ------------------------------------------------------------------

    def set_hmm_classifier_for_testing(self, classifier: HMMClassifier | None) -> None:
        """Inject an :class:`HMMClassifier` for tests."""
        self._hmm_classifier = classifier

    def _dispatch_classifier(self, features: RegimeFeatures) -> RegimeLabel:
        """Route classification to rules / HMM / ensemble per settings."""
        kind = self.settings.classifier
        rules_label = classify_regime_label(features, self.settings)
        if kind is ClassifierKind.rules:
            return rules_label
        if self._hmm_classifier is None:
            self.log.warning(
                "regime_classifier_fallback_to_rules",
                reason="hmm_model_not_loaded",
                requested=kind.value,
            )
            return rules_label
        hmm_label = self._hmm_classifier.classify(features)
        if kind is ClassifierKind.hmm:
            return hmm_label
        # Ensemble: keep the more conservative (more severe) label.
        if rules_label is hmm_label:
            return rules_label
        if LABEL_SEVERITY[hmm_label.value] > LABEL_SEVERITY[rules_label.value]:
            return hmm_label
        return rules_label

    # ------------------------------------------------------------------
    # Classification + emit pipeline
    # ------------------------------------------------------------------

    async def classify_and_emit(
        self,
        *,
        now: datetime.datetime | None = None,
        features: RegimeFeatures | None = None,
    ) -> dict[str, Any]:
        """Run one full classify → persist → publish cycle.

        Args:
            now: Snapshot timestamp. Defaults to ``datetime.now(UTC)``.
            features: Optional pre-fetched feature vector. When ``None``,
                pulled from the configured :class:`FeatureProvider`.

        Returns:
            The validated regime context payload that was emitted.
        """
        now = now or datetime.datetime.now(tz=UTC)

        with _tracer.start_as_current_span("regime.classify_and_emit") as span:
            span.set_attribute("snapshot_ts", now.isoformat())

            # 1. Pull features ------------------------------------------
            if features is None:
                with _tracer.start_as_current_span("regime.fetch_features"):
                    features = await self._feature_provider.snapshot()

            # 2. Pure-function classification ---------------------------
            with _tracer.start_as_current_span("regime.classify"):
                label = self._dispatch_classifier(features)
                vol_level = classify_vol_level(features, self.settings)
                term_structure = classify_term_structure(features, self.settings)
                breadth_band = classify_breadth(features, self.settings)
                stress = compute_intraday_stress(features, label, self.settings)
                sizing_scalar = compute_sizing_scalar(label, features, self.settings)
                overrides = compute_allocation_overrides(label, self.settings)
                halt_zero_dte = (label is RegimeLabel.crisis) and (
                    self.settings.crisis_halt_zero_dte
                )
                transition = classify_transition(self._prior_label, label)
                transitioned = self._prior_label is not None and self._prior_label is not label

            span.set_attribute("regime_label", label.value)
            span.set_attribute("transitioned", transitioned)

            trace_id = uuid.uuid4()
            kind = snapshot_kind_for(now)

            # 3. Build payload -----------------------------------------
            payload = self._build_context_payload(
                trace_id=trace_id,
                snapshot_ts=now,
                snapshot_kind=kind,
                label=label,
                prior_label=self._prior_label,
                transitioned=transitioned,
                vol_level=vol_level,
                term_structure=term_structure,
                breadth_band=breadth_band,
                features=features,
                stress_is=stress.is_stressed,
                stress_reason=stress.reason,
                regime_override=stress.regime_override,
                sizing_scalar=sizing_scalar,
                halt_zero_dte=halt_zero_dte,
                overrides=overrides,
            )

            # 4. Persist snapshot -------------------------------------
            with _tracer.start_as_current_span("regime.persist_snapshot"):
                await self._persist_snapshot(payload)

            # 5. Write Redis regime:context:current --------------------
            # F-I-01: dedicated regime key, separate from Orchestrator's
            # ``context:current``.
            with _tracer.start_as_current_span("regime.write_redis_context"):
                await self._context_writer.write(self._redis_client, payload)
                await self._context_writer.publish(self._redis_client, payload)

            # 6. Outbox: regime_context to every downstream ------------
            with _tracer.start_as_current_span("regime.publish_context_outbox"):
                await self._publish_context(payload, trace_id=trace_id)

            # 7. Outbox: regime_change ONLY on flip --------------------
            if transitioned and self._prior_label is not None:
                with _tracer.start_as_current_span("regime.publish_change"):
                    await self._publish_regime_change(
                        trace_id=trace_id,
                        snapshot_ts=now,
                        prior=self._prior_label,
                        new=label,
                        transition=transition,
                        halt_zero_dte=halt_zero_dte,
                        overrides=overrides,
                        features=features,
                    )

            # 8. Roll state forward -----------------------------------
            self._prior_label = label
            self._last_snapshot_ts = now

            self.log.info(
                "regime_classified",
                label=label.value,
                transitioned=transitioned,
                trace_id=str(trace_id),
                is_stressed=stress.is_stressed,
            )

            return payload

    # ------------------------------------------------------------------
    # Payload assembly
    # ------------------------------------------------------------------

    def _build_context_payload(
        self,
        *,
        trace_id: uuid.UUID,
        snapshot_ts: datetime.datetime,
        snapshot_kind: SnapshotKind,
        label: RegimeLabel,
        prior_label: RegimeLabel | None,
        transitioned: bool,
        vol_level: str,
        term_structure: str,
        breadth_band: str,
        features: RegimeFeatures,
        stress_is: bool,
        stress_reason: str | None,
        regime_override: str | None,
        sizing_scalar: float,
        halt_zero_dte: bool,
        overrides: dict[str, float],
    ) -> dict[str, Any]:
        """Build a ``regime_context.v1`` payload dict."""
        return {
            "trace_id": str(trace_id),
            "schema_version": 1,
            "emitted_at": datetime.datetime.now(tz=UTC).isoformat(),
            "snapshot_ts": snapshot_ts.astimezone(UTC).isoformat(),
            "snapshot_kind": snapshot_kind.value,
            "regime_label": label.value,
            "prior_regime_label": prior_label.value if prior_label else None,
            "transitioned": transitioned,
            "vol_level": vol_level,
            "term_structure": term_structure,
            "breadth_band": breadth_band,
            "vix_spot": _fmt(features.vix_spot, _PRICE_FMT),
            "vvix_spot": _fmt(features.vvix_spot, _PRICE_FMT),
            "es_level": _fmt(features.es_level, _PRICE_FMT),
            "vix_term_slope": _fmt(features.vix_term_slope, _SLOPE_FMT),
            "breadth_ratio": _fmt(features.breadth_ratio, _PRICE_FMT),
            "rv_20d": _fmt(features.rv_20d, _RV_FMT),
            "rv_60d": _fmt(features.rv_60d, _RV_FMT),
            "spx_1min_return": _fmt(features.spx_1min_return, _RETURN_FMT),
            "news_sentiment": _fmt(features.news_sentiment, _SENTIMENT_FMT),
            "is_stressed_intraday": stress_is,
            "regime_override": regime_override,
            "effective_sizing_scalar": _SCALAR_FMT.format(sizing_scalar),
            "halt_zero_dte": halt_zero_dte,
            "allocation_overrides": {k: _SCALAR_FMT.format(v) for k, v in overrides.items()},
            "stress_reason": stress_reason,
        }

    def _build_change_payload(
        self,
        *,
        trace_id: uuid.UUID,
        snapshot_ts: datetime.datetime,
        prior: RegimeLabel,
        new: RegimeLabel,
        transition: TransitionKind,
        halt_zero_dte: bool,
        overrides: dict[str, float],
        features: RegimeFeatures,
    ) -> dict[str, Any]:
        """Build a ``regime_change.v1`` payload dict."""
        reason = (
            f"{transition.value}: {prior.value} -> {new.value} "
            f"@ {snapshot_ts.astimezone(UTC).isoformat()}"
        )
        return {
            "trace_id": str(trace_id),
            "schema_version": 1,
            "emitted_at": datetime.datetime.now(tz=UTC).isoformat(),
            "snapshot_ts": snapshot_ts.astimezone(UTC).isoformat(),
            "prior_regime_label": prior.value,
            "new_regime_label": new.value,
            "transition_kind": transition.value,
            "vix_spot": _fmt(features.vix_spot, _PRICE_FMT),
            "vvix_spot": _fmt(features.vvix_spot, _PRICE_FMT),
            "vix_term_slope": _fmt(features.vix_term_slope, _SLOPE_FMT),
            "breadth_ratio": _fmt(features.breadth_ratio, _PRICE_FMT),
            "halt_zero_dte": halt_zero_dte,
            "allocation_overrides": {k: _SCALAR_FMT.format(v) for k, v in overrides.items()},
            "reason": reason,
        }

    # ------------------------------------------------------------------
    # Persistence
    # ------------------------------------------------------------------

    async def _persist_snapshot(self, payload: dict[str, Any]) -> None:
        """Insert a regime_snapshots row idempotently.

        Uses ``ON CONFLICT (snapshot_ts, regime_label) DO NOTHING`` so a
        replayed tick at the same timestamp + label is a no-op. A flip at
        the same timestamp (different label) is allowed.
        """
        if self._pg_pool is None:
            return

        sql = """
        INSERT INTO regime_snapshots (
            snapshot_ts, snapshot_kind, regime_label, prior_regime_label,
            transitioned, vix_spot, vvix_spot, es_level, vix_term_slope,
            breadth_ratio, rv_20d, rv_60d, spx_1min_return, news_sentiment,
            vol_level, term_structure, breadth_band,
            is_stressed_intraday, regime_override, effective_sizing_scalar,
            halt_zero_dte, allocation_overrides, trace_id, schema_version,
            payload_json
        )
        VALUES (
            $1, $2, $3, $4,
            $5, $6, $7, $8, $9,
            $10, $11, $12, $13, $14,
            $15, $16, $17,
            $18, $19, $20,
            $21, $22, $23, $24,
            $25
        )
        ON CONFLICT (snapshot_ts, regime_label) DO NOTHING
        """

        snapshot_ts = datetime.datetime.fromisoformat(payload["snapshot_ts"])
        params: tuple[Any, ...] = (
            snapshot_ts,
            payload["snapshot_kind"],
            payload["regime_label"],
            payload.get("prior_regime_label"),
            payload.get("transitioned", False),
            payload.get("vix_spot"),
            payload.get("vvix_spot"),
            payload.get("es_level"),
            payload.get("vix_term_slope"),
            payload.get("breadth_ratio"),
            payload.get("rv_20d"),
            payload.get("rv_60d"),
            payload.get("spx_1min_return"),
            payload.get("news_sentiment"),
            payload["vol_level"],
            payload["term_structure"],
            payload["breadth_band"],
            payload["is_stressed_intraday"],
            payload.get("regime_override"),
            payload["effective_sizing_scalar"],
            payload["halt_zero_dte"],
            json.dumps(payload["allocation_overrides"]),
            payload["trace_id"],
            payload["schema_version"],
            json.dumps(payload),
        )

        try:
            async with self._pg_pool.acquire() as conn:  # type: ignore[no-untyped-call]  # type: ignore[no-untyped-call,unused-ignore]
                await conn.execute(sql, *params)
        except Exception as exc:
            self.log.warning(
                "regime_snapshots_insert_failed",
                error=str(exc),
                trace_id=payload["trace_id"],
            )

    # ------------------------------------------------------------------
    # Outbox + pub/sub
    # ------------------------------------------------------------------

    async def _publish_context(
        self,
        payload: dict[str, Any],
        *,
        trace_id: uuid.UUID,
    ) -> None:
        """Fan-out the regime_context payload via the outbox."""
        if self._outbox is None:
            return
        snapshot_ts = payload["snapshot_ts"]
        for agent in DOWNSTREAM_AGENTS:
            dedup = f"regime_context:{snapshot_ts}:{agent}"
            try:
                await self._outbox.publish(
                    agent_to=agent,
                    message_type=REGIME_CONTEXT_MESSAGE_TYPE,
                    payload=payload,
                    trace_id=trace_id,
                    dedup_key=dedup,
                )
            except Exception as exc:
                self.log.warning(
                    "regime_context_publish_failed",
                    agent=agent,
                    error=str(exc),
                    trace_id=str(trace_id),
                )

    async def _publish_regime_change(
        self,
        *,
        trace_id: uuid.UUID,
        snapshot_ts: datetime.datetime,
        prior: RegimeLabel,
        new: RegimeLabel,
        transition: TransitionKind,
        halt_zero_dte: bool,
        overrides: dict[str, float],
        features: RegimeFeatures,
    ) -> None:
        """Emit ``regime_change`` durably + on the pub/sub channel."""
        change_payload = self._build_change_payload(
            trace_id=trace_id,
            snapshot_ts=snapshot_ts,
            prior=prior,
            new=new,
            transition=transition,
            halt_zero_dte=halt_zero_dte,
            overrides=overrides,
            features=features,
        )

        if self._outbox is not None:
            for agent in DOWNSTREAM_AGENTS:
                dedup = (
                    f"regime_change:{snapshot_ts.astimezone(UTC).isoformat()}:{new.value}:{agent}"
                )
                try:
                    await self._outbox.publish(
                        agent_to=agent,
                        message_type=REGIME_CHANGE_MESSAGE_TYPE,
                        payload=change_payload,
                        trace_id=trace_id,
                        dedup_key=dedup,
                    )
                except Exception as exc:
                    self.log.warning(
                        "regime_change_publish_failed",
                        agent=agent,
                        error=str(exc),
                        trace_id=str(trace_id),
                    )

        # Pub/sub fan-out — best-effort, agents can poll regime:context:current.
        try:
            await self._redis_client.publish(
                "events.regime",
                change_payload,
            )
        except Exception as exc:
            self.log.warning(
                "regime_change_pubsub_failed",
                error=str(exc),
                trace_id=str(trace_id),
            )

    # ------------------------------------------------------------------
    # Read-only accessors / test injection
    # ------------------------------------------------------------------

    @property
    def prior_label(self) -> RegimeLabel | None:
        """The regime label observed on the previous tick."""
        return self._prior_label

    @property
    def last_snapshot_ts(self) -> datetime.datetime | None:
        """Timestamp of the most recent successful tick."""
        return self._last_snapshot_ts

    def set_outbox_for_testing(self, outbox: OutboxClient) -> None:
        """Inject an outbox client (e2e tests with mocked pool)."""
        self._outbox = outbox

    def set_pool_for_testing(self, pool: asyncpg.Pool) -> None:
        """Inject an asyncpg pool (e2e tests with mocked pool)."""
        self._pg_pool = pool

    def set_feature_provider_for_testing(self, provider: FeatureProvider) -> None:
        """Inject a feature provider (e2e tests)."""
        self._feature_provider = provider

    def set_prior_label_for_testing(self, label: RegimeLabel | None) -> None:
        """Override the agent's prior-label memory (used by transition tests)."""
        self._prior_label = label


__all__ = [
    "CONTEXT_PUBSUB_CHANNEL",
    "DOWNSTREAM_AGENTS",
    "REGIME_CHANGE_MESSAGE_TYPE",
    "RegimeAgent",
    "is_rth",
    "snapshot_kind_for",
]


# Avoid mypy "unused" complaint when all branches resolve typed.
_ = cast
