"""OptionsR replay harness — Gate 8 OTel trace + deterministic replay.

Public API re-exports. See :mod:`optionsr_replay.tracing`,
:mod:`optionsr_replay.bus`, :mod:`optionsr_replay.recorder`,
:mod:`optionsr_replay.replay` for full documentation.
"""

from __future__ import annotations

from optionsr_replay.bus import EventBus, EventEnvelope
from optionsr_replay.recorder import RecordedEvent, RecordedSpan, Recorder
from optionsr_replay.replay import IsomorphismResult, Replayer
from optionsr_replay.tracing import (
    InMemorySpans,
    extract_traceparent,
    inject_traceparent,
    make_tracer_provider,
)

__all__ = [
    "EventBus",
    "EventEnvelope",
    "InMemorySpans",
    "IsomorphismResult",
    "RecordedEvent",
    "RecordedSpan",
    "Recorder",
    "Replayer",
    "extract_traceparent",
    "inject_traceparent",
    "make_tracer_provider",
]
