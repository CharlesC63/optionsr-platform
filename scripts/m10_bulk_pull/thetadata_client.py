"""Thin REST wrapper around Theta Terminal v3.

The terminal exposes a fully local REST API on 127.0.0.1:25510. We talk to
it via httpx because the project already vendors httpx everywhere else and
because it gives us proper async + sync support out of the box.

Endpoints used (Theta Terminal v3):

  /v2/list/expirations            ?root=SYM
  /v2/list/strikes                ?root=SYM&exp=YYYYMMDD
  /v2/hist/option/eod             OHLC + bid/ask + OI by contract
  /v2/hist/option/greeks          delta/gamma/theta/vega/rho/iv by contract
  /v2/hist/option/quote           1-minute aggregated NBBO
  /v2/hist/option/trade           1-minute aggregated trades
  /v2/hist/stock/eod              underlying close (used for strike-window)

All calls go through ``_get_json`` which adds tenacity-driven retries with
exponential backoff. 429 / 503 responses, timeouts, and connection errors
are retried; 4xx (except 429) is fatal because it almost always means the
terminal isn't running or the request was malformed.
"""

from __future__ import annotations

from datetime import date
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

from .config import (
    HTTP_BACKOFF_INITIAL_S,
    HTTP_BACKOFF_MAX_S,
    THETADATA_BASE_URL,
    THETADATA_MAX_RETRIES,
    THETADATA_TIMEOUT_S,
)
from ._logging import get_logger

log = get_logger(__name__)


class ThetaDataError(RuntimeError):
    """Raised when the terminal returns a fatal (non-retryable) error."""


_RETRY_EXC = (httpx.TransportError, httpx.TimeoutException, httpx.HTTPStatusError)


def _is_retryable(exc: BaseException) -> bool:
    if isinstance(exc, httpx.HTTPStatusError):
        return exc.response.status_code in (408, 425, 429, 500, 502, 503, 504)
    return isinstance(exc, (httpx.TransportError, httpx.TimeoutException))


def _ymd(d: date) -> str:
    return d.strftime("%Y%m%d")


class ThetaDataClient:
    """Sync client. The terminal is local so a sync client is plenty."""

    def __init__(
        self,
        base_url: str = THETADATA_BASE_URL,
        timeout_s: float = THETADATA_TIMEOUT_S,
    ) -> None:
        self._base = base_url.rstrip("/")
        self._client = httpx.Client(base_url=self._base, timeout=timeout_s)

    def __enter__(self) -> ThetaDataClient:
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
        stop=stop_after_attempt(THETADATA_MAX_RETRIES),
        reraise=True,
    )
    def _get_json(self, path: str, params: dict[str, Any]) -> dict[str, Any]:
        try:
            r = self._client.get(path, params=params)
            r.raise_for_status()
        except httpx.HTTPStatusError as e:
            if not _is_retryable(e):
                raise ThetaDataError(
                    f"thetadata {path} returned {e.response.status_code}: "
                    f"{e.response.text[:200]}"
                ) from e
            raise
        return r.json()

    # --- listing ---------------------------------------------------------

    def list_expirations(self, root: str) -> list[date]:
        """All listed expirations for ``root``, sorted ascending."""
        payload = self._get_json("/v2/list/expirations", {"root": root})
        rows = payload.get("response", []) or []
        out: list[date] = []
        for v in rows:
            try:
                out.append(date(int(str(v)[0:4]), int(str(v)[4:6]), int(str(v)[6:8])))
            except (ValueError, IndexError):
                continue
        return sorted(out)

    def list_strikes(self, root: str, exp: date) -> list[float]:
        """All listed strikes for ``root`` / ``exp``."""
        payload = self._get_json(
            "/v2/list/strikes", {"root": root, "exp": _ymd(exp)}
        )
        rows = payload.get("response", []) or []
        # ThetaData returns strikes in 1/1000 dollars.
        return sorted(float(v) / 1000.0 for v in rows)

    # --- history ---------------------------------------------------------

    def stock_eod(self, root: str, start: date, end: date) -> pd.DataFrame:
        payload = self._get_json(
            "/v2/hist/stock/eod",
            {"root": root, "start_date": _ymd(start), "end_date": _ymd(end)},
        )
        return _frame_from_response(payload)

    def option_eod(
        self,
        root: str,
        exp: date,
        strike: float,
        right: str,
        start: date,
        end: date,
    ) -> pd.DataFrame:
        payload = self._get_json(
            "/v2/hist/option/eod",
            {
                "root": root,
                "exp": _ymd(exp),
                "strike": int(round(strike * 1000)),
                "right": right,
                "start_date": _ymd(start),
                "end_date": _ymd(end),
            },
        )
        return _frame_from_response(payload)

    def option_greeks(
        self,
        root: str,
        exp: date,
        strike: float,
        right: str,
        start: date,
        end: date,
    ) -> pd.DataFrame:
        payload = self._get_json(
            "/v2/hist/option/greeks",
            {
                "root": root,
                "exp": _ymd(exp),
                "strike": int(round(strike * 1000)),
                "right": right,
                "start_date": _ymd(start),
                "end_date": _ymd(end),
            },
        )
        return _frame_from_response(payload)

    def option_quote_minute(
        self,
        root: str,
        exp: date,
        strike: float,
        right: str,
        d: date,
    ) -> pd.DataFrame:
        payload = self._get_json(
            "/v2/hist/option/quote",
            {
                "root": root,
                "exp": _ymd(exp),
                "strike": int(round(strike * 1000)),
                "right": right,
                "start_date": _ymd(d),
                "end_date": _ymd(d),
                "ivl": 60_000,
            },
        )
        return _frame_from_response(payload)

    def option_trade_minute(
        self,
        root: str,
        exp: date,
        strike: float,
        right: str,
        d: date,
    ) -> pd.DataFrame:
        payload = self._get_json(
            "/v2/hist/option/trade",
            {
                "root": root,
                "exp": _ymd(exp),
                "strike": int(round(strike * 1000)),
                "right": right,
                "start_date": _ymd(d),
                "end_date": _ymd(d),
                "ivl": 60_000,
            },
        )
        return _frame_from_response(payload)


def _frame_from_response(payload: dict[str, Any]) -> pd.DataFrame:
    """Convert a Theta Terminal response envelope to a DataFrame.

    The terminal returns ``{"header": {"format": [col, ...]}, "response": [[...]]}``.
    """
    header = payload.get("header", {}) or {}
    cols = header.get("format")
    rows = payload.get("response", []) or []
    if not cols:
        return pd.DataFrame()
    if not rows:
        return pd.DataFrame(columns=list(cols))
    return pd.DataFrame(rows, columns=list(cols))


__all__ = ["ThetaDataClient", "ThetaDataError", "RetryError"]
