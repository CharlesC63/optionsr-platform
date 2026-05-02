# Remote state — S3 + DynamoDB lock.
#
# Bootstrap order on first apply:
#   1. Comment this block out and run `terraform init` against local state.
#   2. Apply only the bootstrap.tf resources to create the bucket + lock table.
#   3. Uncomment this block and `terraform init -migrate-state`.
#
# The `optionsr-tf-state-569016464204` bucket and `optionsr-tf-state-lock`
# DynamoDB table are created by infra/environments/prod/bootstrap.tf when
# present, otherwise reused if already provisioned by an earlier wave.

terraform {
  backend "s3" {
    bucket         = "optionsr-tf-state-569016464204"
    key            = "prod/terraform.tfstate"
    region         = "us-east-1"
    dynamodb_table = "optionsr-tf-state-lock"
    encrypt        = true
    profile        = "optionsr"
  }
}
