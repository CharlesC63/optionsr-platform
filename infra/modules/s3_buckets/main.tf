terraform {
  required_version = ">= 1.6.0"
  required_providers {
    aws = {
      source  = "hashicorp/aws"
      version = ">= 5.40"
    }
  }
}

# s3_buckets — Lock 14: three S3 buckets.
#
#   optionsr-data-<suffix>      Parquet files, features, backtest artifacts
#   optionsr-logs-<suffix>      Application + system logs, pg_dump backups
#   optionsr-cemetery-<suffix>  Dead strategies, retired signals, sweep artifacts
#
# Lifecycle rules:
#   - optionsr-logs + optionsr-cemetery: transition to Glacier after 90 days
#   - optionsr-data: no auto-lifecycle (parquet files needed for backtests)
#
# Versioning enabled on all buckets (disaster recovery).

locals {
  tags = merge(
    {
      Project     = "optionsr"
      Environment = var.environment
      Module      = "s3_buckets"
    },
    var.tags,
  )

  # Bucket names must be globally unique — append account-level suffix
  bucket_names = {
    data     = "optionsr-data-${var.bucket_suffix}"
    logs     = "optionsr-logs-${var.bucket_suffix}"
    cemetery = "optionsr-cemetery-${var.bucket_suffix}"
  }
}

# ---------- Buckets ----------

resource "aws_s3_bucket" "this" {
  for_each = local.bucket_names
  bucket   = each.value
  tags     = merge(local.tags, { BucketRole = each.key })
}

# Block all public access on every bucket
resource "aws_s3_bucket_public_access_block" "this" {
  for_each = aws_s3_bucket.this

  bucket                  = each.value.id
  block_public_acls       = true
  block_public_policy     = true
  ignore_public_acls      = true
  restrict_public_buckets = true
}

# Server-side encryption (AES-256)
resource "aws_s3_bucket_server_side_encryption_configuration" "this" {
  for_each = aws_s3_bucket.this
  bucket   = each.value.id

  rule {
    apply_server_side_encryption_by_default {
      sse_algorithm = "AES256"
    }
  }
}

# Versioning on all buckets
resource "aws_s3_bucket_versioning" "this" {
  for_each = aws_s3_bucket.this
  bucket   = each.value.id

  versioning_configuration {
    status = "Enabled"
  }
}

# ---------- Lifecycle: logs bucket (Glacier @90d) ----------

resource "aws_s3_bucket_lifecycle_configuration" "logs" {
  bucket = aws_s3_bucket.this["logs"].id

  rule {
    id     = "glacier-after-90d"
    status = "Enabled"

    transition {
      days          = 90
      storage_class = "GLACIER"
    }

    noncurrent_version_expiration {
      noncurrent_days = 180
    }
  }
}

# ---------- Lifecycle: cemetery bucket (Glacier @90d) ----------

resource "aws_s3_bucket_lifecycle_configuration" "cemetery" {
  bucket = aws_s3_bucket.this["cemetery"].id

  rule {
    id     = "glacier-after-90d"
    status = "Enabled"

    transition {
      days          = 90
      storage_class = "GLACIER"
    }

    noncurrent_version_expiration {
      noncurrent_days = 180
    }
  }
}
