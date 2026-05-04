"""Quick sanity backtest hook for a :class:`TradeProposal`.

The full kernel/replay infra is not required for the Phase 6.5 MVP — we
only need a deterministic, fast sanity check that surfaces obviously
broken theses (e.g. negative edge, sub-week holding window with no
gamma engine). When the kernel becomes available the stub flag flips to
``False`` and the synthetic numbers are replaced by replay output.

The deterministic synthetic curve is a function of:

- ``expected_edge_bps`` from the proposal — drives mean drift.
- ``expected_holding_period_days`` — sets the sample length.
- A jitter seeded by ``proposal.id`` so the report is stable across
  reads (operator can refresh the page without seeing different
  numbers).
"""

from __future__ import annotations

import hashlib
import math
from dataclasses import dataclass

from .models import SanityReport, TradeProposal


@dataclass(frozen=True)
class SanityConfig:
    """Tunables for the synthetic sanity simulation."""

    horizon_days: int = 30
    daily_vol_bps: float = 25.0  # synthetic daily P&L vol per dollar of debit
    annualisation: float = 252.0


def _seed_for(proposal_id: str) -> int:
    """Stable 32-bit seed derived from the proposal id."""
    digest = hashlib.sha256(proposal_id.encode("utf-8")).digest()
    return int.from_bytes(digest[:4], "big") & 0x7FFFFFFF


def _synthetic_curve(
    *,
    edge_bps: float,
    horizon_days: int,
    daily_vol_bps: float,
    seed: int,
) -> list[float]:
    """Generate a deterministic P&L curve in basis points per day.

    We avoid numpy here so the Lab service has a tiny dep surface. The
    curve is a sinusoid + linear drift; the seed shifts the phase.
    """
    drift = edge_bps / max(horizon_days, 1)
    out: list[float] = []
    cum = 0.0
    for t in range(horizon_days):
        phase = ((seed >> (t % 16)) & 0xFF) / 255.0
        # Sinusoidal noise scaled to daily_vol_bps.
        noise = math.sin(2 * math.pi * (t / horizon_days) + phase) * daily_vol_bps
        cum += drift + noise * 0.25  # dampen noise relative to drift
        out.append(cum)
    return out


def _curve_metrics(
    curve: list[float], horizon_days: int, annualisation: float
) -> tuple[float, float]:
    """Compute (sharpe, max_drawdown_fraction) from a cumulative curve."""
    if len(curve) < 2:
        return 0.0, 0.0
    daily = [curve[0]] + [curve[i] - curve[i - 1] for i in range(1, len(curve))]
    mean = sum(daily) / len(daily)
    var = sum((x - mean) ** 2 for x in daily) / max(len(daily) - 1, 1)
    std = math.sqrt(var)
    if std <= 1e-12:
        sharpe = 0.0
    else:
        sharpe = (mean / std) * math.sqrt(annualisation / max(horizon_days, 1) * horizon_days)
    peak = curve[0]
    max_dd = 0.0
    for v in curve:
        peak = max(peak, v)
        dd = peak - v
        if dd > max_dd:
            max_dd = dd
    # Convert bps drawdown to a clamped fraction.
    max_dd_pct = min(0.5, max(0.0, max_dd / 10_000.0))
    return sharpe, max_dd_pct


def run_sanity_check(
    proposal: TradeProposal, config: SanityConfig | None = None
) -> SanityReport:
    """Run the synthetic 30-day sanity simulation.

    Returns a :class:`SanityReport` with ``is_stub=True`` until the
    kernel/replay infra is wired in.
    """
    cfg = config or SanityConfig()
    horizon = min(cfg.horizon_days, max(proposal.expected_holding_period_days, 5))
    seed = _seed_for(proposal.id)
    curve = _synthetic_curve(
        edge_bps=proposal.expected_edge_bps,
        horizon_days=horizon,
        daily_vol_bps=cfg.daily_vol_bps,
        seed=seed,
    )
    sharpe, max_dd = _curve_metrics(curve, horizon, cfg.annualisation)
    return SanityReport(
        edge_bps=float(curve[-1]) if curve else 0.0,
        sharpe=round(sharpe, 4),
        max_drawdown_pct=round(max_dd, 4),
        horizon_days=horizon,
        is_stub=True,
        notes=(
            "synthetic deterministic curve — kernel/replay not yet wired; "
            f"edge_bps={proposal.expected_edge_bps}"
        ),
    )
