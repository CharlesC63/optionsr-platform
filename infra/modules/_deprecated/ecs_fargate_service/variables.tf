variable "cluster_name" {
  description = "ECS cluster name."
  type        = string
}

variable "cluster_id" {
  description = "ECS cluster ARN/ID."
  type        = string
}

variable "service_name" {
  description = "Service name (e.g. orchestrator, regime)."
  type        = string
}

variable "environment" {
  description = "dev / staging / prod."
  type        = string
}

variable "region" {
  description = "AWS region for log driver."
  type        = string
}

variable "vpc_id" {
  description = "VPC ID."
  type        = string
}

variable "subnet_ids" {
  description = "Private subnet IDs for the service network configuration."
  type        = list(string)
}

variable "alb_security_group_id" {
  description = "Security group of the upstream ALB."
  type        = string
}

variable "image" {
  description = "Container image (ECR URI with tag)."
  type        = string
}

variable "container_port" {
  description = "Container listen port."
  type        = number
}

variable "cpu" {
  description = "Fargate task CPU units."
  type        = number
  default     = 256
}

variable "memory" {
  description = "Fargate task memory MiB."
  type        = number
  default     = 512
}

variable "desired_count" {
  description = "Desired task count."
  type        = number
  default     = 1
}

variable "environment_variables" {
  description = "Environment variables passed to the container."
  type        = map(string)
  default     = {}
}

variable "log_retention_days" {
  description = "CloudWatch log retention."
  type        = number
  default     = 30
}

variable "tags" {
  description = "Extra tags."
  type        = map(string)
  default     = {}
}
