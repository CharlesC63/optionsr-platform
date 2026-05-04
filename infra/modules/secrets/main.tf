locals {
  tags = merge(var.tags, { Module = "secrets" })

  # Phase 3 production secret shells. Values are seeded manually post-apply
  # (see runbook §"Secrets seeding"). Phase 4 swap from paper → live IBKR
  # creates a NEW secret entry rather than mutating these.
  secret_shells = {
    ibkr_username = {
      name        = "optionsr/prod/ibkr/username"
      description = "IBKR paper account username. Phase 4 will provision optionsr/prod/ibkr/live/username separately."
    }
    ibkr_password = {
      name        = "optionsr/prod/ibkr/password"
      description = "IBKR paper account password. Phase 4 will provision optionsr/prod/ibkr/live/password separately."
    }
    thetadata_token = {
      name        = "optionsr/prod/thetadata/token"
      description = "ThetaData API token for hypothesis + research agents."
    }
    modal_token_id = {
      name        = "optionsr/prod/modal/token_id"
      description = "Modal token ID for Phase 2 hybrid compute dispatch."
    }
    modal_token_secret = {
      name        = "optionsr/prod/modal/token_secret"
      description = "Modal token secret. Pair with token_id."
    }
  }
}

resource "aws_secretsmanager_secret" "shells" {
  for_each = local.secret_shells

  name                    = each.value.name
  description             = each.value.description
  recovery_window_in_days = 7

  tags = merge(local.tags, { SecretKey = each.key })
}

# Placeholder version so callers can reference latest. Real values pushed
# manually with `aws secretsmanager put-secret-value`.
resource "aws_secretsmanager_secret_version" "placeholder" {
  for_each = aws_secretsmanager_secret.shells

  secret_id     = each.value.id
  secret_string = "PLACEHOLDER_SEED_MANUALLY"

  lifecycle {
    ignore_changes = [secret_string]
  }
}
