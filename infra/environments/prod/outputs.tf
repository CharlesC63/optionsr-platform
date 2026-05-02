output "ib_gateway_private_ip" {
  value       = module.ib_gateway.private_ip
  description = "IB Gateway private IP. Inject into execution-agent IBKR_HOST."
}

output "ib_gateway_instance_id" {
  value = module.ib_gateway.instance_id
}

output "ecs_cluster_arn" {
  value = module.ecs_fargate.cluster_arn
}

output "ecs_cluster_name" {
  value = module.ecs_fargate.cluster_name
}

output "ecs_task_definition_arns" {
  value = module.ecs_fargate.task_definition_arns
}

output "dynamodb_table_arns" {
  value = {
    positions       = module.state_store.positions_table_arn
    orders          = module.state_store.orders_table_arn
    hypothesis_runs = module.state_store.hypothesis_runs_table_arn
  }
}

output "secrets_manager_arns" {
  value = module.secrets.secret_arns
}

output "alerts_topic_arn" {
  value = module.observability.alerts_topic_arn
}

output "ecs_tasks_sg_id" {
  value = module.network.ecs_tasks_sg_id
}
