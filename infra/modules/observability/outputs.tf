output "alerts_topic_arn" {
  value = aws_sns_topic.alerts.arn
}

output "dashboard_names" {
  value = [
    aws_cloudwatch_dashboard.broker.dashboard_name,
    aws_cloudwatch_dashboard.sleeve_pnl.dashboard_name,
    aws_cloudwatch_dashboard.gate_pass_rate.dashboard_name,
    aws_cloudwatch_dashboard.hypothesis_runs.dashboard_name,
  ]
}

output "alarm_names" {
  value = [
    aws_cloudwatch_metric_alarm.broker_disconnect.alarm_name,
    aws_cloudwatch_metric_alarm.drawdown_breach.alarm_name,
    aws_cloudwatch_metric_alarm.execution_no_heartbeat.alarm_name,
  ]
}
