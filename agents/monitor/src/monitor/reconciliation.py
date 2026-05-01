"""Reconciliation — broker (IBKR mock) vs internal state diff.

Consumes fill_report and position_delta messages to build the internal
position book.  On demand (or on schedule), compares this book against
the broker snapshot (IBKR mock for now) and emits a ReconciliationReport.

§2.7: Any divergence > $1 between expected and actual position P&L triggers
an alert. Daily reconciliation report at 17:00 ET.

Reconciliation state is kept in-memory (keyed by trade_id) and persisted
to the monitor_reconciliation_reports Postgres table on each run.
"""

from __future__ import annotations

import datetime
import logging
from decimal import Decimal, InvalidOperation
from typing import Any

logger = logging.getLogger(__name__)


class PositionRecord:
    """Represents a single internal position state.

    Attributes:
        trade_id: UUID string identifying the trade.
        signal_id: Signal that generated this trade.
        sleeve_id: Sleeve the trade belongs to.
        underlying: Underlying symbol.
        status: Current trade status from position_delta events.
        fill_price: Fill price if filled (decimal string or None).
        fill_quantity: Number of contracts filled.
        unrealized_pnl: Latest unrealized P&L string.
        position_market_value: Latest mark-to-market value string.
        broker_order_id: IBKR order ID.
    """

    def __init__(
        self,
        trade_id: str,
        signal_id: str,
        sleeve_id: str,
        underlying: str,
    ) -> None:
        self.trade_id = trade_id
        self.signal_id = signal_id
        self.sleeve_id = sleeve_id
        self.underlying = underlying
        self.status: str = "submitted"
        self.fill_price: str | None = None
        self.fill_quantity: int | None = None
        self.unrealized_pnl: str | None = None
        self.position_market_value: str | None = None
        self.broker_order_id: str | None = None
        self.last_updated: datetime.datetime = datetime.datetime.now(tz=datetime.UTC)

    def apply_position_delta(self, msg: dict[str, Any]) -> None:
        """Update position state from a position_delta message."""
        self.status = msg.get("new_status", self.status)
        fill_price = msg.get("fill_price")
        if fill_price is not None:
            self.fill_price = str(fill_price)
        fill_qty = msg.get("fill_quantity")
        if fill_qty is not None:
            self.fill_quantity = int(fill_qty)
        unrealized = msg.get("unrealized_pnl")
        if unrealized is not None:
            self.unrealized_pnl = str(unrealized)
        market_val = msg.get("position_market_value")
        if market_val is not None:
            self.position_market_value = str(market_val)
        broker_oid = msg.get("broker_order_id")
        if broker_oid is not None:
            self.broker_order_id = str(broker_oid)
        self.last_updated = datetime.datetime.now(tz=datetime.UTC)

    def apply_fill_report(self, msg: dict[str, Any]) -> None:
        """Update position state from a fill_report message."""
        self.fill_price = str(msg.get("fill_price", self.fill_price or "0.0000"))
        qty = msg.get("fill_quantity")
        if qty is not None:
            self.fill_quantity = int(qty)
        self.status = msg.get("fill_status", self.status)
        self.broker_order_id = str(msg.get("broker_order_id", self.broker_order_id or ""))
        self.last_updated = datetime.datetime.now(tz=datetime.UTC)

    def get_internal_pnl(self) -> Decimal:
        """Return best-available P&L estimate from internal records."""
        if self.unrealized_pnl is not None:
            try:
                return Decimal(self.unrealized_pnl)
            except InvalidOperation:
                pass
        if self.position_market_value is not None:
            try:
                return Decimal(self.position_market_value)
            except InvalidOperation:
                pass
        return Decimal("0.0000")


class BrokerSnapshot:
    """Mock IBKR broker position snapshot.

    In production this will call ib_async to fetch live positions. For now
    it returns the internal book as-is (zero divergence by default), with
    support for injecting test divergences.

    Args:
        positions: Optional pre-loaded dict of trade_id → broker P&L overrides.
            When None, broker values match internal values (clean reconciliation).
    """

    def __init__(
        self,
        positions: dict[str, Decimal] | None = None,
    ) -> None:
        self._positions = positions or {}

    def get_position_value(self, trade_id: str, internal_value: Decimal) -> Decimal:
        """Return broker position value for *trade_id*.

        Args:
            trade_id: Trade identifier.
            internal_value: The internally-tracked value (used as default
                when the mock has no override).

        Returns:
            Broker position value (Decimal).
        """
        return self._positions.get(trade_id, internal_value)


class ReconciliationEngine:
    """Reconciles internal position book against broker snapshot.

    Consumes fill_report and position_delta messages to maintain the internal
    book.  On each reconciliation run, compares against the broker snapshot
    and returns a ReconciliationResult.

    Args:
        divergence_threshold_usd: Dollar amount above which a position is
            flagged as divergent (§2.7: $1).
    """

    def __init__(self, divergence_threshold_usd: float = 1.0) -> None:
        self._threshold = Decimal(str(divergence_threshold_usd))
        self._positions: dict[str, PositionRecord] = {}

    # ------------------------------------------------------------------
    # Message ingestion
    # ------------------------------------------------------------------

    def ingest_position_delta(self, msg: dict[str, Any]) -> None:
        """Process a position_delta message into the internal book.

        Args:
            msg: Decoded position_delta payload.
        """
        trade_id = msg.get("trade_id")
        if not trade_id:
            logger.warning("position_delta_missing_trade_id", extra={"payload": str(msg)})
            return

        if trade_id not in self._positions:
            self._positions[trade_id] = PositionRecord(
                trade_id=str(trade_id),
                signal_id=str(msg.get("signal_id", "")),
                sleeve_id=str(msg.get("sleeve_id", "")),
                underlying=str(msg.get("underlying", "")),
            )
        self._positions[trade_id].apply_position_delta(msg)

    def ingest_fill_report(self, msg: dict[str, Any]) -> None:
        """Process a fill_report message into the internal book.

        Args:
            msg: Decoded fill_report payload.
        """
        trade_id = msg.get("trade_id")
        if not trade_id:
            logger.warning("fill_report_missing_trade_id", extra={"payload": str(msg)})
            return

        if trade_id not in self._positions:
            self._positions[trade_id] = PositionRecord(
                trade_id=str(trade_id),
                signal_id=str(msg.get("signal_id", "")),
                sleeve_id=str(msg.get("sleeve_id", "")),
                underlying=str(msg.get("underlying", "")),
            )
        self._positions[trade_id].apply_fill_report(msg)

    # ------------------------------------------------------------------
    # Reconciliation run
    # ------------------------------------------------------------------

    async def run(
        self,
        broker: BrokerSnapshot | None = None,
        report_date: datetime.date | None = None,
        trace_id: str | None = None,
    ) -> ReconciliationResult:
        """Execute reconciliation and return the result.

        This method is async to accommodate future production broker calls
        (e.g. ib_async).  Broker errors are caught and returned as
        status="error" ReconciliationResult so the agent stays alive.

        Args:
            broker: BrokerSnapshot to compare against.  Defaults to a clean
                mock (zero divergence).
            report_date: Date to stamp on the result.  Defaults to today UTC.
            trace_id: Optional trace ID to include on error results.

        Returns:
            ReconciliationResult with full divergence detail, or status="error"
            if the broker call raised.
        """
        if broker is None:
            broker = BrokerSnapshot()
        if report_date is None:
            report_date = datetime.date.today()

        now = datetime.datetime.now(tz=datetime.UTC)

        try:
            # Only consider open/filled positions for reconciliation
            active_statuses = {"approved", "submitted", "filled", "partial_fill"}
            active_positions = {
                tid: pos for tid, pos in self._positions.items() if pos.status in active_statuses
            }

            total_internal = Decimal("0.0000")
            total_broker = Decimal("0.0000")
            matched = 0
            divergent_items: list[dict[str, str]] = []

            for trade_id, pos in active_positions.items():
                internal_val = pos.get_internal_pnl()
                broker_val = broker.get_position_value(trade_id, internal_val)
                total_internal += internal_val
                total_broker += broker_val
                diff = abs(broker_val - internal_val)
                if diff > self._threshold:
                    divergent_items.append(
                        {
                            "trade_id": trade_id,
                            "underlying": pos.underlying,
                            "internal_value": f"{internal_val:.4f}",
                            "broker_value": f"{broker_val:.4f}",
                            "divergence": f"{(broker_val - internal_val):.4f}",
                        }
                    )
                else:
                    matched += 1

            if divergent_items:
                for item in divergent_items:
                    logger.warning(
                        "reconciliation_divergence",
                        extra={
                            "trade_id": item["trade_id"],
                            "divergence_usd": item["divergence"],
                        },
                    )

            pnl_divergence = total_internal - total_broker
            recon_status = "divergent" if divergent_items else "clean"

            # Build per-sleeve summary
            sleeve_map: dict[str, dict[str, Any]] = {}
            for pos in active_positions.values():
                sid = pos.sleeve_id
                if sid not in sleeve_map:
                    sleeve_map[sid] = {
                        "trades_today": 0,
                        "pnl_today": Decimal("0"),
                        "open_positions": 0,
                    }
                sleeve_map[sid]["trades_today"] += 1
                sleeve_map[sid]["pnl_today"] += pos.get_internal_pnl()
                if pos.status in ("submitted", "filled", "partial_fill"):
                    sleeve_map[sid]["open_positions"] += 1

            per_sleeve = [
                {
                    "sleeve_id": sid,
                    "trades_today": v["trades_today"],
                    "pnl_today": f"{v['pnl_today']:.4f}",
                    "open_positions": v["open_positions"],
                }
                for sid, v in sleeve_map.items()
            ]

            return ReconciliationResult(
                report_date=report_date,
                report_ts=now,
                reconciliation_status=recon_status,
                positions_matched=matched,
                positions_divergent=len(divergent_items),
                total_positions=len(active_positions),
                total_pnl_internal=f"{total_internal:.4f}",
                total_pnl_broker=f"{total_broker:.4f}",
                pnl_divergence=f"{pnl_divergence:.4f}",
                divergent_positions=divergent_items,
                per_sleeve_summary=per_sleeve,
            )

        except Exception as exc:  # broad catch by design — broker errors must not crash the agent
            error_class = type(exc).__name__
            error_msg = str(exc)
            logger.warning(
                "reconciliation_broker_error",
                extra={
                    "error_class": error_class,
                    "error_msg": error_msg,
                    "trace_id": trace_id,
                },
            )
            return ReconciliationResult(
                report_date=report_date,
                report_ts=now,
                reconciliation_status="error",
                positions_matched=0,
                positions_divergent=0,
                total_positions=0,
                total_pnl_internal="0.0000",
                total_pnl_broker="0.0000",
                pnl_divergence="0.0000",
                error_message=f"{error_class}: {error_msg}",
                error_class=error_class,
                error_trace_id=trace_id,
            )

    def get_position_count(self) -> int:
        """Return total number of tracked positions."""
        return len(self._positions)


class ReconciliationResult:
    """Result of a single reconciliation run.

    Attributes:
        report_date: Trading date.
        report_ts: Exact UTC timestamp of the run.
        reconciliation_status: 'clean', 'divergent', or 'error'.
        positions_matched: Count of positions within threshold.
        positions_divergent: Count of positions exceeding threshold.
        total_positions: Total active positions checked.
        total_pnl_internal: Internal total P&L (decimal string).
        total_pnl_broker: Broker total P&L (decimal string).
        pnl_divergence: Difference (decimal string).
        divergent_positions: List of divergent position dicts.
        per_sleeve_summary: Per-sleeve summary list.
        error_message: Error detail when status is 'error'.
    """

    def __init__(
        self,
        report_date: datetime.date,
        report_ts: datetime.datetime,
        reconciliation_status: str,
        positions_matched: int,
        positions_divergent: int,
        total_positions: int,
        total_pnl_internal: str,
        total_pnl_broker: str,
        pnl_divergence: str,
        divergent_positions: list[dict[str, str]] | None = None,
        per_sleeve_summary: list[dict[str, Any]] | None = None,
        error_message: str | None = None,
        error_class: str | None = None,
        error_trace_id: str | None = None,
    ) -> None:
        self.report_date = report_date
        self.report_ts = report_ts
        self.reconciliation_status = reconciliation_status
        self.positions_matched = positions_matched
        self.positions_divergent = positions_divergent
        self.total_positions = total_positions
        self.total_pnl_internal = total_pnl_internal
        self.total_pnl_broker = total_pnl_broker
        self.pnl_divergence = pnl_divergence
        self.divergent_positions = divergent_positions or []
        self.per_sleeve_summary = per_sleeve_summary or []
        self.error_message = error_message
        self.error_class = error_class
        self.error_trace_id = error_trace_id

    def to_schema_payload(
        self, trace_id: str, circuit_breakers_active: list[str] | None = None
    ) -> dict[str, Any]:
        """Build a reconciliation_report.v1 payload dict.

        Args:
            trace_id: UUID4 trace identifier string.
            circuit_breakers_active: List of active circuit breaker scopes.

        Returns:
            Dict conforming to reconciliation_report.v1.json schema.
        """
        return {
            "trace_id": trace_id,
            "schema_version": 1,
            "emitted_at": datetime.datetime.now(tz=datetime.UTC).isoformat(),
            "report_date": self.report_date.isoformat(),
            "report_ts": self.report_ts.isoformat(),
            "reconciliation_status": self.reconciliation_status,
            "positions_matched": self.positions_matched,
            "positions_divergent": self.positions_divergent,
            "total_positions": self.total_positions,
            "total_pnl_internal": self.total_pnl_internal,
            "total_pnl_broker": self.total_pnl_broker,
            "pnl_divergence": self.pnl_divergence,
            "divergent_positions": self.divergent_positions,
            "per_sleeve_summary": self.per_sleeve_summary,
            "circuit_breakers_active": circuit_breakers_active or [],
            "error_message": self.error_message,
        }
