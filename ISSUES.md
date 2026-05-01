# Open Threads

Tracker for open questions, blockers, and pending decisions. Close items by moving them to a `## Closed` section with a date and resolution. Never delete.

## How to use

- Add new items at the bottom of the relevant section with a date and short title
- Cross-reference `optionsr_logs/MASTER_LOG.md` decision numbers when applicable
- If a thread becomes a decision, write `optionsr_logs/decisions/NN_topic.md` and close the thread

## Open

### Phase 0 follow-ups (carried from MASTER_LOG)

- [ ] **2026-04-30 — Decision 7-11 walkthrough.** Concurrent research, aggressive-growth, cockpit-only, ML scope, indicator inclusion. Locked in MASTER_LOG but the conversation thread is paused mid-walk.
- [ ] **2026-04-30 — Massive API trial signup.** Required before Phase 1 data adapter work.
- [ ] **2026-04-30 — IBKR paper account API key generation.** Required for Execution Agent integration tests.
- [ ] **2026-04-30 — TradeStation indicator export protocol.** Decide whether to use TS exports as parity ground truth or continue with TOS-only. Currently leaning TOS reimplementation since math is now known.
- [ ] **2026-04-30 — TOS CSV export for SPY daily 2 years.** Required for the first parity validation run on 10x Bars. Charles to provide.

### Infra

- [ ] **AWS account creation.** Need root account, billing alerts, IAM admin user with MFA. Required before any `terraform apply`.
- [ ] **S3 state bucket and DynamoDB lock table.** Bootstrapped via `infra/bootstrap.sh`. Run once, manually, then never again.
- [ ] **Domain name decision.** For ALB and cockpit hostnames.

### Compliance and operations

- [ ] **Trading entity decision.** Personal account vs LLC. Tax and liability implications.
- [ ] **Backup and DR policy.** Postgres snapshot frequency, retention, off-region copy.
- [ ] **On-call policy.** Single-operator. Pager rules and acceptable response windows.

### Research

- [ ] **First hypothesis test (001).** EMA stack 8/13/21/34/55/89 dominance vs random entry on SPY/QQQ/NVDA 2020-2026. Filed in `experiments/hypotheses/001_ema_stack_dominance.md`. Awaiting backtest infra readiness in Phase 1.
- [ ] **Sleeve A YAML lock.** Once 10x Bars passes parity, fill `configs/sleeves/sleeve_A.yaml` with concrete values.

## Closed

(none yet)
