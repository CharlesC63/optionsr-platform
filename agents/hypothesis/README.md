# OptionsR Hypothesis Agent (Phase 6)

Nightly autonomous loop. Reads yesterday's per-sleeve PnL, current locks, and 8-gate verdicts. Proposes 0-3 param-grid perturbations per sleeve. Walk-forward tests each on Modal. Promotes survivors as draft pull requests against `main`. Auto-merge stays off — a human reviews every promotion.

See `docs/hypothesis_runbook.md` at the repo root for operations.

## Layout

```
src/hypothesis/
  __init__.py
  proposer.py    candidate generation (Bayesian, gap, regime, LLM)
  dispatcher.py  Modal sweep wrapper with cost caps
  evaluator.py   8-gate + lock-improvement scoring
  pr_writer.py   gh / PyGithub PR opener
  safety.py      kill-switch, blackout, allowlist, audit-trail
  state.py       DynamoDB + S3 IO
  models.py      Hypothesis / Verdict / RunRecord pydantic schemas
  nightly.py     CLI entrypoint — `python -m hypothesis.nightly`
```

## Boundaries

- Phase 4 paper boundary holds. The agent never touches a live broker.
- Mutable surface is the param-grid coordinates only. Gate thresholds are static.
- Modal jobs use the synthetic kernel until the real-kernel cutover (post-Wave-J).
