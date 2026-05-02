output "cluster_arn" {
  value = aws_ecs_cluster.this.arn
}

output "cluster_name" {
  value = aws_ecs_cluster.this.name
}

output "task_definition_arns" {
  value = { for k, v in aws_ecs_task_definition.agent : k => v.arn }
}

output "task_role_arns" {
  value = { for k, v in aws_iam_role.task : k => v.arn }
}

output "log_group_names" {
  value = { for k, v in aws_cloudwatch_log_group.agent : k => v.name }
}

output "execution_role_arn" {
  value = aws_iam_role.execution.arn
}
