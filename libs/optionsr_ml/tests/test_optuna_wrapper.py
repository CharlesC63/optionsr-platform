"""Tests for the Optuna sweep wrapper.

The integration test injects a synthetic kernel via ``sweep_fn=`` so the suite
is hermetic and does not require Modal, S3, or a real sleeve runner.
"""

from __future__ import annotations

import json
import math
import sys
import time
from collections.abc import Sequence
from pathlib import Path
from typing import Any

import pandas as pd
import pytest
from optionsr_ml.optuna_wrapper import (
    DEFAULT_BEST_PARAMS_ROOT,
    OptunaStudyConfig,
    StudyResult,
    _aggregate_metric,
    _parse_search_space_json,
    _resolve_default_search_space,
    main,
    run_optuna_study,
)


def _synthetic_sweep(
    sleeve: str,
    universe: Sequence[str],
    param_grid: Sequence[dict[str, Any]],
    folds: Sequence[tuple[str, str]],
    *,
    kernel_mode: str = "synthetic",
) -> pd.DataFrame:
    """Cheap sweep stub: Sharpe peaks at atr_mult_stop=2.0, rr_target=1.0."""

    rows: list[dict[str, Any]] = []
    for params in param_grid:
        atr = float(params.get("atr_mult_stop", 2.0))
        rr = float(params.get("rr_target", 1.0))
        max_hold = int(params.get("max_hold_days", 3))
        sharpe = 1.5 - (atr - 2.0) ** 2 - 0.3 * (rr - 1.0) ** 2 - 0.05 * abs(max_hold - 3)
        for symbol in universe:
            for fold in folds:
                rows.append(
                    {
                        "sleeve": sleeve,
                        "symbol": symbol,
                        "fold_start": fold[0],
                        "fold_end": fold[1],
                        "params": params,
                        "kernel_mode": kernel_mode,
                        "sharpe": sharpe,
                        "hit_rate": 0.55,
                        "pnl": 0.1 * sharpe,
                        "profit_factor": 1.0 + max(sharpe, 0.0),
                        "t_stat": 2.0 * sharpe,
                    }
                )
    return pd.DataFrame.from_records(rows)


def _nan_sweep(*_args: Any, **_kwargs: Any) -> pd.DataFrame:
    return pd.DataFrame.from_records([{"sleeve": "stub", "sharpe": float("nan")}])


@pytest.fixture
def search_space() -> dict[str, tuple[Any, ...]]:
    return {
        "atr_mult_stop": (1.0, 3.0, "float"),
        "rr_target": (0.5, 1.5, "float"),
        "max_hold_days": (1, 5, "int"),
    }


def test_aggregate_metric_handles_empty_frame() -> None:
    assert math.isnan(_aggregate_metric(pd.DataFrame(), "sharpe"))


def test_aggregate_metric_raises_on_missing_column() -> None:
    df = pd.DataFrame({"foo": [1.0]})
    with pytest.raises(KeyError):
        _aggregate_metric(df, "sharpe")


def test_aggregate_metric_averages_across_rows() -> None:
    df = pd.DataFrame({"sharpe": [1.0, 2.0, 3.0]})
    assert _aggregate_metric(df, "sharpe") == pytest.approx(2.0)


def test_default_search_space_lookup() -> None:
    space = _resolve_default_search_space("A2")
    assert "atr_mult_stop" in space


def test_default_search_space_unknown_sleeve_raises() -> None:
    with pytest.raises(SystemExit):
        _resolve_default_search_space("unknown_sleeve_xyz")


def test_parse_search_space_json_three_element_spec() -> None:
    parsed = _parse_search_space_json('{"x": [0.0, 1.0, "float"]}')
    assert parsed == {"x": (0.0, 1.0, "float")}


def test_parse_search_space_json_categorical() -> None:
    raw = '{"mode": [0, 0, "categorical", ["a", "b"]]}'
    parsed = _parse_search_space_json(raw)
    assert parsed["mode"][2] == "categorical"
    assert parsed["mode"][3] == ["a", "b"]


def test_parse_search_space_json_rejects_short_spec() -> None:
    with pytest.raises(SystemExit):
        _parse_search_space_json('{"x": [0, 1]}')


def test_parse_search_space_json_rejects_non_object() -> None:
    with pytest.raises(SystemExit):
        _parse_search_space_json("[1, 2, 3]")


def test_run_optuna_study_rejects_empty_search_space(tmp_path: Path) -> None:
    config = OptunaStudyConfig(
        study_name="empty",
        n_trials=1,
        best_params_root=tmp_path,
    )
    with pytest.raises(ValueError):
        run_optuna_study("a2", {}, "sharpe", config, sweep_fn=_synthetic_sweep)


def test_run_optuna_study_writes_best_params(
    tmp_path: Path,
    search_space: dict[str, tuple[Any, ...]],
) -> None:
    config = OptunaStudyConfig(
        study_name="i39-test",
        n_trials=8,
        seed=123,
        best_params_root=tmp_path,
    )
    result = run_optuna_study("i39", search_space, "sharpe", config, sweep_fn=_synthetic_sweep)

    assert isinstance(result, StudyResult)
    assert result.sleeve_name == "i39"
    assert result.objective_metric == "sharpe"
    assert result.n_trials == 8
    assert set(result.best_params.keys()) == {
        "atr_mult_stop",
        "rr_target",
        "max_hold_days",
    }
    assert result.best_params_path == tmp_path / "i39" / "best_params.json"
    assert result.best_params_path.exists()

    payload = json.loads(result.best_params_path.read_text())
    assert payload["sleeve"] == "i39"
    assert payload["best_params"] == result.best_params
    assert payload["objective_metric"] == "sharpe"
    assert payload["n_trials"] == 8
    assert "importances" in payload


def test_run_optuna_study_is_deterministic_with_fixed_seed(
    tmp_path: Path,
    search_space: dict[str, tuple[Any, ...]],
) -> None:
    config = OptunaStudyConfig(
        study_name="determinism",
        n_trials=10,
        seed=4242,
        best_params_root=tmp_path / "run1",
    )
    result_a = run_optuna_study("a2", search_space, "sharpe", config, sweep_fn=_synthetic_sweep)
    config_b = OptunaStudyConfig(
        study_name="determinism",
        n_trials=10,
        seed=4242,
        best_params_root=tmp_path / "run2",
    )
    result_b = run_optuna_study("a2", search_space, "sharpe", config_b, sweep_fn=_synthetic_sweep)
    assert result_a.best_params == result_b.best_params
    assert result_a.best_value == pytest.approx(result_b.best_value)


def test_run_optuna_study_finds_known_optimum(
    tmp_path: Path,
    search_space: dict[str, tuple[Any, ...]],
) -> None:
    config = OptunaStudyConfig(
        study_name="optimum",
        n_trials=40,
        seed=7,
        best_params_root=tmp_path,
    )
    result = run_optuna_study("a2", search_space, "sharpe", config, sweep_fn=_synthetic_sweep)
    assert result.best_params["atr_mult_stop"] == pytest.approx(2.0, abs=0.5)
    assert result.best_params["rr_target"] == pytest.approx(1.0, abs=0.5)
    assert result.best_value > 1.0


def test_five_trial_study_completes_quickly(
    tmp_path: Path,
    search_space: dict[str, tuple[Any, ...]],
) -> None:
    config = OptunaStudyConfig(
        study_name="speed",
        n_trials=5,
        seed=1,
        best_params_root=tmp_path,
    )
    start = time.perf_counter()
    result = run_optuna_study("i39", search_space, "sharpe", config, sweep_fn=_synthetic_sweep)
    elapsed = time.perf_counter() - start
    assert elapsed < 60.0
    assert result.n_trials == 5
    assert result.best_params_path.exists()


def test_run_optuna_study_prunes_nan_trials(
    tmp_path: Path,
    search_space: dict[str, tuple[Any, ...]],
) -> None:
    config = OptunaStudyConfig(
        study_name="nan-trials",
        n_trials=3,
        seed=11,
        best_params_root=tmp_path,
    )
    with pytest.raises(ValueError):
        run_optuna_study("a2", search_space, "sharpe", config, sweep_fn=_nan_sweep)


def test_default_best_params_root_constant() -> None:
    assert Path("db/optuna_studies") == DEFAULT_BEST_PARAMS_ROOT


def test_main_cli_runs_with_default_search_space(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    from optionsr_ml import optuna_wrapper as mod

    monkeypatch.setattr(mod, "_import_run_local_sweep", lambda: _synthetic_sweep)
    rc = main(
        [
            "--sleeve",
            "A2",
            "--n-trials",
            "5",
            "--metric",
            "sharpe",
            "--seed",
            "0",
            "--best-params-root",
            str(tmp_path),
            "--study-name",
            "cli-test",
        ]
    )
    assert rc == 0
    out = capsys.readouterr().out
    payload = json.loads(out)
    assert payload["sleeve_name"] == "A2"
    assert payload["n_trials"] == 5
    written = tmp_path / "A2" / "best_params.json"
    assert written.exists()
    assert json.loads(written.read_text())["sleeve"] == "A2"


def test_main_cli_accepts_search_space_json(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    from optionsr_ml import optuna_wrapper as mod

    monkeypatch.setattr(mod, "_import_run_local_sweep", lambda: _synthetic_sweep)
    space_json = json.dumps(
        {
            "atr_mult_stop": [1.0, 3.0, "float"],
            "max_hold_days": [1, 5, "int"],
        }
    )
    rc = main(
        [
            "--sleeve",
            "i39",
            "--n-trials",
            "4",
            "--seed",
            "0",
            "--best-params-root",
            str(tmp_path),
            "--study-name",
            "cli-json",
            "--search-space-json",
            space_json,
        ]
    )
    assert rc == 0
    capsys.readouterr()
    assert (tmp_path / "i39" / "best_params.json").exists()


def test_module_invokable_via_python_dash_m() -> None:
    import optionsr_ml.optuna_wrapper as wrapper

    assert hasattr(wrapper, "main")
    assert callable(wrapper.main)
    assert "optionsr_ml.optuna_wrapper" in sys.modules
