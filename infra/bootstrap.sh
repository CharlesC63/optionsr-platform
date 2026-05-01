#!/usr/bin/env bash
# Bootstrap the Terraform remote-state primitives. Run once per AWS account.
#
# Creates:
#   - S3 bucket: optionsr-tfstate-dev (versioned, encrypted, public-access blocked)
#   - DynamoDB table: optionsr-tflock-dev (PAY_PER_REQUEST, LockID hash key)
#
# Idempotent: re-running is safe.
#
# Usage:
#   AWS_REGION=us-east-1 AWS_PROFILE=optionsr-dev bash infra/bootstrap.sh

set -euo pipefail

REGION="${AWS_REGION:-us-east-1}"
BUCKET="${TF_STATE_BUCKET:-optionsr-tfstate-dev}"
TABLE="${TF_LOCK_TABLE:-optionsr-tflock-dev}"

echo "Region: ${REGION}"
echo "Bucket: ${BUCKET}"
echo "Table:  ${TABLE}"

if ! command -v aws >/dev/null 2>&1; then
  echo "aws CLI not found. Install it before running this script." >&2
  exit 1
fi

# 1. S3 bucket
if aws s3api head-bucket --bucket "${BUCKET}" --region "${REGION}" 2>/dev/null; then
  echo "Bucket ${BUCKET} already exists. Skipping creation."
else
  echo "Creating bucket ${BUCKET}..."
  if [[ "${REGION}" == "us-east-1" ]]; then
    aws s3api create-bucket --bucket "${BUCKET}" --region "${REGION}"
  else
    aws s3api create-bucket --bucket "${BUCKET}" --region "${REGION}" \
      --create-bucket-configuration LocationConstraint="${REGION}"
  fi
fi

aws s3api put-bucket-versioning \
  --bucket "${BUCKET}" \
  --versioning-configuration Status=Enabled \
  --region "${REGION}"

aws s3api put-bucket-encryption \
  --bucket "${BUCKET}" \
  --server-side-encryption-configuration '{
    "Rules": [{"ApplyServerSideEncryptionByDefault": {"SSEAlgorithm": "AES256"}}]
  }' \
  --region "${REGION}"

aws s3api put-public-access-block \
  --bucket "${BUCKET}" \
  --public-access-block-configuration \
      BlockPublicAcls=true,IgnorePublicAcls=true,BlockPublicPolicy=true,RestrictPublicBuckets=true \
  --region "${REGION}"

# 2. DynamoDB lock table
if aws dynamodb describe-table --table-name "${TABLE}" --region "${REGION}" >/dev/null 2>&1; then
  echo "Table ${TABLE} already exists. Skipping creation."
else
  echo "Creating DynamoDB table ${TABLE}..."
  aws dynamodb create-table \
    --table-name "${TABLE}" \
    --attribute-definitions AttributeName=LockID,AttributeType=S \
    --key-schema AttributeName=LockID,KeyType=HASH \
    --billing-mode PAY_PER_REQUEST \
    --region "${REGION}"
  aws dynamodb wait table-exists --table-name "${TABLE}" --region "${REGION}"
fi

echo "Bootstrap complete. Next: cd infra/environments/dev && terraform init"
