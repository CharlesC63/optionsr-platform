locals {
  tags = merge(var.tags, { Module = "network" })
}

data "aws_region" "current" {}

# ---------- Security Groups ----------

# ECS task SG: egress only. Tasks reach IB Gateway via ib_gateway SG, AWS APIs
# via VPC endpoints, and outbound HTTPS for the few APIs that have no endpoint.
resource "aws_security_group" "ecs_tasks" {
  name        = "optionsr-prod-ecs-tasks"
  description = "ECS Fargate task ENIs. Egress only; IB Gateway SG allows ingress from this SG on 4002."
  vpc_id      = var.vpc_id

  egress {
    description = "All egress (NAT for IBKR API CNAMEs, VPC endpoints for AWS APIs)"
    from_port   = 0
    to_port     = 0
    protocol    = "-1"
    cidr_blocks = ["0.0.0.0/0"]
  }

  tags = merge(local.tags, { Name = "optionsr-prod-ecs-tasks" })
}

# IB Gateway SG: ingress on 4002 only from the ECS task SG. Egress to anywhere
# so it can reach IBKR API endpoints.
resource "aws_security_group" "ib_gateway" {
  name        = "optionsr-prod-ib-gateway"
  description = "IB Gateway EC2. Port 4002 (paper) inbound from ECS tasks only."
  vpc_id      = var.vpc_id

  ingress {
    description     = "IB Gateway paper port from ECS tasks"
    from_port       = 4002
    to_port         = 4002
    protocol        = "tcp"
    security_groups = [aws_security_group.ecs_tasks.id]
  }

  egress {
    description = "IBKR API endpoints + apt + S3 logs"
    from_port   = 0
    to_port     = 0
    protocol    = "-1"
    cidr_blocks = ["0.0.0.0/0"]
  }

  tags = merge(local.tags, { Name = "optionsr-prod-ib-gateway" })
}

# VPC endpoints SG: HTTPS (443) inbound from VPC CIDR.
resource "aws_security_group" "vpc_endpoints" {
  name        = "optionsr-prod-vpc-endpoints"
  description = "Interface VPC endpoints. 443 inbound from VPC CIDR."
  vpc_id      = var.vpc_id

  ingress {
    description = "HTTPS from anything in the VPC"
    from_port   = 443
    to_port     = 443
    protocol    = "tcp"
    cidr_blocks = [var.vpc_cidr]
  }

  egress {
    from_port   = 0
    to_port     = 0
    protocol    = "-1"
    cidr_blocks = ["0.0.0.0/0"]
  }

  tags = merge(local.tags, { Name = "optionsr-prod-vpc-endpoints" })
}

# ---------- VPC Endpoints ----------

# S3 gateway endpoint — free, attaches to private route tables.
data "aws_route_tables" "private" {
  vpc_id = var.vpc_id
  filter {
    name   = "association.subnet-id"
    values = var.private_subnet_ids
  }
}

resource "aws_vpc_endpoint" "s3" {
  vpc_id            = var.vpc_id
  service_name      = "com.amazonaws.${data.aws_region.current.name}.s3"
  vpc_endpoint_type = "Gateway"
  route_table_ids   = data.aws_route_tables.private.ids
  tags              = merge(local.tags, { Name = "optionsr-prod-vpce-s3" })
}

# Interface endpoints for ECR, Secrets Manager, CloudWatch Logs.
locals {
  interface_endpoints = {
    ecr_api    = "ecr.api"
    ecr_dkr    = "ecr.dkr"
    secrets    = "secretsmanager"
    logs       = "logs"
    monitoring = "monitoring"
  }
}

resource "aws_vpc_endpoint" "interface" {
  for_each = local.interface_endpoints

  vpc_id              = var.vpc_id
  service_name        = "com.amazonaws.${data.aws_region.current.name}.${each.value}"
  vpc_endpoint_type   = "Interface"
  subnet_ids          = var.private_subnet_ids
  security_group_ids  = [aws_security_group.vpc_endpoints.id]
  private_dns_enabled = true
  tags                = merge(local.tags, { Name = "optionsr-prod-vpce-${each.key}" })
}
