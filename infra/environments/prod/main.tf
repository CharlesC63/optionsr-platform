terraform {
  required_version = ">= 1.6.0"
  required_providers {
    aws = {
      source  = "hashicorp/aws"
      version = ">= 5.40"
    }
  }
}

provider "aws" {
  region = var.region
}

# ---------------------------------------------------------------------
# Phase 6 — Hypothesis Agent (nightly).
# All other phase 0..5 resources are owned by their respective env
# files; this stanza only wires the new Batch stack.
# ---------------------------------------------------------------------

module "hypothesis_batch" {
  source = "../../modules/hypothesis_batch"

  environment = "prod"
  region      = var.region
  name_prefix = "optionsr-hypothesis"

  image_uri = var.hypothesis_image_uri

  subnet_ids         = var.private_subnet_ids
  security_group_ids = var.batch_security_group_ids

  batch_service_role_arn = var.batch_service_role_arn

  hypothesis_runs_table_name = "optionsr-hypothesis-runs"
  hypothesis_runs_table_arn  = var.hypothesis_runs_table_arn
  create_runs_table          = true

  research_artifacts_bucket_name = var.research_artifacts_bucket_name
  research_artifacts_bucket_arn  = var.research_artifacts_bucket_arn

  modal_token_secret_arn     = var.modal_token_secret_arn
  github_token_secret_arn    = var.github_token_secret_arn
  anthropic_token_secret_arn = var.anthropic_token_secret_arn

  tags = {
    Project   = "optionsr"
    Env       = "prod"
    ManagedBy = "terraform"
    Phase     = "6"
    Subsystem = "hypothesis"
  }
}
