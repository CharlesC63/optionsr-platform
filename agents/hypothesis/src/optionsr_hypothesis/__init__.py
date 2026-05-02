"""OptionsR Hypothesis Agent — the Alpha Research Desk.

Per Master Plan v2 §2.3, the Hypothesis Agent generates candidate trade
proposals by dispatching a regime-aware fan-out to each active sleeve's
scanner module on every market-data tick (or every 30s during RTH).

Every candidate is:

1. Persisted to ``candidate_signals`` (Postgres, see migration 0009) with
   ``UNIQUE(trade_id) ON CONFLICT DO NOTHING`` for replay safety.
2. Batched into a ``candidate_signal_batch`` v2 message and published on
   the durable outbox to Risk, with ``schema_version=2`` so per-candidate
   greeks and bid/ask spread (Wave-3 F-F-03) ship downstream.

When a sleeve scanner detects an unusual setup it can request offline
backtesting via ``sleeve_research_request`` v1 (this agent's dedicated
NEW schema), durably published to Signal Research.
"""

from __future__ import annotations

__version__ = "0.1.0"

__all__ = ["__version__"]
