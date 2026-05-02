output "app_log_group_name" {
  description = "CloudWatch log group for application logs."
  value       = aws_cloudwatch_log_group.ec2_app.name
}

output "system_log_group_name" {
  description = "CloudWatch log group for system logs."
  value       = aws_cloudwatch_log_group.ec2_system.name
}

output "docker_log_group_name" {
  description = "CloudWatch log group for Docker/container logs."
  value       = aws_cloudwatch_log_group.ec2_docker.name
}

output "alarms_sns_topic_arn" {
  description = "SNS topic ARN receiving all alarm notifications."
  value       = aws_sns_topic.alarms.arn
}

output "budget_name" {
  description = "AWS Budgets budget name."
  value       = aws_budgets_budget.monthly.name
}
