# Hypothesis Agent Runbook (Phase 6)

## What it is

Nightly autonomous loop. Every weekday at 02:00 ET (06:00 UTC) AWS Batch
launches `optionsr-hypothesis-nightly` on Fargate Spot ARM64. The job
proposes parameter perturbations for each sleeve, tests them via Modal
sweeps, evaluates against the 8-gate filter + sleeve carve-outs, and
opens **draft** PRs when the evidence is strong enough. Auto-merge is
**OFF**. Charles reviews every PR.

## Flow

```
┌──────────────────┐
│  EventBridge     │  cron(0 6 * * ? *)
│  06:00 UTC daily │
└────────┬─────────┘
         │ submits
         ▼
┌──────────────────┐
│  AWS Batch       │  Fargate Spot, ARM64, 2 vCPU / 4 GB
│  job queue       │
└────────┬─────────┘
         │ runs
         ▼
┌────────────────────────────────────────────────────────────────┐
│  optionsr-hypothesis-nightly container                         │
│                                                                │
│  pre-flight  →  manual pause? VIX>35? → skip if either         │
│  propose     →  bayesian / gap / regime / LLM, dedupe, cap 3   │
│  dispatch    →  Modal sweep per hypothesis under cost cap      │
│  evaluate    →  8-gate + Sharpe uplift ≥10% + OOS/IS ≥ 0.7     │
│  safety      →  allowlist + rate-limits + cooling + blackout   │
│  promote     →  open draft PR, label hypothesis-agent          │
│  audit       →  RunRecord → DynamoDB; sweep df → S3            │
└────────────────────────────────────────────────────────────────┘
```

## Kill switches (ordered, cheapest first)

| Switch | Trigger | Mechanism |
|---|---|---|
| Manual pause | DynamoDB `run_id="PAUSE"` with `paused=true` | Skip whole run |
| VIX blackout | last close > 35 | Skip whole run |
| Earnings blackout | sleeve in `blackout_sleeves` list | Skip per-sleeve |
| Param allowlist | proposed key not in `SLEEVE_MUTABLE_PARAMS` | Reject hypothesis |
| Gate-threshold lock | proposed key in `GATE_THRESHOLD_KEYS` | Reject hypothesis |
| Per-sleeve rate limit | ≥3 PRs in trailing 7d | Reject PR |
| Global rate limit | ≥8 PRs in trailing 7d | Reject PR |
| Cooling period | last PR for this sleeve < 14d ago | Reject PR |
| Cost cap | ≥$10/hypothesis or ≥$75/night | `CostCapExceeded` |

If any unattended state goes wrong, **flip the manual pause first**:

```bash
aws dynamodb put-item \
  --table-name optionsr-hypothesis-runs \
  --item '{
    "run_id":     {"S": "PAUSE"},
    "created_at": {"S": "flag"},
    "paused":     {"BOOL": true},
    "reason":     {"S": "investigation in progress"},
    "updated_at": {"S": "2026-05-02T12:00:00Z"}
  }'
```

To resume:

```bash
aws dynamodb put-item ... '{"paused": {"BOOL": false}, ...}'
```

The next run reads the flag at the start, logs the reason, and exits 0
without proposing or spending a cent.

## Reviewing a PR

Every PR opened by the agent is **draft** and labelled
`hypothesis-agent`. The body contains:

1. Hypothesis (sleeve, source, ID, rationale, risk).
2. Evidence table (new vs current Sharpe, uplift %, OOS/IS, gate pass).
3. Gate failures (if any).
4. Suggested lock diff.
5. Param delta as JSON.
6. Sweep artifact S3 URI — open it in `pandas` if you want the raw fold returns.
7. Reviewer checklist (sleeve carve-out, OOS/IS, no gate-threshold mutation, no earnings overlap).
8. Notes (auto-merge off, Phase 4 paper boundary, kernel disclaimer).

**Spot-check before approving:**

- Re-run the Modal sweep locally with the same fold list and confirm the Sharpe uplift holds within ±2 pp.
- Check `git log` on `libs/optionsr_compute/locks/` for the sleeve — if the last lock change is < 30 days old, prefer to defer.
- Open the Grafana **Sleeve Health** board and confirm the realised metric the gap-strategy targeted is actually still drifting.

If any check fails, comment, **convert to draft** (it's already draft —
just leave a comment), and let the next run propose something else.

## Retiring a sleeve

If a sleeve is permanently retired:

1. Remove its entry from `SLEEVE_MUTABLE_PARAMS` in
   `agents/hypothesis/src/optionsr_hypothesis/safety.py`.
2. The proposer will return zero hypotheses for that sleeve from the next run on.
3. Existing open agent PRs for the sleeve should be **closed**, not merged.

## Cost model

- Spot Fargate (2 vCPU / 4 GB, ARM64) for ~30 minutes: **≈ $0.04/run**.
- Modal sweep budget: **≤ $75/night** enforced by `NightlyBudget`.
- DynamoDB on-demand: trivial (< $1/month).
- S3 artifact storage: trivial (< $1/month).
- Anthropic LLM fallback: **20K tokens/night cap** ⇒ ≈ $0.30/night worst-case.

Expected steady-state: **$40–$75/month** total.

## Synthetic-kernel disclaimer (until Wave J)

The Modal sweep uses the synthetic ATM kernel — option premia are
modelled, not Polygon-resolved. PR evidence reflects strategy logic and
parameter sensitivity but **cannot** be treated as live-money fitness.
Phase 4 paper-trading boundary holds: no PR opened by this agent
touches a live-money path.

When the real-data kernel ships (Wave J), this disclaimer comes out and
PR uplift numbers can be read straight.

## On-call escalation

- **Job failed**: CloudWatch log group `/aws/batch/optionsr-hypothesis-nightly` → look for `nightly run skipped` or stack trace.
- **Too many PRs**: rate-limit guard misfired — check
  `safety.check_rate_limits` against `recent_history` in
  DynamoDB. Worst case, set `paused=true`.
- **Modal cost spike**: dispatcher's `CostCapExceeded` is the first
  line of defence; if exceeded the job logs and skips. If costs are
  still off, lower `NightlyBudget` defaults in
  `optionsr_hypothesis.models`.

## Where to look

| Thing | Place |
|---|---|
| Job logs | CloudWatch `/aws/batch/optionsr-hypothesis-nightly` |
| Audit trail | DynamoDB `optionsr-hypothesis-runs` |
| Sweep artifacts | S3 `s3://optionsr-research-artifacts/hypothesis/<sleeve>/...` |
| Open PRs | GitHub label `hypothesis-agent` |
| Source | `agents/hypothesis/` |
| Infra | `infra/modules/hypothesis_batch/` |
