"""OptionsR Regime Agent — the Macro / Strategy Desk.

Master Plan v2 §2.2. Classifies the current market regime at a 60s cadence
during RTH (5min off-hours), publishes an intraday stress context to
``Redis:regime:context:current`` (TTL 300s) and to the durable Postgres outbox,
persists every snapshot to ``regime_snapshots``, and emits ``regime_change``
events on label flips for Orchestrator-driven re-allocation.

Public submodules:
- :mod:`regime.policies` — :class:`RegimeSettings` policy bag.
- :mod:`regime.classifiers` — pure-function regime decision rules.
- :mod:`regime.data_adapters` — Massive / UW / news thin wrappers.
- :mod:`regime.redis_writer` — Redis ``regime:context:current`` writer with TTL.
- :mod:`regime.agent` — :class:`regime.agent.RegimeAgent`.
"""

from __future__ import annotations

__version__ = "0.1.0"
