variable "region" {
  type    = string
  default = "us-east-1"
}

variable "hypothesis_image_uri" {
  description = "ARM64 ECR URI for the Hypothesis Agent."
  type        = string
}

variable "private_subnet_ids" {
  type = list(string)
}

variable "batch_security_group_ids" {
  type = list(string)
}

variable "batch_service_role_arn" {
  type = string
}

variable "hypothesis_runs_table_arn" {
  description = "Used as a fallback when the module does not own the table."
  type        = string
  default     = "arn:aws:dynamodb:us-east-1:000000000000:table/optionsr-hypothesis-runs"
}

variable "research_artifacts_bucket_name" {
  type    = string
  default = "optionsr-research-artifacts"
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
