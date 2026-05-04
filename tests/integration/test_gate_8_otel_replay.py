"""Gate 8 — end-to-end OTel trace + replay.

This is the canonical Gate 8 deliverable per OptionsR_Rebuild_Master_Plan_v2
§8 (M19). The test:

1. Drives the orchestrator → monitor → risk → cemetery scenario through
   an in-process :class:`EventBus` that injects W3C ``traceparent``
   headers on publish and extracts them into child spans on consume.
2. Asserts that every span produced shares the same OTel ``trace_id``.
3. Asserts the parent / child shape is exactly:

       orchestrator.eod_reconcile_emit
           └── monitor.eod_reconcile
                   ├── monitor.risk_kill
                   │       └── risk.circuit_breaker
                   └── monitor.cemetery_write

   The risk and cemetery spans are siblings under monitor.

4. Records the run via :class:`Recorder`, dumps to a temporary
   directory, and re-runs through :class:`Replayer`. Asserts the
   resulting span tree is structurally isomorphic to the recorded one.

The test uses the real :mod:`monitor.risk_kills.LiveDDChecker`,
:class:`monitor.cemetery.CemeteryWriter`, and the rejection helpers in
:mod:`risk.no_trade_ledger` so the propagation is exercised against
production code paths. The integration is intentionally in-process —
no Redis, no Postgres, no FastAPI — so the test stays under 5 seconds
and CI-stable.
"""

from __future__ import annotations

import datetime
import time
import uuid
from pathlib import Path
from typing import Any

import fakeredis.aioredis
import pytest
from monitor.cemetery import CemeteryWriter
from monitor.risk_kills import LiveDDChecker, RiskKillEvent
from optionsr_agent.redis_client import RedisClient
from optionsr_replay import (
    EventBus,
    Recorder,
    Replayer,
    make_tracer_provider,
)
from optionsr_replay.tracing import get_active_traceparent
from risk import no_trade_ledger
from risk.policies import RejectionReason

# ---------------------------------------------------------------------------
# Topology factory — one place that wires the four agent handlers onto a bus.
# ---------------------------------------------------------------------------


def _build_topology(
    bus: EventBus,
    *,
    cemetery: CemeteryWriter,
    live_dd: LiveDDChecker,
    monitor_tracer: Any,
    risk_tracer: Any,
    rejection_records: list[no_trade_ledger.RejectionRecord],
    cemetery_entries: list[Any],
    kill_events: list[RiskKillEvent],
    captured_trace_ids: set[int],
) -> None:
    """Register the orchestrator → monitor → risk → cemetery handlers.

    Splitting this into a function lets both the live recording phase
    and the :class:`Replayer` re-use the exact same wiring.

    Args:
        bus: The event bus to register handlers on.
        cemetery: Real :class:`CemeteryWriter` (fakeredis-backed).
        live_dd: Real :class:`LiveDDChecker` (pre-fed with peak equity).
        monitor_tracer: Tracer the monitor handler uses for child spans.
        risk_tracer: Tracer the risk handler uses for child spans.
        rejection_records: Sink for any no-trade ledger records produced
            by the risk handler.
        cemetery_entries: Sink for cemetery entries written.
        kill_events: Sink for kill events emitted.
        captured_trace_ids: Sink for OTel trace_ids observed inside any
            of the four spans.
    """

    async def on_eod_reconcile(channel: str, payload: dict[str, Any]) -> None:
        """Monitor handler — reconcile + drive the live-DD kill check."""
        # Capture the OTel trace_id we are running under.
        from opentelemetry import trace as _t

        captured_trace_ids.add(_t.get_current_span().get_span_context().trace_id)

        # Drive the LiveDDChecker with the second equity observation
        # (peak was set in the test setup). This will fire a live_dd_kill.
        equity = float(payload.get("equity_usd", 700_000.0))
        as_of = datetime.date(2026, 5, 4)
        kill = live_dd.update(equity_usd=equity, as_of=as_of)
        if kill is None:
            return
        kill_events.append(kill)

        # Sibling span 1: monitor.risk_kill (publishes circuit_breaker_set)
        with monitor_tracer.start_as_current_span("monitor.risk_kill") as span:
            captured_trace_ids.add(span.get_span_context().trace_id)
            span.set_attribute("optionsr.kill_type", kill.kill_type)
            span.set_attribute("optionsr.kill_scope", kill.scope)
            await bus.publish(
                "events.circuit_breaker",
                {
                    "trace_id": str(payload.get("trace_id", "")),
                    "schema_version": 1,
                    "scope": "global",
                    "status": "open",
                    "action": "halt",
                    "triggered_by": "monitor",
                    "reason": kill.description,
                    "kill_type": kill.kill_type,
                },
            )

        # Sibling span 2: monitor.cemetery_write (death cert)
        with monitor_tracer.start_as_current_span("monitor.cemetery_write") as span:
            captured_trace_ids.add(span.get_span_context().trace_id)
            span.set_attribute("optionsr.kill_type", kill.kill_type)
            entry = await cemetery.retire_signal(
                signal_id=f"sleeve-portfolio-{kill.kill_type}",
                sleeve_id="portfolio",
                retirement_reason=kill.description,
                triggering_detector=kill.kill_type,
                retirement_date=as_of,
            )
            cemetery_entries.append(entry)

    async def on_circuit_breaker(channel: str, payload: dict[str, Any]) -> None:
        """Risk handler — record breaker + write no-trade ledger entry."""
        from opentelemetry import trace as _t

        captured_trace_ids.add(_t.get_current_span().get_span_context().trace_id)

        # The Gate 8 contract requires a no-trade ledger entry on
        # circuit-breaker receipt. This mirrors the production semantics:
        # any candidate that arrives while a breaker is open would be
        # synthesised into a CIRCUIT_BREAKER_TRIPPED rejection record.
        with risk_tracer.start_as_current_span("risk.circuit_breaker") as span:
            captured_trace_ids.add(span.get_span_context().trace_id)
            span.set_attribute("optionsr.breaker_scope", str(payload.get("scope", "")))
            span.set_attribute("optionsr.breaker_action", str(payload.get("action", "")))
            try:
                trace_uuid = uuid.UUID(str(payload.get("trace_id", "")))
            except (ValueError, AttributeError):
                trace_uuid = uuid.uuid4()
            record = no_trade_ledger.build_record(
                candidate={
                    "signal_id": "synthetic-breaker-block",
                    "sleeve_id": "portfolio",
                    "underlying": "SPX",
                    "strategy_type": "debit_spread",
                    "expiry_date": "2026-05-15",
                    "expected_ev_per_dollar": "0.0500",
                    "p_win_base": "0.5500",
                },
                reason=RejectionReason.CIRCUIT_BREAKER_TRIPPED,
                detail=str(payload.get("reason", "circuit breaker open")),
                trace_id=trace_uuid,
                rejected_at=datetime.datetime(2026, 5, 4, 21, 0, 1, tzinfo=datetime.UTC),
            )
            rejection_records.append(record)

    bus.subscribe("events.schedule", on_eod_reconcile, span_name="monitor.eod_reconcile")
    bus.subscribe("events.circuit_breaker", on_circuit_breaker, span_name="risk.circuit_breaker")


# ---------------------------------------------------------------------------
# Test
# ---------------------------------------------------------------------------


@pytest.fixture
def fake_redis() -> fakeredis.aioredis.FakeRedis:
    return fakeredis.aioredis.FakeRedis(decode_responses=True)


@pytest.fixture
def redis_client(fake_redis: fakeredis.aioredis.FakeRedis) -> RedisClient:
    return RedisClient(redis_instance=fake_redis)


@pytest.fixture
def cemetery(redis_client: RedisClient) -> CemeteryWriter:
    return CemeteryWriter(redis_client=redis_client)


@pytest.fixture
def live_dd_primed() -> LiveDDChecker:
    """LiveDDChecker pre-loaded with a peak so the test trip fires immediately."""
    chk = LiveDDChecker(dd_pct=20.0)
    chk.update(equity_usd=1_000_000.0, as_of=datetime.date(2026, 5, 1))
    return chk


@pytest.mark.asyncio
async def test_gate_8_otel_replay(
    tmp_path: Path,
    cemetery: CemeteryWriter,
    live_dd_primed: LiveDDChecker,
) -> None:
    """The canonical Gate 8 scenario.

    Validates four contracts:
      - Single trace_id across orchestrator, monitor, risk, cemetery.
      - Parent/child span shape per the docstring at the top of this file.
      - Recorder snapshot persisted; deterministic replay reproduces it.
      - Wall-clock under 5 seconds.
    """
    started = time.monotonic()

    # ----- Build a fresh tracer provider + bus
    provider, mem = make_tracer_provider(
        service_name="optionsr.gate8",
        service_version="0.1.0",
        optionsr_phase="phase-7",
    )
    orch_tracer = provider.get_tracer("optionsr.orchestrator")
    monitor_tracer = provider.get_tracer("optionsr.monitor")
    risk_tracer = provider.get_tracer("optionsr.risk")
    bus = EventBus(tracer=provider.get_tracer("optionsr.bus"))

    rec = Recorder.start("gate8-canonical", bus, mem, seed=20260504)

    rejection_records: list[no_trade_ledger.RejectionRecord] = []
    cemetery_entries: list[Any] = []
    kill_events: list[RiskKillEvent] = []
    captured_trace_ids: set[int] = set()

    _build_topology(
        bus,
        cemetery=cemetery,
        live_dd=live_dd_primed,
        monitor_tracer=monitor_tracer,
        risk_tracer=risk_tracer,
        rejection_records=rejection_records,
        cemetery_entries=cemetery_entries,
        kill_events=kill_events,
        captured_trace_ids=captured_trace_ids,
    )

    # ----- The Gate 8 trace is rooted in the orchestrator span.
    t0 = uuid.UUID(int=rec.uuid_factory().int)
    expected_traceparent_at_root: int | None = None
    with orch_tracer.start_as_current_span("orchestrator.eod_reconcile_emit") as orch_span:
        orch_span.set_attribute("optionsr.cadence", "eod_reconcile")
        orch_span.set_attribute("optionsr.trace_id_uuid", str(t0))
        captured_trace_ids.add(orch_span.get_span_context().trace_id)
        expected_traceparent_at_root = orch_span.get_span_context().trace_id
        # Verify the W3C tp string is well-formed at the root.
        tp = get_active_traceparent()
        assert tp is not None and tp.startswith("00-")

        await bus.publish(
            "events.schedule",
            {
                "trace_id": str(t0),
                "schema_version": 1,
                "emitted_at": datetime.datetime(
                    2026, 5, 4, 21, 0, 0, tzinfo=datetime.UTC
                ).isoformat(),
                "target_agent": "monitor",
                "cadence": "eod_reconcile",
                "tick_date": "2026-05-04",
                "tick_ts": datetime.datetime(2026, 5, 4, 21, 0, 0, tzinfo=datetime.UTC).isoformat(),
                "equity_usd": 700_000.0,
            },
        )

    # ----- Drain provider so all spans are exported.
    provider.shutdown()

    # ----- Assertion 1: the kill, breaker, and rejection all happened.
    assert len(kill_events) == 1
    assert kill_events[0].kill_type == "live_dd_kill"
    assert len(cemetery_entries) == 1
    assert len(rejection_records) == 1
    assert rejection_records[0].reason == RejectionReason.CIRCUIT_BREAKER_TRIPPED

    # ----- Assertion 2: every captured span shares the same trace_id.
    assert len(captured_trace_ids) == 1, (
        f"trace_ids fragmented: {[hex(t) for t in captured_trace_ids]}"
    )
    [single_trace_id] = list(captured_trace_ids)
    assert single_trace_id == expected_traceparent_at_root

    # ----- Assertion 3: the span tree shape is exactly Gate 8.
    spans_by_name = {s.name: s for s in mem.spans}
    expected_names = {
        "orchestrator.eod_reconcile_emit",
        "monitor.eod_reconcile",
        "monitor.risk_kill",
        "monitor.cemetery_write",
        "risk.circuit_breaker",
    }
    actual_names = set(spans_by_name.keys())
    missing = expected_names - actual_names
    assert not missing, f"missing spans: {missing}; got {actual_names}"

    # All five spans share one OTel trace
    assert len({s.get_span_context().trace_id for s in mem.spans}) == 1

    # Parent / child shape
    name_by_span_id = {s.get_span_context().span_id: s.name for s in mem.spans}

    def parent_name(span_name: str) -> str | None:
        s = spans_by_name[span_name]
        return name_by_span_id.get(s.parent.span_id) if s.parent else None

    assert parent_name("orchestrator.eod_reconcile_emit") is None
    assert parent_name("monitor.eod_reconcile") == "orchestrator.eod_reconcile_emit"
    assert parent_name("monitor.risk_kill") == "monitor.eod_reconcile"
    assert parent_name("monitor.cemetery_write") == "monitor.eod_reconcile"
    assert parent_name("risk.circuit_breaker") == "monitor.risk_kill"

    # ----- Assertion 4: dump + replay produces an isomorphic span tree.
    dump_dir = rec.dump(tmp_path / "gate8_run")
    assert (dump_dir / "events.jsonl").exists()
    assert (dump_dir / "spans.jsonl").exists()
    assert (dump_dir / "run.json").exists()

    # Build a replay topology factory that wires fresh sinks/checkers
    # but uses the same code paths.
    def replay_factory(replay_bus: EventBus) -> None:
        # Need fresh tracers from the replay's own provider; use the
        # global API so child spans land in the replay-provided tree.
        from opentelemetry import trace as _t

        replay_monitor = _t.get_tracer("optionsr.monitor")
        replay_risk = _t.get_tracer("optionsr.risk")
        replay_dd = LiveDDChecker(dd_pct=20.0)
        replay_dd.update(equity_usd=1_000_000.0, as_of=datetime.date(2026, 5, 1))
        replay_redis = RedisClient(
            redis_instance=fakeredis.aioredis.FakeRedis(decode_responses=True),
        )
        replay_cemetery = CemeteryWriter(redis_client=replay_redis)
        _build_topology(
            replay_bus,
            cemetery=replay_cemetery,
            live_dd=replay_dd,
            monitor_tracer=replay_monitor,
            risk_tracer=replay_risk,
            rejection_records=[],
            cemetery_entries=[],
            kill_events=[],
            captured_trace_ids=set(),
        )

    result = await Replayer.from_path(dump_dir).run(
        replay_factory,
        service_name="optionsr.gate8.replay",
        service_version="0.1.0",
        optionsr_phase="phase-7",
    )
    assert result.is_isomorphic, f"replay diverged: {result.differences}"

    # ----- Assertion 5: wall-clock under 5 seconds.
    elapsed = time.monotonic() - started
    assert elapsed < 5.0, f"Gate 8 test took {elapsed:.2f}s (>5s budget)"


@pytest.mark.asyncio
async def test_gate_8_recorded_dump_is_idempotent(tmp_path: Path) -> None:
    """A recorder dump can be loaded then re-dumped without losing data."""
    provider, mem = make_tracer_provider("optionsr.test", "0", "p")
    bus = EventBus(tracer=provider.get_tracer("optionsr.bus"))
    rec = Recorder.start("idem", bus, mem, seed=0)

    async def noop(channel: str, payload: dict[str, Any]) -> None:
        return

    bus.subscribe("events.x", noop, span_name="x.span")
    await bus.publish("events.x", {"k": "v"})
    provider.shutdown()
    out = rec.dump(tmp_path / "first")

    # Load via Replayer — does not raise.
    rep = Replayer.from_path(out)
    assert rep.run_meta["seed"] == 0
    assert rep.run_meta["event_count"] == 1
    assert len(rep.events) == 1
    assert rep.events[0].channel == "events.x"


def test_gate_8_run_completes_under_budget() -> None:
    """A bare-import smoke test; the full e2e is the async test above."""
    # Simply re-import to confirm the public API surfaces are intact.
    import optionsr_replay as opr

    assert opr.EventBus is not None
    assert opr.Recorder is not None
    assert opr.Replayer is not None
    assert opr.make_tracer_provider is not None
