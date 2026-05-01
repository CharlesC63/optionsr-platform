# OptionsR infrastructure

Terraform IaC for AWS ECS Fargate. Decision 5: Terraform.

## Layout

```
infra/
  bootstrap.sh                  one-shot S3 state bucket + DynamoDB lock table
  modules/
    vpc/                        VPC, 2 public + 2 private subnets, NAT, flow logs
    ecs_fargate_service/        cluster, task def, service, ALB target group, log group
    rds_postgres/               db.t4g.micro for dev
    elasticache_redis/          cache.t4g.micro for dev
    secrets/                    Secrets Manager
    observability/              Prometheus + Grafana + Loki on ECS
  environments/
    dev/                        wires modules for dev
    staging/                    sketch only
    prod/                       sketch only
```

## First-time setup

```bash
# 1. Create state bucket and lock table (chicken-and-egg).
bash infra/bootstrap.sh

# 2. Initialize the dev environment.
cd infra/environments/dev
terraform init
terraform plan
terraform apply
```

CI runs ``terraform fmt -check -recursive`` and ``terraform validate``
(backend disabled) on every PR. Apply only happens via the
``deploy-dev.yml`` workflow with manual dispatch or push to ``main``.
