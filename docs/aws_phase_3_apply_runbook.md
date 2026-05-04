# Phase 3 AWS Apply — Companion Runbook (M21)

This is the **operator-side** companion to `docs/phase3_aws_runbook.md`. The
master runbook is the contract. This file is a tight, copy-pasteable apply
checklist for Charles on his Mac, plus the M21 audit trail.

The canonical procedure remains `docs/phase3_aws_runbook.md`. If anything in
this companion conflicts with that file, the master runbook wins.

## M21 status (autonomous side, completed)

| Item | Result |
|---|---|
| PR #15 audit | mergeable, base=`main`, 43 files, all under `infra/`, `agents/*/Dockerfile`, `docs/`, `.gitignore` |
| Terraform validate | `Success! The configuration is valid.` |
| Terraform plan | `Plan: 61 to add, 0 to change, 0 to destroy.` against account `569016464204` |
| Subnets discovered | `subnet-022af0b7674bb6134` (priv-1a), `subnet-07d321a7baf02ab7a` (priv-1b), `subnet-0cd1f8f1d4c49c8b2` (pub-1a), `subnet-0306d6281f316cd96` (pub-1b) |
| VPC CIDR | `10.0.0.0/16` (`vpc-07fc6663b3154974a`) |
| `optionsr-research-artifacts` bucket | exists |
| `optionsr-tf-state-569016464204` bucket | does NOT exist — bootstrap path required |
| fmt drift fix (eefff79) | broker dashboard widget alignment, merged via squash |
| Squash merge SHA | `7513107caf541d40cf42df7637f646f51f69dd0b` |
| Plan output captured | `aws_phase_3_terraform_plan.txt` + `aws_phase_3_terraform_plan_full.txt` (2080 lines) |

Apply was deliberately **not** run from the autonomous M21 step — the standing
PR explicitly states "This PR contains no `terraform apply`. Sign-off on the
plan first; apply runs as a separate, supervised step." The phased apply
also requires interactive secret seeding between modules (IBKR paper
credentials, ThetaData token, Modal tokens) which only Charles holds.

## Pre-apply checklist (Charles, on Mac)

- [ ] `aws --profile optionsr sts get-caller-identity` returns account `569016464204`
- [ ] `terraform version` >= 1.6
- [ ] `git pull origin main` includes `7513107` ("Phase 3 AWS production substrate (#15)")
- [ ] Have IBKR paper username, IBKR paper password, ThetaData token, Modal `token_id`, Modal `token_secret` to hand
- [ ] (Optional) email address you want SNS alerts at — set via `alert_email` tfvar
- [ ] Confirm Mac stack is healthy as the 30-day fallback (roadmap §4.8)

## Step 0 — Author `terraform.tfvars` (gitignored)

```sh
cd infra/environments/prod
cp terraform.tfvars.example terraform.tfvars
```

Edit `terraform.tfvars` to:

```hcl
region      = "us-east-1"
aws_profile = "optionsr"

vpc_id   = "vpc-07fc6663b3154974a"
vpc_cidr = "10.0.0.0/16"

private_subnet_ids = [
  "subnet-022af0b7674bb6134",
  "subnet-07d321a7baf02ab7a",
]
public_subnet_ids = [
  "subnet-0cd1f8f1d4c49c8b2",
  "subnet-0306d6281f316cd96",
]

research_artifacts_bucket_arn = "arn:aws:s3:::optionsr-research-artifacts"

alert_email             = ""        # or your email
ssh_key_name            = ""        # SSM-only by default
bootstrap_state_backend = true      # FIRST APPLY ONLY — flip to false after
```

These IDs are the live discovery from the M21 plan capture; they match the
existing kalshibot4-staging-tagged subnets in the optionsr VPC.

## Step 1 — Bootstrap remote state backend (first apply only)

The S3 state bucket and DynamoDB lock table do not yet exist (verified M21).
Follow `docs/phase3_aws_runbook.md` §1 verbatim:

```sh
cd infra/environments/prod
mv backend.tf backend.tf.disabled    # disable backend block

terraform init
terraform apply \
  -target=aws_s3_bucket.tf_state \
  -target=aws_s3_bucket_versioning.tf_state \
  -target=aws_s3_bucket_server_side_encryption_configuration.tf_state \
  -target=aws_s3_bucket_public_access_block.tf_state \
  -target=aws_dynamodb_table.tf_state_lock

mv backend.tf.disabled backend.tf
terraform init -migrate-state
# In terraform.tfvars: bootstrap_state_backend = false
```

## Step 2 — Plan capture for Charles sign-off

```sh
terraform plan -out tfplan.bin
terraform show -no-color tfplan.bin > tfplan.txt
```

Expected (matches M21 dry-run): `Plan: 61 to add, 0 to change, 0 to destroy.`

If the count diverges from 61, stop and reconcile against
`/home/user/workspace/aws_phase_3_terraform_plan_full.txt` (the plan captured
by M21).

## Step 3 — Phased apply (per master runbook §3)

```sh
# 3.1 Network
terraform apply -target=module.network

# 3.2 Empty secret shells
terraform apply -target=module.secrets

# 3.3 SEED PAPER SECRETS — must be done before IB Gateway boots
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

# 3.4 DynamoDB
terraform apply -target=module.state_store

# 3.5 IB Gateway — boots, IBC pulls creds, headless paper login
terraform apply -target=module.ib_gateway

# 3.6 ECS Fargate
terraform apply -target=module.ecs_fargate

# 3.7 Observability
terraform apply -target=module.observability

# Final consolidating apply (drift check)
terraform apply
```

## Step 4 — Validation (paste output of these into the M22 brief)

```sh
aws --profile optionsr secretsmanager list-secrets \
  --filters Key=name,Values=optionsr/prod \
  --query 'SecretList[].Name' --output table

aws --profile optionsr dynamodb list-tables --region us-east-1 \
  --query 'TableNames[?starts_with(@, `optionsr-`)]' --output table

aws --profile optionsr ecs describe-clusters --clusters optionsr-prod --region us-east-1 \
  --query 'clusters[].{Name:clusterName,Status:status,ActiveServices:activeServicesCount,RunningTasks:runningTasksCount}' \
  --output table

aws --profile optionsr ecs list-task-definition-families --region us-east-1 \
  --query 'families[?starts_with(@, `optionsr-prod-`)]' --output table

aws --profile optionsr ec2 describe-instances --region us-east-1 \
  --filters Name=tag:Project,Values=optionsr Name=tag:Phase,Values=3 Name=instance-state-name,Values=running \
  --query 'Reservations[].Instances[].{Id:InstanceId,Type:InstanceType,IP:PrivateIpAddress,Tags:Tags[?Key==`Name`].Value|[0]}' \
  --output table

aws --profile optionsr cloudwatch list-dashboards --region us-east-1 \
  --query 'DashboardEntries[?starts_with(DashboardName, `optionsr-`)].DashboardName' --output table
```

Then run the master runbook §4 (IB Gateway first-login verification via
SSM Session Manager — no SSH keys needed) and §5 (ECS one-shot smoke
tasks per agent).

## Phase 4 boundary — held

The substrate stops at paper. Live capital additions (port 4001 ingress,
`optionsr/prod/ibkr/live/*` secret shells, `IBKR_TRADING_MODE=live`) are
explicitly out of scope and will be a separate PR.

## Rollback

See `docs/phase3_aws_runbook.md` §7. Reverse-order destroy with explicit
ECS drain first; the Mac stack is the tested fallback for at least 30 days
post-cutover.

## Hand-off to M22 (paper-trade window)

Once Step 4 validation outputs are clean and §5 smoke tasks are green, M22
can register the long-running ECS services per agent (out of this terraform
wave to keep blast radius small) and open the paper-trade window.

The substrate code is implementationally green at HEAD `7513107`. Apply is
the only outstanding step.
