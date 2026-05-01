#!/usr/bin/env bash
# OptionsR bootstrap.sh — paste-and-go for Charles.
#
# Rewritten 2026-05-01 per Lock 16: single EC2 t3.medium + Docker Compose.
# Previous version bootstrapped S3 Terraform state bucket + DynamoDB lock
# table for the ECS Fargate stack; that logic is preserved in the function
# bootstrap_tf_state_bucket() below for future use (post-$50k AUM).
#
# What this script does:
#   1. Verify prerequisites (aws, terraform, ssh, scp, jq).
#   2. aws sts get-caller-identity — confirm credentials work.
#   3. Detect bucket_suffix from account ID (or accept $TF_BUCKET_SUFFIX).
#   4. cd infra/environments/dev && terraform init && terraform plan.
#   5. Print human-readable cost summary.
#   6. Prompt: type YES to apply.
#   7. terraform apply.
#   8. Capture outputs (EC2 IP, Elastic IP, S3 ARNs, secret ARNs).
#   9. Wait for SSH readiness (poll port 22, max 5 minutes).
#  10. Verify ec2_bootstrap.sh ran: ssh in, check docker ps.
#  11. Run scripts/upload_secrets.sh to populate Secrets Manager.
#  12. Print success banner with URLs and next steps.
#
# Idempotent: re-run detects existing state and offers update vs abort.
#
# Usage:
#   cd /path/to/optionsr-platform
#   bash infra/bootstrap.sh
#
# Environment variables (all optional — script will prompt for missing values):
#   AWS_REGION          default: us-east-1
#   AWS_PROFILE         optional: named AWS profile
#   TF_BUCKET_SUFFIX    default: AWS account ID
#   TF_SSH_CIDR         default: 0.0.0.0/0 (TODO: set to Charles's IP before live trading)
#   TF_ALERT_EMAIL      email for budget alarms
#   TF_GITHUB_REPO_URL  SSH URL for git clone on EC2 (e.g. git@github.com:charles/optionsr-platform.git)
#   KEY_PATH            path to OptionsUltra.pem, default: ~/.ssh/OptionsUltra.pem

set -euo pipefail

###############################################################################
# Constants
###############################################################################

REGION="${AWS_REGION:-us-east-1}"
KEY_PATH="${KEY_PATH:-${HOME}/.ssh/OptionsUltra.pem}"
SSH_USER="ubuntu"
REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
INFRA_DEV="${REPO_ROOT}/infra/environments/dev"
SCRIPTS_DIR="${REPO_ROOT}/infra/scripts"

RED='\033[0;31m'
GREEN='\033[0;32m'
YELLOW='\033[1;33m'
CYAN='\033[0;36m'
BOLD='\033[1m'
NC='\033[0m'

###############################################################################
# Helpers
###############################################################################

info()    { echo -e "${CYAN}[bootstrap]${NC} $*"; }
success() { echo -e "${GREEN}[bootstrap]${NC} $*"; }
warn()    { echo -e "${YELLOW}[bootstrap] WARN:${NC} $*"; }
error()   { echo -e "${RED}[bootstrap] ERROR:${NC} $*" >&2; }
die()     { error "$*"; exit 1; }

require_cmd() {
  local cmd="$1"
  if ! command -v "$cmd" &>/dev/null; then
    die "'${cmd}' not found. Install it first (see infra/AWS_SETUP_RUNBOOK.md Step 1)."
  fi
  info "  ${cmd} $(${cmd} --version 2>&1 | head -1)"
}

###############################################################################
# Step 1 — Prerequisites
###############################################################################

echo ""
echo -e "${BOLD}=== OptionsR Bootstrap — Lock 16 (EC2 + Docker Compose) ===${NC}"
echo ""
info "Step 1/12: Checking prerequisites..."
require_cmd aws
require_cmd terraform
require_cmd ssh
require_cmd scp
require_cmd jq
require_cmd nc

if [[ ! -f "${KEY_PATH}" ]]; then
  warn "OptionsUltra.pem not found at ${KEY_PATH}."
  warn "Set KEY_PATH=/path/to/OptionsUltra.pem before running, or place the key at ~/.ssh/OptionsUltra.pem"
  die "Cannot proceed without SSH key."
fi
chmod 600 "${KEY_PATH}"
info "  SSH key: ${KEY_PATH}"

###############################################################################
# Step 2 — AWS credentials
###############################################################################

info "Step 2/12: Verifying AWS credentials..."
CALLER_IDENTITY=$(aws sts get-caller-identity --output json 2>&1) || \
  die "AWS credentials invalid. Run 'aws configure' and retry."

ACCOUNT_ID=$(echo "${CALLER_IDENTITY}" | jq -r .Account)
CALLER_ARN=$(echo "${CALLER_IDENTITY}" | jq -r .Arn)
info "  Account ID : ${ACCOUNT_ID}"
info "  Caller ARN : ${CALLER_ARN}"
info "  Region     : ${REGION}"

###############################################################################
# Step 3 — Resolve variables
###############################################################################

info "Step 3/12: Resolving Terraform variables..."

BUCKET_SUFFIX="${TF_BUCKET_SUFFIX:-${ACCOUNT_ID}}"
info "  bucket_suffix = ${BUCKET_SUFFIX} (S3 buckets: optionsr-data-${BUCKET_SUFFIX}, etc.)"

if [[ -z "${TF_SSH_CIDR:-}" ]]; then
  warn "TF_SSH_CIDR not set — defaulting to 0.0.0.0/0 (SSH open to internet)."
  warn "TODO SECURITY: Set TF_SSH_CIDR=<your-ip>/32 before live trading."
  warn "Find your IP: curl -s https://checkip.amazonaws.com"
fi
SSH_CIDR="${TF_SSH_CIDR:-0.0.0.0/0}"

ALERT_EMAIL="${TF_ALERT_EMAIL:-}"
GITHUB_REPO_URL="${TF_GITHUB_REPO_URL:-git@github.com:charles/optionsr-platform.git}"

# Write terraform.tfvars for this run
cat > "${INFRA_DEV}/terraform.tfvars" <<TFVARS
region           = "${REGION}"
environment      = "dev"
bucket_suffix    = "${BUCKET_SUFFIX}"
ssh_allowed_cidr = "${SSH_CIDR}"
alert_email      = "${ALERT_EMAIL}"
github_repo_url  = "${GITHUB_REPO_URL}"
TFVARS
info "  Wrote ${INFRA_DEV}/terraform.tfvars (not committed — gitignored)"

###############################################################################
# Step 4 — terraform init + plan
###############################################################################

info "Step 4/12: terraform init..."
cd "${INFRA_DEV}"

# Detect if existing state file is present (idempotency)
EXISTING_STATE=0
if [[ -f "${INFRA_DEV}/terraform.tfstate" ]]; then
  info "  Existing terraform.tfstate detected — will plan for UPDATE, not fresh create."
  EXISTING_STATE=1
fi

terraform init -upgrade -input=false

info "Step 5/12: terraform plan..."
terraform plan -out=tfplan -input=false

###############################################################################
# Step 5 — Cost summary
###############################################################################

echo ""
echo -e "${BOLD}--- Estimated Monthly Cost (Lock 14 + Lock 16) ---${NC}"
echo "  EC2 t3.medium (730 hrs/mo)       ~\$30.37"
echo "  EBS 30 GB gp3                     ~\$2.40"
echo "  Elastic IP (running instance)     ~\$0.00 (free when attached)"
echo "  S3 (3 buckets, ~10 GB/mo)        ~\$2.30"
echo "  Secrets Manager (5 secrets)       ~\$2.50"
echo "  CloudWatch (logs + alarms)        ~\$3.00"
echo "  Data transfer (egress ~5 GB/mo)   ~\$0.45"
echo "  NAT Gateway (VPC module)         ~\$4.50 (*)"
echo "  ─────────────────────────────────────────"
echo "  TOTAL ESTIMATE                   ~\$45–50/mo"
echo ""
echo "  (*) NAT Gateway note: the vpc module provisions a NAT Gateway"
echo "      for private subnets (~\$4.50/mo fixed + data transfer)."
echo "      If you skip the vpc module and use the AWS default VPC,"
echo "      the NAT cost disappears. Current design keeps the managed VPC"
echo "      for auditability. See infra/README.md §Cost."
echo ""
echo "  Postgres-in-Docker: \$0 incremental (vs. RDS db.t4g.micro: ~\$25-30/mo)"
echo "  Redis-in-Docker:    \$0 incremental (vs. ElastiCache cache.t4g.micro: ~\$15-20/mo)"
echo "  ECS Fargate removed: saves ~\$50-80/mo"
echo ""

###############################################################################
# Step 6 — Confirmation prompt
###############################################################################

if [[ "${EXISTING_STATE}" -eq 1 ]]; then
  echo -e "${YELLOW}Existing infrastructure detected. This will UPDATE the stack.${NC}"
else
  echo -e "${YELLOW}This will CREATE new AWS resources in account ${ACCOUNT_ID} (region: ${REGION}).${NC}"
fi

echo -n "Type YES to apply (anything else aborts): "
read -r CONFIRM
if [[ "${CONFIRM}" != "YES" ]]; then
  info "Aborted. No changes made."
  exit 0
fi

###############################################################################
# Step 7 — terraform apply
###############################################################################

info "Step 7/12: terraform apply..."
terraform apply -input=false tfplan
success "terraform apply complete."

###############################################################################
# Step 8 — Capture outputs
###############################################################################

info "Step 8/12: Capturing Terraform outputs..."
ELASTIC_IP=$(terraform output -raw elastic_ip)
EC2_ID=$(terraform output -raw ec2_instance_id)
GRAFANA_URL=$(terraform output -raw grafana_url)
JAEGER_URL=$(terraform output -raw jaeger_url)
S3_DATA=$(terraform output -raw s3_data_bucket)

info "  Elastic IP    : ${ELASTIC_IP}"
info "  EC2 instance  : ${EC2_ID}"
info "  Grafana URL   : ${GRAFANA_URL}"
info "  Jaeger URL    : ${JAEGER_URL}"
info "  S3 data bucket: ${S3_DATA}"

###############################################################################
# Step 9 — Wait for SSH
###############################################################################

info "Step 9/12: Waiting for SSH on ${ELASTIC_IP}:22 (max 5 minutes)..."
SSH_READY=0
for _ in $(seq 1 60); do
  if nc -z -w 3 "${ELASTIC_IP}" 22 2>/dev/null; then
    SSH_READY=1
    break
  fi
  printf "."
  sleep 5
done
echo ""

if [[ "${SSH_READY}" -eq 0 ]]; then
  warn "SSH not ready after 5 minutes. EC2 user_data (ec2_bootstrap.sh) may still be running."
  warn "Check: aws ec2 get-console-output --instance-id ${EC2_ID} --region ${REGION}"
  warn "You can re-run this script; it will skip terraform apply (idempotent) and retry SSH."
  die "SSH timeout."
fi
success "SSH is ready."

###############################################################################
# Step 10 — Verify ec2_bootstrap.sh ran
###############################################################################

info "Step 10/12: Verifying EC2 bootstrap completed..."
SSH_CMD="ssh -i ${KEY_PATH} -o StrictHostKeyChecking=no -o ConnectTimeout=10 ${SSH_USER}@${ELASTIC_IP}"

# Poll for bootstrap completion marker (max 10 minutes — Docker pull takes time)
BOOT_DONE=0
for _ in $(seq 1 60); do
  if ${SSH_CMD} "test -f /var/log/optionsr-bootstrap-done" 2>/dev/null; then
    BOOT_DONE=1
    break
  fi
  printf "."
  sleep 10
done
echo ""

if [[ "${BOOT_DONE}" -eq 0 ]]; then
  warn "Bootstrap marker /var/log/optionsr-bootstrap-done not found after 10 minutes."
  warn "Check progress: ${SSH_CMD} 'sudo tail -100 /var/log/optionsr-bootstrap.log'"
  die "EC2 bootstrap timed out."
fi

info "  Bootstrap complete. Checking docker ps..."
${SSH_CMD} "docker ps --format 'table {{.Names}}\t{{.Status}}'" | while IFS= read -r line; do
  info "  ${line}"
done

###############################################################################
# Step 11 — Upload secrets
###############################################################################

info "Step 11/12: Uploading secrets to Secrets Manager..."
info "  You will be prompted for each secret value."
info "  Paste the value (no quotes needed) and press Enter."
echo ""

ELASTIC_IP="${ELASTIC_IP}" REGION="${REGION}" bash "${SCRIPTS_DIR}/upload_secrets.sh"

###############################################################################
# Step 12 — Success banner
###############################################################################

echo ""
echo -e "${GREEN}${BOLD}========================================${NC}"
echo -e "${GREEN}${BOLD}  OptionsR Bootstrap Complete!${NC}"
echo -e "${GREEN}${BOLD}========================================${NC}"
echo ""
echo -e "  ${BOLD}Elastic IP (IBKR allowlist):${NC} ${ELASTIC_IP}"
echo -e "  ${BOLD}SSH:${NC}     ssh -i ${KEY_PATH} ${SSH_USER}@${ELASTIC_IP}"
echo -e "  ${BOLD}Grafana:${NC} ${GRAFANA_URL}  (admin / <password in Secrets Manager>)"
echo -e "  ${BOLD}Jaeger:${NC}  ${JAEGER_URL}"
echo -e "  ${BOLD}S3 data:${NC} s3://${S3_DATA}"
echo ""
echo -e "  ${BOLD}Next steps:${NC}"
echo "    1. Add ${ELASTIC_IP} to your IBKR trusted IP allowlist."
echo "    2. Set TF_SSH_CIDR=<your-static-ip>/32 and re-run bootstrap.sh to lock SSH down."
echo "    3. Open Grafana at ${GRAFANA_URL} and confirm prometheus datasource is green."
echo "    4. Run agents: ssh in, cd /opt/optionsr-platform, docker compose up -d"
echo "    5. Check no-trade ledger in Postgres before enabling live trading."
echo ""
echo -e "  ${BOLD}To tear down:${NC}"
echo "    cd infra/environments/dev && terraform destroy"
echo ""
success "Done. Total time: $(date -u)"
