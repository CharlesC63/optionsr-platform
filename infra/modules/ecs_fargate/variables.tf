variable "cluster_name" {
  type    = string
  default = "optionsr-prod"
}

variable "private_subnet_ids" {
  type = list(string)
}

variable "task_security_group_id" {
  type = string
}

variable "log_retention_days" {
  type    = number
  default = 30
}

variable "research_artifacts_bucket_arn" {
  type        = string
  description = "S3 bucket for Modal sweep outputs — task role gets read access."
}

variable "secret_arns" {
  type        = map(string)
  description = "Map of logical key → Secrets Manager ARN. Task role grants GetSecretValue on each."
}

variable "dynamodb_table_arns" {
  type        = list(string)
  description = "DynamoDB table + GSI ARNs the task role can read/write."
}

variable "ib_gateway_private_ip" {
  type        = string
  description = "IB Gateway private IP — injected into execution-agent task as IBKR_HOST env."
}

variable "tags" {
  type    = map(string)
  default = {}
}
