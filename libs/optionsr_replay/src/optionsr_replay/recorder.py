"""Recorder — capture every event + every span emitted during a run.

Two responsibilities:

1. Be the side-channel sink for the :class:`EventBus`. Every published
   envelope is appended to :attr:`Recorder.events` in order.
2. Snapshot finished spans from the :class:`InMemorySpans` exporter so
   we can serialise a flat span list to disk.

The recorder also owns the **determinism injectables** — clock, RNG,
UUID factory — so the run-under-record can pull "current time" and
"new UUID" from the recorder rather than from the global modules.
:class:`Replayer` re-creates the same injectables for replay.
"""

from __future__ import annotations

import datetime
import json
import logging
import random
import uuid
from collections.abc import Callable
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

from optionsr_replay.bus import EventBus, EventEnvelope
from optionsr_replay.tracing import InMemorySpans

logger = logging.getLogger(__name__)


@dataclass
class RecordedEvent:
    """One serialised event from a recorded run.

    Attributes:
        seq: Monotonic publish sequence assigned by the bus.
        channel: Pub/sub channel name.
        payload: Full event payload **including** the injected
            ``traceparent`` header.
        is_root: Whether the event was published outside any handler
            (root) or cascaded from inside one. Replayer only re-emits
            root events; cascaded events are produced organically when
            the parent handler runs.
    """

    seq: int
    channel: str
    payload: dict[str, Any]
    is_root: bool = True


@dataclass
class RecordedSpan:
    """One serialised span from a recorded run.

    Attributes:
        name: Span name.
        trace_id: 32-hex W3C trace id.
        span_id: 16-hex span id.
        parent_span_id: Parent span id, or ``None`` for root spans.
        kind: Span kind string (e.g. ``"SpanKind.INTERNAL"``).
        attributes: Span attribute dict.
        start_time_ns: Span start timestamp in nanoseconds since epoch.
        end_time_ns: Span end timestamp in nanoseconds since epoch.
        status: Status code string (``"OK"`` / ``"ERROR"`` / ``"UNSET"``).
    """

    name: str
    trace_id: str
    span_id: str
    parent_span_id: str | None
    kind: str
    attributes: dict[str, Any]
    start_time_ns: int
    end_time_ns: int
    status: str


@dataclass
class Recorder:
    """Captures events + spans for a single OptionsR run.

    Use :meth:`Recorder.start` to construct one. The returned recorder
    is wired to a :class:`EventBus` (every publish lands in
    :attr:`events`) and to an :class:`InMemorySpans` exporter (spans
    are read at :meth:`dump` time).

    Determinism injectables (``clock``, ``rng``, ``uuid_factory``) are
    persisted to ``run.json`` alongside the events and spans so the
    replayer can reconstruct identical state.

    Attributes:
        run_id: Caller-supplied identifier for the run.
        bus: The event bus this recorder is subscribed to.
        span_collector: The :class:`InMemorySpans` exporter to read
            spans from at dump time.
        events: List of recorded events in publish order.
        clock: Callable returning the "current" :class:`datetime` used
            by code under test.
        rng: Seeded :class:`random.Random` instance.
        uuid_factory: Callable returning new UUIDs.
        seed: Original RNG seed (persisted for replay).
    """

    run_id: str
    bus: EventBus
    span_collector: InMemorySpans
    events: list[RecordedEvent] = field(default_factory=list)
    clock: Callable[[], datetime.datetime] = datetime.datetime.now
    rng: random.Random = field(default_factory=random.Random)
    uuid_factory: Callable[[], uuid.UUID] = uuid.uuid4
    seed: int | None = None

    @classmethod
    def start(
        cls,
        run_id: str,
        bus: EventBus,
        span_collector: InMemorySpans,
        *,
        seed: int = 0,
        start_time: datetime.datetime | None = None,
        time_step_s: float = 0.001,
    ) -> Recorder:
        """Build a recorder with deterministic injectables and bind it to *bus*.

        The recorder ticks ``clock`` forward by ``time_step_s`` on every
        call so all "now" timestamps stay distinct without depending on
        the wall clock.

        Args:
            run_id: Caller-supplied identifier (any non-empty string).
            bus: :class:`EventBus` to record from. Ownership stays with
                the caller.
            span_collector: :class:`InMemorySpans` exporter attached to
                the tracer provider that emits the spans we want to
                capture.
            seed: RNG seed and UUID-factory seed (default ``0``).
            start_time: First value the clock returns. Defaults to
                ``2026-05-04T21:00:00Z`` — the canonical eod_reconcile
                time used in tests.
            time_step_s: Seconds the clock advances per ``clock()`` call.

        Returns:
            A :class:`Recorder` already attached to *bus*.
        """
        rng = random.Random(seed)
        # UUID factory derived from the same RNG so it's deterministic.
        rand = random.Random(seed + 1)

        def _uuid_factory() -> uuid.UUID:
            return uuid.UUID(int=rand.getrandbits(128))

        anchor = start_time or datetime.datetime(2026, 5, 4, 21, 0, 0, tzinfo=datetime.UTC)
        # Use a list so the closure can mutate the value.
        cur = [anchor]

        def _clock() -> datetime.datetime:
            now = cur[0]
            cur[0] = cur[0] + datetime.timedelta(seconds=time_step_s)
            return now

        rec = cls(
            run_id=run_id,
            bus=bus,
            span_collector=span_collector,
            clock=_clock,
            rng=rng,
            uuid_factory=_uuid_factory,
            seed=seed,
        )
        bus.attach_recorder(rec)
        return rec

    def on_publish(self, envelope: EventEnvelope) -> None:
        """Bus callback — append *envelope* to :attr:`events`.

        Args:
            envelope: The just-published envelope. Carrier already has
                ``traceparent`` injected.
        """
        self.events.append(
            RecordedEvent(
                seq=envelope.seq,
                channel=envelope.channel,
                payload=envelope.payload,
                is_root=envelope.is_root,
            )
        )

    def snapshot_spans(self) -> list[RecordedSpan]:
        """Serialise the current span buffer into :class:`RecordedSpan` records.

        Returns:
            Spans in the order the SDK exported them (i.e. end-time order).
        """
        out: list[RecordedSpan] = []
        for s in self.span_collector.spans:
            ctx = s.get_span_context()
            if ctx is None:
                continue
            parent = s.parent
            attrs: dict[str, Any] = dict(s.attributes or {})
            status = s.status.status_code.name if s.status else "UNSET"
            out.append(
                RecordedSpan(
                    name=s.name,
                    trace_id=f"{ctx.trace_id:032x}",
                    span_id=f"{ctx.span_id:016x}",
                    parent_span_id=(f"{parent.span_id:016x}" if parent is not None else None),
                    kind=str(s.kind),
                    attributes=attrs,
                    start_time_ns=int(s.start_time or 0),
                    end_time_ns=int(s.end_time or 0),
                    status=status,
                )
            )
        return out

    def dump(self, path: str | Path) -> Path:
        """Write ``events.jsonl`` + ``spans.jsonl`` + ``run.json`` to *path*.

        Creates *path* if it does not exist. Existing files are
        overwritten.

        Args:
            path: Directory to write into.

        Returns:
            The absolute :class:`Path` written to.
        """
        out = Path(path)
        out.mkdir(parents=True, exist_ok=True)

        events_file = out / "events.jsonl"
        spans_file = out / "spans.jsonl"
        run_file = out / "run.json"

        with events_file.open("w", encoding="utf-8") as f:
            for ev in self.events:
                f.write(json.dumps(asdict(ev), default=_json_default) + "\n")

        with spans_file.open("w", encoding="utf-8") as f:
            for sp in self.snapshot_spans():
                f.write(json.dumps(asdict(sp), default=_json_default) + "\n")

        run_meta = {
            "run_id": self.run_id,
            "seed": self.seed,
            "event_count": len(self.events),
            "span_count": len(self.span_collector.spans),
        }
        run_file.write_text(json.dumps(run_meta, indent=2), encoding="utf-8")
        return out


def _json_default(value: Any) -> Any:
    """Fallback JSON encoder for datetime / UUID / set."""
    if isinstance(value, datetime.datetime | datetime.date):
        return value.isoformat()
    if isinstance(value, uuid.UUID):
        return str(value)
    if isinstance(value, set):
        return sorted(value)
    raise TypeError(f"Object of type {type(value).__name__} is not JSON serialisable")
