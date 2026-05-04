# MASTER_LOG.md

Single source of truth across sessions. Every wave-level decision and
locked rule lives here. Reversals are recorded as new dated entries, not
edits to old ones. Read this in full at the start of every session.

---

## 2026-05-02 — Wave C: Sleeve I78 — 7-8 DTE weekly short-premium research

**Branch:** `feat/sleeve-i78-research` (off `feat/modal-compute-infra`)
**Report:** `optionsr_logs/sleeve_i78_research_2026-05-02.md`
**Pipeline:** C1.1 → C1.10 walk-forward, fail-closed on synthetic kernel
**Carve-out:** §2.7 short-premium 18% DD ceiling

### Files added

- `libs/optionsr_compute/src/optionsr_compute/sleeves/__init__.py`
  (subpackage marker)
- `libs/optionsr_compute/src/optionsr_compute/sleeves/sleeve_i78.py`
  (grid builder + universe builder + 18% DD carve-out + 17 bps
  haircut on raw credit + 8-gate promotion check)
- `libs/optionsr_compute/tests/test_sleeve_i78.py` (42 pytest cases,
  100% line + 100% branch coverage on the new module)
- `libs/optionsr_compute/scripts/run_sleeve_i78_research.py` (in-process
  sweep driver; fail-closed exit code 1)
- `optionsr_logs/sleeve_i78_research_2026-05-02.md` (research report)

### Locked decisions added

- `SLEEVE_I78_MAX_DD_CEILING = 0.18` (matches §2.7 short-premium carve-out)
- `NOTIONAL_RISK_CAP = 0.015` (per-name notional cap, enforced at
  `compute_short_premium_ev`)
- `ASSIGNMENT_RISK_BPS = 13.0` (assignment-risk haircut on raw credit)
- `WEEKEND_GAP_BPS = 4.0` (additional haircut for the weekend overnight
  on a 7-8 DTE cycle — applied in addition to assignment risk; total
  17 bps haircut on raw credit)
- `MIN_UNIVERSE_SIZE = 20` (refuses to sweep against a near-empty
  universe)
- `EARNINGS_EXCLUSION_DAYS = 2` (Mon entries forced to 5-day buffer
  via viability filter)
- `DTE_MIN = 7`, `DTE_MAX = 8` (snap to Friday weekly expiry)
- I78 thresholds override the locked CLAUDE.md defaults per the prompt:
  Sharpe ≥ 1.0, hit ≥ 0.55, PF ≥ 1.30, sample ≥ 150 (stricter than
  Sleeve D's 1.20 PF / 0.50 hit / 100 trades).

### Sweep result

- Grid: **267 viable param rows** (post viability filter; Cartesian was 648).
- Universe: **30 high-IVR weekly-enabled names** (static fallback).
- Folds: 5 walk-forward folds 2021-2025.
- Jobs: **40,050** (under 50K substrate cap; under $40 cap trivially —
  in-process).
- Result rows: **40,050**, kernel_version `0.0.1-synthetic`.
- Promotion: `passed=False`, **0 / 267** rows clear all eight gates;
  top failing gates `max_drawdown`, `param_robustness`,
  `regime_stability` — all expected on the synthetic kernel.
- Paper promotion **BLOCKED** on synthetic; correct fail-closed
  outcome.

### What was NOT done (deferred)

- Real Lumibot + ThetaData kernel with weekly-expiry handling.
- Perturbation grid driver (gate-6 input).
- Regime classifier feed (gate-8 input).
- Cloud Modal sweep + S3 artifact write — Modal token + bucket apply
  pending.
- Live IV-rank lookup driven into `build_universe`.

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
