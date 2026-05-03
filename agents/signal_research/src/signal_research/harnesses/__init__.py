"""Backtest + walk-forward harness stubs.

Wave-4 outside-in seam: these harnesses return **deterministic mock
results** so the agent's heartbeat + outbox + Redis wiring can be tested
end-to-end without dragging in `optionsr_backtest`'s data pipeline.

Quant-K replaces the stubs with real harness invocations in Wave-5; the
public dataclasses (:class:`HarnessRequest` / :class:`HarnessResult`) and
the function names (:func:`run_backtest`, :func:`run_walk_forward`) are
the contract.

Determinism: results are derived from a SHA-256 hash of the input
fields so the same request always produces the same metrics — critical
for replay tests and for the e2e idempotency assertions.
"""

from __future__ import annotations

from signal_research.harnesses.backtest import HarnessRequest, HarnessResult, run_backtest
from signal_research.harnesses.walk_forward import run_walk_forward

__all__ = [
    "HarnessRequest",
    "HarnessResult",
    "run_backtest",
    "run_walk_forward",
]
