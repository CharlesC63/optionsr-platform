# Wave J — Real-Kernel Re-Sweep Plan

**Date:** 2026-05-02
**Trigger:** Post-Wave-G AWS apply (PR 15 merge + `terraform apply` + state-store verified) and ThetaData OPTION.PRO subscription confirmed seeded.
**Goal:** Re-run all 11 Phase 2 sleeve sweeps against the **real Lumibot + ThetaData kernel** so promotion decisions stop being blocked on synthetic-kernel structural fail-closes.

All 11 sleeves passed their synthetic kernel sweeps with **0/all-rows passing**. This is the correct fail-closed outcome — synthetic kernel emits hash-seeded P&L decoupled from true signal. Real-kernel sweep is the next admissibility gate.

---

## 1. Pre-conditions Before Any Re-Sweep Starts

Sequenced; do not skip.

1. PR 3 merged to `main`.
2. PR 15 merged to `main`.
3. `terraform apply` completed for `infra/environments/prod/`. State-store verified (DynamoDB lock + S3 versioned bucket).
4. Modal account validated, token rotated, secret seeded into AWS Secrets Manager.
5. ThetaData OPTION.PRO subscription confirmed active; concurrency 8 verified; cache seeded for symbols listed per sleeve below.
6. `s3://optionsr-research-artifacts/` bucket exists and `pytest` against `optionsr_compute.modal_runner.write_artifacts` ends green.
7. `libs/optionsr_compute/src/optionsr_compute/modal_runner.py` `KERNEL_VERSION` flipped from `"0.0.1-synthetic"` to `"0.0.1-real"`.
8. PRs 4, 5, 6, 7, 8, 9, 10, 11, 12, 13, 14 all merged to `main` (so each sleeve's locked constants are on trunk).

---

## 2. Promotion Sequence

Run order is dictated by data-availability and risk:

1. **Long stock-side (no options data dependency, lowest cost)** — A2, B1, B4, QB
2. **Short premium (requires daily option chain data)** — D, I39, I78
3. **Special-data** — 0DTE (1-min option tape), M (VIX/HYG/LQD)
4. **Validation only** — MR (skeleton-only), B3 (lock-defence; HOLD remains the verdict pending real-kernel)

This matches the merge order of `docs/wave_j_merge_order.md` Section 5 Step 3.

---

## 3. Per-Sleeve Re-Sweep Plan

### 3.1 Sleeve A2 — Trend-Pullback Long
| dimension | value |
|-----------|-------|
| data dependencies | ThetaData STOCK.FREE daily bars; 35 names; lookback 2018–2026 |
| param-grid | 206 viable rows × 35 names × 5 folds = **36,050 jobs** |
| Modal cost (estimate) | ~$36 |
| wall-clock (estimate) | 90 min |
| acceptance | ≥ 1 row passes 8-gate post-cost: Sharpe ≥ 1.0, MaxDD ≤ 0.15, hit ≥ 0.45, PF ≥ 1.40, t-stat ≥ 2.0, OOS/IS ≥ 0.70, n ≥ 150 |
| promotion path | If ≥1 row passes → admit to paper soak (30d) at quarter-Kelly. If 0 rows → memo Charles, freeze sleeve. |

### 3.2 Sleeve B1 — Dip-Buy Uptrend
| dimension | value |
|-----------|-------|
| data dependencies | STOCK.FREE daily bars; 33 names; 2018–2026 |
| param-grid | 33 × 250 × 5 = **41,250 jobs** |
| Modal cost (estimate) | ~$41 |
| wall-clock (estimate) | 95 min |
| acceptance | Sharpe ≥ 1.0, MaxDD ≤ 0.15, hit ≥ 0.55, PF ≥ 1.40, n ≥ 200 |
| promotion path | Per A2 above. |

### 3.3 Sleeve B4 — Breakout-Continuation Long
| dimension | value |
|-----------|-------|
| data dependencies | STOCK.FREE daily bars; 30 names |
| param-grid | 250 × 30 × 5 = **37,500 jobs** |
| Modal cost (estimate) | ~$37.50 |
| wall-clock (estimate) | 90 min |
| acceptance | Per Sleeve B4 locked constants (`docs/locked_constants.md` §5) |
| promotion path | Per A2. Note: real-kernel result expected to validate Charles's existing Sleeve B4 trade evidence. |

### 3.4 Sleeve QB — Quality Breakout
| dimension | value |
|-----------|-------|
| data dependencies | STOCK.FREE daily bars + fundamentals snapshot (FCF, EBITDA margin, ROIC, EPS stability) for 30 quality-tier names |
| param-grid | 230 × 30 × 5 = **34,500 jobs** |
| Modal cost (estimate) | ~$34.50 |
| wall-clock (estimate) | 85 min |
| acceptance | Per Sleeve QB locked constants. |
| promotion path | Per A2. |

### 3.5 Sleeve D — Premium Collection
| dimension | value |
|-----------|-------|
| data dependencies | OPTION.PRO daily option chain for 25 high-IVR names; STOCK.FREE underlier; **earnings calendar** for exclusion windows |
| param-grid | 400 × 25 × 5 = **50,000 jobs** (substrate cap) |
| Modal cost (estimate) | ~$50 |
| wall-clock (estimate) | 120 min |
| acceptance | Sharpe ≥ 1.0, **MaxDD ≤ 0.18 (§2.7 carve-out)**, hit ≥ 0.55, PF ≥ 1.20, n ≥ 100 |
| promotion path | Per A2. **Hard gate:** Charles confirms no overlap with paper-traded names (SPY/IWM exclusion). |

### 3.6 Sleeve I39 — Income 3-9 DTE Short Premium
| dimension | value |
|-----------|-------|
| data dependencies | OPTION.PRO daily/weekly option chain; 30 high-IVR names; earnings calendar |
| param-grid | 239 × 30 × 5 = **35,850 jobs** |
| Modal cost (estimate) | ~$35.85 |
| wall-clock (estimate) | 90 min |
| acceptance | Per Sleeve I39 locked constants (`docs/locked_constants.md` §7). MaxDD ≤ 0.18 (§2.7 carve-out). |
| promotion path | Per D. Higher assignment-risk friction (15 bps vs 12 bps for D). |

### 3.7 Sleeve I78 — Income 7-8 DTE Weekly Short Premium
| dimension | value |
|-----------|-------|
| data dependencies | OPTION.PRO weekly option chain; 30 weekly-enabled names; earnings calendar |
| param-grid | 267 × 30 × 5 = **40,050 jobs** |
| Modal cost (estimate) | ~$40 |
| wall-clock (estimate) | 95 min |
| acceptance | Per Sleeve I78 locked constants. MaxDD ≤ 0.18. Weekend-gap friction 4 bps included. |
| promotion path | Per D. |

### 3.8 Sleeve 0DTE — SPX Same-Day
| dimension | value |
|-----------|-------|
| data dependencies | **OPTION.PRO 1-min option tape** for SPX/XSP/SPY 0DTE; INDEX.FREE VIX9D + VIX intraday |
| param-grid | 311 × 3 × 5 = **4,665 jobs** |
| Modal cost (estimate) | ~$5 |
| wall-clock (estimate) | 25 min |
| acceptance | Per Sleeve 0DTE dedicated tighter caps. **Sharpe ≥ 1.20**, MaxDD ≤ 0.12, hit ≥ 0.65, PF ≥ 1.40, n ≥ 250. |
| promotion path | If passes, **paper-only for 60 days minimum** (vs 30d for daily sleeves) given gamma-tail risk. |

### 3.9 Sleeve M — Macro Tail Hedge
| dimension | value |
|-----------|-------|
| data dependencies | INDEX.FREE VIX/VIX3M; STOCK.FREE HYG/LQD; SPY for realised-vol z-score; 6 instruments × full history |
| param-grid | 180 × 6 × 5 = **5,400 jobs** |
| Modal cost (estimate) | ~$5 |
| wall-clock (estimate) | 25 min |
| acceptance | **`TailHedgeEffectiveness` gate** (replaces EV gate): bottom-decile-of-book-PnL hit-rate ≥ 0.70, PF ≥ 1.0, n_tail ≥ 80, annualised cost ≤ 1.5% NAV. Sharpe and MaxDD gates **N/A** for this sleeve. |
| promotion path | Phase-4-only. No paper trading at Phase 1-3. Reviewed only when Charles signs off live capital launch and book PnL is large enough that an insurance leg is meaningful. |

### 3.10 Sleeve MR — Pure Mean Reversion
| dimension | value |
|-----------|-------|
| data dependencies | STOCK.FREE daily bars; 32 range-bound names (ADX ≤ 25 universe filter) |
| param-grid | 256 × 32 × 5 = **40,960 jobs** |
| Modal cost (estimate) | ~$41 |
| wall-clock (estimate) | 95 min |
| acceptance | Per Sleeve MR locked constants. |
| promotion path | Validation only. If passes, paper-soak 30d before Charles sign-off. |

### 3.11 Sleeve B3 — Capitulation Long (validation re-sweep)
| dimension | value |
|-----------|-------|
| data dependencies | STOCK.FREE daily bars; 33 names; lock-defence sweep |
| param-grid | 33 × 20 perturbations × 5 folds = **3,300 jobs** |
| Modal cost (estimate) | ~$3 |
| wall-clock (estimate) | 15 min |
| acceptance | **Validation tier (tightened):** hit ≥ 0.55, PF ≥ 1.5, Sharpe ≥ 1.2, MaxDD ≤ 0.12, ≥100 trades/fold |
| promotion path | If passes, lock the existing B3 design unchanged. If fails, B3 stays on HOLD — no live capital. |

---

## 4. Total Cost & Wall-Clock Estimate

| sleeve | jobs | cost | wall |
|--------|------|------|------|
| A2 | 36,050 | $36.05 | 90 min |
| B1 | 41,250 | $41.25 | 95 min |
| B4 | 37,500 | $37.50 | 90 min |
| QB | 34,500 | $34.50 | 85 min |
| D | 50,000 | $50.00 | 120 min |
| I39 | 35,850 | $35.85 | 90 min |
| I78 | 40,050 | $40.05 | 95 min |
| 0DTE | 4,665 | $5.00 | 25 min |
| M | 5,400 | $5.00 | 25 min |
| MR | 40,960 | $40.96 | 95 min |
| B3 | 3,300 | $3.00 | 15 min |
| **TOTAL** | **329,525** | **$329.16** | **825 min (~14 h)** |

Adjusted estimate is closer to **$329** than the $200 figure quoted in the task brief; the difference is the higher per-job cost on real-kernel (heavier I/O against ThetaData) versus the synthetic kernel. Charles approves the budget before sweeps run.

If sleeves run in parallel (Modal `.map()` fan-out across 8 concurrent workers), elapsed time drops to ~3–4 h end-to-end.

---

## 5. Per-Sleeve Acceptance & Promotion Decision Matrix

| sleeve | rows pass → action | rows fail → action |
|--------|--------------------|---------------------|
| A2, B1, B4, QB | Admit to paper soak (30d) at quarter-Kelly | Memo Charles; freeze sleeve. |
| D, I39, I78 | Admit to paper soak (30d) at quarter-Kelly. **No overlap with Sleeve A names.** | Memo Charles; freeze sleeve. |
| 0DTE | Admit to **60d** paper soak at quarter-Kelly. Hard auto-flatten 15:30 ET. | Memo Charles; freeze. |
| M | Phase-4-only review; no paper. | No action; sleeve stays research-only. |
| MR | Admit to paper soak (30d). | Memo Charles; freeze. |
| B3 | Lock unchanged; current quarter-Kelly tier intact. | Sleeve stays on HOLD; no live capital. |

---

## 6. Sweep Execution Pattern

For each sleeve:

```
modal run libs/optionsr_compute/scripts/run_sleeve_<id>_research.py \
  --kernel real \
  --sweep-id sleeve-<id>-real-2026-05-XX \
  --output s3://optionsr-research-artifacts/<sleeve>/<sweep-id>/ \
  --max-jobs <per-table-above>
```

Artifacts:
- `results.parquet` — per-row gate-pass/fail, P&L, Sharpe, MaxDD, hit, PF, t-stat, OOS/IS.
- `manifest.json` — kernel version, data hash, ThetaData symbols, sweep grid, total cost.
- `verdict.md` — one-page summary in `docs/research_artifacts_<sleeve>/<sweep-id>/verdict.md`.

---

## 7. Memo Format for Charles

After each sleeve completes, the executing agent writes a 1-page promotion memo with:
- Verdict line (PASS / FAIL / HOLD).
- Top-pass row's locked-constant tuple if PASS.
- Top failing gates by row count if FAIL.
- Recommended action (admit to paper / memo + freeze / lock unchanged).
- Sign-off checkbox for Charles.

---

## 8. Out-of-Scope

- No constants relaxation. If a sleeve fails real-kernel, it stays frozen.
- No cross-sleeve correlation analysis here — that is downstream of Phase 4 capital allocation.
- No paper-soak measurement here — that is downstream of admission decision.

---

## 9. Sign-Off

| Step | Owner | Signed |
|------|-------|--------|
| Approve $329 budget for real-kernel re-sweep | Charles | [ ] |
| Confirm pre-conditions §1 satisfied | Charles | [ ] |
| Approve sleeve-by-sleeve promotion decisions | Charles | [ ] |
