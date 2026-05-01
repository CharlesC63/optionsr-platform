output "vpc_id" {
  value = module.vpc.vpc_id
}

output "alb_dns_name" {
  value = aws_lb.this.dns_name
}

output "ecs_cluster_arn" {
  value = aws_ecs_cluster.this.arn
}

output "rds_endpoint" {
  value = module.rds.endpoint
}

output "redis_endpoint" {
  value = module.redis.endpoint
}

output "secret_arns" {
  value = module.secrets.secret_arns
}
