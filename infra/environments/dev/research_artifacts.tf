# Research artifacts S3 bucket for Modal sweep outputs.
#
# Layout written by libs/optionsr_compute/src/optionsr_compute/modal_runner.py:
#   s3://optionsr-research-artifacts/{sleeve}/{sweep_id}/results.parquet
#   s3://optionsr-research-artifacts/{sleeve}/{sweep_id}/manifest.json
#
# IMPORTANT: do NOT terraform apply this file without owner sign-off
# (CLAUDE.md "What an AI assistant should NOT do without asking"). Plan
# the diff first, then hand off to Charles.

resource "aws_s3_bucket" "research_artifacts" {
  bucket = "optionsr-research-artifacts"

  tags = {
    Name    = "optionsr-research-artifacts"
    Purpose = "modal-sweep-outputs"
  }
}

resource "aws_s3_bucket_versioning" "research_artifacts" {
  bucket = aws_s3_bucket.research_artifacts.id

  versioning_configuration {
    status = "Enabled"
  }
}

resource "aws_s3_bucket_server_side_encryption_configuration" "research_artifacts" {
  bucket = aws_s3_bucket.research_artifacts.id

  rule {
    apply_server_side_encryption_by_default {
      sse_algorithm = "AES256"
    }
  }
}

resource "aws_s3_bucket_public_access_block" "research_artifacts" {
  bucket = aws_s3_bucket.research_artifacts.id

  block_public_acls       = true
  block_public_policy     = true
  ignore_public_acls      = true
  restrict_public_buckets = true
}

resource "aws_s3_bucket_lifecycle_configuration" "research_artifacts" {
  bucket = aws_s3_bucket.research_artifacts.id

  rule {
    id     = "expire-old-versions"
    status = "Enabled"

    filter {}

    noncurrent_version_expiration {
      noncurrent_days = 90
    }

    abort_incomplete_multipart_upload {
      days_after_initiation = 7
    }
  }
}

# Restrict bucket access to the OptionsR IAM user (account 569016464204).
data "aws_caller_identity" "current" {}

resource "aws_s3_bucket_policy" "research_artifacts" {
  bucket = aws_s3_bucket.research_artifacts.id

  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [
      {
        Sid    = "AllowOptionsROnly"
        Effect = "Allow"
        Principal = {
          AWS = "arn:aws:iam::${data.aws_caller_identity.current.account_id}:user/OptionsR"
        }
        Action = [
          "s3:GetObject",
          "s3:PutObject",
          "s3:DeleteObject",
          "s3:ListBucket",
          "s3:GetBucketLocation",
        ]
        Resource = [
          aws_s3_bucket.research_artifacts.arn,
          "${aws_s3_bucket.research_artifacts.arn}/*",
        ]
      },
      {
        Sid       = "DenyInsecureTransport"
        Effect    = "Deny"
        Principal = "*"
        Action    = "s3:*"
        Resource = [
          aws_s3_bucket.research_artifacts.arn,
          "${aws_s3_bucket.research_artifacts.arn}/*",
        ]
        Condition = {
          Bool = {
            "aws:SecureTransport" = "false"
          }
        }
      },
    ]
  })
}

output "research_artifacts_bucket" {
  value       = aws_s3_bucket.research_artifacts.id
  description = "Name of the Modal sweep artifacts bucket"
}
