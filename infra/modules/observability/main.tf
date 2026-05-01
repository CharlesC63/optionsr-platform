terraform {
  required_version = ">= 1.6.0"
  required_providers {
    aws = {
      source  = "hashicorp/aws"
      version = ">= 5.40"
    }
  }
}

# Lock 16 observability: CloudWatch log group for the EC2 host + CloudWatch
# agent log streams. The heavy observability stack (Prometheus + Grafana +
# Jaeger) runs as Docker containers on the EC2 box, not on ECS Fargate.
#
# NOTE: ECS Fargate log groups from the pre-Lock-16 version of this module
# have been removed. See infra/modules/_deprecated/README.md.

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

# ---------- CloudWatch Log Groups ----------

resource "aws_cloudwatch_log_group" "ec2_app" {
  name              = "/optionsr/${var.environment}/app"
  retention_in_days = var.log_retention_days
  tags              = local.tags
}

resource "aws_cloudwatch_log_group" "ec2_system" {
  name              = "/optionsr/${var.environment}/system"
  retention_in_days = var.log_retention_days
  tags              = local.tags
}

resource "aws_cloudwatch_log_group" "ec2_docker" {
  name              = "/optionsr/${var.environment}/docker"
  retention_in_days = var.log_retention_days
  tags              = local.tags
}

# ---------- SNS topic for alarms ----------

resource "aws_sns_topic" "alarms" {
  name = "optionsr-${var.environment}-alarms"
  tags = local.tags
}

resource "aws_sns_topic_subscription" "alarms_email" {
  count     = var.alert_email != "" ? 1 : 0
  topic_arn = aws_sns_topic.alarms.arn
  protocol  = "email"
  endpoint  = var.alert_email
}

# ---------- AWS Budget alarm ($40 warn + $50 critical) ----------
# Uses the AWS Budgets API — separate from CloudWatch Alarms but surfaces
# in the same console. $40/mo warning threshold catches drift before hitting
# the $50 Lock 14 ceiling.

resource "aws_budgets_budget" "monthly" {
  name              = "optionsr-${var.environment}-monthly"
  budget_type       = "COST"
  limit_amount      = tostring(var.budget_limit_usd)
  limit_unit        = "USD"
  time_unit         = "MONTHLY"
  time_period_start = "2026-05-01_00:00"

  notification {
    comparison_operator        = "GREATER_THAN"
    threshold                  = 80 # 80% of $50 = $40
    threshold_type             = "PERCENTAGE"
    notification_type          = "ACTUAL"
    subscriber_sns_topic_arns  = [aws_sns_topic.alarms.arn]
    subscriber_email_addresses = var.alert_email != "" ? [var.alert_email] : []
  }

  notification {
    comparison_operator        = "GREATER_THAN"
    threshold                  = 100 # 100% = $50 ceiling
    threshold_type             = "PERCENTAGE"
    notification_type          = "ACTUAL"
    subscriber_sns_topic_arns  = [aws_sns_topic.alarms.arn]
    subscriber_email_addresses = var.alert_email != "" ? [var.alert_email] : []
  }
}

# ---------- EC2 disk utilisation alarm (alert at 80% EBS used) ----------
# Per Lock 16 cross-cutting note: "alert at 80% EBS used"
# This uses the CloudWatch agent metric (pushed from ec2_bootstrap.sh).

resource "aws_cloudwatch_metric_alarm" "disk_utilisation" {
  alarm_name          = "optionsr-${var.environment}-disk-80pct"
  comparison_operator = "GreaterThanOrEqualToThreshold"
  evaluation_periods  = 2
  metric_name         = "disk_used_percent"
  namespace           = "CWAgent"
  period              = 300
  statistic           = "Average"
  threshold           = 80
  alarm_description   = "EC2 root volume >= 80% used. Postgres WAL grows; investigate immediately."
  alarm_actions       = [aws_sns_topic.alarms.arn]
  ok_actions          = [aws_sns_topic.alarms.arn]
  treat_missing_data  = "notBreaching"

  dimensions = {
    InstanceId = var.ec2_instance_id
    path       = "/"
    fstype     = "ext4"
  }

  tags = local.tags
}

# ---------- EC2 status check alarm ----------

resource "aws_cloudwatch_metric_alarm" "ec2_status" {
  alarm_name          = "optionsr-${var.environment}-ec2-status-check"
  comparison_operator = "GreaterThanOrEqualToThreshold"
  evaluation_periods  = 3
  metric_name         = "StatusCheckFailed"
  namespace           = "AWS/EC2"
  period              = 60
  statistic           = "Maximum"
  threshold           = 1
  alarm_description   = "EC2 status check failed 3 consecutive times."
  alarm_actions       = [aws_sns_topic.alarms.arn]
  treat_missing_data  = "notBreaching"

  dimensions = {
    InstanceId = var.ec2_instance_id
  }

  tags = local.tags
}
