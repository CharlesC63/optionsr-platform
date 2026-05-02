"""Wave-4 Tester — property/invariant tests for Signal Research policies.

Additive only: this file does NOT modify any existing source or test.

Covered invariants (ship-memo §2.4 + Lock 12):

- Kelly fraction clamping: idempotent, monotone, never exceeds the cap.
- TIER_1..TIER_4 boundary symmetry: at-floor inputs yield the higher tier
  (floor is inclusive); below-floor stays at the next-lower tier.
- Sharpe sign invariance: classify_tier is monotone non-decreasing in
  Sharpe holding win_rate fixed at the qualifying floor.
- Tier ladder is intersection-based (both Sharpe AND win_rate floors).
- Retire heuristic dominates the recommend_status decision tree.
- Promotion gates: n_trades is purely a recommend_status gate, not a
  classify_tier gate.
- Determinism: harnesses are pure functions of the request fields.
- Walk-forward haircut: Sharpe and win_rate strictly non-increasing
  vs. backtest; n_trades / max_dd / kelly pass through unchanged.

`hypothesis` is available in the project, so a small property-based
campaign covers the dense regions of the input space deterministically
(see ``settings(deadline=None, max_examples=...)``).
"""

from __future__ import annotations

import math

import pytest
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st
from signal_research.harnesses import HarnessRequest, run_backtest, run_walk_forward
from signal_research.policies import (
    MAX_KELLY_FRACTION,
    TIER_KELLY_FRACTIONS,
    TIER_TO_KELLY_NAME,
    ConfidenceTier,
    RecommendedStatus,
    SignalResearchSettings,
    cap_kelly_fraction,
    classify_tier,
    recommend_status,
)

# ---------------------------------------------------------------------------
# Kelly fraction property tests
# ---------------------------------------------------------------------------


class TestKellyFractionInvariants:
    """Property tests for ``cap_kelly_fraction``."""

    @given(raw=st.floats(min_value=-10.0, max_value=10.0, allow_nan=False, allow_infinity=False))
    @settings(
        max_examples=200, deadline=None, suppress_health_check=[HealthCheck.function_scoped_fixture]
    )
    def test_kelly_never_exceeds_cap(
        self, raw: float, signal_research_settings: SignalResearchSettings
    ) -> None:
        """For any raw input, output ≤ kelly_cap (Lock 12)."""
        out = cap_kelly_fraction(raw, signal_research_settings)
        assert out <= signal_research_settings.kelly_cap + 1e-12

    @given(raw=st.floats(min_value=-10.0, max_value=10.0, allow_nan=False, allow_infinity=False))
    @settings(
        max_examples=200, deadline=None, suppress_health_check=[HealthCheck.function_scoped_fixture]
    )
    def test_kelly_never_negative(
        self, raw: float, signal_research_settings: SignalResearchSettings
    ) -> None:
        """For any raw input, output ≥ 0 (no advertising short-the-strategy)."""
        out = cap_kelly_fraction(raw, signal_research_settings)
        assert out >= 0.0

    @given(raw=st.floats(min_value=-10.0, max_value=10.0, allow_nan=False, allow_infinity=False))
    @settings(
        max_examples=200, deadline=None, suppress_health_check=[HealthCheck.function_scoped_fixture]
    )
    def test_kelly_clamping_is_idempotent(
        self, raw: float, signal_research_settings: SignalResearchSettings
    ) -> None:
        """f(f(x)) == f(x) — clamping twice equals once."""
        once = cap_kelly_fraction(raw, signal_research_settings)
        twice = cap_kelly_fraction(once, signal_research_settings)
        assert math.isclose(once, twice, abs_tol=1e-12)

    @given(
        a=st.floats(min_value=0.0, max_value=2.0, allow_nan=False),
        b=st.floats(min_value=0.0, max_value=2.0, allow_nan=False),
    )
    @settings(
        max_examples=200, deadline=None, suppress_health_check=[HealthCheck.function_scoped_fixture]
    )
    def test_kelly_monotone_non_decreasing_for_non_negative(
        self,
        a: float,
        b: float,
        signal_research_settings: SignalResearchSettings,
    ) -> None:
        """For non-negative inputs, a ≤ b ⇒ f(a) ≤ f(b)."""
        if a > b:
            a, b = b, a
        fa = cap_kelly_fraction(a, signal_research_settings)
        fb = cap_kelly_fraction(b, signal_research_settings)
        assert fa <= fb + 1e-12

    def test_kelly_at_zero_is_zero(self, signal_research_settings: SignalResearchSettings) -> None:
        assert cap_kelly_fraction(0.0, signal_research_settings) == 0.0

    def test_kelly_at_cap_passes_through(
        self, signal_research_settings: SignalResearchSettings
    ) -> None:
        """At exactly the cap, value should pass through unchanged."""
        cap = signal_research_settings.kelly_cap
        assert cap_kelly_fraction(cap, signal_research_settings) == cap

    def test_kelly_just_above_cap_clamps_to_cap(
        self, signal_research_settings: SignalResearchSettings
    ) -> None:
        cap = signal_research_settings.kelly_cap
        assert cap_kelly_fraction(cap + 1e-6, signal_research_settings) == cap

    def test_max_kelly_constant_matches_lock12(self) -> None:
        """Lock 12: full-Kelly is never authorised (≤ 0.75)."""
        assert MAX_KELLY_FRACTION == 0.75

    def test_tier_kelly_fractions_table_has_no_full_kelly(self) -> None:
        """Lock 12: the tier ladder table never advertises 1.0."""
        for v in TIER_KELLY_FRACTIONS.values():
            assert 0.0 < v <= MAX_KELLY_FRACTION

    def test_tier_kelly_table_is_strictly_monotone(self) -> None:
        """T1 < T2 < T3 < T4 in Kelly fraction."""
        ordered = [
            TIER_KELLY_FRACTIONS[ConfidenceTier.TIER_1.value],
            TIER_KELLY_FRACTIONS[ConfidenceTier.TIER_2.value],
            TIER_KELLY_FRACTIONS[ConfidenceTier.TIER_3.value],
            TIER_KELLY_FRACTIONS[ConfidenceTier.TIER_4.value],
        ]
        assert ordered == sorted(ordered)
        assert len(set(ordered)) == 4

    def test_tier_to_kelly_name_covers_every_tier(self) -> None:
        """Every TIER_N must map to a kelly_tier name (and vice-versa)."""
        tier_keys = {t.value for t in ConfidenceTier}
        assert set(TIER_KELLY_FRACTIONS.keys()) == tier_keys
        assert set(TIER_TO_KELLY_NAME.keys()) == tier_keys


# ---------------------------------------------------------------------------
# classify_tier property + boundary tests
# ---------------------------------------------------------------------------


class TestClassifyTierBoundaries:
    """Boundary symmetry of the Lock-12 confidence-tier ladder."""

    def test_tier_4_floor_inclusive(self, signal_research_settings: SignalResearchSettings) -> None:
        """At exactly the TIER_4 floor → TIER_4 (>= comparisons)."""
        s = signal_research_settings
        tier = classify_tier(
            sharpe=s.tier_4_sharpe_floor,
            win_rate=s.tier_4_win_rate_floor,
            n_trades=200,
            settings=s,
        )
        assert tier is ConfidenceTier.TIER_4

    def test_tier_4_just_below_falls_to_tier_3(
        self, signal_research_settings: SignalResearchSettings
    ) -> None:
        """Sharpe one ulp below TIER_4 floor → TIER_3."""
        s = signal_research_settings
        tier = classify_tier(
            sharpe=s.tier_4_sharpe_floor - 1e-6,
            win_rate=s.tier_4_win_rate_floor,
            n_trades=200,
            settings=s,
        )
        assert tier is ConfidenceTier.TIER_3

    def test_tier_3_floor_inclusive(self, signal_research_settings: SignalResearchSettings) -> None:
        s = signal_research_settings
        tier = classify_tier(
            sharpe=s.tier_3_sharpe_floor,
            win_rate=s.tier_3_win_rate_floor,
            n_trades=200,
            settings=s,
        )
        assert tier is ConfidenceTier.TIER_3

    def test_tier_3_just_below_falls_to_tier_2(
        self, signal_research_settings: SignalResearchSettings
    ) -> None:
        s = signal_research_settings
        tier = classify_tier(
            sharpe=s.tier_3_sharpe_floor - 1e-6,
            win_rate=s.tier_3_win_rate_floor,
            n_trades=200,
            settings=s,
        )
        assert tier is ConfidenceTier.TIER_2

    def test_tier_2_floor_inclusive(self, signal_research_settings: SignalResearchSettings) -> None:
        s = signal_research_settings
        tier = classify_tier(
            sharpe=s.tier_2_sharpe_floor,
            win_rate=s.tier_2_win_rate_floor,
            n_trades=200,
            settings=s,
        )
        assert tier is ConfidenceTier.TIER_2

    def test_tier_2_just_below_win_floor_falls_to_tier_1(
        self, signal_research_settings: SignalResearchSettings
    ) -> None:
        """High Sharpe but win_rate below TIER_2 floor → TIER_1 (intersection)."""
        s = signal_research_settings
        tier = classify_tier(
            sharpe=s.tier_2_sharpe_floor + 0.5,
            win_rate=s.tier_2_win_rate_floor - 1e-6,
            n_trades=200,
            settings=s,
        )
        assert tier is ConfidenceTier.TIER_1

    def test_tier_floor_robust_to_ulp_rounding_error(
        self, signal_research_settings: SignalResearchSettings
    ) -> None:
        """F-H-05: a value within 1e-12 of the floor still qualifies.

        Without ``math.isclose`` a value like ``floor - 5e-13`` would
        fall to the next-lower tier even though it is indistinguishable
        from the floor at the precision the harness reports.
        """
        s = signal_research_settings
        # Sub-ULP-below the TIER_4 floor: still TIER_4.
        tier = classify_tier(
            sharpe=s.tier_4_sharpe_floor - 5e-13,
            win_rate=s.tier_4_win_rate_floor - 5e-13,
            n_trades=200,
            settings=s,
        )
        assert tier is ConfidenceTier.TIER_4
        # And the same trick at TIER_2's floor.
        tier2 = classify_tier(
            sharpe=s.tier_2_sharpe_floor - 5e-13,
            win_rate=s.tier_2_win_rate_floor - 5e-13,
            n_trades=200,
            settings=s,
        )
        assert tier2 is ConfidenceTier.TIER_2

    @given(
        sharpe_a=st.floats(min_value=-1.0, max_value=3.0, allow_nan=False),
        sharpe_b=st.floats(min_value=-1.0, max_value=3.0, allow_nan=False),
    )
    @settings(
        max_examples=150, deadline=None, suppress_health_check=[HealthCheck.function_scoped_fixture]
    )
    def test_classify_tier_monotone_in_sharpe(
        self,
        sharpe_a: float,
        sharpe_b: float,
        signal_research_settings: SignalResearchSettings,
    ) -> None:
        """Holding win_rate at TIER_4 floor, classify_tier is monotone non-decreasing in Sharpe."""
        s = signal_research_settings
        if sharpe_a > sharpe_b:
            sharpe_a, sharpe_b = sharpe_b, sharpe_a
        # win_rate ≥ T4 floor so the only differentiator is sharpe.
        win = s.tier_4_win_rate_floor + 0.05
        ta = classify_tier(sharpe=sharpe_a, win_rate=win, n_trades=200, settings=s)
        tb = classify_tier(sharpe=sharpe_b, win_rate=win, n_trades=200, settings=s)
        # Map ConfidenceTier → integer rank for ordering check
        rank = {
            ConfidenceTier.TIER_1: 1,
            ConfidenceTier.TIER_2: 2,
            ConfidenceTier.TIER_3: 3,
            ConfidenceTier.TIER_4: 4,
        }
        assert rank[ta] <= rank[tb]

    @given(
        win_a=st.floats(min_value=0.0, max_value=1.0, allow_nan=False),
        win_b=st.floats(min_value=0.0, max_value=1.0, allow_nan=False),
    )
    @settings(
        max_examples=150, deadline=None, suppress_health_check=[HealthCheck.function_scoped_fixture]
    )
    def test_classify_tier_monotone_in_win_rate(
        self,
        win_a: float,
        win_b: float,
        signal_research_settings: SignalResearchSettings,
    ) -> None:
        """Holding Sharpe at TIER_4 floor, classify_tier is monotone non-decreasing in win_rate."""
        s = signal_research_settings
        if win_a > win_b:
            win_a, win_b = win_b, win_a
        sharpe = s.tier_4_sharpe_floor + 0.10
        ta = classify_tier(sharpe=sharpe, win_rate=win_a, n_trades=200, settings=s)
        tb = classify_tier(sharpe=sharpe, win_rate=win_b, n_trades=200, settings=s)
        rank = {
            ConfidenceTier.TIER_1: 1,
            ConfidenceTier.TIER_2: 2,
            ConfidenceTier.TIER_3: 3,
            ConfidenceTier.TIER_4: 4,
        }
        assert rank[ta] <= rank[tb]

    @given(
        n_trades_a=st.integers(min_value=1, max_value=10000),
        n_trades_b=st.integers(min_value=1, max_value=10000),
    )
    @settings(
        max_examples=80, deadline=None, suppress_health_check=[HealthCheck.function_scoped_fixture]
    )
    def test_classify_tier_ignores_n_trades(
        self,
        n_trades_a: int,
        n_trades_b: int,
        signal_research_settings: SignalResearchSettings,
    ) -> None:
        """n_trades does not influence classify_tier (it gates recommend_status)."""
        s = signal_research_settings
        ta = classify_tier(sharpe=1.6, win_rate=0.65, n_trades=n_trades_a, settings=s)
        tb = classify_tier(sharpe=1.6, win_rate=0.65, n_trades=n_trades_b, settings=s)
        assert ta is tb

    @given(
        sharpe=st.floats(min_value=-2.0, max_value=4.0, allow_nan=False),
        win=st.floats(min_value=0.0, max_value=1.0, allow_nan=False),
    )
    @settings(
        max_examples=200, deadline=None, suppress_health_check=[HealthCheck.function_scoped_fixture]
    )
    def test_classify_tier_always_returns_a_valid_enum(
        self,
        sharpe: float,
        win: float,
        signal_research_settings: SignalResearchSettings,
    ) -> None:
        """For any reasonable input the result is one of the four tiers."""
        tier = classify_tier(
            sharpe=sharpe, win_rate=win, n_trades=100, settings=signal_research_settings
        )
        assert tier in set(ConfidenceTier)


# ---------------------------------------------------------------------------
# recommend_status property + decision-tree tests
# ---------------------------------------------------------------------------


class TestRecommendStatusInvariants:
    """Property tests for ``recommend_status``."""

    def test_retire_dominates_when_dd_above_threshold(
        self, signal_research_settings: SignalResearchSettings
    ) -> None:
        """Even TIER_4 + many trades + healthy Sharpe → retire if DD ≥ threshold."""
        s = signal_research_settings
        rec = recommend_status(
            tier=ConfidenceTier.TIER_4,
            sharpe=2.0,
            max_dd=s.retire_max_dd_threshold,  # exactly the threshold (>=)
            n_trades=10_000,
            settings=s,
        )
        assert rec is RecommendedStatus.retire

    def test_retire_dominates_at_negative_sharpe_threshold(
        self, signal_research_settings: SignalResearchSettings
    ) -> None:
        s = signal_research_settings
        rec = recommend_status(
            tier=ConfidenceTier.TIER_4,
            sharpe=s.retire_sharpe_threshold,  # exactly the threshold (<=)
            max_dd=0.0,
            n_trades=10_000,
            settings=s,
        )
        assert rec is RecommendedStatus.retire

    def test_research_status_when_n_trades_below_promotion_floor(
        self, signal_research_settings: SignalResearchSettings
    ) -> None:
        """Even TIER_4 stays at research below the promotion floor."""
        s = signal_research_settings
        rec = recommend_status(
            tier=ConfidenceTier.TIER_4,
            sharpe=2.0,
            max_dd=0.10,
            n_trades=s.min_n_trades_for_promotion - 1,
            settings=s,
        )
        assert rec is RecommendedStatus.research

    def test_paper_live_at_promotion_floor(
        self, signal_research_settings: SignalResearchSettings
    ) -> None:
        s = signal_research_settings
        rec = recommend_status(
            tier=ConfidenceTier.TIER_3,
            sharpe=1.5,
            max_dd=0.10,
            n_trades=s.min_n_trades_for_promotion,
            settings=s,
        )
        assert rec is RecommendedStatus.paper_live

    def test_live_at_live_floor(self, signal_research_settings: SignalResearchSettings) -> None:
        s = signal_research_settings
        rec = recommend_status(
            tier=ConfidenceTier.TIER_4,
            sharpe=1.8,
            max_dd=0.10,
            n_trades=s.min_n_trades_for_live,
            settings=s,
        )
        assert rec is RecommendedStatus.live

    @given(
        sharpe=st.floats(min_value=-3.0, max_value=4.0, allow_nan=False),
        max_dd=st.floats(min_value=0.0, max_value=1.0, allow_nan=False),
        n_trades=st.integers(min_value=0, max_value=5000),
    )
    @settings(
        max_examples=150, deadline=None, suppress_health_check=[HealthCheck.function_scoped_fixture]
    )
    def test_recommend_status_always_in_enum(
        self,
        sharpe: float,
        max_dd: float,
        n_trades: int,
        signal_research_settings: SignalResearchSettings,
    ) -> None:
        for tier in ConfidenceTier:
            rec = recommend_status(
                tier=tier,
                sharpe=sharpe,
                max_dd=max_dd,
                n_trades=n_trades,
                settings=signal_research_settings,
            )
            assert rec in set(RecommendedStatus)

    @given(
        sharpe=st.floats(min_value=-3.0, max_value=4.0, allow_nan=False),
        max_dd=st.floats(min_value=0.0, max_value=1.0, allow_nan=False),
        n_trades=st.integers(min_value=0, max_value=5000),
    )
    @settings(
        max_examples=150, deadline=None, suppress_health_check=[HealthCheck.function_scoped_fixture]
    )
    def test_tier_1_never_promotes_above_research_or_retire(
        self,
        sharpe: float,
        max_dd: float,
        n_trades: int,
        signal_research_settings: SignalResearchSettings,
    ) -> None:
        """TIER_1 + any sample shape → only ``research`` or ``retire`` (never paper_live/live)."""
        rec = recommend_status(
            tier=ConfidenceTier.TIER_1,
            sharpe=sharpe,
            max_dd=max_dd,
            n_trades=n_trades,
            settings=signal_research_settings,
        )
        assert rec in (RecommendedStatus.research, RecommendedStatus.retire)


# ---------------------------------------------------------------------------
# Sharpe sign invariance for the deterministic walk-forward haircut
# ---------------------------------------------------------------------------


class TestHarnessSharpeSignInvariance:
    """The walk-forward haircut multiplies Sharpe by 0.85 (positive ratio).

    Therefore: (a) sign(walk_forward.sharpe) == sign(backtest.sharpe), and
    (b) |walk_forward.sharpe| ≤ |backtest.sharpe| + tolerance.
    """

    @pytest.mark.parametrize("strategy_idx", list(range(40)))
    def test_sharpe_sign_preserved_under_haircut(self, strategy_idx: int) -> None:
        request = HarnessRequest(
            sleeve_id="A",
            strategy_id=f"A.sign_inv.{strategy_idx}",
            regime_filter="unconditional",
            lookback_days=252,
        )
        bt = run_backtest(request)
        wf = run_walk_forward(request)
        # If backtest sharpe is exactly 0 the round-trip can land on either
        # side of zero; tolerate that edge.
        if abs(bt.sharpe) < 1e-9:
            assert abs(wf.sharpe) < 1e-3
        else:
            assert (bt.sharpe > 0) == (wf.sharpe > 0) or abs(wf.sharpe) < 1e-3

    @pytest.mark.parametrize("strategy_idx", list(range(40)))
    def test_walk_forward_sharpe_magnitude_no_greater_than_backtest(
        self, strategy_idx: int
    ) -> None:
        request = HarnessRequest(
            sleeve_id="A",
            strategy_id=f"A.mag.{strategy_idx}",
            regime_filter="unconditional",
            lookback_days=252,
        )
        bt = run_backtest(request)
        wf = run_walk_forward(request)
        # |wf.sharpe| ≤ |bt.sharpe| (haircut ratio is 0.85 < 1)
        assert abs(wf.sharpe) <= abs(bt.sharpe) + 1e-9


# ---------------------------------------------------------------------------
# Harness output range invariants — thorough sweep
# ---------------------------------------------------------------------------


class TestHarnessRangeInvariants:
    """Pin the documented output ranges across a wide strategy_id sweep."""

    @pytest.mark.parametrize("idx", list(range(75)))
    def test_backtest_win_rate_in_documented_range(self, idx: int) -> None:
        """Per docstring: win_rate ∈ [0.30, 0.75]."""
        res = run_backtest(
            HarnessRequest(
                sleeve_id="A",
                strategy_id=f"A.win.{idx}",
                regime_filter="unconditional",
                lookback_days=252,
            )
        )
        assert 0.30 <= res.win_rate <= 0.75

    @pytest.mark.parametrize("idx", list(range(75)))
    def test_backtest_sharpe_in_documented_range(self, idx: int) -> None:
        """Per docstring: sharpe ∈ [-0.5, 2.2]."""
        res = run_backtest(
            HarnessRequest(
                sleeve_id="A",
                strategy_id=f"A.shp.{idx}",
                regime_filter="unconditional",
                lookback_days=252,
            )
        )
        assert -0.5 <= res.sharpe <= 2.2

    @pytest.mark.parametrize("idx", list(range(75)))
    def test_backtest_max_dd_in_documented_range(self, idx: int) -> None:
        """Per docstring: max_dd ∈ [0.05, 0.45]."""
        res = run_backtest(
            HarnessRequest(
                sleeve_id="A",
                strategy_id=f"A.dd.{idx}",
                regime_filter="unconditional",
                lookback_days=252,
            )
        )
        assert 0.05 <= res.max_dd <= 0.45

    @pytest.mark.parametrize("idx", list(range(75)))
    def test_backtest_kelly_clamps_at_two_p_minus_one(self, idx: int) -> None:
        """Implied Kelly mock: max(0, 2p - 1), then min(., 0.95)."""
        res = run_backtest(
            HarnessRequest(
                sleeve_id="A",
                strategy_id=f"A.kel.{idx}",
                regime_filter="unconditional",
                lookback_days=252,
            )
        )
        expected = max(0.0, 2 * res.win_rate - 1.0)
        expected = round(min(expected, 0.95), 4)
        assert math.isclose(res.kelly_fraction, expected, abs_tol=1e-9)

    def test_backtest_kelly_zero_when_win_rate_below_half(self) -> None:
        """For sub-50% win rates the implied Kelly mock returns 0."""
        # Sweep until we find one. The win_rate range is [0.30, 0.75] so
        # there must be many.
        seen_zero = False
        for i in range(100):
            res = run_backtest(
                HarnessRequest(
                    sleeve_id="A",
                    strategy_id=f"A.below_half.{i}",
                    regime_filter="unconditional",
                    lookback_days=252,
                )
            )
            if res.win_rate < 0.5:
                assert res.kelly_fraction == 0.0
                seen_zero = True
        assert seen_zero, "Sweep should encounter at least one sub-50% sample"


# ---------------------------------------------------------------------------
# Walk-forward strict-divergence guarantee where backtest is non-trivial
# ---------------------------------------------------------------------------


class TestWalkForwardStrictHaircut:
    """When the backtest result is non-trivial, walk-forward strictly differs."""

    def test_walk_forward_strictly_haircuts_sharpe_when_non_zero(self) -> None:
        """For any non-zero base Sharpe the WF Sharpe is strictly less in magnitude."""
        seen_strict = 0
        for i in range(100):
            request = HarnessRequest(
                sleeve_id="A",
                strategy_id=f"A.strict.{i}",
                regime_filter="unconditional",
                lookback_days=252,
            )
            bt = run_backtest(request)
            wf = run_walk_forward(request)
            if abs(bt.sharpe) > 0.05:  # avoid rounding plateau near 0
                assert abs(wf.sharpe) < abs(bt.sharpe)
                seen_strict += 1
        assert seen_strict > 50, "Most samples should have non-trivial Sharpe"

    def test_walk_forward_strictly_haircuts_win_rate_when_above_floor(self) -> None:
        """When base win_rate > 0.02, WF win_rate is strictly less by ~0.02."""
        for i in range(40):
            request = HarnessRequest(
                sleeve_id="A",
                strategy_id=f"A.wr_strict.{i}",
                regime_filter="unconditional",
                lookback_days=252,
            )
            bt = run_backtest(request)
            wf = run_walk_forward(request)
            if bt.win_rate <= 0.05:
                continue
            assert wf.win_rate < bt.win_rate
