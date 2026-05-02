# Wave J — End-to-End Smoke Test Plan

**Date:** 2026-05-02
**Scope:** Pre-merge smoke verification for the 17-PR sign-off package.
**Limitation:** This document is plan-only because the open PRs are not yet merged. Each command and its expected output is captured below; actual execution against trunk runs after the merges in `docs/wave_j_merge_order.md` complete. Where commands could be executed against this audit branch (no PRs merged), results are captured verbatim in §8.

---

## 1. Local — pytest

After merge sequence completes:

```
uv run pytest -q agents/ libs/ apps/cockpit/backend/
```

Expected:
- ~2,800 tests passing.
- 2 skipped under `-m live_ibkr` (TWS not running on CI).
- 7 skipped under TOS-CSV parity (fixtures pending Charles).
- 0 failures, 0 errors.

Per-suite expected counts at trunk:
- `libs/optionsr_core` — 185 indicator tests.
- `libs/optionsr_backtest` — ~80 tests.
- `libs/optionsr_compute` — `test_eight_gate.py` (18) + `test_sleeve_d` (35) + `test_sleeve_mr` (48) + `test_sleeve_b4` (~50) + `test_sleeve_a2` (92) + `test_sleeve_qb` (45) + `test_sleeve_i39` (50) + `test_sleeve_i78` (42) + `test_sleeve_0dte` (~93) + `test_spx_intraday_loader` (~10) → ~480.
- `agents/research` — `test_macro_regime_loader` + `test_tail_hedge_effectiveness` + `test_sleeve_m` (62 combined).
- `agents/execution` — 200 unit + 2 integration (skipped without `IBKR_LIVE_TEST=1`).
- `agents/hypothesis` — 115 (Phase 6 nightly loop).
- `apps/cockpit/backend` — 50 backend.
- Frontend (`vitest`) — 23.
- Playwright E2E — 1.

If any failure: stop merge sequence, root-cause, fix on the failing PR, re-merge.

---

## 2. Local — Lint (ruff) and Type-check (mypy strict)

```
uv run ruff check .
uv run mypy --strict --explicit-package-bases libs/ agents/ apps/cockpit/backend/
```

Expected: clean.

Each individual research PR confirmed `mypy --strict` clean on its own scope; the trunk run is the cross-cutting confirmation.

---

## 3. Local — Terraform Validate

```
cd infra/environments/prod && terraform init -backend=false && terraform validate
cd infra/environments/dev  && terraform init -backend=false && terraform validate
cd infra/environments/staging && terraform init -backend=false && terraform validate
for m in infra/modules/*/; do (cd "$m" && terraform init -backend=false && terraform validate); done
```

Expected per environment: `Success! The configuration is valid.`

PR 15 ships 6 modules + prod env (61 resource plan); PR 16 adds `module.cockpit` (13 resources); PR 17 adds `module.hypothesis_batch` (15 resources). Total trunk plan after all three merge: 61 + 13 + 15 = **89 resources**.

`terraform plan` output is captured but **not applied** in Wave J. Charles signs the plan first.

---

## 4. LocalStack — Cockpit Dev Stack

PR 16 ships `apps/cockpit/docker-compose.localstack.yml`. After merge:

```
cd apps/cockpit && docker compose -f docker-compose.localstack.yml up -d
curl -s http://localhost:8000/health | jq .
```

Expected `/health`: `{"status": "ok", "ddb": "ok", "s3": "ok", "cw": "ok"}`.

Then the 7 cockpit views render against mock seed data:
1. `/` (Overview) — total NAV widget, today's PnL, kill-switch banner = green.
2. `/positions` — 0 rows (paper account empty).
3. `/orders` — 0 rows.
4. `/sleeves/A` — Sleeve A detail view with 30-day PnL line.
5. `/hypothesis` — empty audit log placeholder.
6. `/health` — ECS service health checks all green.
7. `/research` — Modal sweep history table (mock seed: 11 fail-closed entries).

Sign-in mock: `/signin` redirects to LocalStack-Cognito stub which immediately bounces back to `/auth/callback?code=mock`. Session cookie is set; user lands on `/`.

Acceptance: every view renders without HTTP 5xx; every API call (`/api/positions`, `/api/orders`, `/api/sleeves`, `/api/hypothesis/audit`, `/api/health`, `/api/research/sweeps`) returns valid JSON.

---

## 5. LocalStack — Hypothesis Agent Dry-Run

PR 17 ships `agents/hypothesis/scripts/run_dry.py` for local kill-switch verification. After merge:

```
cd agents/hypothesis && uv run python scripts/run_dry.py --kill-switch all
```

Expected output: each of the 9 kill-switches fires correctly and aborts the run with the matching `KillSwitch` exception in the audit DDB:

1. `manual-pause` — `paused=true` flag in DDB → run aborts at pre-flight.
2. `vix-ceiling` — VIX index value > 35 → run aborts at pre-flight.
3. `earnings-blackout` — current date inside any blackout window → run aborts.
4. `allowlist` — proposer attempts to perturb an `IMMUTABLE` constant → proposal rejected.
5. `gate-threshold-lock` — proposer attempts to relax a gate floor → proposal rejected.
6. `per-sleeve-rate-limit` — sleeve has ≥3 PRs in last 7 days → proposer skips that sleeve.
7. `global-rate-limit` — system-wide PRs ≥ 8 in last 7 days → run aborts.
8. `cooling-period` — sleeve has had a PR in the last 14 days → proposer skips that sleeve.
9. `cost-cap` — Modal projected cost > $10/h or $75/night → dispatcher refuses.

Each kill-switch must produce a structured `optionsr_hypothesis.safety.KillSwitchEvent` in DDB and a CloudWatch metric increment.

---

## 6. Modal — Synthetic-Kernel Dry-Run

After PR 3 merges:

```
modal run libs/optionsr_compute/scripts/run_smoke.py \
  --sweep-id smoke-2026-05-02 \
  --max-jobs 100
```

Expected: 100 jobs complete in <2 minutes; `s3://optionsr-research-artifacts/smoke/smoke-2026-05-02/` contains:
- `results.parquet` (100 rows, 0 pass synthetic 8-gate).
- `manifest.json` with kernel version, sweep grid, total cost ~$0.10.

If S3 bucket not yet created (Wave G `terraform apply` deferred), the smoke run writes to `/tmp/optionsr-research-artifacts/smoke/smoke-2026-05-02/` instead and the test passes locally.

---

## 7. Trace Replayability

OTEL trace covering: signal generation → decision → sizing → broker submit → fill → reconciliation → cockpit visibility.

After merge:
```
uv run python -m optionsr_backtest.replay --trace-id <id> --emit-otel
```

Expected: trace exported to OTLP collector; cockpit `/api/replay?trace_id=<id>` returns the full chain. Required for Phase 1 Gate 8 sign-off.

---

## 8. Captured Output (this audit branch)

Wave J branches off `main`. Only PR 1 baseline content is on this branch; the 17 PRs are not yet merged. Therefore most pytest / terraform / cockpit commands have no source to run against. The audit branch contains only this `docs/` set, and all proper smoke verification runs after the merge sequence completes.

For completeness, captured directly from this branch:

```
$ git status
On branch feat/wave-j-signoff-package
Untracked files: .claude/ .mcp.json CLAUDE.md docs/

$ ls docs/
locked_constants.md  phase_4_preflight.md  real_kernel_resweep_plan.md
wave_j_conflict_scan.md  wave_j_cost_model.md  wave_j_e2e_smoke.md
wave_j_merge_order.md
```

The repo state pre-merge is intentionally barebones: this audit work is documentation only, no code changes. The full smoke verification runs against post-merge `main`.

---

## 9. Acceptance for Sign-Off

Sign off Wave J only if:
1. ☐ pytest: ≥2,800 passing, 0 failures.
2. ☐ ruff + mypy strict: clean.
3. ☐ terraform validate: clean across 3 envs and 9 modules.
4. ☐ Cockpit dev stack: 7 views render, all API calls 200.
5. ☐ Hypothesis dry-run: 9 kill-switches all fire correctly.
6. ☐ Modal smoke run: 100 jobs land artifacts in S3.
7. ☐ OTEL trace replayability: end-to-end chain visible in cockpit.

If any of the above fails, the failing PR is reverted before continuing the merge sequence.

---

## 10. Sign-Off

| Step | Owner | Signed |
|------|-------|--------|
| pytest pass count confirmed | Maintainer | [ ] |
| Lint + type-check confirmed | Maintainer | [ ] |
| Terraform validate confirmed | Maintainer | [ ] |
| Cockpit dev stack confirmed | Maintainer | [ ] |
| Hypothesis kill-switch dry-run confirmed | Maintainer | [ ] |
| Modal smoke run confirmed | Maintainer | [ ] |
| OTEL replay confirmed | Maintainer | [ ] |
| Charles final sign-off | Charles | [ ] |
