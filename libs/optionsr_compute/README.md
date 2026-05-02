# optionsr-compute

Modal-based research substrate for OptionsR sleeve sweeps. Owns the
fan-out kernel, ThetaData parquet cache, S3 artifact writer, eight-gate
validator, and the `optionsr-compute sweep` CLI.

## Components

| Module | Responsibility |
|---|---|
| `modal_app` | Singleton `App("optionsr-research")`, shared image, ThetaData + scratch volumes |
| `modal_runner` | `backtest_one` Modal function, `run_sweep` fan-out via `.map()`, `write_artifacts` to S3 |
| `eight_gate` | Pure-Python validator (Sleeve Research Plan v1 sec 6.6 + locked CLAUDE.md gates) |
| `cli` | `python -m optionsr_compute.cli sweep ...` entry point |
| `scripts/seed_thetadata_cache.py` | Idempotent bootstrap for the SPY/QQQ minute + EOD greeks shards |

## Quickstart

```bash
uv run python -m optionsr_compute.cli sweep \
    --sleeve B1 \
    --universe spy_top_50 \
    --grid libs/optionsr_compute/configs/b1_grid.yaml \
    --folds 5y \
    --out s3://optionsr-research-artifacts
```

Local smoke (no Modal, no S3):

```bash
uv run python -m optionsr_compute.cli sweep \
    --sleeve A \
    --universe spy_only \
    --grid libs/optionsr_compute/configs/smoke_grid.yaml \
    --folds smoke \
    --local --no-write
```

## Required environment

| Variable | Purpose |
|---|---|
| `MODAL_TOKEN_ID` | Modal API token id |
| `MODAL_TOKEN_SECRET` | Modal API token secret |
| `AWS_PROFILE` | Set to `optionsr` (or pass `--aws-profile optionsr`) |
| `THETADATA_BASE_URL` | Defaults to `http://127.0.0.1:25503/v3` (set inside the Modal image) |
| `THETADATA_CACHE_ROOT` | Defaults to `/cache/thetadata` (mount of the Modal Volume) |

## Eight quality gates

The validator collapses sweep metrics into a single `GateResult`. All
eight gates must pass for live promotion:

| # | Gate | Default threshold |
|---|---|---|
| 1 | Hit rate | overall win rate >= 0.50 |
| 2 | Profit factor | gross win / gross loss >= 1.20 |
| 3 | Sharpe | annualised Sharpe >= 1.0 |
| 4 | Max drawdown | peak-to-trough loss <= 0.20 |
| 5 | Sample size | trade count >= 100 |
| 6 | Param robustness | 4 of 5 perturbation runs > 0 |
| 7 | Walk-forward consistency | every fold > 0 |
| 8 | Regime stability | min regime Sharpe > 0 |

Override per-gate floors with `GateThresholds(...)` for the eighth-Kelly
research tier. See `tests/test_eight_gate.py` for examples.

## Cost ceiling

- Single sleeve sweep target: USD 30 to 100 of Modal compute
- Hard cap: 50,000 jobs per sweep without `--override-cost-cap`
- Cap is enforced in `run_sweep` before any Modal call is made

## Cache layout

ThetaData parquet shards on the `optionsr-thetadata-cache` Modal Volume:

```
/cache/thetadata/
  equity_1m/{symbol}/{YYYY-MM-DD}.parquet
  greeks_eod/{symbol}/{YYYY-MM-DD}.parquet
```

Seed with:

```bash
uv run python libs/optionsr_compute/scripts/seed_thetadata_cache.py \
    --symbols SPY QQQ --start 2020-01-01 --end 2026-01-01
```

The script is idempotent. Existing shards are skipped unless `--force`.

## S3 artifact layout

```
s3://optionsr-research-artifacts/{sleeve}/{sweep_id}/
  results.parquet          # one row per (symbol, params, fold)
  manifest.json            # sweep_id, sleeve, grid, folds, eight_gate result
```

`{sweep_id}` is `sweep-YYYYMMDDTHHMMSSZ` unless `--sweep-id` is passed.
The bucket is provisioned by `infra/environments/dev/research_artifacts.tf`
(versioning, SSE-S3, public access blocked, OptionsR-only IAM policy).

## Launching a sleeve sweep

1. Build the param grid YAML in `configs/{sleeve}_grid.yaml`. Each entry
   is a mapping passed verbatim to the backtest kernel.
2. Pick a universe label (`spy_only`, `spy_qqq`, `spy_top_50`) or pass a
   comma-separated symbol list (`SPY,QQQ,IWM`).
3. Pick a folds preset (`smoke`, `2y`, `5y`).
4. Estimate fan-out: `len(universe) * len(grid) * len(folds)` must stay
   under 50,000 unless `--override-cost-cap` is passed.
5. Run the CLI. The runner falls back to in-process execution if Modal
   is not available, so quants can iterate locally first.
6. Inspect artifacts under `s3://optionsr-research-artifacts/{sleeve}/`
   and the eight-gate verdict in `manifest.json`.

## Tests

Tests are pinned to the workspace project to bypass the repo-level pytest
collection issue:

```bash
uv run --project libs/optionsr_compute --extra dev pytest \
    libs/optionsr_compute/tests --no-cov -q \
    --override-ini='testpaths=libs/optionsr_compute/tests'
```
