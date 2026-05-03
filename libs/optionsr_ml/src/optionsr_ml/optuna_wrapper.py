"""Optuna study wrapper. Phase 2 implementation."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass


@dataclass(frozen=True)
class StudyConfig:
    """Optuna study config."""

    study_name: str
    n_trials: int = 100
    direction: str = "maximize"
    seed: int = 42


def run_study(config: StudyConfig, objective: Callable[[object], float]) -> object:
    """Run an Optuna study. Phase 2 implementation."""
    raise NotImplementedError("optuna_wrapper.run_study — Phase 2")
