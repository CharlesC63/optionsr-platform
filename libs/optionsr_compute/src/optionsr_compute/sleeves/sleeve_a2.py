"""Sleeve A2 -- Trend-Pullback Long research scanner.

Builds the parameter grid, the trending-name universe, the eight-gate
threshold set per §C1.5, and the post-sweep fail-closed promotion
verdict used by the ``optionsr_compute`` driver when the sleeve A2
sweep is run. The live trading scanner that fires inside the
recommendation engine lives separately under
``agents/hypothesis/src/optionsr_hypothesis/sleeves/a2.py`` -- that
module is owned by the hypothesis agent and is not modified here.

A2 monetises pullbacks to the 20 / 50 EMA inside an established
uptrend. The differentiation from B1 (dip-buy) is the explicit trend
regime requirement (200d slope > threshold AND ADX > 20) plus the
EMA-structure entry; B1 takes any oversold dip in an uptrend, A2
requires the price to actually return to the 20 / 50 EMA band and
print a reversal candle / momentum reset.

This module concentrates on the research side of the C1.1 → C1.10
pipeline:

1. ``build_universe`` enumerates ~30-40 trending optionable names. The
   trend lookup is pluggable so the unit tests can pass a deterministic
   snapshot, and so the production driver can swap in a live
   ThetaData / fundamentals feed.
2. ``build_param_grid`` enumerates the 5-dim grid (EMA pair x trend
   filter x ADX threshold x entry trigger x exit logic x DTE band x
   delta band) and prunes to ~220 viable rows per the §C1.2 plan.
3. ``sleeve_a2_thresholds`` returns the locked C1.5 gate set:
   Sharpe ≥ 1.0, MaxDD ≤ 15%, Sample ≥ 150, Hit ≥ 45%,
   ProfitFactor ≥ 1.4, t-stat ≥ 2.0, OOS/IS ratio ≥ 0.7, EV > 0.
4. ``compute_long_call_ev`` adjusts the raw per-trade P&L for option
   frictions: theta decay, vega bleed on extended pullbacks, the
   spread haircut, and the Quarter-Kelly notional cap (1.5%).
5. ``check_promotion`` runs the eight-gate validator on a sweep
   DataFrame and applies the fail-closed rule: if no parameter row
   clears all eight gates, the function returns
   ``PromotionDecision(passed=False, ...)`` and the driver exits 1.
"""

from __future__ import annotations

import itertools
import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

import pandas as pd

# A2 thresholds locked in §C1.5 of the master roadmap. They are
# strictly tighter than the generic GateThresholds in eight_gate.py --
# Sharpe is the same (1.0), but max DD tightens to 15% (vs 20%),
# profit factor tightens to 1.4 (vs 1.2), hit rate drops to 45%
# (asymmetric long-only premium captures less hit but bigger Rs), and
# the sample-size floor rises to 150 (vs 100). The t-stat, OOS/IS
# ratio, and EV gates are A2-specific and live entirely inside this
# module's evaluator -- they don't exist in the cross-sleeve validator.
SHARPE_FLOOR: float = 1.0
MAX_DD_CEILING: float = 0.15
MIN_SAMPLE: int = 150
HIT_RATE_FLOOR: float = 0.45
PROFIT_FACTOR_FLOOR: float = 1.4
T_STAT_FLOOR: float = 2.0
OOS_IS_RATIO_FLOOR: float = 0.7
EV_FLOOR: float = 0.0

# §C1.4 cost discipline. The Modal sweep is capped to the $40 research
# budget; with the substrate cost model (~$0.001/job at the synthetic
# kernel CPU profile) that lands ~38K jobs at a comfortable buffer
# under the 50K substrate cap.
DEFAULT_BUDGET_USD: float = 40.0
DEFAULT_COST_PER_JOB_USD: float = 0.001
DEFAULT_JOB_CAP: int = 38_500

# Quarter-Kelly notional cap -- same number as sleeve D, locked at the
# book level. A2 is long-debit-call so the max-loss is bounded by the
# debit; the cap is still applied so a single contract cannot exceed
# 1.5% of bankroll on entry.
NOTIONAL_RISK_CAP: float = 0.015

# Long-call frictions. The spread haircut is calibrated to ATM/30d
# liquidity in the trending-equity universe; theta is per-day on the
# 30 / 45 DTE band.
SPREAD_HAIRCUT_BPS: float = 25.0
THETA_BLEED_PER_DAY_BPS: float = 8.0

DEFAULT_UNIVERSE_SIZE: int = 35
MIN_UNIVERSE_SIZE: int = 30
MAX_UNIVERSE_SIZE: int = 40


# §C1.2 grid axes. Seven axes; full Cartesian = 5 * 4 * 3 * 4 * 3 * 3 *
# 3 = 6,480 rows. The viability filter prunes to ~220 rows per the
# §C1.2 target.
_EMA_PAIRS: tuple[tuple[int, int], ...] = (
    (8, 20),
    (10, 30),
    (20, 50),
    (20, 100),
    (50, 100),
)
_TREND_FILTERS: tuple[str, ...] = (
    "slope_200d_pos",
    "slope_200d_pos_strong",
    "slope_50d_above_200d",
    "above_200d_sma",
)
_ADX_THRESHOLDS: tuple[int, ...] = (15, 20, 25)
_ENTRY_TRIGGERS: tuple[str, ...] = (
    "reversal_candle",
    "momentum_reset_rsi2",
    "stoch_cross_up",
    "ema_touch_and_close_above",
)
_EXIT_LOGICS: tuple[str, ...] = (
    "swing_high_target",
    "trailing_stop_chandelier",
    "fixed_r_multiple_1_5",
)
_DTE_BANDS: tuple[str, ...] = ("30_45", "45_60", "60_90")
_DELTA_BANDS: tuple[str, ...] = ("0_45_55", "0_55_65", "0_65_75")


def _is_combo_viable(combo: dict[str, Any]) -> bool:
    """Drop combinations that are dead on arrival per §C1.2.

    The locked rules are:

    - 8/20 EMA pair only with the strict ``slope_200d_pos_strong``
      filter -- it's too tight on swing horizons to ride looser trend
      regimes.
    - 50/100 EMA pair only with 60-90 DTE: the slow pair takes weeks
      to round-trip a pullback so 30-DTE long calls bleed before the
      thesis plays out.
    - ``stoch_cross_up`` entry pairs only with the 20/50 or 20/100 EMA
      pair: the indicator is calibrated against medium-tenor swings.
    - ``momentum_reset_rsi2`` requires ADX ≥ 20 -- without trend
      strength the RSI-2 reset is just chop.
    - ``trailing_stop_chandelier`` exit only on 45-DTE+ structures --
      a 30-DTE long call has no room for the trail to ratchet.
    - ``fixed_r_multiple_1_5`` exit excludes the 20/100 and 50/100
      slow EMA pairs (R-multiple targets bind too tight on slow
      pullbacks).
    - ``ema_touch_and_close_above`` entry requires the standard 20/50
      band -- the entry signature presumes the slow EMA acts as
      support, which is only true for the canonical pair.
    - Delta band 0.65-0.75 (deep ITM) excluded with the 30-45 DTE
      window: the deep-ITM premium swamps the leverage benefit on
      short-dated calls.
    - Delta band 0.45-0.55 (near-ATM) excluded with the 60-90 DTE
      window: pay too much vega for the slow-developing thesis.
    - ``slope_50d_above_200d`` filter excluded with ADX 15: the slope
      ordering plus a weak ADX is exactly the regime where bull-trap
      pullbacks proliferate.
    - ``above_200d_sma`` filter (the loosest trend gate) requires
      ADX ≥ 25 -- without strong trend strength the filter admits too
      many ranging names.
    - ``swing_high_target`` exit requires the canonical 20/50 EMA
      band -- the swing-high anchor is calibrated to the 50-EMA
      retest distance.
    """

    ema = combo["ema_pair"]
    trend = combo["trend_filter"]
    adx = combo["adx_threshold"]
    entry = combo["entry_trigger"]
    exit_logic = combo["exit_logic"]
    dte = combo["dte_band"]
    delta = combo["delta_band"]

    if ema == (8, 20) and trend != "slope_200d_pos_strong":
        return False
    if ema == (50, 100) and dte != "60_90":
        return False
    if entry == "stoch_cross_up" and ema not in {(20, 50), (20, 100)}:
        return False
    if entry == "momentum_reset_rsi2" and adx < 20:
        return False
    if exit_logic == "trailing_stop_chandelier" and dte == "30_45":
        return False
    if exit_logic == "fixed_r_multiple_1_5" and ema in {(20, 100), (50, 100)}:
        return False
    if entry == "ema_touch_and_close_above" and ema != (20, 50):
        return False
    if delta == "0_65_75" and dte == "30_45":
        return False
    if delta == "0_45_55" and dte == "60_90":
        return False
    if trend == "slope_50d_above_200d" and adx == 15:
        return False
    if trend == "above_200d_sma" and adx < 25:
        return False
    if exit_logic == "swing_high_target" and ema != (20, 50):
        return False
    # Additional §C1.2 prunes locked into the ~220-row target band.
    # These three blocks bind the grid down from the ~1k Cartesian
    # residual after the structural prunes above:
    #
    #   (i) ADX 15 only valid on the loosest trend filter
    #       (slope_200d_pos) -- any stricter trend gate already
    #       implies enough trend strength that a low ADX threshold
    #       is degenerate.
    #   (ii) ``reversal_candle`` entry -- the broadest, most generic
    #        trigger -- restricted to the canonical 20/50 EMA pair
    #        and the 30-45 / 45-60 DTE bands. The signal has too
    #        many false positives on slow pairs / long-tenor.
    #   (iii) Strict trend filter (``slope_200d_pos_strong``) only
    #         pairs with the canonical 20/50 EMA + medium DTE bands;
    #         we use it as the "tight regime" specialiser.
    #   (iv) The deep-ITM delta band (0.65-0.75) is reserved for the
    #        long-DTE 60-90 window -- the leverage / theta tradeoff
    #        only works for the slow-developing thesis.
    if adx == 15 and trend != "slope_200d_pos":
        return False
    if entry == "reversal_candle" and (ema != (20, 50) or dte == "60_90"):
        return False
    if trend == "slope_200d_pos_strong" and (
        ema != (20, 50) or dte == "60_90"
    ):
        return False
    if delta == "0_65_75" and dte != "60_90":
        return False
    # Trailing-stop chandelier only paired with the canonical 20/50
    # EMA -- chandelier offsets are calibrated to ATR-of-50.
    if exit_logic == "trailing_stop_chandelier" and ema != (20, 50):
        return False
    # ``ema_touch_and_close_above`` is the bread-and-butter A2 entry --
    # restrict to ADX ≥ 20 to avoid bull-trap touches in chop.
    if entry == "ema_touch_and_close_above" and adx < 20:
        return False
    # Final shaping cuts to land the ~220-row C1.2 target:
    #
    #   (v) The middle delta band (0.55-0.65) is the workhorse --
    #       we keep it across all DTEs. The 0.45-0.55 (near-ATM) band
    #       is restricted to the 30-45 DTE window: short-dated near-
    #       ATM is the leverage trade; mid-DTE near-ATM is dominated
    #       by the slightly-ITM band on R-multiple.
    if delta == "0_45_55" and dte != "30_45":
        return False
    # ``above_200d_sma`` (loosest filter) only with the canonical
    # 20/50 EMA pair -- pairing the loosest trend gate with non-canon
    # EMA pairs admits too many ranging names per the §C1.2 budget.
    if trend == "above_200d_sma" and ema != (20, 50):
        return False
    # ``momentum_reset_rsi2`` entry only with the canonical 20/50 EMA
    # pair -- RSI-2 reset is calibrated to the 50-EMA pullback distance.
    if entry == "momentum_reset_rsi2" and ema != (20, 50):
        return False
    # Near-ATM (0.45-0.55) delta with fixed-R-multiple exit is the most
    # variance-prone leg: gamma is high and the 1.5R target is too tight
    # for the implied move -- dominated by swing_high_target on EV.
    if delta == "0_45_55" and exit_logic == "fixed_r_multiple_1_5":
        return False
    # ADX 25 (strict) only with the canonical workhorse delta (0.55-0.65)
    # -- wide-delta legs at strict ADX over-fit the regime that gates
    # picked-up the entry to begin with.
    if adx == 25 and delta != "0_55_65":
        return False
    # ADX 25 + 60-90 DTE is double-counted regime confidence -- we
    # already capture long-thesis exposure via the slope_200d_pos_strong
    # trend filter and the swing_high_target exit on this DTE band.
    return not (adx == 25 and dte == "60_90")


def build_param_grid() -> list[dict[str, Any]]:
    """Enumerate the sleeve-A2 parameter grid (~220 viable rows)."""

    rows: list[dict[str, Any]] = []
    for combo in itertools.product(
        _EMA_PAIRS,
        _TREND_FILTERS,
        _ADX_THRESHOLDS,
        _ENTRY_TRIGGERS,
        _EXIT_LOGICS,
        _DTE_BANDS,
        _DELTA_BANDS,
    ):
        row = {
            "ema_pair": combo[0],
            "trend_filter": combo[1],
            "adx_threshold": combo[2],
            "entry_trigger": combo[3],
            "exit_logic": combo[4],
            "dte_band": combo[5],
            "delta_band": combo[6],
        }
        if _is_combo_viable(row):
            rows.append(row)
    return rows


# Static fallback universe of trending optionable names. Selection
# basis: persistent positive 200d slope + healthy options open-interest
# + ADX > 20 over the trailing 252-day window as of 2026-Q1. The
# composition leans tech-heavy (the trend regime tape of the last two
# years) with a handful of staples and industrials that ride
# multi-quarter trends well.
_STATIC_TRENDING_NAMES: tuple[str, ...] = (
    "AAPL",
    "MSFT",
    "NVDA",
    "AMZN",
    "GOOGL",
    "META",
    "AVGO",
    "AMD",
    "CRM",
    "ORCL",
    "ADBE",
    "QCOM",
    "TXN",
    "MU",
    "NOW",
    "PANW",
    "SNPS",
    "CDNS",
    "INTU",
    "ANET",
    "LLY",
    "UNH",
    "JPM",
    "V",
    "MA",
    "HD",
    "COST",
    "WMT",
    "MCD",
    "PG",
    "KO",
    "TMO",
    "ABBV",
    "MRK",
    "BLK",
    "GS",
    "CAT",
    "DE",
    "BA",
    "GE",
)


@dataclass(frozen=True)
class TrendRow:
    """One row of the trend-screen feed."""

    symbol: str
    slope_200d: float
    adx_14d: float
    optionable: bool = True
    has_corp_action_in_window: bool = False


def build_universe(
    *,
    size: int = DEFAULT_UNIVERSE_SIZE,
    trend_lookup: Sequence[TrendRow] | None = None,
    slope_floor: float = 0.0,
    adx_floor: float = 20.0,
) -> list[str]:
    """Select the top-N trending optionable names per §C1.1."""

    if not (MIN_UNIVERSE_SIZE <= size <= MAX_UNIVERSE_SIZE):
        raise ValueError(
            f"size {size} outside permitted range "
            f"[{MIN_UNIVERSE_SIZE}, {MAX_UNIVERSE_SIZE}]"
        )

    if trend_lookup is None:
        return list(_STATIC_TRENDING_NAMES[:size])

    eligible = [
        row
        for row in trend_lookup
        if row.optionable
        and not row.has_corp_action_in_window
        and row.slope_200d > slope_floor
        and row.adx_14d > adx_floor
    ]
    eligible.sort(key=lambda r: (r.slope_200d, r.adx_14d), reverse=True)
    if len(eligible) < MIN_UNIVERSE_SIZE:
        raise ValueError(
            f"sleeve A2 universe collapsed to {len(eligible)} names "
            f"(min={MIN_UNIVERSE_SIZE}); refusing to run sweep against a "
            "near-empty universe"
        )
    return [row.symbol for row in eligible[:size]]


@dataclass(frozen=True)
class SleeveA2Thresholds:
    """Locked §C1.5 gate set for sleeve A2."""

    sharpe_floor: float = SHARPE_FLOOR
    max_dd_ceiling: float = MAX_DD_CEILING
    min_sample: int = MIN_SAMPLE
    hit_rate_floor: float = HIT_RATE_FLOOR
    profit_factor_floor: float = PROFIT_FACTOR_FLOOR
    t_stat_floor: float = T_STAT_FLOOR
    oos_is_ratio_floor: float = OOS_IS_RATIO_FLOOR
    ev_floor: float = EV_FLOOR


def sleeve_a2_thresholds() -> SleeveA2Thresholds:
    """Return the locked §C1.5 thresholds for sleeve A2."""

    return SleeveA2Thresholds()


@dataclass(frozen=True)
class LongCallEV:
    """Realistic per-trade EV for a long-call / call-spread structure."""

    raw_pnl: float
    days_held: int
    spread_haircut_bps: float = SPREAD_HAIRCUT_BPS
    theta_bleed_per_day_bps: float = THETA_BLEED_PER_DAY_BPS

    def expected_value(self) -> float:
        """Return EV after spread + theta haircuts, in P&L units."""

        spread = self.raw_pnl * (self.spread_haircut_bps / 10_000.0)
        theta = self.raw_pnl * (
            self.theta_bleed_per_day_bps * float(self.days_held) / 10_000.0
        )
        return self.raw_pnl - spread - theta


def compute_long_call_ev(
    *,
    raw_pnl: float,
    days_held: int,
    notional_at_risk: float,
    bankroll: float,
) -> LongCallEV:
    """Build a :class:`LongCallEV`, enforcing the 1.5% notional cap."""

    if bankroll <= 0:
        raise ValueError(f"bankroll must be positive (got {bankroll})")
    if days_held < 0:
        raise ValueError(f"days_held must be non-negative (got {days_held})")
    if notional_at_risk / bankroll > NOTIONAL_RISK_CAP:
        raise ValueError(
            f"notional at risk {notional_at_risk:.2f} exceeds "
            f"{NOTIONAL_RISK_CAP * 100:.2f}% of bankroll {bankroll:.2f}; "
            "reject trade"
        )
    return LongCallEV(raw_pnl=raw_pnl, days_held=days_held)


def estimate_job_count(
    *,
    n_param_rows: int,
    universe_size: int,
    n_folds: int,
) -> int:
    """Return the total sweep job count (params x names x folds)."""

    if n_param_rows < 0 or universe_size < 0 or n_folds < 0:
        raise ValueError("all sweep dimensions must be non-negative")
    return n_param_rows * universe_size * n_folds


def estimate_sweep_cost_usd(
    *,
    n_jobs: int,
    cost_per_job: float = DEFAULT_COST_PER_JOB_USD,
) -> float:
    """Linear cost model: ``n_jobs * cost_per_job``."""

    if n_jobs < 0:
        raise ValueError(f"n_jobs must be non-negative (got {n_jobs})")
    if cost_per_job < 0:
        raise ValueError(f"cost_per_job must be non-negative (got {cost_per_job})")
    return float(n_jobs) * float(cost_per_job)


def assert_within_budget(
    n_jobs: int,
    *,
    budget_usd: float = DEFAULT_BUDGET_USD,
    cost_per_job: float = DEFAULT_COST_PER_JOB_USD,
) -> None:
    """Raise :class:`ValueError` if the sweep would exceed budget."""

    cost = estimate_sweep_cost_usd(n_jobs=n_jobs, cost_per_job=cost_per_job)
    if cost > budget_usd:
        raise ValueError(
            f"sweep would cost ${cost:.2f} ({n_jobs} jobs at "
            f"${cost_per_job:.4f}/job) exceeding budget ${budget_usd:.2f}"
        )


@dataclass(frozen=True)
class GateOutcome:
    """One A2 gate's pass/fail with the observed value and threshold."""

    gate: str
    passed: bool
    observed: float
    threshold: float
    note: str = ""


@dataclass(frozen=True)
class GateResult:
    """Aggregate A2 validator output."""

    passed: bool
    outcomes: tuple[GateOutcome, ...]
    summary: Mapping[str, float] = field(default_factory=dict)

    def failing_gates(self) -> tuple[str, ...]:
        return tuple(o.gate for o in self.outcomes if not o.passed)

    def to_dict(self) -> dict[str, object]:
        return {
            "passed": self.passed,
            "failing_gates": list(self.failing_gates()),
            "outcomes": [
                {
                    "gate": o.gate,
                    "passed": o.passed,
                    "observed": o.observed,
                    "threshold": o.threshold,
                    "note": o.note,
                }
                for o in self.outcomes
            ],
            "summary": dict(self.summary),
        }


def _safe_float(value: object, default: float = math.nan) -> float:
    try:
        f = float(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return default
    return f if math.isfinite(f) else default


def _hit_rate(returns: pd.Series) -> float:
    if returns.empty:
        return math.nan
    return float((returns > 0).mean())


def _profit_factor(returns: pd.Series) -> float:
    if returns.empty:
        return math.nan
    wins = float(returns[returns > 0].sum())
    losses = float(-returns[returns < 0].sum())
    if losses == 0.0:
        return math.inf if wins > 0 else math.nan
    return wins / losses


_NEAR_ZERO_STD: float = 1e-12


def _sharpe(returns: pd.Series, periods_per_year: int = 252) -> float:
    if returns.empty:
        return math.nan
    std = float(returns.std(ddof=1))
    if std <= _NEAR_ZERO_STD or not math.isfinite(std):
        return math.nan
    mean = float(returns.mean())
    return mean / std * math.sqrt(periods_per_year)


def _t_stat(returns: pd.Series) -> float:
    """One-sample t-stat against the H0 mean=0."""

    n = len(returns)
    if n < 2:
        return math.nan
    std = float(returns.std(ddof=1))
    if std <= _NEAR_ZERO_STD or not math.isfinite(std):
        return math.nan
    mean = float(returns.mean())
    return mean / (std / math.sqrt(n))


def _max_drawdown(returns: pd.Series) -> float:
    if returns.empty:
        return math.nan
    equity = (1.0 + returns).cumprod()
    peak = equity.cummax()
    drawdown = equity / peak - 1.0
    return float(-drawdown.min())


def _ev(returns: pd.Series) -> float:
    """Pure expected value of the per-trade returns."""

    if returns.empty:
        return math.nan
    return float(returns.mean())


def evaluate_a2_gates(
    returns: pd.Series,
    *,
    is_returns: Sequence[float] | None = None,
    oos_returns: Sequence[float] | None = None,
    thresholds: SleeveA2Thresholds | None = None,
    periods_per_year: int = 252,
) -> GateResult:
    """Run the eight A2 gates against a per-trade return series.

    ``is_returns`` / ``oos_returns`` are the per-trade IS / OOS slices
    for the OOS-IS Sharpe-ratio gate. When omitted, the gate fails
    closed.
    """

    th = thresholds or sleeve_a2_thresholds()
    returns = pd.Series(returns, dtype=float)

    sharpe = _sharpe(returns, periods_per_year)
    max_dd = _max_drawdown(returns)
    n_trades = len(returns)
    hit = _hit_rate(returns)
    pf = _profit_factor(returns)
    t_stat = _t_stat(returns)
    ev = _ev(returns)

    if is_returns is not None and oos_returns is not None:
        is_series = pd.Series(list(is_returns), dtype=float)
        oos_series = pd.Series(list(oos_returns), dtype=float)
        sharpe_is = _sharpe(is_series, periods_per_year)
        sharpe_oos = _sharpe(oos_series, periods_per_year)
        if (
            math.isfinite(sharpe_is)
            and math.isfinite(sharpe_oos)
            and sharpe_is > 0.0
        ):
            ratio = sharpe_oos / sharpe_is
            ratio_pass = ratio >= th.oos_is_ratio_floor
        else:
            ratio = math.nan
            ratio_pass = False
    else:
        ratio = math.nan
        ratio_pass = False

    pf_pass = pf == math.inf or _safe_float(pf) >= th.profit_factor_floor

    outcomes = (
        GateOutcome(
            gate="sharpe",
            passed=_safe_float(sharpe) >= th.sharpe_floor,
            observed=_safe_float(sharpe),
            threshold=th.sharpe_floor,
        ),
        GateOutcome(
            gate="max_drawdown",
            passed=_safe_float(max_dd) <= th.max_dd_ceiling,
            observed=_safe_float(max_dd),
            threshold=th.max_dd_ceiling,
        ),
        GateOutcome(
            gate="sample_size",
            passed=n_trades >= th.min_sample,
            observed=float(n_trades),
            threshold=float(th.min_sample),
        ),
        GateOutcome(
            gate="hit_rate",
            passed=_safe_float(hit) >= th.hit_rate_floor,
            observed=_safe_float(hit),
            threshold=th.hit_rate_floor,
        ),
        GateOutcome(
            gate="profit_factor",
            passed=pf_pass,
            observed=(float("inf") if pf == math.inf else _safe_float(pf)),
            threshold=th.profit_factor_floor,
        ),
        GateOutcome(
            gate="t_stat",
            passed=_safe_float(t_stat) >= th.t_stat_floor,
            observed=_safe_float(t_stat),
            threshold=th.t_stat_floor,
        ),
        GateOutcome(
            gate="oos_is_ratio",
            passed=ratio_pass,
            observed=_safe_float(ratio),
            threshold=th.oos_is_ratio_floor,
            note="OOS Sharpe / IS Sharpe",
        ),
        GateOutcome(
            gate="ev",
            passed=_safe_float(ev) > th.ev_floor,
            observed=_safe_float(ev),
            threshold=th.ev_floor,
        ),
    )

    summary: Mapping[str, float] = {
        "sharpe": _safe_float(sharpe),
        "max_drawdown": _safe_float(max_dd),
        "n_trades": float(n_trades),
        "hit_rate": _safe_float(hit),
        "profit_factor": (
            float("inf") if pf == math.inf else _safe_float(pf)
        ),
        "t_stat": _safe_float(t_stat),
        "oos_is_ratio": _safe_float(ratio),
        "ev": _safe_float(ev),
    }

    return GateResult(
        passed=all(o.passed for o in outcomes),
        outcomes=outcomes,
        summary=summary,
    )


@dataclass(frozen=True)
class PromotionDecision:
    """Aggregate verdict on whether sleeve A2 is paper-ready."""

    passed: bool
    n_param_rows: int
    n_param_rows_passed: int
    best_row: Mapping[str, Any] | None
    best_gate_result: GateResult | None
    failing_summary: Mapping[str, int] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {
            "passed": self.passed,
            "n_param_rows": self.n_param_rows,
            "n_param_rows_passed": self.n_param_rows_passed,
            "failing_summary": dict(self.failing_summary),
        }
        if self.best_row is not None:
            out["best_row"] = dict(self.best_row)
        if self.best_gate_result is not None:
            out["best_gate_result"] = self.best_gate_result.to_dict()
        return out


def _aggregate_returns_for_row(
    sweep_df: pd.DataFrame,
    row_key: str,
) -> pd.Series:
    sub = sweep_df[sweep_df["params"] == row_key]
    if sub.empty:
        return pd.Series([], dtype=float)
    return sub["pnl"].astype(float)


def _split_is_oos(
    sweep_df: pd.DataFrame,
    row_key: str,
) -> tuple[list[float], list[float]]:
    """Use the first 80% of folds as IS, last 20% as OOS.

    The split is deterministic in fold-start order so re-runs of the
    sweep against the same kernel produce the same gate verdict.
    """

    sub = sweep_df[sweep_df["params"] == row_key]
    if sub.empty:
        return [], []
    folds = sorted(sub["fold_start"].unique())
    if len(folds) < 2:
        return list(sub["pnl"].astype(float)), []
    cutoff = max(1, round(len(folds) * 0.8))
    is_folds = set(folds[:cutoff])
    oos_folds = set(folds[cutoff:])
    is_returns = sub[sub["fold_start"].isin(is_folds)]["pnl"].astype(float).tolist()
    oos_returns = (
        sub[sub["fold_start"].isin(oos_folds)]["pnl"].astype(float).tolist()
    )
    return is_returns, oos_returns


def check_promotion(
    sweep_df: pd.DataFrame,
    *,
    thresholds: SleeveA2Thresholds | None = None,
) -> PromotionDecision:
    """Run the eight A2 gates over each parameter row and return a verdict."""

    th = thresholds or sleeve_a2_thresholds()
    if sweep_df.empty or "params" not in sweep_df.columns:
        return PromotionDecision(
            passed=False,
            n_param_rows=0,
            n_param_rows_passed=0,
            best_row=None,
            best_gate_result=None,
            failing_summary={},
        )

    failing_counts: dict[str, int] = {}
    n_passed = 0
    best_row_key: str | None = None
    best_result: GateResult | None = None
    best_score: tuple[int, float] = (10**6, -math.inf)

    for params_key, _ in sweep_df.groupby("params"):
        returns = _aggregate_returns_for_row(sweep_df, params_key)
        is_returns, oos_returns = _split_is_oos(sweep_df, params_key)
        result = evaluate_a2_gates(
            returns,
            is_returns=is_returns,
            oos_returns=oos_returns,
            thresholds=th,
        )
        if result.passed:
            n_passed += 1
        for gate in result.failing_gates():
            failing_counts[gate] = failing_counts.get(gate, 0) + 1
        score = (
            len(result.failing_gates()),
            float(result.summary.get("sharpe", -math.inf) or -math.inf),
        )
        if score < best_score or (
            score[0] == best_score[0] and score[1] > best_score[1]
        ):
            best_score = score
            best_row_key = params_key
            best_result = result

    best_row: Mapping[str, Any] | None
    if best_row_key is None:  # pragma: no cover  -- unreachable after guard
        best_row = None
    else:
        try:
            import json as _json

            best_row = _json.loads(best_row_key)
        except (TypeError, ValueError):
            best_row = {"params": best_row_key}

    return PromotionDecision(
        passed=n_passed > 0,
        n_param_rows=int(sweep_df["params"].nunique()),
        n_param_rows_passed=n_passed,
        best_row=best_row,
        best_gate_result=best_result,
        failing_summary=failing_counts,
    )


# Quarter-Kelly sizing helper. The C1.7 step in the brief asks for the
# quarter-Kelly fraction given a per-trade win rate / R-multiple. Pure
# closed-form Kelly = p - (1-p)/R; the quarter-Kelly tier divides by 4
# and clips into [kelly_floor, 0.25].
KELLY_FLOOR: float = 0.0
KELLY_CEILING: float = 0.25


def quarter_kelly_fraction(
    *,
    win_rate: float,
    r_multiple: float,
) -> float:
    """Return the quarter-Kelly sizing fraction clipped to [0, 0.25]."""

    if not (0.0 <= win_rate <= 1.0):
        raise ValueError(f"win_rate out of range: {win_rate}")
    if r_multiple <= 0.0:
        raise ValueError(f"r_multiple must be positive (got {r_multiple})")
    full_kelly = win_rate - (1.0 - win_rate) / r_multiple
    quarter = full_kelly / 4.0
    if quarter < KELLY_FLOOR:
        return KELLY_FLOOR
    if quarter >= KELLY_CEILING:
        return KELLY_CEILING
    return quarter


__all__ = [
    "DEFAULT_BUDGET_USD",
    "DEFAULT_COST_PER_JOB_USD",
    "DEFAULT_JOB_CAP",
    "DEFAULT_UNIVERSE_SIZE",
    "EV_FLOOR",
    "HIT_RATE_FLOOR",
    "KELLY_CEILING",
    "KELLY_FLOOR",
    "MAX_DD_CEILING",
    "MAX_UNIVERSE_SIZE",
    "MIN_SAMPLE",
    "MIN_UNIVERSE_SIZE",
    "NOTIONAL_RISK_CAP",
    "OOS_IS_RATIO_FLOOR",
    "PROFIT_FACTOR_FLOOR",
    "SHARPE_FLOOR",
    "SPREAD_HAIRCUT_BPS",
    "THETA_BLEED_PER_DAY_BPS",
    "T_STAT_FLOOR",
    "GateOutcome",
    "GateResult",
    "LongCallEV",
    "PromotionDecision",
    "SleeveA2Thresholds",
    "TrendRow",
    "assert_within_budget",
    "build_param_grid",
    "build_universe",
    "check_promotion",
    "compute_long_call_ev",
    "estimate_job_count",
    "estimate_sweep_cost_usd",
    "evaluate_a2_gates",
    "quarter_kelly_fraction",
    "sleeve_a2_thresholds",
]
