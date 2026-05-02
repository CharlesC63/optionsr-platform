variable "subnet_id" {
  type        = string
  description = "Private subnet for the IB Gateway host."
}

variable "security_group_id" {
  type        = string
  description = "SG produced by the network module (ib_gateway_sg_id)."
}

variable "instance_type" {
  type    = string
  default = "t3.medium"
}

variable "ebs_size_gb" {
  type    = number
  default = 30
}

variable "ssh_key_name" {
  type        = string
  default     = ""
  description = "Optional EC2 key pair name for emergency SSM bypass. Default ''  → SSM-only."
}

variable "ibkr_username_secret_arn" {
  type        = string
  description = "Secrets Manager ARN for IBKR paper username (read by IBController)."
}

variable "ibkr_password_secret_arn" {
  type        = string
  description = "Secrets Manager ARN for IBKR paper password (read by IBController)."
}

variable "allocate_eip" {
  type        = bool
  default     = false
  description = "Optional EIP. Default off — host runs in a private subnet and does not need a public IP."
}

variable "tags" {
  type    = map(string)
  default = {}
}
