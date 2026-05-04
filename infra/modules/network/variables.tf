variable "vpc_id" {
  type        = string
  description = "Existing VPC ID to wire production into."
}

variable "private_subnet_ids" {
  type        = list(string)
  description = "Private subnets for ECS tasks and IB Gateway. Two AZs minimum."
}

variable "public_subnet_ids" {
  type        = list(string)
  description = "Public subnets for NAT Gateway and any future ALB."
}

variable "vpc_cidr" {
  type        = string
  description = "VPC CIDR — used for SG self-references and VPC endpoint policies."
}

variable "tags" {
  type    = map(string)
  default = {}
}
