variable "environment" {
  description = "Environment label (dev / staging / prod)."
  type        = string
}

variable "region" {
  description = "AWS region — locked to us-east-1."
  type        = string
  default     = "us-east-1"
}

variable "vpc_id" {
  description = "VPC ID to deploy the EC2 instance into."
  type        = string
}

variable "subnet_id" {
  description = "Subnet ID for the EC2 instance. Must be a public subnet (Elastic IP requires public routing)."
  type        = string
}

variable "ami_id" {
  description = "Ubuntu 22.04 LTS AMI ID. Default is us-east-1. Verify with: aws ec2 describe-images --owners 099720109477 --filters 'Name=name,Values=ubuntu/images/hvm-ssd/ubuntu-jammy-22.04-amd64-server-*' --query 'sort_by(Images,&CreationDate)[-1].ImageId'"
  type        = string
  default     = "ami-0c7217cdde317cfec" # Ubuntu 22.04 LTS us-east-1, 2024-01
}

variable "instance_type" {
  description = "EC2 instance type. Lock 14: t3.medium. Do not change without a new lock."
  type        = string
  default     = "t3.medium"
}

variable "ebs_volume_size_gb" {
  description = "Root EBS volume size in GiB. Lock 14: 30 GB gp3."
  type        = number
  default     = 30
}

variable "key_pair_name" {
  description = "Name of the EC2 key pair. Charles imports OptionsUltra.pem once via 'aws ec2 import-key-pair --key-name OptionsUltra --public-key-material fileb://~/.ssh/OptionsUltra.pem.pub'"
  type        = string
  default     = "OptionsUltra"
}

# TODO SECURITY: Replace 0.0.0.0/0 with Charles's static IP /32 before live trading.
# Find your IP: curl -s https://checkip.amazonaws.com
variable "ssh_allowed_cidr" {
  description = "CIDR block allowed to SSH (port 22), Grafana (3000), Jaeger (16686). MUST be Charles's static IP /32 before live trading. 0.0.0.0/0 is insecure — acceptable only during initial bootstrap."
  type        = string
  default     = "0.0.0.0/0" # TODO: replace with Charles's /32 before live trading
}

variable "github_repo_url" {
  description = "SSH URL of the optionsr-platform repo for git clone on first boot. e.g. git@github.com:charles/optionsr-platform.git"
  type        = string
  default     = "git@github.com:charles/optionsr-platform.git" # TODO: set real URL
}

variable "s3_logs_bucket_name" {
  description = "S3 bucket name for log uploads from the EC2 host."
  type        = string
}

variable "tags" {
  description = "Extra tags applied to every resource."
  type        = map(string)
  default     = {}
}
