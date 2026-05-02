variable "environment" {
  description = "Environment label (dev / staging / prod)."
  type        = string
}

variable "ec2_instance_id" {
  description = "EC2 instance ID — used for CloudWatch alarm dimensions."
  type        = string
}

variable "alert_email" {
  description = "Email address for SNS alarm subscriptions. Leave empty to skip email subscription."
  type        = string
  default     = ""
}

variable "budget_limit_usd" {
  description = "Monthly AWS budget ceiling in USD. Lock 14: $50."
  type        = number
  default     = 50
}

variable "log_retention_days" {
  description = "CloudWatch log retention in days."
  type        = number
  default     = 30
}

variable "tags" {
  description = "Extra tags applied to every resource."
  type        = map(string)
  default     = {}
}
