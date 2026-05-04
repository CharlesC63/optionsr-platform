"""Static checks on the universe constant."""

from __future__ import annotations

from scripts.m10_bulk_pull.universe import (
    FULL_UNIVERSE,
    SLEEVE_RESEARCH,
    TOP_5_INTRADAY,
    TOP_30_LIQUID,
)


def test_full_universe_count() -> None:
    assert len(FULL_UNIVERSE) == 41


def test_full_universe_unique() -> None:
    assert len(set(FULL_UNIVERSE)) == 41


def test_full_universe_partition() -> None:
    # FULL = SLEEVE ∪ TOP_30, no overlap.
    assert set(FULL_UNIVERSE) == set(SLEEVE_RESEARCH) | set(TOP_30_LIQUID)
    assert not (set(SLEEVE_RESEARCH) & set(TOP_30_LIQUID))


def test_top_5_subset() -> None:
    assert len(TOP_5_INTRADAY) == 5
    assert set(TOP_5_INTRADAY).issubset(set(FULL_UNIVERSE))


def test_top_5_expected_members() -> None:
    assert set(TOP_5_INTRADAY) == {"SPY", "QQQ", "NVDA", "TSLA", "AAPL"}


def test_universe_uppercase_only() -> None:
    for t in FULL_UNIVERSE:
        assert t == t.upper()
        assert t.isalpha() or t in {"VIX"}
