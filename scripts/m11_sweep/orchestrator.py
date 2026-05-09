"""End-to-end driver for M11.4 Sleeve A trigger-only canary.

- bars source: ~/optionsr-data/massive/stocks_eod/{SYM}.parquet (real daily OHLCV)
- chains source kept for fingerprint + future M11.5 option fills.
"""
from __future__ import annotations
import json
import logging
import os
from dataclasses import asdict
from pathlib import Path
from typing import Any, Dict, List, Optional

import pandas as pd

from .config import CanaryConfig, REPLAY_ROOT, CHAINS_ROOT
from .loader import load_symbol, discover_parquets, hash_parquets

log = logging.getLogger("m11_sweep.orchestrator")

MASSIVE_STOCKS_EOD = Path.home() / "optionsr-data" / "massive" / "stocks_eod"
INTRADAY_5M = Path.home() / "optionsr-data" / "massive" / "stocks_intraday_5min"


def _import_bt():
    from optionsr_backtest import Backtest, BacktestConfig  # type: ignore
    from optionsr_backtest.data_loader import LoadRequest  # type: ignore
    try:
        from optionsr_backtest import TradeRecord  # type: ignore
    except ImportError:
        try:
            from optionsr_backtest.backtest import TradeRecord  # type: ignore
        except Exception:
            TradeRecord = None
    try:
        from optionsr_backtest import BacktestResult  # type: ignore
    except ImportError:
        try:
            from optionsr_backtest.backtest import BacktestResult  # type: ignore
        except Exception:
            BacktestResult = None
    return Backtest, BacktestConfig, LoadRequest, TradeRecord, BacktestResult


def _load_real_bars(symbol: str, start: str, end: str) -> pd.DataFrame:
    """Load real daily OHLCV bars from massive/stocks_eod, sliced to [start,end]."""
    p = MASSIVE_STOCKS_EOD / f"{symbol}.parquet"
    if not p.exists():
        raise FileNotFoundError(f"no real bars for {symbol}: {p}")
    df = pd.read_parquet(p)
    needed = {"timestamp", "open", "high", "low", "close", "volume"}
    missing = needed - set(df.columns)
    if missing:
        raise ValueError(f"{symbol} stocks_eod missing cols: {missing}")
    df = df[["timestamp", "open", "high", "low", "close", "volume"]].copy()
    df["timestamp"] = pd.to_datetime(df["timestamp"], utc=True)
    df = df.set_index("timestamp").sort_index()
    df.index.name = "ts"
    df["volume"] = df["volume"].fillna(0).astype("int64")

    start_ts = pd.Timestamp(start, tz="UTC")
    end_ts = pd.Timestamp(end, tz="UTC") + pd.Timedelta(days=1)
    df = df[(df.index >= start_ts) & (df.index < end_ts)]

    log.info("real bars %s: n_dates=%d first=%s last=%s",
             symbol, len(df), df.index.min(), df.index.max())
    return df


def _load_intraday_bars(symbol: str, start: str, end: str) -> pd.DataFrame:
    """M11.4-intraday: 5-min bars from massive/stocks_intraday_5min/{SYM}/{YYYY}.parquet."""
    syms_dir = INTRADAY_5M / symbol
    if not syms_dir.exists():
        raise FileNotFoundError(f"no intraday dir for {symbol}: {syms_dir}")
    parts = []
    sy, ey = int(start[:4]), int(end[:4])
    for y in range(sy, ey + 1):
        p = syms_dir / f"{y}.parquet"
        if p.exists():
            parts.append(pd.read_parquet(p))
    if not parts:
        raise FileNotFoundError(f"no yearly parquets in {syms_dir} for {sy}..{ey}")
    df = pd.concat(parts, ignore_index=True)
    needed = {"timestamp", "open", "high", "low", "close", "volume"}
    missing = needed - set(df.columns)
    if missing:
        raise ValueError(f"{symbol} intraday missing cols: {missing}")
    df = df[["timestamp", "open", "high", "low", "close", "volume"]].copy()
    df["timestamp"] = pd.to_datetime(df["timestamp"], utc=True)
    df = df.set_index("timestamp").sort_index()
    df.index.name = "ts"
    df["volume"] = df["volume"].fillna(0).astype("int64")
    start_ts = pd.Timestamp(start, tz="UTC")
    end_ts = pd.Timestamp(end, tz="UTC") + pd.Timedelta(days=1)
    df = df[(df.index >= start_ts) & (df.index < end_ts)]
    log.info("intraday 5m bars %s: n=%d first=%s last=%s",
             symbol, len(df), df.index.min(), df.index.max())
    return df


def _build_bt_config(cfg: CanaryConfig, symbol: str):
    _, BacktestConfig, _, _, _ = _import_bt()
    sleeve = cfg.sleeve
    fields = set(BacktestConfig.__dataclass_fields__.keys())

    candidate = {
        "symbol": symbol,
        "starting_capital_usd": getattr(sleeve, "starting_capital_usd", 6000.0),
        "p_win_prior": getattr(sleeve, "p_win_prior", 0.55),
        "debit_per_contract_usd": getattr(sleeve, "debit_per_contract_usd", 250.0),
        "iv_vega_per_contract": getattr(sleeve, "iv_vega_per_contract", 0.20),
        "long_leg_spread_pct": getattr(sleeve, "long_leg_spread_pct", 0.03),
        "market_mid_for_self_quote": getattr(sleeve, "market_mid_for_self_quote", None),
    }
    kept = {k: v for k, v in candidate.items() if k in fields}

    rich_unused = {
        "ema_periods": list(sleeve.emas),
        "min_indicator_confluence": sleeve.min_indicator_confluence,
        "lookbacks": list(sleeve.lookbacks),
        "dte_min": sleeve.dte_min,
        "dte_max": sleeve.dte_max,
        "long_call_delta_min": sleeve.long_call_delta_min,
        "long_call_delta_max": sleeve.long_call_delta_max,
        "iv_pctile_threshold": sleeve.iv_pctile_threshold,
        "ev_haircut": sleeve.ev_haircut,
        "kelly_fraction": sleeve.kelly_fraction,
        "per_name_cap_usd": sleeve.per_name_cap_usd,
        "daily_risk_cap_usd": sleeve.daily_risk_cap_usd,
        "scale_in": sleeve.scale_in,
    }
    log.info("BacktestConfig accepted=%s", sorted(kept))
    return BacktestConfig(**kept), rich_unused


def _run_backtest(bt_cfg, bars_df, symbol, replay_dir, timeframe: str = "1d"):
    Backtest, _, LoadRequest, _, _ = _import_bt()
    replay_dir.mkdir(parents=True, exist_ok=True)
    bars_path = replay_dir / f"{symbol}_bars_input.parquet"
    bars_df.to_parquet(bars_path)
    log.info("wrote bars parquet: %s (%d rows, timeframe=%s)",
             bars_path, len(bars_df), timeframe)
    if timeframe != "1d":
        from optionsr_backtest.signal_engine import SignalEngine  # type: ignore
        signal_engine = SignalEngine(stack_timeframe=timeframe)
        bt = Backtest(bt_cfg, signal_engine=signal_engine)
        log.info("injected SignalEngine(stack_timeframe=%s)", timeframe)
    else:
        bt = Backtest(bt_cfg)
    req = LoadRequest(symbol=symbol, source="parquet", path=bars_path)
    return bt.run(req)


def _trades_from_result(result):
    for attr in ("trades", "trade_records", "records"):
        v = getattr(result, attr, None)
        if v is not None:
            return list(v)
    return []


def _equity_curve(result):
    bars = getattr(result, "bars", None)
    if bars:
        eq = []
        for b in bars:
            if isinstance(b, dict):
                v = b.get("equity_usd") or b.get("equity") or b.get("portfolio_value")
                if v is not None:
                    eq.append(float(v))
        if eq:
            return eq
    for attr in ("equity_curve", "equity", "pnl_curve", "cumulative_pnl"):
        v = getattr(result, attr, None)
        if v is not None:
            try:
                return list(v)
            except Exception:
                pass
    return []


def run_canary_backtest(cfg: CanaryConfig, replay_root: Optional[Path] = None, timeframe: str = "1d") -> Dict[str, Any]:
    """Run Sleeve A trigger-only sweep on cfg.sleeve.universe symbols using real bars.

    timeframe: "1d" -> daily bars from massive/stocks_eod (default).
               "5m" -> 5-min bars from massive/stocks_intraday_5min (M11.4-intraday).
    """
    replay_root = replay_root or REPLAY_ROOT
    sleeve = cfg.sleeve
    out: Dict[str, Any] = {"per_symbol": {}, "_timeframe": timeframe}

    for symbol in sleeve.universe:
        log.info("=== %s %s..%s timeframe=%s ===", symbol, sleeve.start, sleeve.end, timeframe)

        if timeframe == "5m":
            bars = _load_intraday_bars(symbol, sleeve.start, sleeve.end)
        else:
            bars = _load_real_bars(symbol, sleeve.start, sleeve.end)
        if bars.empty:
            raise RuntimeError(f"no bars for {symbol} in [{sleeve.start},{sleeve.end}]")

        try:
            paths = discover_parquets(symbol, sleeve.start, sleeve.end, CHAINS_ROOT)
            data_sha = hash_parquets(paths) if paths else None
            chains_n = len(paths)
        except Exception as e:
            log.warning("chains fingerprint skipped for %s: %s", symbol, e)
            paths, data_sha, chains_n = [], None, 0

        bt_cfg, rich_unused = _build_bt_config(cfg, symbol)
        replay_dir = replay_root / symbol
        result = _run_backtest(bt_cfg, bars, symbol, replay_dir, timeframe=timeframe)

        trades = _trades_from_result(result)
        equity = _equity_curve(result)

        out["per_symbol"][symbol] = {
            "n_trades": len(trades),
            "n_bars_in": len(bars),
            "n_bars_result": len(getattr(result, "bars", []) or []),
            "final_equity_usd": getattr(result, "final_equity_usd", None),
            "final_pnl_usd": getattr(result, "final_pnl_usd", None),
            "n_winners": getattr(result, "n_winners", None),
            "n_losers": getattr(result, "n_losers", None),
            "data_sha": data_sha,
            "n_chain_parquets": chains_n,
            "first_chain_parquet": paths[0].name if paths else None,
            "last_chain_parquet": paths[-1].name if paths else None,
            "equity_len": len(equity),
            "rich_unused_params": rich_unused,
            "raw_result_type": type(result).__name__,
        }
        out[f"_result_{symbol}"] = result
        out[f"_trades_{symbol}"] = trades
        out[f"_equity_{symbol}"] = equity
        out[f"_bars_{symbol}"] = bars

    return out
