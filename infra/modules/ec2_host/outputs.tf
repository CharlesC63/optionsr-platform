output "instance_id" {
  description = "EC2 instance ID."
  value       = aws_instance.this.id
}

output "elastic_ip" {
  description = "Elastic IP address (static — use this for IBKR allowlist)."
  value       = aws_eip.this.public_ip
}

output "private_ip" {
  description = "EC2 private IP (for internal DNS / debugging)."
  value       = aws_instance.this.private_ip
}

output "security_group_id" {
  description = "EC2 security group ID."
  value       = aws_security_group.ec2.id
}

output "iam_role_arn" {
  description = "IAM role ARN attached to the EC2 instance profile."
  value       = aws_iam_role.ec2.arn
}

output "iam_instance_profile_name" {
  description = "IAM instance profile name."
  value       = aws_iam_instance_profile.ec2.name
}

output "ssh_command" {
  description = "SSH command to connect to the EC2 host."
  value       = "ssh -i ~/.ssh/OptionsUltra.pem ubuntu@${aws_eip.this.public_ip}"
}
