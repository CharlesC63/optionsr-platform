# Hypothesis Cemetery

This directory archives every hypothesis that failed its decision criteria during the OptionsR research process. Failed hypotheses are not deleted. They are moved here verbatim with a post-mortem appended.

## Why a cemetery exists

OptionsR treats research like a scientific lab notebook. Every idea that gets tested generates a record. The cemetery preserves negative results so the team can:

1. Avoid re-testing the same dead hypothesis under a new name
2. Trace why a previously promising idea failed (data, regime change, overfit, transaction cost)
3. Surface partial signals that may combine usefully with other ideas later
4. Build institutional memory that survives staff changes and time gaps

Negative results are first-class research output. A buried failure is wasted capital.

## File naming

Files are moved from `experiments/hypotheses/` into this directory using the same numeric prefix and slug, with a suffix recording the burial date.

Example:
- Active: `experiments/hypotheses/007_vix_term_structure_inversion.md`
- Buried: `experiments/cemetery/007_vix_term_structure_inversion__buried_2026-08-14.md`

## Required post-mortem fields

When a hypothesis is buried, append a `## Post-mortem` section with:

- Decision date and reviewer
- Which decision criterion failed (cite the line from the hypothesis file)
- Out-of-sample Sharpe, hit rate, drawdown observed
- Suspected root cause (one of: insufficient signal, data leakage, regime shift, transaction cost, sample size, infrastructure bug)
- What we learned that future hypotheses should leverage
- Whether any sub-component (a single indicator, a single regime filter) survived and was promoted to a different hypothesis

## Resurrection policy

A buried hypothesis may be revived only if at least one of the following holds:

1. New data became available that materially changes the test
2. The market regime shifted in a way that invalidates the original burial cause
3. A new combination of filters addresses the documented root cause

Resurrection requires opening a new numbered hypothesis that explicitly cites the buried file and explains what changed.

## Current residents

None yet. The cemetery is empty at Phase 0.
