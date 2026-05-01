# Prod environment — DEFERRED (Lock 16)

**Status:** Deferred until Phase 6.5 (live trading, all 7 agents, Quality Gate 8 passed).

**Last updated:** 2026-05-01 (Lock 16 alignment by Quant-B)

---

## Why deferred

Per Lock 13 (outside-in build order) and Lock 16 (single EC2 bootstrap),
prod infrastructure is not provisioned until:

1. All 7 agents are passing Quality Gates 1-8 (Master Plan §10).
2. IBKR paper trading Sharpe gate passes for at least 4 weeks.
3. Live capital ($10k seed) is confirmed and funded.
4. Lead Quant has signed off on prod Terraform apply (4-eyes rule, Lock 17).

Prod will differ from dev in the following ways:
- `deletion_protection` on all stateful resources.
- `ssh_allowed_cidr` locked to Charles's static IP — NO exceptions.
- S3 bucket replication to a second region for disaster recovery.
- Multi-AZ if AUM > $50k (Lock 16 reversal: RDS db.t4g.small + ElastiCache replica).
- Separate AWS account or at minimum separate IAM boundary.
- WAF rules in front of any public-facing services.
- `budget_limit_usd` reviewed and updated for prod spend profile.

---

## Prod resurrection path

When ready:
1. Copy `../dev/` into this directory.
2. Apply the hardening list above.
3. Update `backend.tf` to use bucket `optionsr-tfstate-prod` + table `optionsr-tflock-prod`.
4. Write a new lock in `optionsr_logs/decisions/` before applying.
5. Lead Quant + Auditor both sign off before `terraform apply`.

## TODO: current main.tf placeholder

The existing `main.tf` is a provider-only stub. Do not run `terraform apply`
against it — it will create nothing useful.
