"""Triple-barrier labeling and sample uniqueness weights.

Implements AFML §3.4 (the triple-barrier method) and §4.4 (sample
uniqueness / average-uniqueness weighting).

The triple-barrier method labels each event with one of three outcomes:

* ``+1`` — the upper (profit-take) barrier was hit first.
* ``-1`` — the lower (stop-loss) barrier was hit first.
* ``0``  — neither horizontal barrier was hit before the vertical
  (time) barrier.

Path-overlap weighting then deflates the weight of redundant samples
whose [t0, t1] intervals overlap with many neighbors.
"""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np
import pandas as pd

__all__ = [
    "TripleBarrierLabels",
    "apply_triple_barrier",
    "average_uniqueness",
    "num_concurrent_events",
    "sample_weights",
]


@dataclass(frozen=True)
class TripleBarrierLabels:
    """Container for the labelled events.

    Attributes
    ----------
    labels
        DataFrame indexed by event start ``t0`` with columns:
        ``t1`` (timestamp the event terminated), ``ret`` (log-return
        from ``t0`` to ``t1``), ``bin`` (∈ {-1, 0, 1}).
    pt_levels
        Series of upper-barrier prices keyed by ``t0`` (NaN if the upper
        barrier was disabled for that row).
    sl_levels
        Series of lower-barrier prices keyed by ``t0`` (NaN if disabled).
    """

    labels: pd.DataFrame
    pt_levels: pd.Series
    sl_levels: pd.Series


def _coerce_pt_sl(
    pt_sl: tuple[float, float] | list[float],
) -> tuple[float, float]:
    if len(pt_sl) != 2:
        raise ValueError(f"pt_sl must have length 2, got {len(pt_sl)}")
    pt, sl = float(pt_sl[0]), float(pt_sl[1])
    if pt < 0 or sl < 0:
        raise ValueError(f"pt_sl multipliers must be non-negative, got pt={pt} sl={sl}")
    return pt, sl


def _resolve_vertical_barriers(
    events_index: pd.Index,
    price_index: pd.Index,
    vertical_barrier: pd.Series | pd.DatetimeIndex | int | None,
) -> pd.Series:
    """Map each event ``t0`` to its vertical-barrier timestamp."""
    if isinstance(vertical_barrier, pd.Series):
        return vertical_barrier.reindex(events_index)
    if isinstance(vertical_barrier, pd.DatetimeIndex):
        if len(vertical_barrier) != len(events_index):
            raise ValueError("vertical_barrier index length must match events index")
        return pd.Series(vertical_barrier, index=events_index)
    if isinstance(vertical_barrier, int):
        if vertical_barrier <= 0:
            raise ValueError(f"vertical_barrier (int) must be > 0, got {vertical_barrier}")
        out: list[pd.Timestamp | float] = []
        idx_loc = price_index.get_indexer(events_index)
        for loc in idx_loc:
            target = loc + vertical_barrier
            if loc < 0 or target >= len(price_index):
                out.append(np.nan)
            else:
                out.append(price_index[target])
        return pd.Series(out, index=events_index)
    if vertical_barrier is None:
        return pd.Series([pd.NaT] * len(events_index), index=events_index)
    raise TypeError(f"unsupported vertical_barrier type: {type(vertical_barrier)!r}")


def apply_triple_barrier(
    price_series: pd.Series,
    events: pd.DataFrame,
    pt_sl: tuple[float, float],
    vertical_barrier: pd.Series | pd.DatetimeIndex | int | None,
    vol_target: pd.Series | None = None,
    *,
    side_col: str = "side",
    target_col: str = "trgt",
) -> TripleBarrierLabels:
    """Apply the triple-barrier method to a set of events.

    Parameters
    ----------
    price_series
        Strictly-increasing-time-indexed price series (typically close
        or mid). Must cover every event's ``t0`` and (when present) its
        vertical barrier.
    events
        DataFrame indexed by event start ``t0``. May contain:

        * ``side`` (optional, ∈ {-1, +1}): if present, barriers are
          oriented per side and ``ret`` is signed by the side.
        * ``trgt`` (optional, in return units): per-event target width.
          If absent and ``vol_target`` is also absent, a flat target of
          1.0 is used (so ``pt_sl`` multipliers behave as raw return
          thresholds).
    pt_sl
        ``(profit_take, stop_loss)`` width multipliers applied to the
        per-event target. A value of ``0`` disables that barrier.
    vertical_barrier
        Either:

        * a Series mapping ``t0`` → ``t1`` timestamp,
        * a ``DatetimeIndex`` aligned with events,
        * an int ``n``: t1 = price_index[t0_loc + n],
        * ``None`` to disable the vertical barrier.
    vol_target
        Optional Series of per-bar volatility used as the target if
        ``events[target_col]`` is absent. Indexed like ``price_series``.
    side_col, target_col
        Column names within ``events`` for side and target.
    """
    pt_mult, sl_mult = _coerce_pt_sl(pt_sl)
    if not events.index.is_unique:
        raise ValueError("events index must be unique")
    if not price_series.index.is_monotonic_increasing:
        raise ValueError("price_series index must be monotonically increasing")

    t1_series = _resolve_vertical_barriers(events.index, price_series.index, vertical_barrier)
    if target_col in events.columns:
        trgt = events[target_col].astype(float)
    elif vol_target is not None:
        trgt = vol_target.reindex(events.index).astype(float)
    else:
        trgt = pd.Series(1.0, index=events.index, dtype=float)

    has_side = side_col in events.columns
    side = events[side_col].astype(float) if has_side else pd.Series(1.0, index=events.index)

    out_t1: list[pd.Timestamp] = []
    out_ret: list[float] = []
    out_bin: list[int] = []
    pt_levels: list[float] = []
    sl_levels: list[float] = []

    for t0 in events.index:
        s = float(side.loc[t0])
        target = float(trgt.loc[t0])
        if not np.isfinite(target) or target <= 0:
            out_t1.append(pd.NaT)
            out_ret.append(np.nan)
            out_bin.append(0)
            pt_levels.append(np.nan)
            sl_levels.append(np.nan)
            continue

        t1 = t1_series.loc[t0]
        window = price_series.loc[t0:] if pd.isna(t1) else price_series.loc[t0:t1]
        if window.empty or t0 not in window.index:
            out_t1.append(pd.NaT)
            out_ret.append(np.nan)
            out_bin.append(0)
            pt_levels.append(np.nan)
            sl_levels.append(np.nan)
            continue

        p0 = float(window.iloc[0])
        log_path = np.log(window / p0) * s

        pt_threshold = pt_mult * target if pt_mult > 0 else None
        sl_threshold = -sl_mult * target if sl_mult > 0 else None

        pt_hits = (
            log_path[log_path >= pt_threshold].index if pt_threshold is not None else pd.Index([])
        )
        sl_hits = (
            log_path[log_path <= sl_threshold].index if sl_threshold is not None else pd.Index([])
        )

        first_pt = pt_hits[0] if len(pt_hits) else pd.NaT
        first_sl = sl_hits[0] if len(sl_hits) else pd.NaT
        first_vb = window.index[-1] if not pd.isna(t1) else pd.NaT

        candidates: dict[str, pd.Timestamp] = {}
        if not pd.isna(first_pt):
            candidates["pt"] = first_pt
        if not pd.isna(first_sl):
            candidates["sl"] = first_sl
        if not pd.isna(first_vb):
            candidates["vb"] = first_vb

        if not candidates:
            terminal = window.index[-1]
            reason = "vb"
        else:
            reason, terminal = min(candidates.items(), key=lambda kv: kv[1])

        ret = float(log_path.loc[terminal])
        if reason == "pt":
            label = 1
        elif reason == "sl":
            label = -1
        else:
            label = int(np.sign(ret)) if ret != 0 else 0

        out_t1.append(terminal)
        out_ret.append(ret)
        out_bin.append(label)
        pt_levels.append(p0 * np.exp(s * pt_threshold) if pt_threshold is not None else np.nan)
        sl_levels.append(p0 * np.exp(s * sl_threshold) if sl_threshold is not None else np.nan)

    labels = pd.DataFrame(
        {"t1": out_t1, "ret": out_ret, "bin": out_bin},
        index=events.index,
    )
    return TripleBarrierLabels(
        labels=labels,
        pt_levels=pd.Series(pt_levels, index=events.index, name="pt"),
        sl_levels=pd.Series(sl_levels, index=events.index, name="sl"),
    )


# ---------------------------------------------------------------------------
# Sample uniqueness (AFML §4.4)
# ---------------------------------------------------------------------------


def num_concurrent_events(
    price_index: pd.Index,
    t1: pd.Series,
) -> pd.Series:
    """Count of label intervals overlapping each price-index timestamp.

    Implements AFML eq. (4.1). For each timestamp ``t`` in
    ``price_index``, counts how many event intervals ``[t0, t1]`` cover
    ``t``.
    """
    if not price_index.is_monotonic_increasing:
        raise ValueError("price_index must be monotonically increasing")
    counts = pd.Series(0, index=price_index, dtype=int)
    for t0, t1_val in t1.items():
        if pd.isna(t1_val):
            continue
        try:
            counts.loc[t0:t1_val] += 1
        except KeyError:
            continue
    return counts


def average_uniqueness(t1: pd.Series, price_index: pd.Index) -> pd.Series:
    """Per-event average uniqueness (AFML eq. 4.2).

    For each event, returns the mean of ``1 / num_concurrent_events``
    over its lifespan. Values lie in (0, 1] with 1 = no overlap.
    """
    counts = num_concurrent_events(price_index, t1)
    inv = 1.0 / counts.where(counts > 0, np.nan)
    out = pd.Series(np.nan, index=t1.index, dtype=float)
    for t0, t1_val in t1.items():
        if pd.isna(t1_val):
            continue
        try:
            window = inv.loc[t0:t1_val]
        except KeyError:
            continue
        if window.empty:
            continue
        out.loc[t0] = float(window.mean())
    return out


def sample_weights(
    t1: pd.Series,
    price_index: pd.Index,
    returns: pd.Series | None = None,
) -> pd.Series:
    """Sample weights from average uniqueness (AFML §4.4).

    When ``returns`` is provided, weights are scaled by absolute log
    return per AFML §4.5 (return-attribution weighting). Final weights
    are normalized to sum to ``len(t1)`` so an unweighted mean still has
    expected value equal to a uniformly-weighted mean.
    """
    avg_u = average_uniqueness(t1, price_index)
    weights = avg_u * returns.reindex(t1.index).abs() if returns is not None else avg_u
    weights = weights.replace([np.inf, -np.inf], np.nan)
    finite = weights.dropna()
    if finite.empty or finite.sum() <= 0:
        return weights.fillna(0.0)
    scale = len(t1) / finite.sum()
    return (weights * scale).fillna(0.0)
