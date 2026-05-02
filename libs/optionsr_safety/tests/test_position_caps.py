"""Tests for position caps."""

from __future__ import annotations

import pytest
from optionsr_safety import PositionCaps


def test_per_name_cap_binds() -> None:
    caps = PositionCaps()
    # Use $50K equity so the $300 per-name cap is the binding constraint,
    # not the 2% daily cap ($1000 here) or the 25% sleeve cap ($12.5K).
    result = caps.check(
        proposed_size_usd=500.0,
        equity_usd=50_000.0,
        sleeve_exposure_usd=0.0,
        day_exposure_usd=0.0,
        position_iv_vega=0.0,
    )
    assert result.allowed is True
    assert result.capped_size_usd == 300.0
    assert any("per_name" in r for r in result.reasons)


def test_per_sleeve_cap_binds() -> None:
    caps = PositionCaps()
    # 25% of 6000 = 1500. Already 1400 in sleeve. Headroom = 100.
    result = caps.check(
        proposed_size_usd=300.0,
        equity_usd=6000.0,
        sleeve_exposure_usd=1400.0,
        day_exposure_usd=0.0,
        position_iv_vega=0.0,
    )
    assert result.capped_size_usd == 100.0
    assert any("per_sleeve" in r for r in result.reasons)


def test_per_day_cap_binds() -> None:
    caps = PositionCaps()
    # 2% of 6000 = 120. Already 100 today. Headroom = 20.
    result = caps.check(
        proposed_size_usd=300.0,
        equity_usd=6000.0,
        sleeve_exposure_usd=0.0,
        day_exposure_usd=100.0,
        position_iv_vega=0.0,
    )
    assert result.capped_size_usd == 20.0
    assert any("per_day" in r for r in result.reasons)


def test_per_iv_vega_cap_binds() -> None:
    caps = PositionCaps()
    # 1% of 6000 = 60 per IV-vega point. vega = 2 -> max 30.
    result = caps.check(
        proposed_size_usd=300.0,
        equity_usd=6000.0,
        sleeve_exposure_usd=0.0,
        day_exposure_usd=0.0,
        position_iv_vega=2.0,
    )
    assert result.capped_size_usd == 30.0
    assert any("per_iv_vega" in r for r in result.reasons)


def test_zero_vega_does_not_cap() -> None:
    caps = PositionCaps()
    # $50K equity: per_day cap is $1000, per_sleeve $12.5K, per_name $300.
    # Proposed $200 fits everywhere — no cap binds.
    result = caps.check(
        proposed_size_usd=200.0,
        equity_usd=50_000.0,
        sleeve_exposure_usd=0.0,
        day_exposure_usd=0.0,
        position_iv_vega=0.0,
    )
    assert result.capped_size_usd == 200.0
    assert result.reasons == ()


def test_no_caps_bind_returns_proposed() -> None:
    caps = PositionCaps()
    result = caps.check(
        proposed_size_usd=200.0,
        equity_usd=10_000.0,
        sleeve_exposure_usd=0.0,
        day_exposure_usd=0.0,
        position_iv_vega=0.0,
    )
    assert result.capped_size_usd == 200.0
    assert result.reasons == ()


def test_constructor_validation() -> None:
    with pytest.raises(ValueError):
        PositionCaps(per_name_usd=0)
    with pytest.raises(ValueError):
        PositionCaps(per_sleeve_pct=0)
    with pytest.raises(ValueError):
        PositionCaps(per_day_pct=1.5)
    with pytest.raises(ValueError):
        PositionCaps(per_iv_vega_pct=-0.01)


def test_check_input_validation() -> None:
    caps = PositionCaps()
    with pytest.raises(ValueError):
        caps.check(
            proposed_size_usd=-1.0,
            equity_usd=6000.0,
            sleeve_exposure_usd=0.0,
            day_exposure_usd=0.0,
            position_iv_vega=0.0,
        )
    with pytest.raises(ValueError):
        caps.check(
            proposed_size_usd=100.0,
            equity_usd=0.0,
            sleeve_exposure_usd=0.0,
            day_exposure_usd=0.0,
            position_iv_vega=0.0,
        )


def test_zero_sleeve_headroom_disallows() -> None:
    caps = PositionCaps()
    result = caps.check(
        proposed_size_usd=300.0,
        equity_usd=6000.0,
        sleeve_exposure_usd=2000.0,  # already over 25% — headroom is negative, capped to 0
        day_exposure_usd=0.0,
        position_iv_vega=0.0,
    )
    assert result.allowed is False
    assert result.capped_size_usd == 0.0


def test_negative_vega_handled() -> None:
    caps = PositionCaps()
    result = caps.check(
        proposed_size_usd=300.0,
        equity_usd=6000.0,
        sleeve_exposure_usd=0.0,
        day_exposure_usd=0.0,
        position_iv_vega=-2.0,  # short vega — abs val applied
    )
    assert result.capped_size_usd == 30.0
