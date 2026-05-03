# optionsr-ml

ML scope is intentionally narrow (Decision 10 in MASTER_LOG.md):

- **Optuna** — hyperparameter tuning for backtest configs
- **HMM** — regime classifier (used by Regime Agent)
- **SHAP** — diagnostic / interpretability for sleeve features
- **Phase-3 Thompson sampling** — bandit-style sizing experiment (deferred)

Not in scope:

- Price prediction
- Reinforcement learning
- AutoML

## Optuna sweep wrapper

`optionsr_ml.optuna_wrapper.run_optuna_study` drives an Optuna TPE study against
`optionsr_compute.modal_runner.run_local_sweep`. Each trial draws a parameter
sample from `param_search_space`, backtests it across the configured universe
and folds, and reports an aggregated objective metric (Sharpe by default).

Best parameters and Optuna importances are persisted to
`db/optuna_studies/{sleeve}/best_params.json` so downstream sleeves and
notebooks can pick them up without re-running the study.

### Adding a sleeve to Optuna search

1. Confirm the sleeve has a `run_one_fold` runner under
   `agents/hypothesis/src/optionsr_hypothesis/sleeves/{sleeve}.py`. The wrapper
   delegates to `modal_runner._resolve_sleeve_runner({sleeve})`, so the standard
   sleeve-resolver lookup applies.
2. Define the parameter search space as a dict of
   `param_name -> (low, high, type[, choices])`. Supported types: `float`,
   `log_float`, `int`, `categorical` (choices required as a 4th element).
3. Either register the search space in `_DEFAULT_SEARCH_SPACES` inside
   `optuna_wrapper.py` (so the CLI auto-discovers it) or pass it as JSON
   on the command line via `--search-space-json`.
4. Run the study from the repo root:

   ```bash
   python -m optionsr_ml.optuna_wrapper \
       --sleeve A2 \
       --n-trials 50 \
       --metric sharpe \
       --kernel-mode synthetic
   ```

   Use `--kernel-mode real` to drive the real ThetaData kernel (requires the
   S3 cache and `AWS_PROFILE=optionsr`).

5. Inspect the result:

   ```bash
   cat db/optuna_studies/A2/best_params.json
   ```

   The file carries the best params, best objective value, the trial number,
   and the Optuna parameter importances.

### Programmatic use

```python
from optionsr_ml.optuna_wrapper import OptunaStudyConfig, run_optuna_study

space = {
    "atr_mult_stop": (1.0, 3.0, "float"),
    "rr_target": (0.5, 1.5, "float"),
    "max_hold_days": (1, 5, "int"),
}
config = OptunaStudyConfig(
    study_name="i39-sharpe-search",
    n_trials=50,
    seed=42,
    universe=("SPY", "QQQ"),
    folds=(("2024-01-01", "2024-06-30"),),
    kernel_mode="synthetic",
)
result = run_optuna_study("i39", space, "sharpe", config)
print(result.best_params, result.best_value)
```

For unit tests, pass `sweep_fn=` to inject a synthetic in-process kernel and
keep the test hermetic (no Modal, no S3, no real sleeve runner required).

### Distributed studies

Pass `OptunaStudyConfig.storage` as a SQLAlchemy URL or `JournalFileStorage`
URL constructed by the caller. Optuna handles the trial coordination; the
wrapper itself is storage-agnostic.
