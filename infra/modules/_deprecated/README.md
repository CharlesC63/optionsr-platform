# Deprecated Modules — Lock 16 Reversal

**Date deprecated:** 2026-05-01
**Deprecated by:** Quant-B (Lock 16 alignment)
**Approved by:** Lead Quant (pending review of ship memo)

---

## Why these modules are here

These three modules were written before **Lock 16** was ratified. Lock 16
resolves the Lock 14 ↔ Lock 15 conflict by running Postgres 16 and Redis 7
as Docker containers on the same EC2 t3.medium instance, saving ~$85–120/mo
compared to managed services.

| Module | Was provisioning | Monthly cost (dev) | Lock 16 replacement |
|---|---|---|---|
| `rds_postgres/` | RDS db.t4g.micro Postgres 16 | ~$25–30/mo | `postgres:16-alpine` Docker on EC2 |
| `elasticache_redis/` | ElastiCache cache.t4g.micro Redis 7 | ~$15–20/mo | `redis:7-alpine` Docker on EC2 |
| `ecs_fargate_service/` | ECS Fargate tasks + ALB + ECR | ~$50–80/mo (7 agents + 3 services) | `docker compose` on EC2 via `ec2_host` module |

Total pre-Lock-16 monthly estimate: **~$190–260/mo** (dev, single region).
Post-Lock-16 monthly estimate: **~$45–55/mo** (see Lock 14 cost table).

---

## Resurrection path (post-$50k AUM)

When any of the following triggers are met (per Lock 16):
- Live AUM > $50,000
- Sustained write TPS > 200
- Postgres container OOM-kills EC2 host 2× in 30 days

Steps to resurrect:
1. Copy `rds_postgres/` and `elasticache_redis/` back to `../` (or create new modules).
2. Move agents to ECS Fargate using `ecs_fargate_service/`.
3. Update `infra/environments/staging/` and `infra/environments/prod/` to wire
   the resurrected modules.
4. The connection string is the only application-side change:
   update `optionsr/postgres/url` in Secrets Manager to point at the RDS endpoint.
5. Write a new lock document in `optionsr_logs/decisions/` before applying.

---

## Files preserved (not deleted)

All module files are kept verbatim to avoid git history loss and to preserve
the exact configuration for the future resurrection. Do not edit these files.

```
_deprecated/
  README.md                    ← this file
  rds_postgres/
    main.tf                    RDS db.t4g.micro, gp3, Postgres 16.3
    variables.tf
    outputs.tf
  elasticache_redis/
    main.tf                    ElastiCache cache.t4g.micro, Redis 7.1
    variables.tf
    outputs.tf
  ecs_fargate_service/
    main.tf                    ECS cluster + task def + ALB target group
    variables.tf
    outputs.tf
```

## 2026-05-01 Wave-1 board fix — vpc module deprecated

`infra/modules/vpc/` was creating a NAT Gateway ($32.85/mo) that pushed the
stack from ~$50/mo to ~$72-75/mo — over the Lock 14 ceiling. The dev env
now consumes the AWS default VPC via `data.aws_vpc.default`.

**Resurrection path:** restore the module when we need:
1. Multi-AZ private subnets (e.g., RDS for a future $50k+ AUM tier), or
2. Network isolation requirements that the default VPC cannot satisfy.

Before resurrecting, verify the cost delta is acceptable under the then-current
Lock 14 ceiling.
