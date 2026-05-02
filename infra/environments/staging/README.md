# Staging environment — DEFERRED (Lock 16)

**Status:** Deferred until Phase 3 (post-$50k AUM or post-paper-trading gate).

**Last updated:** 2026-05-01 (Lock 16 alignment by Quant-B)

---

## Why deferred

Lock 16 established that the entire OptionsR stack (Postgres, Redis, 7 agents,
observability) runs on a single EC2 t3.medium box for the bootstrap phase.
A separate staging environment adds cost (~$50/mo duplicate) and operational
complexity without benefit until the fund has validated its first live sleeve.

The staging environment will be activated when ANY of the following triggers fires:

1. Live AUM > $50,000 (Lock 16 reversal trigger — migrate to RDS + ElastiCache)
2. Paper-trading Sharpe gate passes (Phase 3 gate per Master Plan §8)
3. IBKR live account funded and connected to port 4001

At that point, staging should provision: single EC2 host (same Lock 16 spec)
with paper-trading IBKR credentials (port 4002) and isolated S3 + Secrets.

---

## TODO: when staging is activated

1. Copy `../dev/` files into this directory.
2. Update `backend.tf` to use bucket `optionsr-tfstate-staging` and table `optionsr-tflock-staging`.
3. Update `variables.tf` default environment to `"staging"`.
4. Run `bash ../../bootstrap.sh` with staging credentials.
5. Write a new lock in `optionsr_logs/decisions/` documenting the staging activation.

## TODO: current main.tf placeholder

The existing `main.tf` in this directory is a provider-only stub. Do not run
`terraform apply` against it — it will create nothing useful.
