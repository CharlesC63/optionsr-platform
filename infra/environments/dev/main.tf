provider "aws" {
  region = var.region

  default_tags {
    tags = {
      Project     = "optionsr"
      Environment = var.environment
      ManagedBy   = "terraform"
    }
  }
}

locals {
  agent_definitions = {
    orchestrator           = { port = 8001 }
    regime                 = { port = 8002 }
    hypothesis             = { port = 8003 }
    signal_research        = { port = 8004 }
    risk                   = { port = 8005 }
    execution              = { port = 8006 }
    monitor                = { port = 8007 }
  }

  service_definitions = {
    visualization_spotgamma = { port = 9001 }
    scanner_optionsr        = { port = 9002 }
    research_lab            = { port = 9003 }
  }
}

module "vpc" {
  source = "../../modules/vpc"

  name        = var.cluster_name
  environment = var.environment
}

# ---------- ALB ----------
resource "aws_security_group" "alb" {
  name        = "${var.cluster_name}-alb-sg"
  description = "ALB SG"
  vpc_id      = module.vpc.vpc_id

  ingress {
    description = "HTTP"
    from_port   = 80
    to_port     = 80
    protocol    = "tcp"
    cidr_blocks = ["0.0.0.0/0"]
  }

  egress {
    from_port   = 0
    to_port     = 0
    protocol    = "-1"
    cidr_blocks = ["0.0.0.0/0"]
  }
}

resource "aws_lb" "this" {
  name               = "${var.cluster_name}-alb"
  internal           = false
  load_balancer_type = "application"
  security_groups    = [aws_security_group.alb.id]
  subnets            = module.vpc.public_subnet_ids
}

resource "aws_lb_listener" "http" {
  load_balancer_arn = aws_lb.this.arn
  port              = 80
  protocol          = "HTTP"

  default_action {
    type = "fixed-response"
    fixed_response {
      content_type = "text/plain"
      message_body = "OptionsR ALB"
      status_code  = "404"
    }
  }
}

# ---------- ECS cluster ----------
resource "aws_ecs_cluster" "this" {
  name = var.cluster_name

  setting {
    name  = "containerInsights"
    value = "enabled"
  }
}

# ---------- Agents ----------
module "agents" {
  source   = "../../modules/ecs_fargate_service"
  for_each = local.agent_definitions

  cluster_name          = var.cluster_name
  cluster_id            = aws_ecs_cluster.this.id
  service_name          = each.key
  environment           = var.environment
  region                = var.region
  vpc_id                = module.vpc.vpc_id
  subnet_ids            = module.vpc.private_subnet_ids
  alb_security_group_id = aws_security_group.alb.id
  image                 = var.agent_image
  container_port        = each.value.port
}

# ---------- Services ----------
module "services" {
  source   = "../../modules/ecs_fargate_service"
  for_each = local.service_definitions

  cluster_name          = var.cluster_name
  cluster_id            = aws_ecs_cluster.this.id
  service_name          = each.key
  environment           = var.environment
  region                = var.region
  vpc_id                = module.vpc.vpc_id
  subnet_ids            = module.vpc.private_subnet_ids
  alb_security_group_id = aws_security_group.alb.id
  image                 = var.agent_image
  container_port        = each.value.port
}

# ---------- Data stores ----------
module "rds" {
  source = "../../modules/rds_postgres"

  name        = "${var.cluster_name}-pg"
  environment = var.environment
  vpc_id      = module.vpc.vpc_id
  subnet_ids  = module.vpc.private_subnet_ids

  allowed_security_group_ids = concat(
    [for s in module.agents : s.security_group_id],
    [for s in module.services : s.security_group_id],
  )
}

module "redis" {
  source = "../../modules/elasticache_redis"

  name        = "${var.cluster_name}-redis"
  environment = var.environment
  vpc_id      = module.vpc.vpc_id
  subnet_ids  = module.vpc.private_subnet_ids

  allowed_security_group_ids = concat(
    [for s in module.agents : s.security_group_id],
    [for s in module.services : s.security_group_id],
  )
}

# ---------- Secrets ----------
module "secrets" {
  source      = "../../modules/secrets"
  environment = var.environment
}

# ---------- Observability ----------
module "observability" {
  source       = "../../modules/observability"
  environment  = var.environment
  cluster_name = var.cluster_name
}
