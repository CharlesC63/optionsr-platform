"""ThetaData Terminal v3 REST client.

Theta Terminal v3 binds to ``127.0.0.1:25503`` and exposes a CSV-by-default
REST API rooted at ``/v3``. The path layout is asset-first
(``/v3/{asset}/{action}/{type}``) and parameter names follow the v3
convention: ``symbol`` instead of ``root``, ``expiration`` instead of
``exp``, dollar-denominated strikes (``220.000``) instead of milli-dollar
ints, lowercase ``call``/``put`` rights, and ``interval=1m|5m|10m|1h``
instead of milliseconds.

The bulk fetcher we lean on is ``/v3/option/history/greeks/all``: a single
request returns *every* strike × *every* intraday bar × the full greeks
panel for one expiration on one date. Backfill goes from ~80M requests
(per-strike, per-bar, per-greek) to ~80K — the orchestrator drives
intraday I/O through this endpoint.

Error handling follows the v3 status-code contract:

  - HTTP 478 — terminal session is wedged. Fail fast; the operator must
    restart Theta Terminal. We never retry these because every retry
    burns a fresh session ID and just wedges harder.
  - HTTP 5xx and connection errors — exponential backoff with up to
    ``THETADATA_MAX_V3_RETRIES`` attempts.
  - HTTP 410 / 404 — caller used a v2 path or a path that doesn't exist.
    Fail loud (refactor bug).
  - HTTP 200 with empty body — no data for that contract/date. Return an
    empty DataFrame so callers can short-circuit.

Concurrency cap is 8 (matches the terminal's ``Max concurrent requests``).
"""

from __future__ import annotations

import io
from datetime import date, datetime
from typing import Any

import httpx
import pandas as pd
from tenacity import (
    RetryError,
    retry,
    retry_if_exception_type,
    stop_after_attempt,
    wait_exponential,
)

from ._logging import get_logger
from .config import HTTP_BACKOFF_INITIAL_S, HTTP_BACKOFF_MAX_S

log = get_logger(__name__)


# v3 defaults — local terminal binds to 25503, not 25510.
THETADATA_V3_BASE_URL: str = "http://127.0.0.1:25503"
THETADATA_V3_TIMEOUT_S: float = 60.0
THETADATA_V3_MAX_RETRIES: int = 4
THETADATA_V3_MAX_CONCURRENCY: int = 8


# Status codes whose semantics matter to the caller.
_HTTP_INVALID_SESSION = 478
_HTTP_GONE = 410
_HTTP_NOT_FOUND = 404
_HTTP_FORBIDDEN = 403


class ThetaDataError(RuntimeError):
    """Generic terminal error (fatal — caller should not retry)."""


class ThetaDataSessionError(ThetaDataError):
    """Terminal returned 478. Operator must restart Theta Terminal."""


class ThetaDataRefactorError(ThetaDataError):
    """Terminal returned 410/404 — almost always a stale v2 path or typo."""


class ThetaDataPermissionError(ThetaDataError):
    """Terminal returned 403 — subscription tier insufficient (re-route)."""


def _ymd(d: date) -> str:
    """v3 history endpoints want dates as ``YYYYMMDD``."""
    return d.strftime("%Y%m%d")


def _fmt_strike(strike: float) -> str:
    """v3 wants strikes in dollars with 3 decimals (``220.000``)."""
    return f"{float(strike):.3f}"


def _fmt_right(right: str) -> str:
    """Accept C/P/CALL/PUT/call/put; emit lowercase ``call``/``put``."""
    r = right.strip().lower()
    if r in ("c", "call"):
        return "call"
    if r in ("p", "put"):
        return "put"
    raise ValueError(f"unrecognized right: {right!r}")


def _is_retryable_status(code: int) -> bool:
    # 478 explicitly excluded — see module docstring.
    return code in (408, 425, 429, 500, 502, 503, 504)


def _classify_status_error(exc: httpx.HTTPStatusError) -> Exception:
    code = exc.response.status_code
    body = (exc.response.text or "")[:200]
    if code == _HTTP_INVALID_SESSION:
        return ThetaDataSessionError(
            f"thetadata 478 (invalid session) on {exc.request.url}; "
            f"restart Theta Terminal v3"
        )
    if code in (_HTTP_GONE, _HTTP_NOT_FOUND):
        return ThetaDataRefactorError(
            f"thetadata {code} on {exc.request.url}: {body}"
        )
    if code == _HTTP_FORBIDDEN:
        return ThetaDataPermissionError(
            f"thetadata 403 on {exc.request.url}: {body}"
        )
    return ThetaDataError(
        f"thetadata {code} on {exc.request.url}: {body}"
    )


# Only transport hiccups + retryable HTTP statuses bubble out of the retry layer.
_RETRY_EXC = (httpx.TransportError, httpx.TimeoutException, httpx.HTTPStatusError)


def _should_retry(exc: BaseException) -> bool:
    if isinstance(exc, httpx.HTTPStatusError):
        return _is_retryable_status(exc.response.status_code)
    return isinstance(exc, (httpx.TransportError, httpx.TimeoutException))


def _parse_csv(text: str) -> pd.DataFrame:
    """Parse a v3 CSV response. Empty body → empty DataFrame (no columns)."""
    if not text or not text.strip():
        return pd.DataFrame()
    try:
        return pd.read_csv(io.StringIO(text))
    except pd.errors.EmptyDataError:
        return pd.DataFrame()


def _parse_expiration_cell(v: Any) -> date | None:
    """v3 returns expirations as ``YYYY-MM-DD``; some endpoints emit ``YYYYMMDD``."""
    s = str(v).strip()
    if not s:
        return None
    for fmt in ("%Y-%m-%d", "%Y%m%d"):
        try:
            return datetime.strptime(s, fmt).date()
        except ValueError:
            continue
    return None


class ThetaDataClient:
    """Synchronous httpx client for Theta Terminal v3.

    The client is intentionally sync. The terminal is local, the
    orchestrator drives concurrency via ``asyncio.to_thread`` plus a
    bounded semaphore of size :data:`THETADATA_V3_MAX_CONCURRENCY`, and a
    sync handle keeps the per-call retry semantics simple.
    """

    def __init__(
        self,
        base_url: str = THETADATA_V3_BASE_URL,
        timeout_s: float = THETADATA_V3_TIMEOUT_S,
    ) -> None:
        self._base = base_url.rstrip("/")
        self._client = httpx.Client(base_url=self._base, timeout=timeout_s)

    def __enter__(self) -> ThetaDataClient:
        return self

    def __exit__(self, *exc_info: object) -> None:
        self.close()

    def close(self) -> None:
        self._client.close()

    # ------------------------------------------------------------------
    # Transport
    # ------------------------------------------------------------------

    @retry(
        retry=retry_if_exception_type(_RETRY_EXC),
        wait=wait_exponential(
            multiplier=HTTP_BACKOFF_INITIAL_S, max=HTTP_BACKOFF_MAX_S
        ),
        stop=stop_after_attempt(THETADATA_V3_MAX_RETRIES),
        reraise=True,
    )
    def _get_text(self, path: str, params: dict[str, Any]) -> str:
        """GET ``path`` with retries; return raw response text.

        Raises on terminal-confirmed failures and lets retryable
        transports/statuses bubble for tenacity to retry. 478 is reraised
        immediately as :class:`ThetaDataSessionError` — never retried.
        """
        try:
            r = self._client.get(path, params=params)
            r.raise_for_status()
        except httpx.HTTPStatusError as e:
            if not _should_retry(e):
                raise _classify_status_error(e) from e
            raise
        return r.text

    def _get_csv(self, path: str, params: dict[str, Any]) -> pd.DataFrame:
        return _parse_csv(self._get_text(path, params))

    # ------------------------------------------------------------------
    # Discovery
    # ------------------------------------------------------------------

    def list_expirations(self, symbol: str) -> list[date]:
        """All listed expirations for ``symbol``, sorted ascending.

        Endpoint: ``GET /v3/option/list/expirations?symbol=X``. Returns CSV
        with columns ``symbol,expiration`` (expiration as ``YYYY-MM-DD``).
        """
        df = self._get_csv("/v3/option/list/expirations", {"symbol": symbol})
        if df.empty or "expiration" not in df.columns:
            return []
        out: list[date] = []
        for v in df["expiration"].tolist():
            d = _parse_expiration_cell(v)
            if d is not None:
                out.append(d)
        return sorted(set(out))

    def list_strikes(self, symbol: str, expiration: date) -> list[float]:
        """All listed dollar strikes for ``symbol`` / ``expiration``.

        Endpoint: ``GET /v3/option/list/strikes?symbol=X&expiration=YYYYMMDD``.
        Strikes are already in dollars in v3 (no 1000× scaling).
        """
        df = self._get_csv(
            "/v3/option/list/strikes",
            {"symbol": symbol, "expiration": _ymd(expiration)},
        )
        if df.empty or "strike" not in df.columns:
            return []
        return sorted({float(v) for v in df["strike"].tolist()})

    def list_eod_dates(self, symbol: str, expiration: date) -> list[date]:
        """Dates with EOD data for one (symbol, expiration). Useful as a
        sanity probe before backfilling a year.

        Endpoint: ``GET /v3/option/list/dates/eod``.
        """
        df = self._get_csv(
            "/v3/option/list/dates/eod",
            {"symbol": symbol, "expiration": _ymd(expiration)},
        )
        if df.empty:
            return []
        col = next((c for c in df.columns if "date" in c.lower()), df.columns[0])
        return sorted(
            d for d in (_parse_expiration_cell(v) for v in df[col].tolist())
            if d is not None
        )

    # ------------------------------------------------------------------
    # History — EOD
    # ------------------------------------------------------------------

    def stock_eod(self, symbol: str, start_date: date, end_date: date) -> pd.DataFrame:
        """Underlying EOD bars (FREE-tier endpoint).

        Endpoint: ``GET /v3/stock/history/eod``.
        """
        return self._get_csv(
            "/v3/stock/history/eod",
            {
                "symbol": symbol,
                "start_date": _ymd(start_date),
                "end_date": _ymd(end_date),
            },
        )

    def option_eod(
        self,
        symbol: str,
        expiration: date,
        strike: float,
        right: str,
        start_date: date,
        end_date: date,
    ) -> pd.DataFrame:
        """EOD OHLC + NBBO for one contract over a date range.

        Endpoint: ``GET /v3/option/history/eod``.
        """
        return self._get_csv(
            "/v3/option/history/eod",
            {
                "symbol": symbol,
                "expiration": _ymd(expiration),
                "strike": _fmt_strike(strike),
                "right": _fmt_right(right),
                "start_date": _ymd(start_date),
                "end_date": _ymd(end_date),
            },
        )

    def option_greeks_eod(
        self,
        symbol: str,
        expiration: date,
        strike: float,
        right: str,
        start_date: date,
        end_date: date,
    ) -> pd.DataFrame:
        """EOD greeks for one contract over a date range.

        Endpoint: ``GET /v3/option/history/greeks/eod``.
        """
        return self._get_csv(
            "/v3/option/history/greeks/eod",
            {
                "symbol": symbol,
                "expiration": _ymd(expiration),
                "strike": _fmt_strike(strike),
                "right": _fmt_right(right),
                "start_date": _ymd(start_date),
                "end_date": _ymd(end_date),
            },
        )

    # ------------------------------------------------------------------
    # History — intraday (PRIMARY: greeks/all bulk fetcher)
    # ------------------------------------------------------------------

    def option_greeks_all(
        self,
        symbol: str,
        expiration: date,
        date_: date,
        interval: str = "1h",
    ) -> pd.DataFrame:
        """Bulk intraday greeks panel: every strike × every bar × every greek.

        Endpoint: ``GET /v3/option/history/greeks/all``.

        Returns a CSV with columns including
        ``symbol, expiration, strike, right, timestamp, bid, ask,
        delta, gamma, theta, vega, rho, vanna, charm, vomma, speed,
        zomma, color, ultima, implied_vol, underlying_price, ...``.
        Empty body → empty DataFrame.

        ``interval`` must be one of ``1m`` / ``5m`` / ``10m`` / ``1h``.
        """
        _validate_interval(interval)
        return self._get_csv(
            "/v3/option/history/greeks/all",
            {
                "symbol": symbol,
                "expiration": _ymd(expiration),
                "date": _ymd(date_),
                "interval": interval,
            },
        )

    def option_intraday_quote(
        self,
        symbol: str,
        expiration: date,
        strike: float,
        right: str,
        date_: date,
        interval: str = "1m",
    ) -> pd.DataFrame:
        """Per-strike intraday NBBO (fallback). ``GET /v3/option/history/quote``."""
        _validate_interval(interval)
        return self._get_csv(
            "/v3/option/history/quote",
            {
                "symbol": symbol,
                "expiration": _ymd(expiration),
                "strike": _fmt_strike(strike),
                "right": _fmt_right(right),
                "date": _ymd(date_),
                "interval": interval,
            },
        )

    def option_intraday_ohlc(
        self,
        symbol: str,
        expiration: date,
        strike: float,
        right: str,
        date_: date,
        interval: str = "1m",
    ) -> pd.DataFrame:
        """Per-strike intraday OHLC + vwap. ``GET /v3/option/history/ohlc``."""
        _validate_interval(interval)
        return self._get_csv(
            "/v3/option/history/ohlc",
            {
                "symbol": symbol,
                "expiration": _ymd(expiration),
                "strike": _fmt_strike(strike),
                "right": _fmt_right(right),
                "date": _ymd(date_),
                "interval": interval,
            },
        )

    def option_trade(
        self,
        symbol: str,
        expiration: date,
        strike: float,
        right: str,
        date_: date,
    ) -> pd.DataFrame:
        """Per-strike trade prints (no interval). ``GET /v3/option/history/trade``."""
        return self._get_csv(
            "/v3/option/history/trade",
            {
                "symbol": symbol,
                "expiration": _ymd(expiration),
                "strike": _fmt_strike(strike),
                "right": _fmt_right(right),
                "date": _ymd(date_),
            },
        )

    def option_open_interest(
        self,
        symbol: str,
        expiration: date,
        strike: float,
        right: str,
        start_date: date,
        end_date: date,
    ) -> pd.DataFrame:
        """Daily OI for one contract. ``GET /v3/option/history/open_interest``."""
        return self._get_csv(
            "/v3/option/history/open_interest",
            {
                "symbol": symbol,
                "expiration": _ymd(expiration),
                "strike": _fmt_strike(strike),
                "right": _fmt_right(right),
                "start_date": _ymd(start_date),
                "end_date": _ymd(end_date),
            },
        )


def _validate_interval(interval: str) -> None:
    if interval not in ("1m", "5m", "10m", "1h"):
        raise ValueError(
            f"interval must be one of 1m / 5m / 10m / 1h, got {interval!r}"
        )


__all__ = [
    "RetryError",
    "THETADATA_V3_BASE_URL",
    "THETADATA_V3_MAX_CONCURRENCY",
    "THETADATA_V3_MAX_RETRIES",
    "THETADATA_V3_TIMEOUT_S",
    "ThetaDataClient",
    "ThetaDataError",
    "ThetaDataPermissionError",
    "ThetaDataRefactorError",
    "ThetaDataSessionError",
]
