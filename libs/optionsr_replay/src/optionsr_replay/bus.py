"""In-process async event bus with W3C traceparent propagation.

The bus is the **only** new mechanism added to the OptionsR runtime by
M19. It does not replace the existing Redis pub/sub or the Postgres
outbox — both stay exactly as M15 / M18 left them. The bus is what the
Gate 8 integration test (and any future replay-aware test) uses to
exercise agent code without standing up Redis or Postgres.

Design rules:

- Every published payload gains a ``traceparent`` key (W3C trace context
  format). Consumers extract it and start a **child** span before
  invoking the user handler. This is what knits the four agent spans
  into a single trace tree.
- Handlers are coroutines. Multiple handlers per channel are supported;
  they run sequentially in registration order so span ordering is
  deterministic for replay.
- Publish is synchronous-on-completion: ``await bus.publish(...)``
  returns after every subscribed handler has run. This keeps the test
  trivially deterministic — no asyncio scheduler noise.
"""

from __future__ import annotations

import contextvars
import copy
import logging
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any

from opentelemetry import trace

from optionsr_replay.tracing import extract_traceparent, inject_traceparent

logger = logging.getLogger(__name__)

_INSIDE_HANDLER: contextvars.ContextVar[bool] = contextvars.ContextVar(
    "optionsr_replay_inside_handler", default=False
)


Handler = Callable[[str, dict[str, Any]], Awaitable[None]]
"""Async handler signature: ``async def h(channel: str, payload: dict) -> None``."""


@dataclass
class EventEnvelope:
    """One event as it travels across the bus.

    Attributes:
        channel: Pub/sub channel name (e.g. ``"events.schedule"``).
        payload: JSON-serialisable dict. Will carry ``traceparent`` after
            :meth:`EventBus.publish`.
        seq: Monotonic publish sequence number (filled in by the bus).
        is_root: ``True`` when this event was published from outside
            any bus subscription handler. Cascaded events (published
            from inside another handler) have ``is_root=False`` and
            are skipped by the replayer (they will be re-emitted
            organically when the parent handler runs).
    """

    channel: str
    payload: dict[str, Any]
    seq: int = -1
    is_root: bool = True


@dataclass
class _Subscription:
    """Internal record: one (channel → handler) registration."""

    channel: str
    handler: Handler
    span_name: str
    """Name of the child span started before invoking *handler*."""


@dataclass
class EventBus:
    """Async pub/sub with W3C traceparent injection + extraction.

    Public methods: :meth:`publish` and :meth:`subscribe`.

    Args:
        tracer: The OTel tracer used to start child spans on the
            consumer side. Pass the bus a tracer named after itself
            (``"optionsr.bus"``) so consumer-side spans are clearly
            attributable to the bus.
        recorder: Optional :class:`~optionsr_replay.recorder.Recorder`
            attached at construction time. When set, every published
            event is forwarded to the recorder *after* traceparent
            injection. The recorder may also be attached later via
            :meth:`attach_recorder`.

    Attributes:
        tracer: OTel tracer.
        published: Ordered list of every envelope published by the bus.
            Useful for assertions in tests.
    """

    tracer: trace.Tracer
    recorder: Any = None  # forward-typed to avoid circular import
    published: list[EventEnvelope] = field(default_factory=list)
    _subs: list[_Subscription] = field(default_factory=list)
    _seq: int = 0

    def attach_recorder(self, recorder: Any) -> None:
        """Attach a :class:`Recorder` after construction.

        Args:
            recorder: A recorder instance. Subsequent publishes are
                forwarded to ``recorder.on_publish``.
        """
        self.recorder = recorder

    def subscribe(
        self,
        channel: str,
        handler: Handler,
        *,
        span_name: str | None = None,
    ) -> None:
        """Register *handler* to receive events on *channel*.

        Args:
            channel: Channel name. Multiple handlers per channel are
                allowed; they run sequentially in registration order.
            handler: Async callable ``h(channel, payload)``.
            span_name: Optional override for the child span name. When
                omitted, defaults to ``channel.replace("events.", "")``
                so e.g. ``events.schedule`` → ``schedule``.
        """
        sn = span_name or channel.replace("events.", "")
        self._subs.append(_Subscription(channel=channel, handler=handler, span_name=sn))

    async def publish(self, channel: str, payload: dict[str, Any]) -> EventEnvelope:
        """Publish *payload* to *channel*.

        Steps:

        1. Deep-copy *payload* (so caller mutations after publish don't
           bleed into recorded events).
        2. Inject the **current** OTel context as ``traceparent`` /
           ``tracestate`` on the copy.
        3. Append to :attr:`published` and forward to the recorder.
        4. For every matching subscription, extract the carrier into a
           parent context and run the handler under a child span named
           after the subscription.

        Args:
            channel: Target channel.
            payload: JSON-serialisable dict.

        Returns:
            The :class:`EventEnvelope` that was sent. Carries the
            sequence number assigned by the bus.
        """
        carrier = copy.deepcopy(payload)
        inject_traceparent(carrier)

        is_root = not _INSIDE_HANDLER.get()
        envelope = EventEnvelope(
            channel=channel,
            payload=carrier,
            seq=self._seq,
            is_root=is_root,
        )
        self._seq += 1
        self.published.append(envelope)

        if self.recorder is not None:
            self.recorder.on_publish(envelope)

        for sub in self._subs:
            if sub.channel != channel:
                continue
            parent_ctx = extract_traceparent(carrier)
            with self.tracer.start_as_current_span(sub.span_name, context=parent_ctx) as span:
                span.set_attribute("optionsr.bus.channel", channel)
                span.set_attribute("optionsr.bus.seq", envelope.seq)
                token = _INSIDE_HANDLER.set(True)
                try:
                    await sub.handler(channel, carrier)
                except Exception as exc:
                    span.record_exception(exc)
                    span.set_status(trace.StatusCode.ERROR, str(exc))
                    raise
                finally:
                    _INSIDE_HANDLER.reset(token)

        return envelope
