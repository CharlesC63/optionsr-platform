#!/usr/bin/env bash
# backup_postgres.sh — pg_dump + S3 upload.
# Lock 16 backup strategy: RPO=6h, RTO=~15 minutes.
#
# Cron schedule (set by ec2_bootstrap.sh): 0 */6 * * *
#
# Writes dumps to: /mnt/optionsr-data/backups/pg/
# Uploads to:      s3://optionsr-logs-<suffix>/backups/pg/
#
# Naming: optionsr_YYYYMMDD_HHMMSS.dump (pg_dump custom format, compressed)

set -euo pipefail

REPO_DIR="${REPO_DIR:-/opt/optionsr-platform}"
AWS_DEFAULT_REGION="${AWS_DEFAULT_REGION:-us-east-1}"
BACKUP_DIR="/mnt/optionsr-data/backups/pg"
TIMESTAMP=$(date -u '+%Y%m%d_%H%M%S')
DUMP_FILE="${BACKUP_DIR}/optionsr_${TIMESTAMP}.dump"
RETENTION_DAYS=30  # keep 30 days of local dumps (6h × 30d = 120 dumps)

log() { echo "[$(date -u '+%Y-%m-%dT%H:%M:%SZ')] [backup_postgres] $*"; }

log "Starting Postgres backup — ${TIMESTAMP}"

# 1. Resolve S3 bucket (from Terraform outputs or environment)
S3_LOGS_BUCKET="${S3_LOGS_BUCKET:-}"
if [[ -z "${S3_LOGS_BUCKET}" ]]; then
  # Try to read from Terraform outputs
  if command -v terraform &>/dev/null && [[ -d "${REPO_DIR}/infra/environments/dev" ]]; then
    S3_LOGS_BUCKET=$(cd "${REPO_DIR}/infra/environments/dev" && terraform output -raw s3_logs_bucket 2>/dev/null || true)
  fi
fi
if [[ -z "${S3_LOGS_BUCKET}" ]]; then
  log "WARN: S3_LOGS_BUCKET not set — skipping S3 upload. Set via: export S3_LOGS_BUCKET=optionsr-logs-<suffix>"
fi

# 2. Check Postgres container is running
if ! docker ps --filter name=optionsr-postgres --filter status=running --format '{{.Names}}' | grep -q optionsr-postgres; then
  log "ERROR: optionsr-postgres container is not running. Skipping backup."
  exit 1
fi

# 3. Get Postgres password from Secrets Manager
POSTGRES_PASSWORD=$(aws secretsmanager get-secret-value \
  --secret-id "optionsr/postgres/password" \
  --region "${AWS_DEFAULT_REGION}" \
  --query SecretString \
  --output text 2>/dev/null || echo "")

if [[ -z "${POSTGRES_PASSWORD}" ]]; then
  log "WARN: Could not retrieve postgres password from Secrets Manager — using env var."
  POSTGRES_PASSWORD="${POSTGRES_PASSWORD:-optionsr-dev-only-not-for-production}"
fi

# 4. pg_dump into custom format (compressed)
mkdir -p "${BACKUP_DIR}"

log "Running pg_dump → ${DUMP_FILE}"
docker exec optionsr-postgres \
  bash -c "PGPASSWORD='${POSTGRES_PASSWORD}' pg_dump -U optionsr -Fc optionsr" \
  > "${DUMP_FILE}"

DUMP_SIZE=$(du -sh "${DUMP_FILE}" | cut -f1)
log "Dump complete: ${DUMP_FILE} (${DUMP_SIZE})"

# 5. Upload to S3
if [[ -n "${S3_LOGS_BUCKET}" ]]; then
  S3_KEY="backups/pg/optionsr_${TIMESTAMP}.dump"
  log "Uploading to s3://${S3_LOGS_BUCKET}/${S3_KEY}"
  aws s3 cp "${DUMP_FILE}" "s3://${S3_LOGS_BUCKET}/${S3_KEY}" \
    --region "${AWS_DEFAULT_REGION}" \
    --storage-class STANDARD_IA
  log "S3 upload complete."
else
  log "Skipping S3 upload (S3_LOGS_BUCKET not set)."
fi

# 6. Prune local dumps older than RETENTION_DAYS
log "Pruning local dumps older than ${RETENTION_DAYS} days..."
find "${BACKUP_DIR}" -name "optionsr_*.dump" -mtime +${RETENTION_DAYS} -delete
REMAINING=$(find "${BACKUP_DIR}" -name "optionsr_*.dump" | wc -l)
log "Remaining local dumps: ${REMAINING}"

log "Backup complete — $(date -u)"
