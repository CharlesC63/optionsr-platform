output "user_pool_id" {
  value       = aws_cognito_user_pool.this.id
  description = "Cognito user pool — Charles creates the user manually post-apply."
}

output "user_pool_client_id" {
  value = aws_cognito_user_pool_client.this.id
}

output "hosted_ui_domain" {
  value       = aws_cognito_user_pool_domain.this.domain
  description = "Cognito Hosted UI subdomain (under amazoncognito.com)."
}

output "task_role_arn" {
  value = aws_iam_role.task.arn
}

output "log_group_name" {
  value = aws_cloudwatch_log_group.this.name
}

output "target_group_arn" {
  value = aws_lb_target_group.this.arn
}

output "service_arn" {
  value = aws_ecs_service.this.id
}
