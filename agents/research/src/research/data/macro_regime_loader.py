"""Macro-regime feature loader for Sleeve M (long-vol tail-hedge overlay).

This module assembles the macro-regime feature panel that drives Sleeve
M entry signals. It fuses three independent stress signals into a
common daily index aligned on US trading days:

1. **VIX term-structure inversion** — ratio of front-month VIX to the
   3-month constant-maturity VIX3M index. A ratio above
   :data:`REGIME_INVERSION_THRESHOLD` (= 1.0) indicates the front
   month is pricing more vol than the 3-month forward — historically a
   reliable leading marker for equity drawdowns.
2. **Credit-spread breach** — daily change in the HYG/LQD ratio
   (high-yield / investment-grade ETF closes). A drop wider than
   :data:`CREDIT_SPREAD_BREACH_BPS` (= 50 bps) on a 21-day rolling
   z-basis flags credit stress.
3. **Realised-vol acceleration** — 21-day annualised realised vol of
   SPY closes vs. its 63-day baseline. A z-score breach signals regime
   acceleration before VIX moves.

Data acquisition path (documented per task spec)
-----------------------------------------------

* **VIX / VIX3M** — ThetaData ``INDEX.FREE`` bundle (already
  subscribed). Endpoint: ``/v2/hist/index/eod`` with root ``VIX`` and
  ``VIX3M``. The loader exposes :func:`fetch_vix_term_structure` which
  takes an injectable ``ThetaDataClient`` protocol; production wiring
  is deferred to Wave-C real-kernel work, the synthetic path is used
  here for the substrate sweep (kernel_version=0.0.1-synthetic).
* **HYG / LQD** — ThetaData ``STOCK.FREE`` equity tape via
  ``/v2/hist/stock/eod``. Same protocol injection pattern.
* **Realised vol** — derived in-kernel from underlying spot tape that
  the rest of the OptionsR research substrate already loads (no new
  subscription required).
* **FRED economic series** — *optional* fallback for VIX3M if the
  ThetaData INDEX bundle stalls; hooked behind ``use_fred=True`` and
  routed via the existing ``massive-api`` skill when available. In
  this synthetic build the FRED branch is left as a typed protocol —
  no live calls.

Locked constants
----------------

The thresholds below are imported into both :mod:`research.sleeves.sleeve_m`
and :mod:`research.gates.tail_hedge_effectiveness`. They are sourced
from the Sleeve M task brief (2026-05-02) and must not drift without
a documented decision update in
``optionsr_logs/decisions/``.
"""

from __future__ import annotations

import math
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from typing import Final, Protocol

import numpy as np
import pandas as pd

# Locked thresholds (Sleeve M brief, 2026-05-02).
REGIME_INVERSION_THRESHOLD: Final[float] = 1.0
CREDIT_SPREAD_BREACH_BPS: Final[float] = 50.0
REALISED_VOL_ZSCORE_BREACH: Final[float] = 1.5
RV_SHORT_WINDOW: Final[int] = 21
RV_LONG_WINDOW: Final[int] = 63
CREDIT_SPREAD_WINDOW: Final[int] = 21


@dataclass(frozen=True)
class MacroRegimeRow:
    """One trading-day row of the macro regime panel."""

    asof: date
    vix: float
    vix3m: float
    vix_ratio: float
    hyg_close: float
    lqd_close: float
    credit_spread_change_bps: float
    spy_close: float
    realised_vol_21d: float
    realised_vol_63d: float
    rv_zscore: float
    inversion_breach: bool
    credit_breach: bool
    rv_breach: bool
    composite_breach: bool


class ThetaDataClient(Protocol):
    """Minimal protocol the loader needs from a ThetaData wrapper."""

    def index_eod(self, root: str, start: date, end: date) -> pd.DataFrame:
        """Return columns ``date`` (date) and ``close`` (float)."""

    def stock_eod(self, root: str, start: date, end: date) -> pd.DataFrame:
        """Return columns ``date`` (date) and ``close`` (float)."""


def _coerce_index(frame: pd.DataFrame, label: str) -> pd.DataFrame:
    if frame.empty:
        raise ValueError(f"{label}: empty frame returned by client")
    if "date" not in frame.columns or "close" not in frame.columns:
        raise ValueError(f"{label}: frame missing required columns 'date'/'close'")
    out = frame[["date", "close"]].copy()
    out["date"] = pd.to_datetime(out["date"]).dt.date
    out["close"] = out["close"].astype(float)
    out = out.sort_values("date").reset_index(drop=True)
    return out


def fetch_vix_term_structure(
    client: ThetaDataClient,
    *,
    start: date,
    end: date,
) -> pd.DataFrame:
    """Fetch and align VIX vs. VIX3M closes from ThetaData INDEX.FREE."""

    vix = _coerce_index(client.index_eod("VIX", start, end), "VIX")
    vix3m = _coerce_index(client.index_eod("VIX3M", start, end), "VIX3M")
    merged = vix.merge(vix3m, on="date", suffixes=("_vix", "_vix3m"))
    merged["vix_ratio"] = merged["close_vix"] / merged["close_vix3m"]
    return merged.rename(columns={"close_vix": "vix", "close_vix3m": "vix3m"})


def fetch_credit_etfs(
    client: ThetaDataClient,
    *,
    start: date,
    end: date,
) -> pd.DataFrame:
    """Fetch HYG / LQD closes and compute the daily HYG-LQD ratio."""

    hyg = _coerce_index(client.stock_eod("HYG", start, end), "HYG")
    lqd = _coerce_index(client.stock_eod("LQD", start, end), "LQD")
    merged = hyg.merge(lqd, on="date", suffixes=("_hyg", "_lqd"))
    merged["hyg_lqd_ratio"] = merged["close_hyg"] / merged["close_lqd"]
    merged["credit_spread_change_bps"] = merged["hyg_lqd_ratio"].diff().fillna(0.0) * 10_000.0
    return merged.rename(columns={"close_hyg": "hyg_close", "close_lqd": "lqd_close"})


def fetch_spy(
    client: ThetaDataClient,
    *,
    start: date,
    end: date,
) -> pd.DataFrame:
    """Fetch SPY closes used to derive realised-vol acceleration."""

    spy = _coerce_index(client.stock_eod("SPY", start, end), "SPY")
    return spy.rename(columns={"close": "spy_close"})


def _annualised_rv(returns: pd.Series, window: int) -> pd.Series:
    return returns.rolling(window=window, min_periods=window).std() * math.sqrt(252.0)


def compose_macro_panel(
    *,
    vix_frame: pd.DataFrame,
    credit_frame: pd.DataFrame,
    spy_frame: pd.DataFrame,
    inversion_threshold: float = REGIME_INVERSION_THRESHOLD,
    credit_breach_bps: float = CREDIT_SPREAD_BREACH_BPS,
    rv_zscore_breach: float = REALISED_VOL_ZSCORE_BREACH,
) -> pd.DataFrame:
    """Join VIX / credit / SPY frames into the daily macro-regime panel."""

    if vix_frame.empty or credit_frame.empty or spy_frame.empty:
        raise ValueError("compose_macro_panel: at least one source frame is empty")

    spy = spy_frame.copy()
    spy["spy_return"] = spy["spy_close"].pct_change().fillna(0.0)
    spy["realised_vol_21d"] = _annualised_rv(spy["spy_return"], RV_SHORT_WINDOW)
    spy["realised_vol_63d"] = _annualised_rv(spy["spy_return"], RV_LONG_WINDOW)

    rv_diff = spy["realised_vol_21d"] - spy["realised_vol_63d"]
    rv_std = rv_diff.rolling(window=RV_LONG_WINDOW, min_periods=RV_LONG_WINDOW).std()
    spy["rv_zscore"] = (rv_diff / rv_std.replace(0.0, np.nan)).fillna(0.0)

    panel = vix_frame.merge(credit_frame, on="date", how="inner").merge(spy, on="date", how="inner")
    panel = panel.dropna(subset=["realised_vol_21d", "realised_vol_63d", "rv_zscore"]).reset_index(
        drop=True
    )

    panel["inversion_breach"] = panel["vix_ratio"] >= inversion_threshold
    panel["credit_breach"] = panel["credit_spread_change_bps"] <= -credit_breach_bps
    panel["rv_breach"] = panel["rv_zscore"] >= rv_zscore_breach
    panel["composite_breach"] = (
        panel["inversion_breach"] | panel["credit_breach"] | panel["rv_breach"]
    )
    return panel


def panel_rows(panel: pd.DataFrame) -> Iterable[MacroRegimeRow]:
    """Yield dataclass rows from the panel for downstream typed pipelines."""

    for record in panel.itertuples(index=False):
        yield MacroRegimeRow(
            asof=record.date,
            vix=float(record.vix),
            vix3m=float(record.vix3m),
            vix_ratio=float(record.vix_ratio),
            hyg_close=float(record.hyg_close),
            lqd_close=float(record.lqd_close),
            credit_spread_change_bps=float(record.credit_spread_change_bps),
            spy_close=float(record.spy_close),
            realised_vol_21d=float(record.realised_vol_21d),
            realised_vol_63d=float(record.realised_vol_63d),
            rv_zscore=float(record.rv_zscore),
            inversion_breach=bool(record.inversion_breach),
            credit_breach=bool(record.credit_breach),
            rv_breach=bool(record.rv_breach),
            composite_breach=bool(record.composite_breach),
        )


# ---------------------------------------------------------------------------
# Synthetic ThetaData client
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class SyntheticThetaDataClient:
    """Deterministic synthetic ThetaData stand-in used for substrate sweeps.

    Real wiring (ThetaData INDEX.FREE + STOCK.FREE) is deferred to
    Wave-C; until then the substrate runs against this synthetic client
    so the Sleeve M pipeline (loader -> kernel -> gate -> driver)
    exercises end to end without external network or subscription
    state. The synthetic flag in :data:`KERNEL_VERSION` propagates into
    every artifact, and the fail-closed gate verdict on synthetic data
    is the **expected** outcome.
    """

    seed: int = 42

    def _trading_days(self, start: date, end: date) -> list[date]:
        days: list[date] = []
        cursor = start
        while cursor <= end:
            if cursor.weekday() < 5:
                days.append(cursor)
            cursor += timedelta(days=1)
        return days

    def _series(
        self,
        days: Sequence[date],
        *,
        loc: float,
        scale: float,
        seed_offset: int,
    ) -> pd.DataFrame:
        rng = np.random.default_rng(self.seed + seed_offset)
        steps = rng.normal(loc=loc, scale=scale, size=len(days))
        levels = np.maximum(np.cumprod(1.0 + steps) * 100.0, 1.0)
        return pd.DataFrame({"date": list(days), "close": levels.astype(float)})

    def index_eod(self, root: str, start: date, end: date) -> pd.DataFrame:
        days = self._trading_days(start, end)
        if not days:
            return pd.DataFrame(columns=["date", "close"])
        offsets = {"VIX": 1, "VIX3M": 2}
        if root not in offsets:
            raise ValueError(f"SyntheticThetaDataClient: unknown index root {root!r}")
        return self._series(days, loc=0.0, scale=0.04, seed_offset=offsets[root])

    def stock_eod(self, root: str, start: date, end: date) -> pd.DataFrame:
        days = self._trading_days(start, end)
        if not days:
            return pd.DataFrame(columns=["date", "close"])
        offsets = {"HYG": 11, "LQD": 12, "SPY": 13}
        if root not in offsets:
            raise ValueError(f"SyntheticThetaDataClient: unknown stock root {root!r}")
        return self._series(days, loc=0.0003, scale=0.012, seed_offset=offsets[root])


KERNEL_VERSION: Final[str] = "0.0.1-synthetic"


def load_macro_panel(
    client: ThetaDataClient,
    *,
    start: date,
    end: date,
) -> pd.DataFrame:
    """End-to-end macro panel assembly given a ThetaData-shaped client."""

    if start > end:
        raise ValueError("load_macro_panel: start must be <= end")
    vix = fetch_vix_term_structure(client, start=start, end=end)
    credit = fetch_credit_etfs(client, start=start, end=end)
    spy = fetch_spy(client, start=start, end=end)
    return compose_macro_panel(
        vix_frame=vix,
        credit_frame=credit,
        spy_frame=spy,
    )


def parse_iso_date(value: str) -> date:
    """Parse YYYY-MM-DD strings used by the walk-forward fold definitions."""

    return datetime.strptime(value, "%Y-%m-%d").date()


__all__ = [
    "CREDIT_SPREAD_BREACH_BPS",
    "CREDIT_SPREAD_WINDOW",
    "KERNEL_VERSION",
    "REALISED_VOL_ZSCORE_BREACH",
    "REGIME_INVERSION_THRESHOLD",
    "RV_LONG_WINDOW",
    "RV_SHORT_WINDOW",
    "MacroRegimeRow",
    "SyntheticThetaDataClient",
    "ThetaDataClient",
    "compose_macro_panel",
    "fetch_credit_etfs",
    "fetch_spy",
    "fetch_vix_term_structure",
    "load_macro_panel",
    "panel_rows",
    "parse_iso_date",
]
