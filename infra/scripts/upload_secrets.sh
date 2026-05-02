#!/usr/bin/env bash
# upload_secrets.sh — interactive: prompts Charles for each secret value
# and pushes to AWS Secrets Manager via aws secretsmanager put-secret-value.
#
# Called by: infra/bootstrap.sh (Step 11)
# Can also be run standalone: bash infra/scripts/upload_secrets.sh
#
# Lock 14 / Lock 16: 7 required secrets. Actual values NEVER written to disk or repo.

set -euo pipefail

REGION="${AWS_DEFAULT_REGION:-us-east-1}"

CYAN='\033[0;36m'
GREEN='\033[0;32m'
YELLOW='\033[1;33m'
RED='\033[0;31m'
NC='\033[0m'

info()  { echo -e "${CYAN}[upload_secrets]${NC} $*"; }
ok()    { echo -e "${GREEN}[upload_secrets]${NC} OK: $*"; }
warn()  { echo -e "${YELLOW}[upload_secrets]${NC} WARN: $*"; }
error() { echo -e "${RED}[upload_secrets]${NC} ERROR: $*" >&2; }

push_secret() {
  local secret_name="$1"
  local prompt_text="$2"
  local is_optional="${3:-false}"
  local multiline="${4:-false}"

  echo ""
  info "Secret: ${secret_name}"
  echo -e "  ${prompt_text}"

  if [[ "${multiline}" == "true" ]]; then
    echo "  (Paste JSON/multiline value. Enter a line containing only '.' to finish.)"
    local value=""
    while IFS= read -r line; do
      [[ "${line}" == "." ]] && break
      value+="${line}"$'\n'
    done
    value="${value%$'\n'}"  # trim trailing newline
  else
    echo -n "  Value: "
    read -r -s value
    echo ""  # newline after silent input
  fi

  if [[ -z "${value}" ]]; then
    if [[ "${is_optional}" == "true" ]]; then
      warn "Skipped (optional). You can upload later: aws secretsmanager put-secret-value --secret-id '${secret_name}' --secret-string '<value>' --region ${REGION}"
      return 0
    else
      error "Required secret '${secret_name}' not provided."
      return 1
    fi
  fi

  aws secretsmanager put-secret-value \
    --secret-id "${secret_name}" \
    --secret-string "${value}" \
    --region "${REGION}" \
    --output text \
    --query VersionId > /dev/null

  ok "${secret_name} updated in Secrets Manager."
}

###############################################################################
# Main
###############################################################################

echo ""
echo "=== OptionsR Secrets Upload ==="
echo "Pushing 7 secrets to AWS Secrets Manager (region: ${REGION})."
echo "Values are NEVER written to disk or the terminal history."
echo ""

# Secret 1: TOS account
push_secret \
  "optionsr/tos/account" \
  "ThinkorSwim (TOS) account number.\n  Find it: thinkorswim.com → My Account → Account Number"

# Secret 2: GitHub deploy key
push_secret \
  "optionsr/github/deploy_key" \
  "GitHub SSH private deploy key (read-only access to optionsr-platform repo).\n  Generate: ssh-keygen -t ed25519 -f ~/.ssh/optionsr_deploy_key -N ''\n  Add public key to GitHub: repo → Settings → Deploy keys → Add\n  Paste private key below. End with a line containing only '.'" \
  "false" \
  "true"

# Secret 3: Massive API key
push_secret \
  "optionsr/massive/api_key" \
  "Massive.com API key.\n  IMPORTANT: Do NOT paste yPk28deowFU62QvUVyKSDJXsZr4xkj94 — it was exposed.\n  Generate a new key at: massive.com → Dashboard → API Keys"

# Secret 4: Unusual Whales API key
push_secret \
  "optionsr/unusual_whales/api_key" \
  "Unusual Whales API key.\n  Find it: unusualwhales.com → Account → API Keys"

# Secret 5: IBKR credentials
push_secret \
  "optionsr/ibkr/credentials" \
  "IBKR credentials as JSON. Paste the JSON object on one line:\n  {\"username\": \"YOUR_IBKR_USER\", \"password\": \"YOUR_IBKR_PASS\", \"account_id\": \"YOUR_ACCOUNT\"}\n  Paper port=4002; live port=4001. Can be deferred until Wave 3 agents are ready." \
  "true"

# Bonus: Grafana admin password (used by docker-compose)
push_secret \
  "optionsr/grafana/admin_password" \
  "Grafana admin password. Choose a strong password (min 16 chars).\n  This will be used by docker-compose on the EC2 box." \
  "false"

# Bonus: Postgres password (used by docker-compose)
push_secret \
  "optionsr/postgres/password" \
  "Postgres password for the 'optionsr' database user.\n  Choose a strong password (min 16 chars). This is used by all 7 agents." \
  "false"

echo ""
ok "All secrets uploaded. Verify in AWS Console: Secrets Manager → optionsr/*"
echo ""
echo "Next: Restart the EC2 Docker stack to pick up the new secrets:"
echo "  ssh -i ~/.ssh/OptionsUltra.pem ubuntu@<elastic_ip>"
echo "  cd /opt/optionsr-platform"
echo "  docker compose up -d postgres redis prometheus grafana jaeger"
