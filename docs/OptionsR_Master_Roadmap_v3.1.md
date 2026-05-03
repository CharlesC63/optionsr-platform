# OptionsR — Master Roadmap v3.1 (Phase 1 → Phase 6)

**Author:** Senior Quant, OptionsR
**Date:** 2026-05-02 (v3.1 sign-off update)
**Supersedes:** OptionsR_Master_Roadmap_v3.md (same date), OptionsR_Path_To_Live_Plan.md
**Anchors:** Master Plan v2, Sleeve Research Plan v1, optionsr_logs/MASTER_LOG.md, docs/wave_j_*.md (Wave J sign-off package)
**Capital target:** $6,000 → seven figures, multi-year horizon
**Status of this document:** governing plan for the next 6 months. All estimates are best-effort and reversible.

---

## Status as of 2026-05-02 — Wave J Sign-Off Snapshot

The autonomous Phase 2-6 build approved on 2026-05-02 02:34 EDT has shipped. Seventeen PRs are open against `main`, none merged. This v3.1 update captures completion stamps for every phase as of Wave J close.

| Phase | Name | Status | PRs |
|-------|------|--------|-----|
| Phase 0 | Foundation | **DONE** | (pre-PR scaffolding) |
| Phase 1 | Paper Proving (Sleeve A) | **PENDING** — blocked on Charles enabling TWS API socket; PR 2 ships IBKRBroker | PR 1, PR 2 |
| Phase 2 | Sleeve Research Factory | **DONE on synthetic kernel; real-kernel re-sweep PENDING** — all 11 sleeves through 8-gate, fail-closed (correct discipline) | PR 3 (substrate), PRs 4-14 (sleeves) |
| Phase 3 | AWS Production Cutover | **PLANNED** — terraform validate clean, 89-resource plan, NOT applied | PR 15 |
| Phase 4 | Live Capital Ramp | **EXPLICITLY EXCLUDED** until real-kernel data arrives and `docs/phase_4_preflight.md` is signed | (none) |
| Phase 5 | Cockpit + Ops | **DONE (read-only)** — 7 views, kill-switch wired, writes flag hard-off | PR 16 |
| Phase 6 | Continuous Research | **SCAFFOLDING DONE (DRAFT)** — nightly loop, 9 kill-switches, auto-merge OFF | PR 17 |

**Resource counts (all 17 PRs combined):**
- ~313K synthetic-kernel sweep jobs ran in subagent sandboxes against the in-process `run_local_sweep` fallback. Modal app `optionsr-research` was authored but not deployed during waves C–F. **Actual Modal compute spend across waves C–F: $0.** Real-kernel re-sweep (post deployment) is estimated at ~$329 per `docs/real_kernel_resweep_plan.md`.
- 89 Terraform resources across 3 module suites (Phase 3 + Cockpit + Hypothesis Batch).
- 4 agent Dockerfiles + 1 Cockpit container (5 images, none yet pushed to ECR).
- 2,800+ tests passing across the trunk (post-merge expectation).
- 11 sleeves locked: A (legacy validated), A2, B1, B3, B4, D, I39, I78, M, MR, QB, 0DTE.

**Wave J deliverables:**
- `docs/wave_j_merge_order.md` — 17-PR topological merge sequence.
- `docs/wave_j_conflict_scan.md` — cross-PR file-touch conflict surface.
- `docs/locked_constants.md` — canonical Hypothesis-Agent allowlist source-of-truth.
- `docs/real_kernel_resweep_plan.md` — $329 / 14 h sweep against real Lumibot + ThetaData.
- `docs/wave_j_e2e_smoke.md` — pre-merge smoke verification plan.
- `docs/phase_4_preflight.md` — 10-section sign-off gate before live capital.
- `docs/wave_j_cost_model.md` — $377-412/mo idle envelope.

**Phase 4 still EXPLICITLY EXCLUDED.** No live capital until: (a) real-kernel re-sweep PASSED 8-gate per sleeve, (b) ≥30-day paper soak per sleeve, (c) all 10 sections of `docs/phase_4_preflight.md` signed by Charles, (d) AWS canary clean ≥7 days post-`terraform apply`.

---

## 0. Executive Summary

OptionsR has finished the architectural build. The repo carries seven agents, twelve sleeve scanners, eleven indicator modules, the Quarter-Kelly risk envelope, the Postgres outbox / Redis pub-sub plumbing, and a 2,715-test suite that is fully green. ThetaData OPTION.PRO is live on Charles's Mac, AWS account 569016464204 is unblocked at the IAM layer, and the IBKRBroker adapter has shipped against `ib_async` with 200 unit tests passing. The single piece still in flight is the live paper-trade end-to-end proof for Sleeve A through TWS — that is the gate to the rest of the plan.

The next 6 months separate cleanly into six phases. Phase 1 finishes the Sleeve A paper proof and runs a 30-day soak on local infra. Phase 2 is the sleeve research factory: each of the remaining eleven sleeves goes through a six-step research workflow that ends in 8-gate validation and paper promotion, with a deliberate ordering that maximizes decorrelation and protects the directional book early. Phase 3 cuts the validated paper stack onto AWS — IB Gateway on EC2, ECS/Fargate for the agents, RDS, ElastiCache, the works — with a one-week canary in paper before any live capital touches the production network path. Phase 4 ramps live capital from $6K on Sleeve A only to a multi-sleeve Quarter-Kelly book by month four, with explicit hurdle and kill triggers. Phase 5 ships the cockpit, the auto-journal, and the disaster-recovery layer. Phase 6 turns the Hypothesis Agent loose to do unsupervised research nightly.

The critical path is short and unforgiving: live paper E2E → 30-day Sleeve A soak → AWS cutover canary → first live $6K. Everything else is parallelizable around it. Single points of failure are TWS / IB Gateway, ThetaData uptime, and Charles's availability for the daily review window in Phase 4. The estimates in this document are calendar estimates against full-time engineering effort; all are reversible and revisited at each phase exit.

---

## 1. Current State Assessment

### 1.1 Code shipped and green

- **Repository:** [github.com/CharlesC63/optionsr-platform](https://github.com/CharlesC63/optionsr-platform), branch `feat/ibkr-broker` off `chore/sleeve-a-design-decisions`, PR #1 open.
- **Lines of Python:** ~75,400 across 325 source files.
- **Tests:** 2,715 passing, 0 failing, 106 skipped at the repo root pre-IBKR work; +200 added on the IBKR branch (2 skipped, gated on live TWS).
- **Agents:** 7 — Orchestrator, Regime, Hypothesis, Signal Research, Risk, Execution, Monitor — with full message contracts, healthchecks, and OTEL tracing.
- **Sleeve scanners:** 12 deterministic Python modules (~5,300 lines combined) at [agents/hypothesis/src/optionsr_hypothesis/sleeves/](file:///home/user/workspace/optionsr-platform/agents/hypothesis/src/optionsr_hypothesis/sleeves/) — A, A2, B1, B3, B4, MR, 0DTE, I39, I78, D, QB, M.
- **Indicator library:** 11 modules at [libs/optionsr_core/src/optionsr_core/indicators/](file:///home/user/workspace/optionsr-platform/libs/optionsr_core/src/optionsr_core/indicators/) — EMA-Fib stack, Squeeze Ultra, B3 Ensemble, Momentum Continuation, Quant Pivots, Ten X Bars, Hi/Lo Pro, Reversal Signals, Ready-Aim-Fire, plus base.
- **Risk + execution:** Quarter-Kelly tier ladder, six pre-trade EV gates, daily/weekly stops, combo orders, reconciliation, order book — currently exercised against `MockBroker` in unit tests and `IBKRBroker` against fake-`ib_async` in the new suite.
- **Backtest:** Sleeve A engine (439 lines) is real; signal engine, decision engine, EV gate, sizer, kill switch, replay writer all wired. Walk-forward harness (~400 lines) is partial.
- **Infra:** docker-compose with 14 services and healthchecks; EC2 bootstrap scripts; Terraform IaC at [infra/environments/dev/](file:///home/user/workspace/optionsr-platform/infra/environments/dev/) validates clean but is **not yet applied**.
- **CI gates:** ruff lint + format clean, mypy 6/7 budget on agents, the IBKR branch hits ruff and mypy clean on `agents/execution`.
- **Schemas:** 22+ JSON message schemas with v1/v2 versioning; migration chain 0001 → 0010 contiguous and reversible.
- **ThetaData skill:** user-scoped at [skills/user/thetadata-api/](file:///home/user/workspace/skills/user/thetadata-api/), ~95 KB across SKILL.md, endpoint catalog, runnable examples, full sync+async adapter template; verified live against probe3.

### 1.2 Code NOT shipped but designed

The Path-to-Live plan and the final audit catalogue these gaps. They remain the same after the IBKR broker ship; nothing else has been closed.

**Validation engine stubs (block 8-gate validation):**

| File | Status | Blocks |
|------|--------|--------|
| [libs/optionsr_bt/cpcv.py](file:///home/user/workspace/optionsr-platform/libs/optionsr_bt/cpcv.py) | 23-line stub | Gate 1 (CPCV) |
| [libs/optionsr_bt/walk_forward.py](file:///home/user/workspace/optionsr-platform/libs/optionsr_bt/walk_forward.py) | 23-line orchestrator stub | Gate 4 |
| [libs/optionsr_bt/engine.py](file:///home/user/workspace/optionsr-platform/libs/optionsr_bt/engine.py) | 31-line multi-sleeve stub | Multi-sleeve runs |
| [libs/optionsr_ml/hmm_regime.py](file:///home/user/workspace/optionsr-platform/libs/optionsr_ml/hmm_regime.py) | 27-line stub | Regime Agent live state |
| [libs/optionsr_ml/optuna_wrapper.py](file:///home/user/workspace/optionsr-platform/libs/optionsr_ml/optuna_wrapper.py) | 21-line stub | Bayesian fine-tune |
| [libs/optionsr_ml/shap_diagnostics.py](file:///home/user/workspace/optionsr-platform/libs/optionsr_ml/shap_diagnostics.py) | 10-line stub | Feature attribution |

**Modules not yet existing:**

- `libs/optionsr_bt/dsr_pbo.py` — Deflated Sharpe + Probability of Backtest Overfitting (Gates 2, 3)
- `libs/optionsr_bt/perturbation.py` — ±20% parameter stability
- `libs/optionsr_bt/manifest.py` — code SHA + config hash + data version + seed for reproducibility
- `libs/optionsr_ml/meta_labeler.py` — gradient-boosted precision filter
- `libs/optionsr_ml/stacking.py` — XGBoost ensemble combiner
- `libs/optionsr_data/adapters/thetadata_adapter.py` — to be ported from the user skill template
- `libs/optionsr_features/` — feature store package (EMA stack, B3 components, IV percentile, parquet)

**Sleeve scanner readiness:** all twelve modules emit schema-valid candidates today, but most fall back to a deterministic stub factory (`_stub_factory.py`) when feature inputs are absent — search the package for `build_stub_candidate` returns 50+ hits. Treat the scanners as wiring-only until each sleeve is researched in Phase 2.

**Open audit findings (final auditor 2026-05-01):**

| # | Severity | Finding | Status |
|---|----------|---------|--------|
| 1 | HIGH | `agents/signal_research/__main__.py:27` hardcodes port 8006 | open |
| 2 | HIGH | Production `IBKRBroker` not implemented | **closed** by `feat/ibkr-broker` |
| 3 | MEDIUM | Sleeve scanners live in Hypothesis vs Master Plan §2.3 (Signal Research) | open — needs Lock 19 |
| 4 | MEDIUM | `hypothesis_proposal` schemas exist but no LLM producer wired | open — Phase 6 |
| 5 | LOW | `agents/` vs `services/` directory rename undocumented | open — Lock 20 |

### 1.3 External dependencies — state

| Dependency | State | Notes |
|------------|-------|-------|
| **IBKR account** | Funded $6K, paper credentials open | Charles homework partial — live API creds not yet generated. |
| **TWS API** | Skill shipped, IBKRBroker built against `ib_async` ≥ 2.0 | Phase 1 mode is TWS on Mac at `127.0.0.1:7497`. Phase 3 mode is IB Gateway on EC2. |
| **ThetaData** | OPTION.PRO + STOCK.FREE + INDEX.FREE active, ~$175/mo, Terminal v3 running on Mac | Concurrency 8, REST on `:25503/v3/`, MCP SSE on `:25503/mcp/sse`. Not yet wired into the OptionsR adapter. |
| **Massive** | Bundle status unknown to this author, paper-OK | Decision: do we upgrade pre-Phase 2 if real-time L1/L2 needed for intraday sleeves I39/I78? Defaulted no until intraday sleeves enter research. |
| **Unusual Whales** | Treated as filter-only per Lock | Not on the critical path through Phase 3. |
| **AWS account** | 569016464204 (OptionsR) unblocked, IAM administrator on user, region us-east-1, VPC vpc-07fc6663b3154974a | Terraform validated, **not applied**. Apply gates Phase 3. |
| **Compute strategy** | **Undecided as of today.** Master Plan v2 assumes AWS Batch for research compute. Hybrid Modal + AWS proposal locked in §3.6 below. | Modal account not yet created. No `libs/optionsr_compute/` package. |

### 1.4 Sleeve readiness rubric

Each sleeve gets one of four verdicts. **validated** = backtest-validated at the legacy engine level and ready for paper. **scanner-only** = the Python module compiles candidates but no quantitative validation exists yet on real OPRA data. **skeleton-only** = wired into the agent loop but the candidate fallback is the stub factory. **phase-4-only** = research is deliberately deferred.

| Sleeve | Verdict | One-line basis |
|--------|---------|----------------|
| A — Trend Continuation Long | **validated** | 6,964-trade legacy engine evidence at 57.9% win rate; module is real, not stub. |
| B1 — Dip-Buy Uptrend | **scanner-only** | Module is real, fallback is stub; partially researched in Sleeve Plan §1.2. |
| B3 — Capitulation Long | **scanner-only** | B3-Ensemble indicator exists; module hybrid (real path + stub fallback); reformulated in Sleeve Plan §1.3. |
| B4 — Charles's existing trade | **skeleton-only** | 85-line module, full validation pending against Charles's own track record. |
| A2 — Bearish Trend | **skeleton-only** | Symmetric to A; module emits stub candidates for the inverse alignment. |
| MR — Pure Mean Reversion | **skeleton-only** | Iron-condor scaffolding in module, stub geometry. |
| QB — Quick Bearish MR | **skeleton-only** | Symmetric to MR; stub fallback. |
| 0DTE — SPX Same-Day | **skeleton-only** | Module gated on paper-only sizing; needs SPX-specific data acquisition (intraday IV, OI by strike) before research. |
| I39 — 39-min Intraday | **skeleton-only** | First intraday sleeve; needs intraday bar data and minute-level NBBO. |
| I78 — 78-min Intraday | **skeleton-only** | Second intraday; same data prerequisite. |
| D — Premium Collection | **scanner-only** | Real module (630 lines, credit-spread candidate selection live), pending validation. |
| M — Macro Index Overlay | **phase-4-only** | Sleeve Plan §3 marks this as a Phase 4+ candidate; research-only for now. |

The rubric drives the Phase 2 ordering in §3 below.

---

## 2. Phase 1 — Paper Proving (Sleeve A)

**Goal.** Prove the full live trade lifecycle on Sleeve A, end-to-end through TWS paper, then accumulate 30 calendar days of paper trades for tape comparison against the backtest distribution.

**Calendar estimate.** 5–6 weeks total (1 week to ship the live E2E proof, then 30 trading days of soak running concurrently with 8-gate validation work).

**Exit criteria.**
1. One good Sleeve A trade lifecycle observed end-to-end against TWS paper: signal → risk gate → order → working state → fill → reconciliation → P&L attribution.
2. One good cancel observed and logged.
3. One good reject observed and logged (Risk Agent or IBKR side, doesn't matter, but the path must be exercised).
4. 30 calendar days of paper trades on Sleeve A with at least 30 distinct trade events.
5. Sleeve A clears 8-gate validation against the paper-trade tape with realized post-cost Sharpe within 1 SD of the CPCV PSR-10th-percentile estimate.
6. Zero risk-envelope breaches across the soak.
7. p95 order-event latency < 500 ms.

### 2.1 Sub-phase 1.1 — IBKRBroker ships (in flight)

The IBKRBroker adapter is built and unit-tested against fake `ib_async`. What remains:

- Charles starts TWS in paper mode with API enabled at port 7497, "localhost only" checked, Read-Only off.
- We run the gated live test (`IBKR_LIVE_TEST=1 pytest -m live_ibkr`) — SPY far-OTM put limit at 0.01, immediate cancel — and capture timestamps + IBKR perm ids in a dated log under `optionsr_logs/`.
- Then the Sleeve A E2E test (`IBKR_LIVE_TEST=1 pytest -m live_ibkr_e2e`) — SPY long-call vertical 500/505, 30–45 DTE, qty 1, limit 0.05 — and verify `working_order_ids` drains after `cancel_all`.

This is the one-week sub-phase. It exists to convert the test stubs into real network round-trips, not to generate alpha.

### 2.2 Sub-phase 1.2 — Sleeve A live paper E2E proven

The three "good" events above must be observed in a single paper session, with full OTEL trace from signal generation through monitor reconciliation. The trace is committed to `docs/runbook.md` per Master Plan §10 Gate 8. This is the proof that the production network path matches the local mock path.

**Recommendation:** keep the broker on the Mac side for this entire sub-phase. Do not distract by chasing AWS migration. The point of Phase 1 is to prove the loop, not to prove the deployment topology.

### 2.3 Sub-phase 1.3 — Sleeve A 30-day paper soak

Sleeve A trades all qualifying signals during a 30-day window, eighth-Kelly sizing, 1-contract cap. The Monitor Agent collects realized vs expected per trade and emits a daily reconciliation report. We measure:

- Realized post-cost Sharpe vs CPCV PSR-10th
- Fill-quality drift: actual slippage vs modeled `costs.yaml` slippage
- Order-event latency p50/p95/p99
- Reject rate, cancel rate, partial-fill rate
- Risk-envelope flag count (must be zero)

**What we tune during the soak.** Only `costs.yaml` and Risk Agent thresholds. Sleeve A signal logic is frozen — no sneaky tuning to make the tape look prettier. If the realized Sharpe is materially below the backtest, we treat it as Gate 6 failure and Phase 1 does not exit, regardless of how appealing a knob looks.

### 2.4 Sub-phase 1.4 — 8-gate validation against the paper tape

Concurrently with the soak, we ship the validation engine stubs from §1.2. This is parallelizable engineering work — five validation modules, one ML module — and tracks the original Path-to-Live Phase 1 workstreams. The goal is to run all 8 gates against the paper-trade replay tape by week 5. CPCV and DSR/PBO compute against the in-sample + walk-forward + paper-tape combined; gates 6–8 are exercised by the soak itself.

### 2.5 Risks and mitigations

| Risk | Likelihood | Impact | Mitigation |
|------|-----------|--------|------------|
| TWS disconnects mid-soak | Medium | Loses tape continuity | IBKRBroker reconnect-with-backoff already coded; alert on disconnect; if persistent, accelerate Phase 3 IB Gateway move |
| Realized Sharpe materially below backtest | Medium | Phase 1 does not exit | Investigate fill-quality first; second, the cost model; third, the signal — in that order, no shortcuts |
| ThetaData Terminal crashes on Mac | Low | Backtest pipeline blocks; soak unaffected | Watchdog the JVM; fallback to overnight EOD pulls; document recovery in runbook |
| Charles unavailable for daily monitor | Low | Anomalies go unactioned | Slack alerts already wired; for soak phase, weekly review is acceptable |
| Audit Finding #1 (port hardcode) bites in production | Low | Service collision | Fix in Phase 1 cleanup branch — 1-day task, no excuse to defer |

### 2.6 Charles homework checklist for Phase 1

- [ ] Start TWS in paper mode with API on port 7497, "localhost only" checked, Read-Only off — once per trading day during the live-test sub-phase.
- [ ] Confirm the live `pytest -m live_ibkr` round-trip against TWS — one session, ~30 minutes.
- [ ] Confirm the Sleeve A E2E run through the same TWS instance — same session.
- [ ] Sign off on the dated paper E2E log under `optionsr_logs/` before the 30-day soak begins.
- [ ] Daily Cockpit review during the soak (≤ 5 minutes per day; weekly summary review is acceptable if dailies are clean).
- [ ] Decision call at end of Phase 1: if Gate 6 (paper Sharpe > 0.8) clears, Sleeve A is approved for Phase 4 live capital after Phase 3 cutover. If not, freeze Phase 4 and rerun the soak.

---

## 3. Phase 2 — Sleeve Research and Rollout

**Goal.** Take the eleven non-A sleeves through the full validation pipeline and promote survivors to paper. End state: a paper book of 4–6 validated sleeves running concurrently, with a tested cadence for adding the next sleeve.

**Calendar estimate.** 12 weeks of research effort, parallelized into a research factory. Wall-clock is ~14 weeks because some sleeves block on data acquisition (intraday, 0DTE).

### 3.1 Research methodology — the 6-step workflow per sleeve

Every sleeve follows the same six steps. No exceptions, no shortcuts. The workflow is deliberately rigid so that two sleeves researched a month apart are comparable.

**Step 1 — Universe scan.** Enumerate the symbol universe per the Sleeve Plan, pull historical OPRA via the ThetaData adapter, build the multi-lookback ensemble feature stack from the Sleeve Plan's mandated lookback set (e.g. EMA stack for trend sleeves, RSI-2/5/10/20 for MR sleeves). Output: a Parquet feature store under `libs/optionsr_features/<sleeve>/`.

**Step 2 — Label.** Apply triple-barrier labels per Lopez de Prado Ch. 3, with sleeve-specific barriers (TP / SL / time) declared in the sleeve YAML. Output: labeled event tape.

**Step 3 — 8-gate validation.** Run the gates in order:
1. CPCV with N=10 groups → ≥ 80% of 45 paths positive OOS Sharpe.
2. DSR > 0 at 90% confidence after multiple-testing correction.
3. PBO < 0.5 (target < 0.15 for primary sleeves).
4. Walk-forward 4/4 folds positive, no fold OOS Sharpe < −0.2.
5. Multi-lookback ensemble validation — all four sub-criteria from Sleeve Plan §0 (ensemble > best single, every single > 0, range < 50% of mean, no single-lookback removal drops ensemble Sharpe by > 20%).

Gates 6, 7, 8 are confirmed during paper soak (§3.5).

**Step 4 — EV.** Compute the four-input EV vector per the SIG framework: P_win, R_win, R_loss, kelly_fraction. Apply the −5pp P_win haircut stress test. The sleeve must remain EV-positive after the haircut to enter sizing.

**Step 5 — Sizing.** Risk Agent assigns the sleeve to its initial Kelly tier. Default for fresh sleeves: eighth-Kelly. Per-sleeve cap 25% of bankroll, per-name cap 5%, per-day risk cap 2%. The sizing tier is locked in the experiment ledger.

**Step 6 — Paper promotion.** Sleeve is added to the running paper book at eighth-Kelly. Monitor Agent tracks realized vs expected. After 4 calendar weeks of paper with ≥ 25 trade events, the sleeve graduates to "paper-validated" status.

Each sleeve's research effort is estimated in quant-weeks of one quant working full-time. Estimates are best-effort.

### 3.2 Sleeve research order and rationale

The order below maximizes the early decorrelation benefit, protects the directional book by adding a non-directional sleeve early (D), validates Charles's own trade construction (B4) before betting on symmetric extensions (A2), and defers data-hungry sleeves (intraday, 0DTE) until the research factory has rhythm.

| # | Sleeve | Effort estimate | Why this position |
|---|--------|-----------------|-------------------|
| 1 | **B1 — Dip-buy uptrend** | 1.5 quant-weeks | Decorrelated from Sleeve A on the day-by-day P&L axis (A enters on stack alignment, B1 enters on counter-trend dips inside an uptrend); module is partially researched; closes the gap fastest. |
| 2 | **D — Premium collection** | 2 quant-weeks | The first non-directional sleeve. Credit spread income is uncorrelated with the directional long book. Module already real (630 lines). Adds a P&L floor under the long book's drawdown periods. |
| 3 | **B3 — Capitulation long** | 2 quant-weeks | Completes the long book. B3-Ensemble indicator exists. Reformulated in Sleeve Plan §1.3 — the reformulation work is partially in. |
| 4 | **B4 — Charles's existing trade** | 1.5 quant-weeks | Validates the system against Charles's own historical track record. If it cannot reproduce Charles's results, that is the most informative possible failure — it tells us about the validation pipeline, not the sleeve. |
| 5 | **A2 — Bearish trend** | 1.5 quant-weeks | Symmetric to A. Completes directional coverage so the book has a positive-EV long and short side. Cheap to research because it inherits A's signal scaffolding. |
| 6 | **MR — Pure mean reversion** | 2 quant-weeks | First short-horizon sleeve; adds short-term decorrelation versus the swing-horizon trend book. |
| 7 | **QB — Quick bearish MR** | 1 quant-week | Symmetric to MR; cheap because most of the work is shared. |
| 8 | **I39 — 39-min intraday** | 3 quant-weeks | First intraday sleeve. Requires Massive intraday or ThetaData minute bars. Cost: Massive bundle decision needed before kickoff. |
| 9 | **I78 — 78-min intraday** | 1.5 quant-weeks | Inherits I39's data + scaffolding; mostly horizon and barrier re-tuning. |
| 10 | **0DTE — SPX same-day** | 3 quant-weeks | Requires SPX 0DTE data acquisition (chain quotes, gamma, OI) — confirm ThetaData INDEX coverage is sufficient before kickoff. |
| 11 | **M — Macro overlay** | 2 quant-weeks (research-only) | Phase 4+ candidate per Sleeve Plan §3. We do the research now so it is ready when capital reaches the qualifying tier; we do not paper-trade it in this 6-month plan. |

**Total quant-effort estimate.** 21 quant-weeks. With two quants in parallel + 1 auditor + 1 tester per sleeve (the same Opus pattern that produced the original build), the research finishes in ~10–12 calendar weeks.

### 3.3 Sleeve rollout cadence

The paper book grows under a strict cadence rule. We add at most one new sleeve per week to the paper run, regardless of how many are queued. This keeps the daily reconciliation interpretable — when the realized vs expected drifts, we know which sleeve is the suspect.

- **Concurrency cap on paper:** 6 sleeves running simultaneously through end of Phase 2. The cap is operational, not statistical — Monitor Agent's daily report stays under one human-readable page at this count.
- **Promotion gate:** a sleeve enters paper only after all five backtest gates clear (Gates 1–5) plus the EV haircut.
- **Demotion:** a paper sleeve that drifts > 2 SD from expected for 5 consecutive trading days is paused, root-caused, then either re-enters at 0.5x sizing or is cemeteried for 90 days.

### 3.4 Cumulative sleeve count by week

| Calendar week (post-Phase 1 exit) | Sleeves on paper | Sleeves passing 5 backtest gates |
|----|----|----|
| Week 4 | 3 (A + B1 + D) | 4 (above + B3 in progress) |
| Week 8 | 5 (A, B1, D, B3, B4) | 6 (above + A2) |
| Week 12 | 6 (above + A2; MR/QB queued) | 8–9 |
| Week 24 (end of plan window) | 6 paper concurrent + queue | 10–11 (M held as research-only) |

The week-24 column is the realistic ceiling. We will not have all 12 sleeves on paper in 6 months. The plan deliberately treats M as research-only and treats 0DTE as a stretch goal contingent on SPX data and on the directional book showing healthy paper realized Sharpe.

### 3.5 Phase 2 exit criteria

- At least 4 sleeves graduated to paper-validated status (4 weeks paper with realized Sharpe > 0.8 post-cost).
- At least 2 of those are non-directionally-correlated with Sleeve A (D required, plus one of MR / B3 / B1).
- All cemeteried sleeves have a written 90-day moratorium with their failure mode logged.
- No paper sleeve has triggered a demotion in the prior 14 days.

---

## 3.6 Phase 2 Compute Strategy — Modal for Research, AWS Batch for Production Schedules

**Recommendation: hybrid Modal + AWS, with Modal as the research bench and AWS Batch reserved for production-scheduled jobs.** This supersedes the Master Plan v2 implicit assumption that all compute lives on AWS.

### 3.6.1 Why hybrid — workload mismatch

Three distinct compute workloads, three correct answers.

| Workload | Profile | Right home |
|----------|---------|------------|
| Live trading agents | Persistent state, VPC-native, IAM-controlled, latency-sensitive on the hot path | **ECS / Fargate** — already planned in §4.3, no change |
| Production scheduled batch (e.g. Hypothesis Agent nightly at 23:00 ET) | Predictable schedule, near data, single-job-per-night, integrates with CloudWatch alarms | **AWS Batch + Step Functions** — stays inside the existing IAM blast radius |
| Ad-hoc research sweeps (Phase 2 sleeve research, ~11,000 backtests per parameter sweep) | Bursty parallel, sub-second cold start, fan-out across folds × sleeves × parameter combos | **Modal** — decorator-driven, native `.map()`, no Dockerfile per change |

Forcing all three onto AWS Batch would push the research workload through cold-start tax that dwarfs the actual compute. Forcing all three onto Modal would put live trading on a vendor without VPC-native networking. The split is real.

### 3.6.2 Modal value proposition for OptionsR Phase 2

- Sub-second cold starts vs 30–90 s on Fargate. With 11,000 jobs in a sweep, this is the difference between minutes and hours.
- Decorator-driven (`@app.function`) — no Dockerfile, no ECR push, no Step Functions JSON for each iteration. Code edits in `libs/optionsr_bt/` redeploy in seconds.
- Native `.map()` for parameter sweeps. The natural shape of Phase 2 research is folds × sleeves × parameter combos; `.map()` matches that shape directly.
- GPU access on demand for regime classifier ML training and any future Hypothesis Agent ML components, without standing up an EKS GPU node group.
- Cost: $30/mo flat plan + usage; first $30/mo of compute is included; pricing is dominated by actual compute, not orchestration overhead.

### 3.6.3 AWS Batch for production

- Nightly Hypothesis Agent runs (predictable, scheduled, in-VPC, near Postgres) belong on Batch with Fargate Spot. The job runs in the same VPC as RDS and reads the experiment ledger over private networking.
- Step Functions orchestration for the multi-stage research → live workflow: universe scan → label → 8-gate → EV → sizing. Each stage is a Batch job; Step Functions handles retries and conditional branching.
- CloudWatch alarms wire directly into the Monitor Agent's existing alert path. No new alerting surface.
- All of the above stays inside the existing IAM blast radius. One AWS account, one billing surface, one audit trail.

### 3.6.4 Single point of failure analysis

- **Modal outage** = research delay, not capital risk. Phase 2 sweeps are async; a 24h Modal outage shifts a sleeve's research kickoff by a day. No live trade depends on Modal at any phase of this plan.
- **AWS outage** = live trading at risk, but this is the same risk the plan already accepts in §9.3. Adding Modal does not change the AWS exposure profile.
- The exposure is asymmetric in our favor: the new vendor only touches the path where downtime is cheap.

### 3.6.5 Cost comparison

Numbers are estimates; the conclusion is robust to ±50% on any single line.

| Workload | AWS Batch (Fargate Spot) | Modal |
|----------|--------------------------|-------|
| Compute unit | ~$0.012 / vCPU-hr | ~$0.40 / CPU-hr |
| Per-job orchestration overhead | ~$0.05–$0.15 (cold start) | ~$0.00 |
| **Phase 2 sweep:** 11,000 backtests × 30s = ~92 CPU-hours | ~$1.10 compute + ~$1,100 cold-start tax = **~$1,100** | ~$37 compute + ~$0 overhead = **~$37** |
| **Phase 6 nightly Hypothesis run:** one job, 4 hrs | **~$0.05** | ~$1.60 |

Modal wins bursty parallel by two orders of magnitude. AWS wins steady-state scheduled by a factor of ~30. Both conclusions hold.

### 3.6.6 Setup cost (Phase 2 prerequisite, ~1 afternoon)

One afternoon of engineering before Phase 2 sleeve research begins.

- Modal account created; team plan vs hobbyist deferred (see §3.6.7).
- Modal API token added to AWS Secrets Manager under `optionsr/modal/token`.
- `libs/optionsr_compute/modal_runner.py` — wraps the Lumibot backtest engine + ThetaData adapter as a Modal Function with a `.map()` entry point. Single source of truth for any Phase 2 / Phase 6 sweep.
- Shared S3 bucket `optionsr-research-artifacts` (us-east-1), writable by both Modal (via OIDC federation) and AWS Batch (via task role). Single artifact store, two compute backends.
- Modal volume mount for the hot research data — the 5-year ThetaData parquet cache. Avoids re-downloading on every sweep.
- Skill addition: a separate `modal-api` user-scoped skill is filed as a Phase 2 prerequisite. Not part of this roadmap; tracked as its own deliverable.

### 3.6.7 Open decisions

- **Modal team plan vs hobbyist plan.** Defer to Phase 2 kickoff; depends on observed monthly Phase 2 spend. Default: start hobbyist, upgrade if monthly compute crosses $100.
- **Hot ThetaData cache placement.** Modal Volumes (simpler, vendor-locked) vs S3 Express One Zone (portable, marginally slower for fan-out reads). Default: Modal Volumes for Phase 2; revisit if we ever need the same cache from AWS Batch.
- **Cockpit-driven "what-if" sweeps.** Probably yes — Modal's sub-second cold start is the right fit for ad-hoc research from the cockpit. Defer the wiring to Phase 5.

### 3.6.8 Phase 2 compute strategy exit criteria

- Modal account live, token in Secrets Manager.
- `libs/optionsr_compute/modal_runner.py` shipped, exercised by at least one full Sleeve A backtest sweep producing identical results to the local run.
- AWS Batch + Step Functions skeleton for the nightly Hypothesis Agent job is committed (not yet scheduled — that's Phase 6).
- Shared S3 artifact bucket created and IAM-wired for both compute backends.

---

## 4. Phase 3 — AWS Production Cutover

**Goal.** Move the entire stack from the Mac → AWS, prove the production network path matches the local path, and cut traffic over with a 1-week paper canary before any live capital deploys.

**Calendar estimate.** 3 weeks of engineering + 1 week canary. Runs partially overlapped with the late stages of Phase 2 — the AWS infra is stood up while Phase 2 sleeves are still completing.

### 4.1 Pre-cutover checklist

Hard gates before we even start `terraform apply`:

- [ ] At least Sleeve A and one second sleeve (likely D or B1) are paper-validated.
- [ ] Monitor Agent's reconciliation report has been clean for 14 consecutive trading days.
- [ ] Risk Agent kill switch has been exercised in a controlled drill (manual flatten-all + automatic 2.5% intraday DD trip).
- [ ] CloudWatch ↔ Slack alerting wiring tested in a staging call.
- [ ] Backup IB Gateway plan documented (§4.2.3).
- [ ] Audit Finding #1 (port hardcode) closed and merged.

### 4.2 IB Gateway on EC2 — detailed spec

**Primary instance.**
- **Type:** `t3.small` (2 vCPU, 2 GB) — IB Gateway's footprint is < 1 GB resident; t3.small leaves headroom and is ~$15/mo on-demand.
- **AMI:** Ubuntu 22.04 LTS, hardened bootstrap from `infra/ec2_bootstrap.sh`.
- **Storage:** 20 GB gp3 root.
- **VPC placement:** private subnet of vpc-07fc6663b3154974a, no public IP. Egress via NAT for IBKR API endpoint allowlist.
- **Auth:** IBC (IBKR Controller) for headless auto-login; paper credentials in AWS Secrets Manager (key `optionsr/ibkr/paper`); production credentials added at Phase 4 launch in a separate Secrets Manager entry (`optionsr/ibkr/live`).
- **Watchdog:** systemd service that monitors the IB Gateway PID + the IBC log; restarts on crash with exponential backoff.
- **Daily restart cron:** 23:50 ET — the well-known IBKR forced-logoff window. Cron triggers IBC stop, sleep 60s, IBC start. Health probe at 23:55 ET.
- **Security group:** ingress only from the ECS task SG CIDR on port 4001 (paper) / 4002 (live). Egress to IBKR API endpoints (allowlist by CNAME).
- **Logging:** stdout to CloudWatch Log Group `/optionsr/ib-gateway/primary`.

**Backup gateway (HA).**
- Identical configuration in a second AZ, same VPC. Cold by default — running but Execution Agent connects only to primary.
- Failover trigger: Monitor Agent observes ≥ 3 consecutive `disconnect` events from primary within 60s OR primary host fails ELB health check 3× in a row.
- Failover mechanism: Execution Agent reads the active gateway address from a Redis key `ibkr:gateway:active`; the Orchestrator flips this key on failover and the next reconnect picks up the backup.
- Recovery: when primary is healthy for 10 minutes, Orchestrator flips back during the next 23:50 ET window — never mid-session.

### 4.3 ECS / Fargate cluster — task definitions

One Fargate task per agent. Tasks share a private VPC and a service-discovery namespace; intra-cluster traffic is by service name, never IP.

| Service | CPU | Memory | Replicas | Notes |
|---------|-----|--------|----------|-------|
| Orchestrator | 0.25 vCPU | 512 MB | 1 | Singleton; liveness probe; PagerDuty wired |
| Monitor | 0.25 vCPU | 512 MB | 1 | Reconciliation + alerts |
| Risk | 0.5 vCPU | 1 GB | 1 | Hot path; latency-sensitive |
| Execution | 0.5 vCPU | 1 GB | 1 | Connects to IB Gateway; singleton |
| Signal Research | 0.5 vCPU | 1 GB | 1 | Daily + intraday cadence |
| Regime | 0.25 vCPU | 1 GB | 1 | Daily HMM refit + intraday context |
| Hypothesis | 0.5 vCPU | 1 GB | 1 | Nightly cycle; bursty CPU |
| Sleeve Scanners | 0.25 vCPU | 512 MB | (in Hypothesis task) | Run as a goroutine-equivalent inside Hypothesis container until Lock 19 lands |

**Important.** Per audit Finding #3, sleeve scanners currently live in the Hypothesis Agent. We do not move them to Signal Research as a precondition for the cutover — that would couple a doc fix to a live deploy. We document the deviation as **Lock 19** during Phase 3 and revisit in Phase 6.

### 4.4 Postgres RDS, Redis ElastiCache, S3 — already terraformed

- **RDS Postgres:** db.t3.micro, single-AZ for dev, multi-AZ flag toggleable for production. Point-in-time recovery 7 days. Migration chain 0001–0010 applied at first boot.
- **ElastiCache Redis:** cache.t3.micro, single-node for dev, replication group for production. Eviction policy `noeviction` so the outbox cannot drop messages.
- **S3 buckets:** `optionsr-backtest-dev` (existing), `optionsr-replays-dev` (existing), `optionsr-artifacts-dev` (existing). Lifecycle: replays 90-day Glacier transition.

All of the above is in `infra/environments/dev/` and validates clean.

### 4.5 CloudWatch dashboards + Slack alerting

One dashboard per agent + one book-level dashboard. Each dashboard surfaces:
- agent heartbeat age
- last message processed
- queue depth on Redis lists
- error count (last 1h)
- p50/p95/p99 latency on its critical path

Slack alerts route to `#optionsr-ops` for INFO/WARN and `#optionsr-pager` for ERROR/CRITICAL. PagerDuty escalates CRITICAL after 5 minutes unacked.

### 4.6 DNS / TLS for cockpit

The Cockpit (Phase 5 deliverable) is the only externally facing component. Default position: cockpit hosts on AWS ECS behind ALB with ACM TLS, Cognito for Charles-only auth, custom domain `cockpit.optionsr.<domain>`. Open decision in §11 covers Vercel vs S3+CloudFront alternatives.

### 4.7 1-week canary

Once all services are healthy in AWS:
1. Run the full Phase 1 paper soak playbook against the AWS stack — IBKR paper credentials, Sleeve A only, eighth-Kelly.
2. Compare the 7-day AWS paper tape against the prior local Mac paper tape on the same calendar week. Tolerance: realized fill price within 5 bps, latency p95 within 50 ms.
3. Exercise the kill switch live in AWS.
4. Exercise the IB Gateway failover live in AWS.
5. If any drift exceeds tolerance, freeze cutover and root-cause before retrying.

### 4.8 Rollback plan

The AWS deploy does not delete the Mac stack. The Mac TWS + IBKRBroker remains a tested fallback for at least 30 days post-cutover. If AWS misbehaves in the first 30 days of live capital, Charles can bring the Mac stack up within a market session and resume from the most recent Postgres backup.

### 4.9 Cutover playbook

A step-by-step runbook lives at `optionsr_logs/runbooks/aws_cutover.md`. Highlights:

1. Tag the current live commit `cutover-baseline-YYYY-MM-DD`.
2. `terraform apply` the dev stack. Capture all outputs.
3. Bootstrap RDS schema; load latest production-equivalent dataset.
4. Stand up IB Gateway primary; verify IBC auto-login against paper credentials.
5. Stand up backup IB Gateway in second AZ; verify failover.
6. Push container images for all 7 agents.
7. Bring up agents in topological order: Orchestrator → Monitor → Regime → Risk → Hypothesis → Signal Research → Execution.
8. Verify all heartbeats green for 30 minutes.
9. Run canary playbook (§4.7).
10. **IBKR client ID swap.** Paper canary uses `client_id=7` per current dev config. Production allocation: client IDs 100–110 reserved for live (Risk, Execution, Monitor each get a distinct ID; remainder reserved). Update Secrets Manager entries; restart Execution.
11. Sign off. Live capital deploy is gated on §5 ramp.

### 4.10 Phase 3 exit criteria

- 7-day AWS paper canary completed with no drift > tolerance.
- Both IB Gateway failover modes exercised live.
- Kill switch exercised live in AWS.
- Mac stack confirmed as a 30-day rollback option.
- Charles signs the cutover log.

---

## 5. Phase 4 — Live Capital Ramp

**Goal.** Deploy the first $6,000 to live IBKR, then ramp capital and sleeve count under explicit hurdle and kill rules. This is where the fund crosses from research to operations.

**Calendar estimate.** Weeks 1–16 of Phase 4 are the ramp. Beyond that, the regime is steady-state under the same triggers.

### 5.1 Capital schedule

| Phase 4 week | Capital | Sleeves live | Sizing |
|---|---|---|---|
| Week 0 (cutover day) | $6,000 | A only | eighth-Kelly, max 1 contract per trade, max 1 concurrent position |
| Week 4 (clean) | $6,000 (no add) | A + 1 (most paper-validated; default D) | eighth-Kelly each, 1 contract each |
| Week 8 (clean) | $6,000 (no add) | A + 2–3 sleeves at Quarter-Kelly | per sleeve risk caps as Master Plan §11 |
| Week 12 (clean, hurdle met) | Decision: scale capital or hold | up to 4 sleeves | Quarter-Kelly default |
| Week 16+ (Phase 4 month 4) | Based on hurdle vs cap | up to 6 sleeves | Sizing tier per Risk Agent ratchet |
| Month 6 of Phase 4 | If hurdle beaten, scale capital; if not, hold and audit | steady | as approved by Orchestrator |

"**Clean**" means: no kill trigger fired in the prior 14 days, no risk-envelope breach, fill-quality drift within ±20%, realized Sharpe within 1 SD of expected.

### 5.2 Hurdle rate definition

**Hurdle.** Realized post-cost annualized return ≥ 30% **and** max drawdown over the trailing 90 days < 15%. Both conditions must hold for the capital to scale or for new sleeves to enter beyond the cadence in §5.1.

**Floor.** Realized post-cost annualized return ≥ 0% AND max DD < 20% — below this floor, sizing is cut 50% and Charles reviews the sleeve. Two consecutive months below floor → sleeve paused.

**Stretch.** Realized > 60% annualized at < 15% max DD opens the door to a Half-Kelly upgrade per Master Plan §11.2 (250 trades + Sharpe > 1.5 still required).

### 5.3 Kill triggers

**Sleeve-level kills** (Risk Agent automatic):
- Drawdown > 20% from sleeve high-water mark → sleeve auto-paused. Charles notified within 5 min via Slack + iMessage.
- 5 consecutive losing trades on a sleeve with backtest win rate > 50% → sizing cut 50%, root-cause review.
- Fill-quality drift > 50% from modeled slippage for 30 days → sizing freeze until cost model refit.
- Regime mismatch — sleeve fires while its enabling regime predicate is `False` more than 2× in a week → sleeve paused.

**Book-level kills** (Risk Agent automatic):
- Intraday DD > 2.5% → flatten all working orders, cancel all candidates for the trading day. (Existing Lock 7.)
- Daily P&L > 2% red → no new entries for the rest of the day.
- 3 consecutive red days → all sleeves to eighth-Kelly until 1 green week recovers.

**Hard kill** (Charles only, manual):
- Anything that smells wrong. Charles has unilateral authority to flatten all and pause everything. The system is built to be paused — every agent honors the kill switch and resumes cleanly.

### 5.4 Charles's review cadence

- **First month live:** daily Cockpit review at market open and close. Daily reconciliation report read end-to-end. Any anomaly investigated same-day.
- **Months 2–6 live:** weekly review, deep-dive on Sundays. Daily Slack/iMessage alerts only require ack on WARN or above.
- **Month 7+ live:** monthly review, with the Hypothesis Agent's nightly cycle handling the routine work. Charles weighs in on capital scaling and sleeve admission.

---

## 6. Phase 5 — Cockpit and Ops Infrastructure

**Goal.** Give Charles the read-only cockpit, the auto-journal, and the disaster-recovery story. This phase is operational rather than alpha-generating.

**Calendar estimate.** 4 weeks. Runs largely parallel with the late stages of Phase 2 and the cutover; not on the live-capital critical path.

### 6.1 Cockpit web UI

Branch is already started: `feat/cockpit-phase-1-ui`.

**Phase 5.1 deliverables (read-only first):**
- Live blotter (open / working / filled / canceled, last 24h)
- Fill detail drilldown with cost/slippage attribution
- P&L: intraday, daily, weekly, monthly per sleeve and book-level
- Hypothesis backlog and gate status
- Regime tile (current state, posterior probability, last transition)
- Kill switch status (read + alert; no controls in Phase 5.1)

**Phase 5.2 deliverables (write controls, deferred to Phase 6):**
- Manual kill-switch button (adds nothing the Risk Agent can't already do; convenience only)
- Sleeve enable/disable toggles (audit-logged)

**Hosting default.** AWS ECS behind ALB + ACM + Cognito for Charles-only auth. See §11 for the alternatives.

### 6.2 Mobile alerts

- **Slack** for everything WARN and above to `#optionsr-ops`, ERROR and above to `#optionsr-pager`.
- **iMessage** via the existing Monitor agent path for CRITICAL only — the path Charles already has working.
- **PagerDuty** escalation on unacked CRITICAL after 5 minutes.

### 6.3 Daily auto-journal

Per-trade and per-sleeve attribution written to a private GitHub repo `optionsr-journal` (or Notion mirror, see §11). Each trade gets a structured entry: signal context, regime at entry, gates passed, fill quality, realized P&L, attribution to indicators, exit reason. Each daily summary aggregates these into a sleeve-level note. Default output is markdown; HTML render for the cockpit.

### 6.4 Disaster recovery

- **Backup IB Gateway** — covered in Phase 3 §4.2.
- **Postgres replica** — RDS multi-AZ on flip when production capital deploys. Read replica in second AZ.
- **Trader-down runbook** — `optionsr_logs/runbooks/trader_down.md`. Documents what happens if Charles is unreachable for 24h, 72h, 1 week. Default: book is auto-paused after 24h of no daily ack; Risk Agent flattens after 72h.
- **Region-down runbook** — us-east-1 outage. Default: book pauses; we wait. Multi-region is an open Phase 3+ decision in §11.

### 6.5 On-call rotation

Today the rotation is Charles, alone, 24/7. The structure is documented now so a second principal slots in cleanly later:
- Primary: Charles, mobile + Slack acks.
- Secondary: empty (slot reserved).
- Escalation policy: PagerDuty -> primary -> 5 min unacked -> secondary -> 5 min unacked -> Risk Agent enters defensive mode (cancel-only, no new entries).

---

## 7. Phase 6 — Continuous Research Loop (Unsupervised)

**Goal.** Turn the Hypothesis Agent loose so research compounds independently of Charles's weekly attention. This is the long-run autonomy story; Phase 6 begins overlapping Phase 4 once 2+ sleeves are live and stable.

**Calendar estimate.** Phase 6 has no end date; the milestones below are quarterly.

### 7.1 Hypothesis Agent nightly cycle

Each night the Hypothesis Agent:
1. Reads the day's Regime Agent state and the experiment ledger.
2. Generates 5–10 candidate ideas — initially from sleeve-extension templates (e.g. "what if sleeve X used a different lookback set?"), later from the LLM producer wired against `hypothesis_proposal.v1` (audit Finding #4).
3. Backtests each candidate against the relevant feature store partition.
4. Writes pass/fail per gate to the experiment ledger.
5. Files survivors as `hypothesis_proposal.v1` messages for Signal Research review.

### 7.2 Signal Research → paper promotion

Any hypothesis that clears all 5 backtest gates (and the EV haircut) auto-promotes to paper at eighth-Kelly. Charles is notified, but no manual approval is required to enter paper. Live promotion remains gated by Phase 4 hurdle and human approval.

### 7.3 Auto-retirement

A live sleeve that underperforms the hurdle rate (§5.2) for 60 trading days is auto-paused. Charles is notified with a 1-page memo from the Monitor Agent: realized vs expected, kill triggers near-fired, regime context, recommended action. The Risk Agent reallocates the sleeve's capital quota to the highest-Sharpe live sleeve.

### 7.4 Quarterly portfolio rebalance

Each quarter:
- Re-estimate sleeve correlation matrix on rolling 252 trading days.
- Re-run Quarter-Kelly tier eligibility per Master Plan §11.2.
- Re-allocate capital quota across live sleeves under per-sleeve and per-day caps.
- Audit the cemetery: any cemetery sleeve past its 90-day moratorium with a fresh hypothesis can re-enter research.

### 7.5 Annual model refresh

Once a year (Q1 by default):
- HMM regime model refit on rolling 5-year window. Gate 4b deterministic baseline retained as fallback.
- Meta-labeler (when Phase 7 / §11 capital tier permits) refit per sleeve.
- Cost model `costs.yaml` recomputed against the prior year's realized fills.

---

## 8. Calendar Timeline

The table below covers the planning horizon of 6 months in week-level detail and summarizes months 7–12. All dates are calendar weeks counted from the day TWS first sees a real Sleeve A live paper trade (the Phase 1 sub-phase 1.2 milestone).

| Week | Phase | Sub-phase | Gating event | Exit criterion |
|------|-------|-----------|--------------|----------------|
| 0 | Phase 1 | 1.1 → 1.2 | Live `pytest -m live_ibkr` round-trip green | One good trade + cancel + reject observed |
| 1–4 | Phase 1 | 1.3 + 1.4 (concurrent) | 30-day Sleeve A soak begins; validation engines under build | Soak day count ≥ 20 trading days, validation engines pass golden tests |
| 4 | Phase 1 → Phase 2 | 1.4 → 2 | Sleeve A clears 8 gates against paper tape | Phase 1 exits |
| 4 (1 afternoon) | Phase 2 prereq | Modal setup (§3.6.6) | Modal account live, `modal_runner.py` shipped | Sleeve A backtest sweep on Modal matches local result |
| 4–6 | Phase 2 | B1 + D research | First non-A sleeve enters paper | 3 sleeves on paper |
| 6–10 | Phase 2 | B3 + B4 + A2 research | Backtest gate sweep on three sleeves; Phase 3 infra build begins (parallel) | 5 sleeves on paper; Terraform applied to dev |
| 10–12 | Phase 2 → Phase 3 | MR + QB research; AWS canary | 1-week paper canary on AWS | Cutover signed off; live capital next |
| 12 | Phase 3 → Phase 4 | Live cutover | $6K live, Sleeve A only, eighth-Kelly | Day 1 trade lifecycle clean |
| 13–16 | Phase 4 + 5 | Live ramp; cockpit ships read-only | Second sleeve added to live (D or B1) | Hurdle conditions tracked |
| 16–24 | Phase 4 + 5 + 6 | Multi-sleeve live; Hypothesis Agent nightly turned on | I39 paper kickoff (data permitting); first auto-retirement trigger checked | 3+ sleeves live at Quarter-Kelly |
| 25–36 (months 7–9) | Phase 4 / 6 | Live capital scales if hurdle met; I78 paper; 0DTE research | First quarterly rebalance | 4–5 live sleeves; hurdle re-evaluated |
| 37–52 (months 10–12) | Phase 4 / 6 | Steady state | Annual model refresh planning | 6 live sleeves cap; first year P&L reviewed |

Months 7–12 are deliberately summarized — execution beyond month 6 depends on hurdle outcomes. The plan revisits this calendar at the end of Phase 4 month 4 (week 16).

---

## 9. Critical Path and Risk

### 9.1 Critical path

```
Live IBKR paper round-trip (week 0)
  → Sleeve A E2E proven (week 1)
    → 30-day Sleeve A soak (weeks 1–5)
      → 8-gate validation engines green (week 5)
        → Phase 1 exit (week 5)
          → AWS infra apply (week 8, parallel build)
            → 1-week AWS canary in paper (week 11)
              → Live capital cutover (week 12)
                → 90-day Phase 4 ramp gating
```

The critical path runs through one human (Charles, for TWS supervision and sign-off), one network endpoint (TWS / IB Gateway), and one data vendor (ThetaData). Everything else is parallelizable around this spine.

### 9.2 Top 5 project risks

| # | Risk | Severity | Likelihood | Mitigation |
|---|------|----------|------------|------------|
| 1 | Sleeve A's paper-realized Sharpe falls materially below backtest | High | Medium | Phase 1 soak is the explicit detector. Floor: Phase 4 does not start until Gate 6 clears. Cost model refit before any signal-logic touch. |
| 2 | All non-A sleeves fail 8-gate validation | Catastrophic | Low–Medium | Diversification by ordering — D is non-directional, MR is short-horizon, A2 is symmetric. If 0/11 pass, fund runs Sleeve A only at Quarter-Kelly per Master Plan §11. The plan does not require all sleeves to work. |
| 3 | IB Gateway instability on EC2 | High | Medium | HA backup gateway in second AZ. 30-day Mac rollback. IBC + watchdog + daily 23:50 ET restart cron. Failover tested live in canary. |
| 4 | Charles unavailable for daily review during Phase 4 month 1 | Medium | Medium | Slack + iMessage + PagerDuty. Risk Agent has automatic flatten-all on 2.5% intraday DD. 24h-no-ack auto-pause after Phase 4 week 4. |
| 5 | ThetaData subscription downtime / data quality regression | Medium | Low | Bundle is OPTION.PRO + STOCK.FREE + INDEX.FREE; concurrency 8. Fallback: cached Parquet in feature store covers last 8 years; live trading uses IBKR market data, not ThetaData. ThetaData failure delays research, not live trading. |

### 9.3 Single points of failure

- **TWS / IB Gateway.** Phase 1 has one TWS on Mac. Phase 3 introduces HA with backup gateway. Until Phase 3, an IBKR API outage halts the paper soak; we accept that.
- **ThetaData.** Used for backtest, not live. Down-time delays research; does not halt live trading.
- **AWS region us-east-1.** Single region by default. Multi-region is open in §11 — current default is "we wait" in a regional outage, accept the rare downtime.
- **Charles.** Single principal. Documented in §6.5. Risk Agent's automatic kills exist precisely for the case where Charles is unreachable.

---

## 10. Charles Homework — Full List

Every action item Charles owns through Phase 4. Deadlines are tied to phase milestones, not calendar dates, because the phase-1 schedule is dependent on the live TWS round-trip date.

### Phase 1
- [ ] Start TWS in paper mode at port 7497, "localhost only" checked, Read-Only off — first trading day.
- [ ] Run the gated live test against TWS — first session.
- [ ] Run the Sleeve A E2E test — same first session.
- [ ] Sign off on the dated paper E2E log under `optionsr_logs/`.
- [ ] Daily Cockpit / Slack ack during 30-day soak.
- [ ] Sign off on the Phase 1 exit report (Gate 6 clearance for Sleeve A).

### Phase 2
- [ ] **Create Modal account and grant team access** before Phase 2 sleeve research begins. ~15 minutes. Token added to AWS Secrets Manager by engineering. Phase 2 prerequisite per §3.6.
- [ ] Decide whether to upgrade Massive bundle before intraday sleeve research begins (default: hold until I39 kickoff).
- [ ] Confirm ThetaData INDEX coverage is sufficient for SPX 0DTE before that sleeve's research kicks off; upgrade subscription if not.
- [ ] Approve sleeve admissions to paper — review the Phase 2 Promotion memo per sleeve (15 minutes per sleeve).

### Phase 3
- [ ] Review and sign the AWS cutover playbook before Terraform apply.
- [ ] Provide IBKR live API credentials to Secrets Manager (paper credentials separately) — coordinate with Phase 4 launch date.
- [ ] Sign the cutover log post-canary.
- [ ] Confirm Mac rollback path documented and tested.

### Phase 4
- [ ] Sign the live capital deployment authorization at week 12.
- [ ] Daily Cockpit review for the first 30 days of live capital.
- [ ] Approve each sleeve admission to live (review the per-sleeve admission memo).
- [ ] Approve any sizing-tier upgrade per Master Plan §11.2.
- [ ] Decide on month-4 capital scaling per §11.

---

## 11. Open Decisions

These are flagged now precisely so they cannot be rationalized away in the moment. Each has a default, and each default is reversible.

### Phase 1 decisions

**(a) Which sleeve goes second?**
- **Default:** D (premium collection). Rationale: maximally decorrelated from Sleeve A's directional book; module is the most code-complete after A; adds a P&L floor under directional drawdown. B1 is a reasonable alternative if its research finishes first by ≥ 1 week.
- **Reversible:** yes — the order in §3.2 is the research order, not the paper-promotion order; whichever clears the 8 gates first goes.

**(b) Upgrade Massive bundle pre-Phase 2?**
- **Default:** no, hold the current bundle. Phase 2 sleeves through MR / QB do not require real-time L1/L2; the bundle only matters when intraday sleeves I39 / I78 enter research.
- **Reversible:** the upgrade is a one-click subscription change.

### Phase 2 decisions

**(c) Compute strategy for Phase 2 sleeve research.**
- **Default:** hybrid Modal + AWS. Modal hosts the bursty parallel research sweeps (Phase 2 sleeve sweeps, Phase 6 ad-hoc). AWS Batch + Step Functions hosts the nightly production-scheduled Hypothesis Agent run. ECS/Fargate continues to host the live agents. Full rationale in §3.6.
- **Reversible:** yes. The Modal layer is a research convenience, not a hard dependency. Migrating Modal workloads to AWS Batch is mechanical (~1 week) if we ever decide to consolidate. The hybrid is the recommended steady state, not a temporary measure.
- **Sub-decisions:** Modal team plan vs hobbyist (defer to Phase 2 kickoff), Modal Volumes vs S3 Express One Zone for hot ThetaData cache (default Modal Volumes), Modal for Cockpit what-ifs (default yes, wired in Phase 5).

**(d) Live capital amount at cutover.**
- **Default:** $6,000 (the full IBKR-funded amount). Rationale: any smaller amount makes per-contract sizing infeasible; any larger amount is not on the table this phase.
- **Reversible:** yes, scale at month 4 per §5.

**(e) Cockpit hosting.**
- **Default:** AWS ECS behind ALB + ACM TLS + Cognito. Rationale: keeps the auth surface inside the existing AWS account; cockpit needs read access to the same Postgres / Redis as the agents and ECS makes that VPC-private.
- **Alternatives:** Vercel (faster iteration on the React layer; needs a public read API endpoint and a separate auth story), or static S3 + CloudFront with a lambda backend (cheap but adds an API surface).
- **Reversible:** yes. The cockpit is a read-only client; swapping host is cosmetic.

### Phase 3 decisions

**(e) HA strategy for IB Gateway.**
- **Default:** active-passive backup in second AZ, manual failover triggered by Monitor Agent threshold (§4.2.3). Rationale: IBKR API does not allow simultaneous logins of the same client_id; active-active is impossible without a second IBKR account.
- **Reversible:** yes; if outages prove costly, opening a second IBKR sub-account for true active-active is a Phase 4+ option.

**(f) Multi-region.**
- **Default:** single-region us-east-1; in a region-down event, the book auto-pauses and we wait. Rationale: cost discipline (Master Plan §3 keeps AWS spend under cap), and the IBKR endpoint itself is regionalized — multi-region OptionsR with single-region IBKR is asymmetric.
- **Reversible:** yes; multi-region is a Phase 6+ project once AUM justifies the spend.

### Phase 4 decisions

**(g) Capital ramp speed if early performance is exceptional.**
- **Default:** stick to §5.1's schedule even if month-1 realized Sharpe > 2. Rationale: small samples lie. The schedule exists to avoid scaling on noise.
- **Reversible:** yes; if month 3 + month 4 both clear stretch-hurdle (60% annualized at < 15% DD), Charles may approve an out-of-band capital add at week 16.

**(h) Capital ramp speed if early performance is poor.**
- **Default:** if month 1 hits floor (any of: realized < 0% annualized, max DD > 20%, kill trigger fired twice), pause capital adds, re-soak Sleeve A in paper for 30 days. Do not chase.
- **Reversible:** the pause is the safe action; resuming is a deliberate act, not a rebound.

---

## 12. References

- [OptionsR Rebuild Master Plan v2](file:///home/user/workspace/OptionsR_Rebuild_Master_Plan_v2.md) — architectural plan, 1,576 lines.
- [OptionsR Sleeve Research Plan v1](file:///home/user/workspace/OptionsR_Sleeve_Research_Plan_v1.md) — sleeve taxonomy and 8-gate validation framework, 1,969 lines.
- [OptionsR Path-to-Live Plan v1](file:///home/user/workspace/OptionsR_Path_To_Live_Plan.md) — superseded by this document.
- [Master Log](file:///home/user/workspace/optionsr_logs/MASTER_LOG.md) — full project history.
- [Final Auditor memo (2026-05-01)](file:///home/user/workspace/optionsr_logs/reviews/2026-05-01_final_audit_auditor.md)
- [Final Tester memo (2026-05-01)](file:///home/user/workspace/optionsr_logs/reviews/2026-05-01_final_audit_tester.md)
- [Wave 5 ops runbook (2026-05-01)](file:///home/user/workspace/optionsr_logs/reviews/2026-05-01_wave5_deploy.md)
- [ThetaData skill](file:///home/user/workspace/skills/user/thetadata-api/) — user-scoped skill for the v3 ThetaData REST + adapter.
- [Repository — github.com/CharlesC63/optionsr-platform](https://github.com/CharlesC63/optionsr-platform) — private; PR #1 open.
- Lopez de Prado (2018), *Advances in Financial Machine Learning* — Ch. 3 (triple-barrier), Ch. 4 (meta-labeling), Ch. 12 (CPCV), Ch. 14 (DSR / PBO).
- Moskowitz, Ooi, Pedersen (2012), [Time series momentum](https://www.sciencedirect.com/science/article/pii/S0304405X11002613) — multi-lookback ensemble basis for trend sleeves.

---

*End of document. Estimates herein are best-effort and reversible. The first revisit is at Phase 1 exit.*
