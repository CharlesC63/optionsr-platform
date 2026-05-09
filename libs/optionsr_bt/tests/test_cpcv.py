"""Unit tests for combinatorial purged cross-validation (M11.2).

References
----------
López de Prado, *Advances in Financial Machine Learning* (2018), §12.5
(CPCV) and §7.4 (purge & embargo).
"""

from __future__ import annotations

from math import comb

import numpy as np
import pandas as pd
import pytest

from optionsr_bt.cpcv import (
    CPCVConfig,
    CPCVResult,
    CPCVSplit,
    generate_splits,
    run_cpcv,
)


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


@pytest.fixture
def times_1000() -> pd.DatetimeIndex:
    """1000 daily-spaced timestamps."""
    return pd.date_range("2020-01-01", periods=1000, freq="D")


@pytest.fixture
def times_300() -> pd.DatetimeIndex:
    """300 hourly timestamps (small fixture for fast tests)."""
    return pd.date_range("2020-01-01", periods=300, freq="h")


@pytest.fixture
def cfg_default() -> CPCVConfig:
    return CPCVConfig()  # n_groups=6, n_test_groups=2, embargo_pct=0.01


# ---------------------------------------------------------------------------
# Test 1: C(N, k) splits generated
# ---------------------------------------------------------------------------


def test_n_combinations_is_C_N_k(times_300, cfg_default):
    """C(6, 2) = 15 combinations expected."""
    result = generate_splits(times_300, label_horizons=None, config=cfg_default)
    assert isinstance(result, CPCVResult)
    assert len(result.splits) == comb(cfg_default.n_groups, cfg_default.n_test_groups)
    assert len(result.splits) == 15
    # combination_ids are unique and dense.
    ids = [s.combination_id for s in result.splits]
    assert ids == list(range(15))
    # n_paths = C(N-1, k-1) = C(5, 1) = 5
    assert result.n_paths == 5


# ---------------------------------------------------------------------------
# Test 2: each observation appears in exactly C(N-1, k-1) test sets
# ---------------------------------------------------------------------------


def test_obs_in_test_count_equals_paths(times_300, cfg_default):
    result = generate_splits(times_300, label_horizons=None, config=cfg_default)
    t = len(times_300)
    counts = np.zeros(t, dtype=int)
    for s in result.splits:
        counts[s.test_idx] += 1
    assert np.all(counts == result.n_paths)
    assert np.all(counts == comb(cfg_default.n_groups - 1, cfg_default.n_test_groups - 1))


# ---------------------------------------------------------------------------
# Test 3: train and test are disjoint in every split
# ---------------------------------------------------------------------------


def test_train_test_disjoint(times_300, cfg_default):
    result = generate_splits(times_300, label_horizons=None, config=cfg_default)
    for s in result.splits:
        overlap = np.intersect1d(s.train_idx, s.test_idx)
        assert overlap.size == 0, (
            f"combination {s.combination_id}: train/test overlap {overlap}"
        )
        # both must be subsets of [0, T)
        assert s.train_idx.min() >= 0
        assert s.test_idx.max() < len(times_300)


# ---------------------------------------------------------------------------
# Test 4: embargo of 1% on T=1000 removes 10 train obs adjacent to each test boundary
# ---------------------------------------------------------------------------


def test_embargo_removes_correct_count(times_1000):
    """T=1000, embargo_pct=0.01 → embargo=10 obs adjacent to each test boundary.

    We compare embargo=0% vs embargo=1% and check that the count of
    excluded training observations equals the expected embargo footprint.
    """
    t = len(times_1000)  # 1000

    cfg_no_embargo = CPCVConfig(n_groups=6, n_test_groups=2, embargo_pct=0.0)
    cfg_embargo = CPCVConfig(n_groups=6, n_test_groups=2, embargo_pct=0.01)

    res_no = generate_splits(times_1000, None, cfg_no_embargo)
    res_em = generate_splits(times_1000, None, cfg_embargo)

    embargo = int(0.01 * t)  # = 10

    # For each split, the training set under embargo must be smaller.
    # The exact removed count = sum over each contiguous test run of
    # (left_drop + right_drop), where each side drops `embargo`
    # observations clipped to [0, T).
    for s_no, s_em in zip(res_no.splits, res_em.splits):
        assert s_no.combination_id == s_em.combination_id
        # Train under embargo ⊆ Train without embargo.
        diff = np.setdiff1d(s_no.train_idx, s_em.train_idx)

        # Compute expected embargo footprint for this split's test_idx.
        sorted_test = np.sort(s_em.test_idx)
        breaks = np.where(np.diff(sorted_test) > 1)[0]
        starts = np.concatenate(([sorted_test[0]], sorted_test[breaks + 1]))
        ends = np.concatenate((sorted_test[breaks], [sorted_test[-1]]))

        expected_dropped = 0
        for ss, ee in zip(starts, ends):
            left_drop = int(ss) - max(0, int(ss) - embargo)
            right_drop = min(t, int(ee) + embargo + 1) - (int(ee) + 1)
            expected_dropped += left_drop + right_drop

        assert len(diff) == expected_dropped, (
            f"combo {s_em.combination_id}: dropped {len(diff)}, "
            f"expected {expected_dropped}"
        )

    # Sanity: when test groups are adjacent (e.g. groups 0,1) the left
    # boundary at t=0 has zero left-side embargo (clipped). When test
    # groups are interior and non-adjacent (e.g. groups 1,3) we get
    # 4 boundaries × 10 = 40 dropped per split.
    interior_split = next(
        s for s in res_em.splits if s.test_group_ids == (1, 3)
    )
    base_split = next(
        s for s in res_no.splits if s.test_group_ids == (1, 3)
    )
    diff = np.setdiff1d(base_split.train_idx, interior_split.train_idx)
    assert len(diff) == 4 * embargo == 40


# ---------------------------------------------------------------------------
# Test 5: purge removes training obs whose label_horizon overlaps test window
# ---------------------------------------------------------------------------


def test_purge_drops_overlapping_labels():
    """If label horizon of a training obs reaches into the test window, purge it.

    We construct ``T=120`` daily observations with a long label horizon
    of 5 days. Training obs in the 5 days *before* a test block must be
    purged, training obs strictly more than 5 days before must remain.
    """
    t = 120
    times = pd.date_range("2020-01-01", periods=t, freq="D")
    horizon = pd.Timedelta(days=5)
    label_horizons = pd.Series(times + horizon, index=range(t))

    cfg = CPCVConfig(n_groups=6, n_test_groups=2, embargo_pct=0.0)

    res_purge = generate_splits(times, label_horizons, cfg)
    res_no_purge = generate_splits(times, None, cfg)

    # For each split, confirm no surviving training obs has a horizon that
    # reaches into a test block.
    for s in res_purge.splits:
        sorted_test = np.sort(s.test_idx)
        breaks = np.where(np.diff(sorted_test) > 1)[0]
        starts = np.concatenate(([sorted_test[0]], sorted_test[breaks + 1]))
        ends = np.concatenate((sorted_test[breaks], [sorted_test[-1]]))
        for ss, ee in zip(starts, ends):
            block_t_min = times[int(ss)]
            block_h_max = label_horizons.iloc[int(ee)]
            for i in s.train_idx:
                t_i = times[int(i)]
                h_i = label_horizons.iloc[int(i)]
                # Non-overlap: h_i < block_t_min OR t_i > block_h_max
                assert (h_i < block_t_min) or (t_i > block_h_max), (
                    f"train obs {i} (t={t_i}, h={h_i}) overlaps test block "
                    f"[{block_t_min}, {block_h_max}]"
                )

    # And the purge should strictly remove some observations vs no-purge.
    n_purge = sum(len(s.train_idx) for s in res_purge.splits)
    n_no_purge = sum(len(s.train_idx) for s in res_no_purge.splits)
    assert n_purge < n_no_purge, "purge should remove at least one training obs"


# ---------------------------------------------------------------------------
# Test 6: synthetic leakage detection
# ---------------------------------------------------------------------------


def test_cpcv_detects_label_leakage():
    """Synthetic leakage detection (López de Prado §7.4 motivation).

    We use a memorising 1-NN regressor: prediction at obs ``j`` equals
    the label ``y[i]`` of the nearest training obs ``i`` (in feature
    space). The feature is white noise, so there is no real signal from
    feature → label.

    - **In-sample** (train = test = full set): the nearest neighbour of
      each obs is itself ⇒ MSE = 0 (perfect, but spurious).
    - **CPCV OOS**: the nearest training neighbour of a held-out obs is
      a different observation; its label is independent of the test
      label, so MSE ≈ Var(y).

    A correctly implemented CPCV must surface this gap, demonstrating
    that the in-sample "fit" was leakage / over-fitting rather than real
    predictive power.
    """
    rng = np.random.default_rng(42)
    t = 240
    times = pd.date_range("2020-01-01", periods=t, freq="D")

    y = pd.Series(rng.standard_normal(t), index=range(t), name="y")
    x = pd.Series(rng.standard_normal(t), index=range(t), name="x")  # white noise

    def fit_predict_1nn(train_idx: np.ndarray, test_idx: np.ndarray) -> pd.Series:
        x_tr = x.iloc[train_idx].values
        y_tr = y.iloc[train_idx].values
        x_te = x.iloc[test_idx].values
        # nearest neighbour in scalar feature space
        d = np.abs(x_te[:, None] - x_tr[None, :])
        nn = d.argmin(axis=1)
        preds = y_tr[nn]
        return pd.Series(preds, index=test_idx)

    cfg = CPCVConfig(n_groups=6, n_test_groups=2, embargo_pct=0.0)

    out = run_cpcv(times, fit_predict_1nn, label_horizons=None, config=cfg)

    # Build a per-obs OOS prediction by averaging the 5 path values.
    paths = out["paths"]
    assert len(paths) == 5
    oos_pred = pd.concat(paths, axis=1).mean(axis=1)
    oos_mse = float(np.mean((y.values - oos_pred.values) ** 2))

    # In-sample 1-NN with train == test: each obs's nearest neighbour is
    # itself ⇒ predictions = labels ⇒ MSE = 0.
    in_sample_pred = fit_predict_1nn(np.arange(t), np.arange(t)).values
    in_sample_mse = float(np.mean((y.values - in_sample_pred) ** 2))

    assert in_sample_mse < 1e-12, (
        f"expected zero in-sample MSE for 1-NN, got {in_sample_mse}"
    )
    # CPCV OOS MSE should be on the order of Var(y) ≈ 1 — at minimum
    # several orders of magnitude above in-sample. We use a generous
    # threshold of 0.5.
    assert oos_mse > 0.5, (
        f"CPCV failed to detect leakage: in_sample_mse={in_sample_mse}, "
        f"oos_mse={oos_mse}"
    )


# ---------------------------------------------------------------------------
# Extra structural tests
# ---------------------------------------------------------------------------


def test_run_cpcv_paths_cover_all_observations(times_300):
    """Every observation should be predicted in every backtest path."""
    cfg = CPCVConfig(n_groups=6, n_test_groups=2, embargo_pct=0.0)

    def fit_predict(train_idx, test_idx):
        # constant predictor = mean of test indices (deterministic, shape OK)
        return pd.Series(np.zeros(len(test_idx)), index=test_idx)

    out = run_cpcv(times_300, fit_predict, label_horizons=None, config=cfg)
    assert len(out["paths"]) == 5
    for p in out["paths"]:
        assert len(p) == len(times_300)
        assert not p.isna().any(), "every observation must be covered in every path"


def test_oos_predictions_dataframe_shape(times_300):
    cfg = CPCVConfig()

    def fit_predict(train_idx, test_idx):
        return pd.Series(np.full(len(test_idx), 1.0), index=test_idx)

    out = run_cpcv(times_300, fit_predict, label_horizons=None, config=cfg)
    df = out["oos_predictions"]
    assert df.shape == (len(times_300), 15)
    # Each obs should have exactly 5 non-NaN entries (= n_paths).
    non_nan_counts = df.notna().sum(axis=1)
    assert (non_nan_counts == 5).all()


def test_invalid_config_raises():
    times = pd.date_range("2020-01-01", periods=50, freq="D")
    with pytest.raises(ValueError):
        generate_splits(times, None, CPCVConfig(n_groups=6, n_test_groups=6))
    with pytest.raises(ValueError):
        generate_splits(times, None, CPCVConfig(n_groups=6, n_test_groups=2, embargo_pct=1.5))


def test_unsorted_times_raises():
    times = pd.DatetimeIndex(
        ["2020-01-02", "2020-01-01", "2020-01-03", "2020-01-04"] * 10
    )
    with pytest.raises(ValueError):
        generate_splits(times, None, CPCVConfig())
