"""ThetaData Python-library client — drop-in replacement for the v3 REST client.

This module exposes the **same public surface** as the v8 ``ThetaDataClient``
in ``thetadata_client.py`` so that ``orchestrator.py`` and ``thetadata_pull.py``
can swap clients with a one-line import change.

Why this exists
---------------

The v3 REST client (``thetadata_client.py``) talks HTTP to a local Java
``ThetaTerminalv3.jar`` listening on 127.0.0.1:25503. That stack has three
documented failure modes that produced the 2026-05-04 bulk-pull disaster
(2,148 HTTP 429s in 2 hours):

  1. PRO tier hard-caps in-flight requests at 8; queue overflow returns 429.
     [Concurrent Requests](https://docs.thetadata.us/Articles/Data-And-Requests/Concurrent-Requests.html).
  2. JVM leaks per-session socket budget when clients crash uncleanly.
  3. tenacity retries on 429 inflate the storm.

The official Theta Data Python library (``pip install thetadata``, PyPI 1.0.3,
Apache-2.0) bypasses the entire Terminal: it authenticates over HTTPS to
thetadata.net and makes requests over gRPC. No JVM, no port 25503, no
``request_queue_length`` knob, no HTTP 429. Same OPTION.PRO entitlements.
[Python Library — Getting Started](https://docs.thetadata.us/Python-Library/Getting-Started.html).

Design decisions
----------------

  - **Synchronous facade.** The orchestrator drives concurrency via
    ``asyncio.to_thread`` plus a bounded semaphore. Keep the per-call retry
    semantics simple by staying sync here too.
  - **Bounded retries (3 attempts, 1s sleep)** for any transient exception
    other than ``AuthenticationError`` and ``NoDataFoundError``. No
    exponential backoff — gRPC has its own backpressure; piling on extra
    delay just slows the happy path.
  - **NoDataFoundError → empty DataFrame.** Mirrors v8's HTTP 472 handling.
  - **Returns pandas.DataFrame.** Matches what ``thetadata_pull.py`` and
    ``data_quality.py`` already consume. (Library default is polars; we set
    ``dataframe_type='pandas'`` at construction.)
  - **Same method names and parameter names** as v8: ``stock_eod``,
    ``option_eod``, ``option_greeks_eod``, ``option_greeks_all``,
    ``list_expirations``, ``list_strikes``, ``list_eod_dates``. The intraday
    quote/ohlc methods are wired through the library's
    ``option_history_quote`` / ``option_history_ohlc`` endpoints.
  - **Back-compat constants** (``THETADATA_V3_BASE_URL``,
    ``THETADATA_V3_MAX_CONCURRENCY``, ``_ymd``) are preserved so the
    existing dry-run URL planner in ``thetadata_pull.py`` continues to
    print informative URLs for human inspection. They are NOT used to
    drive any actual library call — the library handles transport itself.
"""

from __future__ import annotations

import os as _os
import time
from datetime import date
from typing import Any

import pandas as pd

try:
    from thetadata import ThetaClient
    from thetadata.errors import (  # type: ignore[import-not-found]
        AuthenticationError,
        NoDataFoundError,
    )
except ImportError as e:  # pragma: no cover
    raise ImportError(
        "thetadata>=1.0.3 is required (Python 3.12+). "
        "Install with: pip install thetadata"
    ) from e

from ._logging import get_logger
from .secrets import ThetaCredentials

log = get_logger(__name__)


# ----------------------------------------------------------------------
# Back-compat constants (kept identical to v8 so callers don't change)
# ----------------------------------------------------------------------

# The library does not use this URL — it talks gRPC directly to
# thetadata.net. We keep the symbol so the dry-run URL planner in
# thetadata_pull.py keeps producing human-readable URLs for log inspection.
THETADATA_V3_BASE_URL: str = "http://127.0.0.1:25503"

# Per-expiration ThreadPoolExecutor width inside _pull_window_rows. The
# library has no documented per-process concurrency cap (gRPC handles
# backpressure), but we keep this knob so existing tuning still applies.
# Default raised from 8 to 16 because the gRPC layer is more efficient
# than the local HTTP terminal — see the M10 decision synthesis.
THETADATA_V3_MAX_CONCURRENCY: int = int(
    _os.environ.get("THETADATA_V3_MAX_CONCURRENCY", "4")
)


def _ymd(d: date) -> str:
    """Format a date as YYYYMMDD — kept for the dry-run URL planner."""
    return d.strftime("%Y%m%d")


# ----------------------------------------------------------------------
# Error hierarchy (kept identical to v8 so callers don't change)
# ----------------------------------------------------------------------

class ThetaDataError(RuntimeError):
    """Base for ThetaData client errors."""


class ThetaDataSessionError(ThetaDataError):
    """Auth / session-level failure. Never retried."""


class ThetaDataPermissionError(ThetaDataError):
    """Endpoint not entitled for this subscription tier."""


# ----------------------------------------------------------------------
# Tunables
# ----------------------------------------------------------------------

# 3 attempts × 1.0s sleep is plenty for transient gRPC hiccups. The library
# itself has no documented 429-equivalent; this guards against network blips.
MAX_RETRIES = 3
RETRY_SLEEP_S = 1.0


# ----------------------------------------------------------------------
# Helpers
# ----------------------------------------------------------------------

def _fmt_right(right: str) -> str:
    """Normalize right to 'CALL' or 'PUT'."""
    r = right.strip().upper()
    if r in ("C", "CALL"):
        return "CALL"
    if r in ("P", "PUT"):
        return "PUT"
    raise ValueError(f"unrecognized right: {right!r}")


def _retry(fn, *args, **kwargs):  # type: ignore[no-untyped-def]
    """Bounded-retry wrapper. ``AuthenticationError`` and
    ``NoDataFoundError`` are NOT retried — the former needs human action,
    the latter is a legitimate empty result.
    """
    last: BaseException | None = None
    for attempt in range(MAX_RETRIES):
        try:
            return fn(*args, **kwargs)
        except AuthenticationError as e:
            raise ThetaDataSessionError(str(e)) from e
        except NoDataFoundError:
            return None
        except Exception as e:  # noqa: BLE001
            last = e
            if attempt + 1 < MAX_RETRIES:
                log.warning(
                    "thetadata library call failed, retrying",
                    extra={
                        "ctx": {
                            "attempt": attempt + 1,
                            "max": MAX_RETRIES,
                            "exc_type": type(e).__name__,
                            "msg": str(e)[:200],
                        }
                    },
                )
                time.sleep(RETRY_SLEEP_S)
                continue
            raise
    raise RuntimeError(f"unreachable: exhausted retries; last={last!r}")


# ----------------------------------------------------------------------
# Client
# ----------------------------------------------------------------------

class ThetaDataClient:
    """Drop-in replacement for the v3 REST client, backed by the Python lib."""

    def __init__(
        self,
        creds: ThetaCredentials | None = None,
        dataframe_type: str = "pandas",
        base_url: str | None = None,  # accepted for v8 sig parity, ignored
    ) -> None:
        """Open a thetadata session.

        ``creds`` should be passed by the caller (loaded from AWS Secrets
        Manager via ``secrets.get_thetadata_credentials``). If ``None``,
        the library falls back to its own ``creds.txt`` / env-var lookup.

        ``base_url`` is accepted for signature compatibility with the v8
        REST client but ignored — the library uses gRPC and has no
        configurable transport URL.
        """
        if base_url is not None:
            log.info(
                "ignoring base_url (library uses gRPC, not REST)",
                extra={"ctx": {"base_url": base_url}},
            )
        if creds is not None:
            self._client = ThetaClient(
                email=creds.username,
                password=creds.password,
                dataframe_type=dataframe_type,
            )
        else:
            self._client = ThetaClient(dataframe_type=dataframe_type)
        log.info(
            "thetadata library client initialized",
            extra={"ctx": {"dataframe_type": dataframe_type}},
        )

    def __enter__(self) -> ThetaDataClient:
        return self

    def __exit__(self, *exc_info: object) -> None:
        self.close()

    def close(self) -> None:
        # Library does not document a close(); rely on GC. If a future
        # version adds an explicit closer, wire it here.
        c = getattr(self, "_client", None)
        if c is not None and hasattr(c, "close"):
            try:
                c.close()  # type: ignore[attr-defined]
            except Exception:  # noqa: BLE001
                pass

    # ------------------------------------------------------------------
    # Discovery
    # ------------------------------------------------------------------

    def list_expirations(self, symbol: str) -> list[date]:
        df = _retry(self._client.option_list_expirations, symbol=symbol)
        if df is None or df.empty or "expiration" not in df.columns:
            return []
        out: list[date] = []
        for v in df["expiration"].tolist():
            d = _coerce_date(v)
            if d is not None:
                out.append(d)
        return sorted(set(out))

    def list_strikes(self, symbol: str, expiration: date) -> list[float]:
        df = _retry(
            self._client.option_list_strikes,
            symbol=symbol,
            expiration=expiration,
        )
        if df is None or df.empty or "strike" not in df.columns:
            return []
        return sorted({float(v) for v in df["strike"].tolist()})

    def list_eod_dates(self, symbol: str, expiration: date) -> list[date]:
        # The library does not expose a discrete dates/eod listing; v8
        # used /v3/option/list/dates/eod. We derive it from a small
        # greeks/eod call. If the library adds option_list_dates_eod,
        # replace this body with that call.
        df = _retry(
            self._client.option_history_greeks_eod,
            symbol=symbol,
            expiration=expiration,
            start_date=date(2012, 1, 1),
            end_date=date.today(),
        )
        if df is None or df.empty:
            return []
        col = next((c for c in ("date", "timestamp") if c in df.columns), None)
        if col is None:
            return []
        return sorted({d for d in (_coerce_date(v) for v in df[col].tolist()) if d})

    # ------------------------------------------------------------------
    # History — EOD
    # ------------------------------------------------------------------

    def stock_eod(
        self, symbol: str, start_date: date, end_date: date
    ) -> pd.DataFrame:
        df = _retry(
            self._client.stock_history_eod,
            symbol=symbol,
            start_date=start_date,
            end_date=end_date,
        )
        return df if df is not None else pd.DataFrame()

    def option_eod(
        self,
        symbol: str,
        expiration: date,
        strike: float,
        right: str,
        start_date: date,
        end_date: date,
    ) -> pd.DataFrame:
        df = _retry(
            self._client.option_history_eod,
            symbol=symbol,
            expiration=expiration,
            strike=strike,
            right=_fmt_right(right),
            start_date=start_date,
            end_date=end_date,
        )
        return df if df is not None else pd.DataFrame()

    def option_greeks_eod(
        self,
        symbol: str,
        expiration: date,
        start_date: date,
        end_date: date,
    ) -> pd.DataFrame:
        """Canonical daily panel — every strike × every day for one expiration."""
        df = _retry(
            self._client.option_history_greeks_eod,
            symbol=symbol,
            expiration=expiration,
            start_date=start_date,
            end_date=end_date,
        )
        return df if df is not None else pd.DataFrame()

    def option_chain_eod_day(
        self,
        symbol: str,
        day: date,
    ) -> pd.DataFrame:
        """Pull the entire option chain for one trading day.

        Wildcard-expiration variant of option_history_greeks_eod. One
        gRPC call returns every active (expiration, strike, right) for
        symbol on day with the full greeks/OHLCV/NBBO panel.
        Curl-proven 1.0s/day for SPY (7,950 rows x 43 cols).
        """
        df = _retry(
            self._client.option_history_greeks_eod,
            symbol=symbol,
            expiration='*',
            start_date=day,
            end_date=day,
        )
        return df if df is not None else pd.DataFrame()

    # ------------------------------------------------------------------
    # History — intraday
    # ------------------------------------------------------------------

    def option_greeks_all(
        self,
        symbol: str,
        expiration: date,
        date_: date,
        interval: str = "1h",
    ) -> pd.DataFrame:
        """Bulk intraday greeks panel for a single trading day."""
        df = _retry(
            self._client.option_history_greeks,
            symbol=symbol,
            expiration=expiration,
            start_date=date_,
            end_date=date_,
            interval=interval,
        )
        return df if df is not None else pd.DataFrame()

    def option_intraday_quote(
        self,
        symbol: str,
        expiration: date,
        strike: float,
        right: str,
        date_: date,
        interval: str = "1m",
    ) -> pd.DataFrame:
        df = _retry(
            self._client.option_history_quote,
            symbol=symbol,
            expiration=expiration,
            strike=strike,
            right=_fmt_right(right),
            start_date=date_,
            end_date=date_,
            interval=interval,
        )
        return df if df is not None else pd.DataFrame()

    def option_intraday_ohlc(
        self,
        symbol: str,
        expiration: date,
        strike: float,
        right: str,
        date_: date,
        interval: str = "1m",
    ) -> pd.DataFrame:
        df = _retry(
            self._client.option_history_ohlc,
            symbol=symbol,
            expiration=expiration,
            strike=strike,
            right=_fmt_right(right),
            start_date=date_,
            end_date=date_,
            interval=interval,
        )
        return df if df is not None else pd.DataFrame()


# ----------------------------------------------------------------------
# Internal date-coercion (handles strings, datetimes, dates)
# ----------------------------------------------------------------------

def _coerce_date(v: Any) -> date | None:
    if v is None:
        return None
    if isinstance(v, date) and not hasattr(v, "hour"):
        return v
    try:
        return pd.Timestamp(v).date()
    except Exception:  # noqa: BLE001
        return None


__all__ = [
    "ThetaDataClient",
    "ThetaDataError",
    "ThetaDataSessionError",
    "ThetaDataPermissionError",
    "THETADATA_V3_BASE_URL",
    "THETADATA_V3_MAX_CONCURRENCY",
    "_ymd",
]
