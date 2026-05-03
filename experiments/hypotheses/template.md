# Hypothesis NNN — Short Title

**Filed:** YYYY-MM-DD
**Filed by:** Charles
**Sleeve(s) affected:** A | B3 | A2 | MR | 0DTE | I39 | I78 | B1 | D | QB | B4 | M
**Status:** open | running | completed | rejected | cemetery

## Statement

One sentence, falsifiable. The form should be:

> Across [universe] from [date_start] to [date_end], [signal] dominates [baseline] by [metric > threshold] under [conditions].

Bad: "EMA stacks make money."
Good: "Across SPY, QQQ, NVDA from 2020-01-01 to 2026-01-01, the EMA stack 8/13/21/34/55/89 alignment dominates random entry by Sharpe>0.5 even before any other filter."

## Predictions

What patterns must we observe if the hypothesis is true? List 3-5 specific
predictions, each independently testable. Mention the metric and the
threshold.

1.
2.
3.

## Decision criteria

If all of these are met, the hypothesis is confirmed and the sleeve gets
the green light to enter walk-forward and CPCV gates:

-
-
-

## Rejection conditions

Any single one of these kills the hypothesis. Do not try to rescue with
parameter changes; that's overfitting. Move it to the cemetery and write a
short note on why.

-
-
-

## Test plan

- Data: which adapter, what date range, what universe
- Implementation: which lib functions, which sleeve YAML
- Walk-forward: how many folds, train/test sizes
- CPCV: groups and embargo

## Result

| Field | Value |
|---|---|
| Sharpe | |
| Hit rate | |
| Avg win | |
| Avg loss | |
| Max drawdown | |
| CPCV positive | |
| DSR | |
| PBO | |
| Walk-forward folds positive | |

## Decision

[confirmed / rejected / inconclusive — re-test with X]

## Cross-references

- MASTER_LOG decision: NN
- Related hypotheses: NNN, NNN
- Sleeve YAML: configs/sleeves/sleeve_X.yaml
