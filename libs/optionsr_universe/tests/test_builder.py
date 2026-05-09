"""Tests for UniverseBuilder — verifies Lock 5 inclusion/exclusion logic."""

from __future__ import annotations

from pathlib import Path

import pandas as pd
import pytest
from optionsr_universe import (
    UniverseBuilder,
    UniverseCandidate,
    UniverseConfig,
    UniverseSnapshot,
    load_config,
)

REPO_ROOT = Path(__file__).resolve().parents[3]
SPEC_TARGET_YAML = REPO_ROOT / "configs" / "universe" / "spec_target.yaml"


@pytest.fixture
def config() -> UniverseConfig:
    return load_config(SPEC_TARGET_YAML)


@pytest.fixture
def builder(config: UniverseConfig) -> UniverseBuilder:
    return UniverseBuilder(config)


def _make_candidate(
    ticker: str,
    market_cap_usd: float = 50_000_000_000,
    last_price_usd: float = 100.0,
    avg_daily_share_volume_20d: int = 5_000_000,
    avg_daily_options_volume_20d: int = 20_000,
    has_weekly_options: bool = True,
    bid_ask_spread_atm_monthly_pct: float = 1.0,
    earnings_within_trading_days: int = 30,
    pending_ma_announcement: bool = False,
    trading_halted: bool = False,
    sec_reporting_delinquent: bool = False,
    options_adv_60d: int = 20_000,
) -> UniverseCandidate:
    return UniverseCandidate(
        ticker=ticker,
        market_cap_usd=market_cap_usd,
        last_price_usd=last_price_usd,
        avg_daily_share_volume_20d=avg_daily_share_volume_20d,
        avg_daily_options_volume_20d=avg_daily_options_volume_20d,
        has_weekly_options=has_weekly_options,
        bid_ask_spread_atm_monthly_pct=bid_ask_spread_atm_monthly_pct,
        earnings_within_trading_days=earnings_within_trading_days,
        pending_ma_announcement=pending_ma_announcement,
        trading_halted=trading_halted,
        sec_reporting_delinquent=sec_reporting_delinquent,
        options_adv_60d=options_adv_60d,
    )


def test_load_config_succeeds() -> None:
    """spec_target.yaml loads cleanly."""
    cfg = load_config(SPEC_TARGET_YAML)
    assert cfg.universe_id == "spec_target"
    assert cfg.cap.max_members == 200
    assert cfg.cap.min_members == 100


def test_locked_inclusion_thresholds_are_correct(config: UniverseConfig) -> None:
    """Lock 5 — verify exact threshold values from the decision file."""
    inc = config.inclusion
    assert inc.market_cap_min_usd == 5_000_000_000
    assert inc.price_min_usd == 20.0
    assert inc.avg_daily_share_volume_20d_min == 2_000_000
    assert inc.avg_daily_options_volume_20d_min == 5_000
    assert inc.has_weekly_options is True
    assert inc.bid_ask_spread_atm_monthly_pct_max == 5.0


def test_passing_candidate_included(builder: UniverseBuilder) -> None:
    """A candidate that passes every gate should land in the universe."""
    cands = [_make_candidate("AAPL")]
    snap = builder.build(cands, as_of=pd.Timestamp("2026-05-01"))
    # With only 1 candidate, fallback floor activates and 1 < min (100).
    # Either way, AAPL itself should not be in the rejected list with an inclusion reason.
    if "AAPL" in snap.rejected:
        # If fallback was triggered, the rejection is fine — but AAPL itself
        # passed all gates so it should be in members not rejected.
        assert False, f"AAPL incorrectly rejected: {snap.rejected['AAPL']}"
    assert "AAPL" in snap.members


def test_low_mcap_rejected(builder: UniverseBuilder) -> None:
    """Candidate below $5B mcap should be rejected at primary floor."""
    cands = [_make_candidate("SMALL", market_cap_usd=2_000_000_000)]
    snap = builder.build(cands, as_of=pd.Timestamp("2026-05-01"))
    # With 1 candidate, fallback ($3B) also activates and SMALL is < $3B.
    assert "SMALL" in snap.rejected


def test_low_price_rejected(builder: UniverseBuilder) -> None:
    """Candidate under $20 price should be rejected."""
    cands = [_make_candidate("CHEAP", last_price_usd=15.0)]
    snap = builder.build(cands, as_of=pd.Timestamp("2026-05-01"))
    assert "CHEAP" in snap.rejected
    assert "price" in snap.rejected["CHEAP"]


def test_no_weekly_options_rejected(builder: UniverseBuilder) -> None:
    """Candidate without weekly options should be rejected."""
    cands = [_make_candidate("MONTHLY", has_weekly_options=False)]
    snap = builder.build(cands, as_of=pd.Timestamp("2026-05-01"))
    assert "MONTHLY" in snap.rejected
    assert "weekly options" in snap.rejected["MONTHLY"]


def test_pending_ma_excluded(builder: UniverseBuilder) -> None:
    """Pending M&A target should be excluded."""
    cands = [_make_candidate("MERGER", pending_ma_announcement=True)]
    snap = builder.build(cands, as_of=pd.Timestamp("2026-05-01"))
    assert "MERGER" in snap.rejected
    assert "M&A" in snap.rejected["MERGER"]


def test_earnings_blackout_excluded(builder: UniverseBuilder) -> None:
    """Candidate with earnings inside the 7-day blackout is excluded."""
    cands = [_make_candidate("EARNS", earnings_within_trading_days=3)]
    snap = builder.build(cands, as_of=pd.Timestamp("2026-05-01"))
    assert "EARNS" in snap.rejected
    assert "earnings" in snap.rejected["EARNS"]


def test_cap_at_max_members(builder: UniverseBuilder) -> None:
    """If 250 candidates qualify, only top-200 by options_adv_60d are kept."""
    cands = [_make_candidate(f"T{i:03d}", options_adv_60d=10_000 + i) for i in range(250)]
    snap = builder.build(cands, as_of=pd.Timestamp("2026-05-01"))
    assert len(snap.members) == 200
    # Top 200 by options_adv_60d should be T050..T249 (highest ADV).
    expected_top = sorted(f"T{i:03d}" for i in range(50, 250))
    assert snap.members == expected_top


def test_diff_computes_add_remove() -> None:
    """Snapshot.diff produces correct add/remove sets."""
    s1 = _make_snapshot(["AAPL", "MSFT", "NVDA"])
    s2 = _make_snapshot(["MSFT", "NVDA", "GOOGL"])
    diff = s2.diff(s1)
    assert diff["added"] == ["GOOGL"]
    assert diff["removed"] == ["AAPL"]


def _make_snapshot(members: list[str]) -> UniverseSnapshot:
    return UniverseSnapshot(
        as_of=pd.Timestamp("2026-05-01"),
        members=members,
        rejected={},
        applied_market_cap_floor=5_000_000_000,
        config_id="spec_target",
    )


def test_sndk_lite_inclusion_simulation(builder: UniverseBuilder) -> None:
    """Lock 5 driving question: would SNDK and LITE qualify?"""
    cands = [
        # SNDK at peak: $1,111.34 close, $135.9B mcap, 17M ADV, 248K options/day
        _make_candidate(
            "SNDK",
            market_cap_usd=135_900_000_000,
            last_price_usd=1_111.34,
            avg_daily_share_volume_20d=17_000_000,
            avg_daily_options_volume_20d=248_000,
            options_adv_60d=200_000,
        ),
        # LITE at peak: $897 close, ~$60B mcap, ~3M ADV, ~30K options/day
        _make_candidate(
            "LITE",
            market_cap_usd=60_000_000_000,
            last_price_usd=897.0,
            avg_daily_share_volume_20d=3_000_000,
            avg_daily_options_volume_20d=30_000,
            options_adv_60d=50_000,
        ),
        # Filler to satisfy min_members.
        *[_make_candidate(f"FILL{i:03d}") for i in range(150)],
    ]
    snap = builder.build(cands, as_of=pd.Timestamp("2026-05-01"))
    assert "SNDK" in snap.members, (
        f"SNDK should qualify; rejected: {snap.rejected.get('SNDK', 'no')}"
    )
    assert "LITE" in snap.members, (
        f"LITE should qualify; rejected: {snap.rejected.get('LITE', 'no')}"
    )
