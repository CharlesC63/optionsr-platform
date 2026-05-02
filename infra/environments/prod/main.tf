provider "aws" {
  region  = var.region
  profile = var.aws_profile

  default_tags {
    tags = {
      Project   = "optionsr"
      Env       = "prod"
      ManagedBy = "terraform"
      Phase     = "3"
    }
  }
}

locals {
  common_tags = {
    Project   = "optionsr"
    Env       = "prod"
    ManagedBy = "terraform"
    Phase     = "3"
  }
}

# ---------- Network: SGs + VPC endpoints ----------
module "network" {
  source = "../../modules/network"

  vpc_id             = var.vpc_id
  private_subnet_ids = var.private_subnet_ids
  public_subnet_ids  = var.public_subnet_ids
  vpc_cidr           = var.vpc_cidr
  tags               = local.common_tags
}

# ---------- Secrets ----------
module "secrets" {
  source = "../../modules/secrets"
  tags   = local.common_tags
}

# ---------- State store (DynamoDB) ----------
module "state_store" {
  source = "../../modules/state_store"
  tags   = local.common_tags
}

# ---------- IB Gateway ----------
module "ib_gateway" {
  source = "../../modules/ib_gateway"

  subnet_id                = var.private_subnet_ids[0]
  security_group_id        = module.network.ib_gateway_sg_id
  ssh_key_name             = var.ssh_key_name
  ibkr_username_secret_arn = module.secrets.secret_arns["ibkr_username"]
  ibkr_password_secret_arn = module.secrets.secret_arns["ibkr_password"]
  tags                     = local.common_tags
}

# ---------- ECS Fargate ----------
module "ecs_fargate" {
  source = "../../modules/ecs_fargate"

  private_subnet_ids            = var.private_subnet_ids
  task_security_group_id        = module.network.ecs_tasks_sg_id
  research_artifacts_bucket_arn = var.research_artifacts_bucket_arn
  secret_arns                   = module.secrets.secret_arns
  dynamodb_table_arns           = module.state_store.all_table_arns
  ib_gateway_private_ip         = module.ib_gateway.private_ip
  tags                          = local.common_tags
}

# ---------- Observability ----------
module "observability" {
  source = "../../modules/observability"

  ecs_cluster_name       = module.ecs_fargate.cluster_name
  ib_gateway_instance_id = module.ib_gateway.instance_id
  agent_log_groups       = module.ecs_fargate.log_group_names
  alert_email            = var.alert_email
  tags                   = local.common_tags
}
