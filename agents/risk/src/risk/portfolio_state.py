"""Risk portfolio state — open positions + greeks aggregation.

Risk maintains an in-memory view of every open position so it can answer:

- "How much buying power is currently used / remaining?"
- "How much capital is committed to underlying ``X``?"
- "How much capital is committed to sleeve ``S``?"
- "What is the gross / net delta of the book?"
- "What is the concurrent vega exposure?"

State is rebuilt at startup by replaying ``risk_portfolio_state`` rows from
Postgres (durable). At runtime it is updated on every ``fill_report`` from
Execution. The Risk Agent emits a ``position_delta`` after each update so
Monitor and Orchestrator stay in sync (durable via outbox).
"""

from __future__ import annotations

import datetime
from collections import defaultdict
from dataclasses import dataclass, field
from typing import Any
from zoneinfo import ZoneInfo

# F-F-06: the per-day risk cap rolls at the U.S. equity market's session
# boundary, not at UTC midnight. ``America/New_York`` honours the DST shift
# automatically (00:00 EDT == 04:00 UTC summer / 05:00 UTC winter), so a
# Risk pod that starts up at 23:30 ET correctly counts the next 30m on the
# *current* trading day, not tomorrow's.
_TRADING_DAY_TZ = ZoneInfo("America/New_York")


@dataclass
class OpenPosition:
    """A single open position (combo).

    Attributes:
        trade_id: UUID4 trade identifier (FK to trade_ledger).
        signal_id: Originating signal ID.
        sleeve_id: Sleeve.
        underlying: Symbol e.g. ``"SPY"``.
        contracts: Signed integer (positive = long combo, negative = short).
        cost_basis: Dollars committed (positive = debit, negative = credit).
        delta: Net combo delta per contract (greek).
        vega: Net combo vega per contract (greek).
        opened_at: When the position was opened.
        last_event_at: Last update.
    """

    trade_id: str
    signal_id: str
    sleeve_id: str
    underlying: str
    contracts: int
    cost_basis: float
    delta: float = 0.0
    vega: float = 0.0
    opened_at: datetime.datetime = field(
        default_factory=lambda: datetime.datetime.now(tz=datetime.UTC)
    )
    last_event_at: datetime.datetime = field(
        default_factory=lambda: datetime.datetime.now(tz=datetime.UTC)
    )
    status: str = "filled"

    @property
    def gross_dollars(self) -> float:
        """Absolute dollars committed (cost basis magnitude)."""
        return abs(self.cost_basis)


@dataclass
class PortfolioSnapshot:
    """Aggregate exposure for cap evaluation.

    All dollar values are absolute (positive). Delta and vega keep their sign.
    """

    aum: float
    bp_used_dollars: float
    bp_remaining_dollars: float
    gross_delta: float
    net_delta: float
    gross_vega: float
    per_underlying_dollars: dict[str, float]
    per_sleeve_dollars: dict[str, float]
    per_day_risk_dollars: float
    open_positions_count: int


class PortfolioState:
    """In-memory book + Greeks tracker.

    Thread-safety: this object is single-task by construction (only the
    main Risk task mutates it). All callers run inside the asyncio loop.
    """

    def __init__(self, aum: float, total_buying_power: float | None = None) -> None:
        """Initialise an empty book.

        Args:
            aum: Starting AUM in dollars.
            total_buying_power: Total broker buying power. Defaults to AUM
                (assumes 1x reg-T cash equivalent until the broker connector
                surfaces real BP).
        """
        self._aum: float = aum
        self._total_bp: float = total_buying_power if total_buying_power is not None else aum
        self._positions: dict[str, OpenPosition] = {}
        # Daily risk burn — reset per UTC trading day. Tracks dollars
        # committed *today*, used for the per-day cap.
        self._daily_risk_dollars: float = 0.0
        # F-F-06: daily reset is keyed off Eastern (NYSE) date, not UTC.
        self._daily_risk_date: datetime.date = datetime.datetime.now(tz=_TRADING_DAY_TZ).date()

    # ------------------------------------------------------------------
    # Mutators
    # ------------------------------------------------------------------

    def set_aum(self, aum: float) -> None:
        """Update AUM (e.g. after an allocation_update with new total_capital)."""
        self._aum = aum
        # If buying power was tracking AUM, keep it aligned
        self._total_bp = max(self._total_bp, aum)

    def set_buying_power(self, total_bp: float) -> None:
        """Update broker-reported total buying power."""
        self._total_bp = total_bp

    def reserve_pending(
        self,
        *,
        trade_id: str,
        signal_id: str,
        sleeve_id: str,
        underlying: str,
        contracts: int,
        cost_basis: float,
    ) -> OpenPosition:
        """Reserve buying power for an approved-but-not-yet-filled trade.

        Stored in the open-positions map with ``status="approved"``. On a
        subsequent ``fill_report`` we move it to ``filled``. On rejection
        / cancellation we remove it.

        Args:
            trade_id: UUID4 from trade_approval.
            signal_id: signal_id.
            sleeve_id: sleeve_id.
            underlying: symbol.
            contracts: contract count.
            cost_basis: absolute capital reserved.

        Returns:
            The newly created (or updated) :class:`OpenPosition`.
        """
        self._roll_daily_risk_if_needed()
        pos = OpenPosition(
            trade_id=trade_id,
            signal_id=signal_id,
            sleeve_id=sleeve_id,
            underlying=underlying,
            contracts=contracts,
            cost_basis=cost_basis,
            status="approved",
        )
        self._positions[trade_id] = pos
        self._daily_risk_dollars += abs(cost_basis)
        return pos

    def release_pending(self, trade_id: str) -> None:
        """Release a reservation if the trade was rejected/cancelled.

        Idempotent — unknown trade_ids are ignored.
        """
        pos = self._positions.pop(trade_id, None)
        if pos is not None:
            self._daily_risk_dollars = max(0.0, self._daily_risk_dollars - abs(pos.cost_basis))

    def apply_fill(
        self,
        *,
        trade_id: str,
        signal_id: str,
        sleeve_id: str,
        underlying: str,
        fill_quantity: int,
        fill_price: float,
        contract_multiplier: float = 100.0,
        delta_per_contract: float = 0.0,
        vega_per_contract: float = 0.0,
    ) -> OpenPosition:
        """Apply a fill_report to the book.

        If the trade was previously reserved (``approved`` state), we keep
        the same trade_id and update cost basis to actual fill economics.
        If we never saw the approval (rare race), we create a fresh row.

        Returns:
            The updated :class:`OpenPosition`.
        """
        self._roll_daily_risk_if_needed()
        cost = float(fill_quantity) * fill_price * contract_multiplier
        existing = self._positions.get(trade_id)
        if existing is not None:
            # Adjust daily risk: subtract old reservation, add real cost
            self._daily_risk_dollars -= abs(existing.cost_basis)
            existing.contracts = fill_quantity
            existing.cost_basis = cost
            existing.delta = delta_per_contract * fill_quantity
            existing.vega = vega_per_contract * fill_quantity
            existing.signal_id = signal_id
            existing.sleeve_id = sleeve_id
            existing.underlying = underlying
            existing.status = "filled"
            existing.last_event_at = datetime.datetime.now(tz=datetime.UTC)
            self._daily_risk_dollars += abs(cost)
            return existing
        pos = OpenPosition(
            trade_id=trade_id,
            signal_id=signal_id,
            sleeve_id=sleeve_id,
            underlying=underlying,
            contracts=fill_quantity,
            cost_basis=cost,
            delta=delta_per_contract * fill_quantity,
            vega=vega_per_contract * fill_quantity,
            status="filled",
        )
        self._positions[trade_id] = pos
        self._daily_risk_dollars += abs(cost)
        return pos

    def close_position(self, trade_id: str) -> None:
        """Remove a position from the book (closed manually / expired)."""
        self._positions.pop(trade_id, None)

    # ------------------------------------------------------------------
    # Queries
    # ------------------------------------------------------------------

    def per_underlying_dollars(self) -> dict[str, float]:
        """Map underlying → absolute dollars committed."""
        out: dict[str, float] = defaultdict(float)
        for p in self._positions.values():
            out[p.underlying] += p.gross_dollars
        return dict(out)

    def per_sleeve_dollars(self) -> dict[str, float]:
        """Map sleeve_id → absolute dollars committed."""
        out: dict[str, float] = defaultdict(float)
        for p in self._positions.values():
            out[p.sleeve_id] += p.gross_dollars
        return dict(out)

    def gross_delta(self) -> float:
        """Sum of |delta| across all positions."""
        return sum(abs(p.delta) for p in self._positions.values())

    def net_delta(self) -> float:
        """Signed sum of delta."""
        return sum(p.delta for p in self._positions.values())

    def gross_vega(self) -> float:
        """Sum of |vega|."""
        return sum(abs(p.vega) for p in self._positions.values())

    def buying_power_used(self) -> float:
        """Total absolute capital committed."""
        return sum(p.gross_dollars for p in self._positions.values())

    def buying_power_remaining(self) -> float:
        """Buying power left = total BP - currently used."""
        return max(0.0, self._total_bp - self.buying_power_used())

    def daily_risk_dollars(self) -> float:
        """Dollars committed (approved or filled) today."""
        self._roll_daily_risk_if_needed()
        return self._daily_risk_dollars

    def aum(self) -> float:
        """Current AUM in dollars."""
        return self._aum

    def positions_for_underlying(self, underlying: str) -> list[OpenPosition]:
        """All open positions on a given underlying."""
        return [p for p in self._positions.values() if p.underlying == underlying]

    def positions_for_sleeve(self, sleeve_id: str) -> list[OpenPosition]:
        """All open positions in a given sleeve."""
        return [p for p in self._positions.values() if p.sleeve_id == sleeve_id]

    def get_position(self, trade_id: str) -> OpenPosition | None:
        """Look up a single position by trade_id."""
        return self._positions.get(trade_id)

    def snapshot(self) -> PortfolioSnapshot:
        """Build a :class:`PortfolioSnapshot` for cap evaluation."""
        return PortfolioSnapshot(
            aum=self._aum,
            bp_used_dollars=self.buying_power_used(),
            bp_remaining_dollars=self.buying_power_remaining(),
            gross_delta=self.gross_delta(),
            net_delta=self.net_delta(),
            gross_vega=self.gross_vega(),
            per_underlying_dollars=self.per_underlying_dollars(),
            per_sleeve_dollars=self.per_sleeve_dollars(),
            per_day_risk_dollars=self.daily_risk_dollars(),
            open_positions_count=len(self._positions),
        )

    # ------------------------------------------------------------------
    # Internals
    # ------------------------------------------------------------------

    def _roll_daily_risk_if_needed(self) -> None:
        """Reset the daily risk counter if the trading-day date has advanced.

        F-F-06: previously this rolled on UTC midnight which is 19:00 ET
        winter / 20:00 ET summer -- i.e. mid-session, which is wrong for a
        per-day risk cap. Now keyed off ``America/New_York`` so the counter
        rolls at 00:00 ET regardless of DST.
        """
        today = datetime.datetime.now(tz=_TRADING_DAY_TZ).date()
        if today != self._daily_risk_date:
            self._daily_risk_date = today
            self._daily_risk_dollars = 0.0

    def to_dict(self) -> dict[str, Any]:
        """JSON-serialisable summary used in logs and tests."""
        return {
            "aum": self._aum,
            "total_bp": self._total_bp,
            "open_positions": len(self._positions),
            "bp_used": self.buying_power_used(),
            "bp_remaining": self.buying_power_remaining(),
            "gross_delta": self.gross_delta(),
            "net_delta": self.net_delta(),
            "gross_vega": self.gross_vega(),
            "per_underlying": self.per_underlying_dollars(),
            "per_sleeve": self.per_sleeve_dollars(),
            "daily_risk_dollars": self.daily_risk_dollars(),
        }
