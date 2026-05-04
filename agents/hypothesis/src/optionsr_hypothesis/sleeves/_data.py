"""Data-adapter Protocol used by sleeve scanners.

Sleeves consume two kinds of data:

* **Market features** -- EMA stack alignment, B3-Ensemble score, IV
  percentile, GEX flag, etc. In the production wiring these flow through
  the feature store fed by ``libs/optionsr_data`` adapters (Massive for
  research, IBKR for live, ThetaData for tick).
* **Option-chain micro-structure** -- the per-leg delta / vega and the
  combo bid/ask spread Risk consumes via the v2 candidate fields.

Wiring the live adapters is a Phase-1 task tracked separately. To keep
each fine-tuned scanner self-contained, this module defines a small
``DataAdapter`` Protocol and a deterministic
:class:`StubDataAdapter` so tests don't need to touch the network.

The Protocol is *additive*: each scanner only calls the methods it
needs, and the stub provides reasonable defaults derived from a SHA-256
of the (symbol, as_of) pair. That keeps replays bit-identical.

Per Master Plan v2 §2.3 + Sleeve Research Plan §1.1.3 (signal stack)
and §1.1.4 (tenor/structure recommendation).
"""

from __future__ import annotations

import dataclasses
import datetime
import hashlib
from typing import Protocol, runtime_checkable


@dataclasses.dataclass(frozen=True)
class EmaStackSnapshot:
    """8/13/21/34/55/89 EMA values + their slope-signs.

    ``aligned`` is True iff all six values are in strict ascending order
    AND all slopes are non-negative. Sleeve A uses this as a hard gate.
    """

    ema8: float
    ema13: float
    ema21: float
    ema34: float
    ema55: float
    ema89: float
    aligned: bool
    all_slopes_positive: bool


@dataclasses.dataclass(frozen=True)
class EnsembleScore:
    """B3-Ensemble composite score plus the per-lookback breakdown.

    ``per_lookback`` keys are the trading-day lookbacks ``"10"``,
    ``"20"``, ``"40"``, ``"60"``, ``"120"``. ``ensemble`` is the
    equal-weight mean.
    """

    ensemble: float
    per_lookback: dict[str, float]


@dataclasses.dataclass(frozen=True)
class ChainQuote:
    """Single-leg NBBO snapshot used to build the combo."""

    strike: float
    right: str  # "C" | "P"
    expiry: datetime.date
    bid: float
    ask: float
    delta: float
    vega: float

    @property
    def mid(self) -> float:
        return (self.bid + self.ask) / 2.0

    @property
    def spread_pct(self) -> float:
        if self.mid <= 0:
            return 1.0
        return max(0.0, (self.ask - self.bid) / self.mid)


@runtime_checkable
class DataAdapter(Protocol):
    """The minimum surface a sleeve scanner reads from market data.

    Real wiring lands later; this Protocol exists so the Sleeve A
    implementation can be unit-tested deterministically today and
    swapped onto the Massive + IBKR + UW stack with no behaviour
    change.
    """

    def ema_stack(self, symbol: str, as_of: datetime.datetime) -> EmaStackSnapshot:
        """Return the 6-EMA stack snapshot for *symbol* at *as_of*."""

    def b3_ensemble(self, symbol: str, as_of: datetime.datetime) -> EnsembleScore:
        """Return the B3-Ensemble score (5 lookbacks) for *symbol*."""

    def iv_percentile_30d(self, symbol: str, as_of: datetime.datetime) -> float:
        """Return the trailing-252d 30d-IV percentile for *symbol* (0..100)."""

    def gex_environment(self, symbol: str, as_of: datetime.datetime) -> str:
        """Return ``"positive"`` | ``"negative"`` | ``"neutral"``."""

    def days_to_next_earnings(self, symbol: str, as_of: datetime.datetime) -> int | None:
        """Days from *as_of* to the next earnings event, or ``None`` if unknown."""

    def atm_call_quote(self, symbol: str, as_of: datetime.datetime, target_dte: int) -> ChainQuote:
        """Return the ATM (~50Δ) call quote near *target_dte*."""

    def otm_call_quote(
        self, symbol: str, as_of: datetime.datetime, target_dte: int, width: float
    ) -> ChainQuote:
        """Return the call quote *width* dollars OTM of ATM (~25-35Δ)."""

    def put_quote(
        self,
        symbol: str,
        as_of: datetime.datetime,
        target_dte: int,
        target_delta: float,
    ) -> ChainQuote:
        """Return a put quote near the absolute *target_delta* (e.g. 0.35 → 35Δ put).

        Used by Sleeve A2 (Bearish Trend Continuation) to construct long
        puts and put debit verticals. Delta is supplied as the *absolute*
        magnitude; the returned :class:`ChainQuote.delta` is signed
        negative (puts have negative delta).
        """

    def passes_uw_filter(self, candidate: dict[str, object]) -> bool:
        """UW kill-or-pass filter (per Locked Rule: filter, never trigger)."""


# ---------------------------------------------------------------------------
# Deterministic stub
# ---------------------------------------------------------------------------


def _det01(*parts: object) -> float:
    """Map *parts* to a deterministic float in ``[0, 1)``."""
    h = hashlib.sha256("|".join(str(p) for p in parts).encode("utf-8")).digest()
    return (int.from_bytes(h[:4], "big") % 10_000) / 10_000.0


@dataclasses.dataclass(frozen=True)
class StubDataAdapter:
    """Deterministic adapter used by tests and the Phase-0 dispatcher.

    Every method is pure: SHA-256 of ``(symbol, as_of, role)`` produces
    a value in ``[0, 1)`` which is then mapped to a plausible feature
    range. The same (symbol, as_of) tuple ALWAYS produces the same
    output, so scanner replay is bit-identical.

    Knobs:

    * ``ema_aligned_when`` -- predicate ``(symbol) -> bool`` overriding
      the default (every symbol with score > 0.30). Tests use this to
      force "stack aligned"/"stack not aligned" branches without
      crafting hashes.
    * ``earnings_in_days`` -- explicit override. ``-1`` means "no
      earnings inside the universe".
    * ``iv_percentile`` -- override IV percentile across the board.
    * ``gex`` -- override GEX environment.
    * ``ensemble_score_override`` -- force the ensemble result so the
      ≥10 gate test branches deterministically.
    * ``uw_passes`` -- UW filter result (default True).
    """

    ema_force_aligned: bool | None = None
    earnings_in_days: int | None = None
    iv_percentile: float | None = None
    gex: str | None = None
    ensemble_score_override: float | None = None
    uw_passes: bool = True
    spread_pct_override: float | None = None

    def ema_stack(self, symbol: str, as_of: datetime.datetime) -> EmaStackSnapshot:
        d = _det01(symbol, as_of.isoformat(), "ema")
        # Build a synthetic ascending stack centred on $100.
        base = 100.0
        emas = [base * (1.0 + 0.01 * (5 - i) + 0.005 * d) for i in range(6)]
        aligned = self.ema_force_aligned if self.ema_force_aligned is not None else d > 0.30
        if aligned:
            # Force ascending: ema8 > ema13 > ... > ema89
            emas = sorted(emas, reverse=True)
            slopes_pos = True
        else:
            # Scramble -- break alignment.
            emas = list(reversed(emas))
            slopes_pos = False
        return EmaStackSnapshot(
            ema8=emas[0],
            ema13=emas[1],
            ema21=emas[2],
            ema34=emas[3],
            ema55=emas[4],
            ema89=emas[5],
            aligned=aligned,
            all_slopes_positive=slopes_pos,
        )

    def b3_ensemble(self, symbol: str, as_of: datetime.datetime) -> EnsembleScore:
        if self.ensemble_score_override is not None:
            score = self.ensemble_score_override
        else:
            d = _det01(symbol, as_of.isoformat(), "b3")
            # Map [0,1) → [6, 16] so most symbols clear the ≥10 gate.
            score = 6.0 + d * 10.0
        per = {
            "10": score - 0.5,
            "20": score - 0.2,
            "40": score,
            "60": score + 0.1,
            "120": score + 0.2,
        }
        return EnsembleScore(ensemble=round(score, 4), per_lookback=per)

    def iv_percentile_30d(self, symbol: str, as_of: datetime.datetime) -> float:
        if self.iv_percentile is not None:
            return float(self.iv_percentile)
        d = _det01(symbol, as_of.isoformat(), "iv")
        # 20..70 -- usually below the 60th-pct threshold.
        return 20.0 + d * 50.0

    def gex_environment(self, symbol: str, as_of: datetime.datetime) -> str:
        if self.gex is not None:
            return self.gex
        d = _det01(symbol, as_of.isoformat(), "gex")
        if d < 0.4:
            return "negative"
        if d < 0.7:
            return "neutral"
        return "positive"

    def days_to_next_earnings(self, symbol: str, as_of: datetime.datetime) -> int | None:
        if self.earnings_in_days is not None:
            # -1 sentinel means "no earnings in window"
            return None if self.earnings_in_days < 0 else self.earnings_in_days
        d = _det01(symbol, as_of.isoformat(), "earn")
        # 50..140 days away -- default puts earnings safely outside the
        # 30-45 DTE Sleeve A window. Tests force-override via
        # ``earnings_in_days`` when they want to exercise the gate.
        return int(50 + d * 90)

    def atm_call_quote(self, symbol: str, as_of: datetime.datetime, target_dte: int) -> ChainQuote:
        d = _det01(symbol, as_of.isoformat(), "atm", target_dte)
        spot = 100.0 + d * 50.0
        strike = round(spot)  # ATM
        expiry = (as_of + datetime.timedelta(days=target_dte)).date()
        mid = max(0.50, 0.04 * spot)
        spread = (
            self.spread_pct_override if self.spread_pct_override is not None else 0.04 + d * 0.04
        )
        half = mid * spread / 2.0
        return ChainQuote(
            strike=float(strike),
            right="C",
            expiry=expiry,
            bid=round(mid - half, 2),
            ask=round(mid + half, 2),
            delta=round(0.50, 4),
            vega=round(0.10 + d * 0.05, 4),
        )

    def otm_call_quote(
        self, symbol: str, as_of: datetime.datetime, target_dte: int, width: float
    ) -> ChainQuote:
        d = _det01(symbol, as_of.isoformat(), "otm", target_dte, width)
        spot = 100.0 + d * 50.0
        strike = round(spot + width)
        expiry = (as_of + datetime.timedelta(days=target_dte)).date()
        mid = max(0.20, 0.02 * spot)
        spread = (
            self.spread_pct_override if self.spread_pct_override is not None else 0.05 + d * 0.05
        )
        half = mid * spread / 2.0
        return ChainQuote(
            strike=float(strike),
            right="C",
            expiry=expiry,
            bid=round(mid - half, 2),
            ask=round(mid + half, 2),
            delta=round(0.30, 4),
            vega=round(0.07 + d * 0.04, 4),
        )

    def put_quote(
        self,
        symbol: str,
        as_of: datetime.datetime,
        target_dte: int,
        target_delta: float,
    ) -> ChainQuote:
        """Synthetic put quote near *target_delta* (absolute, e.g. 0.35).

        Strike is derived from a synthetic spot ($100 + d*50) with a put
        skew approximation: lower strike for lower-delta (further OTM)
        puts. Mid scales with both delta magnitude and IV-percentile
        override (when present). The returned ``delta`` is signed
        negative (a 35Δ put returns ``delta = -0.35``).
        """
        d = _det01(symbol, as_of.isoformat(), "put", target_dte, target_delta)
        spot = 100.0 + d * 50.0
        # Lower target delta → further OTM → lower strike. Linear approximation
        # works for the tests; live wiring uses Black-Scholes-implied strike.
        strike = round(spot * (1.0 - 0.30 * (0.50 - target_delta)))
        expiry = (as_of + datetime.timedelta(days=target_dte)).date()
        # Premium scales linearly with delta magnitude; lift slightly when
        # an IV-percentile override pushes the front of the surface up.
        iv_lift = 1.0
        if self.iv_percentile is not None:
            iv_lift = 1.0 + max(0.0, (self.iv_percentile - 50.0) / 100.0)
        mid = max(0.30, 0.06 * spot * target_delta * iv_lift)
        spread = (
            self.spread_pct_override if self.spread_pct_override is not None else 0.04 + d * 0.04
        )
        half = mid * spread / 2.0
        return ChainQuote(
            strike=float(strike),
            right="P",
            expiry=expiry,
            bid=round(max(0.05, mid - half), 2),
            ask=round(mid + half, 2),
            delta=round(-target_delta, 4),  # puts: negative delta
            vega=round(0.06 + d * 0.05, 4),
        )

    def passes_uw_filter(self, candidate: dict[str, object]) -> bool:
        return self.uw_passes


__all__ = [
    "ChainQuote",
    "DataAdapter",
    "EmaStackSnapshot",
    "EnsembleScore",
    "StubDataAdapter",
]
