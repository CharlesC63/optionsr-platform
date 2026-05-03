"""Optuna hyperparameter sweep wrapper integrated with sleeve runners.

Drives an Optuna TPE study against ``optionsr_compute.modal_runner.run_local_sweep``.
Each trial samples a parameter combination from ``param_search_space`` and
backtests it across the configured universe and folds. The aggregated objective
metric (default: Sharpe) is the value Optuna optimises against.

Best parameters and importances are persisted to
``db/optuna_studies/{sleeve}/best_params.json`` so downstream sleeves and
notebooks can pick them up without re-running the study.
"""

from __future__ import annotations

import argparse
import json
import logging
import math
from collections.abc import Callable, Sequence
from dataclasses import asdict, dataclass, field, replace
from pathlib import Path
from typing import Any, Literal

import optuna
import pandas as pd
from optuna.pruners import BasePruner, MedianPruner
from optuna.samplers import BaseSampler, TPESampler

logger = logging.getLogger(__name__)

ParamSpec = tuple[Any, ...]
ParamSearchSpace = dict[str, ParamSpec]
ObjectiveMetric = Literal["sharpe", "hit_rate", "pnl", "profit_factor", "t_stat"]
DEFAULT_BEST_PARAMS_ROOT = Path("db/optuna_studies")


@dataclass(frozen=True)
class OptunaStudyConfig:
    """Configuration for :func:`run_optuna_study`.

    ``storage`` accepts a SQLAlchemy URL (sqlite, postgres, ...) or ``None``
    for in-memory studies. S3-backed distributed storage is wired by passing
    a ``JournalFileStorage`` URL constructed by the caller.
    """

    study_name: str
    n_trials: int = 100
    timeout: float | None = None
    seed: int = 42
    direction: str = "maximize"
    sampler: BaseSampler | None = None
    pruner: BasePruner | None = None
    storage: str | None = None
    best_params_root: Path = DEFAULT_BEST_PARAMS_ROOT
    universe: Sequence[str] = field(default_factory=lambda: ("SPY",))
    folds: Sequence[tuple[str, str]] = field(
        default_factory=lambda: (("2024-01-01", "2024-06-30"),)
    )
    kernel_mode: Literal["synthetic", "real"] = "synthetic"
    n_jobs: int = 1
    show_progress: bool = False


@dataclass(frozen=True)
class StudyResult:
    """Outcome of a completed :func:`run_optuna_study` invocation."""

    sleeve_name: str
    study_name: str
    best_params: dict[str, Any]
    best_value: float
    best_trial_number: int
    n_trials: int
    objective_metric: str
    direction: str
    importances: dict[str, float]
    best_params_path: Path

    def as_dict(self) -> dict[str, Any]:
        out = asdict(self)
        out["best_params_path"] = str(self.best_params_path)
        return out


def _resolved_sampler(config: OptunaStudyConfig) -> BaseSampler:
    if config.sampler is not None:
        return config.sampler
    return TPESampler(seed=config.seed)


def _resolved_pruner(config: OptunaStudyConfig) -> BasePruner:
    if config.pruner is not None:
        return config.pruner
    return MedianPruner(n_startup_trials=5, n_warmup_steps=0)


def _suggest(trial: optuna.Trial, name: str, spec: ParamSpec) -> Any:
    """Convert a ``(low, high, type[, choices])`` tuple to an Optuna suggestion."""

    if len(spec) < 3:
        raise ValueError(
            f"param '{name}' must be (low, high, type) or (low, high, 'categorical', choices)"
        )
    low, high, kind = spec[0], spec[1], spec[2]
    kind = str(kind).lower()
    if kind == "float":
        return trial.suggest_float(name, float(low), float(high))
    if kind in {"log_float", "loguniform"}:
        return trial.suggest_float(name, float(low), float(high), log=True)
    if kind == "int":
        return trial.suggest_int(name, int(low), int(high))
    if kind == "categorical":
        if len(spec) < 4:
            raise ValueError(
                f"categorical param '{name}' requires a choices list as the 4th element"
            )
        return trial.suggest_categorical(name, list(spec[3]))
    raise ValueError(f"unknown param type '{kind}' for '{name}'")


def _aggregate_metric(df: pd.DataFrame, metric: str) -> float:
    if df.empty:
        return float("nan")
    if metric not in df.columns:
        raise KeyError(f"metric '{metric}' not present in sweep results. Got: {list(df.columns)}")
    series = pd.to_numeric(df[metric], errors="coerce").dropna()
    if series.empty:
        return float("nan")
    return float(series.mean())


def _import_run_local_sweep() -> Callable[..., pd.DataFrame]:
    from optionsr_compute.modal_runner import run_local_sweep

    return run_local_sweep  # type: ignore[no-any-return]


def _build_objective(
    sleeve_name: str,
    param_search_space: ParamSearchSpace,
    objective_metric: str,
    config: OptunaStudyConfig,
    sweep_fn: Callable[..., pd.DataFrame],
) -> Callable[[optuna.Trial], float]:
    def objective(trial: optuna.Trial) -> float:
        params = {name: _suggest(trial, name, spec) for name, spec in param_search_space.items()}
        df = sweep_fn(
            sleeve_name,
            list(config.universe),
            [params],
            list(config.folds),
            kernel_mode=config.kernel_mode,
        )
        value = _aggregate_metric(df, objective_metric)
        if math.isnan(value):
            raise optuna.TrialPruned(f"trial {trial.number} produced NaN '{objective_metric}'")
        return value

    return objective


def _compute_importances(study: optuna.Study) -> dict[str, float]:
    completed = [t for t in study.trials if t.state == optuna.trial.TrialState.COMPLETE]
    if len(completed) < 2:
        return {}
    try:
        raw = optuna.importance.get_param_importances(study)
    except (RuntimeError, ValueError) as exc:
        logger.warning("optuna importance evaluation failed: %s", exc)
        return {}
    return {str(k): float(v) for k, v in raw.items()}


def _persist_best_params(
    sleeve_name: str,
    result: StudyResult,
    root: Path,
) -> Path:
    target_dir = root / sleeve_name
    target_dir.mkdir(parents=True, exist_ok=True)
    target_file = target_dir / "best_params.json"
    payload = {
        "sleeve": sleeve_name,
        "study_name": result.study_name,
        "objective_metric": result.objective_metric,
        "direction": result.direction,
        "best_value": result.best_value,
        "best_trial_number": result.best_trial_number,
        "n_trials": result.n_trials,
        "best_params": result.best_params,
        "importances": result.importances,
    }
    target_file.write_text(json.dumps(payload, indent=2, sort_keys=True))
    return target_file


def run_optuna_study(
    sleeve_name: str,
    param_search_space: ParamSearchSpace,
    objective_metric: ObjectiveMetric = "sharpe",
    config: OptunaStudyConfig | None = None,
    *,
    sweep_fn: Callable[..., pd.DataFrame] | None = None,
) -> StudyResult:
    """Run an Optuna study against a sleeve's local sweep entry point.

    Args:
        sleeve_name: Sleeve identifier (e.g. ``"A2"``, ``"i39"``); resolved
            by ``modal_runner._resolve_sleeve_runner``.
        param_search_space: Mapping of parameter name to
            ``(low, high, type[, choices])``. Types: ``float``, ``log_float``,
            ``int``, ``categorical`` (4th element required).
        objective_metric: Column from the sweep DataFrame to optimise.
        config: Study configuration. Defaults to ``study_name=sleeve_name``.
        sweep_fn: Override for ``run_local_sweep`` (used by tests to inject
            a synthetic kernel without going through Modal).
    """

    if not param_search_space:
        raise ValueError("param_search_space must be non-empty")
    config = config or OptunaStudyConfig(study_name=sleeve_name)
    sweep_fn = sweep_fn or _import_run_local_sweep()

    study = optuna.create_study(
        study_name=config.study_name,
        direction=config.direction,
        sampler=_resolved_sampler(config),
        pruner=_resolved_pruner(config),
        storage=config.storage,
        load_if_exists=True,
    )
    objective = _build_objective(
        sleeve_name, param_search_space, objective_metric, config, sweep_fn
    )
    study.optimize(
        objective,
        n_trials=config.n_trials,
        timeout=config.timeout,
        n_jobs=config.n_jobs,
        show_progress_bar=config.show_progress,
    )

    importances = _compute_importances(study)
    best_trial = study.best_trial
    best_value = float(best_trial.value) if best_trial.value is not None else float("nan")
    interim = StudyResult(
        sleeve_name=sleeve_name,
        study_name=config.study_name,
        best_params=dict(best_trial.params),
        best_value=best_value,
        best_trial_number=int(best_trial.number),
        n_trials=len(study.trials),
        objective_metric=objective_metric,
        direction=config.direction,
        importances=importances,
        best_params_path=config.best_params_root / sleeve_name / "best_params.json",
    )
    persisted = _persist_best_params(sleeve_name, interim, config.best_params_root)
    return replace(interim, best_params_path=persisted)


_DEFAULT_SEARCH_SPACES: dict[str, ParamSearchSpace] = {
    "a2": {
        "atr_mult_stop": (1.0, 3.0, "float"),
        "atr_mult_target": (1.0, 4.0, "float"),
        "max_hold_days": (1, 5, "int"),
    },
    "i39": {
        "atr_mult_stop": (1.0, 3.0, "float"),
        "rr_target": (0.5, 1.5, "float"),
        "max_hold_days": (1, 5, "int"),
    },
}


def _resolve_default_search_space(sleeve: str) -> ParamSearchSpace:
    key = sleeve.lower().replace("-", "_")
    if key not in _DEFAULT_SEARCH_SPACES:
        raise SystemExit(
            f"no default search space registered for sleeve '{sleeve}'. "
            f"Pass --search-space-json or extend _DEFAULT_SEARCH_SPACES."
        )
    return _DEFAULT_SEARCH_SPACES[key]


def _parse_search_space_json(raw: str) -> ParamSearchSpace:
    parsed = json.loads(raw)
    if not isinstance(parsed, dict):
        raise SystemExit("--search-space-json must decode to a JSON object")
    out: ParamSearchSpace = {}
    for name, spec in parsed.items():
        if not isinstance(spec, list) or len(spec) < 3:
            raise SystemExit(f"param '{name}' must be a JSON array [low, high, type[, choices]]")
        if len(spec) == 3:
            out[name] = (spec[0], spec[1], str(spec[2]))
        else:
            out[name] = (spec[0], spec[1], str(spec[2]), spec[3])
    return out


def _build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m optionsr_ml.optuna_wrapper",
        description="Optuna hyperparameter sweep over an OptionsR sleeve runner.",
    )
    parser.add_argument("--sleeve", required=True, help="Sleeve identifier, e.g. A2")
    parser.add_argument("--n-trials", type=int, default=50)
    parser.add_argument(
        "--metric",
        default="sharpe",
        choices=("sharpe", "hit_rate", "pnl", "profit_factor", "t_stat"),
    )
    parser.add_argument("--timeout", type=float, default=None)
    parser.add_argument("--seed", type=int, default=42)
    parser.add_argument("--kernel-mode", choices=("synthetic", "real"), default="synthetic")
    parser.add_argument("--universe", nargs="+", default=["SPY"], help="Symbols to sweep over")
    parser.add_argument(
        "--fold",
        action="append",
        nargs=2,
        metavar=("START", "END"),
        help="Fold start/end dates (repeatable)",
    )
    parser.add_argument("--study-name", default=None)
    parser.add_argument(
        "--search-space-json",
        default=None,
        help='JSON object: {"param": [low, high, "type"], ...}',
    )
    parser.add_argument(
        "--best-params-root",
        default=str(DEFAULT_BEST_PARAMS_ROOT),
        help="Directory under which {sleeve}/best_params.json is written",
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    parser = _build_arg_parser()
    args = parser.parse_args(list(argv) if argv is not None else None)

    if args.search_space_json:
        space = _parse_search_space_json(args.search_space_json)
    else:
        space = _resolve_default_search_space(args.sleeve)

    folds: Sequence[tuple[str, str]]
    if args.fold:
        folds = tuple((str(a), str(b)) for a, b in args.fold)
    else:
        folds = (("2024-01-01", "2024-06-30"),)

    config = OptunaStudyConfig(
        study_name=args.study_name or f"{args.sleeve}-optuna",
        n_trials=args.n_trials,
        timeout=args.timeout,
        seed=args.seed,
        universe=tuple(args.universe),
        folds=folds,
        kernel_mode=args.kernel_mode,
        best_params_root=Path(args.best_params_root),
    )
    result = run_optuna_study(args.sleeve, space, args.metric, config)
    print(json.dumps(result.as_dict(), indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())


__all__ = [
    "DEFAULT_BEST_PARAMS_ROOT",
    "ObjectiveMetric",
    "OptunaStudyConfig",
    "ParamSearchSpace",
    "ParamSpec",
    "StudyResult",
    "main",
    "run_optuna_study",
]
