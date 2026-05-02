output "ecs_tasks_sg_id" {
  value       = aws_security_group.ecs_tasks.id
  description = "Security group ID for ECS Fargate task ENIs."
}

output "ib_gateway_sg_id" {
  value       = aws_security_group.ib_gateway.id
  description = "Security group ID for IB Gateway EC2 host."
}

output "vpc_endpoints_sg_id" {
  value       = aws_security_group.vpc_endpoints.id
  description = "Security group ID for interface VPC endpoints."
}

output "s3_endpoint_id" {
  value = aws_vpc_endpoint.s3.id
}

output "interface_endpoint_ids" {
  value = { for k, v in aws_vpc_endpoint.interface : k => v.id }
}
