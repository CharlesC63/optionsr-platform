# Lock 16 dev environment outputs.
# Previous ECS/RDS/Redis outputs removed; replaced with EC2 + S3 + Secrets outputs.

output "elastic_ip" {
  description = "Elastic IP address. Give this to IBKR for their allowlist."
  value       = module.ec2_host.elastic_ip
}

output "ec2_instance_id" {
  description = "EC2 instance ID."
  value       = module.ec2_host.instance_id
}

output "ssh_command" {
  description = "SSH command to connect to the EC2 host."
  value       = module.ec2_host.ssh_command
}

output "grafana_url" {
  description = "Grafana dashboard URL (available after ec2_bootstrap.sh completes)."
  value       = "http://${module.ec2_host.elastic_ip}:3000"
}

output "jaeger_url" {
  description = "Jaeger trace explorer URL (available after ec2_bootstrap.sh completes)."
  value       = "http://${module.ec2_host.elastic_ip}:16686"
}

output "prometheus_url" {
  description = "Prometheus URL (available after ec2_bootstrap.sh completes)."
  value       = "http://${module.ec2_host.elastic_ip}:9090"
}

output "vpc_id" {
  description = "VPC ID (default VPC per Lock 16 — no custom VPC module to avoid NAT gateway cost)."
  value       = data.aws_vpc.default.id
}

output "s3_bucket_arns" {
  description = "S3 bucket ARNs keyed by role (data / logs / cemetery)."
  value       = module.s3_buckets.bucket_arns
}

output "s3_data_bucket" {
  description = "optionsr-data S3 bucket name."
  value       = module.s3_buckets.data_bucket_id
}

output "s3_logs_bucket" {
  description = "optionsr-logs S3 bucket name."
  value       = module.s3_buckets.logs_bucket_id
}

output "s3_cemetery_bucket" {
  description = "optionsr-cemetery S3 bucket name."
  value       = module.s3_buckets.cemetery_bucket_id
}

output "secret_arns" {
  description = "Secrets Manager ARNs keyed by secret name."
  value       = module.secrets.secret_arns
  sensitive   = true
}

output "alarms_sns_topic_arn" {
  description = "SNS topic ARN for CloudWatch alarms."
  value       = module.observability.alarms_sns_topic_arn
}

output "iam_role_arn" {
  description = "IAM role ARN on the EC2 instance profile."
  value       = module.ec2_host.iam_role_arn
}
