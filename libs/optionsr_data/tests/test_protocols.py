"""Smoke tests for adapter protocols."""

from __future__ import annotations

from optionsr_data import (
    BarsSource,
    OptionsChainSource,
    OrderRouter,
    TradeFilterSource,
)
from optionsr_data.adapters import IBKRAdapter, MassiveAdapter, UnusualWhalesAdapter


def test_uw_adapter_implements_filter_only() -> None:
    uw = UnusualWhalesAdapter()
    assert isinstance(uw, TradeFilterSource)
    # Critical: UW must NOT implement the bars or chain protocols.
    assert not isinstance(uw, BarsSource)
    assert not isinstance(uw, OptionsChainSource)
    assert not isinstance(uw, OrderRouter)


def test_uw_filter_phase0_permissive() -> None:
    uw = UnusualWhalesAdapter()
    assert uw.passes_filter({"symbol": "SPY", "side": "long"}) is True


def test_massive_adapter_protocol_shape() -> None:
    m = MassiveAdapter(api_key="test-stub")
    assert isinstance(m, BarsSource)
    assert isinstance(m, OptionsChainSource)


def test_ibkr_adapter_protocol_shape() -> None:
    ib = IBKRAdapter()
    assert isinstance(ib, BarsSource)
    assert isinstance(ib, OptionsChainSource)
    assert isinstance(ib, OrderRouter)
