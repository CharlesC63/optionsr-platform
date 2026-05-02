"""OptionsR Signal Research Agent — the Quant Research Desk.

Master Plan v2 §2.4: Signal Research consumes ``signal_library_update`` (v2,
schema-additive bump from Wave 3), ``regime_context`` (snapshot + intraday
context), and ``sleeve_research_request`` (Hypothesis-issued ablation
requests). It drives a backtest + walk-forward harness against candidate
strategies and emits ``signal_research_finding`` to:

- Hypothesis Agent (lifecycle bookkeeping)
- Monitor Agent (decay context for already-validated signals)
- Orchestrator (allocation history)

Lock 12 mapping: ``confidence_tier`` ∈ {TIER_1..TIER_4} maps to Kelly tiers
{research, validated, proven, high_conviction} with Kelly fractions
{0.125, 0.25, 0.50, 0.75}. Full-Kelly (1.00) is **never** authorised.

Public submodules:
- :mod:`signal_research.policies` — pydantic-settings policy bag + enums.
- :mod:`signal_research.findings_persistence` — durable findings ledger.
- :mod:`signal_research.harnesses` — backtest + walk-forward stubs (Wave-4
  outside-in seam: deterministic mock results until Quant-K wires the real
  harness in Wave-5).
- :mod:`signal_research.agent` — :class:`signal_research.agent.SignalResearchAgent`.
"""

from __future__ import annotations

__version__ = "0.1.0"
