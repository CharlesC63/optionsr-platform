"""Outbound publishing of fill / slippage / rejection / position_delta messages.

This module owns the *durable* publish path. Every method:

1. Builds a payload that conforms to the corresponding JSON-Schema (Wave 1).
2. Calls ``OutboxClient.publish`` once per fan-out target with a stable
   ``dedup_key`` so re-runs are idempotent.
3. Mirrors to the matching Redis pub/sub channel for low-latency consumers.
4. Optionally upserts into the Postgres execution state tables
   (``execution_fills``, ``execution_slippage``, ``execution_rejections``).

The agent constructs an :class:`OutboundReconciler` once at startup and
delegates all publish work to it.

Schema-conformant decimal-string formatting is enforced by the slippage
module; this module only assembles the dicts.
"""

from __future__ import annotations

import datetime
import json
import logging
import uuid
from decimal import ROUND_HALF_EVEN, Decimal
from typing import Any

from optionsr_agent.outbox import OutboxClient
from optionsr_agent.redis_client import RedisClient

from execution.broker import IBKR_ERROR_CATEGORY, BrokerEvent, BrokerEventType
from execution.order_book import Order
from execution.slippage import SlippageMeasurement, total_slippage_dollars

_FOUR_DP = Decimal("0.0001")

UTC = datetime.UTC
log = logging.getLogger(__name__)

# Redis pub/sub channels (mirror outbox)
CHANNEL_FILL_REPORT = "events.fill_report"
CHANNEL_SLIPPAGE = "events.slippage_report"
CHANNEL_ORDER_REJECTED = "events.order_rejected"
CHANNEL_POSITION_DELTA = "events.position_delta"


def _trace_or_synthetic(order_trace_id: str | None, *, context: str) -> str:
    """Return ``order_trace_id`` if present, else a freshly fabricated UUID.

    F-G-05: When the upstream order is missing a ``trace_id`` (which should
    never happen in production) we log a WARN with the call-site context so
    operators can spot orphaned events. The schema requires ``format: uuid``
    so we cannot literally prefix with ``synthetic-``; instead we mark the
    fabrication via the structured log record (``synthetic=True``).
    """
    if order_trace_id:
        return order_trace_id
    fabricated = str(uuid.uuid4())
    log.warning(
        "synthetic_trace_id_fabricated",
        extra={
            "context": context,
            "fabricated_trace_id": fabricated,
            "synthetic": True,
        },
    )
    return fabricated


class OutboundReconciler:
    """Publishes fill / slippage / rejection / position_delta durably.

    Args:
        outbox: Wired :class:`OutboxClient` (None disables outbox writes —
            used in unit tests).
        redis_client: Wired :class:`RedisClient` (None disables pub/sub).
        agent_targets_for_fill: Tuple of agent slugs to fan out
            ``fill_report`` to.
        agent_targets_for_slippage: Tuple of agent slugs for ``slippage_report``.
        agent_targets_for_rejection: Tuple of agent slugs for ``order_rejected``.
        agent_targets_for_position_delta: Tuple of agent slugs for ``position_delta``.
        pg_pool: Optional asyncpg pool used to persist rows directly to the
            execution state tables (in addition to outbox publish).
    """

    def __init__(
        self,
        *,
        outbox: OutboxClient | None,
        redis_client: RedisClient | None,
        agent_targets_for_fill: tuple[str, ...],
        agent_targets_for_slippage: tuple[str, ...],
        agent_targets_for_rejection: tuple[str, ...],
        agent_targets_for_position_delta: tuple[str, ...],
        pg_pool: Any = None,
    ) -> None:
        self._outbox = outbox
        self._redis_client = redis_client
        self._fill_targets = agent_targets_for_fill
        self._slip_targets = agent_targets_for_slippage
        self._reject_targets = agent_targets_for_rejection
        self._pos_delta_targets = agent_targets_for_position_delta
        self._pg_pool = pg_pool

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------

    async def publish_fill(
        self,
        *,
        order: Order,
        event: BrokerEvent,
    ) -> dict[str, Any]:
        """Publish a ``fill_report`` (full or partial). Returns the payload.

        F-G-02: ``slippage_dollars`` on the fill_report is signed against the
        trader using the same convention as :func:`compute_slippage`: for a
        BUY combo it is ``fill - reference``, for a SELL it is
        ``reference - fill``. The reference is ``expected_mid`` when
        available (TradeApproval v2) and falls back to the submitted
        ``limit_price``.
        """
        assert event.event_type in {BrokerEventType.FILL, BrokerEventType.PARTIAL_FILL}
        assert event.fill_price is not None and event.fill_quantity is not None
        now = datetime.datetime.now(tz=UTC)
        reference_price = order.request.expected_mid or order.request.limit_price
        side = "buy" if order.request.action.value == "BUY" else "sell"
        slippage_dollars = self._compute_slippage_dollars(
            fill_price=event.fill_price,
            reference_price=reference_price,
            side=side,
        )
        payload: dict[str, Any] = {
            "trace_id": _trace_or_synthetic(order.trace_id, context="publish_fill"),
            "schema_version": 1,
            "emitted_at": now.isoformat(),
            "trade_id": order.trade_id,
            "signal_id": order.signal_id,
            "sleeve_id": order.sleeve_id,
            "underlying": order.request.underlying,
            "broker_order_id": order.order_id or "",
            "fill_price": event.fill_price,
            "fill_quantity": event.fill_quantity,
            "limit_price": order.request.limit_price,
            "slippage_dollars": slippage_dollars,
            "fill_status": (
                "partial_fill" if event.event_type is BrokerEventType.PARTIAL_FILL else "filled"
            ),
            "fill_exchange_ts": event.occurred_at.isoformat(),
        }
        if event.perm_id is not None:
            payload["ibkr_perm_id"] = event.perm_id

        await self._fanout_publish(
            message_type="fill_report",
            payload=payload,
            targets=self._fill_targets,
            dedup_key=f"fill:{order.trade_id}:{event.fill_quantity}:{event.occurred_at.isoformat()}",
            channel=CHANNEL_FILL_REPORT,
        )
        await self._persist_fill(order=order, payload=payload)
        return payload

    async def publish_slippage(self, m: SlippageMeasurement, trace_id: str) -> dict[str, Any]:
        """Publish a ``slippage_report``. Returns the payload."""
        now = datetime.datetime.now(tz=UTC)
        payload: dict[str, Any] = {
            "trace_id": trace_id,
            "schema_version": 1,
            "emitted_at": now.isoformat(),
            "trade_id": m.trade_id,
            "signal_id": "",  # filled by caller via update_payload
            "sleeve_id": m.sleeve_id,
            "underlying": m.underlying,
            "broker_order_id": "",  # filled by caller
            "fill_price": m.fill_price,
            "expected_mid": m.expected_mid,
            "slippage_per_combo": m.slippage_per_combo,
            "slippage_pct": m.slippage_pct,
            "quantity": m.quantity,
            "total_slippage_dollars": total_slippage_dollars(m.slippage_per_combo, m.quantity),
            "fill_exchange_ts": m.fill_exchange_ts.isoformat(),
        }
        if m.bid_ask_spread_at_fill is not None:
            payload["bid_ask_spread_at_fill"] = m.bid_ask_spread_at_fill
        return payload

    async def publish_slippage_for_order(
        self, *, order: Order, m: SlippageMeasurement
    ) -> dict[str, Any]:
        """Helper: build slippage payload for an order + measurement and publish."""
        payload = await self.publish_slippage(
            m, _trace_or_synthetic(order.trace_id, context="publish_slippage")
        )
        payload["signal_id"] = order.signal_id
        payload["broker_order_id"] = order.order_id or ""
        await self._fanout_publish(
            message_type="slippage_report",
            payload=payload,
            targets=self._slip_targets,
            dedup_key=f"slip:{order.trade_id}:{m.fill_exchange_ts.isoformat()}",
            channel=CHANNEL_SLIPPAGE,
        )
        await self._persist_slippage(order=order, payload=payload)
        return payload

    async def publish_rejection(
        self,
        *,
        order: Order,
        error_code: int,
        error_msg: str,
        rejected_at: datetime.datetime,
        rejection_category_override: str | None = None,
    ) -> dict[str, Any]:
        """Publish an ``order_rejected``. Returns the payload.

        ``rejection_category_override`` (F-G-01): when supplied, the existing
        IBKR-error-derived category is replaced. The schema enum currently
        does not contain ``breaker_tripped``, so callers using that override
        must keep a valid enum value here; we map it to ``other`` on the wire
        and stamp the original override into ``ibkr_error_msg`` for audit.
        """
        now = datetime.datetime.now(tz=UTC)
        # F-G-01: ``breaker_tripped`` is not (yet) in the schema enum, so we
        # keep the wire field schema-conformant ("other") and prepend the
        # override into the human-readable error message.
        if rejection_category_override is not None:
            schema_category = (
                rejection_category_override
                if rejection_category_override
                in {
                    "insufficient_margin",
                    "market_closed",
                    "contract_not_found",
                    "price_out_of_range",
                    "duplicate_order",
                    "connection_lost",
                    "other",
                }
                else "other"
            )
            error_msg = f"[{rejection_category_override}] {error_msg}"
        else:
            schema_category = IBKR_ERROR_CATEGORY.get(error_code, "other")
        payload: dict[str, Any] = {
            "trace_id": _trace_or_synthetic(order.trace_id, context="publish_rejection"),
            "schema_version": 1,
            "emitted_at": now.isoformat(),
            "trade_id": order.trade_id,
            "signal_id": order.signal_id,
            "underlying": order.request.underlying,
            "broker_order_id": order.order_id or "",
            "ibkr_error_code": error_code,
            "ibkr_error_msg": error_msg,
            "rejection_category": schema_category,
            "rejected_at": rejected_at.isoformat(),
            "submitted_price": order.request.limit_price,
        }
        await self._fanout_publish(
            message_type="order_rejected",
            payload=payload,
            targets=self._reject_targets,
            dedup_key=f"reject:{order.trade_id}:{error_code}",
            channel=CHANNEL_ORDER_REJECTED,
        )
        await self._persist_rejection(order=order, payload=payload)
        return payload

    async def publish_position_delta(
        self,
        *,
        order: Order,
        delta_type: str,
        new_status: str,
        event_ts: datetime.datetime,
        fill_price: str | None = None,
        fill_quantity: int | None = None,
    ) -> dict[str, Any]:
        """Publish a ``position_delta`` message.

        ``delta_type`` and ``new_status`` MUST come from the schema enum:
            delta_type: submitted | filled | partial_fill | cancelled |
                        rejected | expired | closed_manually
            new_status: approved | submitted | filled | partial_fill |
                        cancelled | rejected | expired
        """
        now = datetime.datetime.now(tz=UTC)
        # F-G-04: build payload then drop None-valued optional fields so we never
        # emit ``"fill_price": null`` etc. (downstream consumers complain and
        # the schema's optional fields are cleaner when simply absent).
        payload: dict[str, Any] = {
            "trace_id": _trace_or_synthetic(order.trace_id, context="publish_position_delta"),
            "schema_version": 1,
            "emitted_at": now.isoformat(),
            "trade_id": order.trade_id,
            "signal_id": order.signal_id,
            "sleeve_id": order.sleeve_id,
            "underlying": order.request.underlying,
            "delta_type": delta_type,
            "new_status": new_status,
            "event_ts": event_ts.isoformat(),
            "broker_order_id": order.order_id,
        }
        if fill_price is not None:
            payload["fill_price"] = fill_price
        if fill_quantity is not None:
            payload["fill_quantity"] = fill_quantity
        await self._fanout_publish(
            message_type="position_delta",
            payload=payload,
            targets=self._pos_delta_targets,
            dedup_key=f"pd:{order.trade_id}:{delta_type}:{event_ts.isoformat()}",
            channel=CHANNEL_POSITION_DELTA,
        )
        return payload

    # ------------------------------------------------------------------
    # Internals
    # ------------------------------------------------------------------

    async def _fanout_publish(
        self,
        *,
        message_type: str,
        payload: dict[str, Any],
        targets: tuple[str, ...],
        dedup_key: str,
        channel: str,
    ) -> None:
        """Publish *payload* once per target via outbox + once via Redis."""
        if self._outbox is not None:
            for tgt in targets:
                try:
                    await self._outbox.publish(
                        agent_to=tgt,
                        message_type=message_type,
                        payload=payload,
                        trace_id=uuid.UUID(str(payload["trace_id"])),
                        schema_version=1,
                        dedup_key=f"{dedup_key}:{tgt}",
                    )
                except Exception as exc:  # pragma: no cover — defensive
                    log.warning(
                        "outbox_publish_failed",
                        extra={
                            "message_type": message_type,
                            "target": tgt,
                            "error": str(exc),
                        },
                    )
        if self._redis_client is not None:
            try:
                await self._redis_client.publish(channel, payload)
            except Exception as exc:  # pragma: no cover — defensive
                log.warning(
                    "redis_publish_failed",
                    extra={"message_type": message_type, "error": str(exc)},
                )

    @staticmethod
    def _compute_slippage_dollars(
        *,
        fill_price: str,
        reference_price: str,
        side: str,
    ) -> str:
        """Compute signed-against-trader slippage per combo, 4dp Decimal.

        F-G-02: BUY → ``fill - reference`` (positive = paid more = bad);
        SELL → ``reference - fill`` (positive = received less = bad).
        """
        fill_d = Decimal(fill_price)
        ref_d = Decimal(reference_price)
        raw = fill_d - ref_d
        if side.lower() == "sell":
            raw = -raw
        return str(raw.quantize(_FOUR_DP, rounding=ROUND_HALF_EVEN))

    # -- direct Postgres persistence ------------------------------------

    async def _persist_fill(self, *, order: Order, payload: dict[str, Any]) -> None:
        """Insert into ``execution_fills`` (best-effort)."""
        if self._pg_pool is None:
            return
        try:
            async with self._pg_pool.acquire() as conn:
                await conn.execute(
                    """
                    INSERT INTO execution_fills
                        (order_id, trade_id, signal_id, sleeve_id, underlying,
                         fill_price, fill_quantity, limit_price, slippage_dollars,
                         fill_status, fill_exchange_ts, ibkr_perm_id, trace_id,
                         schema_version, payload_json, created_at)
                    VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11, $12, $13, $14, $15, NOW())
                    ON CONFLICT (order_id) DO NOTHING
                    """,
                    payload["broker_order_id"],
                    payload["trade_id"],
                    payload["signal_id"],
                    payload["sleeve_id"],
                    payload["underlying"],
                    payload["fill_price"],
                    payload["fill_quantity"],
                    payload["limit_price"],
                    payload["slippage_dollars"],
                    payload["fill_status"],
                    payload["fill_exchange_ts"],
                    payload.get("ibkr_perm_id"),
                    payload["trace_id"],
                    1,
                    json.dumps(payload),
                )
        except Exception as exc:  # pragma: no cover — defensive
            log.warning("persist_fill_failed", extra={"error": str(exc)})

    async def _persist_slippage(self, *, order: Order, payload: dict[str, Any]) -> None:
        """Insert into ``execution_slippage`` (best-effort)."""
        if self._pg_pool is None:
            return
        try:
            async with self._pg_pool.acquire() as conn:
                await conn.execute(
                    """
                    INSERT INTO execution_slippage
                        (trade_id, order_id, sleeve_id, underlying, fill_price,
                         expected_mid, slippage_per_combo, slippage_pct, quantity,
                         total_slippage_dollars, fill_exchange_ts, trace_id,
                         schema_version, payload_json, created_at)
                    VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11, $12, $13, $14, NOW())
                    """,
                    payload["trade_id"],
                    payload["broker_order_id"],
                    payload["sleeve_id"],
                    payload["underlying"],
                    payload["fill_price"],
                    payload["expected_mid"],
                    payload["slippage_per_combo"],
                    payload["slippage_pct"],
                    payload["quantity"],
                    payload.get("total_slippage_dollars"),
                    payload["fill_exchange_ts"],
                    payload["trace_id"],
                    1,
                    json.dumps(payload),
                )
        except Exception as exc:  # pragma: no cover — defensive
            log.warning("persist_slippage_failed", extra={"error": str(exc)})

    async def _persist_rejection(self, *, order: Order, payload: dict[str, Any]) -> None:
        """Insert into ``execution_rejections`` (best-effort)."""
        if self._pg_pool is None:
            return
        try:
            async with self._pg_pool.acquire() as conn:
                await conn.execute(
                    """
                    INSERT INTO execution_rejections
                        (trade_id, order_id, signal_id, underlying, ibkr_error_code,
                         ibkr_error_msg, rejection_category, rejected_at,
                         submitted_price, trace_id, schema_version,
                         payload_json, created_at)
                    VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11, $12, NOW())
                    """,
                    payload["trade_id"],
                    payload["broker_order_id"],
                    payload["signal_id"],
                    payload["underlying"],
                    payload["ibkr_error_code"],
                    payload["ibkr_error_msg"],
                    payload.get("rejection_category"),
                    payload["rejected_at"],
                    payload.get("submitted_price"),
                    payload["trace_id"],
                    1,
                    json.dumps(payload),
                )
        except Exception as exc:  # pragma: no cover — defensive
            log.warning("persist_rejection_failed", extra={"error": str(exc)})


__all__ = [
    "CHANNEL_FILL_REPORT",
    "CHANNEL_ORDER_REJECTED",
    "CHANNEL_POSITION_DELTA",
    "CHANNEL_SLIPPAGE",
    "OutboundReconciler",
]
