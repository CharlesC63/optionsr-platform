"""MassiveAdapter — research-only historical data via Massive REST API.

Equity OHLC and reference data only; options data continues to come from
ThetaData. The live trading path never touches Massive.

Auth: ``MASSIVE_API_KEY`` environment variable (or constructor argument).
Rate limit: free-tier accounts are capped at 5 requests/minute; the adapter
enforces this client-side via a token-bucket so callers do not have to.
Pagination: the API returns ``next_url`` on continuation; the adapter
follows it until the response is fully drained.

Cache: when an ``S3CacheReader`` (or compatible object exposing
``read_parquet`` / ``write_parquet``) is supplied, completed responses are
written to and read back from the unified ``data-cache/v1/`` prefix.
"""

from __future__ import annotations

import asyncio
import logging
import os
import time
from collections.abc import Iterable
from dataclasses import dataclass
from typing import Any, ClassVar

import httpx
import pandas as pd

logger = logging.getLogger(__name__)


class MassiveError(RuntimeError):
    """Generic Massive adapter error."""


class MassiveAuthError(MassiveError):
    """Raised when no API key is available or the server rejects it."""


class MassiveRateLimitExhausted(MassiveError):  # noqa: N818 — preserves "Exhausted" name
    """Raised when retries against 429 responses are still exhausted."""


@dataclass(frozen=True)
class _BarRow:
    """Normalized row produced by ``get_bars``."""

    timestamp: pd.Timestamp
    open: float
    high: float
    low: float
    close: float
    volume: int


class _RateLimiter:
    """Token-bucket limiter sized for the free tier (5 req/min).

    Callers ``await acquire()`` before issuing a request; the limiter
    blocks until a token is available.
    """

    def __init__(self, max_per_minute: int) -> None:
        self._max = max_per_minute
        self._window = 60.0
        self._timestamps: list[float] = []
        self._lock = asyncio.Lock()

    async def acquire(self) -> None:
        async with self._lock:
            now = time.monotonic()
            cutoff = now - self._window
            self._timestamps = [t for t in self._timestamps if t > cutoff]
            if len(self._timestamps) >= self._max:
                wait = self._window - (now - self._timestamps[0])
                if wait > 0:
                    await asyncio.sleep(wait)
                now = time.monotonic()
                cutoff = now - self._window
                self._timestamps = [t for t in self._timestamps if t > cutoff]
            self._timestamps.append(now)


class MassiveAdapter:
    """REST client for Massive equity OHLC and reference data.

    Construction is cheap. The underlying ``httpx.AsyncClient`` is created
    lazily on first request and closed via ``aclose()``.
    """

    DEFAULT_BASE_URL = "https://api.massive.com"
    DEFAULT_TIMEOUT = 30.0
    DEFAULT_MAX_PER_MINUTE = 5
    DEFAULT_MAX_RETRIES = 4
    BACKOFF_BASE = 0.5

    _MULTIPLIER_TIMESPAN: ClassVar[dict[str, tuple[int, str]]] = {
        "1min": (1, "minute"),
        "5min": (5, "minute"),
        "15min": (15, "minute"),
        "30min": (30, "minute"),
        "1h": (1, "hour"),
        "1d": (1, "day"),
        "1day": (1, "day"),
        "daily": (1, "day"),
    }

    def __init__(
        self,
        api_key: str | None = None,
        base_url: str = DEFAULT_BASE_URL,
        timeout: float = DEFAULT_TIMEOUT,
        max_per_minute: int = DEFAULT_MAX_PER_MINUTE,
        cache: Any | None = None,
    ) -> None:
        resolved = api_key if api_key is not None else os.environ.get("MASSIVE_API_KEY")
        if not resolved:
            raise MassiveAuthError(
                "MassiveAdapter requires an API key. Pass api_key=... or set "
                "MASSIVE_API_KEY in the environment."
            )
        self._api_key = resolved
        self._base_url = base_url.rstrip("/")
        self._timeout = httpx.Timeout(timeout, connect=5.0)
        self._client: httpx.AsyncClient | None = None
        self._limiter = _RateLimiter(max_per_minute)
        self._cache = cache

    async def __aenter__(self) -> MassiveAdapter:
        self._ensure_client()
        return self

    async def __aexit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        await self.aclose()

    async def aclose(self) -> None:
        if self._client is not None:
            await self._client.aclose()
            self._client = None

    def _ensure_client(self) -> httpx.AsyncClient:
        if self._client is None:
            self._client = httpx.AsyncClient(
                base_url=self._base_url,
                timeout=self._timeout,
                headers={"Authorization": f"Bearer {self._api_key}"},
            )
        return self._client

    @staticmethod
    def _parse_bar_size(bar_size: str) -> tuple[int, str]:
        key = bar_size.strip().lower()
        if key not in MassiveAdapter._MULTIPLIER_TIMESPAN:
            raise ValueError(
                f"Unsupported bar_size {bar_size!r}. Supported: "
                f"{sorted(MassiveAdapter._MULTIPLIER_TIMESPAN)}"
            )
        return MassiveAdapter._MULTIPLIER_TIMESPAN[key]

    @staticmethod
    def _date_str(ts: pd.Timestamp) -> str:
        return str(pd.Timestamp(ts).strftime("%Y-%m-%d"))

    async def _request_json(
        self, path: str, params: dict[str, Any] | None = None
    ) -> dict[str, Any]:
        client = self._ensure_client()
        delay = self.BACKOFF_BASE
        last_status: int | None = None
        last_body: str = ""
        for attempt in range(1, self.DEFAULT_MAX_RETRIES + 1):
            await self._limiter.acquire()
            try:
                response = await client.get(path, params=params)
            except httpx.HTTPError as exc:
                logger.warning("Massive transport error (attempt %s): %s", attempt, exc)
                if attempt < self.DEFAULT_MAX_RETRIES:
                    await asyncio.sleep(delay)
                    delay *= 2
                    continue
                raise MassiveError(f"transport failure after retries: {exc}") from exc
            last_status = response.status_code
            if response.status_code == 200:
                payload = response.json()
                if not isinstance(payload, dict):
                    raise MassiveError(f"unexpected non-object response from {path}")
                return payload
            last_body = response.text[:500]
            if response.status_code in (401, 403):
                raise MassiveAuthError(f"{response.status_code} from {path}: {last_body}")
            if response.status_code == 429 or 500 <= response.status_code < 600:
                logger.warning("Massive %s on %s (attempt %s)", response.status_code, path, attempt)
                if attempt < self.DEFAULT_MAX_RETRIES:
                    await asyncio.sleep(delay)
                    delay *= 2
                    continue
            raise MassiveError(f"{response.status_code} from {path}: {last_body}")
        raise MassiveRateLimitExhausted(
            f"retry budget exhausted on {path}: last_status={last_status} body={last_body}"
        )

    async def _paginate(self, path: str, params: dict[str, Any]) -> list[dict[str, Any]]:
        rows: list[dict[str, Any]] = []
        next_url: str | None = path
        next_params: dict[str, Any] | None = params
        while next_url:
            payload = await self._request_json(next_url, next_params)
            results = payload.get("results")
            if isinstance(results, list):
                rows.extend(r for r in results if isinstance(r, dict))
            cont = payload.get("next_url")
            if isinstance(cont, str) and cont:
                if cont.startswith("http"):
                    next_url = (
                        cont[len(self._base_url) :] if cont.startswith(self._base_url) else cont
                    )
                else:
                    next_url = cont
                next_params = None
            else:
                next_url = None
        return rows

    async def get_bars_async(
        self,
        symbol: str,
        start: pd.Timestamp,
        end: pd.Timestamp,
        bar_size: str,
    ) -> pd.DataFrame:
        """Async equity OHLCV bars normalized to a DataFrame.

        Cache hit returns the cached frame without an HTTP call. Cache
        misses pull from the API, normalize, and (if configured) write
        back to the cache.
        """
        multiplier, timespan = self._parse_bar_size(bar_size)
        start_str = self._date_str(start)
        end_str = self._date_str(end)
        cache_key = self._bars_cache_key(symbol, start_str, end_str, bar_size)

        if self._cache is not None:
            cached = self._cache_read(cache_key)
            if cached is not None:
                return cached

        path = (
            f"/v2/aggs/ticker/{symbol.upper()}/range/{multiplier}/{timespan}/{start_str}/{end_str}"
        )
        params = {"adjusted": "true", "sort": "asc", "limit": 50000}
        rows = await self._paginate(path, params)
        df = self._normalize_bars(rows)

        if self._cache is not None and not df.empty:
            self._cache_write(cache_key, df)
        return df

    def get_bars(
        self,
        symbol: str,
        start: pd.Timestamp,
        end: pd.Timestamp,
        bar_size: str,
    ) -> pd.DataFrame:
        """Synchronous convenience wrapper around ``get_bars_async``."""
        return asyncio.run(self.get_bars_async(symbol, start, end, bar_size))

    @staticmethod
    def _normalize_bars(rows: Iterable[dict[str, Any]]) -> pd.DataFrame:
        records: list[dict[str, Any]] = []
        for r in rows:
            ts_ms = r.get("t")
            if ts_ms is None:
                continue
            records.append(
                {
                    "timestamp": pd.Timestamp(int(ts_ms), unit="ms", tz="UTC"),
                    "open": float(r.get("o", 0.0)),
                    "high": float(r.get("h", 0.0)),
                    "low": float(r.get("l", 0.0)),
                    "close": float(r.get("c", 0.0)),
                    "volume": int(r.get("v", 0)),
                }
            )
        if not records:
            return pd.DataFrame(columns=["timestamp", "open", "high", "low", "close", "volume"])
        return pd.DataFrame.from_records(records)

    async def get_ticker_details_async(self, symbol: str) -> dict[str, Any]:
        """Reference data for a ticker (name, exchange, market cap, etc.)."""
        path = f"/v3/reference/tickers/{symbol.upper()}"
        payload = await self._request_json(path)
        results = payload.get("results")
        if isinstance(results, dict):
            return results
        if isinstance(results, list) and results:
            first = results[0]
            if isinstance(first, dict):
                return first
        return {}

    def get_ticker_details(self, symbol: str) -> dict[str, Any]:
        """Synchronous convenience wrapper around ``get_ticker_details_async``."""
        return asyncio.run(self.get_ticker_details_async(symbol))

    def get_chain(
        self,
        symbol: str,
        as_of: pd.Timestamp,
        expiries: list[str] | None = None,
    ) -> pd.DataFrame:
        """Options chains are intentionally not served from Massive.

        OptionsR sources options data from ThetaData. Massive is the
        equity bars adapter only.
        """
        raise NotImplementedError(
            "MassiveAdapter does not serve options chains. Use ThetaDataAdapter "
            "for options; Massive covers equity OHLC and reference data only."
        )

    @staticmethod
    def _bars_cache_key(symbol: str, start: str, end: str, bar_size: str) -> str:
        bar_token = bar_size.strip().lower().replace("/", "_")
        return f"bars/{symbol.upper()}/{bar_token}/{start}_{end}"

    def _cache_read(self, key: str) -> pd.DataFrame | None:
        cache = self._cache
        if cache is None:
            return None
        try:
            df = cache.read_bars(provider="massive", key=key)
        except Exception as exc:  # pragma: no cover — defensive
            logger.warning("massive cache read failed for %s: %s", key, exc)
            return None
        if df is None or (hasattr(df, "empty") and df.empty):
            return None
        return df

    def _cache_write(self, key: str, df: pd.DataFrame) -> None:
        cache = self._cache
        if cache is None:
            return
        try:
            cache.write_bars(provider="massive", key=key, df=df)
        except Exception as exc:  # pragma: no cover — defensive
            logger.warning("massive cache write failed for %s: %s", key, exc)


__all__ = [
    "MassiveAdapter",
    "MassiveAuthError",
    "MassiveError",
    "MassiveRateLimitExhausted",
]
