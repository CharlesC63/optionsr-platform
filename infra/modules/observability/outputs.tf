output "prometheus_log_group" {
  value = aws_cloudwatch_log_group.prometheus.name
}

output "grafana_log_group" {
  value = aws_cloudwatch_log_group.grafana.name
}

output "loki_log_group" {
  value = aws_cloudwatch_log_group.loki.name
}
