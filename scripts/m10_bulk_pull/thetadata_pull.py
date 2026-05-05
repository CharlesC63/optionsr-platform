"""ThetaData EOD chains pull (one ticker, one year).

The v3 strategy after the LOCK-38 pivot is to drive every per-day fetch
through the bulk ``/v3/option/history/greeks/eod`` endpoint. One request
per (ticker, expiration) returns *every strike × every day in [start,
end]* with the full greeks panel + OHLCV + NBBO size/exchange/condition.
Curl-proven 1.2s/day single-day or 8.9s/5-days bulk for liquid
front-month chains. Schema is strictly richer than the older
``greeks/all`` path.

Per-year flow:

  1. Fetch underlying EOD bars for the year (one call → ``stock_eod``).
  2. List all expirations (one call → ``list_expirations``).
  3. For each expiration with ``DTE <= EOD_MAX_DTE_DAYS`` against the
     window, call ``option_greeks_eod(symbol, expiration, start_date,
     end_date)`` ONCE for the whole window.
  4. Filter to strikes within ``EOD_STRIKE_WINDOW_PCT`` of each day's
     underlying close.

Rows are accumulated in memory and flushed once per calendar month to
``chains_eod/{ticker}/{year}/{MM}.parquet`` with snappy compression. The
flat output schema is preserved so downstream readers do not need a
custom decoder.

Dry-run (``--dry-run``) plans the work without making any HTTP calls and
prints the total request count plus the first 10 planned URLs. Note that
the planner now emits **one greeks/eod URL per (symbol, expiration)**
covering the full window, not one per (symbol, expiration, day) — the
total request count drops by ~250x for a one-year window.
"""

from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import date, datetime
from pathlib import Path
from typing import Iterable

import pandas as pd

from ._calendar import trading_days, year_bounds
from ._logging import get_logger
from .config import (
    EOD_MAX_DTE_DAYS,
    EOD_STRIKE_WINDOW_PCT,
    LISTING_LOOKAHEAD_DAYS,
    Paths,
)
from .pull_state import PullState, WorkUnit
from .thetadata_client import (
    THETADATA_V3_BASE_URL,
    THETADATA_V3_MAX_CONCURRENCY,
    ThetaDataClient,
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
        y_start, y_end = year_bounds(year)
        rows = _pull_window_rows(ticker, y_start, y_end, client)
    except Exception as e:  # noqa: BLE001 — re-raised after marking failed
        state.mark_failed(unit, repr(e))
        raise

    if not rows.empty:
        _write_monthly(rows, ticker, year, paths)
    state.mark_completed(unit, len(rows))
    return len(rows)


def pull_ticker_window(
    ticker: str,
    start: date,
    end: date,
    *,
    client: ThetaDataClient,
    paths: Paths,
) -> int:
    """Pull EOD chains for ``ticker`` over the narrow window ``[start, end]``.

    Companion to :func:`pull_ticker_year` for narrow-window operator
    runs (validation, gap-fill, per-symbol re-pull). Intentionally does
    **not** consult :class:`PullState` — narrow-window runs are explicit
    probes and should fire regardless of any year-keyed state from a
    prior full-backfill pass. Output is written into the same monthly
    parquet layout as the year path, so downstream readers don't care
    which path produced the rows.

    Returns the number of rows written.
    """
    if start > end:
        raise ValueError("start must be <= end")
    rows = _pull_window_rows(ticker, start, end, client)
    if rows.empty:
        return 0
    # Group by year so multi-year windows still fan out into the
    # standard {ticker}/{year}/{MM}.parquet tree. Single-year windows
    # (the common case for validation / gap-fill) just hit one branch.
    df = rows.copy()
    df["date"] = pd.to_datetime(df["date"])
    total = 0
    for yr, chunk in df.groupby(df["date"].dt.year):
        _write_monthly(chunk, ticker, int(yr), paths)
        total += len(chunk)
    return total


def _pull_window_rows(
    ticker: str, start: date, end: date, client: ThetaDataClient
) -> pd.DataFrame:
    """Build the flat frame for ``ticker`` over ``[start, end]``. No file I/O.

    Generalized form of the previous ``_pull_year_rows`` — the year path
    now just resolves ``year_bounds(year)`` and delegates here.
    """
    days = trading_days(start, end)
    if not days:
        return pd.DataFrame(columns=_OUTPUT_COLS)

    underlying = client.stock_eod(ticker, start, end)
    underlying_by_day = _index_underlying_by_day(underlying)

    all_expirations = client.list_expirations(ticker)

    # Active expirations are those that:
    #   1. expire on or after the window start, AND
    #   2. were plausibly listed by the window start (heuristic cap of
    #      LISTING_LOOKAHEAD_DAYS, default 3 years — covers weeklies/
    #      monthlies and LEAPs which the industry caps at ~2.7 years out),
    #      AND
    #   3. overlap *any* trading day in the window with
    #      DTE <= EOD_MAX_DTE_DAYS.
    # A single greeks/eod call per expiration covers the whole window.
    # The lookahead filter avoids wasted 472 round-trips against
    # expirations that exist in the symbol's full /list/expirations
    # response but were not yet listed at ``start`` (curl-proven against
    # SPY 2016-2018: hundreds of such combos per year).
    active_exps = [
        e for e in all_expirations
        if e >= start
        and (e - start).days <= LISTING_LOOKAHEAD_DAYS
        and any((e - d).days <= EOD_MAX_DTE_DAYS for d in days if e >= d)
    ]

    if not active_exps:
        return pd.DataFrame(columns=_OUTPUT_COLS)

    # Per-expiration parallelism. v5 walked active_exps serially inside a
    # single worker thread — the SPY single-symbol bottleneck (45+ min
    # wall-clock for one year). Curl-proven the local Theta Terminal
    # handles 8 concurrent requests with ~2.7x effective speedup.
    #
    # ThreadPoolExecutor (not asyncio): the orchestrator already wraps us
    # in ``asyncio.to_thread`` at the narrow_unit level, so we are
    # running on a regular OS thread — nesting an event loop here is
    # fragile. ``httpx.Client`` is documented thread-safe for concurrent
    # GETs from multiple threads on the same client instance, so the
    # shared ``client`` is reused across pool workers (no per-thread
    # client creation).
    out: list[pd.DataFrame] = []
    with ThreadPoolExecutor(max_workers=THETADATA_V3_MAX_CONCURRENCY) as ex:
        futures = {
            ex.submit(
                _pull_chain_for_range,
                client, ticker, exp, start, end, underlying_by_day,
            ): exp
            for exp in active_exps
        }
        for fut in as_completed(futures):
            exp = futures[fut]
            try:
                frame = fut.result()
            except Exception as e:  # noqa: BLE001 — one expiration's failure
                # must not poison the others. _pull_chain_for_range
                # already swallows per-call errors and returns None, so
                # this branch is defense-in-depth for unexpected raises
                # (e.g. fakes in tests, future client refactors).
                log.debug(
                    "greeks_eod skipped",
                    extra={
                        "ctx": {
                            "ticker": ticker,
                            "expiration": exp.isoformat(),
                            "start_date": start.isoformat(),
                            "end_date": end.isoformat(),
                            "err": repr(e),
                        }
                    },
                )
                continue
            if frame is not None and not frame.empty:
                out.append(frame)

    if not out:
        return pd.DataFrame(columns=_OUTPUT_COLS)
    return pd.concat(out, ignore_index=True).reindex(columns=_OUTPUT_COLS)


def _pull_chain_for_range(
    client: ThetaDataClient,
    ticker: str,
    expiration: date,
    start_date: date,
    end_date: date,
    underlying_by_day: dict[date, float],
) -> pd.DataFrame | None:
    """Pull one expiration's daily panel via ``greeks/eod`` and shape it.

    One call returns every strike × both rights × every day in [start,
    end] for this expiration. We then filter per-day to the strike window
    around that day's underlying close and project to ``_OUTPUT_COLS``.
    """
    try:
        panel = client.option_greeks_eod(
            symbol=ticker,
            expiration=expiration,
            start_date=start_date,
            end_date=end_date,
        )
    except Exception as e:  # noqa: BLE001
        log.debug(
            "greeks_eod skipped",
            extra={
                "ctx": {
                    "ticker": ticker,
                    "expiration": expiration.isoformat(),
                    "start_date": start_date.isoformat(),
                    "end_date": end_date.isoformat(),
                    "err": repr(e),
                }
            },
        )
        return None

    if panel.empty:
        return None
    return _shape_chain_panel(panel, ticker, expiration, underlying_by_day)


def _shape_chain_panel(
    panel: pd.DataFrame,
    ticker: str,
    expiration: date,
    underlying_by_day: dict[date, float],
) -> pd.DataFrame:
    """Project a greeks/eod panel to ``_OUTPUT_COLS``.

    greeks/eod rows are already one-per (strike, right, date), so no
    last-bar collapse is needed. We just normalize the date column,
    attach the underlying close, and apply the per-day strike window.
    """
    if "strike" not in panel.columns or "right" not in panel.columns:
        return pd.DataFrame(columns=_OUTPUT_COLS)

    df = panel.copy()
    # Normalize the per-row date column. greeks/eod v3 builds emit either
    # ``date`` / ``trade_date`` / ``session_date`` (legacy), or a
    # ``timestamp`` ISO datetime column (current). v7: include
    # ``timestamp`` so we don't drop every row when the modern schema is
    # in effect.
    date_col = next(
        (c for c in ("date", "trade_date", "session_date", "timestamp")
         if c in df.columns),
        None,
    )
    if date_col is None:
        return pd.DataFrame(columns=_OUTPUT_COLS)
    df["_date"] = [_coerce_date(v) for v in df[date_col].tolist()]
    df = df[df["_date"].notna()]
    if df.empty:
        return pd.DataFrame(columns=_OUTPUT_COLS)

    df["_strike_f"] = pd.to_numeric(df["strike"], errors="coerce")
    df["_underlying_close"] = df["_date"].map(underlying_by_day)
    # v7: greeks/eod rows already carry an ``underlying_price`` column.
    # If the per-day stock_eod map missed (e.g. holiday-adjacent rows or
    # an empty/malformed stock_eod response), fall back to the row-level
    # value so we never drop rows that have a usable underlying.
    if "underlying_price" in df.columns:
        fallback = pd.to_numeric(df["underlying_price"], errors="coerce")
        df["_underlying_close"] = df["_underlying_close"].fillna(fallback)
    df = df[df["_underlying_close"].notna() & (df["_underlying_close"] > 0)]
    if df.empty:
        return pd.DataFrame(columns=_OUTPUT_COLS)

    lo = df["_underlying_close"] * (1 - EOD_STRIKE_WINDOW_PCT)
    hi = df["_underlying_close"] * (1 + EOD_STRIKE_WINDOW_PCT)
    df = df[(df["_strike_f"] >= lo) & (df["_strike_f"] <= hi)]
    if df.empty:
        return pd.DataFrame(columns=_OUTPUT_COLS)

    iv_series = (
        df.get("implied_vol")
        if "implied_vol" in df.columns
        else df.get("iv")
    )

    out = pd.DataFrame(
        {
            "date": df["_date"].values,
            "ticker": ticker,
            "expiration": expiration,
            "strike": df["_strike_f"].astype(float).values,
            "right": df["right"].astype(str).str.upper().values,
            "open": pd.to_numeric(df.get("open"), errors="coerce").values
                if "open" in df.columns else None,
            "high": pd.to_numeric(df.get("high"), errors="coerce").values
                if "high" in df.columns else None,
            "low": pd.to_numeric(df.get("low"), errors="coerce").values
                if "low" in df.columns else None,
            "close": pd.to_numeric(df.get("close"), errors="coerce").values
                if "close" in df.columns else None,
            "volume": pd.to_numeric(df.get("volume"), errors="coerce").values
                if "volume" in df.columns else None,
            "oi": pd.to_numeric(df.get("open_interest", df.get("oi")),
                                errors="coerce").values
                if ("open_interest" in df.columns or "oi" in df.columns) else None,
            "bid": pd.to_numeric(df.get("bid"), errors="coerce").values
                if "bid" in df.columns else None,
            "ask": pd.to_numeric(df.get("ask"), errors="coerce").values
                if "ask" in df.columns else None,
            "delta": pd.to_numeric(df.get("delta"), errors="coerce").values
                if "delta" in df.columns else None,
            "gamma": pd.to_numeric(df.get("gamma"), errors="coerce").values
                if "gamma" in df.columns else None,
            "theta": pd.to_numeric(df.get("theta"), errors="coerce").values
                if "theta" in df.columns else None,
            "vega": pd.to_numeric(df.get("vega"), errors="coerce").values
                if "vega" in df.columns else None,
            "rho": pd.to_numeric(df.get("rho"), errors="coerce").values
                if "rho" in df.columns else None,
            "iv": pd.to_numeric(iv_series, errors="coerce").values
                if iv_series is not None else None,
            "underlying_close": df["_underlying_close"].astype(float).values,
        }
    )
    return out.reindex(columns=_OUTPUT_COLS)


def _index_underlying_by_day(df: pd.DataFrame) -> dict[date, float]:
    """Build a {date: close} dict from the v3 stock EOD frame.

    v3 ``/v3/stock/history/eod`` CSV header is
    ``created,last_trade,open,high,low,close,...`` \u2014 there is no
    ``date`` column. v7 falls back to ``last_trade`` (or ``created``)
    when no explicit date column is present and ``_coerce_date`` strips
    the ISO time portion.
    """
    if df.empty or "close" not in df.columns:
        return {}
    date_col = next(
        (c for c in ("date", "trade_date", "session_date",
                     "last_trade", "created")
         if c in df.columns),
        None,
    )
    if date_col is None:
        return {}
    out: dict[date, float] = {}
    for raw_d, c in zip(df[date_col].tolist(), df["close"].tolist()):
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
    # v7: greeks/eod ``timestamp`` and stock_eod ``last_trade`` /
    # ``created`` arrive as ISO datetimes (e.g.
    # ``2024-11-04T16:12:52.193``). Strip the time portion so the
    # YYYY-MM-DD / YYYYMMDD parsers below succeed without falling all
    # the way through to pd.Timestamp.
    if "T" in s:
        s = s.split("T", 1)[0]
    for fmt in ("%Y-%m-%d", "%Y%m%d"):
        try:
            return datetime.strptime(s, fmt).date()
        except ValueError:
            continue
    try:
        return pd.Timestamp(s).date()
    except (TypeError, ValueError):
        return None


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
    plus ``list_expirations`` (one per symbol) plus ``greeks/eod``
    (**one per (symbol, active_expiration) covering the whole [start,
    end] window**, not one per day). When ``expirations_per_symbol`` is
    supplied (live planning), the greeks/eod fan-out is sized exactly;
    otherwise we report stock_eod + list_expirations only.

    The shift from per-(sym, exp, day) greeks/all calls to per-(sym, exp)
    greeks/eod calls cuts the total request count by ~250x for a
    one-year window (LOCK-38).
    """
    base = base_url.rstrip("/")
    urls: list[str] = []
    for sym in symbols:
        urls.append(
            f"{base}/v3/stock/history/eod?symbol={sym}"
            f"&start_date={_ymd(start)}&end_date={_ymd(end)}"
        )
        urls.append(f"{base}/v3/option/list/expirations?symbol={sym}")
        if expirations_per_symbol and sym in expirations_per_symbol:
            for exp in expirations_per_symbol[sym]:
                # Only include expirations that overlap the window with
                # DTE <= EOD_MAX_DTE_DAYS at *some* point in [start, end].
                if exp < start:
                    continue
                if (exp - end).days > EOD_MAX_DTE_DAYS and (exp - start).days > EOD_MAX_DTE_DAYS:
                    continue
                urls.append(
                    f"{base}/v3/option/history/greeks/eod?symbol={sym}"
                    f"&expiration={_ymd(exp)}"
                    f"&start_date={_ymd(start)}&end_date={_ymd(end)}"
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
        # In dry-run we do not contact the terminal, so we cannot
        # enumerate active expirations. Simulate "1 expiration per
        # symbol" so the printed plan reflects the greeks/eod-driven
        # shape (one call per (symbol, expiration) covering the full
        # window) rather than the legacy per-day fan-out.
        days = trading_days(start, end)
        expirations = {s: [end] for s in args.symbols}
        urls = plan_requests(args.symbols, start, end, expirations)
        print(f"Planned requests: {len(urls)}")
        print(f"  trading days in window: {len(days)}")
        print(f"  symbols: {len(args.symbols)}")
        print(f"  greeks/eod calls per symbol: 1 per active expiration "
              f"(1 in this dry-run simulation)")
        print(f"  endpoint: /v3/option/history/greeks/eod "
              f"(LOCK-38 pivot from greeks/all)")
        print("First 10 planned URLs:")
        for u in urls[:10]:
            print(f"  {u}")
        return 0

    # Live mode is invoked through the orchestrator — running this script
    # directly outside --dry-run is intentionally unsupported.
    print("non-dry-run invocation requires the orchestrator; "
          "use `python -m scripts.m10_bulk_pull.orchestrator`")
    return 2


__all__ = ["main", "plan_requests", "pull_ticker_window", "pull_ticker_year"]


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
