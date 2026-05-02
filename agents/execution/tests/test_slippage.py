"""Unit tests for slippage.py — compute_slippage, SlippageTracker, build_measurement."""

from __future__ import annotations

import datetime

import pytest
from execution.slippage import (
    SlippageTracker,
    build_measurement,
    compute_slippage,
    total_slippage_dollars,
)

UTC = datetime.UTC


class TestComputeSlippage:
    def test_buy_paid_more_is_positive(self) -> None:
        # Bought 1.20 vs mid 1.00 → +0.20 (worse for trader)
        sl, pct = compute_slippage(fill_price="1.20", expected_mid="1.00", side="buy")
        assert sl == "0.2000"
        assert pct == "0.2000"

    def test_buy_paid_less_is_negative(self) -> None:
        sl, _ = compute_slippage(fill_price="0.95", expected_mid="1.00", side="buy")
        assert sl == "-0.0500"

    def test_sell_received_less_is_positive(self) -> None:
        # Sold 0.80 vs mid 1.00 → received less → +0.20 worse for trader
        sl, _ = compute_slippage(fill_price="0.80", expected_mid="1.00", side="sell")
        assert sl == "0.2000"

    def test_sell_received_more_is_negative(self) -> None:
        # Sold 1.10 vs mid 1.00 → received more → -0.10 (better)
        sl, _ = compute_slippage(fill_price="1.10", expected_mid="1.00", side="sell")
        assert sl == "-0.1000"

    def test_zero_mid_rejected(self) -> None:
        with pytest.raises(ValueError):
            compute_slippage(fill_price="1.0", expected_mid="0.00", side="buy")

    def test_negative_mid_rejected(self) -> None:
        with pytest.raises(ValueError):
            compute_slippage(fill_price="1.0", expected_mid="-1.00", side="buy")

    def test_4dp_precision(self) -> None:
        # 1.00005 - 1.00000 = 0.00005 → rounds to 0.0000 (banker's: half-even, but
        # banker's rounding of 0.5 with even prior digit goes to 0)
        sl, _ = compute_slippage(fill_price="1.00005", expected_mid="1.00000", side="buy")
        # Decimal banker's rounding: 0.00005 with last kept digit 0 (even) → 0.0000
        assert sl in {"0.0000", "0.0001"}

    def test_decimal_string_format_buy(self) -> None:
        # All decimal-string fields must match ^-?\d+\.\d{2,4}$
        import re

        sl, pct = compute_slippage(fill_price="1.50", expected_mid="1.20", side="buy")
        pat = r"^-?[0-9]+\.[0-9]{2,4}$"
        assert re.match(pat, sl)
        assert re.match(pat, pct)


class TestTotalSlippageDollars:
    def test_basic(self) -> None:
        assert total_slippage_dollars("0.25", 4) == "1.0000"

    def test_negative(self) -> None:
        assert total_slippage_dollars("-0.10", 3) == "-0.3000"


class TestSlippageTracker:
    def test_empty_stats(self) -> None:
        t = SlippageTracker()
        s = t.stats("sleeve-A")
        assert s == {"count": 0}

    def test_record_and_stats(self) -> None:
        t = SlippageTracker(window_size=10)
        for fill in ("1.00", "1.10", "1.20"):
            m = build_measurement(
                trade_id=f"t-{fill}",
                sleeve_id="sleeve-A",
                underlying="SPY",
                fill_price=fill,
                expected_mid="1.00",
                side="buy",
                quantity=1,
                fill_exchange_ts=datetime.datetime.now(tz=UTC),
            )
            t.record(m)
        s = t.stats("sleeve-A")
        assert s["count"] == 3
        # mean = (0.0 + 0.10 + 0.20) / 3 = 0.10
        assert s["mean"] == "0.1000"
        # median = 0.10
        assert s["median"] == "0.1000"

    def test_window_size_truncates(self) -> None:
        t = SlippageTracker(window_size=3)
        for fill in ("1.00", "1.10", "1.20", "1.30", "1.40"):
            m = build_measurement(
                trade_id=f"t-{fill}",
                sleeve_id="sleeve-A",
                underlying="SPY",
                fill_price=fill,
                expected_mid="1.00",
                side="buy",
                quantity=1,
                fill_exchange_ts=datetime.datetime.now(tz=UTC),
            )
            t.record(m)
        s = t.stats("sleeve-A")
        # Only last 3 retained: 0.20, 0.30, 0.40 → mean 0.30
        assert s["count"] == 3
        assert s["mean"] == "0.3000"

    def test_p95_only_when_enough_samples(self) -> None:
        t = SlippageTracker()
        for i in range(25):
            m = build_measurement(
                trade_id=f"t-{i}",
                sleeve_id="sleeve-A",
                underlying="SPY",
                fill_price=f"{1.00 + i * 0.01:.4f}",
                expected_mid="1.00",
                side="buy",
                quantity=1,
                fill_exchange_ts=datetime.datetime.now(tz=UTC),
            )
            t.record(m)
        s = t.stats("sleeve-A")
        assert "p95" in s

    def test_no_p95_when_few_samples(self) -> None:
        t = SlippageTracker()
        m = build_measurement(
            trade_id="t-1",
            sleeve_id="sleeve-A",
            underlying="SPY",
            fill_price="1.05",
            expected_mid="1.00",
            side="buy",
            quantity=1,
            fill_exchange_ts=datetime.datetime.now(tz=UTC),
        )
        t.record(m)
        s = t.stats("sleeve-A")
        assert "p95" not in s

    def test_invalid_window_size_rejected(self) -> None:
        with pytest.raises(ValueError):
            SlippageTracker(window_size=0)

    def test_per_sleeve_isolation(self) -> None:
        t = SlippageTracker()
        for sleeve, fill in [("A", "1.10"), ("B", "1.50")]:
            m = build_measurement(
                trade_id=f"t-{sleeve}",
                sleeve_id=sleeve,
                underlying="SPY",
                fill_price=fill,
                expected_mid="1.00",
                side="buy",
                quantity=1,
                fill_exchange_ts=datetime.datetime.now(tz=UTC),
            )
            t.record(m)
        a = t.stats("A")
        b = t.stats("B")
        assert a["count"] == 1
        assert b["count"] == 1
        assert a["mean"] != b["mean"]
        assert set(t.sleeve_ids()) == {"A", "B"}

    def test_all_measurements_returns_history(self) -> None:
        t = SlippageTracker()
        for i in range(3):
            m = build_measurement(
                trade_id=f"t-{i}",
                sleeve_id="A",
                underlying="SPY",
                fill_price=f"{1.0 + i * 0.05:.4f}",
                expected_mid="1.0000",
                side="buy",
                quantity=1,
                fill_exchange_ts=datetime.datetime.now(tz=UTC),
            )
            t.record(m)
        history = t.all_measurements()
        assert len(history) == 3


class TestBuildMeasurement:
    def test_populates_all_fields(self) -> None:
        ts = datetime.datetime.now(tz=UTC)
        m = build_measurement(
            trade_id="t-1",
            sleeve_id="A",
            underlying="SPY",
            fill_price="1.20",
            expected_mid="1.00",
            side="buy",
            quantity=2,
            fill_exchange_ts=ts,
            bid_ask_spread_at_fill="0.05",
        )
        assert m.trade_id == "t-1"
        assert m.slippage_per_combo == "0.2000"
        assert m.bid_ask_spread_at_fill == "0.05"
        assert m.fill_exchange_ts == ts
