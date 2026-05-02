"""Generate candidate hypotheses for a sleeve.

Three deterministic strategies plus an LLM-fallback. Each returns 0..N
:class:`Hypothesis` objects. The nightly loop runs them all, dedupes by
fingerprint, and trims to the per-sleeve cap (default 3).

Strategies:

- ``bayesian_local`` — small perturbation around the current locked
  values. Cheap, reliable, the one we trust most.
- ``performance_gap`` — find the gate that is closest to failing and
  propose a tweak to the parameter most associated with it.
- ``regime_shift`` — when realised vol over the last 30d differs from
  the training regime by more than 1.5x, propose adapting the relevant
  lookback / threshold.
- ``llm_fallback`` — Anthropic Claude generates a structured proposal.
  Token-budget capped per night so a model error cannot empty the wallet.
"""

from __future__ import annotations

import json
import logging
import os
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from typing import Any, Protocol

from optionsr_hypothesis.models import Hypothesis, ProposalSource
from optionsr_hypothesis.safety import SLEEVE_MUTABLE_PARAMS

logger = logging.getLogger(__name__)

DEFAULT_PER_SLEEVE_CAP = 3
DEFAULT_LLM_TOKEN_BUDGET = 20_000


@dataclass(frozen=True)
class SleeveSnapshot:
    """What the proposer needs to know about a sleeve to propose changes."""

    sleeve_id: str
    current_lock: dict[str, Any]
    last_30d_sharpe: float
    locked_sharpe: float
    closest_failing_gate: str | None
    realised_vol_30d: float
    training_regime_vol: float
    gate_observed: dict[str, float]


class LLMClient(Protocol):
    def propose(self, snapshot: SleeveSnapshot, *, max_tokens: int) -> dict[str, Any]: ...


# ---------------------------------------------------------------------------
# Strategy 1 — local Bayesian perturbation
# ---------------------------------------------------------------------------


def bayesian_local(snapshot: SleeveSnapshot) -> list[Hypothesis]:
    """Propose ±1 step on each numeric param in the current lock.

    The granularity of "one step" is hard-coded per param family. The
    intent is small, reversible nudges, not redesigns.
    """
    sleeve = snapshot.sleeve_id
    allowed = SLEEVE_MUTABLE_PARAMS.get(sleeve, frozenset())
    out: list[Hypothesis] = []
    for key in sorted(allowed):
        current = snapshot.current_lock.get(key)
        if not isinstance(current, (int, float)):
            continue
        step = _perturbation_step(key, current)
        if step == 0:
            continue
        for direction in (+1, -1):
            new_value = current + direction * step
            if isinstance(current, int):
                new_value = int(new_value)
            if not _value_sane(key, new_value):
                continue
            out.append(
                Hypothesis(
                    sleeve_id=sleeve,
                    source=ProposalSource.BAYESIAN,
                    param_delta={key: new_value},
                    rationale=(
                        f"Local perturbation: {key} {current}→{new_value}. "
                        f"Sleeve realised Sharpe last 30d={snapshot.last_30d_sharpe:.2f} vs "
                        f"locked {snapshot.locked_sharpe:.2f}."
                    ),
                    expected_improvement=0.05,
                    risk_to_existing_lock="low — single-coordinate, single-step nudge",
                )
            )
    return out


def _perturbation_step(key: str, current: float) -> float:
    """Tiny step sizes — bigger jumps belong to a quant, not the loop."""
    if "lookback" in key or "period" in key:
        return max(1, round(current * 0.1))
    if "delta" in key:
        return 0.05
    if "rsi" in key:
        return 5
    if "pct" in key or "weight" in key:
        return 0.05
    if "z" in key or "sigma" in key:
        return 0.25
    if "dte" in key:
        return 1
    if "minutes" in key:
        return 5
    if "bps" in key:
        return 1
    return max(1, round(abs(current) * 0.1)) if current else 0


def _value_sane(key: str, value: float) -> bool:
    if "rsi" in key and not 5 <= value <= 95:
        return False
    if "dte" in key and not 0 <= value <= 90:
        return False
    if "delta" in key and not 0.01 <= value <= 0.6:
        return False
    if "pct" in key and not 0.01 <= value <= 0.95:
        return False
    if "lookback" in key and not 2 <= value <= 504:
        return False
    return True


# ---------------------------------------------------------------------------
# Strategy 2 — performance-gap analysis
# ---------------------------------------------------------------------------


_GAP_TARGETS: dict[str, dict[str, frozenset[str]]] = {
    "hit_rate": {
        "any": frozenset({"rsi_lower", "rsi_upper", "delta_select", "dip_pct"}),
    },
    "sharpe": {
        "any": frozenset({"lookback", "ema_fib_variant", "ensemble_agreement_pct"}),
    },
    "max_dd": {
        "any": frozenset({"defensive_sigma", "delta_select", "premium_floor_bps"}),
    },
    "profit_factor": {
        "any": frozenset({"delta_select", "premium_floor_bps", "rsi_upper"}),
    },
}


def performance_gap(snapshot: SleeveSnapshot) -> list[Hypothesis]:
    gate = snapshot.closest_failing_gate
    if not gate:
        return []
    candidates = _GAP_TARGETS.get(gate, {}).get("any", frozenset())
    allowed = SLEEVE_MUTABLE_PARAMS.get(snapshot.sleeve_id, frozenset())
    targets = candidates & allowed
    out: list[Hypothesis] = []
    for key in sorted(targets):
        current = snapshot.current_lock.get(key)
        if not isinstance(current, (int, float)):
            continue
        new_value = _tighten(key, current)
        if new_value == current or not _value_sane(key, new_value):
            continue
        out.append(
            Hypothesis(
                sleeve_id=snapshot.sleeve_id,
                source=ProposalSource.GAP,
                param_delta={key: new_value},
                rationale=(
                    f"Closest failing gate '{gate}' "
                    f"(observed {snapshot.gate_observed.get(gate, 'n/a')}). "
                    f"Tightening {key} {current}→{new_value} should pull the metric closer."
                ),
                expected_improvement=0.08,
                risk_to_existing_lock="low/medium — directional tighten on a known-correlated knob",
            )
        )
    return out


def _tighten(key: str, current: float) -> float:
    if "rsi_upper" in key:
        return max(50, current - 5)
    if "rsi_lower" in key:
        return min(50, current + 5)
    if "delta" in key:
        return max(0.05, current - 0.05)
    if "ensemble_agreement_pct" in key:
        return min(0.95, current + 0.05)
    if "premium_floor_bps" in key:
        return current + 1
    if "defensive_sigma" in key:
        return max(0.5, current - 0.25)
    return current


# ---------------------------------------------------------------------------
# Strategy 3 — regime-shift detection
# ---------------------------------------------------------------------------


def regime_shift(snapshot: SleeveSnapshot) -> list[Hypothesis]:
    train_vol = snapshot.training_regime_vol
    real_vol = snapshot.realised_vol_30d
    if train_vol <= 0:
        return []
    ratio = real_vol / train_vol
    if 1 / 1.5 < ratio < 1.5:
        return []
    direction = "rising" if ratio > 1 else "falling"
    allowed = SLEEVE_MUTABLE_PARAMS.get(snapshot.sleeve_id, frozenset())
    out: list[Hypothesis] = []
    for key in sorted(allowed):
        if "lookback" not in key:
            continue
        current = snapshot.current_lock.get(key)
        if not isinstance(current, (int, float)):
            continue
        # In a vol-rising regime, shorten lookbacks to react faster.
        new_value = max(2, int(current * 0.7)) if ratio > 1 else int(current * 1.3)
        if new_value == current or not _value_sane(key, new_value):
            continue
        out.append(
            Hypothesis(
                sleeve_id=snapshot.sleeve_id,
                source=ProposalSource.REGIME,
                param_delta={key: new_value},
                rationale=(
                    f"Realised 30d vol {real_vol:.2%} vs training {train_vol:.2%} "
                    f"(ratio {ratio:.2f}, {direction}). "
                    f"Adapting {key} {current}→{new_value}."
                ),
                expected_improvement=0.07,
                risk_to_existing_lock="medium — single-coordinate, regime-justified change",
            )
        )
    return out


# ---------------------------------------------------------------------------
# Strategy 4 — LLM fallback (Claude Opus, structured output)
# ---------------------------------------------------------------------------


_LLM_SYSTEM = (
    "You are a senior quant proposing one parameter perturbation for a sleeve. "
    "Return strict JSON: {\"param_delta\": {key: value}, \"rationale\": str, "
    "\"risk\": str, \"expected_improvement\": float}. Only mutate keys from the "
    "allowlist. Do NOT touch gate thresholds. Keep the change small."
)


def llm_fallback(
    snapshot: SleeveSnapshot,
    *,
    client: LLMClient | None,
    token_budget: int,
) -> list[Hypothesis]:
    if client is None or token_budget <= 0:
        return []
    try:
        proposal = client.propose(snapshot, max_tokens=min(token_budget, 1200))
    except Exception as exc:  # noqa: BLE001
        logger.warning("LLM proposer failed for %s: %s", snapshot.sleeve_id, exc)
        return []
    delta = proposal.get("param_delta") or {}
    if not isinstance(delta, dict) or not delta:
        return []
    allowed = SLEEVE_MUTABLE_PARAMS.get(snapshot.sleeve_id, frozenset())
    cleaned = {k: v for k, v in delta.items() if k in allowed}
    if not cleaned:
        return []
    rationale = str(proposal.get("rationale") or "LLM-generated proposal")[:1900]
    risk = str(proposal.get("risk") or "LLM-rated risk unknown")
    try:
        ei = float(proposal.get("expected_improvement", 0.05))
    except (TypeError, ValueError):
        ei = 0.05
    ei = max(-0.5, min(0.5, ei))
    return [
        Hypothesis(
            sleeve_id=snapshot.sleeve_id,
            source=ProposalSource.LLM,
            param_delta=cleaned,
            rationale=rationale,
            expected_improvement=ei,
            risk_to_existing_lock=risk,
        )
    ]


class AnthropicLLM:  # pragma: no cover — exercised in production only
    """Default :class:`LLMClient` backed by the Anthropic SDK."""

    def __init__(self, *, model: str = "claude-opus-4-7", api_key: str | None = None) -> None:
        from anthropic import Anthropic

        self._client = Anthropic(api_key=api_key or os.environ.get("ANTHROPIC_API_KEY"))
        self._model = model

    def propose(self, snapshot: SleeveSnapshot, *, max_tokens: int) -> dict[str, Any]:
        sleeve = snapshot.sleeve_id
        allowed = sorted(SLEEVE_MUTABLE_PARAMS.get(sleeve, frozenset()))
        user = json.dumps(
            {
                "sleeve": sleeve,
                "current_lock": snapshot.current_lock,
                "allowlist": allowed,
                "last_30d_sharpe": snapshot.last_30d_sharpe,
                "locked_sharpe": snapshot.locked_sharpe,
                "closest_failing_gate": snapshot.closest_failing_gate,
                "regime_vol_ratio": (
                    snapshot.realised_vol_30d / snapshot.training_regime_vol
                    if snapshot.training_regime_vol
                    else None
                ),
            }
        )
        msg = self._client.messages.create(
            model=self._model,
            max_tokens=max_tokens,
            system=_LLM_SYSTEM,
            messages=[{"role": "user", "content": user}],
        )
        text = "".join(
            block.text if hasattr(block, "text") else "" for block in msg.content
        )
        try:
            return json.loads(text)
        except json.JSONDecodeError:
            return {}


# ---------------------------------------------------------------------------
# Top-level entry point
# ---------------------------------------------------------------------------


def propose_for_sleeve(
    snapshot: SleeveSnapshot,
    *,
    llm: LLMClient | None = None,
    llm_token_budget: int = DEFAULT_LLM_TOKEN_BUDGET,
    cap: int = DEFAULT_PER_SLEEVE_CAP,
) -> list[Hypothesis]:
    """Run all strategies, dedupe by fingerprint, return top ``cap``."""
    all_proposals: list[Hypothesis] = []
    all_proposals.extend(bayesian_local(snapshot))
    all_proposals.extend(performance_gap(snapshot))
    all_proposals.extend(regime_shift(snapshot))
    all_proposals.extend(llm_fallback(snapshot, client=llm, token_budget=llm_token_budget))

    seen: set[str] = set()
    unique: list[Hypothesis] = []
    for h in all_proposals:
        fp = h.fingerprint()
        if fp in seen:
            continue
        seen.add(fp)
        unique.append(h)

    # Stable order: bayesian first (most trusted), then gap, regime, llm.
    priority = {
        ProposalSource.BAYESIAN: 0,
        ProposalSource.GAP: 1,
        ProposalSource.REGIME: 2,
        ProposalSource.LLM: 3,
    }
    unique.sort(key=lambda h: (priority[h.source], -h.expected_improvement))
    return unique[:cap]


def propose_for_all_sleeves(
    snapshots: Iterable[SleeveSnapshot],
    *,
    llm: LLMClient | None = None,
    llm_token_budget: int = DEFAULT_LLM_TOKEN_BUDGET,
    cap_per_sleeve: int = DEFAULT_PER_SLEEVE_CAP,
) -> list[Hypothesis]:
    out: list[Hypothesis] = []
    remaining = llm_token_budget
    for snap in snapshots:
        budget = max(0, remaining)
        proposals = propose_for_sleeve(
            snap, llm=llm, llm_token_budget=budget, cap=cap_per_sleeve
        )
        out.extend(proposals)
        # Approximate token spend so we stop calling the LLM if exhausted.
        remaining -= 1500 * sum(1 for p in proposals if p.source == ProposalSource.LLM)
    return out


def hypothesis_summary(proposals: Sequence[Hypothesis]) -> dict[str, int]:
    """For logging — count by source."""
    counts: dict[str, int] = {}
    for h in proposals:
        counts[h.source.value] = counts.get(h.source.value, 0) + 1
    return counts
