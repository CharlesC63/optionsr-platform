variable "region" {
  type    = string
  default = "us-east-1"
}

variable "aws_profile" {
  type    = string
  default = "optionsr"
}

variable "vpc_id" {
  type    = string
  default = "vpc-07fc6663b3154974a"
}

variable "private_subnet_ids" {
  type        = list(string)
  description = "Private subnet IDs in the existing VPC. Two AZs minimum. Discover with `aws ec2 describe-subnets --filters Name=vpc-id,Values=vpc-07fc6663b3154974a`."
}

variable "public_subnet_ids" {
  type        = list(string)
  description = "Public subnet IDs (carry NAT, future ALB)."
}

variable "vpc_cidr" {
  type        = string
  description = "CIDR of vpc-07fc6663b3154974a."
}

variable "research_artifacts_bucket_arn" {
  type        = string
  description = "ARN of the optionsr-research-artifacts S3 bucket. Already created in dev wave; reuse here."
  default     = "arn:aws:s3:::optionsr-research-artifacts"
}

variable "alert_email" {
  type        = string
  default     = ""
  description = "Optional email subscriber on optionsr-alerts SNS topic."
}

variable "ssh_key_name" {
  type    = string
  default = ""
}

variable "bootstrap_state_backend" {
  type        = bool
  default     = false
  description = "Set true on first apply (with backend.tf commented out) to create the state bucket + lock table. Flip to false after `terraform init -migrate-state`."
}
