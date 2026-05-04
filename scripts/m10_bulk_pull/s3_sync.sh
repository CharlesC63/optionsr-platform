#!/usr/bin/env bash
# M10 — nightly S3 sync of ~/optionsr-data/ to the prod bucket.
#
# Idempotent. Excludes _meta/ (DB + logs) so the state file isn't constantly
# overwritten. Logs to ~/optionsr-data/_meta/sync.log with a UTC timestamp
# header so a tail of the log shows full history.

set -euo pipefail

DATA_ROOT="${OPTIONSR_DATA_ROOT:-$HOME/optionsr-data}"
BUCKET="optionsr-thetadata-569016464204-us-east-1"
PROFILE="${AWS_PROFILE:-optionsr}"
REGION="${AWS_REGION:-us-east-1}"
LOG="${DATA_ROOT}/_meta/sync.log"

mkdir -p "${DATA_ROOT}/_meta"

{
  echo "----- $(date -u +"%Y-%m-%dT%H:%M:%SZ") sync start -----"
  aws --profile "${PROFILE}" --region "${REGION}" s3 sync \
      "${DATA_ROOT}/" "s3://${BUCKET}/" \
      --exclude "_meta/*" \
      --storage-class INTELLIGENT_TIERING \
      --no-progress
  echo "----- $(date -u +"%Y-%m-%dT%H:%M:%SZ") sync ok -----"
} >> "${LOG}" 2>&1
