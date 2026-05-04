"""Hand-rolled M01-M13 panel envelopes used by the cockpit tests.

Every envelope is a *minimal but valid* response body; tests should
import these dicts and tweak the bits they care about.
"""

from __future__ import annotations

from typing import Any

NOW = "2025-01-15T15:30:00+00:00"


def m01(ticker: str = "SPY") -> dict[str, Any]:
    return {
        "panel": "M01",
        "generated_at": NOW,
        "meta": {},
        "ticker": ticker,
        "spot": 478.12,
        "zero_gamma": 475.0,
        "call_wall": 485.0,
        "put_wall": 470.0,
        "rows": [
            {"strike": 470.0, "call_gex": 1000.0, "put_gex": -800.0, "net_gex": 200.0},
            {"strike": 475.0, "call_gex": 1500.0, "put_gex": -1100.0, "net_gex": 400.0},
            {"strike": 480.0, "call_gex": 1700.0, "put_gex": -900.0, "net_gex": 800.0},
        ],
    }


def m02(ticker: str = "SPY") -> dict[str, Any]:
    return {
        "panel": "M02",
        "generated_at": NOW,
        "meta": {},
        "ticker": ticker,
        "current_spot": 478.12,
        "net_gamma_at_spot": 1234.0,
        "points": [
            {"spot": 470.0, "net_gamma": -500.0},
            {"spot": 478.0, "net_gamma": 1234.0},
            {"spot": 486.0, "net_gamma": 2100.0},
        ],
    }


def m03(ticker: str = "SPY", regime: str = "positive") -> dict[str, Any]:
    return {
        "panel": "M03",
        "generated_at": NOW,
        "meta": {},
        "ticker": ticker,
        "regime": regime,
        "net_gamma": 4321.0,
        "distance_to_flip": 3.4,
    }


def m04(ticker: str = "SPY") -> dict[str, Any]:
    return {
        "panel": "M04",
        "generated_at": NOW,
        "meta": {},
        "ticker": ticker,
        "cumulative_net_call_premium": 12_500_000.0,
        "cumulative_net_put_premium": 7_400_000.0,
        "ticks": [
            {
                "timestamp": NOW,
                "net_call_premium": 100_000.0,
                "net_put_premium": 50_000.0,
                "net_premium": 50_000.0,
            }
        ],
    }


def m05(ticker: str | None = "SPY") -> dict[str, Any]:
    return {
        "panel": "M05",
        "generated_at": NOW,
        "meta": {},
        "ticker": ticker,
        "prints": [
            {
                "ticker": ticker or "SPY",
                "price": 478.10,
                "size": 50_000,
                "notional": 23_905_000.0,
                "executed_at": NOW,
            }
        ],
    }


def m06(ticker: str | None = None) -> dict[str, Any]:
    return {
        "panel": "M06",
        "generated_at": NOW,
        "meta": {},
        "ticker": ticker,
        "alerts": [
            {
                "ticker": "NVDA",
                "option_symbol": "NVDA250117C00500000",
                "side": "call",
                "aggressor": "buy",
                "sweep": True,
                "multi_leg": False,
                "total_premium": 250_000.0,
                "total_size": 500,
                "executed_at": NOW,
            },
            {
                "ticker": "TSLA",
                "side": "put",
                "sweep": False,
                "multi_leg": True,
                "total_premium": 90_000.0,
                "total_size": 120,
                "executed_at": NOW,
            },
        ],
    }


def m07(ticker: str = "SPY") -> dict[str, Any]:
    return {
        "panel": "M07",
        "generated_at": NOW,
        "meta": {},
        "ticker": ticker,
        "call_walls": [{"strike": 485.0, "open_interest": 50000, "notional": 1.0e9}],
        "put_walls": [{"strike": 470.0, "open_interest": 42000, "notional": 8.0e8}],
    }


def m08(ticker: str = "SPY") -> dict[str, Any]:
    return {
        "panel": "M08",
        "generated_at": NOW,
        "meta": {},
        "ticker": ticker,
        "tenor": "30D",
        "smiles": [
            {"expiry": "2025-02-21", "points": [{"strike": 475.0, "iv": 0.18}]},
        ],
    }


def m09(ticker: str = "SPY") -> dict[str, Any]:
    return {
        "panel": "M09",
        "generated_at": NOW,
        "meta": {},
        "ticker": ticker,
        "aggregate": {
            "delta": 0.42,
            "gamma": 0.0123,
            "vega": 1.234,
            "theta": -0.567,
        },
        "rows": [
            {
                "expiry": "2025-02-21",
                "strike": 475.0,
                "delta": 0.55,
                "gamma": 0.012,
                "vega": 0.8,
                "theta": -0.4,
            }
        ],
    }


def m10(ticker: str = "SPY") -> dict[str, Any]:
    return {
        "panel": "M10",
        "generated_at": NOW,
        "meta": {},
        "ticker": ticker,
        "points": [
            {"expiry": "2025-02-21", "dte": 37, "atm_iv": 0.182},
            {"expiry": "2025-03-21", "dte": 65, "atm_iv": 0.171},
        ],
        "backwardation": False,
    }


def m11() -> dict[str, Any]:
    return {
        "panel": "M11",
        "generated_at": NOW,
        "meta": {},
        "points": [
            {
                "timestamp": NOW,
                "net_call_premium": 1_500_000.0,
                "net_put_premium": -800_000.0,
                "net_volume": 2_300_000.0,
            }
        ],
    }


def m12(ticker: str | None = None) -> dict[str, Any]:
    return {
        "panel": "M12",
        "generated_at": NOW,
        "meta": {},
        "ticker": ticker,
        "politicians": [],
        "insiders": [],
    }


def m13() -> dict[str, Any]:
    return {
        "panel": "M13",
        "generated_at": NOW,
        "meta": {},
        "chains": [
            {
                "ticker": "NVDA",
                "option_symbol": "NVDA250117C00500000",
                "total_premium": 12_345_678.0,
                "total_volume": 45000,
                "volume_oi_ratio": 1.42,
                "side": "call",
            },
            {
                "ticker": "AAPL",
                "total_premium": 8_900_000.0,
                "total_volume": 30000,
                "volume_oi_ratio": None,
                "side": "put",
            },
        ],
    }
