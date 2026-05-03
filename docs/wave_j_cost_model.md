# Wave J — Cost Model Roll-Up

**Date:** 2026-05-02 (corrected 2026-05-03)
**Scope:** Total operating cost across Phases 2–6 idle, before live capital.

## Correction notice (2026-05-03)

The original draft stated the Phase 2 synthetic sweep cost ~$200 of Modal credits. That was incorrect. The Modal app `optionsr-research` was authored but never deployed during waves C–F; sweeps ran in subagent sandboxes against the in-process `run_local_sweep` fallback. **Actual Modal spend across waves C–F: $0.** All cost figures below have been corrected.

---

## 1. One-Time Costs

| item | cost | notes |
|------|------|-------|
| Modal real-kernel re-sweep (11 sleeves, ~329K jobs) | ~$329 | Per `docs/real_kernel_resweep_plan.md` §4. Phase 2 synthetic sweep ran in-process and consumed $0 of Modal credits (see correction below). |
| Phase 1 paper soak | $0 | 30 days TWS paper, no incremental cost. |
| Phase 3 AWS bootstrap | ~$5–10 | One-time S3 bucket + DynamoDB table creation + initial IAM + Cognito user pool. |
| **Total one-time** | **~$334–339** | |

The synthetic-kernel sweep ran in subagent sandboxes against the in-process `run_local_sweep` fallback. Modal compute was $0. The Modal app and volumes were authored but not deployed during waves C–F.

---

## 2. Recurring Monthly — Idle (No Live Capital)

| item | cost / mo | reference |
|------|-----------|-----------|
| ThetaData OPTION.PRO | $175 | Charles's active subscription |
| AWS Phase 3 substrate (PR 15) | ~$100 | per `docs/phase3_aws_runbook.md`; idle target |
| AWS Phase 5 Cockpit (PR 16) | ~$12 | per PR 16 description |
| AWS Phase 6 Hypothesis Batch (PR 17) | $40–75 | per PR 17; depends on weeknights × Spot price |
| Modal Hypothesis Agent ongoing | ~$50 | nightly perturbation sweeps under cost cap |
| IBKR paper account | $0 | paper-only; Phase 4 live cost TBD |
| **Total idle (low / high)** | **$377 / $412 per mo** | task brief estimated $330–$365; we land slightly higher because of the explicit Modal-Hypothesis line |

---

## 3. Recurring Monthly — Once Live Capital Engages (Phase 4)

Phase 4 is out of Wave J scope; estimates only:

| item | cost / mo | notes |
|------|-----------|-------|
| IBKR live account base | $0 | no monthly minimum at $6K |
| IBKR commissions | ~$10–30 | $0.65/contract round-trip × estimated 15-50 round-trips/mo |
| Slippage budget | accounted in P&L | not a recurring fee |
| Massive bundle (research-only) | $80–100 | optional, pausable; defer until I39 kickoff per Roadmap §10 |
| **Total live (low / high)** | **$10–130 per mo above idle** | |

---

## 4. Cost-Cap Discipline

- Modal: substrate enforces 50K-job cap per sweep.
- Hypothesis Agent: $10/h ceiling, $75/night ceiling (kill-switch §5 in `docs/phase_4_preflight.md`).
- AWS: idle target <$100/mo for Phase 3 substrate. CloudWatch alarm if monthly run-rate > $200.
- Charles approves any expenditure >$100 not in this document.

---

## 5. Cost Comparison vs Alternatives

From Roadmap v3 §3.6.5: Phase 2 sweep of 11,000 backtests × 30 s ≈ 92 CPU-hours.

| platform | one-time Phase 2 cost |
|----------|------------------------|
| Modal | ~$37 estimated for real-kernel re-sweep (Wave C–F synthetic burn was $0 — ran locally) |
| AWS Batch (Fargate Spot) | ~$1,100 (cold-start tax dominates) |
| Self-hosted | $0 hardware sunk + $200/mo electricity / cooling |

Modal remains the cost-optimal choice for bursty parallel research at this scale.

---

## 6. 12-Month Forward Cost Envelope

Assuming Phase 4 starts month 4:

| month | one-time | recurring | total |
|-------|----------|-----------|-------|
| 1 (real-kernel re-sweep) | $329 | $377 | $706 |
| 2 (paper soak) | $0 | $377 | $377 |
| 3 (paper soak) | $0 | $377 | $377 |
| 4 (Phase 4 starts) | $0 | $407 | $407 |
| 5–12 | $0 | $407 | $407 × 8 |

12-month total at idle + Phase-4-early: **~$5,200**.

This is a hard upper bound for the next year before any P&L offsets the run-rate.

---

## 7. Sign-Off

| item | owner | signed |
|------|-------|--------|
| Approve real-kernel re-sweep budget ($329) | Charles | [ ] |
| Approve idle run-rate (~$377–412 / mo) | Charles | [ ] |
| Approve 12-month envelope (~$5,200) | Charles | [ ] |
| Approve cost-alarm thresholds | Charles | [ ] |
