"""Signal engine — the heart of Sleeve A.

Computes all 7 TOS indicators on a bar window and produces a per-bar
:class:`SignalState` with:

* per-indicator value + ``"fire" | "hold" | "null"`` signal,
* weighted confluence score in [0, 1],
* placeholder regime (constant ``"trend_up"`` for now — Phase 2 wires
  the HMM regime classifier here),
* the EMA stack used for the lookback ribbon (10/20/60/120/252).

Indicator weights are aligned with the cockpit mock weights so the
visualisation reads sensibly:

    quant_pivots   0.12
    momentum_cont  0.18
    reversal       0.10
    raf            0.18
    ten_x          0.16
    hilo_pro       0.13
    squeeze_ultra  0.13
    -------------- 1.00

Total = 1.0; confluence = sum of weights for indicators whose signal is
``"fire"``. This means a confluence of 0.5+ is what the decision engine
uses as the entry trigger band, matching the existing JS mock.

Per the docs in ``experiments/sleeve_a/003_backtest_design.md`` §5.1,
Sleeve A also requires a multi-lookback EMA ensemble agree-count ≥ 4 on
[20, 60, 120, 252]. We compute that here and expose it as
``ema_stack_aligned`` plus the individual EMA values.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Literal, cast

import pandas as pd
import structlog
from optionsr_core.indicators import (
    B3Ensemble,
    EmaFibStack,
    HiLoPro,
    MomentumContinuation,
    QuantPivots,
    ReadyAimFire,
    ReversalSignals,
    SqueezeUltra,
    TenXBars,
)
from optionsr_core.indicators.b3_ensemble import B3Score
from optionsr_core.indicators.ema_fib_stack import FibStack

logger = structlog.get_logger(__name__)

IndicatorKey = Literal[
    "quant_pivots",
    "momentum_cont",
    "reversal",
    "raf",
    "ten_x",
    "hilo_pro",
    "squeeze_ultra",
]

INDICATOR_KEYS: tuple[IndicatorKey, ...] = (
    "quant_pivots",
    "momentum_cont",
    "reversal",
    "raf",
    "ten_x",
    "hilo_pro",
    "squeeze_ultra",
)

INDICATOR_WEIGHTS: dict[IndicatorKey, float] = {
    "quant_pivots": 0.12,
    "momentum_cont": 0.18,
    "reversal": 0.10,
    "raf": 0.18,
    "ten_x": 0.16,
    "hilo_pro": 0.13,
    "squeeze_ultra": 0.13,
}

Regime = Literal["trend_up", "trend_down", "chop", "vol_expansion"]
SignalLabel = Literal["fire", "hold", "null"]


@dataclass(frozen=True)
class IndicatorState:
    """Per-bar indicator snapshot — matches the cockpit ReplayBar TS type."""

    value: float
    signal: SignalLabel
    weight: float


@dataclass(frozen=True)
class SignalState:
    """All signal data for a single bar."""

    ts: pd.Timestamp
    symbol: str
    open: float
    high: float
    low: float
    close: float
    volume: int

    regime: Regime
    indicators: dict[IndicatorKey, IndicatorState]
    confluence_score: float
    sleeves_qualified: list[str]

    # EMAs for the cockpit lookback ribbon overlay.
    ema_10: float
    ema_20: float
    ema_60: float
    ema_120: float
    ema_252: float

    # Multi-lookback gate state used by Sleeve A entry rules.
    ema_stack_aligned: bool
    trend_ensemble_agree_count: int

    # Strict EMA Fib Stack [8,13,21,34,55,89] — Phase 1.1 entry-trigger
    # filter for Sleeve A (Lock 1 cross-cutting follow-up #3).
    # Direction: "bullish" | "bearish" | "neutral".
    fib_stack_direction: str = "neutral"
    fib_stack_aligned: bool = False
    # Source timeframe of the stack (e.g. "1d"). Wired so multi-timeframe
    # confirmation can be added without breaking the bar schema.
    stack_timeframe: str = "1d"

    # B3-Ensemble capitulation score (Phase 1.1). Surfaced for Sleeve B3
    # entry decisions and cockpit visualization. -1 if not computed.
    b3_ensemble_score: float = -1.0
    b3_iv_rank: float = 0.5
    b3_sector_breadth: float = 0.0
    b3_signal_fired: bool = False

    # Engine-level metadata used by downstream stages (kept here so the
    # decision engine doesn't have to recompute).
    extras: dict[str, float] = field(default_factory=dict)


class SignalEngine:
    """Compute the 7 indicators + EMA stack + confluence for a panel.

    Usage:

    >>> engine = SignalEngine()
    >>> states = engine.compute(df, symbol="NVDA")

    The engine is **stateless** w.r.t. backtest progression — all indicator
    math is vectorized on the full panel up-front. The per-bar event loop
    in :class:`Backtest` iterates over the resulting list of
    :class:`SignalState` snapshots in order, never reading ahead.

    Phase 2 hook: replace the constant ``"trend_up"`` regime with the
    HMM-classifier output. The classifier is wired in
    :meth:`_regime_for_bar` — currently a placeholder.
    """

    def __init__(
        self,
        weights: dict[IndicatorKey, float] | None = None,
        *,
        stack_timeframe: str = "1d",
        compute_b3: bool = True,
    ) -> None:
        self._weights: dict[IndicatorKey, float] = dict(weights or INDICATOR_WEIGHTS)
        # Sanity: weights must sum to ~1.0 — confluence math assumes it.
        total = sum(self._weights.values())
        if not 0.99 <= total <= 1.01:
            raise ValueError(f"indicator weights must sum to ~1.0, got {total:.4f}")
        self._indicators: dict[IndicatorKey, object] = {
            "quant_pivots": QuantPivots(),
            "momentum_cont": MomentumContinuation(),
            "reversal": ReversalSignals(),
            "raf": ReadyAimFire(),
            "ten_x": TenXBars(),
            "hilo_pro": HiLoPro(),
            "squeeze_ultra": SqueezeUltra(),
        }
        # Phase 1.1 indicators (not part of the 7-indicator confluence;
        # surfaced as side-channel state on each SignalState bar).
        self._fib_stack = EmaFibStack()
        self._b3 = B3Ensemble() if compute_b3 else None
        self._stack_timeframe = stack_timeframe

    # -- main entry --------------------------------------------------

    def compute(self, df: pd.DataFrame, symbol: str) -> list[SignalState]:
        """Compute per-bar signal states for the panel.

        Args:
            df: OHLCV DataFrame matching the loader contract.
            symbol: Symbol carried into each :class:`SignalState`.

        Returns:
            One :class:`SignalState` per bar, in order.
        """
        if df.empty:
            return []

        # 1) Compute every indicator once (vectorized in optionsr_core).
        ind_values: dict[IndicatorKey, pd.Series] = {}
        for key, ind in self._indicators.items():
            res = ind.compute(df)  # type: ignore[attr-defined]
            # Every IndicatorResult.values is a pandas Series indexed
            # the same as df. Some indicators return non-trivial values
            # (e.g. quant_pivots returns period_open). For "value"
            # purposes in the cockpit we use the result.values directly —
            # the per-bar `.signal` is what gates trades.
            ind_values[key] = res.values

        # 2) Compute the per-bar fire/hold/null signal label per indicator.
        signal_labels: dict[IndicatorKey, pd.Series] = {
            "quant_pivots": _quant_pivots_signal(df, ind_values["quant_pivots"]),
            "momentum_cont": _ternary_signal(ind_values["momentum_cont"], fire_at=1),
            "reversal": _ternary_signal(ind_values["reversal"], fire_at=1),
            "raf": _raf_signal(ind_values["raf"]),
            "ten_x": _ternary_signal(ind_values["ten_x"], fire_at=1),
            "hilo_pro": _ternary_signal(ind_values["hilo_pro"], fire_at=1),
            "squeeze_ultra": _ternary_signal(ind_values["squeeze_ultra"], fire_at=1),
        }

        # 3) EMAs for the lookback ribbon. Use the canonical Sleeve A
        # ensemble lookback set.
        # Locked 2026-05-01: TS-momentum set per Moskowitz-Ooi-Pedersen (2012);
        # see optionsr_bt.ensemble.MANDATORY_ENSEMBLES["trend"].
        ema_lookbacks = (20, 60, 120, 252)
        emas = {n: df["close"].ewm(span=n, adjust=False).mean() for n in ema_lookbacks}

        # 4) Multi-lookback ensemble agree-count.
        # A lookback "agrees" if the close is above its own EMA AND the
        # EMA itself is rising vs the prior bar (i.e. positive trend
        # score). This is the simple-but-defensible reading of
        # 003_backtest_design.md §5.3.
        agree_series = pd.DataFrame(index=df.index)
        for n in ema_lookbacks:
            ema = emas[n]
            ema_rising = ema.diff() > 0
            above_ema = df["close"] > ema
            agree_series[str(n)] = (above_ema & ema_rising).astype(int)
        agree_count = agree_series.sum(axis=1).astype(int)

        # Strict EMA stack aligned & rising: 8 < 13 < 21 < 34 < 55 < 89,
        # all rising. We approximate with the canonical lookback set
        # (locked 2026-05-01): close > ema20 > ema60 > ema120 > ema252,
        # plus ema20 rising. The 10-day was dropped from the trend
        # ensemble per the Moskowitz-Ooi-Pedersen TS-momentum set.
        stack_ordered = (
            (df["close"] > emas[20])
            & (emas[20] > emas[60])
            & (emas[60] > emas[120])
            & (emas[120] > emas[252])
        )
        stack_aligned = stack_ordered & (emas[20].diff() > 0)

        # 4b) Phase 1.1: Strict EMA Fib Stack [8,13,21,34,55,89]. Used as a
        # standalone confirmation gate. Fib stack direction (bullish |
        # bearish | neutral) is set per bar.
        fib_stack_by_ts = self._fib_stack.compute(df)  # dict[ts -> FibStack]

        # 4c) Phase 1.1: B3-Ensemble capitulation score.
        # Computed unconditionally when enabled — Sleeve B3 entry logic
        # consumes b3_signal_fired, gated by IV rank and sector breadth.
        b3_by_ts: dict[pd.Timestamp, B3Score] = {}
        if self._b3 is not None:
            b3_by_ts = self._b3.compute(df)

        fib_stack_by_ts_typed: dict[pd.Timestamp, FibStack] = fib_stack_by_ts

        # 5) Confluence per bar.
        weights = self._weights
        confluence = pd.Series(0.0, index=df.index)
        for key in INDICATOR_KEYS:
            confluence = confluence + (signal_labels[key].eq("fire").astype(float) * weights[key])
        # Clamp into [0, 1] (numerical guard).
        confluence = confluence.clip(lower=0.0, upper=1.0)

        # 6) Volume confluence — used by the entry trigger (pullback or
        # breakout on volume ≥ 1.3 x 20-bar avg).
        vol_avg_20 = df["volume"].rolling(20, min_periods=1).mean()
        vol_surge = (df["volume"] >= 1.3 * vol_avg_20).astype(bool)

        # 20-bar high breakout flag — compare to PRIOR 20-bar high
        # (shift by 1) so the current bar's own high doesn't preempt the
        # comparison.
        high_20_prior = df["high"].shift(1).rolling(20, min_periods=1).max()
        breakout_20 = df["close"] > high_20_prior

        # ATR(14) — used by the pullback-distance check.
        prev_close = df["close"].shift(1)
        tr = pd.concat(
            [
                df["high"] - df["low"],
                (df["high"] - prev_close).abs(),
                (df["low"] - prev_close).abs(),
            ],
            axis=1,
        ).max(axis=1)
        atr14 = tr.rolling(14, min_periods=1).mean()
        # Pullback within 0.5 x ATR of EMA21 (we use ema20 here as the
        # canonical short EMA in the ensemble).
        pullback_to_ema = (df["close"] - emas[20]).abs() <= 0.5 * atr14

        # 7) Build the per-bar list.
        out: list[SignalState] = []
        ts_index = df.index
        opens = df["open"].to_numpy()
        highs = df["high"].to_numpy()
        lows = df["low"].to_numpy()
        closes = df["close"].to_numpy()
        volumes = df["volume"].to_numpy()

        for i, ts in enumerate(ts_index):
            inds: dict[IndicatorKey, IndicatorState] = {}
            for key in INDICATOR_KEYS:
                raw_value = ind_values[key].iloc[i]
                inds[key] = IndicatorState(
                    value=float(raw_value) if pd.notna(raw_value) else 0.0,
                    signal=cast(SignalLabel, signal_labels[key].iloc[i]),
                    weight=weights[key],
                )

            score = float(confluence.iloc[i])
            sleeves_qualified = ["A"] if score >= 0.5 else []

            extras = {
                "vol_surge": float(bool(vol_surge.iloc[i])),
                "breakout_20": float(bool(breakout_20.iloc[i])),
                "pullback_to_ema": float(bool(pullback_to_ema.iloc[i])),
                "atr14": float(atr14.iloc[i]) if pd.notna(atr14.iloc[i]) else 0.0,
            }

            # Phase 1.1: Fib stack state at this bar.
            # Map FibStack.state (bull|bear|mixed|none) to cockpit-friendly
            # direction labels (bullish|bearish|neutral). aligned == True
            # only when the strict chain is fully ordered AND all-rising/falling.
            fib = fib_stack_by_ts_typed.get(pd.Timestamp(ts))
            if fib is not None:
                if fib.state == "bull":
                    fib_dir = "bullish"
                    fib_aligned = bool(fib.bull_aligned and fib.all_rising)
                elif fib.state == "bear":
                    fib_dir = "bearish"
                    fib_aligned = bool(fib.bear_aligned and fib.all_falling)
                else:
                    fib_dir = "neutral"
                    fib_aligned = False
            else:
                fib_dir = "neutral"
                fib_aligned = False

            # Phase 1.1: B3-Ensemble fields. Compute fired-state via the
            # indicator's own gate logic (Lock 7+8+10 thresholds).
            b3: B3Score | None = b3_by_ts.get(pd.Timestamp(ts)) if b3_by_ts else None
            if b3 is not None and self._b3 is not None:
                b3_score = float(b3.ensemble_score)
                b3_iv = float(b3.gate_iv_rank)
                b3_breadth = float(b3.gate_sector_breadth)
                b3_fired = bool(self._b3.fires(b3))
            else:
                b3_score = -1.0
                b3_iv = 0.5
                b3_breadth = 0.0
                b3_fired = False

            out.append(
                SignalState(
                    ts=pd.Timestamp(ts),
                    symbol=symbol,
                    open=float(opens[i]),
                    high=float(highs[i]),
                    low=float(lows[i]),
                    close=float(closes[i]),
                    volume=int(volumes[i]),
                    regime=self._regime_for_bar(i, df, agree_count),
                    indicators=inds,
                    confluence_score=score,
                    sleeves_qualified=sleeves_qualified,
                    # ema_10 retained for cockpit replay schema compatibility;
                    # backfilled with ema_20 since the 10-day window is no
                    # longer in the trend ensemble. v1.1: drop from schema.
                    ema_10=float(emas[20].iloc[i]),
                    ema_20=float(emas[20].iloc[i]),
                    ema_60=float(emas[60].iloc[i]),
                    ema_120=float(emas[120].iloc[i]),
                    ema_252=float(emas[252].iloc[i]),
                    ema_stack_aligned=bool(stack_aligned.iloc[i]),
                    trend_ensemble_agree_count=int(agree_count.iloc[i]),
                    fib_stack_direction=fib_dir,
                    fib_stack_aligned=fib_aligned,
                    stack_timeframe=self._stack_timeframe,
                    b3_ensemble_score=b3_score,
                    b3_iv_rank=b3_iv,
                    b3_sector_breadth=b3_breadth,
                    b3_signal_fired=b3_fired,
                    extras=extras,
                )
            )

        logger.debug(
            "signal_engine.compute_done",
            symbol=symbol,
            n_bars=len(out),
        )
        return out

    # -- regime classifier (Phase 2 hook) ----------------------------

    def _regime_for_bar(
        self,
        i: int,
        df: pd.DataFrame,
        agree_count: pd.Series,
    ) -> Regime:
        """Placeholder regime classifier.

        Phase 2 swaps this for the HMM regime classifier output. For
        Phase 1 we derive a coarse label from the multi-lookback agree
        count so the cockpit shows realistic regime transitions.

        - 4-5 lookbacks aligned → ``trend_up``.
        - 0-1 lookbacks aligned → ``trend_down``.
        - Otherwise → ``chop`` (with vol_expansion if recent ATR spikes).
        """
        c = int(agree_count.iloc[i])
        if c >= 4:
            return "trend_up"
        if c <= 1:
            return "trend_down"
        # Vol-expansion heuristic: today's bar range > 2x its 20-bar avg.
        if i >= 20:
            window = df.iloc[i - 20 : i + 1]
            today_range = float(df["high"].iloc[i] - df["low"].iloc[i])
            avg_range = float((window["high"] - window["low"]).mean())
            if avg_range > 0 and today_range > 2.0 * avg_range:
                return "vol_expansion"
        return "chop"


# -- helpers: signal-label derivation ---------------------------------


def _ternary_signal(values: pd.Series, fire_at: int) -> pd.Series:
    """Map a {-1, 0, +1}-style indicator series to fire/hold/null.

    +``fire_at`` → ``"fire"``; 0 → ``"hold"``; the opposite sign →
    ``"null"``.
    """
    out = pd.Series("hold", index=values.index, dtype=object)
    out[values.eq(fire_at)] = "fire"
    out[values.eq(-fire_at)] = "null"
    return out


def _raf_signal(values: pd.Series) -> pd.Series:
    """Ready Aim Fire ladder → cockpit fire/hold/null.

    +3 (FIRE_LONG) → ``"fire"``. +1/+2 (READY/AIM long) → ``"hold"``.
    Negative ladder → ``"null"`` (bearish ladder is not actionable for
    the long-only Sleeve A).
    """
    out = pd.Series("hold", index=values.index, dtype=object)
    out[values >= 3] = "fire"
    out[values < 0] = "null"
    return out


def _quant_pivots_signal(df: pd.DataFrame, period_open: pd.Series) -> pd.Series:
    """Quant Pivots fires when the close pierces above the period open.

    The TOS Quant Pivots indicator outputs the period-open and the H/L
    bands as metadata. For the per-bar binary signal we use a simple,
    auditable rule: ``close > period_open`` → ``"fire"`` (above-VWAP-
    style bullish), ``close < period_open`` → ``"null"``, equal →
    ``"hold"``.
    """
    out = pd.Series("hold", index=df.index, dtype=object)
    above = df["close"] > period_open
    below = df["close"] < period_open
    out[above] = "fire"
    out[below] = "null"
    return out
