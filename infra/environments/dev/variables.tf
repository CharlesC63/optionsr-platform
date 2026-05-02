# Lock 16 dev environment variables.
# Previous ECS/RDS/ElastiCache variables removed; see infra/modules/_deprecated/README.md.

variable "region" {
  description = "AWS region — locked to us-east-1 (Lock 14: lowest latency to NYSE Carteret + NASDAQ Mahwah)."
  type        = string
  default     = "us-east-1"
}

variable "environment" {
  description = "Environment label."
  type        = string
  default     = "dev"
}

variable "ami_id" {
  description = "Ubuntu 22.04 LTS AMI ID for us-east-1. Verify latest: aws ec2 describe-images --owners 099720109477 --filters 'Name=name,Values=ubuntu/images/hvm-ssd/ubuntu-jammy-22.04-amd64-server-*' --query 'sort_by(Images,&CreationDate)[-1].ImageId'"
  type        = string
  default     = "ami-0c7217cdde317cfec" # Ubuntu 22.04 LTS us-east-1, 2024-01; update periodically
}

variable "key_pair_name" {
  description = "EC2 key pair name. Charles imports OptionsUltra.pem once: aws ec2 import-key-pair --key-name OptionsUltra --public-key-material fileb://~/.ssh/OptionsUltra.pem.pub"
  type        = string
  default     = "OptionsUltra"
}

# TODO SECURITY: Set to Charles's static home IP /32 before live trading.
# Current default opens SSH/Grafana/Jaeger to the internet — acceptable only during bootstrap.
# Command to find your IP: curl -s https://checkip.amazonaws.com
variable "ssh_allowed_cidr" {
  description = "CIDR for SSH (22), Grafana (3000), Jaeger (16686). Replace 0.0.0.0/0 with Charles's static IP /32 before live trading."
  type        = string
  default     = "0.0.0.0/0" # TODO SECURITY: lock down before live trading
}

variable "bucket_suffix" {
  description = "Globally unique suffix for S3 bucket names. Use your AWS account ID. Find it: aws sts get-caller-identity --query Account --output text"
  type        = string
  # No default — must be provided at plan time to guarantee global uniqueness
}

variable "alert_email" {
  description = "Email for CloudWatch budget alarms. Leave empty to skip email subscription."
  type        = string
  default     = "" # TODO: set to Charles's email
}

variable "budget_limit_usd" {
  description = "Monthly AWS budget ceiling in USD. Lock 14 target: $50."
  type        = number
  default     = 50
}

variable "github_repo_url" {
  description = "SSH URL for git clone on EC2 first boot. e.g. git@github.com:charles/optionsr-platform.git"
  type        = string
  default     = "git@github.com:charles/optionsr-platform.git" # TODO: set real URL
}
