"""ThetaData EOD chains pull (one ticker, one year).

The v3 strategy is to drive every per-day fetch through the bulk
``/v3/option/history/greeks/all`` endpoint instead of per-contract
``option_eod`` + ``option_greeks`` calls. One request returns every strike
in the chain × every intraday bar × the full greeks panel (delta, gamma,
theta, vega, rho, vanna, charm, vomma, speed, zomma, color, ultima,
implied_vol, …) plus bid/ask and the underlying spot at each bar — for one
expiration on one date. Collapsing all the strike-level fan-out into a
single call drives the request budget from O(80M) to O(100K).

Per-day flow:

  1. Fetch underlying EOD bars for the year (one call → ``stock_eod``).
  2. List all expirations (one call → ``list_expirations``).
  3. For each (trading_day, expiration <= EOD_MAX_DTE_DAYS) bucket, call
     ``option_greeks_all(date_=trading_day, interval='1h')`` once. Take the
     last bar of the day per (strike, right) — that is the EOD snapshot.
  4. Filter to strikes within ``EOD_STRIKE_WINDOW_PCT`` of underlying close.

Rows are accumulated in memory and flushed once per calendar month to
``chains_eod/{ticker}/{year}/{MM}.parquet`` with snappy compression. The
flat output schema is preserved so downstream readers do not need a
custom decoder.

Dry-run (``--dry-run``) plans the work without making any HTTP calls and
prints the total request count plus the first 10 planned URLs — used to
sanity-check the v2 → v3 migration delta.
"""

from __future__ import annotations

import argparse
from datetime import date, datetime
from pathlib import Path
from typing import Iterable

import pandas as pd

from ._calendar import trading_days, year_bounds
from ._logging import get_logger
from .config import (
    EOD_MAX_DTE_DAYS,
    EOD_STRIKE_WINDOW_PCT,
    Paths,
)
from .pull_state import PullState, WorkUnit
from .thetadata_client import (
    THETADATA_V3_BASE_URL,
    ThetaDataClient,
    _fmt_right,
    _fmt_strike,
    _ymd,
)
from .universe import FULL_UNIVERSE

log = get_logger(__name__)


_OUTPUT_COLS = [
    "date", "ticker", "expiration", "strike", "right",
    "open", "high", "low", "close", "volume", "oi",
    "bid", "ask",
    "delta", "gamma", "theta", "vega", "rho", "iv",
    "underlying_close",
]

# greeks/all interval used for the EOD pull. 1h gives us 7 bars per RTH
# session — the last bar is our EOD snapshot. Smaller intervals would buy
# nothing here and add payload size.
_EOD_GREEKS_INTERVAL = "1h"


def pull_ticker_year(
    ticker: str,
    year: int,
    *,
    client: ThetaDataClient,
    state: PullState,
    paths: Paths,
) -> int:
    """Pull EOD chains for ``ticker`` in ``year``. Returns row count written."""
    unit = WorkUnit(ticker=ticker, data_type="theta_eod", year=year)
    if state.is_completed(unit):
        log.info("skip completed", extra={"ctx": {"ticker": ticker, "year": year}})
        return 0

    state.mark_started(unit)
    try:
        rows = _pull_year_rows(ticker, year, client)
    except Exception as e:  # noqa: BLE001 — re-raised after marking failed
        state.mark_failed(unit, repr(e))
        raise

    if not rows.empty:
        _write_monthly(rows, ticker, year, paths)
    state.mark_completed(unit, len(rows))
    return len(rows)


def _pull_year_rows(ticker: str, year: int, client: ThetaDataClient) -> pd.DataFrame:
    """Build the flat year-frame for ``ticker``. No file I/O here."""
    y_start, y_end = year_bounds(year)
    days = trading_days(y_start, y_end)
    if not days:
        return pd.DataFrame(columns=_OUTPUT_COLS)

    underlying = client.stock_eod(ticker, y_start, y_end)
    underlying_by_day = _index_underlying_by_day(underlying)

    all_expirations = client.list_expirations(ticker)

    out: list[pd.DataFrame] = []
    for d in days:
        u_close = underlying_by_day.get(d)
        if u_close is None or u_close <= 0:
            continue

        active = [
            e for e in all_expirations
            if e >= d and (e - d).days <= EOD_MAX_DTE_DAYS
        ]
        for exp in active:
            frame = _pull_chain_for_day(
                client, ticker, exp, d, u_close
            )
            if frame is not None and not frame.empty:
                out.append(frame)

    if not out:
        return pd.DataFrame(columns=_OUTPUT_COLS)
    return pd.concat(out, ignore_index=True).reindex(columns=_OUTPUT_COLS)


def _pull_chain_for_day(
    client: ThetaDataClient,
    ticker: str,
    expiration: date,
    d: date,
    u_close: float,
) -> pd.DataFrame | None:
    """Pull one (expiration, day) chain via ``greeks/all`` and shape it.

    Returns a DataFrame with one row per (strike, right) — the last bar of
    the day's greeks/all panel — already filtered to the strike window.
    """
    try:
        panel = client.option_greeks_all(
            symbol=ticker,
            expiration=expiration,
            date_=d,
            interval=_EOD_GREEKS_INTERVAL,
        )
    except Exception as e:  # noqa: BLE001
        log.debug(
            "greeks_all skipped",
            extra={
                "ctx": {
                    "ticker": ticker,
                    "expiration": expiration.isoformat(),
                    "date": d.isoformat(),
                    "err": repr(e),
                }
            },
        )
        return None

    if panel.empty:
        return None

    return _shape_chain_panel(panel, ticker, expiration, d, u_close)


def _shape_chain_panel(
    panel: pd.DataFrame,
    ticker: str,
    expiration: date,
    d: date,
    u_close: float,
) -> pd.DataFrame:
    """Take the last-of-day bar per (strike, right) and project to _OUTPUT_COLS."""
    if "strike" not in panel.columns or "right" not in panel.columns:
        return pd.DataFrame(columns=_OUTPUT_COLS)

    df = panel.copy()
    if "timestamp" in df.columns:
        df["timestamp"] = pd.to_datetime(df["timestamp"], errors="coerce", utc=True)
        df = df.sort_values("timestamp")
    last = df.groupby(["strike", "right"], as_index=False).tail(1)

    lo = u_close * (1 - EOD_STRIKE_WINDOW_PCT)
    hi = u_close * (1 + EOD_STRIKE_WINDOW_PCT)
    last = last[(last["strike"].astype(float) >= lo) & (last["strike"].astype(float) <= hi)]

    if last.empty:
        return pd.DataFrame(columns=_OUTPUT_COLS)

    rows = []
    for _, r in last.iterrows():
        rows.append(
            {
                "date": d,
                "ticker": ticker,
                "expiration": expiration,
                "strike": _f(r.get("strike")),
                "right": str(r.get("right", "")).lower(),
                # greeks/all does not surface OHLC; downstream consumers
                # rely on close/bid/ask. Fill OHLC with NaN.
                "open": None,
                "high": None,
                "low": None,
                "close": _f(r.get("ask"))  # last-bar mid (bid+ask)/2
                         if r.get("bid") is not None and r.get("ask") is not None
                         else None,
                "volume": None,
                "oi": None,
                "bid": _f(r.get("bid")),
                "ask": _f(r.get("ask")),
                "delta": _f(r.get("delta")),
                "gamma": _f(r.get("gamma")),
                "theta": _f(r.get("theta")),
                "vega": _f(r.get("vega")),
                "rho": _f(r.get("rho")),
                "iv": _f(r.get("implied_vol", r.get("iv"))),
                "underlying_close": float(u_close),
            }
        )
    out = pd.DataFrame(rows)
    # Refine close to mid-of-(bid,ask) where both are present.
    mask = out["bid"].notna() & out["ask"].notna()
    out.loc[mask, "close"] = (out.loc[mask, "bid"] + out.loc[mask, "ask"]) / 2.0
    return out.reindex(columns=_OUTPUT_COLS)


def _index_underlying_by_day(df: pd.DataFrame) -> dict[date, float]:
    """Build a {date: close} dict from the v3 stock EOD frame.

    v3 ``/v3/stock/history/eod`` returns CSV with at least a ``date`` and
    ``close`` column. ``date`` is ``YYYY-MM-DD`` or ``YYYYMMDD``.
    """
    if df.empty or "date" not in df.columns or "close" not in df.columns:
        return {}
    out: dict[date, float] = {}
    for raw_d, c in zip(df["date"].tolist(), df["close"].tolist()):
        d = _coerce_date(raw_d)
        if d is None:
            continue
        try:
            out[d] = float(c)
        except (TypeError, ValueError):
            continue
    return out


def _coerce_date(v: object) -> date | None:
    if v is None:
        return None
    s = str(v).strip()
    if not s:
        return None
    for fmt in ("%Y-%m-%d", "%Y%m%d"):
        try:
            return datetime.strptime(s, fmt).date()
        except ValueError:
            continue
    try:
        return pd.Timestamp(s).date()
    except (TypeError, ValueError):
        return None


def _f(v: object) -> float | None:
    if v is None:
        return None
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    return f if f == f else None


def _write_monthly(df: pd.DataFrame, ticker: str, year: int, paths: Paths) -> None:
    """Partition ``df`` by month and emit one parquet per month."""
    if df.empty:
        return
    out_dir = paths.theta_chains_eod / ticker / str(year)
    out_dir.mkdir(parents=True, exist_ok=True)
    df = df.copy()
    df["date"] = pd.to_datetime(df["date"])
    for month, chunk in df.groupby(df["date"].dt.month):
        path = out_dir / f"{int(month):02d}.parquet"
        # Atomic write via tmp file so a crash mid-write never leaves a
        # half-written file in place.
        tmp = path.with_suffix(".parquet.tmp")
        chunk.to_parquet(tmp, compression="snappy", index=False)
        Path(tmp).replace(path)


# ---------------------------------------------------------------------------
# Dry-run planner
# ---------------------------------------------------------------------------

def plan_requests(
    symbols: Iterable[str],
    start: date,
    end: date,
    expirations_per_symbol: dict[str, list[date]] | None = None,
    base_url: str = THETADATA_V3_BASE_URL,
) -> list[str]:
    """Return the URL for every request the EOD pull would make.

    No HTTP is performed — this enumerates ``stock_eod`` (one per symbol)
    plus ``list_expirations`` (one per symbol) plus ``greeks/all``
    (one per (symbol, trading_day, active_expiration)). When
    ``expirations_per_symbol`` is supplied (live planning), the greeks/all
    fan-out is sized exactly; otherwise we report stock_eod +
    list_expirations only.
    """
    base = base_url.rstrip("/")
    days = trading_days(start, end)
    urls: list[str] = []
    for sym in symbols:
        urls.append(
            f"{base}/v3/stock/history/eod?symbol={sym}"
            f"&start_date={_ymd(start)}&end_date={_ymd(end)}"
        )
        urls.append(f"{base}/v3/option/list/expirations?symbol={sym}")
        if expirations_per_symbol and sym in expirations_per_symbol:
            for d in days:
                active = [
                    e for e in expirations_per_symbol[sym]
                    if e >= d and (e - d).days <= EOD_MAX_DTE_DAYS
                ]
                for exp in active:
                    urls.append(
                        f"{base}/v3/option/history/greeks/all?symbol={sym}"
                        f"&expiration={_ymd(exp)}&date={_ymd(d)}"
                        f"&interval={_EOD_GREEKS_INTERVAL}"
                    )
    return urls


def _parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    p = argparse.ArgumentParser(
        prog="thetadata_pull",
        description="Plan/run the v3 EOD chains pull for one or more symbols",
    )
    p.add_argument("--dry-run", action="store_true",
                   help="Plan only; print request count and first 10 URLs")
    p.add_argument("--symbols", nargs="+", default=list(FULL_UNIVERSE),
                   help="Universe symbols to plan (default: full 41)")
    p.add_argument("--start", required=True, help="YYYY-MM-DD")
    p.add_argument("--end", required=True, help="YYYY-MM-DD")
    return p.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = _parse_args(argv)
    start = datetime.strptime(args.start, "%Y-%m-%d").date()
    end = datetime.strptime(args.end, "%Y-%m-%d").date()

    if args.dry_run:
        # In dry-run we do not contact the terminal, so we cannot enumerate
        # active expirations. Simulate "1 expiration per symbol" so the
        # printed plan reflects the greeks/all-driven shape (one call per
        # trading day per expiration) rather than the v2 strike-fan-out.
        days = trading_days(start, end)
        expirations = {s: [end] for s in args.symbols}
        urls = plan_requests(args.symbols, start, end, expirations)
        print(f"Planned requests: {len(urls)}")
        print(f"  trading days in window: {len(days)}")
        print(f"  symbols: {len(args.symbols)}")
        print("First 10 planned URLs:")
        for u in urls[:10]:
            print(f"  {u}")
        return 0

    # Live mode is invoked through the orchestrator — running this script
    # directly outside --dry-run is intentionally unsupported.
    print("non-dry-run invocation requires the orchestrator; "
          "use `python -m scripts.m10_bulk_pull.orchestrator`")
    return 2


__all__ = ["main", "plan_requests", "pull_ticker_year"]


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
