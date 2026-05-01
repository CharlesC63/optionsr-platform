# Hypothesis 001 — EMA stack 8/13/21/34/55/89 alignment dominates random entry

**Filed:** 2026-04-30
**Filed by:** Charles
**Sleeve(s) affected:** A (Trend Long) — primary; A2 (Trend Short) — symmetric extension
**Status:** open

## Statement

Across SPY, QQQ, and NVDA from 2020-01-01 to 2026-01-01, the EMA stack
8/13/21/34/55/89 alignment dominates random entry by Sharpe greater than
0.5 even before any other filter is applied.

Source rationale: Section 17 of the OptionsUltra report. The NVDA loss
that triggered the prior generation rebuild was caused by overriding a
clean EMA-stack signal with a UW reading. The locked rule "charts birth
trades, UW filters them" derives directly from this.

## Predictions

1. Long-only: when ``EMA8 > EMA13 > EMA21 > EMA34 > EMA55 > EMA89`` is true
   (full alignment), forward 20-day returns are positive on average with
   Sharpe>0.5 at the per-trade level on each of SPY, QQQ, NVDA.
2. Short-only: when the inverse stack ``EMA8 < EMA13 < ... < EMA89`` is
   true, forward 20-day returns are negative on average with comparable
   Sharpe.
3. The advantage holds in at least 4 of 5 walk-forward folds (252-day test
   windows over 6 years).
4. The Sharpe degrades gracefully when only ``EMA8 > EMA13 > EMA21`` is
   required (partial stack), but does not flip negative.
5. Random-entry baseline (uniform draw of entry days, same holding period)
   produces Sharpe in [-0.2, 0.2] across the same windows.

## Decision criteria

If all of these are met, the hypothesis is confirmed and Sleeve A enters
walk-forward and CPCV gates:

- Per-trade Sharpe > 0.5 on each of SPY, QQQ, NVDA in the full-stack case
- Long and short variants both clear Sharpe > 0.3
- 4-of-5 walk-forward folds positive
- Random-entry baseline Sharpe within [-0.2, 0.2]
- Result robust to plus-or-minus 1 bar shift in entry timing (no fragile
  point estimates)

## Rejection conditions

Any single one of these kills the hypothesis:

- Per-trade Sharpe < 0.3 on any of the three names in the full-stack case
- Walk-forward folds positive ratio below 3 of 5
- Random-entry baseline Sharpe also above 0.5 (signal is the trend, not
  the stack)
- Result swings sign with a 1-bar timing shift (overfit)

## Test plan

- Data: Massive historical bars, daily, 2020-01-01 to 2026-01-01
- Implementation:
  - Lib: ``optionsr_bt`` (Phase 1 backtest engine, Phase 0 stub)
  - Helper: pandas EMA stack flag column, grouped by symbol
  - Holding: fixed 20-day exit, no stop, no profit target (clean test)
- Walk-forward: 5 folds, train=4 yr, test=1 yr, rolling
- CPCV: 6 groups, 2 test groups, 1% embargo
- Random baseline: 1000 random entry-day draws per fold, same holding,
  report mean and 95% band.

## Result

| Field | SPY | QQQ | NVDA |
|---|---|---|---|
| Sharpe | TBD | TBD | TBD |
| Hit rate | TBD | TBD | TBD |
| Avg win | TBD | TBD | TBD |
| Avg loss | TBD | TBD | TBD |
| Max drawdown | TBD | TBD | TBD |
| CPCV positive | TBD | TBD | TBD |
| DSR | TBD | TBD | TBD |
| PBO | TBD | TBD | TBD |
| Walk-forward folds positive | TBD | TBD | TBD |

## Decision

Pending test execution.

## Cross-references

- MASTER_LOG decisions: 11 (indicator inclusion), 7 (concurrent sleeve research)
- OptionsUltra report Section 17 (EMA-stack pivot)
- Related hypotheses: none yet — this is hypothesis 001
- Sleeve YAML: ``configs/sleeves/sleeve_A.yaml``
- Indicator: ``libs/optionsr_core/src/optionsr_core/indicators/ten_x_bars.py``
  (10x Bars green/red is one component of the structural-first read)
