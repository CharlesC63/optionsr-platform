###############################################################################
# OptionsR prod environment — Cockpit wiring (Wave H delta).
#
# This file is the Phase 5 delta only. Earlier phases (3 substrate: VPC, ECS
# cluster, ALB, ACM cert, RDS, Redis, IB Gateway, agent task definitions) are
# expected to live in companion files in this directory.
#
# References to data sources below assume the Phase 3 module exposes
# remote state via `data.terraform_remote_state.substrate`.
###############################################################################

terraform {
  required_version = ">= 1.6"
  required_providers {
    aws = { source = "hashicorp/aws", version = ">= 5.50" }
  }
  # backend "s3" { ... } — declared in the substrate file
}

provider "aws" {
  region = var.region
  default_tags {
    tags = local.common_tags
  }
}

variable "region" {
  type    = string
  default = "us-east-1"
}

variable "cockpit_image_tag" {
  description = "Tag of the cockpit image in ECR (e.g. 0.1.0 or git SHA)."
  type        = string
}

variable "cockpit_host_header" {
  description = "DNS name routed to the cockpit (under the shared ALB)."
  type        = string
  default     = "cockpit.optionsr.internal"
}

locals {
  common_tags = {
    Project     = "optionsr"
    Environment = "prod"
    Phase       = "5-cockpit"
    ManagedBy   = "terraform"
  }
}

data "terraform_remote_state" "substrate" {
  backend = "local" # placeholder — switch to s3 for real prod
  config = {
    path = "../../substrate.tfstate"
  }
}

data "aws_caller_identity" "current" {}
data "aws_region" "current" {}

locals {
  cockpit_image = format(
    "%s.dkr.ecr.%s.amazonaws.com/optionsr/cockpit:%s",
    data.aws_caller_identity.current.account_id,
    data.aws_region.current.name,
    var.cockpit_image_tag,
  )
}

module "cockpit" {
  source = "../../modules/cockpit_service"

  name               = "optionsr-cockpit"
  vpc_id             = data.terraform_remote_state.substrate.outputs.vpc_id
  private_subnet_ids = data.terraform_remote_state.substrate.outputs.private_subnet_ids
  ecs_cluster_arn    = data.terraform_remote_state.substrate.outputs.ecs_cluster_arn
  ecs_security_group_ids = [
    data.terraform_remote_state.substrate.outputs.ecs_task_sg_id,
  ]
  alb_listener_arn      = data.terraform_remote_state.substrate.outputs.alb_https_listener_arn
  alb_listener_priority = 50
  host_header           = var.cockpit_host_header
  container_image       = local.cockpit_image
  task_cpu              = 512
  task_memory           = 1024
  feature_flag_writes   = false # Phase 4 toggles; do not flip here.

  dynamodb_table_arns = [
    data.terraform_remote_state.substrate.outputs.positions_table_arn,
    data.terraform_remote_state.substrate.outputs.orders_table_arn,
    data.terraform_remote_state.substrate.outputs.hypothesis_runs_table_arn,
    data.terraform_remote_state.substrate.outputs.sleeves_table_arn,
    data.terraform_remote_state.substrate.outputs.heartbeats_table_arn,
  ]
  research_bucket_arn = data.terraform_remote_state.substrate.outputs.research_bucket_arn

  log_retention_days = 30
  tags               = local.common_tags
}

output "cockpit_user_pool_id" {
  value = module.cockpit.user_pool_id
}

output "cockpit_user_pool_client_id" {
  value = module.cockpit.user_pool_client_id
}

output "cockpit_hosted_ui_domain" {
  value = module.cockpit.hosted_ui_domain
}

output "cockpit_url" {
  value = "https://${var.cockpit_host_header}"
}
