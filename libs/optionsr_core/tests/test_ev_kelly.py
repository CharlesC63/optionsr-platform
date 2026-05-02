"""Tests for EV math and Kelly sizer."""

from __future__ import annotations

import pytest
from optionsr_core.ev import EVInputs, expected_value, two_sided_self_quote_ok
from optionsr_core.kelly import KellyTier, TierStats, kelly_fraction, select_kelly_tier


class TestExpectedValue:
    def test_positive_ev_clearly_winning(self) -> None:
        # Strong edge: 70% win prob, 200 win vs 80 loss. Survives 50% haircut.
        result = expected_value(EVInputs(win_probability=0.7, win_amount=200, loss_amount=80))
        assert result.expected_value > 0
        # Haircut: 0.7 * 100 - 0.3 * 80 = 70 - 24 = 46 > 0
        assert result.haircut_passes

    def test_haircut_can_kill_marginal_trade(self) -> None:
        result = expected_value(
            EVInputs(win_probability=0.55, win_amount=100, loss_amount=100),
            haircut=0.5,
        )
        assert result.expected_value > 0
        assert not result.haircut_passes

    def test_invalid_probability_raises(self) -> None:
        with pytest.raises(ValueError, match="win_probability"):
            expected_value(EVInputs(win_probability=1.5, win_amount=10, loss_amount=10))

    def test_two_sided_self_quote_at_mid(self) -> None:
        assert two_sided_self_quote_ok(bid=1.0, ask=1.20, fill_price=1.10)

    def test_two_sided_self_quote_at_ask_fails(self) -> None:
        assert not two_sided_self_quote_ok(bid=1.0, ask=1.20, fill_price=1.20)

    def test_inverted_quote_raises(self) -> None:
        with pytest.raises(ValueError):
            two_sided_self_quote_ok(bid=1.20, ask=1.00, fill_price=1.10)


class TestKellyTiers:
    def test_eighth_for_new_account(self) -> None:
        assert (
            select_kelly_tier(TierStats(trades=10, sharpe=2.5, max_drawdown=0.1))
            == KellyTier.EIGHTH
        )

    def test_quarter_after_100_trades(self) -> None:
        assert (
            select_kelly_tier(TierStats(trades=120, sharpe=1.0, max_drawdown=0.2))
            == KellyTier.QUARTER
        )

    def test_half_requires_sharpe_threshold(self) -> None:
        assert (
            select_kelly_tier(TierStats(trades=300, sharpe=1.4, max_drawdown=0.1))
            == KellyTier.QUARTER
        )
        assert (
            select_kelly_tier(TierStats(trades=300, sharpe=1.6, max_drawdown=0.1)) == KellyTier.HALF
        )

    def test_three_quarter_requires_full_track_record(self) -> None:
        assert (
            select_kelly_tier(TierStats(trades=600, sharpe=2.5, max_drawdown=0.10))
            == KellyTier.THREE_QUARTER
        )
        # Drawdown breach drops it to HALF
        assert (
            select_kelly_tier(TierStats(trades=600, sharpe=2.5, max_drawdown=0.20))
            == KellyTier.HALF
        )

    def test_kelly_fraction_clamps_negative(self) -> None:
        # Losing edge: 40% win, 1:1 payoff
        f = kelly_fraction(0.4, 1.0, KellyTier.EIGHTH)
        assert f == 0.0

    def test_kelly_fraction_eighth_scaling(self) -> None:
        f_full_raw = (1.0 * 0.6 - 0.4) / 1.0  # 0.2
        f_eighth = kelly_fraction(0.6, 1.0, KellyTier.EIGHTH)
        assert f_eighth == pytest.approx(f_full_raw / 8.0)

    def test_kelly_fraction_invalid_inputs(self) -> None:
        with pytest.raises(ValueError):
            kelly_fraction(1.1, 1.0, KellyTier.EIGHTH)
        with pytest.raises(ValueError):
            kelly_fraction(0.5, 0.0, KellyTier.EIGHTH)
