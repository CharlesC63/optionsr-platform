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

  # Lock 16 / Lock 14: 7 required secrets (Wave-1 Auditor F-02 fix:
  # upload_secrets.sh uploads 7, so terraform must provision 7 shells).
  # ARNs only — actual secret values are pushed by bootstrap.sh via
  # scripts/upload_secrets.sh. The placeholder strings ensure Terraform
  # creates the secret *shell* without storing real credentials.
  #
  # Secret naming convention: optionsr/<service>/<key>
  # This matches the Secrets Manager paths referenced in Lock 16.
  secret_definitions = {
    tos_account = {
      name        = "optionsr/tos/account"
      description = "ThinkorSwim (TOS) account number. Used by signal_research agent for TOS data endpoints."
    }
    github_deploy_key = {
      name        = "optionsr/github/deploy_key"
      description = "GitHub PAT or SSH deploy key (read-only) for the optionsr-platform repo. Used by ec2_bootstrap.sh to git clone on first boot."
    }
    massive_api_key = {
      name        = "optionsr/massive/api_key"
      description = "Massive.com (Polygon-compatible) API key. Used by signal_research and regime agents. IMPORTANT: rotate the key yPk28deowFU62QvUVyKSDJXsZr4xkj94 before Phase 0 completes (exposed in OptionsR_Backtest_AlphaMining_MasterPlan.pdf p.1)."
    }
    unusual_whales_api_key = {
      name        = "optionsr/unusual_whales/api_key"
      description = "Unusual Whales API key. Used by hypothesis and signal_research agents for flow filtering (filter-only, per v2 Rule 1.2)."
    }
    ibkr_credentials = {
      name        = "optionsr/ibkr/credentials"
      description = "IBKR username + password JSON blob: {\"username\": \"...\", \"password\": \"...\", \"account_id\": \"...\"}. Paper port=4002, live port=4001. Live creds only loaded after Quality Gate 8 sign-off."
    }
    postgres_password = {
      name        = "optionsr/postgres/password"
      description = "Postgres password for the optionsr DB user. Read by ec2_bootstrap.sh and injected into docker-compose .env on the EC2 host."
    }
    grafana_admin_password = {
      name        = "optionsr/grafana/admin_password"
      description = "Grafana admin password. Read by ec2_bootstrap.sh and injected into docker-compose .env on the EC2 host."
    }
  }
}

resource "aws_secretsmanager_secret" "this" {
  for_each    = local.secret_definitions
  name        = each.value.name
  description = each.value.description
  tags        = merge(local.tags, { SecretKey = each.key })
}

# Placeholder versions — lifecycle ignore_changes prevents Terraform from
# overwriting values uploaded by upload_secrets.sh on subsequent applies.
resource "aws_secretsmanager_secret_version" "this" {
  for_each      = local.secret_definitions
  secret_id     = aws_secretsmanager_secret.this[each.key].id
  secret_string = "REPLACE_ME_VIA_upload_secrets.sh"

  lifecycle {
    ignore_changes = [secret_string]
  }
}
