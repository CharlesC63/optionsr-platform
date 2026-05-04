"""Backtest harness — Wave-4 deterministic mock.

Public contract (do NOT break in Wave-5):

- :class:`HarnessRequest`: Input dataclass carrying ``sleeve_id``,
  ``strategy_id``, ``regime_filter``, and ``lookback_days``.
- :class:`HarnessResult`: Output dataclass with the metrics that flow
  onto :file:`signal_research_finding.v1.json`.
- :func:`run_backtest`: Returns a :class:`HarnessResult`.

Determinism: metrics are derived from a SHA-256 hash of the request
fields.  Same input → same output.  This lets the agent's e2e idempotency
tests hash a finding and assert ``ON CONFLICT DO NOTHING`` collapses
duplicate emissions onto one row.

Why not call the real harness?  Wave-4 is the **outside-in** wave: we
prove the heartbeat + Redis sub + outbox + Postgres write path is wired
end-to-end before Quant-K plumbs the real ``optionsr_backtest`` engine.
"""

from __future__ import annotations

import hashlib
import logging
import struct
from dataclasses import dataclass

logger = logging.getLogger(__name__)

# Harness identifier baked into every finding emitted by this module.
# Quant-K's Wave-5 replacement should bump this to ``"backtest.v2"`` so
# downstream consumers can distinguish stub-era findings from real ones.
HARNESS_ID: str = "backtest.v1"


@dataclass(frozen=True)
class HarnessRequest:
    """Input to a single harness run.

    Attributes:
        sleeve_id: Sleeve owning the strategy (e.g. ``"A"``, ``"B3"``).
        strategy_id: Stable strategy identifier (e.g. ``"A.ema_stack.v3"``).
        regime_filter: Regime tuple/string the strategy is conditioned on
            (``"unconditional"`` for none).
        lookback_days: Trailing trading-day window for the harness.
        evidence: Optional evidence payload from a sleeve_research_request
            (forwarded verbatim into the seed for determinism).
    """

    sleeve_id: str
    strategy_id: str
    regime_filter: str
    lookback_days: int
    evidence: str = ""


@dataclass(frozen=True)
class HarnessResult:
    """Output of a single harness run.

    Field names match the corresponding ``signal_research_finding`` schema
    fields exactly (so :class:`SignalResearchAgent._build_payload` can
    forward them with no renaming).

    Attributes:
        n_trades: Distinct trades observed in the sample.
        win_rate: Empirical win rate in [0, 1].
        avg_R: Average R-multiple (per-unit-of-risk).
        sharpe: Annualised Sharpe ratio.
        max_dd: Max drawdown as a positive fraction of equity.
        kelly_fraction: Implied Kelly fraction in [0, 1].
        deflated_sharpe: Optional deflated (PBO-aware) Sharpe.
        pbo: Optional Probability of Backtest Overfitting in [0, 1].
        harness_id: Identifier of the harness that produced this result.
    """

    n_trades: int
    win_rate: float
    avg_R: float  # noqa: N815 — schema field is camelCase per Lead Quant convention
    sharpe: float
    max_dd: float
    kelly_fraction: float
    deflated_sharpe: float | None
    pbo: float | None
    harness_id: str


def _seed_bytes(request: HarnessRequest) -> bytes:
    """Return a SHA-256 digest of *request*'s deterministic fields."""
    payload = (
        f"{request.sleeve_id}|{request.strategy_id}|"
        f"{request.regime_filter}|{request.lookback_days}|{request.evidence}"
    )
    return hashlib.sha256(payload.encode("utf-8")).digest()


def _u32(seed: bytes, offset: int) -> int:
    """Read a little-endian uint32 out of *seed* at *offset* (mod len)."""
    chunk = seed[offset : offset + 4]
    if len(chunk) < 4:
        chunk = (chunk + b"\x00\x00\x00\x00")[:4]
    return int(struct.unpack("<I", chunk)[0])


def _scaled(seed: bytes, offset: int, lo: float, hi: float) -> float:
    """Map ``_u32(seed, offset) → [lo, hi]`` linearly."""
    raw = _u32(seed, offset)
    frac = raw / 0xFFFFFFFF
    return lo + frac * (hi - lo)


def run_backtest(request: HarnessRequest) -> HarnessResult:
    """Run the deterministic-mock backtest harness.

    Args:
        request: The harness request.

    Returns:
        A deterministic :class:`HarnessResult` derived from the SHA-256
        hash of the request fields.  Same input → same output.

    Notes:
        Distributions are picked to span the four Lock-12 confidence
        tiers across the input space so e2e tests can exercise every
        branch of :func:`signal_research.policies.classify_tier` simply
        by varying ``strategy_id``.
    """
    seed = _seed_bytes(request)

    # Trade count scales with lookback_days but bottoms out at 5 to keep
    # tier_1 / tier_2 promotion gates exercisable in unit tests.
    n_trades_base = 5 + (_u32(seed, 0) % 200)
    n_trades = int(n_trades_base * max(request.lookback_days, 1) / 252)
    n_trades = max(n_trades, 5)

    win_rate = round(_scaled(seed, 4, 0.30, 0.75), 4)
    avg_r = round(_scaled(seed, 8, -0.20, 1.20), 4)
    sharpe = round(_scaled(seed, 12, -0.50, 2.20), 4)
    max_dd = round(_scaled(seed, 16, 0.05, 0.45), 4)

    # Implied Kelly: standard `(p*b - q)/b` with simplifying assumptions
    # (b == 1, q = 1 - p). Negative implied Kelly is clamped to 0 because
    # we never advertise a short-the-strategy Kelly via this stub.
    p = win_rate
    raw_kelly = max(0.0, 2 * p - 1.0)
    kelly_fraction = round(min(raw_kelly, 0.95), 4)

    # Optional metrics — deflated_sharpe is a haircut on raw sharpe.
    deflated_sharpe = round(sharpe - 0.20, 4) if sharpe >= 0 else None
    pbo = round(_scaled(seed, 20, 0.05, 0.45), 4)

    result = HarnessResult(
        n_trades=n_trades,
        win_rate=win_rate,
        avg_R=avg_r,
        sharpe=sharpe,
        max_dd=max_dd,
        kelly_fraction=kelly_fraction,
        deflated_sharpe=deflated_sharpe,
        pbo=pbo,
        harness_id=HARNESS_ID,
    )
    logger.debug(
        "backtest_harness_complete",
        extra={
            "strategy_id": request.strategy_id,
            "sleeve_id": request.sleeve_id,
            "n_trades": result.n_trades,
            "sharpe": result.sharpe,
        },
    )
    return result
