output "instance_id" {
  value = aws_instance.ib_gateway.id
}

output "private_ip" {
  value       = aws_instance.ib_gateway.private_ip
  description = "Private IP — ECS tasks reach IB Gateway on this address:4002."
}

output "iam_role_arn" {
  value = aws_iam_role.ib_gateway.arn
}
