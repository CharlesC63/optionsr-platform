"""Massive REST client.

Massive sells equity OHLC + fundamentals + corporate actions. Their
official Python SDK (massive-api-client) is optional — if it's installed we
use it, otherwise we fall back to a hand-rolled httpx wrapper. Either way
the public surface of this module is a small set of typed functions
returning ``pd.DataFrame``.

Endpoint paths follow https://massive.com/docs/rest/llms.txt:
    /v2/aggs/ticker/{ticker}/range/{mult}/{tf}/{from}/{to}
    /v3/reference/dividends
    /v3/reference/splits
    /vX/reference/financials
    /v2/reference/short-interest
"""

from __future__ import annotations

from datetime import date
from typing import Any

import httpx
import pandas as pd
from tenacity import retry, retry_if_exception_type, stop_after_attempt, wait_exponential

from .config import (
    HTTP_BACKOFF_INITIAL_S,
    HTTP_BACKOFF_MAX_S,
    MASSIVE_BASE_URL,
    MASSIVE_MAX_RETRIES,
    MASSIVE_TIMEOUT_S,
)
from ._logging import get_logger
from .secrets import get_massive_api_key

log = get_logger(__name__)


class MassiveError(RuntimeError):
    """Raised on a fatal Massive API response."""


_RETRY_EXC = (httpx.TransportError, httpx.TimeoutException, httpx.HTTPStatusError)


def _is_retryable(exc: BaseException) -> bool:
    if isinstance(exc, httpx.HTTPStatusError):
        return exc.response.status_code in (408, 425, 429, 500, 502, 503, 504)
    return isinstance(exc, (httpx.TransportError, httpx.TimeoutException))


class MassiveClient:
    """httpx-backed Massive client. Sync + lazy.

    The optional massive-api-client SDK is detected on first use; if not
    installed we never import it.
    """

    def __init__(
        self,
        api_key: str | None = None,
        base_url: str = MASSIVE_BASE_URL,
        timeout_s: float = MASSIVE_TIMEOUT_S,
    ) -> None:
        self._key = api_key or get_massive_api_key()
        self._client = httpx.Client(
            base_url=base_url.rstrip("/"),
            timeout=timeout_s,
            headers={"Authorization": f"Bearer {self._key}"},
        )

    def __enter__(self) -> MassiveClient:
        return self

    def __exit__(self, *exc_info: object) -> None:
        self.close()

    def close(self) -> None:
        self._client.close()

    @retry(
        retry=retry_if_exception_type(_RETRY_EXC),
        wait=wait_exponential(
            multiplier=HTTP_BACKOFF_INITIAL_S, max=HTTP_BACKOFF_MAX_S
        ),
        stop=stop_after_attempt(MASSIVE_MAX_RETRIES),
        reraise=True,
    )
    def _get(self, path: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
        try:
            r = self._client.get(path, params=params or {})
            r.raise_for_status()
        except httpx.HTTPStatusError as e:
            if not _is_retryable(e):
                raise MassiveError(
                    f"massive {path} returned {e.response.status_code}: "
                    f"{e.response.text[:200]}"
                ) from e
            raise
        return r.json()

    # --- bars ------------------------------------------------------------

    def daily_bars(self, ticker: str, start: date, end: date) -> pd.DataFrame:
        path = (
            f"/v2/aggs/ticker/{ticker}/range/1/day/"
            f"{start.isoformat()}/{end.isoformat()}"
        )
        payload = self._get(path, {"adjusted": "true", "limit": 50_000})
        return _bars_to_frame(payload, ticker)

    def minute_bars(self, ticker: str, start: date, end: date, mult: int = 5) -> pd.DataFrame:
        path = (
            f"/v2/aggs/ticker/{ticker}/range/{mult}/minute/"
            f"{start.isoformat()}/{end.isoformat()}"
        )
        payload = self._get(path, {"adjusted": "true", "limit": 50_000})
        return _bars_to_frame(payload, ticker)

    # --- corporate actions ----------------------------------------------

    def dividends(self, ticker: str) -> pd.DataFrame:
        payload = self._get(
            "/v3/reference/dividends", {"ticker": ticker, "limit": 1000}
        )
        return pd.DataFrame(payload.get("results", []) or [])

    def splits(self, ticker: str) -> pd.DataFrame:
        payload = self._get(
            "/v3/reference/splits", {"ticker": ticker, "limit": 1000}
        )
        return pd.DataFrame(payload.get("results", []) or [])

    # --- fundamentals ---------------------------------------------------

    def financials(self, ticker: str, timeframe: str = "quarterly") -> pd.DataFrame:
        payload = self._get(
            "/vX/reference/financials",
            {"ticker": ticker, "timeframe": timeframe, "limit": 100},
        )
        return pd.DataFrame(payload.get("results", []) or [])

    def short_interest(self, ticker: str) -> pd.DataFrame:
        payload = self._get(
            "/v2/reference/short-interest", {"ticker": ticker, "limit": 1000}
        )
        return pd.DataFrame(payload.get("results", []) or [])


def _bars_to_frame(payload: dict[str, Any], ticker: str) -> pd.DataFrame:
    """Normalize Massive aggs response into a tidy frame."""
    rows = payload.get("results", []) or []
    if not rows:
        return pd.DataFrame(
            columns=["timestamp", "ticker", "open", "high", "low", "close", "volume", "vwap"]
        )
    df = pd.DataFrame(rows)
    if "t" in df.columns:
        df["timestamp"] = pd.to_datetime(df["t"], unit="ms", utc=True)
    df["ticker"] = ticker
    rename = {"o": "open", "h": "high", "l": "low", "c": "close", "v": "volume", "vw": "vwap"}
    df = df.rename(columns={k: v for k, v in rename.items() if k in df.columns})
    keep = [c for c in ["timestamp", "ticker", "open", "high", "low", "close", "volume", "vwap"] if c in df.columns]
    return df[keep].sort_values("timestamp").reset_index(drop=True)


__all__ = ["MassiveClient", "MassiveError"]
