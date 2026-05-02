# Phase 4 Pre-Flight Checklist — Bridge to Live Capital

**Date:** 2026-05-02
**Status:** **NOT YET CLEARED**. Phase 4 begins only when every box in this document is checked and signed.

This document is the single gate between paper trading and live capital. Charles signs each item. Phase 4 launch is forbidden until §1–§9 are all signed.

---

## 1. Sleeve Admissibility

Every sleeve carrying live capital must have:

- [ ] Real-kernel re-sweep PASSED 8-gate (per `docs/real_kernel_resweep_plan.md`).
- [ ] Locked constants published in `docs/locked_constants.md` and unchanged for ≥7 days.
- [ ] ≥30 days of paper-trade observation with realised Sharpe ≥ 0.8 post-cost.
- [ ] No kill-switch trip during paper soak.
- [ ] Reconciliation report (Monitor Agent) clean for ≥14 consecutive trading days.

Per-sleeve sign-off:

| sleeve | real-kernel | 30-day paper | reconciliation | Charles signed |
|--------|-------------|--------------|----------------|----------------|
| A      | n/a (legacy validated) | [ ] | [ ] | [ ] |
| A2     | [ ] | [ ] | [ ] | [ ] |
| B1     | [ ] | [ ] | [ ] | [ ] |
| B3     | [ ] | [ ] | [ ] | [ ] |
| B4     | [ ] | [ ] | [ ] | [ ] |
| QB     | [ ] | [ ] | [ ] | [ ] |
| D      | [ ] | [ ] | [ ] | [ ] |
| I39    | [ ] | [ ] | [ ] | [ ] |
| I78    | [ ] | [ ] | [ ] | [ ] |
| 0DTE   | [ ] | [ ] (60-day, not 30) | [ ] | [ ] |
| M      | n/a (Phase-4-only review) | n/a | n/a | [ ] |
| MR     | [ ] | [ ] | [ ] | [ ] |

Sleeve A goes live first per the locked launch sequence (week 0; only Sleeve A active for 5 trading days).

---

## 2. IBKR Live Account

- [ ] Live IBKR account funded with $6,000 starting capital (locked).
- [ ] Live API credentials generated, **distinct from paper** credentials.
- [ ] Live credentials seeded into AWS Secrets Manager at `optionsr/prod/ibkr/live` — separate secret ID from paper.
- [ ] Paper credentials retained at `optionsr/prod/ibkr/paper` for canary fallback.
- [ ] TWS / IB Gateway live-mode connection verified end-to-end.
- [ ] Account configured at IBKR for the right options-permission tier (covered, naked, spreads, exercise).
- [ ] PDT (Pattern Day Trader) status confirmed and accepted; account is margin-enabled or cash, decision logged.

Charles signs: [ ]

---

## 3. AWS Production Substrate

- [ ] PR 15 merged to `main`.
- [ ] `terraform apply` completed against `infra/environments/prod/`.
- [ ] All 89 resources reconciled green in CloudWatch.
- [ ] State-store DynamoDB table `optionsr-tf-state-lock` PITR enabled.
- [ ] State-store S3 bucket `optionsr-tf-state` versioning enabled.
- [ ] Secrets Manager secrets seeded: `ibkr/paper`, `ibkr/live`, `thetadata`, `modal`, `unusualwhales` (if applicable).
- [ ] CloudWatch dashboard idle ≥7 days with no error-rate threshold breach.
- [ ] CloudWatch alarms wired to Slack / email; tested via injected error.
- [ ] IB Gateway EC2 instance health check green for 24h.
- [ ] ECS Fargate services for execution / risk / hypothesis / research started successfully.

Charles signs: [ ]

---

## 4. Cockpit — Writes Flag Enabling Ceremony

PR 16 hard-disables all write paths via `FEATURE_FLAG_WRITES=false`. Phase 4 enables a small subset:

- [ ] `FEATURE_FLAG_KILL_SWITCH=true` — Charles can flatten the entire book in <60 seconds.
- [ ] `FEATURE_FLAG_PAUSE_HYPOTHESIS=true` — Hypothesis Agent paused via cockpit toggle.
- [ ] All other write paths (`/api/orders/submit`, `/api/positions/close`) remain hard-disabled.
- [ ] Kill-switch flow load-tested: Charles initiates; system flattens 1 paper position end-to-end in <60s; CloudWatch confirms.
- [ ] Cockpit kill-switch ceremony documented in `docs/cockpit_runbook.md` §kill-switch-flow.

Charles signs: [ ]

---

## 5. Hypothesis Agent — Load-Test of Kill-Switches

PR 17 ships 9 kill-switches. Each must be load-tested (not just unit-tested):

| kill-switch | trigger | expected behaviour | tested |
|-------------|---------|---------------------|--------|
| manual-pause | DDB flag flipped | run aborts at pre-flight; CW metric |  [ ] |
| VIX > 35 | VIX index live > 35 | run aborts at pre-flight | [ ] |
| earnings-blackout | current date ∈ blackout | run aborts; reason logged | [ ] |
| allowlist | proposer attempts IMMUTABLE constant | proposal rejected; CW metric | [ ] |
| gate-threshold lock | proposer attempts to relax gate | rejected; CW metric | [ ] |
| per-sleeve rate-limit | sleeve has ≥3 PRs/7d | sleeve skipped | [ ] |
| global rate-limit | system PRs ≥8/7d | run aborts | [ ] |
| cooling 14d | sleeve had a PR in last 14d | sleeve skipped | [ ] |
| cost-cap | Modal projected > $10/h or $75/night | dispatcher refuses | [ ] |

Charles signs: [ ]

---

## 6. Risk Parameters — Locked Before Live

- [ ] **NAV-stop:** intraday NAV drawdown trigger at -2.5% from open → flatten + halt for 24h.
- [ ] **Daily-loss-stop:** end-of-day NAV at -3% from open → flatten + halt for 24h, escalation page.
- [ ] **Gross-leverage cap:** ≤ 1.0x at $6K starting capital; locked.
- [ ] **Per-sleeve allocation cap:** Sleeve A 25% / others per `docs/locked_constants.md`.
- [ ] **Per-name hard cap:** $150 (Sleeve A) / $300 (Sleeves B4, QB) / per-sleeve as locked.
- [ ] **Per-day risk cap:** 2% bankroll, locked.
- [ ] **Sizing tier:** quarter-Kelly initial; Half-Kelly upgrade requires 250+ trades + Sharpe>1.5 + DD<15%.
- [ ] **Full-Kelly:** permanently forbidden.
- [ ] All values committed to `docs/locked_constants.md`.
- [ ] Risk Agent kill-switch drill: manual flatten-all + automatic 2.5% intraday DD trip both exercised in staging.

Charles signs: [ ]

---

## 7. Compliance

- [ ] PDT awareness — round-trip count tracked daily in cockpit; alert when 4-trade rolling threshold approached.
- [ ] Wash-sale tracking — per-name 30-day lookback in cockpit ledger; closing legs flagged.
- [ ] Options tier verification with broker — naked-short calls for Sleeves D/I39/I78 require specific tier (Tier 4 / Spreads + Naked); confirm with IBKR account services.
- [ ] No prohibited names — internal trade-restriction list (if any) published; agents check against it pre-submit.
- [ ] Tax-lot accounting policy locked (FIFO unless overridden).
- [ ] 1099 / annual-report mechanism confirmed with broker.

Charles signs: [ ]

---

## 8. Backup & Recovery

- [ ] DynamoDB Point-In-Time Recovery enabled on every state table.
- [ ] S3 versioning enabled on `optionsr-research-artifacts` and `optionsr-tf-state`.
- [ ] AWS Backup vault configured for ECS task definitions and ECR images (or git-immutable replacement plan).
- [ ] Mac rollback path: documented in `docs/phase3_aws_runbook.md`; tested by reverting prod terraform plan and re-applying without data loss.
- [ ] Backup IB Gateway plan documented (alternate AZ, manual cutover steps).
- [ ] Cold-start runbook from zero: `docs/phase3_aws_runbook.md` §cold-start.

Charles signs: [ ]

---

## 9. Manual Override — Charles Flatten in <60 Seconds

The most important Phase-4 capability:

- [ ] Cockpit kill-switch button visible on every view.
- [ ] One click → confirmation modal → second click → flatten-all submitted to broker.
- [ ] End-to-end timing: from button-click to all positions reported flat by IBKR ≤ 60 seconds.
- [ ] Tested under realistic load (≥5 paper positions across ≥3 sleeves).
- [ ] If broker is unreachable: cockpit shows red banner + Slack alert; manual TWS GUI fallback documented.
- [ ] Kill-switch state persisted in DDB; subsequent agent ticks honour the halt for ≥24h or until Charles clears.

Charles signs: [ ]

---

## 10. Final Cross-Cutting

- [ ] Audit Finding #1 (port hardcode) closed and merged.
- [ ] Pre-cutover checklist from Roadmap v3 §4.1 complete.
- [ ] Phase 1 Sleeve A E2E paper trade signed off (Wave A).
- [ ] Phase 3 cutover signed (post-canary, ≥7 days clean).
- [ ] Phase 4 capital deployment authorisation signed by Charles for week 0.
- [ ] First trading day plan: only Sleeve A live; 1 contract max; 8th-Kelly sizing.
- [ ] Daily Cockpit / Slack ack discipline confirmed for first 30 days.

Charles signs: [ ]

---

## 11. Hard Stop

If any of §1–§10 is not signed, **Phase 4 cannot start.** No live capital, no live broker connection, no exception. Restart this checklist.

---

## 12. Sign-Off Roll-Up

| Section | Owner | Signed |
|---------|-------|--------|
| 1 — Sleeve admissibility | Charles | [ ] |
| 2 — IBKR live account | Charles | [ ] |
| 3 — AWS prod substrate | Charles + maintainer | [ ] |
| 4 — Cockpit writes flag | Charles | [ ] |
| 5 — Hypothesis kill-switch load-test | Charles + maintainer | [ ] |
| 6 — Risk parameters locked | Charles | [ ] |
| 7 — Compliance | Charles | [ ] |
| 8 — Backup & recovery | Charles + maintainer | [ ] |
| 9 — Manual override <60s | Charles | [ ] |
| 10 — Final cross-cutting | Charles | [ ] |
| **Phase 4 launch authorised** | **Charles** | **[ ]** |
