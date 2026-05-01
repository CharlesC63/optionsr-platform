terraform {
  required_version = ">= 1.6.0"
  required_providers {
    aws = {
      source  = "hashicorp/aws"
      version = ">= 5.40"
    }
  }
}

# Phase 0 skeleton. Phase 1 wires Prometheus, Grafana, Loki on ECS Fargate
# behind the internal ALB. For now we just create the log groups and one
# placeholder cluster handle so downstream modules can reference outputs.

locals {
  tags = merge(
    {
      Project     = "optionsr"
      Environment = var.environment
      Module      = "observability"
    },
    var.tags,
  )
}

resource "aws_cloudwatch_log_group" "prometheus" {
  name              = "/aws/ecs/${var.cluster_name}/prometheus"
  retention_in_days = 30
  tags              = local.tags
}

resource "aws_cloudwatch_log_group" "grafana" {
  name              = "/aws/ecs/${var.cluster_name}/grafana"
  retention_in_days = 30
  tags              = local.tags
}

resource "aws_cloudwatch_log_group" "loki" {
  name              = "/aws/ecs/${var.cluster_name}/loki"
  retention_in_days = 30
  tags              = local.tags
}
