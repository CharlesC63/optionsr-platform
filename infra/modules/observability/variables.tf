variable "ecs_cluster_name" {
  type = string
}

variable "ib_gateway_instance_id" {
  type = string
}

variable "agent_log_groups" {
  type        = map(string)
  description = "Map of agent → CloudWatch log group name."
}

variable "alert_email" {
  type        = string
  default     = ""
  description = "Optional email subscriber on the alerts SNS topic. If empty, only the topic is provisioned."
}

variable "tags" {
  type    = map(string)
  default = {}
}
