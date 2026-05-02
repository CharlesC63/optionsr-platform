output "hypothesis_job_queue_arn" {
  value = module.hypothesis_batch.job_queue_arn
}

output "hypothesis_job_definition_arn" {
  value = module.hypothesis_batch.job_definition_arn
}

output "hypothesis_runs_table_arn" {
  value = module.hypothesis_batch.runs_table_arn
}

output "hypothesis_log_group_name" {
  value = module.hypothesis_batch.log_group_name
}

output "hypothesis_schedule_rule_arn" {
  value = module.hypothesis_batch.schedule_rule_arn
}
