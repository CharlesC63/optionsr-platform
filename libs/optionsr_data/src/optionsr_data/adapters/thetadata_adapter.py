"""
ThetaDataAdapter — production starter for OptionsR.

Drop this file at:
    libs/optionsr_data/adapters/thetadata_adapter.py

This is the only path through which OptionsR sleeves and research code
should hit ThetaData. No sleeve should issue raw HTTP calls; route
everything through this adapter so retries, rate-limits, tier checks,
and schema validation stay in one place.

Server contract (verified against probe3 on 2026-05-02):
- Base URL: http://127.0.0.1:25503/v3
- Default response format on the wire: text/csv. The adapter requests
  ?format=json because JSON works on the live server (200 OK) and avoids
  the pandas-CSV round-trip.
- Concurrency: 8 in-flight requests on Charles's bundle (Option PRO).
  The Terminal log reports this on startup.
- Bundle assumed at runtime: STOCK.FREE, OPTION.PRO, INDEX.FREE, RATE.FREE.

Parameter formats:
- symbol: string (replaces deprecated v2 `root` which now returns 410).
- expiration: "YYYYMMDD" int or "YYYY-MM-DD" string; "*" for the full
  chain (use stream_chain_quotes for those — large payloads).
- strike: decimal dollars formatted as "{:.3f}" (e.g. "220.000").
- right: "call" or "put" (lowercase). Responses come back UPPERCASE.
- start_date / end_date / date: "YYYYMMDD" int.
- interval: duration string ("1m", "5m", "10m", "15m", "30m", "1h",
  or "tick" / "1s" for high-resolution single-day requests).
"""

from __future__ import annotations

import asyncio
import io
import logging
import random
import time
from collections.abc import Iterable
from dataclasses import dataclass
from typing import Any, Literal

import httpx
import pandas as pd

logger = logging.getLogger(__name__)

Right = Literal["call", "put"]
Interval = Literal[
    "tick",
    "10ms",
    "100ms",
    "500ms",
    "1s",
    "5s",
    "10s",
    "15s",
    "30s",
    "1m",
    "5m",
    "10m",
    "15m",
    "30m",
    "1h",
]
RateType = Literal[
    "sofr",
    "treasury_m1",
    "treasury_m3",
    "treasury_m6",
    "treasury_y1",
    "treasury_y2",
    "treasury_y3",
    "treasury_y5",
    "treasury_y7",
    "treasury_y10",
    "treasury_y20",
    "treasury_y30",
]
GreekOrder = Literal["first_order", "second_order", "third_order", "all", "implied_volatility"]


# ---------------------------------------------------------------------------
# Errors
# ---------------------------------------------------------------------------


class ThetaDataError(RuntimeError):
    """Generic adapter error."""


class ThetaDataSubscriptionError(ThetaDataError):
    """Raised when the live server returns 403 because of a tier mismatch."""


class ThetaDataDeprecatedParamError(ThetaDataError):
    """Raised when the server returns 410 (v2 parameter name still in use)."""


class ThetaDataNoDataError(ThetaDataError):
    """Raised on HTTP 472 'No data found' for the given query."""


# ---------------------------------------------------------------------------
# Row schemas — kept as plain dataclasses to avoid a hard pydantic dep
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class StockEODRow:
    """Single row from /v3/stock/history/eod (16 fields, no symbol)."""

    created: str
    last_trade: str
    open: float
    high: float
    low: float
    close: float
    volume: int
    count: int
    bid_size: int
    bid_exchange: int
    bid: float
    bid_condition: int
    ask_size: int
    ask_exchange: int
    ask: float
    ask_condition: int


@dataclass(frozen=True)
class OptionEODRow:
    """Single row from /v3/option/history/eod (20 fields)."""

    symbol: str
    expiration: str
    strike: float
    right: str
    created: str
    last_trade: str
    open: float
    high: float
    low: float
    close: float
    volume: int
    count: int
    bid_size: int
    bid_exchange: int
    bid: float
    bid_condition: int
    ask_size: int
    ask_exchange: int
    ask: float
    ask_condition: int


@dataclass(frozen=True)
class OptionQuoteRow:
    """Single row from /v3/option/history/quote (13 fields)."""

    symbol: str
    expiration: str
    strike: float
    right: str
    timestamp: str
    bid_size: int
    bid_exchange: int
    bid: float
    bid_condition: int
    ask_size: int
    ask_exchange: int
    ask: float
    ask_condition: int


@dataclass(frozen=True)
class OptionOHLCRow:
    """Single row from /v3/option/history/ohlc (12 fields)."""

    symbol: str
    expiration: str
    strike: float
    right: str
    timestamp: str
    open: float
    high: float
    low: float
    close: float
    volume: int
    count: int
    vwap: float


@dataclass(frozen=True)
class OptionTradeRow:
    """Single row from /v3/option/history/trade (14 fields)."""

    symbol: str
    expiration: str
    strike: float
    right: str
    timestamp: str
    sequence: int
    ext_condition1: int
    ext_condition2: int
    ext_condition3: int
    ext_condition4: int
    condition: int
    size: int
    exchange: int
    price: float


@dataclass(frozen=True)
class OptionOpenInterestRow:
    """Single row from /v3/option/history/open_interest (6 fields)."""

    symbol: str
    expiration: str
    strike: float
    right: str
    timestamp: str
    open_interest: int


@dataclass(frozen=True)
class GreeksFirstOrderRow:
    """Single row from /v3/option/history/greeks/first_order (17 fields)."""

    symbol: str
    expiration: str
    strike: float
    right: str
    timestamp: str
    bid: float
    ask: float
    delta: float
    theta: float
    vega: float
    rho: float
    epsilon: float
    lambda_: float  # 'lambda' is reserved in Python; rename on parse
    implied_vol: float
    iv_error: float
    underlying_timestamp: str
    underlying_price: float


@dataclass(frozen=True)
class GreeksEODRow:
    """Single row from /v3/option/history/greeks/eod (44 fields).

    Carries every Greek the server computes: 1st order (delta, theta,
    vega, rho, epsilon, lambda), 2nd order (gamma, vanna, charm, vomma,
    veta, vera), 3rd order (speed, zomma, color, ultima), plus dual
    delta/gamma, d1/d2 from Black-Scholes, IV with error estimate, and
    the underlying anchor price used in the calculation.
    """

    symbol: str
    expiration: str
    strike: float
    right: str
    timestamp: str
    open: float
    high: float
    low: float
    close: float
    volume: int
    count: int
    bid_size: int
    bid_exchange: int
    bid: float
    bid_condition: int
    ask_size: int
    ask_exchange: int
    ask: float
    ask_condition: int
    delta: float
    theta: float
    vega: float
    rho: float
    epsilon: float
    lambda_: float  # renamed from 'lambda' on parse
    gamma: float
    vanna: float
    charm: float
    vomma: float
    veta: float
    vera: float
    speed: float
    zomma: float
    color: float
    ultima: float
    d1: float
    d2: float
    dual_delta: float
    dual_gamma: float
    implied_vol: float
    iv_error: float
    underlying_timestamp: str
    underlying_price: float


# ---------------------------------------------------------------------------
# Adapter
# ---------------------------------------------------------------------------


class ThetaDataAdapter:
    """Adapter around ThetaData v3 REST.

    Construction is cheap; share one instance across a sleeve. The
    underlying httpx clients are lazily created and closed via
    ``close()`` / ``aclose()`` or use as a context manager.

    The default request format is JSON (``?format=json``) so callers get
    a list of dicts they can feed straight into ``pd.DataFrame`` or
    ``polars.DataFrame``. CSV is available via ``get_csv``.
    """

    DEFAULT_BASE_URL = "http://127.0.0.1:25503/v3"
    DEFAULT_TIMEOUT = 30.0
    STREAM_TIMEOUT = 300.0  # bulk expiration=* responses can be enormous
    MAX_CONCURRENT = 8  # Theta Terminal log on PRO: "Max concurrent requests: 8"
    MAX_RETRIES = 4
    BACKOFF_BASE = 0.4  # seconds

    def __init__(
        self,
        base_url: str = DEFAULT_BASE_URL,
        timeout: float = DEFAULT_TIMEOUT,
        max_concurrent: int = MAX_CONCURRENT,
    ) -> None:
        self._base_url = base_url.rstrip("/")
        self._timeout = httpx.Timeout(timeout, connect=5.0)
        self._max_concurrent = max_concurrent
        self._client: httpx.Client | None = None
        self._async_client: httpx.AsyncClient | None = None
        self._semaphore: asyncio.Semaphore | None = None

    # ------------------------------------------------------------------
    # Lifecycle
    # ------------------------------------------------------------------

    def __enter__(self) -> ThetaDataAdapter:
        self._client = httpx.Client(timeout=self._timeout)
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        self.close()

    def close(self) -> None:
        if self._client is not None:
            self._client.close()
            self._client = None

    async def aclose(self) -> None:
        if self._async_client is not None:
            await self._async_client.aclose()
            self._async_client = None

    def _sync_client(self) -> httpx.Client:
        if self._client is None:
            self._client = httpx.Client(timeout=self._timeout)
        return self._client

    def _async_resources(self) -> tuple[httpx.AsyncClient, asyncio.Semaphore]:
        if self._async_client is None:
            self._async_client = httpx.AsyncClient(timeout=self._timeout)
        if self._semaphore is None:
            self._semaphore = asyncio.Semaphore(self._max_concurrent)
        return self._async_client, self._semaphore

    # ------------------------------------------------------------------
    # Encoding helpers
    # ------------------------------------------------------------------

    @staticmethod
    def format_strike(strike: float) -> str:
        """Format a strike as the v3 server expects: 3-decimal dollars."""
        return f"{float(strike):.3f}"

    @staticmethod
    def _validate_right(right: str) -> Right:
        if right not in ("call", "put"):
            raise ValueError(f"right must be 'call' or 'put' (lowercase). Got {right!r}.")
        return right  # type: ignore[return-value]

    def _raise_for_status(self, response: httpx.Response) -> None:
        if response.status_code == 200:
            return
        body = response.text[:500]
        if response.status_code == 403:
            raise ThetaDataSubscriptionError(
                f"403 from {response.url}: subscription tier insufficient. {body}"
            )
        if response.status_code == 410:
            raise ThetaDataDeprecatedParamError(
                f"410 from {response.url}: deprecated v2 param. "
                f"Replace 'root' with 'symbol' and 'ivl' with 'interval'. {body}"
            )
        if response.status_code == 472:
            raise ThetaDataNoDataError(
                f"472 from {response.url}: no data for query. "
                f"For snapshot endpoints, the contract may be expired or pre-open. {body}"
            )
        raise ThetaDataError(f"{response.status_code} from {response.url}: {body}")

    # ------------------------------------------------------------------
    # Core request helpers
    # ------------------------------------------------------------------

    def _get(self, path: str, params: dict[str, Any]) -> list[dict]:
        """Synchronous JSON GET with retry-with-backoff. Returns list of rows."""
        merged = dict(params, format="json")
        url = f"{self._base_url}{path}"
        client = self._sync_client()
        delay = self.BACKOFF_BASE
        last_exc: Exception | None = None
        for attempt in range(1, self.MAX_RETRIES + 1):
            try:
                response = client.get(url, params=merged)
            except httpx.HTTPError as exc:
                last_exc = exc
                logger.warning("ThetaData transport error (attempt %s): %s", attempt, exc)
            else:
                if response.status_code in (429, 503):
                    logger.warning(
                        "ThetaData %s on %s (attempt %s)", response.status_code, path, attempt
                    )
                else:
                    self._raise_for_status(response)
                    return self._unwrap_json(response.json())
            if attempt < self.MAX_RETRIES:
                time.sleep(delay + random.uniform(0, delay / 2))
                delay *= 2
        if last_exc is not None:
            raise ThetaDataError(f"transport failure after retries: {last_exc}")
        raise ThetaDataError(f"retry budget exhausted on {path}")

    async def _aget(self, path: str, params: dict[str, Any]) -> list[dict]:
        """Async JSON GET with retry-with-backoff and concurrency cap."""
        merged = dict(params, format="json")
        url = f"{self._base_url}{path}"
        client, sem = self._async_resources()
        delay = self.BACKOFF_BASE
        last_exc: Exception | None = None
        for attempt in range(1, self.MAX_RETRIES + 1):
            try:
                async with sem:
                    response = await client.get(url, params=merged)
            except httpx.HTTPError as exc:
                last_exc = exc
                logger.warning("ThetaData transport error (attempt %s): %s", attempt, exc)
            else:
                if response.status_code in (429, 503):
                    logger.warning(
                        "ThetaData %s on %s (attempt %s)", response.status_code, path, attempt
                    )
                else:
                    self._raise_for_status(response)
                    return self._unwrap_json(response.json())
            if attempt < self.MAX_RETRIES:
                await asyncio.sleep(delay + random.uniform(0, delay / 2))
                delay *= 2
        if last_exc is not None:
            raise ThetaDataError(f"transport failure after retries: {last_exc}")
        raise ThetaDataError(f"retry budget exhausted on {path}")

    @staticmethod
    def _unwrap_json(payload: Any) -> list[dict]:
        """Flatten Theta's `{"response": [{contract, data}, ...]}` shape.

        Non-contract endpoints (lists, calendar, stock) return a flat
        list of dicts. Contract endpoints wrap each contract's bars in a
        `data` array next to a `contract` block; we merge the contract
        identifiers into each row so downstream code sees one record per
        bar.
        """
        if isinstance(payload, list):
            return payload
        if isinstance(payload, dict) and "response" in payload:
            response = payload["response"]
            if not isinstance(response, list):
                return []
            flat: list[dict] = []
            for entry in response:
                if isinstance(entry, dict) and "contract" in entry and "data" in entry:
                    contract = entry["contract"]
                    for row in entry["data"]:
                        flat.append({**contract, **row})
                else:
                    flat.append(entry)
            return flat
        return []

    def get_csv(self, path: str, params: dict[str, Any]) -> pd.DataFrame:
        """Escape hatch: fetch raw CSV and return a DataFrame.

        Useful when a caller wants the verbatim wire format or needs a
        column order guarantee. Most adapter methods use JSON internally.
        """
        url = f"{self._base_url}{path}"
        client = self._sync_client()
        response = client.get(url, params=params)
        self._raise_for_status(response)
        return pd.read_csv(io.StringIO(response.text))

    # ------------------------------------------------------------------
    # System / health
    # ------------------------------------------------------------------

    def heartbeat(self) -> bool:
        """Return True if /calendar/today responds 200.

        There is no /v3/system/status endpoint; /calendar/today is the
        cheapest FREE-tier alive-check.
        """
        try:
            self._get("/calendar/today", {})
            return True
        except ThetaDataError:
            return False

    # ------------------------------------------------------------------
    # Option list endpoints
    # ------------------------------------------------------------------

    def list_option_chain(self, symbol: str) -> list[dict]:
        """All expirations available for an underlying.

        Endpoint: /option/list/expirations (FREE tier).
        Verified against AAPL: returns full chain back to 2012-06-01.
        """
        return self._get("/option/list/expirations", {"symbol": symbol})

    def list_option_strikes(self, symbol: str, expiration: int | str) -> list[dict]:
        """All strikes for a symbol+expiration.

        Endpoint: /option/list/strikes (FREE tier).
        Response rows: {"symbol": str, "strike": float}.
        """
        return self._get(
            "/option/list/strikes",
            {"symbol": symbol, "expiration": expiration},
        )

    # ------------------------------------------------------------------
    # Option history endpoints
    # ------------------------------------------------------------------

    def get_option_eod(
        self,
        symbol: str,
        expiration: int | str,
        start_date: int,
        end_date: int,
        strike: float | None = None,
        right: Right | None = None,
    ) -> list[dict]:
        """End-of-day OHLCV + last-NBBO bars for option contracts.

        Endpoint: /option/history/eod (FREE tier on options).
        Pass ``expiration="*"`` to fetch the entire chain for the date
        range. For very large queries prefer ``stream_chain_eod`` to
        avoid loading the response into memory.
        """
        params: dict[str, Any] = {
            "symbol": symbol,
            "expiration": expiration,
            "start_date": start_date,
            "end_date": end_date,
        }
        if strike is not None:
            params["strike"] = self.format_strike(strike)
        if right is not None:
            params["right"] = self._validate_right(right)
        return self._get("/option/history/eod", params)

    def get_option_quotes(
        self,
        symbol: str,
        expiration: int | str,
        strike: float,
        right: Right,
        date: int,
        interval: Interval = "1m",
    ) -> list[dict]:
        """NBBO quote history for a single contract on a single day.

        Endpoint: /option/history/quote (VALUE tier; available on PRO).
        Sub-1-minute intervals are restricted to single-day requests.
        """
        params = {
            "symbol": symbol,
            "expiration": expiration,
            "strike": self.format_strike(strike),
            "right": self._validate_right(right),
            "date": date,
            "interval": interval,
        }
        return self._get("/option/history/quote", params)

    def get_option_quotes_multiday(
        self,
        symbol: str,
        expiration: int | str,
        strike: float,
        right: Right,
        dates: Iterable[int],
        interval: Interval = "1m",
    ) -> list[dict]:
        """Concatenate NBBO history one day at a time, 8-way concurrent."""
        date_list = list(dates)

        async def _gather() -> list[dict]:
            tasks = [
                self._aget(
                    "/option/history/quote",
                    {
                        "symbol": symbol,
                        "expiration": expiration,
                        "strike": self.format_strike(strike),
                        "right": self._validate_right(right),
                        "date": d,
                        "interval": interval,
                    },
                )
                for d in date_list
            ]
            results = await asyncio.gather(*tasks, return_exceptions=True)
            flat: list[dict] = []
            for r in results:
                if isinstance(r, list):
                    flat.extend(r)
                elif isinstance(r, Exception):
                    logger.warning("ThetaData multiday subrequest failed: %s", r)
            return flat

        return asyncio.run(_gather())

    def get_option_ohlc(
        self,
        symbol: str,
        expiration: int | str,
        strike: float,
        right: Right,
        date: int,
        interval: Interval = "1m",
    ) -> list[dict]:
        """OHLCV+VWAP bars for a single contract on a single day.

        Endpoint: /option/history/ohlc (VALUE tier; available on PRO).
        """
        return self._get(
            "/option/history/ohlc",
            {
                "symbol": symbol,
                "expiration": expiration,
                "strike": self.format_strike(strike),
                "right": self._validate_right(right),
                "date": date,
                "interval": interval,
            },
        )

    def get_option_trades(
        self,
        symbol: str,
        expiration: int | str,
        strike: float,
        right: Right,
        date: int,
    ) -> list[dict]:
        """Per-trade tape for a contract on a single day.

        Endpoint: /option/history/trade (STANDARD tier; available on PRO).
        Note: this endpoint takes no ``interval`` parameter; the response
        is one row per print.
        """
        return self._get(
            "/option/history/trade",
            {
                "symbol": symbol,
                "expiration": expiration,
                "strike": self.format_strike(strike),
                "right": self._validate_right(right),
                "date": date,
            },
        )

    def get_option_open_interest(
        self,
        symbol: str,
        expiration: int | str,
        start_date: int,
        end_date: int,
        strike: float | None = None,
        right: Right | None = None,
    ) -> list[dict]:
        """Daily open interest history.

        Endpoint: /option/history/open_interest (VALUE tier; available on PRO).
        """
        params: dict[str, Any] = {
            "symbol": symbol,
            "expiration": expiration,
            "start_date": start_date,
            "end_date": end_date,
        }
        if strike is not None:
            params["strike"] = self.format_strike(strike)
        if right is not None:
            params["right"] = self._validate_right(right)
        return self._get("/option/history/open_interest", params)

    def get_option_greeks_eod(
        self,
        symbol: str,
        expiration: int | str,
        start_date: int,
        end_date: int,
        strike: float | None = None,
        right: Right | None = None,
        rate_type: RateType = "sofr",
    ) -> list[dict]:
        """EOD Greeks per contract per day — the flagship 44-column endpoint.

        Endpoint: /option/history/greeks/eod (STANDARD tier; available on PRO).
        Returns delta, theta, vega, rho, epsilon, lambda, gamma, vanna,
        charm, vomma, veta, vera, speed, zomma, color, ultima,
        dual_delta, dual_gamma, d1, d2, implied_vol, iv_error, plus the
        underlying anchor price used for the calculation.
        """
        params: dict[str, Any] = {
            "symbol": symbol,
            "expiration": expiration,
            "start_date": start_date,
            "end_date": end_date,
            "rate_type": rate_type,
        }
        if strike is not None:
            params["strike"] = self.format_strike(strike)
        if right is not None:
            params["right"] = self._validate_right(right)
        return self._get("/option/history/greeks/eod", params)

    def get_option_greeks_intraday(
        self,
        symbol: str,
        expiration: int | str,
        date: int,
        order: GreekOrder = "all",
        interval: Interval = "5m",
        strike: float | None = None,
        right: Right | None = None,
        rate_type: RateType = "sofr",
    ) -> list[dict]:
        """Intraday Greeks at the chosen interval.

        Endpoint: /option/history/greeks/{order}. PRO tier for ``all``,
        ``second_order``, ``third_order``; STANDARD for ``first_order``
        and ``implied_volatility``. Default interval ``5m`` matches the
        spec's recommendation for Greek history queries.
        """
        params: dict[str, Any] = {
            "symbol": symbol,
            "expiration": expiration,
            "date": date,
            "interval": interval,
            "rate_type": rate_type,
        }
        if strike is not None:
            params["strike"] = self.format_strike(strike)
        if right is not None:
            params["right"] = self._validate_right(right)
        return self._get(f"/option/history/greeks/{order}", params)

    def get_option_trade_greeks(
        self,
        symbol: str,
        expiration: int | str,
        date: int,
        order: GreekOrder = "all",
        strike: float | None = None,
        right: Right | None = None,
    ) -> list[dict]:
        """Trade tape annotated with Greeks at each print (PRO tier)."""
        params: dict[str, Any] = {
            "symbol": symbol,
            "expiration": expiration,
            "date": date,
        }
        if strike is not None:
            params["strike"] = self.format_strike(strike)
        if right is not None:
            params["right"] = self._validate_right(right)
        return self._get(f"/option/history/trade_greeks/{order}", params)

    # ------------------------------------------------------------------
    # Option snapshot endpoints
    # ------------------------------------------------------------------

    def snapshot_quote(
        self,
        symbol: str,
        expiration: int | str,
        strike: float | None = None,
        right: Right | None = None,
    ) -> list[dict]:
        """Latest NBBO quote.

        Endpoint: /option/snapshot/quote (VALUE tier; available on PRO).
        Note: snapshot endpoints return HTTP 472 'No data found' for
        contracts whose expiration has already passed. Use
        ``get_option_quotes`` with ``date=today`` to get today's
        intraday history instead.
        """
        params: dict[str, Any] = {"symbol": symbol, "expiration": expiration}
        if strike is not None:
            params["strike"] = self.format_strike(strike)
        if right is not None:
            params["right"] = self._validate_right(right)
        return self._get("/option/snapshot/quote", params)

    def snapshot_greeks(
        self,
        symbol: str,
        expiration: int | str,
        order: GreekOrder = "all",
        strike: float | None = None,
        right: Right | None = None,
    ) -> list[dict]:
        """Latest Greeks snapshot.

        Endpoint: /option/snapshot/greeks/{order}. PRO tier for ``all``,
        ``second_order``, ``third_order``. Charles's bundle unlocks all
        variants. Note the snapshot 472 caveat above for expired contracts.
        """
        params: dict[str, Any] = {"symbol": symbol, "expiration": expiration}
        if strike is not None:
            params["strike"] = self.format_strike(strike)
        if right is not None:
            params["right"] = self._validate_right(right)
        return self._get(f"/option/snapshot/greeks/{order}", params)

    def snapshot(
        self,
        symbol: str,
        expiration: int | str,
        strike: float | None = None,
        right: Right | None = None,
    ) -> dict[str, list[dict]]:
        """Convenience: fetch snapshot quote + first-order Greeks together."""
        return {
            "quote": self.snapshot_quote(symbol, expiration, strike, right),
            "greeks": self.snapshot_greeks(
                symbol, expiration, order="first_order", strike=strike, right=right
            ),
        }

    # ------------------------------------------------------------------
    # Bulk streaming for expiration="*" requests
    # ------------------------------------------------------------------

    def stream_chain_quotes(
        self,
        symbol: str,
        date: int,
        output_path: str,
        interval: Interval = "1m",
    ) -> int:
        """Stream the full-chain NBBO history for a date directly to disk.

        Endpoint: /option/history/quote with ``expiration=*``. The
        response is enormous on liquid names (millions of rows for AAPL
        at 1m). This method writes the CSV body straight to ``output_path``
        chunk by chunk and never holds the whole payload in memory.
        Returns the number of bytes written.
        """
        params = {
            "symbol": symbol,
            "expiration": "*",
            "date": date,
            "interval": interval,
        }
        return self._stream_to_file("/option/history/quote", params, output_path)

    def stream_chain_eod(
        self,
        symbol: str,
        start_date: int,
        end_date: int,
        output_path: str,
    ) -> int:
        """Stream full-chain EOD bars across a date range to disk."""
        params = {
            "symbol": symbol,
            "expiration": "*",
            "start_date": start_date,
            "end_date": end_date,
        }
        return self._stream_to_file("/option/history/eod", params, output_path)

    def stream_chain_greeks_eod(
        self,
        symbol: str,
        start_date: int,
        end_date: int,
        output_path: str,
        rate_type: RateType = "sofr",
    ) -> int:
        """Stream full-chain EOD Greeks (44-col flagship) to disk."""
        params = {
            "symbol": symbol,
            "expiration": "*",
            "start_date": start_date,
            "end_date": end_date,
            "rate_type": rate_type,
        }
        return self._stream_to_file("/option/history/greeks/eod", params, output_path)

    def _stream_to_file(self, path: str, params: dict[str, Any], output_path: str) -> int:
        """Stream a CSV body straight to disk."""
        url = f"{self._base_url}{path}"
        bytes_written = 0
        with httpx.stream(
            "GET",
            url,
            params=params,
            timeout=httpx.Timeout(self.STREAM_TIMEOUT, connect=5.0),
        ) as response:
            self._raise_for_status(response)
            with open(output_path, "wb") as fh:
                for chunk in response.iter_bytes():
                    fh.write(chunk)
                    bytes_written += len(chunk)
        return bytes_written

    # ------------------------------------------------------------------
    # Stock helpers (FREE tier)
    # ------------------------------------------------------------------

    def get_stock_eod(self, symbol: str, start_date: int, end_date: int) -> list[dict]:
        """Daily OHLCV + last NBBO for an underlying.

        Endpoint: /stock/history/eod (FREE tier, verified 200).
        Note: response has 16 columns; ``symbol`` is omitted on
        single-symbol queries.
        """
        return self._get(
            "/stock/history/eod",
            {"symbol": symbol, "start_date": start_date, "end_date": end_date},
        )

    # ------------------------------------------------------------------
    # Endpoints intentionally not implemented (require bundle upgrades)
    # ------------------------------------------------------------------

    def get_stock_quotes(self, *args, **kwargs) -> list[dict]:
        """Not implemented: requires Stock VALUE+ subscription upgrade."""
        raise NotImplementedError("Stock NBBO history requires a Stock VALUE upgrade.")

    def get_stock_trades(self, *args, **kwargs) -> list[dict]:
        """Not implemented: requires Stock STANDARD+ subscription upgrade."""
        raise NotImplementedError("Stock trade history requires a Stock STANDARD upgrade.")

    def get_index_intraday(self, *args, **kwargs) -> list[dict]:
        """Not implemented: requires Index VALUE+ subscription upgrade."""
        raise NotImplementedError("Index intraday data requires an Index VALUE upgrade.")

    def get_interest_rate(self, *args, **kwargs) -> list[dict]:
        """Not implemented: requires Rate VALUE+ subscription upgrade."""
        raise NotImplementedError("Interest rate history requires a Rate VALUE upgrade.")


__all__ = [
    "ThetaDataAdapter",
    "ThetaDataError",
    "ThetaDataSubscriptionError",
    "ThetaDataDeprecatedParamError",
    "ThetaDataNoDataError",
    "Right",
    "Interval",
    "RateType",
    "GreekOrder",
    "StockEODRow",
    "OptionEODRow",
    "OptionQuoteRow",
    "OptionOHLCRow",
    "OptionTradeRow",
    "OptionOpenInterestRow",
    "GreeksFirstOrderRow",
    "GreeksEODRow",
]
