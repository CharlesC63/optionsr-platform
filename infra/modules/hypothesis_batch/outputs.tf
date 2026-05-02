output "compute_environment_arn" {
  value = aws_batch_compute_environment.this.arn
}

output "job_queue_arn" {
  value = aws_batch_job_queue.this.arn
}

output "job_definition_arn" {
  value = aws_batch_job_definition.this.arn
}

output "log_group_name" {
  value = aws_cloudwatch_log_group.this.name
}

output "task_role_arn" {
  value = aws_iam_role.task.arn
}

output "schedule_rule_arn" {
  value = aws_cloudwatch_event_rule.nightly.arn
}

output "runs_table_arn" {
  value       = try(aws_dynamodb_table.runs[0].arn, var.hypothesis_runs_table_arn)
  description = "Either the ARN created by this module or the caller-supplied ARN."
}
