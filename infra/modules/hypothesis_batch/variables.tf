variable "name_prefix" {
  type    = string
  default = "optionsr-hypothesis"
}

variable "environment" {
  type    = string
  default = "prod"
}

variable "region" {
  type    = string
  default = "us-east-1"
}

variable "image_uri" {
  description = "ARM64 image for the Hypothesis Agent (built from agents/hypothesis/Dockerfile)."
  type        = string
}

variable "subnet_ids" {
  type = list(string)
}

variable "security_group_ids" {
  type = list(string)
}

variable "max_vcpus" {
  type    = number
  default = 4
}

variable "vcpus" {
  type    = number
  default = 2
}

variable "memory_mib" {
  type    = number
  default = 8192
}

variable "attempt_duration_seconds" {
  type    = number
  default = 7200
}

variable "schedule_expression" {
  type    = string
  default = "cron(0 6 * * ? *)" # 02:00 America/New_York during EDT
}

variable "eventbridge_state" {
  type    = string
  default = "ENABLED"
}

variable "github_repo" {
  type    = string
  default = "CharlesC63/optionsr-platform"
}

variable "batch_service_role_arn" {
  description = "Pre-existing AWSBatchServiceRole for the compute environment."
  type        = string
}

variable "hypothesis_runs_table_name" {
  type    = string
  default = "optionsr-hypothesis-runs"
}

variable "hypothesis_runs_table_arn" {
  type = string
}

variable "create_runs_table" {
  description = "When true, this module owns the DynamoDB table; when false the caller does."
  type        = bool
  default     = true
}

variable "research_artifacts_bucket_name" {
  type = string
}

variable "research_artifacts_bucket_arn" {
  type = string
}

variable "modal_token_secret_arn" {
  type = string
}

variable "github_token_secret_arn" {
  type = string
}

variable "anthropic_token_secret_arn" {
  type = string
}

variable "tags" {
  type    = map(string)
  default = {}
}
