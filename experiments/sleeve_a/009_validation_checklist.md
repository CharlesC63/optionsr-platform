# Sleeve A — Validation Checklist (8 Quality Gates)

**Phase:** 1 (Research, planning only)
**Status:** Drafted 2026-04-30 — pending Charles approval
**Cross-references:**
- `OptionsR_Rebuild_Master_Plan_v2.md` §10 — the eight quality gates
- `optionsr_logs/MASTER_LOG.md` rules 9 (gates), 10–12 (deployment policy), 16 (live shadow)
- `experiments/sleeve_a/004_walk_forward_design.md`
- `experiments/sleeve_a/005_cpcv_design.md`
- `experiments/sleeve_a/006_optuna_search_space.md`
- `experiments/sleeve_a/007_ev_gates.md`
- `experiments/sleeve_a/010_first_week_throttle.md`

---

## 1. Purpose

This is the explicit checklist for "is Sleeve A ready to go live?" Each of the 8 quality gates from `OptionsR_Rebuild_Master_Plan_v2.md` §10 has:

- A **pass criterion** (the threshold).
- An **artifact** that proves the criterion is met.
- A **status** (currently all `pending`).
- A **sign-off** field (Charles approves before live cutover).

`MASTER_LOG.md` rule 10 (deployment policy) waives **Gate 6** for v1 only (no 4-week paper Sharpe). The waiver is documented in §3.6 below — the substitute is the first-week throttle (`010_first_week_throttle.md`) plus live-shadow log (`MASTER_LOG.md` rule 16).

## 2. Summary table

| # | Gate | Pass criterion | Artifact path | Status |
|---|---|---|---|---|
| 1 | CPCV positive | ≥ 80% of 45 paths OOS-positive | `experiments/sleeve_a/results/{run_id}/cpcv_summary.parquet` | ☐ pending |
| 2 | DSR > 0 | DSR > 0 at 90% confidence | `experiments/sleeve_a/results/{run_id}/walk_forward_summary.parquet` field `gate_2_dsr` | ☐ pending |
| 3 | PBO < 0.5 | PBO < 0.5 (preferred < 0.15) | same `gate_3_pbo` | ☐ pending |
| 4 | Walk-forward 4/4 folds positive | All 4 feature folds OOS-positive; min OOS Sharpe > −0.2 | `walk_forward_summary.parquet` field `gate_4_feature_folds_positive` | ☐ pending |
| 5 | Multi-lookback ensemble validation | (a) ensemble > best single; (b) every lookback > 0; (c) range / mean < 0.5; (d) leave-one-out drop < 20% | `experiments/sleeve_a/results/{run_id}/ensemble_ablation.parquet` | ☐ pending |
| 6 | Paper trade 4 wks Sharpe > 0.8 | **WAIVED FOR v1** — replaced by §3.6 substitute | `experiments/sleeve_a/results/v1_first_week_review.md` | ☐ waived for v1 |
| 7 | EV / sizing gates implemented | All 6 EV gates in `services/risk/gates.py`, 100% coverage; no-trade ledger live | CI coverage report + `data/no_trade_ledger.parquet` non-empty | ☐ pending |
| 8 | OTel trace replayable | One full signal→trade→fill→reconcile cycle has complete trace; replay test in CI green | Trace link in `docs/runbook.md`; `tests/integration/test_replay.py` green | ☐ pending |

## 3. Per-gate detail

### 3.1 Gate 1 — CPCV positive

**Pass criterion (`OptionsR_Rebuild_Master_Plan_v2.md` §10):** N=10 CPCV with ≥ 80% of 45 combinatorial paths showing positive OOS Sharpe.

**Sleeve-A specific extras** (per `005_cpcv_design.md` §4.1):
- `cpcv_mean_sharpe > 0.4` after stress fill.
- `cpcv_p25_sharpe > 0`.
- `cpcv_max_dd_p95 < 30%`.

**Artifacts:**
- `experiments/sleeve_a/results/{run_id}/cpcv_paths.parquet` — per-path metrics.
- `experiments/sleeve_a/results/{run_id}/cpcv_summary.parquet` — aggregate.

**Validation owners:** Computer (engine), Charles (review).

**Failure handling:** if Gate 1 fails, the sleeve does not advance to Gate 2. If `pct_positive` is 60–80%, Charles may request a tightening of the search space and a re-run. If `pct_positive` < 60%, the hypothesis goes to the cemetery.

**Checklist:**
- [ ] CPCV run completed with N=10, k=2, purge=5 bars, embargo=15 bars.
- [ ] `pct_paths_positive ≥ 80%`.
- [ ] `mean_sharpe > 0.4` (stress fill).
- [ ] `p25_sharpe > 0`.
- [ ] `max_dd_p95 < 30%`.
- [ ] Charles signs off in `cpcv_summary.parquet` `signoff` field.

### 3.2 Gate 2 — DSR > 0

**Pass criterion:** Deflated Sharpe Ratio > 0 at 90% confidence (preferred 95%).

**Method:** Bailey & López de Prado deflation (`004_walk_forward_design.md` §7.2). Account for 200 trials × 20 walk-forward folds + 100 trials × 45 CPCV paths = 8,500 trial-evaluations in the multiplicity correction.

**Artifact:** `walk_forward_summary.parquet` field `gate_2_dsr`. Must be > 0 with 90% lower confidence bound > 0.

**Failure handling:** If DSR is between 0 and 0.5 with the lower CI overlapping zero, narrow the Optuna search space (drop the least-impactful parameters per the SHAP attribution) and re-run. The narrowing reduces multiplicity and may push DSR strictly positive.

**Checklist:**
- [ ] DSR > 0 at 90% confidence.
- [ ] DSR > 0 at 95% confidence (preferred).
- [ ] Multiplicity-corrected for 8,500 trials.
- [ ] Charles signs off.

### 3.3 Gate 3 — PBO < 0.5

**Pass criterion:** Probability of Backtest Overfitting < 0.5; preferred < 0.15.

**Method:** Bailey-Lopez de Prado bootstrap on the IS-OOS Sharpe rank correspondence per fold.

**Artifact:** `walk_forward_summary.parquet` field `gate_3_pbo`.

**Failure handling:** If 0.15 < PBO < 0.5, the sleeve passes the gate but flags as "fragile" — the cockpit shows the PBO badge on every Sleeve A trade card and the eighth-Kelly tier is held longer (200+ trades vs 100). If PBO ≥ 0.5, Reject; cemetery.

**Checklist:**
- [ ] PBO < 0.5.
- [ ] PBO < 0.15 (preferred).
- [ ] Charles signs off.

### 3.4 Gate 4 — Walk-forward 4/4 folds positive

**Pass criterion:** All 4 feature folds (Q1–Q4 2024 OOS, per `004_walk_forward_design.md` §3.1) show positive OOS Sharpe; zero folds with OOS Sharpe < −0.2.

**Artifact:** `walk_forward_summary.parquet` field `gate_4_feature_folds_positive` must equal 4; `gate_4_min_oos_sharpe` > −0.2.

**Failure handling:** If 3-of-4 folds are positive AND the failing fold has Sharpe ∈ [−0.2, 0], the sleeve may go to a single re-run with the regime-pause kill condition active (some folds fail because the strategy was running into a regime it should have paused for). If still 3-of-4, do not deploy.

**Checklist:**
- [ ] 4/4 feature folds positive.
- [ ] Min OOS Sharpe > −0.2.
- [ ] Both mid-fill and stress-fill scenarios pass.
- [ ] Supporting 16 folds: ≥ 12 positive (75%).
- [ ] Charles signs off.

### 3.5 Gate 5 — Multi-lookback ensemble validation

**Pass criterion (all four sub-criteria):**
- (a) Ensemble OOS Sharpe > best single-lookback OOS Sharpe.
- (b) Every individual lookback OOS Sharpe > 0.
- (c) OOS Sharpe range across lookbacks < 50% of mean.
- (d) Removing any single lookback drops ensemble Sharpe by < 20%.

**Method:** Run the full backtest with each of the 5 lookbacks {10, 20, 60, 120, 252} as the single trend signal (no ensemble), then with the full equal-weight ensemble, then with each of 5 "leave-one-out" ensemble configurations.

That is **11 backtests** in addition to the headline run. They share the engine and need not be re-tuned per Optuna; they use the modal θ from walk-forward.

**Artifact:** `experiments/sleeve_a/results/{run_id}/ensemble_ablation.parquet` with one row per configuration:

| Column | Description |
|---|---|
| `config` | `single_L10`, `single_L20`, ..., `single_L252`, `ensemble_full`, `loo_drop_L10`, ..., `loo_drop_L252` |
| `oos_sharpe_after_haircut` | The metric being compared |
| `n_trades` | For sanity |
| `passes_5a` | bool — only on `ensemble_full` row |
| `passes_5b` | bool — only on `ensemble_full` row |
| `passes_5c` | bool — only on `ensemble_full` row |
| `passes_5d` | bool — only on `ensemble_full` row |

**Failure handling:** If 5(a) fails, Sleeve A's multi-lookback premise is wrong on this universe — reject Hypothesis 002 and either deploy the simpler Hypothesis-001 single-frame EMA stack OR cemetery the sleeve. If 5(b)–(d) fail, the ensemble is dominated by a single lookback and is essentially fake; remove the dominant lookback from the ensemble and re-test.

**Checklist:**
- [ ] All 11 ablation backtests run.
- [ ] Sub-criterion (a) passes.
- [ ] Sub-criterion (b) passes.
- [ ] Sub-criterion (c) passes.
- [ ] Sub-criterion (d) passes.
- [ ] Charles signs off.

### 3.6 Gate 6 — Paper trade 4 weeks Sharpe > 0.8 (WAIVED FOR v1)

**Pass criterion (platform default):** 4 weeks paper trading, post-cost Sharpe > 0.8, fills within 10% of modeled slippage, 28 days reconciliation reports without anomaly.

**v1 waiver (`MASTER_LOG.md` rules 10, 12):** No paper trading for v1. The substitute consists of three components, ALL of which must hold:

1. **First-week single-sleeve throttle** (`010_first_week_throttle.md`): only Sleeve A active days 1–5; max 1 entry per session; Charles end-of-session review every day.
2. **Live shadow log** (`MASTER_LOG.md` rule 16): every system recommendation also writes a "what would have happened" log alongside actual trade. This produces a paper-equivalent comparison record from day 1.
3. **Hard caps + kill switch** (`MASTER_LOG.md` rules 13–15): $300/name, 2% daily auto-halt, kill button. Safety derives from these, not from paper time.

**Artifact:** `experiments/sleeve_a/results/v1_first_week_review.md` — Charles writes a 1-page review at end of day 5 with: trade-by-trade outcome, fill-vs-modeled-slip per trade, gate-result per trade, kill triggers fired, and a deploy/pause/extend-throttle decision.

**Future strategies (post-v1)** per `MASTER_LOG.md` rule 11: 4-week paper Sharpe > 0.8 is **mandatory**, no exceptions.

**Checklist (v1 substitute):**
- [ ] First-week throttle plan locked (`010_first_week_throttle.md`).
- [ ] Live-shadow logger producing rows (Phase 0 deliverable).
- [ ] Kill switch operational (Phase 0 deliverable).
- [ ] Daily auto-halt operational (Phase 0 deliverable).
- [ ] $300 per-name cap operational (Phase 0 deliverable).
- [ ] After day 5: Charles signs off `v1_first_week_review.md` with explicit go/no-go.

### 3.7 Gate 7 — EV / sizing gates implemented

**Pass criterion (`OptionsR_Rebuild_Master_Plan_v2.md` §10):**
- All six pre-trade gates from `007_ev_gates.md` implemented in `services/risk/gates.py`.
- 100% test coverage on `services/risk/`.
- No-trade ledger operational and populated during paper period.
- Sizing tier ladder operational.

**Artifacts:**
- `services/risk/gates.py` — 6 gate functions with unit tests.
- CI coverage report on `services/risk/` ≥ 100%.
- `data/no_trade_ledger.parquet` with rows from the live shadow / first-week throttle.
- `services/risk/sizing.py` — eighth/quarter/half/three-quarter Kelly tier handling.

**Checklist:**
- [ ] Gate 1 (positive raw EV) implemented + unit tested.
- [ ] Gate 2 (50% haircut EV) implemented + unit tested.
- [ ] Gate 3 (two-sided self-quote) implemented + unit tested.
- [ ] Gate 4 (vega budget) implemented + unit tested.
- [ ] Gate 5 (spread/mid cap) implemented + unit tested.
- [ ] Gate 6 (time-of-day window) implemented + unit tested.
- [ ] CI coverage on `services/risk/` = 100%.
- [ ] No-trade ledger has rows from at least one paper or live-shadow session.
- [ ] Sizing tier ladder produces correct fraction at each tier (verified by unit tests).
- [ ] Charles signs off.

### 3.8 Gate 8 — OTel trace replayable

**Pass criterion (`OptionsR_Rebuild_Master_Plan_v2.md` §10):**
- At least one full signal → risk check → execution → fill → reconciliation cycle has a complete OTel trace in Tempo/Jaeger.
- Trace shows all 7 agents with gate-by-gate Risk Agent results as span attributes.
- The decision is replayable: given the same logged inputs, the agents produce the same outputs (deterministic).

**Artifacts:**
- Trace URL committed to `docs/runbook.md`.
- Replay test in CI: `tests/integration/test_replay.py`.
- Test asserts re-running the recorded inputs produces byte-identical decision outputs.

**Sleeve-A specifics:**
- Trace must include the sleeve scan emission, the multi-lookback ensemble computation, all 6 EV gates' pass/fail, the sizing decision (eighth-Kelly + caps), and the IBKR fill round-trip.
- Trace span attributes must include `confluence_count`, `trend_ensemble_score`, `kelly_full`, `kelly_used`, `cap_binding`, and the `gate_results` JSON.

**Checklist:**
- [ ] At least one Sleeve-A end-to-end trace captured in Tempo/Jaeger.
- [ ] Trace shows all 7 agents.
- [ ] Risk Agent span has 6 gate attributes.
- [ ] Replay test runs and passes (deterministic re-execution).
- [ ] Trace URL in `docs/runbook.md`.
- [ ] Charles signs off.

## 4. The 5 sleeve-scan-quality gates (operational layer, not deployment)

Distinct from the 8 deployment gates above. The 8 sleeve-scan gates from `000_overview.md` §8 run **per (symbol, bar)** and gate which candidates make it to the EV gates. They are validated indirectly by Gate 4/5 (the strategy backtest) — if the scan gates were broken, Gate 4 would fail.

There is no separate sign-off for the scan gates. They are tested via the engine's CI: a fixture-based replay test asserts that the same bar window produces identical candidates run-over-run (`sleeve_scan_designs.md` §1.2 hard rule 5).

## 5. Sequence and dependencies

The gates are **partially ordered**:

```
Gate 7 (Risk Agent + 6 EV gates implemented)
   ↓
Gate 8 (OTel trace replayable) — depends on Gate 7's gate-result spans
   ↓
[Backtest engine wired in Phase 2]
   ↓
Gate 5 (Ensemble validation) — runs first, smallest compute
   ↓
Gate 4 (Walk-forward) — depends on Gate 5's parameter set being trustworthy
   ↓
Gate 3 (PBO) — derived from walk-forward outputs
Gate 2 (DSR) — derived from walk-forward outputs
   ↓
Gate 1 (CPCV) — most expensive; runs only if Gates 4, 3, 2 pass
   ↓
Gate 6 (paper waived for v1; first-week throttle substitute) — final live operational gate
   ↓
LIVE
```

Gates 7 and 8 are infrastructure gates that the platform team owns; they must be green before any sleeve can clear Gates 1–5 because the gate framework runs through them.

## 6. Sign-off ledger

Each gate's sign-off is a row in `experiments/sleeve_a/signoffs.parquet`:

| Column | Type |
|---|---|
| `gate_id` | int 1..8 |
| `passed` | bool |
| `passed_at` | timestamp |
| `signed_by` | str (Charles) |
| `artifact_path` | str |
| `metric_value` | float (the headline number for that gate) |
| `note` | str |

Sleeve A is "live-ready" when `signoffs.parquet` has 8 rows with `passed=True` (Gate 6 has `passed=True` with `note='WAIVED v1; first-week throttle substitute'`).

## 7. Open questions Charles must close

1. **Gate 6 substitute strictness.** Are the three components in §3.6 (throttle + shadow + Phase-0 safety) sufficient for v1, or is one more required (e.g., explicit 1-week paper run before the cutover)?
2. **Gate 4 scope.** 4 feature folds in 2024. Could be 1-fold-per-year 2021–2024 for regime diversity. Confirm.
3. **Gate 1 secondary thresholds.** Strict mean_sharpe > 0.4 + p25 > 0 + max_dd_p95 < 30. All required, or just mean_sharpe?
4. **Gate 5 ablation set.** 11 backtests. Do we add the random-baseline as a 12th comparator?
5. **Gate 7 coverage = 100%.** Strict. Confirm.
6. **Sign-off process.** Spec is `signoffs.parquet`. Could also be a markdown doc. Confirm parquet.
