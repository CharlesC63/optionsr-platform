"""Replayer — re-emit recorded events into a fresh topology and assert isomorphism.

The replayer is deliberately **dumb**: it does not own any agent
business logic. The caller passes a ``topology_factory`` that wires up
a fresh :class:`EventBus` + agent handlers; the replayer drives the
recorded events through that bus in order.

Span tree isomorphism is the canonical Gate 8 assertion. Two trees are
considered isomorphic when:

- They have the same set of (parent_name, child_name) edges. Span IDs
  and timestamps differ between recording and replay — that is by
  design, those are non-deterministic outputs of the OTel SDK. We
  compare *names*.
- For each span name, the **set of attribute keys** is identical.
  Attribute *values* are not compared because they may include
  payload-derived UUIDs and timestamps. The Gate 8 test layers
  additional value-level assertions on top.
- The two recordings emit the **same number of spans per name**. That
  catches cases where an event is silently dropped on replay.
"""

from __future__ import annotations

import datetime
import json
import logging
import uuid
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from optionsr_replay.bus import EventBus
from optionsr_replay.recorder import RecordedEvent, RecordedSpan
from optionsr_replay.tracing import make_tracer_provider

logger = logging.getLogger(__name__)


@dataclass
class IsomorphismResult:
    """Outcome of comparing a recorded run vs its replay.

    Attributes:
        is_isomorphic: Overall verdict.
        recorded_edges: ``{(parent_name, child_name): count}`` from
            recording.
        replayed_edges: Same for replay.
        recorded_attr_keys: ``{span_name: set(attribute_keys)}``.
        replayed_attr_keys: Same for replay.
        recorded_name_counts: ``{span_name: count}`` from recording.
        replayed_name_counts: Same for replay.
        differences: Human-readable diff lines. Empty when isomorphic.
    """

    is_isomorphic: bool
    recorded_edges: dict[tuple[str, str], int]
    replayed_edges: dict[tuple[str, str], int]
    recorded_attr_keys: dict[str, set[str]]
    replayed_attr_keys: dict[str, set[str]]
    recorded_name_counts: dict[str, int]
    replayed_name_counts: dict[str, int]
    differences: list[str] = field(default_factory=list)


@dataclass
class Replayer:
    """Replays a :class:`Recorder` dump.

    Build with :meth:`Replayer.from_path`. Run with :meth:`run`.

    Attributes:
        events: Recorded events in publish order.
        recorded_spans: Recorded span list (used for isomorphism check).
        run_meta: Metadata from ``run.json``.
    """

    events: list[RecordedEvent]
    recorded_spans: list[RecordedSpan]
    run_meta: dict[str, Any]

    @classmethod
    def from_path(cls, path: str | Path) -> Replayer:
        """Load a recorder dump from *path*.

        Args:
            path: Directory containing ``events.jsonl``, ``spans.jsonl``,
                ``run.json``.

        Returns:
            A :class:`Replayer` ready for :meth:`run`.

        Raises:
            FileNotFoundError: If any of the three files are missing.
        """
        p = Path(path)
        events_file = p / "events.jsonl"
        spans_file = p / "spans.jsonl"
        run_file = p / "run.json"

        if not events_file.exists():
            raise FileNotFoundError(f"Missing events.jsonl in {p}")
        if not spans_file.exists():
            raise FileNotFoundError(f"Missing spans.jsonl in {p}")
        if not run_file.exists():
            raise FileNotFoundError(f"Missing run.json in {p}")

        events: list[RecordedEvent] = []
        with events_file.open(encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                d = json.loads(line)
                events.append(
                    RecordedEvent(
                        seq=d["seq"],
                        channel=d["channel"],
                        payload=d["payload"],
                        is_root=bool(d.get("is_root", True)),
                    )
                )

        spans: list[RecordedSpan] = []
        with spans_file.open(encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                d = json.loads(line)
                spans.append(
                    RecordedSpan(
                        name=d["name"],
                        trace_id=d["trace_id"],
                        span_id=d["span_id"],
                        parent_span_id=d.get("parent_span_id"),
                        kind=d.get("kind", "SpanKind.INTERNAL"),
                        attributes=d.get("attributes", {}),
                        start_time_ns=int(d.get("start_time_ns", 0)),
                        end_time_ns=int(d.get("end_time_ns", 0)),
                        status=d.get("status", "UNSET"),
                    )
                )

        run_meta = json.loads(run_file.read_text(encoding="utf-8"))
        return cls(events=events, recorded_spans=spans, run_meta=run_meta)

    async def run(
        self,
        topology_factory: Callable[[EventBus], None],
        *,
        service_name: str = "optionsr.replay",
        service_version: str = "0.1.0",
        optionsr_phase: str = "phase-7",
        bus_only: bool = True,
    ) -> IsomorphismResult:
        """Replay every recorded event into a fresh topology.

        Args:
            topology_factory: Callable that takes a fresh
                :class:`EventBus` and registers all agent handlers on
                it. The factory must register handlers for every
                channel that appears in the recorded events.
            service_name: Resource ``service.name`` for the new tracer
                provider.
            service_version: Resource ``service.version``.
            optionsr_phase: Resource ``optionsr.phase``.
            bus_only: When ``True`` (default), the comparator only looks
                at spans tagged with ``optionsr.bus.channel`` — i.e.
                spans the bus produced on the consumer side. This
                excludes pre-publish parent spans that the agent code
                emitted outside the bus and that the replayer cannot
                reproduce.

        Returns:
            An :class:`IsomorphismResult` describing the outcome.
        """
        provider, mem = make_tracer_provider(service_name, service_version, optionsr_phase)
        tracer = provider.get_tracer("optionsr.replay.bus")
        bus = EventBus(tracer=tracer)
        topology_factory(bus)

        for ev in self.events:
            # Only replay root events. Cascaded events (those
            # published from inside a subscription handler during
            # recording) will be re-emitted organically by the
            # corresponding handler when its root runs.
            if not ev.is_root:
                continue
            # Strip the recorded traceparent so the replay's own
            # context (no active root) starts a fresh trace per event.
            # The bus-side traceparent injection at publish time will
            # rebuild the chain.
            cleaned = {k: v for k, v in ev.payload.items() if k not in ("traceparent",)}
            await bus.publish(ev.channel, cleaned)

        provider.shutdown()

        replayed_spans: list[RecordedSpan] = []
        for s in mem.spans:
            ctx = s.get_span_context()
            if ctx is None:
                continue
            replayed_spans.append(
                RecordedSpan(
                    name=s.name,
                    trace_id=f"{ctx.trace_id:032x}",
                    span_id=f"{ctx.span_id:016x}",
                    parent_span_id=(f"{s.parent.span_id:016x}" if s.parent is not None else None),
                    kind=str(s.kind),
                    attributes=dict(s.attributes or {}),
                    start_time_ns=int(s.start_time or 0),
                    end_time_ns=int(s.end_time or 0),
                    status=s.status.status_code.name if s.status else "UNSET",
                )
            )

        if bus_only:
            return _compare_filtered(
                self.recorded_spans,
                replayed_spans,
                keep=lambda s: "optionsr.bus.channel" in s.attributes,
            )
        return _compare(self.recorded_spans, replayed_spans)


def _compare_filtered(
    recorded: list[RecordedSpan],
    replayed: list[RecordedSpan],
    *,
    keep: Callable[[RecordedSpan], bool],
) -> IsomorphismResult:
    """Compare two span lists, restricting names + edges to spans that match *keep*.

    Edges between kept spans are computed by walking the parent chain
    through the **full** span list until a kept ancestor is found; this
    means non-bus intermediate spans (e.g. ``monitor.risk_kill``) do
    not break the parent / child link between bus-tagged spans on
    either side of them.
    """
    rec_kept = [s for s in recorded if keep(s)]
    rep_kept = [s for s in replayed if keep(s)]

    rec_edges = _edge_counts_filtered(recorded, keep)
    rep_edges = _edge_counts_filtered(replayed, keep)
    rec_attrs = _attr_keys(rec_kept)
    rep_attrs = _attr_keys(rep_kept)
    rec_names = Counter(s.name for s in rec_kept)
    rep_names = Counter(s.name for s in rep_kept)

    return _build_result(rec_edges, rep_edges, rec_attrs, rep_attrs, rec_names, rep_names)


def _compare(
    recorded: list[RecordedSpan],
    replayed: list[RecordedSpan],
) -> IsomorphismResult:
    """Run the isomorphism comparator over two span lists."""
    rec_edges = _edge_counts(recorded)
    rep_edges = _edge_counts(replayed)
    rec_attrs = _attr_keys(recorded)
    rep_attrs = _attr_keys(replayed)
    rec_names = Counter(s.name for s in recorded)
    rep_names = Counter(s.name for s in replayed)

    return _build_result(rec_edges, rep_edges, rec_attrs, rep_attrs, rec_names, rep_names)


def _build_result(
    rec_edges: dict[tuple[str, str], int],
    rep_edges: dict[tuple[str, str], int],
    rec_attrs: dict[str, set[str]],
    rep_attrs: dict[str, set[str]],
    rec_names: Counter[str],
    rep_names: Counter[str],
) -> IsomorphismResult:
    """Assemble an :class:`IsomorphismResult` from pre-computed dicts."""
    diffs: list[str] = []

    if rec_names != rep_names:
        diffs.append(
            f"span name counts differ: recorded={dict(rec_names)} replayed={dict(rep_names)}"
        )

    if rec_edges != rep_edges:
        diffs.append(f"edge counts differ: recorded={rec_edges} replayed={rep_edges}")

    for name, keys in rec_attrs.items():
        rep_keys = rep_attrs.get(name, set())
        if keys != rep_keys:
            missing = keys - rep_keys
            extra = rep_keys - keys
            diffs.append(
                f"attribute keys differ for span {name!r}: missing={sorted(missing)} extra={sorted(extra)}"
            )

    return IsomorphismResult(
        is_isomorphic=len(diffs) == 0,
        recorded_edges=rec_edges,
        replayed_edges=rep_edges,
        recorded_attr_keys=rec_attrs,
        replayed_attr_keys=rep_attrs,
        recorded_name_counts=dict(rec_names),
        replayed_name_counts=dict(rep_names),
        differences=diffs,
    )


def _edge_counts(spans: list[RecordedSpan]) -> dict[tuple[str, str], int]:
    """Return ``{(parent_name, child_name): count}`` over *spans*.

    Spans with no parent yield a sentinel parent name of ``"<root>"``.
    """
    by_id = {s.span_id: s for s in spans}
    counts: Counter[tuple[str, str]] = Counter()
    for s in spans:
        parent_name = "<root>"
        if s.parent_span_id is not None and s.parent_span_id in by_id:
            parent_name = by_id[s.parent_span_id].name
        counts[(parent_name, s.name)] += 1
    return dict(counts)


def _edge_counts_filtered(
    spans: list[RecordedSpan],
    keep: Callable[[RecordedSpan], bool],
) -> dict[tuple[str, str], int]:
    """Edge counts that walk through skipped spans.

    For every kept span, walk parent_span_id pointers through any
    number of skipped ancestors until a kept ancestor (or the root)
    is reached. Edges between **kept** spans are emitted using the
    nearest kept ancestor as the parent name.
    """
    by_id = {s.span_id: s for s in spans}
    counts: Counter[tuple[str, str]] = Counter()
    for s in spans:
        if not keep(s):
            continue
        # Walk up until we find a kept ancestor or hit the root.
        cur_parent = s.parent_span_id
        parent_name = "<root>"
        while cur_parent is not None and cur_parent in by_id:
            anc = by_id[cur_parent]
            if keep(anc):
                parent_name = anc.name
                break
            cur_parent = anc.parent_span_id
        counts[(parent_name, s.name)] += 1
    return dict(counts)


def _attr_keys(spans: list[RecordedSpan]) -> dict[str, set[str]]:
    """Return ``{span_name: union(attribute_keys)}`` over *spans*."""
    out: dict[str, set[str]] = {}
    for s in spans:
        out.setdefault(s.name, set()).update(s.attributes.keys())
    return out


# Re-export so callers can just import from optionsr_replay
__all__ = ["IsomorphismResult", "Replayer"]


# Type aliases that some users may want
DateTime = datetime.datetime
Uuid = uuid.UUID
