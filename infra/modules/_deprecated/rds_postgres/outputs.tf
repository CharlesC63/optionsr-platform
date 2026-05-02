output "endpoint" {
  description = "RDS endpoint."
  value       = aws_db_instance.this.endpoint
}

output "port" {
  description = "RDS port."
  value       = aws_db_instance.this.port
}

output "db_name" {
  value = aws_db_instance.this.db_name
}

output "security_group_id" {
  value = aws_security_group.this.id
}

output "master_user_secret_arn" {
  description = "Secrets Manager secret ARN for the master user (managed by RDS)."
  value       = aws_db_instance.this.master_user_secret[0].secret_arn
}
