# Bootstrap resources — the S3 state bucket and DynamoDB lock table that
# `backend.tf` references. Apply once with the backend block commented out,
# then enable the backend and migrate state.
#
# These are guarded by `count = var.bootstrap_state_backend ? 1 : 0` so on
# subsequent applies (when the backend is already authoritative) they do
# not appear in the plan.

resource "aws_s3_bucket" "tf_state" {
  count  = var.bootstrap_state_backend ? 1 : 0
  bucket = "optionsr-tf-state-569016464204"
  tags   = local.common_tags
}

resource "aws_s3_bucket_versioning" "tf_state" {
  count  = var.bootstrap_state_backend ? 1 : 0
  bucket = aws_s3_bucket.tf_state[0].id
  versioning_configuration {
    status = "Enabled"
  }
}

resource "aws_s3_bucket_server_side_encryption_configuration" "tf_state" {
  count  = var.bootstrap_state_backend ? 1 : 0
  bucket = aws_s3_bucket.tf_state[0].id
  rule {
    apply_server_side_encryption_by_default {
      sse_algorithm = "AES256"
    }
  }
}

resource "aws_s3_bucket_public_access_block" "tf_state" {
  count                   = var.bootstrap_state_backend ? 1 : 0
  bucket                  = aws_s3_bucket.tf_state[0].id
  block_public_acls       = true
  block_public_policy     = true
  ignore_public_acls      = true
  restrict_public_buckets = true
}

resource "aws_dynamodb_table" "tf_state_lock" {
  count        = var.bootstrap_state_backend ? 1 : 0
  name         = "optionsr-tf-state-lock"
  billing_mode = "PAY_PER_REQUEST"
  hash_key     = "LockID"

  attribute {
    name = "LockID"
    type = "S"
  }

  tags = local.common_tags
}
