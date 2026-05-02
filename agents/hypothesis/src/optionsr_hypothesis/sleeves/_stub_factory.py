"""Helpers shared by the 12 sleeve stub scanners.

The sleeve fine-tuning swarm will replace each sleeve's ``scan()`` with
real model logic. Until then, every stub uses :func:`build_stub_candidate`
to produce schema-valid, deterministic candidates so Risk and Execution
can validate the v2 candidate pipeline.

Determinism: the candidate ``trade_id`` is derived from
``uuid.uuid5(NAMESPACE, deterministic_key)`` so replays are bit-identical.
"""

from __future__ import annotations

import hashlib
import uuid
from collections.abc import Mapping
from typing import Any

from optionsr_hypothesis.candidates import Candidate, LegHint, StrategyType, fmt_decimal

# A stable namespace UUID for trade_id derivation. Any UUID4 works; we pick
# a fixed one so this module is reproducible across imports.
NAMESPACE_TRADE = uuid.UUID("9c0fb1e4-5d3a-4d99-9a4f-4ff1f8e6e9b1")


def deterministic_trade_id(*parts: object) -> uuid.UUID:
    """Derive a UUID5 from string-coerced parts."""
    key = "|".join(str(p) for p in parts)
    return uuid.uuid5(NAMESPACE_TRADE, key)


def deterministic_features(seed_str: str) -> dict[str, float]:
    """Deterministically pick a small feature dict from *seed_str*.

    Used by stubs when ``MarketState.features[underlying]`` is empty —
    which is the default in tests.
    """
    h = hashlib.sha256(seed_str.encode("utf-8")).digest()
    # Map first 4 bytes to a [0,1] float for "score-ish" determinism.
    score = (int.from_bytes(h[:4], "big") % 10_000) / 10_000.0
    return {
        "ensemble_score": 10.0 + score * 5.0,  # 10..15
        "p_win_base": 0.55 + score * 0.20,  # 0.55..0.75
        "ev_per_dollar": 0.05 + score * 0.10,  # 0.05..0.15
        "delta": 0.30 + score * 0.20,  # 0.30..0.50
        "vega": 0.05 + score * 0.05,  # 0.05..0.10
        "spread_pct": 0.03 + score * 0.07,  # 0.03..0.10
        "debit": 1.00 + score * 1.50,  # 1.00..2.50
        "kelly_fraction": 0.10 + score * 0.15,  # 0.10..0.25
        "expected_mid": 1.00 + score * 1.50,
    }


def build_stub_candidate(
    *,
    sleeve_id: str,
    underlying: str,
    rank: int,
    strategy_type: StrategyType,
    target_dte: int,
    legs: tuple[LegHint, ...],
    features: Mapping[str, float] | None = None,
    seed: str | None = None,
    n_live_trades: int = 0,
) -> Candidate:
    """Construct a schema-valid Candidate from a feature dict.

    Args:
        sleeve_id: Sleeve emitting the candidate. Must equal the calling
            scanner's ``id``.
        underlying: Underlying symbol.
        rank: Scanner-local rank, 1-based.
        strategy_type: Combo type (one of the enum values).
        target_dte: Target days to expiry.
        legs: Leg hints describing the combo.
        features: Optional feature override; defaults to deterministic
            values keyed off *seed* (or ``f"{sleeve_id}|{underlying}"``).
        seed: Override seed for deterministic features.
        n_live_trades: Live-trade count carried in the internal payload
            (Risk consumes it for sizing-tier selection).
    """
    seed_str = seed or f"{sleeve_id}|{underlying}|{rank}"
    f: Mapping[str, Any] = features or deterministic_features(seed_str)

    return Candidate(
        trade_id=deterministic_trade_id(sleeve_id, underlying, rank, target_dte),
        signal_id=f"{sleeve_id.lower()}-stub-{underlying.lower()}",
        sleeve_id=sleeve_id,
        underlying=underlying,
        strategy_type=strategy_type,
        expected_ev_per_dollar=fmt_decimal(f["ev_per_dollar"]),
        p_win_base=fmt_decimal(f["p_win_base"]),
        ensemble_score=fmt_decimal(f["ensemble_score"]),
        rank=rank,
        target_dte=target_dte,
        signal_legs_hint=list(legs),
        ema_stack_aligned=True,
        tenor_matched=True,
        uw_filters_passed=True,
        delta_per_contract=fmt_decimal(f["delta"]),
        vega_per_contract=fmt_decimal(f["vega"]),
        bid_ask_spread_pct=fmt_decimal(f["spread_pct"]),
        debit_per_contract=fmt_decimal(f["debit"]),
        contract_multiplier=100,
        kelly_fraction=fmt_decimal(f["kelly_fraction"]),
        expected_mid=fmt_decimal(f["expected_mid"]),
        n_live_trades=n_live_trades,
    )


__all__ = [
    "build_stub_candidate",
    "deterministic_features",
    "deterministic_trade_id",
]
