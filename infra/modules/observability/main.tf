locals {
  tags = merge(var.tags, { Module = "observability" })
}

data "aws_region" "current" {}

# ---------- SNS topic for alerts ----------
resource "aws_sns_topic" "alerts" {
  name = "optionsr-alerts"
  tags = local.tags
}

resource "aws_sns_topic_subscription" "email" {
  count     = var.alert_email == "" ? 0 : 1
  topic_arn = aws_sns_topic.alerts.arn
  protocol  = "email"
  endpoint  = var.alert_email
}

# ---------- Dashboards ----------

# Broker latency / IB Gateway health.
resource "aws_cloudwatch_dashboard" "broker" {
  dashboard_name = "optionsr-prod-broker"
  dashboard_body = jsonencode({
    widgets = [
      {
        type   = "metric"
        x      = 0
        y      = 0
        width  = 12
        height = 6
        properties = {
          title  = "IB Gateway CPU"
          region = data.aws_region.current.name
          metrics = [
            ["AWS/EC2", "CPUUtilization", "InstanceId", var.ib_gateway_instance_id],
          ]
          period = 60
          stat   = "Average"
        }
      },
      {
        type   = "metric"
        x      = 12
        y      = 0
        width  = 12
        height = 6
        properties = {
          title  = "IB Gateway StatusCheckFailed"
          region = data.aws_region.current.name
          metrics = [
            ["AWS/EC2", "StatusCheckFailed", "InstanceId", var.ib_gateway_instance_id],
          ]
          period = 60
          stat   = "Maximum"
        }
      },
      {
        type   = "log"
        x      = 0
        y      = 6
        width  = 24
        height = 6
        properties = {
          title   = "IB Gateway last 50 errors"
          region  = data.aws_region.current.name
          query   = "SOURCE '/optionsr/prod/ib-gateway' | fields @timestamp, @message | filter @message like /(?i)error|disconnect|reject/ | sort @timestamp desc | limit 50"
        }
      },
    ]
  })
}

# Sleeve PnL — placeholder dashboard built off custom metrics the agents
# will emit. Empty widget definitions keep the dashboard cheap until the
# metrics namespace exists.
resource "aws_cloudwatch_dashboard" "sleeve_pnl" {
  dashboard_name = "optionsr-prod-sleeve-pnl"
  dashboard_body = jsonencode({
    widgets = [
      {
        type   = "metric"
        x      = 0
        y      = 0
        width  = 24
        height = 6
        properties = {
          title  = "Sleeve PnL (placeholder — wired in Phase 3 mid-rollout)"
          region = data.aws_region.current.name
          metrics = [
            ["optionsr/prod", "sleeve_pnl_dollars", "sleeve", "A"],
          ]
          period = 300
          stat   = "Sum"
        }
      },
    ]
  })
}

# Gate-pass-rate dashboard — risk/8-gate diagnostic metric.
resource "aws_cloudwatch_dashboard" "gate_pass_rate" {
  dashboard_name = "optionsr-prod-gate-pass-rate"
  dashboard_body = jsonencode({
    widgets = [
      {
        type   = "metric"
        x      = 0
        y      = 0
        width  = 24
        height = 8
        properties = {
          title  = "8-gate pass rate per sleeve (placeholder)"
          region = data.aws_region.current.name
          metrics = [
            ["optionsr/prod", "gate_pass_rate", "sleeve", "A"],
          ]
          period = 300
          stat   = "Average"
        }
      },
    ]
  })
}

# Hypothesis run health.
resource "aws_cloudwatch_dashboard" "hypothesis_runs" {
  dashboard_name = "optionsr-prod-hypothesis-runs"
  dashboard_body = jsonencode({
    widgets = [
      {
        type   = "log"
        x      = 0
        y      = 0
        width  = 24
        height = 8
        properties = {
          title  = "Hypothesis agent — last 200 lines"
          region = data.aws_region.current.name
          query  = "SOURCE '${var.agent_log_groups["hypothesis"]}' | fields @timestamp, @message | sort @timestamp desc | limit 200"
        }
      },
    ]
  })
}

# ---------- Alarms ----------

# Broker disconnect — IB Gateway StatusCheckFailed for 3 consecutive 1m periods.
resource "aws_cloudwatch_metric_alarm" "broker_disconnect" {
  alarm_name          = "optionsr-prod-broker-disconnect"
  comparison_operator = "GreaterThanOrEqualToThreshold"
  evaluation_periods  = 3
  metric_name         = "StatusCheckFailed"
  namespace           = "AWS/EC2"
  period              = 60
  statistic           = "Maximum"
  threshold           = 1
  alarm_description   = "IB Gateway EC2 status check failing — broker likely disconnected."
  dimensions          = { InstanceId = var.ib_gateway_instance_id }
  alarm_actions       = [aws_sns_topic.alerts.arn]
  ok_actions          = [aws_sns_topic.alerts.arn]
  treat_missing_data  = "breaching"
  tags                = local.tags
}

# Drawdown breach — custom metric the risk-agent emits when intraday DD > 2.5%.
resource "aws_cloudwatch_metric_alarm" "drawdown_breach" {
  alarm_name          = "optionsr-prod-drawdown-breach"
  comparison_operator = "GreaterThanThreshold"
  evaluation_periods  = 1
  metric_name         = "intraday_drawdown_pct"
  namespace           = "optionsr/prod"
  period              = 60
  statistic           = "Maximum"
  threshold           = 2.5
  alarm_description   = "Risk agent reports intraday drawdown >2.5% — kill switch should have tripped."
  alarm_actions       = [aws_sns_topic.alerts.arn]
  treat_missing_data  = "notBreaching"
  tags                = local.tags
}

# No-heartbeat — execution-agent stops emitting `agent_heartbeat` for 3 minutes.
resource "aws_cloudwatch_metric_alarm" "execution_no_heartbeat" {
  alarm_name          = "optionsr-prod-execution-no-heartbeat"
  comparison_operator = "LessThanThreshold"
  evaluation_periods  = 3
  metric_name         = "agent_heartbeat"
  namespace           = "optionsr/prod"
  period              = 60
  statistic           = "Sum"
  threshold           = 1
  alarm_description   = "Execution agent has not emitted a heartbeat for 3 minutes."
  dimensions          = { agent = "execution" }
  alarm_actions       = [aws_sns_topic.alerts.arn]
  treat_missing_data  = "breaching"
  tags                = local.tags
}
