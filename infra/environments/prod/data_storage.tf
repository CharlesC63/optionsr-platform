###############################################################################
# M10 — Bulk historical data storage
#
# S3 bucket for ThetaData option chains and Massive equity / fundamentals
# extracts. Lives in us-east-1 alongside the rest of the prod stack.
#
# Storage class strategy:
#   - All objects land at INTELLIGENT_TIERING via lifecycle rule (1-day delay
#     because INTELLIGENT_TIERING has a 128 KB minimum object size; smaller
#     objects stay in STANDARD which is fine).
#   - Versioning is enabled to protect against an accidental overwrite from a
#     re-run of the bulk pull. Noncurrent versions are deleted after 90 days
#     to bound storage cost.
#
# Access pattern: written nightly from the operator's Mac via `aws s3 sync`,
# read by ECS tasks (research / backtest) and Modal jobs.
###############################################################################

locals {
  thetadata_bucket_name = "optionsr-thetadata-569016464204-us-east-1"
}

resource "aws_s3_bucket" "thetadata" {
  bucket = local.thetadata_bucket_name

  tags = {
    Project = "optionsr"
    Env     = "prod"
    Purpose = "historical-options-and-equities"
    Owner   = "data-platform"
  }
}

resource "aws_s3_bucket_server_side_encryption_configuration" "thetadata" {
  bucket = aws_s3_bucket.thetadata.id

  rule {
    apply_server_side_encryption_by_default {
      sse_algorithm = "AES256"
    }
    bucket_key_enabled = true
  }
}

resource "aws_s3_bucket_versioning" "thetadata" {
  bucket = aws_s3_bucket.thetadata.id

  versioning_configuration {
    status = "Enabled"
  }
}

resource "aws_s3_bucket_public_access_block" "thetadata" {
  bucket                  = aws_s3_bucket.thetadata.id
  block_public_acls       = true
  block_public_policy     = true
  ignore_public_acls      = true
  restrict_public_buckets = true
}

resource "aws_s3_bucket_lifecycle_configuration" "thetadata" {
  bucket = aws_s3_bucket.thetadata.id

  rule {
    id     = "transition-to-intelligent-tiering"
    status = "Enabled"

    filter {}

    transition {
      days          = 1
      storage_class = "INTELLIGENT_TIERING"
    }

    noncurrent_version_expiration {
      noncurrent_days = 90
    }

    abort_incomplete_multipart_upload {
      days_after_initiation = 7
    }
  }

  depends_on = [aws_s3_bucket_versioning.thetadata]
}

resource "aws_s3_bucket_intelligent_tiering_configuration" "thetadata" {
  bucket = aws_s3_bucket.thetadata.id
  name   = "entire-bucket"
  status = "Enabled"

  # Default tiering moves objects untouched for 90 / 180 days into the
  # ARCHIVE_ACCESS and DEEP_ARCHIVE_ACCESS tiers. The 10-year backfill is
  # written-once / read-rarely so this is a clean win.
  tiering {
    access_tier = "ARCHIVE_ACCESS"
    days        = 90
  }

  tiering {
    access_tier = "DEEP_ARCHIVE_ACCESS"
    days        = 180
  }
}

###############################################################################
# IAM — grant the OptionsR IAM user (operator profile on Mac) and ECS task
# roles read/write on this bucket. Without this the nightly `aws s3 sync`
# from the Mac returns 403.
#
# Scope is intentionally tight: only this one bucket, only the operations
# needed for sync + backtest reads. No s3:* on other buckets.
###############################################################################

data "aws_iam_user" "optionsr_operator" {
  user_name = "OptionsR"
}

resource "aws_iam_policy" "thetadata_rw" {
  name        = "optionsr-prod-thetadata-rw"
  description = "Read/write on the M10 historical data bucket only"

  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [
      {
        Sid    = "BucketLevel"
        Effect = "Allow"
        Action = [
          "s3:ListBucket",
          "s3:ListBucketVersions",
          "s3:GetBucketLocation"
        ]
        Resource = aws_s3_bucket.thetadata.arn
      },
      {
        Sid    = "ObjectLevel"
        Effect = "Allow"
        Action = [
          "s3:GetObject",
          "s3:GetObjectVersion",
          "s3:PutObject",
          "s3:DeleteObject",
          "s3:DeleteObjectVersion",
          "s3:AbortMultipartUpload",
          "s3:ListMultipartUploadParts"
        ]
        Resource = "${aws_s3_bucket.thetadata.arn}/*"
      }
    ]
  })
}

resource "aws_iam_user_policy_attachment" "optionsr_operator_thetadata" {
  user       = data.aws_iam_user.optionsr_operator.user_name
  policy_arn = aws_iam_policy.thetadata_rw.arn
}

output "thetadata_bucket_arn" {
  value       = aws_s3_bucket.thetadata.arn
  description = "ARN of the M10 historical data S3 bucket"
}

output "thetadata_bucket_name" {
  value       = aws_s3_bucket.thetadata.bucket
  description = "Name of the M10 historical data S3 bucket"
}

output "thetadata_rw_policy_arn" {
  value       = aws_iam_policy.thetadata_rw.arn
  description = "ARN of the IAM policy granting RW on the M10 bucket"
}
