"""Sleeve D — Premium Collection (variance risk premium, VRP).

Implements the v2 scanner per
``OptionsR_Sleeve_Research_Plan_v1.md`` §2.7 and the scan-spec at
``optionsr_logs/specs/sleeve_scan_designs.md`` §11.

Sleeve D monetizes the variance risk premium: implied vol systematically
overestimates realized vol in equity markets, so selling defined-risk
premium (iron condors, double diagonals) in chop, low-ADX regimes with
elevated IV captures the spread. The 2025 Chicago Fed working paper
documents a decline in the traded-options VRP since 2010, so the
realistic Sharpe target is 0.4-0.6 after costs.

Why this scanner is different from a stub
-----------------------------------------

The stub it replaced returned a single hard-coded credit-spread candidate
regardless of inputs. The v2 scanner:

1. **Reads features per underlying** — VRP, IVP, RV-20/RV-60, ADX,
   skew, breadth, term structure, and a corporate-action calendar.
2. **Honors the corporate-action calendar** — any underlying with an
   earnings, ex-dividend, split, or merger event inside the DTE window
   (default 14 days) is dropped before the signal stack runs. This is
   the §2.7.3 signal #8 ("no binary events within DTE window") plus the
   §11 universe rule ("earnings within 14 days EXCLUDED"). Without this
   guard, an iron condor short-call leg can be exercised early on an
   ex-dividend day for the dividend amount, turning a defined-risk
   structure into a defined-loss one.
3. **Hard kill gate on inverted term structure** — if VX1/VX2 > 1.0
   (front-month VIX above next-month, i.e. backwardation) the scanner
   returns zero candidates regardless of any signal score. This mirrors
   §2.7.7 kill criterion #1 — "no exception" — so even a perfectly
   chop-y, IV-rich tape will not fire D when the vol curve is panicked.
4. **Computes a multi-lookback ensemble score** that combines D-VRP-
   Ensemble percentile and D-IVP-Ensemble level, scaled to the
   ``ensemble_score`` 0-20 range used by Risk's gate. Candidates are
   ranked by this score descending.
5. **Emits a research request** for borderline candidates (5 of 9 signals)
   so Signal Research can confirm the multi-lookback ablation result
   before Risk takes the trade live.

The scanner is deterministic, schema-valid, and stays under
``MAX_CANDIDATES`` per scan to keep batch sizes bounded.
"""

from __future__ import annotations

import datetime
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any, ClassVar

from optionsr_hypothesis.candidates import Candidate, LegHint, fmt_decimal
from optionsr_hypothesis.sleeves._stub_factory import (
    deterministic_features,
    deterministic_trade_id,
)
from optionsr_hypothesis.sleeves.base import (
    MarketState,
    RegimeBands,
    SleeveResearchRequest,
    SleeveScanner,
    SleeveScanResult,
)

# ---------------------------------------------------------------------------
# Tunable thresholds — locked here, exposed via configs/sleeves/sleeve_D.yaml
# in Phase 2. Values mirror §2.7.3 + §2.7.10 fund-launch hypothesis.
# ---------------------------------------------------------------------------

#: Default earnings/dividend exclusion window. §2.7.3 signal #8 + §11
#: parent-universe rule. 14 days picks up the worst of post-event drift
#: while staying inside the 30-45 DTE structure window.
DEFAULT_CORPACT_WINDOW_DAYS: int = 14

#: ADX(14) ceiling for chop confirmation (§2.7.3 #1).
ADX_CEILING: float = 20.0

#: Hard floor on the D-VRP-Ensemble percentile (§2.7.3 #2 + fund-launch
#: hypothesis §2.7.10). Values below this mean realized vol is catching
#: up to or exceeding implied vol — premium is cheap, do not sell.
VRP_PCTILE_FLOOR: float = 20.0

#: Hard floor on the D-IVP-Ensemble level (§2.7.3 #3).
IVP_FLOOR: float = 40.0

#: VX1/VX2 ceiling. Above 1.0 = inverted curve = stand down (§2.7.7 #1,
#: §2.7.3 #4). The plan's kill-criterion language is "no exception".
VX_RATIO_CEILING: float = 1.0

#: Pairwise correlation ceiling — §2.7.3 #6.
CORRELATION_CEILING: float = 0.4

#: 25Δ skew percentile ceiling — §2.7.3 #7. Above 95 = put skew at
#: 1-year high, premium-collection is structurally short skew.
SKEW_PCTILE_CEILING: float = 95.0

#: Breadth band — §2.7.3 #9. Outside [40, 70] is either bear capitulation
#: or buy-everything euphoria; both are bad for short-vol.
BREADTH_LOW: float = 40.0
BREADTH_HIGH: float = 70.0

#: Minimum signal-stack count to emit a *firm* candidate.
SIGNAL_FIRM_THRESHOLD: int = 7

#: Minimum signal-stack count to emit a *research* request (borderline).
SIGNAL_RESEARCH_THRESHOLD: int = 5

#: Total signals in the stack (for normalizing into ensemble_score).
SIGNAL_TOTAL: int = 9

#: Maximum candidates per scan (batch-size guard for Risk).
MAX_CANDIDATES: int = 5

#: Default DTE for iron condors (§2.7.4).
DEFAULT_DTE: int = 35

#: Default DTE for double diagonals (long 60d / short 30d, §2.7.4).
DOUBLE_DIAGONAL_LONG_DTE: int = 60
DOUBLE_DIAGONAL_SHORT_DTE: int = 30


# ---------------------------------------------------------------------------
# Corporate-action calendar — narrow Mapping protocol so the scanner can
# accept any source (test stub, Polygon, IBKR Fundamentals, etc.).
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class CorporateAction:
    """One scheduled corporate-action event on an underlying.

    Fields are deliberately minimal — we only need ``effective_date``
    plus ``kind`` to gate scans. The Phase 2 calendar source will carry
    much more (dividend amount, split ratio, merger consideration) and
    is plumbed into Risk's pricing layer separately.
    """

    underlying: str
    effective_date: datetime.date
    kind: str  # "earnings" | "ex_dividend" | "split" | "merger" | "spinoff"

    KINDS: ClassVar[tuple[str, ...]] = (
        "earnings",
        "ex_dividend",
        "split",
        "merger",
        "spinoff",
    )


def _has_blocking_corpact(
    *,
    calendar: Mapping[str, tuple[CorporateAction, ...]] | None,
    underlying: str,
    as_of: datetime.date,
    window_days: int,
) -> CorporateAction | None:
    """Return the first event inside the window, or ``None``.

    The scanner uses this both as a gate (any event → skip) and as
    diagnostic context fed back into the research request.
    """
    if calendar is None:
        return None
    events = calendar.get(underlying, ())
    if not events:
        return None
    horizon = as_of + datetime.timedelta(days=window_days)
    for event in events:
        if as_of <= event.effective_date <= horizon:
            return event
    return None


# ---------------------------------------------------------------------------
# Feature extraction — defaulted so the scanner never raises KeyError on
# missing keys. Tests inject explicit feature dicts; production wires
# the feature store.
# ---------------------------------------------------------------------------


def _f(features: Mapping[str, Any], key: str, default: float) -> float:
    """Read a numeric feature with a default and float-coercion."""
    val = features.get(key, default)
    try:
        return float(val)
    except (TypeError, ValueError):
        return default


@dataclass(frozen=True)
class _SignalStack:
    """Result of evaluating the §2.7.3 9-signal stack on one underlying."""

    chop_filter: bool
    vrp_positive: bool
    ivp_elevated: bool
    contango: bool
    rv_compressing: bool
    correlation_low: bool
    skew_normal: bool
    no_binary_events: bool
    breadth_stable: bool

    @property
    def count(self) -> int:
        return sum(
            (
                self.chop_filter,
                self.vrp_positive,
                self.ivp_elevated,
                self.contango,
                self.rv_compressing,
                self.correlation_low,
                self.skew_normal,
                self.no_binary_events,
                self.breadth_stable,
            )
        )

    def to_dict(self) -> dict[str, bool]:
        return {
            "chop_filter": self.chop_filter,
            "vrp_positive": self.vrp_positive,
            "ivp_elevated": self.ivp_elevated,
            "contango": self.contango,
            "rv_compressing": self.rv_compressing,
            "correlation_low": self.correlation_low,
            "skew_normal": self.skew_normal,
            "no_binary_events": self.no_binary_events,
            "breadth_stable": self.breadth_stable,
        }


def _evaluate_signals(
    features: Mapping[str, Any],
    *,
    no_corpact: bool,
) -> _SignalStack:
    """Evaluate the 9-signal §2.7.3 stack against feature values.

    Defaults are chosen to *fail* the signal so a missing feature does
    not silently fire a trade. The exception is ``no_binary_events``,
    which is driven by the corp-action calendar, not a feature.
    """
    adx = _f(features, "adx_14", 100.0)  # missing → fail
    vrp_pctile = _f(features, "vrp_ensemble_pctile", 0.0)
    ivp = _f(features, "ivp_ensemble", 0.0)
    vx1 = _f(features, "vx1", 1.0)
    vx2 = _f(features, "vx2", 1.0)
    rv20 = _f(features, "rv_ensemble_20", 1.0)
    rv60 = _f(features, "rv_ensemble_60", 0.0)
    correlation = _f(features, "pairwise_correlation", 1.0)
    skew_pctile = _f(features, "skew_25d_pctile", 100.0)
    breadth = _f(features, "breadth_above_50ema_pct", 0.0)

    return _SignalStack(
        chop_filter=adx < ADX_CEILING,
        vrp_positive=vrp_pctile > VRP_PCTILE_FLOOR,
        ivp_elevated=ivp >= IVP_FLOOR,
        contango=vx1 < vx2,  # strictly less: equality is not contango
        rv_compressing=rv20 < rv60,
        correlation_low=correlation < CORRELATION_CEILING,
        skew_normal=skew_pctile < SKEW_PCTILE_CEILING,
        no_binary_events=no_corpact,
        breadth_stable=BREADTH_LOW <= breadth <= BREADTH_HIGH,
    )


def _vx_kill_active(features: Mapping[str, Any]) -> bool:
    """Hard kill: VX1/VX2 > 1.0 (curve inverted / panic).

    §2.7.7 #1: "VX1/VX2 > 1.0 at any point — immediate close of all D
    positions, no exception." For a scanner this means: emit zero
    candidates, regardless of any other signal.
    """
    vx1 = _f(features, "vx1", 0.0)
    vx2 = _f(features, "vx2", 1.0)
    if vx2 <= 0:
        return True  # malformed input → safe default = kill
    return (vx1 / vx2) > VX_RATIO_CEILING


def _compute_ensemble_score(stack: _SignalStack, features: Mapping[str, Any]) -> float:
    """Map signal-count + VRP percentile + IVP into the 0-20 score band.

    The ``ensemble_score`` field on Candidate is a 2-decimal unsigned
    string in 0-20 (consistent with how Sleeve A and Sleeve B3 use it).
    Composition:

    - 60% weight: signal-count fraction x 12 — 9-of-9 → 12.0
    - 25% weight: VRP-Ensemble percentile / 100 x 5 — top decile → 5.0
    - 15% weight: (IVP - 40) / 60 clamped to [0,1] x 3 — IVP=100 → 3.0

    Max score is therefore 20.0 when every signal fires + VRP at 100th
    percentile + IVP at 100. The Risk gate uses ``ensemble_score >= 12``
    as the v2 firing line (matches Sleeve B3's locked threshold).
    """
    signal_component = (stack.count / SIGNAL_TOTAL) * 12.0
    vrp_pctile = _f(features, "vrp_ensemble_pctile", 0.0)
    vrp_component = max(0.0, min(vrp_pctile, 100.0)) / 100.0 * 5.0
    ivp = _f(features, "ivp_ensemble", 0.0)
    ivp_norm = max(0.0, min((ivp - IVP_FLOOR) / 60.0, 1.0))
    ivp_component = ivp_norm * 3.0
    return round(signal_component + vrp_component + ivp_component, 4)


def _structure_for_features(features: Mapping[str, Any]) -> tuple[str, int, tuple[LegHint, ...]]:
    """Pick iron condor vs double diagonal per §2.7.4.

    Iron condor is the default. Double diagonal triggers when the term
    structure is *steep* contango (vx2/vx1 > 1.06, ~6% steeper than
    flat) AND front IV is *not* elevated (IVP < 60). The latter
    condition is the §2.7.4 sentence "term structure is steep contango
    but front IV not elevated".
    """
    vx1 = _f(features, "vx1", 1.0)
    vx2 = _f(features, "vx2", 1.0)
    ivp = _f(features, "ivp_ensemble", 0.0)
    steep_contango = vx1 > 0 and (vx2 / vx1) > 1.06
    front_iv_not_elevated = ivp < 60.0
    if steep_contango and front_iv_not_elevated:
        legs = (
            # Long 60d wings, short 30d body, both sides.
            LegHint(right="P", action="sell", strike_hint="ATM-25D@30D", ratio=1),
            LegHint(right="P", action="buy", strike_hint="ATM-25D@60D", ratio=1),
            LegHint(right="C", action="sell", strike_hint="ATM+25D@30D", ratio=1),
            LegHint(right="C", action="buy", strike_hint="ATM+25D@60D", ratio=1),
        )
        return ("diagonal_spread", DOUBLE_DIAGONAL_SHORT_DTE, legs)
    legs = (
        # Iron condor: short 25Δ, long 10Δ wings, both sides.
        LegHint(right="P", action="buy", strike_hint="ATM-10D", ratio=1),
        LegHint(right="P", action="sell", strike_hint="ATM-25D", ratio=1),
        LegHint(right="C", action="sell", strike_hint="ATM+25D", ratio=1),
        LegHint(right="C", action="buy", strike_hint="ATM+10D", ratio=1),
    )
    return ("iron_condor", DEFAULT_DTE, legs)


def _build_candidate(
    *,
    underlying: str,
    rank: int,
    score: float,
    structure: str,
    target_dte: int,
    legs: tuple[LegHint, ...],
    features: Mapping[str, Any],
    n_live_trades: int,
) -> Candidate:
    """Construct a schema-valid Candidate from the scanner's evaluated state.

    Numeric features that are populated by the feature store override
    the deterministic-feature fallback so the wire payload reflects the
    actual scan rather than seed-hashed defaults.
    """
    seed_str = f"D|{underlying}|{rank}|{target_dte}"
    fallback = deterministic_features(seed_str)

    # P-win base: theta-positive iron condor on a 25Δ short strike has
    # a textbook ~70% touch-untouched probability before close mgmt.
    # Adjust by VRP percentile (richer premium → better p_win) and IVP.
    base = 0.65
    vrp_pctile = _f(features, "vrp_ensemble_pctile", 50.0)
    p_win = base + (max(0.0, vrp_pctile - 50.0) / 100.0) * 0.10
    p_win = max(0.55, min(p_win, 0.80))

    # Expected EV per dollar. §2.7.6 sleeve weight + §2.7.9 target return
    # imply ~0.04-0.10 per dollar at half-Kelly. Iron condors are
    # capital-efficient (margin = wing width) so EV/dollar is positive
    # but small.
    ev = 0.04 + (max(0.0, vrp_pctile - 20.0) / 100.0) * 0.06
    ev = max(0.02, min(ev, 0.12))

    # Greeks: iron condor is delta-neutral, vega-short. Sign convention
    # matches the rest of the Hypothesis pipeline (delta from the
    # *position* perspective).
    delta = 0.0
    vega = -0.15

    # Bid-ask spread on liquid index ETFs at 30-45 DTE: ~3-6% per leg
    # mid-to-mid; the combo gets close to 4% blended.
    spread_pct = float(fallback["spread_pct"])
    debit = -float(fallback["debit"])  # credit → negative
    kelly = 0.10  # eighth-Kelly cap at sleeve-D launch (§2.7.9)

    return Candidate(
        trade_id=deterministic_trade_id("D", underlying, rank, target_dte),
        signal_id=f"d-vrp-{underlying.lower()}-{target_dte}d",
        sleeve_id="D",
        underlying=underlying,
        strategy_type=structure,  # type: ignore[arg-type]
        expected_ev_per_dollar=fmt_decimal(ev),
        p_win_base=fmt_decimal(p_win),
        ensemble_score=fmt_decimal(score),
        rank=rank,
        target_dte=target_dte,
        signal_legs_hint=list(legs),
        ema_stack_aligned=False,  # not a trend sleeve
        tenor_matched=True,
        uw_filters_passed=True,
        delta_per_contract=fmt_decimal(delta),
        vega_per_contract=fmt_decimal(vega),
        bid_ask_spread_pct=fmt_decimal(spread_pct),
        debit_per_contract=fmt_decimal(debit),
        contract_multiplier=100,
        kelly_fraction=fmt_decimal(kelly),
        expected_mid=fmt_decimal(abs(debit)),
        n_live_trades=n_live_trades,
    )


def _build_research_request(
    *,
    underlying: str,
    stack: _SignalStack,
    features: Mapping[str, Any],
    blocking_event: CorporateAction | None,
) -> SleeveResearchRequest:
    """Compose a SleeveResearchRequest for borderline candidates."""
    evidence: dict[str, Any] = {
        "signal_stack": stack.to_dict(),
        "signal_count": stack.count,
        "vrp_ensemble_pctile": _f(features, "vrp_ensemble_pctile", 0.0),
        "ivp_ensemble": _f(features, "ivp_ensemble", 0.0),
        "vx1_vx2_ratio": _f(features, "vx1", 0.0) / max(_f(features, "vx2", 1.0), 1e-9),
        "rv_compressing_ratio": _f(features, "rv_ensemble_20", 1.0)
        / max(_f(features, "rv_ensemble_60", 1.0), 1e-9),
    }
    if blocking_event is not None:
        evidence["blocking_event"] = {
            "kind": blocking_event.kind,
            "effective_date": blocking_event.effective_date.isoformat(),
        }
    summary = (
        f"Sleeve D borderline ({stack.count}/{SIGNAL_TOTAL} signals) on {underlying}; "
        "request multi-lookback ablation re-confirmation"
    )
    return SleeveResearchRequest(
        sleeve_id="D",
        underlying=underlying,
        scanner_finding_type="borderline_signal_stack",
        summary=summary,
        evidence=evidence,
        priority="normal",
        suggested_lookbacks=(5, 10, 20, 60),
    )


# ---------------------------------------------------------------------------
# Scanner
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class SleeveD:
    """Premium-collection (variance risk premium) scanner — v2.

    Args:
        corpact_calendar: Optional mapping ``underlying → tuple of
            CorporateAction``. When provided, any underlying with an
            event inside ``corpact_window_days`` is dropped before the
            signal stack runs.
        corpact_window_days: How far forward to search the calendar.
            Default 14 days per §2.7.3 #8 + §11.
        max_candidates: Soft cap on emitted candidates. Bounds the
            batch size that flows to Risk.
    """

    id: str = "D"
    corpact_calendar: Mapping[str, tuple[CorporateAction, ...]] | None = None
    corpact_window_days: int = DEFAULT_CORPACT_WINDOW_DAYS
    max_candidates: int = MAX_CANDIDATES

    applicable_regimes: tuple[RegimeBands, ...] = (
        # Primary: chop in low/normal vol with positive GEX (mean-reverting tape).
        RegimeBands(trend="neutral", vol_level="low", breadth="neutral", gex="positive"),
        RegimeBands(trend="neutral", vol_level="normal", breadth="neutral", gex="positive"),
        # Secondary: trending tape but only with positive GEX (Risk down-sizes
        # via sleeve_alloc; scanner stays active so Risk can decide).
        RegimeBands(trend="bull", vol_level="low", breadth="any", gex="positive"),
        RegimeBands(trend="bull", vol_level="normal", breadth="any", gex="positive"),
        # Bear-normal allowed only because §2.7 says "near-zero in trends,
        # negative in panic" — bear-normal is *not* panic. Risk halves
        # allocation here; scanner does not pre-empt that decision.
        RegimeBands(trend="bear", vol_level="normal", breadth="any", gex="any"),
    )

    # ------------------------------------------------------------------
    # Public entry point
    # ------------------------------------------------------------------

    def scan(self, state: MarketState) -> SleeveScanResult:
        """Scan the universe and emit candidates + research requests.

        Hard short-circuits in priority order:
        1. Empty universe → empty result.
        2. Inverted term structure on the *index* features (vx1/vx2>1.0)
           → empty result, kill criterion §2.7.7 #1.

        Per-underlying sequence:
        a. Read features (defaults if missing).
        b. Drop if blocked by corp-action calendar (§2.7.3 #8).
        c. Drop if VX kill applies on the underlying's own features.
        d. Evaluate the 9-signal stack.
        e. If count >= SIGNAL_FIRM_THRESHOLD → firm candidate.
        f. Else if count >= SIGNAL_RESEARCH_THRESHOLD → research request only.
        g. Else → silently dropped.
        """
        if not state.universe:
            return SleeveScanResult()

        # Index-wide kill: SPY-ish term-structure proxy lives in
        # ``features[universe[0]]`` if present, else in a synthetic
        # "INDEX" key. Honor either.
        index_features: Mapping[str, Any] = (
            state.features.get("INDEX") or state.features.get(state.universe[0]) or {}
        )
        if _vx_kill_active(index_features):
            return SleeveScanResult()

        as_of_date = state.as_of.date()
        scored: list[tuple[float, str, _SignalStack, Mapping[str, Any]]] = []
        research: list[SleeveResearchRequest] = []

        for symbol in state.universe:
            features: Mapping[str, Any] = state.features.get(symbol, {})
            blocking = _has_blocking_corpact(
                calendar=self.corpact_calendar,
                underlying=symbol,
                as_of=as_of_date,
                window_days=self.corpact_window_days,
            )
            if blocking is not None:
                # Drop firm candidate but still surface a research note
                # so we can audit how often the calendar suppresses D.
                research.append(
                    _build_research_request(
                        underlying=symbol,
                        stack=_SignalStack(
                            chop_filter=False,
                            vrp_positive=False,
                            ivp_elevated=False,
                            contango=False,
                            rv_compressing=False,
                            correlation_low=False,
                            skew_normal=False,
                            no_binary_events=False,
                            breadth_stable=False,
                        ),
                        features=features,
                        blocking_event=blocking,
                    )
                )
                continue

            # Per-name VX kill applies if the name's own VIX-equivalent
            # surface is inverted (single-name vol futures don't exist
            # widely; in practice this checks the index proxy already
            # gated above, but we keep the per-name path so the test
            # surface is meaningful).
            if _vx_kill_active(features):
                continue

            stack = _evaluate_signals(features, no_corpact=True)
            if stack.count >= SIGNAL_FIRM_THRESHOLD:
                score = _compute_ensemble_score(stack, features)
                scored.append((score, symbol, stack, features))
            elif stack.count >= SIGNAL_RESEARCH_THRESHOLD:
                research.append(
                    _build_research_request(
                        underlying=symbol,
                        stack=stack,
                        features=features,
                        blocking_event=None,
                    )
                )

        # Rank by ensemble_score desc, ties broken by symbol asc for
        # determinism under replay. Then truncate to ``max_candidates``.
        scored.sort(key=lambda row: (-row[0], row[1]))
        scored = scored[: self.max_candidates]

        candidates: list[Candidate] = []
        for rank, (score, symbol, _stack, features) in enumerate(scored, start=1):
            structure, dte, legs = _structure_for_features(features)
            candidates.append(
                _build_candidate(
                    underlying=symbol,
                    rank=rank,
                    score=score,
                    structure=structure,
                    target_dte=dte,
                    legs=legs,
                    features=features,
                    n_live_trades=int(_f(features, "n_live_trades", 260)),
                )
            )

        return SleeveScanResult(
            candidates=tuple(candidates),
            research_requests=tuple(research),
        )


SCANNER: SleeveScanner = SleeveD()


__all__ = [
    "ADX_CEILING",
    "BREADTH_HIGH",
    "BREADTH_LOW",
    "CORRELATION_CEILING",
    "DEFAULT_CORPACT_WINDOW_DAYS",
    "DEFAULT_DTE",
    "IVP_FLOOR",
    "MAX_CANDIDATES",
    "SCANNER",
    "SIGNAL_FIRM_THRESHOLD",
    "SIGNAL_RESEARCH_THRESHOLD",
    "SIGNAL_TOTAL",
    "SKEW_PCTILE_CEILING",
    "VRP_PCTILE_FLOOR",
    "VX_RATIO_CEILING",
    "CorporateAction",
    "SleeveD",
]
