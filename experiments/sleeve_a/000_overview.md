# Sleeve A — Trend Long: Sleeve Charter

**Phase:** 1 (Research)
**Status:** Drafted 2026-04-30 — pending Charles approval before backtest implementation
**Owner:** Charles (principal); Computer (research drafting)
**Branch:** `feat/sleeve-a-research`
**Cross-references:**
- `optionsr_logs/MASTER_LOG.md` — locked rules and decisions
- `optionsr_logs/specs/sleeve_scan_designs.md` §3 — scan filter (Sleeve A)
- `OptionsR_Sleeve_Research_Plan_v1.md` §1.1 — original sleeve plan
- `OptionsR_Rebuild_Master_Plan_v2.md` §10 — the eight quality gates
- `OptionsUltra_Research_Platform_Report.md` §17 (EMA-stack pivot), §18 (SIG EV/sizing)
- `charles_tos_indicators_source.md` — the seven TOS indicators

---

## 1. One-line summary

Buy ITM/ATM long calls (or 30Δ/50Δ debit verticals when IV percentile is rich) on liquid US equities that exhibit a confirmed multi-lookback uptrend, a bullish indicator stack across at least four of the six TOS indicator states, and entry confluence at either an EMA21 pullback or a volume-expansion breakout of the 20-bar high.

## 2. Thesis

Sleeve A monetizes **trend persistence** in liquid US equities. The mechanism is well-documented in the academic momentum literature: stocks ranked on prior 3–12 month returns earn ~1% per month abnormal returns for up to twelve months (Jegadeesh & Titman 1993), and time-series momentum is robust across asset classes when expressed as an **ensemble of multiple horizons** rather than a single lookback (Moskowitz, Ooi, & Pedersen 2012). The economic mechanism is twofold:

1. **Momentum herding.** Institutional capital chases strength, creating a self-reinforcing feedback loop on horizons of weeks to months.
2. **CTA trend-following flow.** Systematic funds add to winning positions mechanically on signals very similar to ours (multi-lookback breakouts, MA-stack alignment).

The EMA stack 8/13/21/34/55/89 in full ascending order, with all six EMAs sloping upward, is a continuous-update encoding of multi-horizon trend strength: short, medium, and long horizons are simultaneously ordered. This is a much stricter filter than a single MA crossover and is the **gate** of the sleeve. From `OptionsUltra_Research_Platform_Report.md` §17.2, the EMA stack alone produced **6,964 trades, 57.9% accuracy, +1.08% mean 10-day return** in Charles's prior backtest sample — the only statistically validated signal in the legacy stack. The squeeze, by contrast, had only 229 trades and was demoted to a timing overlay. **No EMA stack, no trade.**

The novel work in Sleeve A versus the legacy single-lookback approach is to encode the trend signal as a **multi-lookback ensemble** [10, 20, 60, 120, 252] (per `MASTER_LOG.md` rule 6), and to layer the six TOS indicator states on top as a confluence requirement (≥ 4 of 6 must agree) rather than as additive scores. The scan layer (`sleeve_scan_designs.md` §3) emits a candidate per bar close; the backtest layer evaluates expectancy after IV friction and a 50% EV haircut.

## 3. Hypothesis (one sentence, falsifiable)

> Across SPY plus the top-100 most-liquid US single-name optionable equities from 2020-01-01 to 2026-01-01, multi-lookback EMA-stack-confirmed trend-long entries with ≥ 4-of-6 TOS indicator-state confluence and a 30–90 DTE long-call structure produce positive expectancy after the 50% EV haircut and modeled IV friction, with per-trade Sharpe > 0.5 and walk-forward 4-of-4 folds positive.

The full hypothesis filing (predictions, decision criteria, rejection conditions, test plan) is in `001_hypothesis.md`.

## 4. Why this is the v1 launch sleeve

From `MASTER_LOG.md` decision 12 and `sleeve_scan_designs.md` §3 first-week-throttle line: **Sleeve A is the v1 launch sleeve**, sole sleeve active for the first 5 trading days post-cutover, for three reasons.

1. **Highest validated edge.** The EMA-stack signal is the only one in the legacy stack with > 5,000 trades of evidence (`OptionsUltra` §17.2). Every other sleeve hypothesis is comparatively under-tested.
2. **Easiest to monitor manually.** A single sleeve emitting at most a few candidates per day allows Charles to read every trade by hand during the first week — a bridge against the no-paper-trading deployment policy (`MASTER_LOG.md` rule 10).
3. **Highest single-sleeve compounding contribution.** Per `OptionsR_Sleeve_Research_Plan_v1.md` §1.1.9, Sleeve A is projected to contribute 6–8 percentage points to fund-level annualized return at 20–25% book allocation — the largest of any single sleeve.

## 5. Capital scope (locked)

Per `MASTER_LOG.md` decisions 1, 7, and 15:

| Constraint | Value | Source |
|---|---|---|
| Starting bankroll | $6,000 | Decision 1 |
| Sizing tier (first 100 trades) | Eighth-Kelly | Critical rule 7 |
| Per-name hard cap | $300 (5% of $6K) | Critical rule 15 + sizing cap 5%/name |
| Per-sleeve cap | $1,500 (25% of $6K) | Critical rule 8 |
| Per-day risk cap | $120 (2% of $6K) | Critical rule 8, also daily auto-halt at 2% |
| Vega cap | $60 of long vega per IV point (1% bankroll) | Critical rule 8 |

These are constants. The backtest must respect them as hard constraints, not as soft penalties.

## 6. Success criteria (the 8 quality gates)

Per `OptionsR_Rebuild_Master_Plan_v2.md` §10. Sleeve A must clear each before live deployment. Detail and the artifacts proving each gate are in `009_validation_checklist.md`.

| # | Gate | Threshold |
|---|---|---|
| 1 | CPCV positive | ≥ 80% of 45 combinatorial paths positive OOS Sharpe |
| 2 | DSR > 0 | Deflated Sharpe > 0 at 90% confidence |
| 3 | PBO < 0.5 | Probability of backtest overfitting; preferably < 0.15 |
| 4 | Walk-forward 4/4 folds positive | All four OOS folds positive; zero folds with OOS Sharpe < −0.2 |
| 5 | Multi-lookback ensemble validation | (a) ensemble OOS > best single-lookback; (b) every lookback OOS > 0; (c) Sharpe range / mean < 0.5; (d) leave-one-out Sharpe drop < 20% |
| 6 | Paper trade 4 weeks Sharpe > 0.8 | **Waived for v1 only** per `MASTER_LOG.md` rule 10–12; live shadow mode substitutes |
| 7 | EV / sizing gates implemented | All six pre-trade EV gates wired in Risk Agent with 100% test coverage; no-trade ledger live |
| 8 | OTel trace replayable | At least one full signal → risk → execution → fill → reconciliation cycle has a complete OTel trace; replay test passes in CI |

Gate 6 is waived for v1 (the v1 launch policy), but the **first-week throttle** (`010_first_week_throttle.md`) is the operational substitute: only Sleeve A is live for the first 5 trading days, and Charles reviews every trade end of session. See §8 below.

## 7. Kill conditions (sleeve-level, beyond the global daily auto-halt)

Detail in `008_kill_conditions.md`. Summary, in priority order:

1. **Regime mismatch.** Regime Agent classifies macro as risk-off (HMM state = bear, or SPX 50d < 200d AND VIX > 30 sustained 5+ trading days). Sleeve A pauses; only re-enabled by manual override or two consecutive trading days of regime-back-to-neutral.
2. **Indicator-stack regime break.** % of universe in EMA-stack-aligned state drops below 15% (a sustained breadth collapse). Pauses sleeve until breadth recovers.
3. **Consecutive losses.** N consecutive losing trades, where N is set during walk-forward at the 99th percentile of historical loss-streak length plus 1. Initial budget value: **5 consecutive losses** (justified in `008_kill_conditions.md`).
4. **Drawdown.** Sleeve drawdown > 15% from peak triggers downgrade to research mode (zero new entries; manage existing only) until rolling 63d Sharpe > 0 again.
5. **IV crush event.** Single-day move in 30d IV > 5 percentile points downward across > 50% of book pauses sleeve until 1 trading day of stable IV.
6. **EV haircut decay.** Trailing 50-trade haircut-EV < 0 pauses sleeve and triggers a re-fit of the win-rate priors.

The global daily auto-halt at −2% bankroll (`MASTER_LOG.md` rule 14) is enforced unconditionally and is upstream of these.

## 8. The eight indicator-confluence "quality gates" of the sleeve scan

To avoid name collision with the eight **deployment gates** (§6), this section documents the **eight scan-level quality gates** that each candidate symbol must clear before it shows up in the cockpit feed. These are the operational analog of the deployment gates and are the per-bar-per-symbol filter:

1. **In OLU.** Symbol passes the OptionsR Liquid Universe filter (`sleeve_scan_designs.md` §1.3): ADV ≥ 1.5M shares, price $10–$1,500, OI ≥ 5K, options ADV ≥ 1K contracts, ATM spread ≤ 5% of mid, no halts/borrow issues.
2. **Not within 7 days of earnings.** Per `sleeve_scan_designs.md` §3 parent-universe rule.
3. **Long-term regime up.** Close > 200-day SMA AND 50-day SMA slope > 0 over the last 10 bars.
4. **ATR sane.** ATR(14) / Close ∈ [1.0%, 6.0%] (avoid dead names and crazy names).
5. **EMA stack aligned and rising.** EMA8 > EMA13 > EMA21 (Squeeze Ultra "Ideal Squeeze" long bias). Hard gate. No stack, no trade — per the rule from `OptionsUltra` §17.2.
6. **Multi-lookback trend agreement.** Trend score (return ÷ rolling std) positive on at least 4 of 5 lookbacks in [10, 20, 60, 120, 252]. If only 3 of 5 agree, candidate is parked in the watch list, not the main feed.
7. **TOS indicator confluence.** ≥ 4 of 6 of the indicator-state filters from `sleeve_scan_designs.md` §3 fire: (a) Squeeze Ultra ideal long, (b) 10x Bars strong-up, (c) RAF state ∈ {AIM, FIRE long}, (d) Quant Pivots close > daily H1 + weekly close > weekly pivot, (e) Momentum Continuation MACD-hist > 0 and rising 3 bars, (f) Hi/Lo Pro Stoch(14) > 50 and > Stoch(28).
8. **Entry confluence — pullback or breakout.** Either price within 0.5×ATR of EMA21 (pullback) OR breaking 20-bar high on volume ≥ 1.3× 20-bar avg (breakout).

These eight gates are deterministic and indicator-only. UW data is **not** used at the scan layer (`MASTER_LOG.md` critical rule 2 — charts birth trades, UW filters them downstream). UW filtering happens after the candidate emerges, and EV gates (`007_ev_gates.md`) gate the trade decision after that.

## 9. Operating cadence

| Stage | Cadence | Source |
|---|---|---|
| Universe refresh (OLU) | Daily, pre-market | `sleeve_scan_designs.md` §1.3 |
| Sleeve A scan | EOD primary + intraday 15m for entry refinement | `sleeve_scan_designs.md` §3 |
| Cockpit ingestion | Continuous; fresh-cadence-tagged only | `sleeve_scan_designs.md` §1.2 hard rule 6 |
| Charles end-of-session review (first week) | Every trading day at 16:30 ET | `010_first_week_throttle.md` |
| Reconciliation | Daily via Monitor Agent | `OptionsR_Rebuild_Master_Plan_v2.md` §3 |

## 10. Scope of this Phase 1 research package

This package is **planning, not implementation.** The actual backtest engine code lives in `libs/optionsr_bt/` and will be wired in Phase 2. What this package delivers:

1. The locked thesis and hypothesis (this doc + `001`).
2. The exact data spec and feature columns the engine must materialize (`002`).
3. The backtest design — slippage, commissions, fill assumptions, sizing, exit logic, ensemble vote → trade rule (`003`).
4. The walk-forward design — windows, anchoring, parameter grid, overfitting tests (`004`).
5. The CPCV design — folds, purge, embargo, output metrics (`005`).
6. The Optuna search space — what is tunable, what is locked (`006`).
7. The six pre-trade EV gates as they apply specifically to Sleeve A (`007`).
8. The sleeve-specific kill conditions beyond the global ones (`008`).
9. The validation checklist mapping each of the 8 deployment gates to a concrete artifact (`009`).
10. The first-week single-sleeve throttle operational plan (`010`).

What this package explicitly does **not** do:
- Write any backtest engine code. That is Phase 2.
- Lock any sleeve YAML. That is post-validation.
- Lock the Optuna best parameters. Those come out of the walk-forward run.
- Backfill historical fills from Massive. That is Phase 2.

## 11. Open questions Charles must close before backtest implementation

These are the questions that block Phase 2 engine work. They are summarized at the end of `subagent_runs/sleeve_a_research_summary.md`.

1. **Universe size for v1 backtest.** Top 100 by options ADV is the starting proposal. Does Charles want a wider net (200) or a tighter set (SPY + 50)?
2. **Bar-frequency split.** Daily for trend qualification + 15m for entry timing is the proposal. Is 5m too noisy at the entry layer? `sleeve_scan_designs.md` open question 2 references intraday-window timing.
3. **Earnings window strictness.** 7-day exclusion is locked at the scan level. Does the backtest also exclude trades whose 30–90 DTE option crosses an earnings event, or only the entry day?
4. **Long-call-only vs add-debit-spreads at IV>60.** `OptionsR_Sleeve_Research_Plan_v1.md` §1.1.4 recommends switching to debit verticals at IV > 60. Does v1 simulate both? Recommendation: yes, debit-vertical as a parallel result column for the same entry signal.
5. **Triple-barrier specifics.** Upper barrier +60% of debit vs +40% (legacy plan); lower barrier −50%. Time barrier 30/60 days for daily/weekly stack. Confirm v1 numbers.
6. **Consecutive-loss kill threshold.** Initial proposal **5** (justified in `008_kill_conditions.md`); validate during walk-forward and update before live cutover.
7. **Optuna budget.** Number of trials + walltime. Proposal: 200 trials × 4 walk-forward folds = 800 trial-fold evaluations. Confirm budget.
8. **Live shadow mode in research.** When the system writes "what-would-have-happened" logs (`MASTER_LOG.md` rule 16), do those logs feed back into the EV-haircut prior re-fit?
9. **Slippage stress fill.** First cut at mid; stress at 0.7 mark-to-mid. Does the gate require both passing, or only the stressed?
10. **Index/ETF inclusion.** SPY/QQQ/IWM bypass the ADV filter — do they bypass the TOS-confluence requirement too, or do they have to clear it identically?

These are not blockers for *this* research doc. They are blockers for the Phase 2 engine.

## 12. Document index for this sleeve

| File | Title |
|---|---|
| `000_overview.md` | This document — sleeve charter |
| `001_hypothesis.md` | Formal hypothesis filing |
| `002_data_spec.md` | Data requirements and feature columns |
| `003_backtest_design.md` | Backtest methodology |
| `004_walk_forward_design.md` | Walk-forward design |
| `005_cpcv_design.md` | CPCV design |
| `006_optuna_search_space.md` | Optuna hyperparameter search space |
| `007_ev_gates.md` | The six pre-trade EV gates for Sleeve A |
| `008_kill_conditions.md` | Sleeve-specific kill conditions |
| `009_validation_checklist.md` | The 8 deployment gates checklist |
| `010_first_week_throttle.md` | First-week single-sleeve throttle plan |

## 13. Risk-vs-edge framing

A short reminder of why the constraints in this charter are not negotiable. The compounding profile in `OptionsR_Sleeve_Research_Plan_v1.md` §1.1.9 targets 25–40% annualized return contribution from Sleeve A at quarter-Kelly (which we don't reach until trade #100). The path to that compounding looks like:

- Trades 1–100: eighth-Kelly. Realized return is half of quarter-Kelly's expectation. We are deliberately under-sized — the goal of the first 100 trades is **observation**, not return.
- Trades 100–250: quarter-Kelly base, modifiers per `OptionsUltra` §18.5. This is where the sleeve is expected to begin its compounding pattern.
- Trades 250–500: half-Kelly conditional on rolling 6m Sharpe > 1.5 and clean gate-health.

The biggest single risk to the path is **deploying live with overfit parameters** — every gate in §6 above exists to prevent that. The second-biggest risk is **operating live without a kill switch** — every condition in §7 exists to prevent that. The third-biggest risk is **chasing recovery** after a drawdown — the sizing-tier ladder is one-directional in v1 (never tier up after recent losses), per `MASTER_LOG.md` rule 7.

## 14. Definition of done for this package

This Phase 1 research package is "done" when:

1. All 11 markdown docs exist in `experiments/sleeve_a/` with content as specified.
2. The hypothesis doc (`001_hypothesis.md`) is filed with status `open` and ready for the Phase 2 backtest run to begin populating its result table.
3. Charles has read and signed off on every document's open-questions section. Sign-off is an entry in `optionsr_logs/decisions/12_sleeve_a_phase1_signoff.md` (file does not yet exist; created at sign-off time).
4. `optionsr_logs/MASTER_LOG.md` decision log has a new row referencing this package.
5. The `feat/sleeve-a-research` branch is merged into `main` via PR after CI passes.

## 15. Sign-off

This charter is canonical for the Sleeve A research scope. If a subsequent doc in this package contradicts this one, the subsequent doc loses. Updates to the charter must be filed as a dated entry below, never by editing in place.

### 15.1 Revision log

- 2026-04-30 — initial draft, by Computer, branch `feat/sleeve-a-research`. Pending Charles review.

## 16. Glossary (terms used in this package)

- **OLU** — OptionsR Liquid Universe; daily-refreshed liquid-name list used as parent universe for every sleeve scan (`sleeve_scan_designs.md` §1.3).
- **Multi-lookback ensemble** — trend score computed at multiple lookbacks {10, 20, 60, 120, 252}, equal-weighted; per `MASTER_LOG.md` rule 6 single-lookback signals do not go live.
- **Confluence count** — the number of TOS indicator-state checks (out of 6) that fire at the entry bar.
- **Triple barrier** — López de Prado's trade-labeling exit pattern: upper profit target, lower stop, time barrier; whichever hits first wins.
- **Eighth-Kelly** — 0.125 × full-Kelly fraction; the v1 sizing tier per `MASTER_LOG.md` rule 7.
- **EV haircut** — SIG-style assumption that your edge is half what you think it is (`OptionsUltra` §18.7); a trade must be EV-positive after this haircut to clear gate 2.
- **CPCV** — Combinatorial Purged Cross-Validation; `005_cpcv_design.md`.
- **DSR** — Deflated Sharpe Ratio; corrects observed Sharpe for multiple-testing inflation.
- **PBO** — Probability of Backtest Overfitting (Bailey & López de Prado).
- **Live shadow log** — a parallel log of "what would have happened" alongside actual trades (`MASTER_LOG.md` rule 16); the v1 substitute for paper-trading-equivalent comparison data.
