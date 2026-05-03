"""Walk-forward harness. Phase 1 implementation."""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class WalkForwardConfig:
    """Walk-forward parameters.

    Locked rule: 4 of 4 folds must be positive for a strategy to clear the
    walk-forward gate (one of the eight quality gates).
    """

    n_folds: int = 4
    train_window_bars: int = 252 * 2
    test_window_bars: int = 252


def run_walk_forward(config: WalkForwardConfig) -> object:
    """Run a rolling-origin walk-forward. Phase 1 implementation."""
    raise NotImplementedError("run_walk_forward — Phase 1")
