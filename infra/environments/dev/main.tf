# Lock 16 dev environment — single EC2 t3.medium host.
#
# Provisions:
#   - VPC (re-uses existing vpc module; default VPC or new /16)
#   - EC2 t3.medium + 30 GB gp3 + Elastic IP + IAM instance profile
#   - S3: optionsr-data, optionsr-logs, optionsr-cemetery
#   - Secrets Manager: 5 secrets (TOS, GitHub, Massive, UW, IBKR)
#   - CloudWatch: log groups + budget alarm ($40 warn / $50 critical) + SNS
#
# REMOVED vs pre-Lock-16 dev environment:
#   - aws_ecs_cluster (ECS Fargate) → docker compose on EC2
#   - aws_lb / aws_lb_listener (ALB) → no public LB needed
#   - module.rds (RDS db.t4g.micro) → postgres:16-alpine on EC2
#   - module.redis (ElastiCache cache.t4g.micro) → redis:7-alpine on EC2
#   - module.agents / module.services (ECS Fargate services) → docker compose
#   - module.observability ECS log groups → CloudWatch agent on EC2
#
# See infra/modules/_deprecated/README.md for cost comparison and resurrection path.

provider "aws" {
  region = var.region

  default_tags {
    tags = {
      Project     = "optionsr"
      Environment = var.environment
      ManagedBy   = "terraform"
      Lock        = "16"
    }
  }
}

# ---------- VPC ----------
# Wave-1 Auditor F-03 fix: the previous custom VPC module shipped a NAT
# gateway (~$33/mo) that pushed the stack to ~$72-75/mo — well above the
# Lock 14 ceiling of $55/mo. Lock 16 only needs ONE public subnet for the
# single EC2 host (it has an Elastic IP and routes directly to IGW), so the
# default VPC is sufficient and free.
#
# Resurrection path: when we add private subnets / RDS / multi-AZ, switch
# back to module "vpc" with `enable_nat_gateway = true`. See
# infra/modules/_deprecated/README.md.

data "aws_vpc" "default" {
  default = true
}

data "aws_subnets" "default_public" {
  filter {
    name   = "vpc-id"
    values = [data.aws_vpc.default.id]
  }
}

# ---------- EC2 host (Lock 16) ----------

module "ec2_host" {
  source = "../../modules/ec2_host"

  environment         = var.environment
  region              = var.region
  vpc_id              = data.aws_vpc.default.id
  subnet_id           = data.aws_subnets.default_public.ids[0]
  ami_id              = var.ami_id
  key_pair_name       = var.key_pair_name
  ssh_allowed_cidr    = var.ssh_allowed_cidr
  github_repo_url     = var.github_repo_url
  s3_logs_bucket_name = module.s3_buckets.logs_bucket_id
}

# ---------- S3 buckets (Lock 14) ----------

module "s3_buckets" {
  source = "../../modules/s3_buckets"

  environment   = var.environment
  bucket_suffix = var.bucket_suffix
}

# ---------- Secrets Manager (Lock 14/16: 7 secrets) ----------

module "secrets" {
  source      = "../../modules/secrets"
  environment = var.environment
}

# ---------- Observability: CloudWatch + budget alarm ----------

module "observability" {
  source = "../../modules/observability"

  environment      = var.environment
  ec2_instance_id  = module.ec2_host.instance_id
  alert_email      = var.alert_email
  budget_limit_usd = var.budget_limit_usd
}
