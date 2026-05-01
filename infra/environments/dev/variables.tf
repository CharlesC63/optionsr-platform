variable "region" {
  type    = string
  default = "us-east-1"
}

variable "environment" {
  type    = string
  default = "dev"
}

variable "cluster_name" {
  type    = string
  default = "optionsr-dev"
}

variable "agent_image" {
  description = "Default ECR image URI for agents (overridden in CI by deploy-dev.yml)."
  type        = string
  default     = "public.ecr.aws/docker/library/python:3.12-slim"
}
