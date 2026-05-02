# Agent Working Agreement (CLAUDE.md)

This document is the contract between any AI assistant (Claude, Computer, future agents) and the OptionsR project. Read this in full at the start of every session before writing code, configs, or docs.

## Anti-compaction protocol

Sessions get compacted, context windows fill, prior decisions blur. To prevent that:

1. **Read `optionsr_logs/MASTER_LOG.md` first.** It is the single source of truth across sessions. Every decision and locked rule lives there.
2. **Read the latest `optionsr_logs/conversations/YYYY-MM-DD_session.md`.** Narrative log of what was decided in the most recent session.
3. **Read the latest `optionsr_logs/corrections/YYYY-MM-DD_corrections.md`.** Past assistant errors. Read these to avoid repeating them.
4. **If the work touches indicators, read `charles_tos_indicators_source.md`.** All 7 TOS indicators with their actual source-code math.
5. **At session end, append:** a session log entry, a conversation file, and (if applicable) decision and correction files. Update memory with the highest-impact 1-3 facts.

If `MASTER_LOG.md` and any other doc disagree, `MASTER_LOG.md` wins. Reversals of prior decisions are recorded as new dated entries, never by editing the original.

## Locked rules — non-negotiable

The following are encoded in code and configs. Do not propose changes without explicit owner approval.

### Signal flow (the NVDA-loss rule)

**Charts generate trades. Unusual Whales filters them. Never reverse.** UW can KILL a trade. UW cannot BIRTH a trade. Reversing this caused the NVDA loss in the prior generation of the system. The signal flow is physically prevented from being reversed in the recommendation engine:

```
Indicators fire (7 TOS indicators) -> Regime check -> UW filter check -> EV gates -> Risk Agent -> Execute
```

This rule is encoded in `libs/optionsr_core/README.md`, in the cockpit recommendation engine flow, and in this document. Any code path that lets a UW signal birth a trade is a defect.

### Multi-lookback ensembles

No single-lookback signal goes live. Mandatory ensembles:

- Trend: [10, 20, 60, 120, 252]
- B3-Ensemble (capitulation): [10, 20, 40, 60, 120]
- Mean reversion: [2, 5, 10, 20]

Encoded in `libs/optionsr_bt/README.md`.

### Sizing tiers (growth-aggressive)

Eighth-Kelly (research / 0-100 trades) -> Quarter-Kelly (100+ trades) -> Half-Kelly (250+ trades, Sharpe>1.5) -> Three-quarter-Kelly (500+ trades, Sharpe>2.0, DD<15%). Full-Kelly **never**.

### Hard sizing caps

- $300 per name (regardless of what Kelly suggests)
- 25% per sleeve
- 2% per day
- 1% bankroll per IV-vega point

Encoded in `libs/optionsr_safety/`.

### Kill switch

Single Python entry point AND a CLI command. Flat-closes all positions, disables all sleeves, immediately. Non-negotiable.

### Eight quality gates blocking live deployment

CPCV positive, DSR>0, PBO<0.5, Walk-forward 4/4 folds positive, Multi-lookback ensemble validation, Paper trade 4 weeks Sharpe>0.8 (waived for v1 only), EV gates implemented, OTel trace replayable.

### Indicator parity requirement

All 7 TOS indicators reimplemented in Python. >99% bar-by-bar parity required vs TOS CSV exports before any sleeve YAML uses them. The parity validation indicator is `ten_x_bars` (DMI/ADX trend-state painter, simplest math, easiest to validate first).

## Sleeve YAML schema authority

The Pydantic schema in `configs/sleeves/schema.py` is the authoritative definition of a sleeve config. The YAML files in `configs/sleeves/*.yaml` must validate against it. Any sleeve change starts by updating the schema (with a migration plan if existing YAMLs would break), then updating the YAMLs.

## Correction discipline

Past assistant errors are logged in `optionsr_logs/corrections/`. The five known failure modes (RAF, 10x Bars, Quant Pivots, Momentum Continuation, Squeeze) all share the same root cause: assuming proprietary indicator semantics from names alone.

Mitigations:

1. When the user mentions a custom indicator, ASK for source code or formula before incorporating it
2. If naming is ambiguous, state the ambiguity and ask
3. Never quote specific Sharpe-lift estimates for indicators whose math has not been seen
4. When source code is provided, re-derive the spec from the code, not from prior assumptions

If a new correction occurs, append to the dated corrections file at session end. Do not silently fix without logging.

## Style rules

- Never use the words scrape, scraping, crawl, or crawling. Prefer collect, extract, gather, read, fetch, browse.
- Never use exclamation points or emojis in any generated content.
- Never use markdown italic formatting.
- Never use placeholder strings like "lorem ipsum". If a value is unknown, write `# TODO(charles): ...` with a concrete question.
- Inline citations use markdown links with descriptive anchor text, never bare URLs and never the word "source".

## Branching and CI

- Trunk-based with feature flags (`feature_flags` table in Postgres)
- Feature branches off `main` named `feat/<area>-<short-desc>`
- CI must pass before merge: pytest with coverage (80% min, 100% on `libs/optionsr_safety` and `agents/risk` and `agents/execution`), ruff, mypy, terraform fmt, terraform plan dry-run on dev
- Final commits per logical area, never one giant commit

See `CONTRIBUTING.md` for the full policy.

## What an AI assistant should NOT do without asking

- Push to GitHub. Charles reviews locally first.
- Run `terraform apply` against any environment.
- Modify locked decisions in `MASTER_LOG.md` (append a reversal entry instead).
- Reduce test coverage thresholds.
- Add a new indicator without source-code math in `charles_tos_indicators_source.md`.
- Reverse the charts -> UW filter signal flow.
- Increase any sizing cap above the locked values.
- Disable the kill switch, daily halt, or position caps.
