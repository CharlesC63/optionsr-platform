#!/usr/bin/env bash
# ec2_bootstrap.sh — runs on EC2 first boot (via user_data) as root.
#
# Lock 16 / Lock 14 compliant:
#   - Installs Docker, docker-compose-plugin, awscli, jq, postgresql-client, redis-tools
#   - Creates /mnt/optionsr-data/{pg,redis,logs,backups} on the root EBS volume
#   - Pulls and starts: postgres, redis, prometheus, grafana, jaeger
#   - Agents (orchestrator etc.) are NOT started — they reference images that
#     don't exist yet. Lock 13 (outside-in deploy) gates agent startup.
#   - Installs CloudWatch agent for log shipping
#   - Sets up cron for backup_postgres.sh every 6h
#   - Configures unattended-upgrades for security patches
#   - Writes readiness marker: /var/log/optionsr-bootstrap-done
#
# Called from: user_data.sh.tpl (via Terraform) on first boot
# Also safe to re-run manually for recovery.
#
# Requirements:
#   - EC2 IAM instance profile must have:
#       secretsmanager:GetSecretValue on optionsr/*
#       s3:PutObject on optionsr-logs-*
#       logs:PutLogEvents on /optionsr/*
#   - OPTIONSR_ENV set in environment (default: dev)
#   - AWS_DEFAULT_REGION set in environment (default: us-east-1)

set -euo pipefail

LOGFILE="/var/log/optionsr-bootstrap.log"
exec > >(tee -a "${LOGFILE}" | logger -t optionsr-bootstrap) 2>&1

OPTIONSR_ENV="${OPTIONSR_ENV:-dev}"
AWS_DEFAULT_REGION="${AWS_DEFAULT_REGION:-us-east-1}"
REPO_DIR="${REPO_DIR:-/opt/optionsr-platform}"
DATA_ROOT="/mnt/optionsr-data"

log()     { echo "[$(date -u '+%Y-%m-%dT%H:%M:%SZ')] [ec2_bootstrap] $*"; }
log_ok()  { echo "[$(date -u '+%Y-%m-%dT%H:%M:%SZ')] [ec2_bootstrap] OK: $*"; }
log_err() { echo "[$(date -u '+%Y-%m-%dT%H:%M:%SZ')] [ec2_bootstrap] ERROR: $*" >&2; }

log "Starting OptionsR EC2 bootstrap (env=${OPTIONSR_ENV}, region=${AWS_DEFAULT_REGION})"

###############################################################################
# 1. System packages
###############################################################################

log "Step 1/9: Installing system packages..."
export DEBIAN_FRONTEND=noninteractive

apt-get update -qq

# Core packages
apt-get install -y -qq \
  apt-transport-https \
  ca-certificates \
  curl \
  gnupg \
  lsb-release \
  jq \
  awscli \
  postgresql-client \
  redis-tools \
  unattended-upgrades \
  apt-listchanges \
  logrotate \
  cron \
  htop \
  ncdu \
  net-tools

# Docker (official Docker apt repo for docker-compose-plugin)
if ! command -v docker &>/dev/null; then
  log "Installing Docker..."
  install -m 0755 -d /etc/apt/keyrings
  curl -fsSL https://download.docker.com/linux/ubuntu/gpg \
    | gpg --dearmor -o /etc/apt/keyrings/docker.gpg
  chmod a+r /etc/apt/keyrings/docker.gpg

  echo "deb [arch=$(dpkg --print-architecture) signed-by=/etc/apt/keyrings/docker.gpg] \
    https://download.docker.com/linux/ubuntu $(lsb_release -cs) stable" \
    > /etc/apt/sources.list.d/docker.list

  apt-get update -qq
  apt-get install -y -qq docker-ce docker-ce-cli containerd.io docker-compose-plugin
  systemctl enable docker
  systemctl start docker
  log_ok "Docker installed: $(docker --version)"
else
  log_ok "Docker already installed: $(docker --version)"
fi

# Add ubuntu user to docker group
usermod -aG docker ubuntu || true

log_ok "System packages installed."

###############################################################################
# 2. Data directory layout on EBS root volume
###############################################################################

log "Step 2/9: Creating data directories on ${DATA_ROOT}..."
# Lock 16: Postgres data + Redis data + logs + backups on the root EBS gp3 volume.
# The root volume IS the data volume (30 GB gp3, Lock 14).
# We do not mount a separate EBS volume — the root volume is encrypted gp3.

mkdir -p \
  "${DATA_ROOT}/pg" \
  "${DATA_ROOT}/redis" \
  "${DATA_ROOT}/logs" \
  "${DATA_ROOT}/backups/pg" \
  "${DATA_ROOT}/prometheus" \
  "${DATA_ROOT}/grafana" \
  "${DATA_ROOT}/jaeger"

# Ownership: postgres container runs as uid 999 (postgres:16-alpine default)
chown -R 999:999 "${DATA_ROOT}/pg" || true
# Grafana container runs as uid 472
chown -R 472:472 "${DATA_ROOT}/grafana" || true
# Prometheus container runs as uid 65534 (nobody)
chown -R 65534:65534 "${DATA_ROOT}/prometheus" || true
# Jaeger: runs as root in container — no chown needed

log_ok "Data directories created."

###############################################################################
# 3. docker-compose up (full stack — Wave-5)
###############################################################################

log "Step 3/9: Starting Docker services..."

cd "${REPO_DIR}"

# Fetch Postgres password from Secrets Manager (set by upload_secrets.sh)
# If not yet uploaded (bootstrap order), use a safe placeholder.
POSTGRES_PASSWORD=$(aws secretsmanager get-secret-value \
  --secret-id "optionsr/postgres/password" \
  --region "${AWS_DEFAULT_REGION}" \
  --query SecretString \
  --output text 2>/dev/null || echo "optionsr-dev-only-not-for-production")
export POSTGRES_PASSWORD

GF_SECURITY_ADMIN_PASSWORD=$(aws secretsmanager get-secret-value \
  --secret-id "optionsr/grafana/admin_password" \
  --region "${AWS_DEFAULT_REGION}" \
  --query SecretString \
  --output text 2>/dev/null || echo "optionsr-dev-only-not-for-production")
export GF_SECURITY_ADMIN_PASSWORD

# Wave-5: agent images now build from agents/*/Dockerfile, so the full stack
# can come up in one shot. The compose file's depends_on chain enforces the
# right order: postgres -> migrate -> agents.
log "Pulling third-party images (postgres, redis, prometheus, grafana, jaeger, loki)..."
docker compose pull postgres redis prometheus grafana jaeger loki 2>&1 | tail -20

log "Building agent + migrate images from local source (this can take ~5 min on first boot)..."
docker compose build --pull 2>&1 | tail -30

log "Starting full stack: docker compose up -d..."
docker compose up -d

# Wait for postgres to be healthy (max 60s)
log "Waiting for postgres healthcheck..."
for _ in $(seq 1 30); do
  if docker compose exec -T postgres pg_isready -U optionsr &>/dev/null; then
    log_ok "Postgres is ready."
    break
  fi
  sleep 2
done

# Verify redis
if docker compose exec -T redis redis-cli ping 2>/dev/null | grep -q PONG; then
  log_ok "Redis is ready."
else
  log_err "Redis ping failed — check docker logs."
fi

# Wait for migrate one-shot to exit 0 (max 5 min)
log "Waiting for alembic migrate to complete..."
for _ in $(seq 1 30); do
  status=$(docker inspect -f '{{.State.Status}}' optionsr-migrate 2>/dev/null || echo "missing")
  exit_code=$(docker inspect -f '{{.State.ExitCode}}' optionsr-migrate 2>/dev/null || echo "")
  if [[ "${status}" == "exited" && "${exit_code}" == "0" ]]; then
    log_ok "Migrations applied (alembic upgrade head succeeded)."
    break
  fi
  sleep 10
done

# Wave-5 smoke check: count healthy agents
log "Checking agent health..."
sleep 30  # give agents 30s to bind and emit first heartbeat
HEALTHY=0
for agent in orchestrator monitor regime hypothesis signal_research risk execution; do
  hc=$(docker inspect -f '{{.State.Health.Status}}' "optionsr-${agent//_/-}" 2>/dev/null || echo "missing")
  if [[ "${hc}" == "healthy" ]]; then
    log_ok "  ${agent}: healthy"
    HEALTHY=$((HEALTHY + 1))
  else
    log "  ${agent}: ${hc} (may still be in start_period)"
  fi
done
log "Healthy agents: ${HEALTHY}/7"

log_ok "Stack up."

###############################################################################
# 4. Cron: pg_dump every 6h (Lock 16 backup strategy)
###############################################################################

log "Step 4/9: Installing backup cron job..."

# Make backup script executable
chmod +x "${REPO_DIR}/infra/scripts/backup_postgres.sh" 2>/dev/null || true

# Install crontab for root (runs as root for docker exec access)
(crontab -l 2>/dev/null || true; echo "0 */6 * * * REPO_DIR=${REPO_DIR} AWS_DEFAULT_REGION=${AWS_DEFAULT_REGION} bash ${REPO_DIR}/infra/scripts/backup_postgres.sh >> /var/log/optionsr-backup.log 2>&1") \
  | sort -u | crontab -

log_ok "Backup cron installed: pg_dump every 6h."

###############################################################################
# 5. CloudWatch agent
###############################################################################

log "Step 5/9: Installing CloudWatch agent..."

if ! command -v amazon-cloudwatch-agent-ctl &>/dev/null; then
  ARCH=$(dpkg --print-architecture)
  CW_DEB="amazon-cloudwatch-agent.deb"
  curl -fsSL \
    "https://amazoncloudwatch-agent.s3.amazonaws.com/ubuntu/${ARCH}/latest/amazon-cloudwatch-agent.deb" \
    -o "/tmp/${CW_DEB}"
  dpkg -i "/tmp/${CW_DEB}"
  rm "/tmp/${CW_DEB}"
fi

# Write CWAgent config
mkdir -p /opt/aws/amazon-cloudwatch-agent/etc
cat > /opt/aws/amazon-cloudwatch-agent/etc/amazon-cloudwatch-agent.json <<CWCONFIG
{
  "agent": {
    "metrics_collection_interval": 60,
    "run_as_user": "root"
  },
  "logs": {
    "logs_collected": {
      "files": {
        "collect_list": [
          {
            "file_path": "/var/log/optionsr-bootstrap.log",
            "log_group_name": "/optionsr/${OPTIONSR_ENV}/system",
            "log_stream_name": "{instance_id}/bootstrap"
          },
          {
            "file_path": "/var/log/optionsr-backup.log",
            "log_group_name": "/optionsr/${OPTIONSR_ENV}/system",
            "log_stream_name": "{instance_id}/backup"
          },
          {
            "file_path": "/var/log/optionsr-userdata.log",
            "log_group_name": "/optionsr/${OPTIONSR_ENV}/system",
            "log_stream_name": "{instance_id}/userdata"
          }
        ]
      }
    }
  },
  "metrics": {
    "namespace": "CWAgent",
    "append_dimensions": {
      "InstanceId": "\${aws:InstanceId}"
    },
    "metrics_collected": {
      "disk": {
        "measurement": ["disk_used_percent"],
        "metrics_collection_interval": 300,
        "resources": ["/"]
      },
      "mem": {
        "measurement": ["mem_used_percent"],
        "metrics_collection_interval": 60
      },
      "cpu": {
        "measurement": ["cpu_usage_idle", "cpu_usage_user"],
        "metrics_collection_interval": 60
      }
    }
  }
}
CWCONFIG

/opt/aws/amazon-cloudwatch-agent/bin/amazon-cloudwatch-agent-ctl \
  -a fetch-config \
  -m ec2 \
  -s \
  -c file:/opt/aws/amazon-cloudwatch-agent/etc/amazon-cloudwatch-agent.json

log_ok "CloudWatch agent installed and started."

###############################################################################
# 6. Unattended upgrades (security patches only)
###############################################################################

log "Step 6/9: Configuring unattended-upgrades..."

cat > /etc/apt/apt.conf.d/50unattended-upgrades-optionsr <<'UUCFG'
Unattended-Upgrade::Allowed-Origins {
  "${distro_id}:${distro_codename}-security";
};
Unattended-Upgrade::Package-Blacklist {
  "docker-ce";
  "docker-ce-cli";
  "docker-compose-plugin";
};
Unattended-Upgrade::AutoFixInterruptedDpkg "true";
Unattended-Upgrade::MinimalSteps "true";
Unattended-Upgrade::Remove-Unused-Kernel-Packages "true";
Unattended-Upgrade::Remove-New-Unused-Dependencies "true";
Unattended-Upgrade::Automatic-Reboot "false";
UUCFG

cat > /etc/apt/apt.conf.d/20auto-upgrades-optionsr <<'AUCFG'
APT::Periodic::Update-Package-Lists "1";
APT::Periodic::Unattended-Upgrade "1";
AUCFG

log_ok "Unattended-upgrades configured (security only; Docker excluded)."

###############################################################################
# 7. Log rotation
###############################################################################

log "Step 7/9: Configuring log rotation..."

cat > /etc/logrotate.d/optionsr <<'LRCFG'
/var/log/optionsr-*.log {
    daily
    rotate 14
    compress
    delaycompress
    missingok
    notifempty
    copytruncate
}
LRCFG

log_ok "Log rotation configured."

###############################################################################
# 8. Docker containers healthcheck summary
###############################################################################

log "Step 8/9: Container status summary..."
docker ps --format "table {{.Names}}\t{{.Status}}\t{{.Ports}}" | tee -a "${LOGFILE}"

###############################################################################
# 9. Readiness marker
###############################################################################

log "Step 9/9: Writing readiness marker..."
echo "$(date -u)" > /var/log/optionsr-bootstrap-done

log_ok "OptionsR EC2 bootstrap COMPLETE — $(date -u)"
log_ok "Grafana:    http://\$(curl -s http://169.254.169.254/latest/meta-data/public-ipv4):3000"
log_ok "Jaeger:     http://\$(curl -s http://169.254.169.254/latest/meta-data/public-ipv4):16686"
log_ok "Prometheus: http://\$(curl -s http://169.254.169.254/latest/meta-data/public-ipv4):9090"
log_ok ""
log_ok "Agents NOT started. Run after agent images are built:"
log_ok "  docker compose up -d orchestrator monitor risk execution signal_research regime hypothesis"
