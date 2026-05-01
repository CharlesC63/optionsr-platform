terraform {
  required_version = ">= 1.6.0"
  required_providers {
    aws = {
      source  = "hashicorp/aws"
      version = ">= 5.40"
    }
  }
}

locals {
  tags = merge(
    {
      Project     = "optionsr"
      Environment = var.environment
      Module      = "secrets"
    },
    var.tags,
  )

  placeholders = {
    massive_api_key            = "REPLACE_ME_AFTER_TRIAL_SIGNUP"
    unusual_whales_api_key     = "REPLACE_ME_AFTER_SUBSCRIPTION"
    ibkr_account_id            = "REPLACE_ME_AFTER_PAPER_KEYGEN"
    grafana_admin_password     = "REPLACE_ME_AFTER_FIRST_LAUNCH"
  }
}

resource "aws_secretsmanager_secret" "this" {
  for_each = local.placeholders
  name     = "${var.environment}/optionsr/${each.key}"
  tags     = merge(local.tags, { SecretKey = each.key })
}

resource "aws_secretsmanager_secret_version" "this" {
  for_each      = local.placeholders
  secret_id     = aws_secretsmanager_secret.this[each.key].id
  secret_string = each.value

  lifecycle {
    ignore_changes = [secret_string]
  }
}
