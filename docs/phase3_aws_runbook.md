# Phase 3 AWS Cutover — Deployment Runbook

This runbook stands up the production runtime substrate for OptionsR live
agents. It deliberately stops short of any live-capital path: IBKR remains
on the paper account through the entire Phase 3 cutover. Phase 4 is a
separate ticket.

## 0. Prerequisites

| Requirement | Notes |
|-------------|-------|
| AWS profile `optionsr` configured locally | `aws --profile optionsr sts get-caller-identity` returns account `569016464204` |
| Terraform `>= 1.6` | `terraform version` |
| Docker 24+ with buildx | `docker buildx version` — needed for ARM64 cross-builds |
| Existing VPC `vpc-07fc6663b3154974a` with two private + two public subnets | Discover with `aws --profile optionsr ec2 describe-subnets --filters Name=vpc-id,Values=vpc-07fc6663b3154974a` |
| Pre-cutover gates from roadmap §4.1 closed | Sleeve A paper-validated, reconciliation clean 14 days, kill switch drilled |

## 1. Bootstrap the state backend

The remote state bucket and DynamoDB lock table live inside the same prod
environment as a guarded resource set.

```sh
cd infra/environments/prod
cp terraform.tfvars.example terraform.tfvars
# Fill in vpc_cidr, private_subnet_ids, public_subnet_ids.

# First-time only: comment out backend.tf and flip bootstrap_state_backend.
# (sed step shown for reference — apply the edit by hand if you prefer.)
sed -i.bak 's/^terraform {/# terraform {/' backend.tf

terraform init
terraform apply \
  -var bootstrap_state_backend=true \
  -target=aws_s3_bucket.tf_state \
  -target=aws_s3_bucket_versioning.tf_state \
  -target=aws_s3_bucket_server_side_encryption_configuration.tf_state \
  -target=aws_s3_bucket_public_access_block.tf_state \
  -target=aws_dynamodb_table.tf_state_lock
```

Then re-enable the backend block, migrate state, and flip the bootstrap
flag back off:

```sh
mv backend.tf.bak backend.tf
terraform init -migrate-state
# In terraform.tfvars: bootstrap_state_backend = false
```

If the `optionsr-tf-state-569016464204` bucket already exists from a prior
wave, leave `bootstrap_state_backend = false` from the start and skip
straight to `terraform init`.

## 2. Plan capture

```sh
terraform plan -out tfplan.bin
terraform show -no-color tfplan.bin > tfplan.txt
```

Review `tfplan.txt`. Resource count target: ~70 resources. Charles signs
off on the plan before any apply.

## 3. Phased apply

Apply order matters because the IB Gateway needs the secret ARNs at boot
and the ECS task definitions need the IB Gateway private IP.

```sh
# 3.1 Network — SGs and VPC endpoints
terraform apply -target=module.network

# 3.2 Secrets — empty shells, seeded manually below
terraform apply -target=module.secrets

# 3.3 Seed paper IBKR creds BEFORE IB Gateway boots
aws --profile optionsr secretsmanager put-secret-value \
  --secret-id optionsr/prod/ibkr/username --secret-string "$IBKR_PAPER_USERNAME"
aws --profile optionsr secretsmanager put-secret-value \
  --secret-id optionsr/prod/ibkr/password --secret-string "$IBKR_PAPER_PASSWORD"
aws --profile optionsr secretsmanager put-secret-value \
  --secret-id optionsr/prod/thetadata/token --secret-string "$THETADATA_TOKEN"
aws --profile optionsr secretsmanager put-secret-value \
  --secret-id optionsr/prod/modal/token_id --secret-string "$MODAL_TOKEN_ID"
aws --profile optionsr secretsmanager put-secret-value \
  --secret-id optionsr/prod/modal/token_secret --secret-string "$MODAL_TOKEN_SECRET"

# 3.4 State store — DynamoDB tables
terraform apply -target=module.state_store

# 3.5 IB Gateway — boots and pulls creds from Secrets Manager via instance role
terraform apply -target=module.ib_gateway

# 3.6 ECS Fargate — cluster, task defs, IAM
terraform apply -target=module.ecs_fargate

# 3.7 Observability — dashboards, alarms, SNS topic
terraform apply -target=module.observability

# Final consolidating apply (confirms no drift)
terraform apply
```

## 4. IB Gateway first-login verification

The user-data script auto-installs IB Gateway + IBController and starts
the systemd unit. To verify a clean headless paper login:

```sh
# Open a Session Manager shell (no SSH keys needed)
aws --profile optionsr ssm start-session --target $(terraform output -raw ib_gateway_instance_id)

# On the host:
sudo systemctl status ibgateway.service
sudo tail -200 /var/log/ibgateway.log

# Look for the IBC banner "API server listening on port 4002" and a
# successful paper login.
```

If IBC reports a login failure, double-check the seeded values in Secrets
Manager — typos in the password are the typical cause.

## 5. ECS service registration + first task launch

Service registration is intentionally NOT terraformed — the first launch
is manual so we can supervise. Use one-shot tasks:

```sh
CLUSTER=$(terraform output -raw ecs_cluster_name)
SUBNETS=$(terraform output -json | jq -r '.ecs_tasks_sg_id.value')  # adjust for your shell

aws --profile optionsr ecs run-task \
  --cluster "$CLUSTER" \
  --launch-type FARGATE \
  --task-definition optionsr-prod-execution \
  --network-configuration "awsvpcConfiguration={subnets=[<private-subnet-1>,<private-subnet-2>],securityGroups=[<ecs_tasks_sg_id>],assignPublicIp=DISABLED}"
```

Once each agent's smoke task is green, register a long-running ECS service
per agent (separate change — outside this terraform wave to keep blast
radius small).

## 6. Smoke test plan

| Agent       | Smoke check                                                                 |
|-------------|-----------------------------------------------------------------------------|
| scanner     | `--dry-run` flag produces a candidate set in `/optionsr/prod/scanner` logs  |
| execution   | Container connects to `IBKR_HOST:4002`, logs `IBKR ready` from `IBKRBroker` |
| risk        | NAV pull from IB account succeeds (read via execution's pipe)               |
| hypothesis  | Stub run writes a row to `optionsr-hypothesis-runs`                         |

Each smoke run should complete inside 5 minutes. Failures stop the cutover.

## 7. Rollback procedure

In strict reverse order, exactly mirroring the apply phasing:

```sh
# 7.1 Drain ECS
aws --profile optionsr ecs list-services --cluster optionsr-prod \
  | jq -r '.serviceArns[]' \
  | xargs -I{} aws --profile optionsr ecs update-service --cluster optionsr-prod --service {} --desired-count 0

terraform destroy -target=module.observability
terraform destroy -target=module.ecs_fargate

# 7.2 Stop IB Gateway
aws --profile optionsr ec2 stop-instances --instance-ids $(terraform output -raw ib_gateway_instance_id)
terraform destroy -target=module.ib_gateway

# 7.3 State store + secrets
terraform destroy -target=module.state_store
terraform destroy -target=module.secrets

# 7.4 Network last (other modules depend on its SGs)
terraform destroy -target=module.network
```

The Mac stack remains the tested fallback for at least 30 days post-cutover
(roadmap §4.8).

## 8. Phase 4 boundary — DO NOT CROSS HERE

This runbook stops at a healthy paper substrate. The following are
explicitly out of scope and gated on Phase 4 sign-off:

- live IBKR credentials
- `optionsr/prod/ibkr/live/*` secret shells
- `IBKR_TRADING_MODE=live` override on the execution task
- port 4001 ingress on the IB Gateway SG
- live capital deploy per roadmap §5

## 9. Manual seeding checklist

- [ ] `optionsr/prod/ibkr/username` (paper)
- [ ] `optionsr/prod/ibkr/password` (paper)
- [ ] `optionsr/prod/thetadata/token`
- [ ] `optionsr/prod/modal/token_id`
- [ ] `optionsr/prod/modal/token_secret`
- [ ] SNS email subscriber confirmed (check inbox)
