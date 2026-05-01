output "service_arn" {
  description = "ECS service ARN."
  value       = aws_ecs_service.this.id
}

output "task_definition_arn" {
  description = "Task definition ARN."
  value       = aws_ecs_task_definition.this.arn
}

output "target_group_arn" {
  description = "ALB target group ARN."
  value       = aws_lb_target_group.this.arn
}

output "log_group_name" {
  description = "CloudWatch log group name."
  value       = aws_cloudwatch_log_group.this.name
}

output "security_group_id" {
  description = "Service security group ID."
  value       = aws_security_group.service.id
}

output "task_role_arn" {
  description = "ECS task IAM role ARN (for app-level permissions)."
  value       = aws_iam_role.task.arn
}
