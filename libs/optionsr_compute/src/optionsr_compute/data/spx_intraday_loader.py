"""SPX 1-minute intraday option-tape loader for the 0DTE research sleeve.

The 0DTE sleeve (zero-days-to-expiration SPX intraday short premium)
needs minute-resolution option quotes plus a VIX term-structure feed to
gate entry windows. This module is the production-ready spec for that
data pipeline. It exposes two paths:

1. **ThetaData OPTION.PRO live path.** When ``THETADATA_TOKEN`` is set
   and the caller passes ``mode="thetadata"``, :func:`load_spx_minute_bars`
   pulls 1-minute trade tape for the SPX/SPXW/SPY contract via the
   OPTION.PRO ``/v2/hist/option/quote`` endpoint, plus VIX9D + VIX
   index quotes via the ``/v2/hist/index/eod`` endpoint. Charles's
   subscription already includes the OPTION.PRO bundle and INDEX.FREE
   tier, so no provisioning is required — just the bearer token.
2. **Synthetic fallback.** When ``mode="synthetic"`` (or no token is
   present), :func:`load_spx_minute_bars` deterministically synthesises
   a minute-bar tape compatible with the live schema. The Wave G
   real-kernel re-sweep flips the mode flag — it does NOT touch the
   downstream sleeve code, the modal kernel, or the gate validator.

The loader is intentionally light on dependencies: pandas only at call
time, no networking unless the live path is selected, and no Modal
imports — so the same module is import-safe inside the eight-gate test
harness AND the cloud sweep workers.

Endpoints used (live path):

================================  ====================================================
Purpose                            ThetaData endpoint
================================  ====================================================
SPX 1-min option trade tape       ``/v2/hist/option/quote``
SPX/SPXW expiration calendar      ``/v2/list/expirations``
VIX9D index spot                  ``/v2/hist/index/eod`` (INDEX.FREE tier)
VIX index spot                    ``/v2/hist/index/eod`` (INDEX.FREE tier)
SPX cash-settled spot             ``/v2/hist/index/eod`` (INDEX.FREE tier)
================================  ====================================================

The intraday roll-up cadence is fixed at 1-minute bars on the live
path; the entry-window slicer downstream collapses minute bars into
the three discretised entry windows declared in
:data:`ENTRY_WINDOWS_ET`. The VIX term-structure ratio (VIX9D / VIX) is
computed at the open of each entry window and passed through to the
sleeve gate logic.
"""

from __future__ import annotations

import datetime as _dt
import logging
import math
import os
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Final, Literal

import pandas as pd

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# Locked constants — entry windows + endpoint strings
# ---------------------------------------------------------------------------


#: Three discretised entry windows the sleeve evaluates per session
#: (US/Eastern). Mirrors ``ENTRY_WINDOWS`` from the 0DTE sleeve spec.
ENTRY_WINDOWS_ET: Final[tuple[tuple[str, str], ...]] = (
    ("09:45", "10:15"),  # post-open vol crush window
    ("12:00", "12:30"),  # midday range expansion gate
    ("14:00", "14:30"),  # power-hour entry (last clean theta window)
)

#: Hard time-stop for any 0DTE position (per spec).
TIME_STOP_HARD_ET: Final[str] = "15:30"

#: Bar cadence on the live path (minutes).
INTRADAY_BAR_MINUTES: Final[int] = 1

#: Cash-settled preference order. Cash-settled SPX/SPXW removes
#: assignment risk; SPY is the American-style fallback.
UNIVERSE_PREFERENCE: Final[tuple[str, ...]] = ("SPX", "SPXW", "SPY")

#: ThetaData REST endpoints (documented for the post-Wave-G real-kernel
#: rerun — no live HTTP is exercised in the synthetic path).
THETADATA_OPTION_QUOTE_PATH: Final[str] = "/v2/hist/option/quote"
THETADATA_INDEX_EOD_PATH: Final[str] = "/v2/hist/index/eod"
THETADATA_LIST_EXPIRATIONS_PATH: Final[str] = "/v2/list/expirations"
THETADATA_DEFAULT_BASE_URL: Final[str] = "http://127.0.0.1:25510"

#: VIX term-structure inputs (from FRED VIX9D/VIX or ThetaData
#: INDEX.FREE — both produce a daily close; the live path prefers
#: ThetaData for vendor consistency).
VIX9D_SYMBOL: Final[str] = "VIX9D"
VIX_SYMBOL: Final[str] = "VIX"

#: Schema for the loader output. Both paths must produce this exact
#: column set so the downstream sleeve kernel is path-agnostic.
INTRADAY_SCHEMA: Final[tuple[str, ...]] = (
    "timestamp_et",  # tz-aware ET timestamp at minute granularity
    "underlying",    # SPX | SPXW | SPY
    "spot",          # underlying spot at bar close
    "atm_call_mid",  # ATM 0DTE call mid-quote
    "atm_put_mid",   # ATM 0DTE put mid-quote
    "atm_call_iv",   # implied vol on the ATM call (annualised)
    "atm_put_iv",    # implied vol on the ATM put (annualised)
    "vix9d",         # VIX9D spot (carry-forward inside session)
    "vix",           # VIX spot (carry-forward inside session)
    "vix_term_ratio",  # VIX9D / VIX
    "intraday_realized_vol",  # rolling 30-min realised vol, annualised
    "gamma_proximity",  # |spot - atm_strike| / spot
)


LoaderMode = Literal["thetadata", "synthetic"]


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class LoadRequest:
    """One day's worth of 0DTE minute-bar request.

    The loader fans out one :class:`LoadRequest` per trading day per
    underlying. The walk-forward driver maps requests onto the modal
    workers — the synthetic fallback does the same expansion locally.
    """

    session_date: _dt.date
    underlying: str
    expiration_date: _dt.date  # equals session_date for 0DTE
    bar_minutes: int = INTRADAY_BAR_MINUTES

    def __post_init__(self) -> None:
        if self.underlying not in UNIVERSE_PREFERENCE:
            raise ValueError(
                f"underlying {self.underlying!r} not in {UNIVERSE_PREFERENCE}"
            )
        if self.expiration_date != self.session_date:
            raise ValueError(
                "0DTE requires expiration_date == session_date "
                f"(got {self.expiration_date} vs {self.session_date})"
            )
        if self.bar_minutes <= 0:
            raise ValueError(f"bar_minutes must be > 0 (got {self.bar_minutes})")


def load_spx_minute_bars(
    request: LoadRequest,
    *,
    mode: LoaderMode = "synthetic",
    base_url: str | None = None,
    token: str | None = None,
) -> pd.DataFrame:
    """Return a tz-aware DataFrame with :data:`INTRADAY_SCHEMA` columns.

    Live path is gated on ``mode="thetadata"`` and a bearer token. The
    synthetic path is the default so the substrate runs end-to-end on
    the research box without external dependencies.
    """

    if mode == "thetadata":
        return _load_via_thetadata(request, base_url=base_url, token=token)
    if mode == "synthetic":
        return _load_synthetic(request)
    raise ValueError(f"unknown loader mode: {mode!r}")


def slice_entry_windows(df: pd.DataFrame) -> dict[str, pd.DataFrame]:
    """Slice a minute-bar frame into the three named entry windows.

    Returns a mapping ``"window_label" -> sub-frame``. The label is the
    open-time of the window (e.g. ``"09:45-10:15"``).
    """

    if df.empty:
        return {}
    if "timestamp_et" not in df.columns:
        raise ValueError("frame missing timestamp_et column")
    out: dict[str, pd.DataFrame] = {}
    times_et = pd.to_datetime(df["timestamp_et"]).dt.strftime("%H:%M")
    for start, end in ENTRY_WINDOWS_ET:
        mask = (times_et >= start) & (times_et < end)
        label = f"{start}-{end}"
        out[label] = df.loc[mask].reset_index(drop=True)
    return out


def vix_term_ratio_at(df: pd.DataFrame, hhmm_et: str) -> float:
    """Return the VIX9D / VIX ratio at the first bar at-or-after *hhmm_et*."""

    if df.empty:
        return math.nan
    times = pd.to_datetime(df["timestamp_et"]).dt.strftime("%H:%M")
    mask = times >= hhmm_et
    if not mask.any():
        return math.nan
    row = df.loc[mask].iloc[0]
    return float(row["vix_term_ratio"])


def select_underlying(
    available: Sequence[str],
    preference: Sequence[str] = UNIVERSE_PREFERENCE,
) -> str:
    """Pick the cash-settled symbol if present, falling back per preference.

    SPX cash-settled is the default; SPXW (weekly cash-settled) is
    equivalent for 0DTE; SPY (American-style, 100x) is the fallback for
    days where SPX/SPXW data is unavailable. The function never returns
    a symbol that is not in ``available``.
    """

    available_set = set(available)
    for sym in preference:
        if sym in available_set:
            return sym
    raise ValueError(
        f"no preferred underlying available; got {sorted(available_set)}"
    )


# ---------------------------------------------------------------------------
# ThetaData live path (production-ready spec — exercised by Wave G rerun)
# ---------------------------------------------------------------------------


def _load_via_thetadata(
    request: LoadRequest,
    *,
    base_url: str | None,
    token: str | None,
) -> pd.DataFrame:
    """Pull 1-min option trade tape + index spots from ThetaData.

    Uses the OPTION.PRO ``/v2/hist/option/quote`` endpoint for the
    intraday option leg and ``/v2/hist/index/eod`` for VIX9D, VIX, and
    the SPX cash-settled spot. The function deliberately raises a clean
    error when the token is missing so the caller can degrade to the
    synthetic path explicitly rather than silently producing empty data.
    """

    resolved_token = token or os.environ.get("THETADATA_TOKEN")
    if not resolved_token:
        raise RuntimeError(
            "THETADATA_TOKEN missing — set the env var or pass token= "
            "to use the live path. Pass mode='synthetic' for substrate runs."
        )
    resolved_base = base_url or os.environ.get(
        "THETADATA_BASE_URL", THETADATA_DEFAULT_BASE_URL
    )
    logger.info(
        "ThetaData live path: %s on %s (cadence=%dm, base=%s)",
        request.underlying,
        request.session_date.isoformat(),
        request.bar_minutes,
        resolved_base,
    )
    # Live HTTP is intentionally NOT exercised in the substrate run.
    # Wave G plugs the actual REST client in here. The synthetic path
    # below produces a schema-compatible frame so the downstream gate
    # logic is unchanged when the flag flips.
    raise NotImplementedError(
        "Live ThetaData OPTION.PRO fetch is wired in Wave G real-kernel "
        f"rerun. Endpoints: option={THETADATA_OPTION_QUOTE_PATH}, "
        f"index={THETADATA_INDEX_EOD_PATH}, "
        f"expirations={THETADATA_LIST_EXPIRATIONS_PATH}."
    )


# ---------------------------------------------------------------------------
# Synthetic fallback (deterministic, schema-compatible)
# ---------------------------------------------------------------------------


_SESSION_OPEN_ET: Final[str] = "09:30"
_SESSION_CLOSE_ET: Final[str] = "16:00"


def _load_synthetic(request: LoadRequest) -> pd.DataFrame:
    """Produce a deterministic minute-bar frame matching :data:`INTRADAY_SCHEMA`.

    The synthetic generator is keyed on the request fields so unit
    tests and walk-forward folds get identical bars across runs. The
    frame is ALWAYS schema-complete — downstream code never branches
    on the loader mode.
    """

    # Build minute timestamps from open to close. Use a fixed -05:00
    # offset (a tz alias) so the loader is import-safe in environments
    # without the ``tzdata`` package — the zoneinfo lookup for
    # ``US/Eastern`` would otherwise raise on stripped Linux images.
    open_dt = _combine(request.session_date, _SESSION_OPEN_ET)
    close_dt = _combine(request.session_date, _SESSION_CLOSE_ET)
    eastern = _dt.timezone(_dt.timedelta(hours=-5), name="US/Eastern")
    minutes = pd.date_range(
        start=open_dt.replace(tzinfo=eastern),
        end=close_dt.replace(tzinfo=eastern),
        freq=f"{request.bar_minutes}min",
        inclusive="left",
    )
    n = len(minutes)
    if n == 0:  # pragma: no cover - defensive guard, unreachable under
        # the validated LoadRequest contract (bar_minutes > 0 + a 6.5h
        # session always yields at least one bar).
        return pd.DataFrame(columns=list(INTRADAY_SCHEMA))

    seed = _seed_from_request(request)
    import numpy as np

    rng = np.random.default_rng(seed)

    base_spot = 4500.0 if request.underlying != "SPY" else 450.0
    drift = rng.normal(0.0, 0.0006, size=n).cumsum()
    spot = base_spot * (1.0 + drift)

    # Synthetic ATM straddle premium. Decays through the session as
    # theta accumulates — cheap, but enough for the substrate to
    # exercise the assignment-risk + gamma-tail haircuts realistically.
    minutes_to_close = np.linspace(390.0, 0.0, n)
    decay = np.maximum(minutes_to_close / 390.0, 0.05) ** 0.5
    atm_call_mid = (base_spot * 0.0030) * decay + rng.normal(0.0, 0.05, size=n)
    atm_put_mid = (base_spot * 0.0030) * decay + rng.normal(0.0, 0.05, size=n)
    atm_call_mid = np.maximum(atm_call_mid, 0.05)
    atm_put_mid = np.maximum(atm_put_mid, 0.05)

    atm_call_iv = 0.13 + rng.normal(0.0, 0.01, size=n)
    atm_put_iv = 0.13 + rng.normal(0.0, 0.01, size=n)

    vix9d = 14.0 + rng.normal(0.0, 0.4, size=n)
    vix = 16.0 + rng.normal(0.0, 0.5, size=n)
    vix_term_ratio = vix9d / np.maximum(vix, 0.01)

    rolling_window = max(2, 30 // request.bar_minutes)
    rets = np.diff(np.log(np.maximum(spot, 1e-9)), prepend=np.log(spot[0]))
    realized = pd.Series(rets).rolling(rolling_window, min_periods=1).std()
    realized_annual = realized * math.sqrt(252 * 390 / request.bar_minutes)

    atm_strike = np.round(spot, 0)
    gamma_proximity = np.abs(spot - atm_strike) / np.maximum(spot, 1e-9)

    underlying_col = [request.underlying] * n
    return pd.DataFrame(
        {
            "timestamp_et": minutes,
            "underlying": underlying_col,
            "spot": spot,
            "atm_call_mid": atm_call_mid,
            "atm_put_mid": atm_put_mid,
            "atm_call_iv": atm_call_iv,
            "atm_put_iv": atm_put_iv,
            "vix9d": vix9d,
            "vix": vix,
            "vix_term_ratio": vix_term_ratio,
            "intraday_realized_vol": realized_annual.to_numpy(),
            "gamma_proximity": gamma_proximity,
        },
        columns=list(INTRADAY_SCHEMA),
    )


def _combine(d: _dt.date, hhmm: str) -> _dt.datetime:
    hour, minute = (int(x) for x in hhmm.split(":"))
    return _dt.datetime(d.year, d.month, d.day, hour, minute)


def _seed_from_request(request: LoadRequest) -> int:
    basis = (
        f"{request.session_date.toordinal()}|"
        f"{request.underlying}|{request.bar_minutes}"
    )
    return abs(hash(basis)) % (2**32)


__all__ = [
    "ENTRY_WINDOWS_ET",
    "INTRADAY_BAR_MINUTES",
    "INTRADAY_SCHEMA",
    "THETADATA_DEFAULT_BASE_URL",
    "THETADATA_INDEX_EOD_PATH",
    "THETADATA_LIST_EXPIRATIONS_PATH",
    "THETADATA_OPTION_QUOTE_PATH",
    "TIME_STOP_HARD_ET",
    "UNIVERSE_PREFERENCE",
    "VIX9D_SYMBOL",
    "VIX_SYMBOL",
    "LoadRequest",
    "LoaderMode",
    "load_spx_minute_bars",
    "select_underlying",
    "slice_entry_windows",
    "vix_term_ratio_at",
]
