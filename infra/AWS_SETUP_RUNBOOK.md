# OptionsR AWS Setup — 5 Steps (Lock 16: EC2 + Docker Compose)

**Target time:** ~15 minutes wall clock.
**Target cost:** ~$45–50/mo (single EC2 t3.medium + Docker Compose).
**Last updated:** 2026-05-01 by Quant-B.

---

## Prerequisites (one-time)

Before running Step 1:

- [ ] AWS account exists with billing enabled.
- [ ] IAM user `optionsr-deployer` created with **AdministratorAccess** policy.
  *(We will scope this down to least-privilege after the first successful deploy.)*
- [ ] You have your AWS Access Key ID and Secret Access Key for `optionsr-deployer`.
- [ ] Mac with [Homebrew](https://brew.sh) installed.
- [ ] `~/.ssh/OptionsUltra.pem` — your existing EC2 key pair private key.
- [ ] GitHub SSH deploy key for the `optionsr-platform` repo (private key in 1Password).

---

## Step 1 — Install tools (one-time, ~3 minutes)

```bash
brew install awscli terraform jq netcat
```

Verify versions (minimum required):

```bash
aws --version          # aws-cli/2.x.x
terraform --version    # Terraform v1.6+
jq --version           # jq-1.7+
```

---

## Step 2 — Configure AWS credentials (~2 minutes)

```bash
aws configure
# AWS Access Key ID:     <paste your optionsr-deployer access key>
# AWS Secret Access Key: <paste your optionsr-deployer secret key>
# Default region name:   us-east-1
# Default output format: json
```

**Verify:**

```bash
aws sts get-caller-identity
# Expected output: { "Account": "...", "Arn": "arn:aws:iam::...:user/optionsr-deployer" }
```

---

## Step 3 — Import your SSH key pair into AWS (~1 minute)

OptionsUltra.pem must be registered in AWS so Terraform can reference it.
Run this **once**:

```bash
# Generate the public key from your existing private key
ssh-keygen -y -f ~/.ssh/OptionsUltra.pem > ~/.ssh/OptionsUltra.pem.pub

# Import into AWS (us-east-1)
aws ec2 import-key-pair \
  --key-name "OptionsUltra" \
  --public-key-material fileb://~/.ssh/OptionsUltra.pem.pub \
  --region us-east-1
```

Verify:

```bash
aws ec2 describe-key-pairs --key-names OptionsUltra --region us-east-1
# Should show: "KeyPairId": "key-..."
```

---

## Step 4 — Run bootstrap (~8 minutes)

```bash
cd /path/to/optionsr-platform/infra

# Optional but recommended: lock SSH to your IP before apply
export TF_SSH_CIDR="$(curl -s https://checkip.amazonaws.com)/32"
echo "Your IP CIDR: ${TF_SSH_CIDR}"

# Optional: set your email for budget alarm notifications
export TF_ALERT_EMAIL="charles@example.com"

# Set your GitHub SSH URL for ec2 first-boot git clone
export TF_GITHUB_REPO_URL="git@github.com:charles/optionsr-platform.git"

# Run bootstrap
bash bootstrap.sh
```

The script will:
1. Print your AWS account ID and confirm credentials.
2. Run `terraform plan` and show you exactly what will be created.
3. Show the **estimated monthly cost breakdown** (~$45–50/mo).
4. Ask you to type `YES` to apply.
5. Wait for SSH readiness (auto-polls — nothing to do).
6. Verify Docker containers started on the EC2 box.
7. Prompt you for each of the 5 secrets (step 5 below).
8. Print a success banner with your Elastic IP and service URLs.

---

## Step 5 — Paste secret values (~2 minutes)

When prompted, paste each value (no quotes) and press Enter:

| Secret | Where to find it |
|---|---|
| TOS account number | thinkorswim.com → My Account → Account Number |
| GitHub PAT (read-only) | github.com → Settings → Developer Settings → PAT → repo scope |
| Massive API key | massive.com → Dashboard → API Keys |
| Unusual Whales API key | unusualwhales.com → Account → API |
| IBKR credentials | Interactive Brokers account portal → JSON: `{"username":"...", "password":"...", "account_id":"..."}` |

**Important:** secrets are stored in AWS Secrets Manager, never in the repo or on disk.
The old Massive key `yPk28deowFU62QvUVyKSDJXsZr4xkj94` was exposed in a PDF — rotate it before pasting.

---

## Verifying it worked

```bash
# SSH into the box
ssh -i ~/.ssh/OptionsUltra.pem ubuntu@<elastic_ip_from_bootstrap_output>

# Check containers
docker ps
# Should show: postgres, redis, prometheus, grafana, jaeger all "Up"

# Test Postgres
docker exec optionsr-postgres pg_isready -U optionsr
# Output: /var/run/postgresql:5432 - accepting connections

# Test Redis
docker exec optionsr-redis redis-cli ping
# Output: PONG

# Check EBS disk usage
df -h /
# Should show: ~6-8 GB used of 30 GB
```

**Service URLs** (open in browser — substitute your Elastic IP):

| Service | URL | Credentials |
|---|---|---|
| Grafana | `http://<elastic_ip>:3000` | admin / `<grafana_admin_password from Secrets Manager>` |
| Jaeger | `http://<elastic_ip>:16686` | No auth |
| Prometheus | `http://<elastic_ip>:9090` | No auth |

---

## Tearing down

```bash
cd infra/environments/dev
terraform destroy
```

This will:
- Terminate the EC2 instance (EBS data is lost — back up Postgres first).
- Delete the Elastic IP.
- Delete the S3 buckets and their contents.
- Delete Secrets Manager secrets.
- Delete the VPC and all networking.

**Before destroying**, run:

```bash
# Backup Postgres
ssh -i ~/.ssh/OptionsUltra.pem ubuntu@<elastic_ip> \
  "bash /opt/optionsr-platform/infra/scripts/backup_postgres.sh"

# Sync logs to S3
aws s3 sync /mnt/optionsr-data/logs s3://optionsr-logs-<suffix>/final-backup/ --region us-east-1
```

---

## Security TODOs

These are known-open items that MUST be addressed before live trading:

1. **SSH open to 0.0.0.0/0** — set `TF_SSH_CIDR=<your-ip>/32` and re-run `bootstrap.sh`.
2. **IAM AdministratorAccess** on `optionsr-deployer` — scope down after first deploy.
3. **Grafana/Jaeger open to 0.0.0.0/0** — same CIDR as SSH; locks down automatically when SSH does.
4. **No HTTPS on Grafana** — acceptable for single-user access over SSH tunnel; add TLS before sharing with other users.
5. **No IBKR IP allowlist yet** — add the Elastic IP to IBKR's trusted IP list before connecting IB Gateway.

---

## Cost breakdown

| Resource | Spec | Monthly ~$ |
|---|---|---|
| EC2 t3.medium | 2 vCPU, 4 GB, us-east-1 | $30.37 |
| EBS 30 GB gp3 | Root volume, encrypted | $2.40 |
| Elastic IP | Attached (free when running) | $0.00 |
| S3 (3 buckets) | ~10 GB data + lifecycle → Glacier | $2.30 |
| Secrets Manager | 5 secrets | $2.50 |
| CloudWatch | Logs + alarms + budget | $3.00 |
| Data transfer | Egress ~5 GB/mo | $0.45 |
| NAT Gateway | VPC module, 1 AZ | $4.50 |
| **Total** | | **~$45–55/mo** |

Postgres-in-Docker: **$0 incremental** (saves ~$25–30/mo vs. RDS db.t4g.micro).
Redis-in-Docker: **$0 incremental** (saves ~$15–20/mo vs. ElastiCache cache.t4g.micro).

---

## Open questions for Charles to answer at deploy time

1. **Your static home IP** — needed to lock SSH (currently 0.0.0.0/0). Run `curl -s https://checkip.amazonaws.com`.
2. **GitHub repo URL** — is the repo `git@github.com:charles/optionsr-platform.git`? Set `TF_GITHUB_REPO_URL`.
3. **GitHub deploy key** — generate an SSH key pair with read-only access to the repo, upload public key to GitHub, paste private key when `upload_secrets.sh` prompts for `optionsr/github/deploy_key`.
4. **Grafana admin password** — set a strong password when prompted. Store it in 1Password.
5. **Alert email** — set `TF_ALERT_EMAIL` to receive $40 warn / $50 critical budget alerts.
6. **IBKR account ID + credentials** — needed for Execution Agent (Wave 3). Can be deferred until agents are built.
7. **Massive API key rotation** — the old key `yPk28deowFU62QvUVyKSDJXsZr4xkj94` was exposed. Generate a new one before pasting.
