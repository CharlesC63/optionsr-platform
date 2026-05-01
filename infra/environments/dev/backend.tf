# LOCAL BACKEND — intentional for Lock 16 bootstrap phase.
# Terraform state lives on the machine running bootstrap.sh.
# This avoids the chicken-and-egg problem of needing AWS infra to bootstrap AWS infra.
#
# The OLD S3 backend (optionsr-tfstate-dev) from the pre-Lock-16 ECS stack has been
# removed. That bucket and DynamoDB table are no longer needed for this environment.
#
# TODO (post-bootstrap): migrate to S3 + DynamoDB locking.
# Steps:
#   1. After `terraform apply` succeeds, create a state bucket:
#        aws s3api create-bucket --bucket optionsr-tfstate-prod --region us-east-1
#        aws s3api put-bucket-versioning --bucket optionsr-tfstate-prod \
#            --versioning-configuration Status=Enabled
#   2. Create DynamoDB lock table:
#        aws dynamodb create-table --table-name optionsr-tflock-prod \
#            --attribute-definitions AttributeName=LockID,AttributeType=S \
#            --key-schema AttributeName=LockID,KeyType=HASH \
#            --billing-mode PAY_PER_REQUEST --region us-east-1
#   3. Replace this block with:
#
#   terraform {
#     backend "s3" {
#       bucket         = "optionsr-tfstate-prod"
#       key            = "dev/terraform.tfstate"
#       region         = "us-east-1"
#       dynamodb_table = "optionsr-tflock-prod"
#       encrypt        = true
#     }
#   }
#
#   4. Run `terraform init -migrate-state` to copy local → S3.
#
# RISK: Back up terraform.tfstate to S3 or 1Password before every apply.

terraform {
  backend "local" {
    path = "terraform.tfstate"
  }
}
