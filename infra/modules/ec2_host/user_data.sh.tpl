#!/usr/bin/env bash
# user_data — injected by Terraform, runs on EC2 first boot as root.
# This is a thin launcher: it fetches ec2_bootstrap.sh from the repo
# (via the GitHub deploy key stored in Secrets Manager) and executes it.
#
# Environment: ${environment}
# Region:      ${region}
# Repo:        ${github_repo_url}

set -euo pipefail
exec > >(tee /var/log/optionsr-userdata.log | logger -t optionsr-userdata) 2>&1

echo "[user_data] Starting OptionsR EC2 first-boot — $(date -u)"

# 1. Bootstrap apt quietly
export DEBIAN_FRONTEND=noninteractive
apt-get update -qq
apt-get install -y -qq awscli jq git curl

# 2. Fetch GitHub deploy key from Secrets Manager
DEPLOY_KEY=$(aws secretsmanager get-secret-value \
  --secret-id "${github_secret_name}" \
  --region "${region}" \
  --query SecretString \
  --output text)

mkdir -p /root/.ssh
echo "$DEPLOY_KEY" > /root/.ssh/optionsr_deploy_key
chmod 600 /root/.ssh/optionsr_deploy_key
cat >> /root/.ssh/config <<'SSHCFG'
Host github.com
  IdentityFile /root/.ssh/optionsr_deploy_key
  StrictHostKeyChecking no
SSHCFG

# 3. Clone the repo
git clone "${github_repo_url}" /opt/optionsr-platform
cd /opt/optionsr-platform

# 4. Execute ec2_bootstrap.sh
export OPTIONSR_ENV="${environment}"
export AWS_DEFAULT_REGION="${region}"
export S3_LOGS_BUCKET="${s3_logs_bucket}"

bash infra/ec2_bootstrap.sh

echo "[user_data] First-boot complete — $(date -u)"
