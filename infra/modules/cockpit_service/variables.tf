variable "name" {
  description = "Name prefix for cockpit resources."
  type        = string
  default     = "optionsr-cockpit"
}

variable "vpc_id" {
  description = "VPC where the ECS task and ALB target group live."
  type        = string
}

variable "private_subnet_ids" {
  description = "Private subnets for the Fargate ENI."
  type        = list(string)
}

variable "alb_listener_arn" {
  description = "ARN of the existing 443/TLS listener on the shared ALB."
  type        = string
}

variable "alb_listener_priority" {
  description = "Listener-rule priority. Pick a value not already taken on the listener."
  type        = number
  default     = 50
}

variable "host_header" {
  description = "Host header to route to the cockpit (e.g. cockpit.optionsr.example.com)."
  type        = string
}

variable "ecs_cluster_arn" {
  description = "ARN of the existing ECS Fargate cluster."
  type        = string
}

variable "ecs_security_group_ids" {
  description = "Security groups allowed to reach the ECS task (must accept ALB → 8080)."
  type        = list(string)
}

variable "container_image" {
  description = "Cockpit container image URI (ECR)."
  type        = string
}

variable "task_cpu" {
  description = "Fargate vCPU units."
  type        = number
  default     = 512
}

variable "task_memory" {
  description = "Fargate memory MB."
  type        = number
  default     = 1024
}

variable "dynamodb_table_arns" {
  description = "ARNs of read-only DynamoDB tables — positions, orders, hypothesis-runs, sleeves, agent-heartbeats."
  type        = list(string)
}

variable "research_bucket_arn" {
  description = "ARN of the S3 research-artifacts bucket (read-only)."
  type        = string
}

variable "log_retention_days" {
  description = "CloudWatch log retention for cockpit."
  type        = number
  default     = 30
}

variable "feature_flag_writes" {
  description = "Hard-off in this wave. Phase 4 toggles to true."
  type        = bool
  default     = false
}

variable "tags" {
  description = "Common tags."
  type        = map(string)
  default     = {}
}
