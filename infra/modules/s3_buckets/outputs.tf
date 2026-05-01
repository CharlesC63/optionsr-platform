output "bucket_ids" {
  description = "Map of bucket role to S3 bucket ID (name)."
  value       = { for k, b in aws_s3_bucket.this : k => b.id }
}

output "bucket_arns" {
  description = "Map of bucket role to S3 bucket ARN."
  value       = { for k, b in aws_s3_bucket.this : k => b.arn }
}

output "data_bucket_id" {
  description = "optionsr-data bucket name."
  value       = aws_s3_bucket.this["data"].id
}

output "logs_bucket_id" {
  description = "optionsr-logs bucket name."
  value       = aws_s3_bucket.this["logs"].id
}

output "cemetery_bucket_id" {
  description = "optionsr-cemetery bucket name."
  value       = aws_s3_bucket.this["cemetery"].id
}
