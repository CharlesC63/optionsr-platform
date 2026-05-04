output "secret_arns" {
  value       = { for k, v in aws_secretsmanager_secret.shells : k => v.arn }
  description = "Map of logical secret key to ARN. Pass into ECS task role policy."
}

output "secret_names" {
  value = { for k, v in aws_secretsmanager_secret.shells : k => v.name }
}
