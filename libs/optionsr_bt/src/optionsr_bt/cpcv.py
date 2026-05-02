"""Combinatorial Purged Cross-Validation (Lopez de Prado). Phase 1."""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class CPCVConfig:
    """CPCV parameters.

    Locked: CPCV positive AND DSR>0 AND PBO<0.5 are three of the eight
    quality gates blocking live deployment.
    """

    n_groups: int = 6
    n_test_groups: int = 2
    embargo_pct: float = 0.01


def run_cpcv(config: CPCVConfig) -> object:
    """Run CPCV. Phase 1 implementation."""
    raise NotImplementedError("run_cpcv — Phase 1")
