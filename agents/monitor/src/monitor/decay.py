"""Decay detection — signal/sleeve alpha decay monitors.

Implements:
- CUSUM (cumulative sum control chart — detects step change in mean P&L)
- Page-Hinkley (detects gradual upward slope shift)
- SPRT (sequential probability ratio test — §2.7: alpha=0.10, beta=0.20)
- Rolling Sharpe triggers (63d < 0.3, 21d < 0, trailing 40-trade t-test p < 0.10)

All detector state is written to Redis (prefix ``monitor:decay:{signal_id}:``)
so restarts do not erase detection history (§2.7).

Each detector is stateless by design: state is passed in and out as dicts,
allowing Redis round-trips.

References:
  §2.7 — decay monitors specification
  §10  — quality gates / decay analysis protocol
"""

from __future__ import annotations

import math
import statistics
from dataclasses import dataclass, field
from typing import Any

# ---------------------------------------------------------------------------
# CUSUM detector (step-change detection)
# ---------------------------------------------------------------------------


@dataclass
class CUSUMState:
    """CUSUM detector state.

    Tracks both upper (S_hi) and lower (S_lo) cumulative sums.
    A positive step change (strategy getting worse) is detected when S_hi > h.
    A negative step change (strategy getting better — not typically alarming)
    is detected when S_lo > h.

    Attributes:
        s_hi: Upper CUSUM sum.
        s_lo: Lower CUSUM sum.
        n_samples: Number of samples processed.
        running_mean: Running mean of the process.
    """

    s_hi: float = 0.0
    s_lo: float = 0.0
    n_samples: int = 0
    running_mean: float = 0.0

    def to_dict(self) -> dict[str, Any]:
        return {
            "s_hi": self.s_hi,
            "s_lo": self.s_lo,
            "n_samples": self.n_samples,
            "running_mean": self.running_mean,
        }

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> CUSUMState:
        return cls(
            s_hi=float(d.get("s_hi", 0.0)),
            s_lo=float(d.get("s_lo", 0.0)),
            n_samples=int(d.get("n_samples", 0)),
            running_mean=float(d.get("running_mean", 0.0)),
        )


def cusum_update(
    state: CUSUMState,
    observation: float,
    k: float = 0.5,
    h: float = 5.0,
) -> tuple[CUSUMState, bool]:
    """Update CUSUM state with a new observation and detect a change.

    The target mean is estimated as the running mean over all observations.
    k is the slack (half the minimum detectable shift).

    Args:
        state: Current CUSUM state.
        observation: New observation value (e.g. trade P&L normalised).
        k: Slack parameter (half minimum detectable shift).
        h: Decision threshold.

    Returns:
        Tuple of (updated_state, alarm_raised).
    """
    n = state.n_samples
    # Welford online mean update
    new_mean = state.running_mean + (observation - state.running_mean) / (n + 1)

    # Deviations from target (we detect negative shift = performance decay)
    # S_hi tracks upward drift in NEGATIVE returns (getting worse)
    s_hi = max(0.0, state.s_hi + (state.running_mean - observation) - k)
    s_lo = max(0.0, state.s_lo + (observation - state.running_mean) - k)

    new_state = CUSUMState(
        s_hi=s_hi,
        s_lo=s_lo,
        n_samples=n + 1,
        running_mean=new_mean,
    )

    # Only alarm on the upper sum (detecting performance degradation)
    alarm = s_hi > h
    return new_state, alarm


# ---------------------------------------------------------------------------
# Page-Hinkley detector (gradual slope detection)
# ---------------------------------------------------------------------------


@dataclass
class PageHinkleyState:
    """Page-Hinkley detector state.

    Detects a gradual upward drift in the negative return signal (i.e.
    gradual performance decay).

    Attributes:
        cumsum: Cumulative sum.
        minimum: Running minimum of the cumsum.
        n_samples: Number of samples processed.
        running_mean: Running mean for baseline.
    """

    cumsum: float = 0.0
    minimum: float = 0.0
    n_samples: int = 0
    running_mean: float = 0.0

    def to_dict(self) -> dict[str, Any]:
        return {
            "cumsum": self.cumsum,
            "minimum": self.minimum,
            "n_samples": self.n_samples,
            "running_mean": self.running_mean,
        }

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> PageHinkleyState:
        return cls(
            cumsum=float(d.get("cumsum", 0.0)),
            minimum=float(d.get("minimum", 0.0)),
            n_samples=int(d.get("n_samples", 0)),
            running_mean=float(d.get("running_mean", 0.0)),
        )


def page_hinkley_update(
    state: PageHinkleyState,
    observation: float,
    delta: float = 0.1,
    threshold: float = 50.0,
) -> tuple[PageHinkleyState, bool]:
    """Update Page-Hinkley state and detect gradual drift.

    The Page-Hinkley test detects a gradual change in the mean.
    We negate observations so an increase in the test statistic corresponds
    to degrading performance.

    Args:
        state: Current Page-Hinkley state.
        observation: New observation value.
        delta: Minimum change magnitude to detect.
        threshold: Alarm threshold λ.

    Returns:
        Tuple of (updated_state, alarm_raised).
    """
    n = state.n_samples
    new_mean = state.running_mean + (observation - state.running_mean) / (n + 1)

    # Page-Hinkley cumulative sum — detect negative drift (performance decay)
    new_cumsum = state.cumsum + (new_mean - observation - delta)
    new_minimum = min(state.minimum, new_cumsum)

    new_state = PageHinkleyState(
        cumsum=new_cumsum,
        minimum=new_minimum,
        n_samples=n + 1,
        running_mean=new_mean,
    )

    alarm = (new_cumsum - new_minimum) > threshold
    return new_state, alarm


# ---------------------------------------------------------------------------
# SPRT (sequential probability ratio test)
# ---------------------------------------------------------------------------


@dataclass
class SPRTState:
    """SPRT state for detecting strategy edge degradation.

    H0: win rate = p0 (strategy has edge)
    H1: win rate = p1 (strategy has no edge, p1 < p0)

    Attributes:
        log_likelihood_ratio: Cumulative log-likelihood ratio.
        n_trials: Number of trials observed.
        n_wins: Number of wins observed.
        decision: 'continue', 'accept_h0', or 'reject_h0'.
    """

    log_likelihood_ratio: float = 0.0
    n_trials: int = 0
    n_wins: int = 0
    decision: str = "continue"  # 'continue' | 'accept_h0' | 'reject_h0'

    def to_dict(self) -> dict[str, Any]:
        return {
            "log_likelihood_ratio": self.log_likelihood_ratio,
            "n_trials": self.n_trials,
            "n_wins": self.n_wins,
            "decision": self.decision,
        }

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> SPRTState:
        return cls(
            log_likelihood_ratio=float(d.get("log_likelihood_ratio", 0.0)),
            n_trials=int(d.get("n_trials", 0)),
            n_wins=int(d.get("n_wins", 0)),
            decision=str(d.get("decision", "continue")),
        )


def sprt_update(
    state: SPRTState,
    win: bool,
    p0: float = 0.55,
    p1: float = 0.40,
    alpha: float = 0.10,
    beta: float = 0.20,
) -> tuple[SPRTState, str]:
    """Update SPRT state with a win/loss observation.

    Args:
        state: Current SPRT state.
        win: True if the trade was a win.
        p0: H0 win probability (null hypothesis — strategy has edge).
        p1: H1 win probability (alternative — strategy degraded).
        alpha: Type-I error rate (false alarm rate).
        beta: Type-II error rate (miss rate).

    Returns:
        Tuple of (updated_state, decision):
            - 'continue': keep collecting data
            - 'accept_h0': edge confirmed (H0 accepted)
            - 'reject_h0': edge lost — decay alarm (H0 rejected → H1)
    """
    # Wald boundaries
    a = math.log((1.0 - beta) / alpha)  # upper boundary (accept H0)
    b = math.log(beta / (1.0 - alpha))  # lower boundary (reject H0)

    # Log-likelihood ratio increment
    llr_increment = math.log(p0 / p1) if win else math.log((1.0 - p0) / (1.0 - p1))

    new_llr = state.log_likelihood_ratio + llr_increment
    new_trials = state.n_trials + 1
    new_wins = state.n_wins + (1 if win else 0)

    decision = "continue"
    if new_llr >= a:
        decision = "accept_h0"
    elif new_llr <= b:
        decision = "reject_h0"

    new_state = SPRTState(
        log_likelihood_ratio=new_llr,
        n_trials=new_trials,
        n_wins=new_wins,
        decision=decision,
    )
    return new_state, decision


# ---------------------------------------------------------------------------
# Rolling Sharpe and t-test triggers
# ---------------------------------------------------------------------------


def rolling_sharpe(returns: list[float], window: int | None = None) -> float | None:
    """Compute rolling Sharpe ratio over the given returns window.

    Args:
        returns: List of per-trade returns (can be P&L normalised by cost).
        window: Number of most recent returns to use.  None = use all.

    Returns:
        Sharpe ratio or None if insufficient data (< 2 samples).
    """
    if window is not None:
        returns = returns[-window:]
    if len(returns) < 2:
        return None
    mean_r = statistics.mean(returns)
    std_r = statistics.stdev(returns)
    if std_r == 0.0:
        return None
    # Annualise assuming 252 trading days, daily return cadence
    return (mean_r / std_r) * math.sqrt(252)


def t_test_p_value(returns: list[float]) -> float | None:
    """One-sample t-test: H0 mean return = 0.

    Uses the most recent returns for a two-tailed test.

    Args:
        returns: List of per-trade return values.

    Returns:
        p-value or None if insufficient data.
    """
    n = len(returns)
    if n < 4:
        return None

    mean_r = statistics.mean(returns)
    std_r = statistics.stdev(returns)
    if std_r == 0.0:
        return None

    t_stat = mean_r / (std_r / math.sqrt(n))

    # Two-tailed p-value approximation using scipy if available, else Welch approx
    try:
        from scipy import stats

        p_val: float = float(stats.t.sf(abs(t_stat), df=n - 1) * 2)
        return p_val
    except ImportError:
        # Fallback: rough normal approximation for n >= 30
        if n >= 30:
            z = abs(t_stat)
            p_val_approx = 2.0 * (1.0 - _norm_cdf(z))
            return p_val_approx
        return None


def _norm_cdf(x: float) -> float:
    """Standard normal CDF approximation."""
    return 0.5 * (1.0 + math.erf(x / math.sqrt(2.0)))


# ---------------------------------------------------------------------------
# DecayDetector — unified facade
# ---------------------------------------------------------------------------


@dataclass
class DecayDetectorState:
    """Aggregated decay detection state for a single signal.

    Attributes:
        signal_id: Signal this state tracks.
        sleeve_id: Sleeve the signal belongs to.
        cusum: CUSUM state.
        page_hinkley: Page-Hinkley state.
        sprt: SPRT state.
        returns_63d: Rolling 63-day return window.
        returns_21d: Rolling 21-day return window.
        returns_40t: Rolling 40-trade return window for t-test.
        n_live_trades: Total live trades processed.
    """

    signal_id: str = ""
    sleeve_id: str = ""
    cusum: CUSUMState = field(default_factory=CUSUMState)
    page_hinkley: PageHinkleyState = field(default_factory=PageHinkleyState)
    sprt: SPRTState = field(default_factory=SPRTState)
    returns_63d: list[float] = field(default_factory=list)
    returns_21d: list[float] = field(default_factory=list)
    returns_40t: list[float] = field(default_factory=list)
    n_live_trades: int = 0

    def to_dict(self) -> dict[str, Any]:
        return {
            "signal_id": self.signal_id,
            "sleeve_id": self.sleeve_id,
            "cusum": self.cusum.to_dict(),
            "page_hinkley": self.page_hinkley.to_dict(),
            "sprt": self.sprt.to_dict(),
            "returns_63d": self.returns_63d,
            "returns_21d": self.returns_21d,
            "returns_40t": self.returns_40t,
            "n_live_trades": self.n_live_trades,
        }

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> DecayDetectorState:
        return cls(
            signal_id=str(d.get("signal_id", "")),
            sleeve_id=str(d.get("sleeve_id", "")),
            cusum=CUSUMState.from_dict(d.get("cusum", {})),
            page_hinkley=PageHinkleyState.from_dict(d.get("page_hinkley", {})),
            sprt=SPRTState.from_dict(d.get("sprt", {})),
            returns_63d=list(d.get("returns_63d", [])),
            returns_21d=list(d.get("returns_21d", [])),
            returns_40t=list(d.get("returns_40t", [])),
            n_live_trades=int(d.get("n_live_trades", 0)),
        )


@dataclass
class DecayEvent:
    """A single decay detection event.

    Attributes:
        signal_id: Signal that triggered the alert.
        sleeve_id: Sleeve of the signal.
        detector: Which detector fired.
        severity: 'warning', 'critical', or 'terminal'.
        description: Human-readable description.
        detector_value: The statistic value.
        detector_threshold: The threshold that was breached.
        sharpe_63d: Current 63-day rolling Sharpe.
        sharpe_21d: Current 21-day rolling Sharpe.
        recommended_action: Suggested action.
    """

    signal_id: str
    sleeve_id: str
    detector: str
    severity: str
    description: str
    detector_value: str | None = None
    detector_threshold: str | None = None
    sharpe_63d: str | None = None
    sharpe_21d: str | None = None
    recommended_action: str | None = None
    n_live_trades: int | None = None


class DecayDetector:
    """Unified facade for all decay monitors.

    Args:
        cusum_k: CUSUM slack parameter.
        cusum_h: CUSUM decision threshold.
        ph_delta: Page-Hinkley δ.
        ph_threshold: Page-Hinkley λ.
        sprt_alpha: SPRT alpha.
        sprt_beta: SPRT beta.
        sharpe_63d_warn: 63-day Sharpe threshold.
        sharpe_21d_warn: 21-day Sharpe threshold.
        t_test_p_threshold: p-value threshold for 40-trade t-test.
    """

    def __init__(
        self,
        cusum_k: float = 0.5,
        cusum_h: float = 5.0,
        ph_delta: float = 0.1,
        ph_threshold: float = 50.0,
        sprt_alpha: float = 0.10,
        sprt_beta: float = 0.20,
        sharpe_63d_warn: float = 0.3,
        sharpe_21d_warn: float = 0.0,
        t_test_p_threshold: float = 0.10,
    ) -> None:
        self._cusum_k = cusum_k
        self._cusum_h = cusum_h
        self._ph_delta = ph_delta
        self._ph_threshold = ph_threshold
        self._sprt_alpha = sprt_alpha
        self._sprt_beta = sprt_beta
        self._sharpe_63d_warn = sharpe_63d_warn
        self._sharpe_21d_warn = sharpe_21d_warn
        self._t_test_p_threshold = t_test_p_threshold

    def update(
        self,
        state: DecayDetectorState,
        pnl_return: float,
        is_win: bool,
    ) -> tuple[DecayDetectorState, list[DecayEvent]]:
        """Process a new trade outcome and return updated state + any events.

        Args:
            state: Current detector state for this signal.
            pnl_return: Normalised per-trade P&L return.
            is_win: Whether the trade was a profitable close.

        Returns:
            Tuple of (updated_state, list_of_decay_events).
        """
        events: list[DecayEvent] = []

        # Update rolling windows
        state.returns_63d = [*state.returns_63d, pnl_return][-63:]
        state.returns_21d = [*state.returns_21d, pnl_return][-21:]
        state.returns_40t = [*state.returns_40t, pnl_return][-40:]
        state.n_live_trades += 1

        # CUSUM
        new_cusum, cusum_alarm = cusum_update(
            state.cusum, pnl_return, k=self._cusum_k, h=self._cusum_h
        )
        state.cusum = new_cusum
        if cusum_alarm:
            events.append(
                DecayEvent(
                    signal_id=state.signal_id,
                    sleeve_id=state.sleeve_id,
                    detector="cusum",
                    severity="critical",
                    description=(
                        f"CUSUM step-change alarm: S_hi={new_cusum.s_hi:.3f} > h={self._cusum_h}"
                    ),
                    detector_value=f"{new_cusum.s_hi:.4f}",
                    detector_threshold=f"{self._cusum_h:.4f}",
                    recommended_action="pause_new_entries",
                    n_live_trades=state.n_live_trades,
                )
            )

        # Page-Hinkley
        new_ph, ph_alarm = page_hinkley_update(
            state.page_hinkley, pnl_return, delta=self._ph_delta, threshold=self._ph_threshold
        )
        state.page_hinkley = new_ph
        if ph_alarm:
            stat = new_ph.cumsum - new_ph.minimum
            events.append(
                DecayEvent(
                    signal_id=state.signal_id,
                    sleeve_id=state.sleeve_id,
                    detector="page_hinkley",
                    severity="warning",
                    description=(
                        f"Page-Hinkley gradual drift alarm: PH={stat:.3f} > λ={self._ph_threshold}"
                    ),
                    detector_value=f"{stat:.4f}",
                    detector_threshold=f"{self._ph_threshold:.4f}",
                    recommended_action="monitor",
                    n_live_trades=state.n_live_trades,
                )
            )

        # SPRT — only update once we have at least 10 trades
        if state.n_live_trades >= 10:
            new_sprt, sprt_decision = sprt_update(
                state.sprt,
                win=is_win,
                alpha=self._sprt_alpha,
                beta=self._sprt_beta,
            )
            state.sprt = new_sprt
            if sprt_decision == "reject_h0":
                events.append(
                    DecayEvent(
                        signal_id=state.signal_id,
                        sleeve_id=state.sleeve_id,
                        detector="sprt",
                        severity="terminal",
                        description=(
                            f"SPRT H0 rejected — edge lost. "
                            f"LLR={new_sprt.log_likelihood_ratio:.3f}, "
                            f"wins={new_sprt.n_wins}/{new_sprt.n_trials}"
                        ),
                        detector_value=f"{new_sprt.log_likelihood_ratio:.4f}",
                        recommended_action="retire_to_cemetery",
                        n_live_trades=state.n_live_trades,
                    )
                )

        # Rolling Sharpe 63d
        sharpe_63 = rolling_sharpe(state.returns_63d, window=63)
        sharpe_21 = rolling_sharpe(state.returns_21d, window=21)
        sharpe_63_str = f"{sharpe_63:.4f}" if sharpe_63 is not None else None
        sharpe_21_str = f"{sharpe_21:.4f}" if sharpe_21 is not None else None

        if (
            sharpe_63 is not None
            and sharpe_63 < self._sharpe_63d_warn
            and len(state.returns_63d) >= 63
        ):
            events.append(
                DecayEvent(
                    signal_id=state.signal_id,
                    sleeve_id=state.sleeve_id,
                    detector="rolling_sharpe_63d",
                    severity="warning",
                    description=(
                        f"63d rolling Sharpe {sharpe_63:.3f} < {self._sharpe_63d_warn} threshold"
                    ),
                    detector_value=sharpe_63_str,
                    detector_threshold=f"{self._sharpe_63d_warn:.4f}",
                    sharpe_63d=sharpe_63_str,
                    sharpe_21d=sharpe_21_str,
                    recommended_action="monitor",
                    n_live_trades=state.n_live_trades,
                )
            )

        if (
            sharpe_21 is not None
            and sharpe_21 < self._sharpe_21d_warn
            and len(state.returns_21d) >= 21
        ):
            events.append(
                DecayEvent(
                    signal_id=state.signal_id,
                    sleeve_id=state.sleeve_id,
                    detector="rolling_sharpe_21d",
                    severity="critical",
                    description=(
                        f"21d rolling Sharpe {sharpe_21:.3f} < {self._sharpe_21d_warn} threshold "
                        f"— SPRT with shorter window triggered"
                    ),
                    detector_value=sharpe_21_str,
                    detector_threshold=f"{self._sharpe_21d_warn:.4f}",
                    sharpe_63d=sharpe_63_str,
                    sharpe_21d=sharpe_21_str,
                    recommended_action="pause_new_entries",
                    n_live_trades=state.n_live_trades,
                )
            )

        # Trailing 40-trade t-test
        if len(state.returns_40t) >= 40:
            p_val = t_test_p_value(state.returns_40t[-40:])
            if p_val is not None and p_val < self._t_test_p_threshold:
                events.append(
                    DecayEvent(
                        signal_id=state.signal_id,
                        sleeve_id=state.sleeve_id,
                        detector="t_test_40trade",
                        severity="warning",
                        description=(
                            f"Trailing 40-trade t-test p={p_val:.4f} < {self._t_test_p_threshold} "
                            f"— mean return may be zero"
                        ),
                        detector_value=f"{p_val:.4f}",
                        detector_threshold=f"{self._t_test_p_threshold:.4f}",
                        sharpe_63d=sharpe_63_str,
                        sharpe_21d=sharpe_21_str,
                        recommended_action="notify_charles",
                        n_live_trades=state.n_live_trades,
                    )
                )

        return state, events


# ---------------------------------------------------------------------------
# Pure-function detector API (Series-in, Result-out)
#
# These wrap the stateful primitives above for use by offline / batch /
# fixture-driven analyses. They take a full pandas Series of observations,
# replay the detector across it, and return a plain result dataclass with
# the firing index, the firing flag, and the terminal statistic.
#
# No I/O, no Redis, no logging — pure functions that the monitor agent and
# tests can both call.
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class CUSUMResult:
    """Result of a CUSUM replay across a full series."""

    fired: bool
    fire_index: int | None
    current_statistic: float


@dataclass(frozen=True)
class PHResult:
    """Result of a Page-Hinkley replay across a full series."""

    fired: bool
    fire_index: int | None
    current_statistic: float


@dataclass(frozen=True)
class SPRTResult:
    """Result of an SPRT replay across a full returns series."""

    decision: str
    fire_index: int | None
    log_likelihood_ratio: float


def cusum_detect(
    rolling_sharpe: Any,
    threshold: float,
    drift: float = 0.5,
) -> CUSUMResult:
    """Replay CUSUM across a series of rolling Sharpe values.

    Args:
        rolling_sharpe: Iterable / pandas Series of rolling Sharpe values.
        threshold: Decision threshold h.
        drift: Slack parameter k (half the minimum detectable shift).

    Returns:
        CUSUMResult capturing fired flag, fire index, terminal S_hi.
    """
    state = CUSUMState()
    fire_index: int | None = None
    fired = False
    for i, value in enumerate(rolling_sharpe):
        state, alarm = cusum_update(state, float(value), k=drift, h=threshold)
        if alarm and not fired:
            fired = True
            fire_index = i
    return CUSUMResult(
        fired=fired,
        fire_index=fire_index,
        current_statistic=state.s_hi,
    )


def page_hinkley_detect(
    t_statistic: Any,
    threshold: float,
    alpha: float = 0.1,
) -> PHResult:
    """Replay the Page-Hinkley test across a series.

    Args:
        t_statistic: Iterable / pandas Series of observations.
        threshold: Alarm threshold lambda.
        alpha: Minimum change magnitude delta.

    Returns:
        PHResult capturing fired flag, fire index, terminal (cumsum-min).
    """
    state = PageHinkleyState()
    fire_index: int | None = None
    fired = False
    for i, value in enumerate(t_statistic):
        state, alarm = page_hinkley_update(state, float(value), delta=alpha, threshold=threshold)
        if alarm and not fired:
            fired = True
            fire_index = i
    return PHResult(
        fired=fired,
        fire_index=fire_index,
        current_statistic=state.cumsum - state.minimum,
    )


def sprt_detect(
    returns: Any,
    h0_mean: float,
    h1_mean: float,
    alpha: float = 0.10,
    beta: float = 0.20,
) -> SPRTResult:
    """Replay an SPRT across a returns series with continuous Gaussian LLR.

    Tests H0: mean = h0_mean against H1: mean = h1_mean assuming common
    variance estimated from the input series. Stops at Wald boundaries.

    Args:
        returns: Iterable / pandas Series of per-period returns.
        h0_mean: Null hypothesis mean (alive).
        h1_mean: Alternative hypothesis mean (dead).
        alpha: Type-I error rate.
        beta: Type-II error rate.

    Returns:
        SPRTResult with decision in {"H0", "H1", "continue"}.
    """
    series = [float(r) for r in returns]
    n = len(series)
    if n < 2:
        return SPRTResult(decision="continue", fire_index=None, log_likelihood_ratio=0.0)

    sigma = statistics.stdev(series) if n >= 2 else 1.0
    if sigma == 0.0:
        sigma = 1.0

    # Wald boundaries: LLR = log(L1/L0). Cross upper -> reject H0 (accept H1).
    # Cross lower -> accept H0.
    upper = math.log((1.0 - beta) / alpha)
    lower = math.log(beta / (1.0 - alpha))

    llr = 0.0
    decision = "continue"
    fire_index: int | None = None
    for i, x in enumerate(series):
        increment = ((h1_mean - h0_mean) * x - 0.5 * (h1_mean**2 - h0_mean**2)) / (sigma**2)
        llr += increment
        if decision == "continue":
            if llr >= upper:
                decision = "H1"
                fire_index = i
            elif llr <= lower:
                decision = "H0"
                fire_index = i

    return SPRTResult(
        decision=decision,
        fire_index=fire_index,
        log_likelihood_ratio=llr,
    )
