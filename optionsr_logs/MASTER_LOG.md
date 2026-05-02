# MASTER_LOG.md

Single source of truth across sessions. Every wave-level decision and
locked rule lives here. Reversals are recorded as new dated entries, not
edits to old ones. Read this in full at the start of every session.

---

## 2026-05-02 — Wave B: Modal research compute substrate

**Branch:** `feat/modal-compute-infra` (off `main` at `d4bb0ce`)
**Commit:** `be2fb12` feat(compute): Modal research substrate + 8-gate validator + S3 artifacts
**PR:** [#3](https://github.com/CharlesC63/optionsr-platform/pull/3)
**Diff:** 18 files changed, 5798 insertions(+), 98 deletions(-)

### Files added

- `libs/optionsr_compute/` (new library)
  - `pyproject.toml`
  - `src/optionsr_compute/__init__.py`, `__main__.py`, `cli.py`, `eight_gate.py`, `modal_app.py`, `modal_runner.py`
  - `scripts/seed_thetadata_cache.py`
  - `configs/b1_grid.yaml`, `configs/smoke_grid.yaml`
  - `tests/__init__.py`, `tests/test_eight_gate.py`
  - `README.md`
- `libs/optionsr_data/src/optionsr_data/adapters/thetadata_adapter.py` (verbatim from thetadata-api skill template)
- `infra/environments/dev/research_artifacts.tf` (NOT applied; awaiting owner sign-off)
- `skills/user/modal-api/SKILL.md` (lives outside the platform repo)

### Files modified

- `pyproject.toml`: added `libs/optionsr_compute` to workspace members; added `optionsr-compute` to `tool.uv.sources`; added `modal.*` and `yaml.*` to mypy `ignore_missing_imports` overrides; added `optionsr_data.adapters.thetadata_adapter` to `ignore_errors` overrides
- `libs/optionsr_data/src/optionsr_data/adapters/__init__.py`: re-export `ThetaDataAdapter`
- `uv.lock`: refreshed for the new workspace member

### What was built

- Modal `App("optionsr-research")` singleton with shared image (debian_slim 3.12 + pandas/numpy/pyarrow/structlog/pydantic/yaml/httpx/lumibot/boto3) and two volumes (`optionsr-thetadata-cache` mounted at `/cache/thetadata`, `optionsr-research-scratch` at `/scratch`)
- `backtest_one` Modal function: timeout=600, cpu=2, memory=4096, serialized=True. Currently a deterministic synthetic kernel; full Lumibot+ThetaData integration deferred to Wave C.
- `run_sweep(sleeve, universe, param_grid, folds)` fans out via `.map()`; falls back to in-process when Modal is unavailable so unit tests run anywhere. Hard cap: 50,000 jobs unless `override_cost_cap=True`.
- `write_artifacts(sweep_id, df, manifest)` writes parquet + manifest.json to `s3://optionsr-research-artifacts/{sleeve}/{sweep_id}/` using the `optionsr` AWS profile.
- Eight-gate validator (`eight_gate.evaluate`): hit rate, profit factor, Sharpe, max drawdown, sample size, param robustness (4 of 5 default), walk-forward consistency, regime stability. Defaults track Sleeve Plan v1 sec 6.6 and the locked CLAUDE.md gates. `GateThresholds` allows per-tier overrides for the eighth-Kelly research tier.
- CLI: `python -m optionsr_compute.cli sweep --sleeve B1 --universe spy_top_50 --grid configs/b1_grid.yaml --folds 5y --out s3://optionsr-research-artifacts`. Built-in universes: `spy_only`, `spy_qqq`, `spy_top_50`. Fold presets: `smoke`, `2y`, `5y`.
- S3 bucket Terraform: versioning + SSE-S3 + public access blocked + OptionsR-only IAM principal + TLS-only deny. Lifecycle expires noncurrent versions after 90 days. NOT `terraform apply`-ed.
- `seed_thetadata_cache.py`: idempotent bootstrap for SPY+QQQ minute bars + EOD greeks. Skips shards that already exist; `--force` overrides; `--dry-run` plans only. v3 conventions baked in (lowercase `right`, 3-decimal strikes, `1m` interval, `/v3/` prefix, `symbol` parameter).
- `modal-api` user skill (9.7 KB): decorator patterns, image construction, Volume vs NetworkFileSystem, Secret usage, fan-out via `.map()` / `.starmap()` / `.spawn()`, pitfalls (closure decoration needs `serialized=True`, layer cache invalidation, container reuse, idle-warm cost surprises).

### What was NOT done (deferred or out of scope)

- `terraform apply` on `research_artifacts.tf` — owner sign-off required per CLAUDE.md.
- Cloud Modal smoke test — needs `MODAL_TOKEN_ID` / `MODAL_TOKEN_SECRET` from `optionsr_secrets/modal_token.md`. Local in-process smoke ran in <1 s and exercised the full driver-side pipeline.
- ThetaData seed against the live API — needs the local ThetaData terminal running on `127.0.0.1:25503`.
- Strict typing pass on `thetadata_adapter.py`. Module is excluded from mypy via the new `ignore_errors` override; deferred to Wave C alongside the real Lumibot+ThetaData kernel.
- `backtest_one` integration with Lumibot — current kernel is a deterministic synthetic placeholder labelled `kernel_version="0.0.1-synthetic"`.

### Sweep id from the local smoke run

`sweep-20260502T064909Z` — sleeve=A, universe=spy_only (1 name), 2 configs x 2 folds = 4 rows, eight-gate failed as expected (synthetic returns under tiny sample size).

### Locked decisions added by this wave

- The 50,000-job sweep cap (`DEFAULT_JOB_CAP`) is the cost ceiling for any single sweep. Bypass requires `--override-cost-cap` and a paper trail.
- Modal app name is `optionsr-research`. Volumes are `optionsr-thetadata-cache` and `optionsr-research-scratch`. Mount paths are `/cache/thetadata` and `/scratch`. These names are referenced in `modal_app.py` constants.
- S3 artifact layout: `s3://optionsr-research-artifacts/{sleeve}/{sweep_id}/{results.parquet,manifest.json}`. `{sweep_id}` is `sweep-YYYYMMDDTHHMMSSZ` unless explicitly passed.

### Verification

- `uv run ruff check libs/optionsr_compute/` -> All checks passed
- `uv run --project libs/optionsr_compute --extra dev pytest libs/optionsr_compute/tests --no-cov -q` -> 18/18 pass
- `uv run mypy libs/optionsr_compute libs/optionsr_data` -> no issues
- `terraform fmt` + `terraform validate` on `infra/environments/dev/` -> pass
- Local smoke sweep with 4 jobs returned a populated DataFrame and an evaluated `GateResult`

---

## 2026-05-02 — Sleeve QB (Quality Breakout Long) walk-forward research

**Branch:** `feat/sleeve-qb-research` (off `feat/modal-compute-infra`)
**Sweep id:** `qb-research-20260502T075324Z`
**Pipeline:** Master Roadmap v3 §C1.1 → §C1.10 (full)
**Verdict:** **FAIL-CLOSED** — 0 / 230 param rows clear all eight gates; promotion BLOCKED. Correct outcome on the synthetic kernel.

### Sweep configuration

- Universe: 30 quality-filtered large-cap optionable equities (moderate-tier screen on FCF margin, net-debt / EBITDA, ROIC, EPS-growth stability)
- Param grid: 230 viable rows (post §2.7 viability filter, 10-axis Cartesian incl. quality-tier axis)
- Walk-forward folds: 5 rolling windows 2021-01 → 2025-10
- Total jobs: 34,500 (under the locked 50K Modal cap)
- Wall time: 4.51 s on the synthetic kernel
- Cost budget: 40 USD ceiling; in-process fallback consumed 0 USD
- Top failing gates: `param_robustness` (230 / 230), `max_drawdown` (229 / 230) — both structural artefacts of the synthetic substrate

### Locked constants (frozen for post-Wave-G real-kernel re-sweep)

```
SLEEVE_QB_HIT_RATE_FLOOR        = 0.45
SLEEVE_QB_PROFIT_FACTOR_FLOOR   = 1.40
SLEEVE_QB_SHARPE_FLOOR          = 1.00
SLEEVE_QB_MAX_DD_CEILING        = 0.15
SLEEVE_QB_MIN_TRADES            = 150
SLEEVE_QB_T_STAT_FLOOR          = 2.00
SLEEVE_QB_OOS_IS_RATIO_FLOOR    = 0.70
QUARTER_KELLY_NOTIONAL_CAP      = 0.020
PER_NAME_HARD_CAP_USD           = 300.0
DEFAULT_BID_ASK_HALF_SPREAD_BPS = 35.0
DEFAULT_COMMISSION_PER_CONTRACT_USD = 0.65
TARGET_GRID_SIZE                = 230
DEFAULT_UNIVERSE_SIZE           = 30

QUALITY_FCF_MARGIN_FLOORS           = {strict: 0.18, moderate: 0.12, lenient: 0.06}
QUALITY_NET_DEBT_TO_EBITDA_CEILINGS = {strict: 1.0,  moderate: 2.0,  lenient: 3.5}
QUALITY_ROIC_FLOORS                 = {strict: 0.18, moderate: 0.12, lenient: 0.08}
QUALITY_EPS_STABILITY_CEILINGS      = {strict: 0.20, moderate: 0.35, lenient: 0.60}
```

### Files added

- `libs/optionsr_compute/src/optionsr_compute/sleeves/__init__.py`
- `libs/optionsr_compute/src/optionsr_compute/sleeves/sleeve_qb.py` (189 stmts, 100 % line + branch coverage, ruff + mypy clean)
- `libs/optionsr_compute/scripts/run_sleeve_qb_research.py` (walk-forward driver wired to `optionsr_compute.modal_runner`)
- `libs/optionsr_compute/tests/test_sleeve_qb.py` (45 tests)
- `optionsr_logs/sleeve_qb_research_2026-05-02.md` (research report)

### Action carried forward

Post-Wave-G real-kernel re-sweep required. Do NOT modify the locked constants. Driver supports `--use-modal` and `--upload-s3` (mirror to `s3://optionsr-research-artifacts/QB/2026-05-02/`) once the bucket is `terraform apply`-ed and Modal credentials are wired. QB vs B4 real-kernel comparison is the headline measurement: does the fundamental quality filter materially lift OOS / IS robustness on the same fold layout?
