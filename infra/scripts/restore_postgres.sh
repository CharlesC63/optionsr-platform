#!/usr/bin/env bash
# restore_postgres.sh — disaster recovery: restore from pg_dump.
# Lock 16 RTO: ~15 minutes from latest 6h backup.
#
# Usage:
#   bash infra/scripts/restore_postgres.sh                    # restore latest local dump
#   bash infra/scripts/restore_postgres.sh --from-s3          # download latest from S3 then restore
#   bash infra/scripts/restore_postgres.sh --dump /path/file  # restore specific dump file
#
# WARNING: This drops and recreates the optionsr database. All data is replaced.
# Run backup_postgres.sh first if you need to preserve current state.

set -euo pipefail

AWS_DEFAULT_REGION="${AWS_DEFAULT_REGION:-us-east-1}"
BACKUP_DIR="/mnt/optionsr-data/backups/pg"

RED='\033[0;31m'
YELLOW='\033[1;33m'
GREEN='\033[0;32m'
NC='\033[0m'

log()    { echo "[$(date -u '+%Y-%m-%dT%H:%M:%SZ')] [restore_postgres] $*"; }
warn()   { echo -e "[$(date -u '+%Y-%m-%dT%H:%M:%SZ')] ${YELLOW}[restore_postgres] WARN:${NC} $*"; }
error()  { echo -e "[$(date -u '+%Y-%m-%dT%H:%M:%SZ')] ${RED}[restore_postgres] ERROR:${NC} $*" >&2; }
success(){ echo -e "[$(date -u '+%Y-%m-%dT%H:%M:%SZ')] ${GREEN}[restore_postgres] OK:${NC} $*"; }

FROM_S3=false
DUMP_FILE=""

# Parse args
while [[ $# -gt 0 ]]; do
  case "$1" in
    --from-s3)     FROM_S3=true; shift ;;
    --dump)        DUMP_FILE="$2"; shift 2 ;;
    *) error "Unknown argument: $1"; exit 1 ;;
  esac
done

###############################################################################
# 1. Safety prompt
###############################################################################

echo ""
echo -e "${RED}WARNING: This will DROP and RECREATE the optionsr database.${NC}"
echo -e "${RED}         ALL current data will be replaced by the backup.${NC}"
echo ""
echo -n "Type RESTORE to proceed (anything else aborts): "
read -r CONFIRM
if [[ "${CONFIRM}" != "RESTORE" ]]; then
  log "Aborted. No changes made."
  exit 0
fi

###############################################################################
# 2. Resolve dump file
###############################################################################

if [[ "${FROM_S3}" == "true" ]]; then
  S3_LOGS_BUCKET="${S3_LOGS_BUCKET:-}"
  if [[ -z "${S3_LOGS_BUCKET}" ]]; then
    error "S3_LOGS_BUCKET not set. Export it: export S3_LOGS_BUCKET=optionsr-logs-<suffix>"
    exit 1
  fi
  log "Listing S3 backups in s3://${S3_LOGS_BUCKET}/backups/pg/..."
  LATEST_S3=$(aws s3 ls "s3://${S3_LOGS_BUCKET}/backups/pg/" \
    --region "${AWS_DEFAULT_REGION}" \
    | sort | tail -1 | awk '{print $NF}')
  if [[ -z "${LATEST_S3}" ]]; then
    error "No backups found in S3."
    exit 1
  fi
  DUMP_FILE="${BACKUP_DIR}/${LATEST_S3}"
  log "Downloading ${LATEST_S3} from S3..."
  aws s3 cp "s3://${S3_LOGS_BUCKET}/backups/pg/${LATEST_S3}" "${DUMP_FILE}" \
    --region "${AWS_DEFAULT_REGION}"
  success "Downloaded: ${DUMP_FILE}"

elif [[ -z "${DUMP_FILE}" ]]; then
  # Use latest local dump
  DUMP_FILE=$(find "${BACKUP_DIR}" -name "optionsr_*.dump" | sort | tail -1)
  if [[ -z "${DUMP_FILE}" ]]; then
    error "No local dumps found in ${BACKUP_DIR}. Use --from-s3 to download from S3."
    exit 1
  fi
fi

log "Restoring from: ${DUMP_FILE}"
[[ -f "${DUMP_FILE}" ]] || { error "Dump file not found: ${DUMP_FILE}"; exit 1; }

###############################################################################
# 3. Get Postgres password
###############################################################################

POSTGRES_PASSWORD=$(aws secretsmanager get-secret-value \
  --secret-id "optionsr/postgres/password" \
  --region "${AWS_DEFAULT_REGION}" \
  --query SecretString \
  --output text 2>/dev/null || echo "optionsr-dev-only-not-for-production")

###############################################################################
# 4. Check Postgres container
###############################################################################

if ! docker ps --filter name=optionsr-postgres --filter status=running --format '{{.Names}}' | grep -q optionsr-postgres; then
  error "optionsr-postgres container is not running. Start it first: docker compose up -d postgres"
  exit 1
fi

###############################################################################
# 5. Restore
###############################################################################

log "Step 1/3: Stopping agents (to release Postgres connections)..."
docker compose stop orchestrator regime hypothesis signal_research risk execution monitor 2>/dev/null || true

log "Step 2/3: Dropping and recreating database..."
docker exec optionsr-postgres \
  bash -c "PGPASSWORD='${POSTGRES_PASSWORD}' psql -U optionsr -d postgres -c 'DROP DATABASE IF EXISTS optionsr;'"
docker exec optionsr-postgres \
  bash -c "PGPASSWORD='${POSTGRES_PASSWORD}' psql -U optionsr -d postgres -c 'CREATE DATABASE optionsr;'"

log "Step 3/3: Restoring from dump..."
docker exec -i optionsr-postgres \
  bash -c "PGPASSWORD='${POSTGRES_PASSWORD}' pg_restore -U optionsr -d optionsr --no-owner --role=optionsr" \
  < "${DUMP_FILE}"

success "Database restored from ${DUMP_FILE}"
log "Running Alembic migrations to apply any pending schema changes..."
docker compose run --rm orchestrator alembic upgrade head 2>/dev/null || \
  warn "Alembic upgrade skipped (orchestrator image not yet built)."

success "Restore complete. Restart agents:"
echo "  docker compose up -d orchestrator monitor risk execution signal_research regime hypothesis"
