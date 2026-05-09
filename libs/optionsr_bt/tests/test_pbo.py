"""Tests for :mod:`optionsr_bt.pbo` (M11.3 Probability of Backtest Overfitting)."""

from __future__ import annotations

import sys
import time
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

# Ensure the M11.3 module is importable when running from the repo root.
_REPO_ROOT = Path(__file__).resolve().parents[3]
_BT_SRC = _REPO_ROOT / 'libs' / 'optionsr_bt' / 'src'
if str(_BT_SRC) not in sys.path:
    sys.path.insert(0, str(_BT_SRC))

from optionsr_bt.pbo import PBOConfig, PBOResult, compute_pbo  # noqa: E402


def test_pbo_no_edge() -> None:
    rng = np.random.default_rng(123)
    T, N = 160, 5
    data = rng.normal(0.0, 0.01, size=(T, N))
    # Tiny per-column jitter to break ties without creating a real edge.
    data = data + 1e-4 * rng.normal(0.0, 1.0, size=(T, N))
    df = pd.DataFrame(data, columns=[f's{i}' for i in range(N)])
    res = compute_pbo(df, PBOConfig(n_partitions=16))
    assert 0.30 <= res.pbo <= 0.70


def test_pbo_genuine_alpha() -> None:
    rng = np.random.default_rng(7)
    T, N = 160, 6
    base = rng.normal(0.0, 0.01, size=(T, N))
    # Strategy 0 has a strong, persistent positive drift across every period.
    base[:, 0] += 0.05
    df = pd.DataFrame(base, columns=[f's{i}' for i in range(N)])
    res = compute_pbo(df, PBOConfig(n_partitions=16))
    assert res.pbo < 0.1
    assert res.passed is True


def test_pbo_textbook_overfit() -> None:
    rng = np.random.default_rng(2024)
    S, N = 16, 8
    chunk = 10  # T = 160
    T = S * chunk

    data = np.zeros((T, N), dtype=float)
    # Each strategy gets a fixed random subset of S/2 = 8 partitions in which
    # it shows a strong positive drift; in its other 8 partitions it shows a
    # symmetric negative drift. Across the full sample every strategy is
    # mean-zero — only the IS half it was lucky on looks attractive.
    for j in range(N):
        positive_parts = set(rng.choice(S, size=S // 2, replace=False).tolist())
        for p in range(S):
            sl = slice(p * chunk, (p + 1) * chunk)
            sign = 1.0 if p in positive_parts else -1.0
            data[sl, j] = sign * 0.05 + 1e-5 * rng.normal(size=chunk)

    df = pd.DataFrame(data, columns=[f's{i}' for i in range(N)])
    res = compute_pbo(df, PBOConfig(n_partitions=S))
    assert res.pbo > 0.9


def test_pbo_runtime_S16() -> None:
    rng = np.random.default_rng(0)
    T, N = 160, 5
    df = pd.DataFrame(
        rng.normal(0.0, 0.01, size=(T, N)),
        columns=[f's{i}' for i in range(N)],
    )
    t0 = time.perf_counter()
    compute_pbo(df, PBOConfig(n_partitions=16))
    elapsed = time.perf_counter() - t0
    assert elapsed < 30.0


def test_pbo_partition_count_must_be_even() -> None:
    df = pd.DataFrame(np.zeros((150, 4)))
    with pytest.raises(ValueError):
        compute_pbo(df, PBOConfig(n_partitions=15))


def test_pbo_T_must_divide_S() -> None:
    df = pd.DataFrame(np.zeros((159, 4)))
    with pytest.raises(ValueError):
        compute_pbo(df, PBOConfig(n_partitions=16))


def test_pbo_returns_dataclass_shape() -> None:
    rng = np.random.default_rng(5)
    df = pd.DataFrame(
        rng.normal(0.0, 0.01, size=(160, 4)),
        columns=[f's{i}' for i in range(4)],
    )
    res = compute_pbo(df, PBOConfig(n_partitions=16))
    assert isinstance(res, PBOResult)
    expected = {
        'pbo', 'n_combinations', 'median_logit',
        'n_strategies', 'passed', 'rank_distribution',
    }
    assert expected <= set(res.__dataclass_fields__.keys())
    assert len(expected) == 6
