terraform {
  required_version = ">= 1.6.0"
  required_providers {
    aws = {
      source  = "hashicorp/aws"
      version = ">= 5.40"
    }
  }
}

# ec2_host — Lock 16 single-host module.
#
# Provisions:
#   - Security group (SSH from var.ssh_allowed_cidr, IBKR egress, HTTPS egress)
#   - IAM instance role + profile (S3 read, Secrets Manager read, CloudWatch write)
#   - EC2 t3.medium with 30 GB gp3 EBS
#   - Elastic IP (static IP for IBKR allowlist)
#   - EIP association
#   - user_data = rendered ec2_bootstrap.sh
#
# TODO SECURITY: var.ssh_allowed_cidr defaults to 0.0.0.0/0.
# Lead Quant must set this to Charles's static IP /32 before live trading.
# Current state is acceptable only for initial bootstrap.

locals {
  tags = merge(
    {
      Project     = "optionsr"
      Environment = var.environment
      Module      = "ec2_host"
    },
    var.tags,
  )
}

# ---------- Security Group ----------

resource "aws_security_group" "ec2" {
  name        = "optionsr-${var.environment}-ec2-sg"
  description = "OptionsR EC2 host security group"
  vpc_id      = var.vpc_id

  # SSH — TODO: lock down to Charles's static IP before live trading
  # See var.ssh_allowed_cidr comment in variables.tf
  ingress {
    description = "SSH — TODO: replace 0.0.0.0/0 with Charles static IP /32 before live trading"
    from_port   = 22
    to_port     = 22
    protocol    = "tcp"
    cidr_blocks = [var.ssh_allowed_cidr]
  }

  # Grafana — accessible from Charles's IP for monitoring
  ingress {
    description = "Grafana dashboard — TODO: lock to Charles IP"
    from_port   = 3000
    to_port     = 3000
    protocol    = "tcp"
    cidr_blocks = [var.ssh_allowed_cidr]
  }

  # Jaeger UI — accessible from Charles's IP for trace inspection
  ingress {
    description = "Jaeger UI — TODO: lock to Charles IP"
    from_port   = 16686
    to_port     = 16686
    protocol    = "tcp"
    cidr_blocks = [var.ssh_allowed_cidr]
  }

  # HTTPS egress — needed for: GitHub clone, AWS API calls, market data providers
  egress {
    description = "HTTPS egress (GitHub, AWS APIs, market data providers)"
    from_port   = 443
    to_port     = 443
    protocol    = "tcp"
    cidr_blocks = ["0.0.0.0/0"]
  }

  # HTTP egress — needed for: apt-get, docker pull from some registries
  egress {
    description = "HTTP egress (apt, docker registry)"
    from_port   = 80
    to_port     = 80
    protocol    = "tcp"
    cidr_blocks = ["0.0.0.0/0"]
  }

  # IBKR TWS/IB Gateway live trading port
  egress {
    description = "IBKR live trading (port 4001)"
    from_port   = 4001
    to_port     = 4001
    protocol    = "tcp"
    cidr_blocks = ["0.0.0.0/0"]
  }

  # IBKR TWS/IB Gateway paper trading port
  egress {
    description = "IBKR paper trading (port 4002)"
    from_port   = 4002
    to_port     = 4002
    protocol    = "tcp"
    cidr_blocks = ["0.0.0.0/0"]
  }

  # DNS
  egress {
    description = "DNS UDP"
    from_port   = 53
    to_port     = 53
    protocol    = "udp"
    cidr_blocks = ["0.0.0.0/0"]
  }

  tags = merge(local.tags, { Name = "optionsr-${var.environment}-ec2-sg" })
}

# ---------- IAM Instance Role ----------
# TODO IAM SCOPE: This role grants broad S3 + Secrets Manager access.
# Post-live-trading, tighten to specific resource ARNs:
#   s3:GetObject on optionsr-data/*, optionsr-logs/*, optionsr-cemetery/*
#   secretsmanager:GetSecretValue on optionsr/* ARNs only

resource "aws_iam_role" "ec2" {
  name = "optionsr-${var.environment}-ec2-role"
  assume_role_policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Effect    = "Allow"
      Principal = { Service = "ec2.amazonaws.com" }
      Action    = "sts:AssumeRole"
    }]
  })
  tags = local.tags
}

resource "aws_iam_role_policy" "ec2_s3" {
  name = "optionsr-${var.environment}-ec2-s3"
  role = aws_iam_role.ec2.id
  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [
      {
        Sid    = "S3ReadWrite"
        Effect = "Allow"
        Action = [
          "s3:GetObject",
          "s3:PutObject",
          "s3:DeleteObject",
          "s3:ListBucket",
          "s3:GetBucketLocation",
        ]
        # TODO: scope down to specific bucket ARNs post-bootstrap
        Resource = [
          "arn:aws:s3:::optionsr-data-*",
          "arn:aws:s3:::optionsr-data-*/*",
          "arn:aws:s3:::optionsr-logs-*",
          "arn:aws:s3:::optionsr-logs-*/*",
          "arn:aws:s3:::optionsr-cemetery-*",
          "arn:aws:s3:::optionsr-cemetery-*/*",
        ]
      },
    ]
  })
}

resource "aws_iam_role_policy" "ec2_secrets" {
  name = "optionsr-${var.environment}-ec2-secrets"
  role = aws_iam_role.ec2.id
  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [
      {
        Sid    = "SecretsManagerRead"
        Effect = "Allow"
        Action = [
          "secretsmanager:GetSecretValue",
          "secretsmanager:DescribeSecret",
        ]
        Resource = ["arn:aws:secretsmanager:${var.region}:*:secret:optionsr/*"]
      },
    ]
  })
}

resource "aws_iam_role_policy" "ec2_cloudwatch" {
  name = "optionsr-${var.environment}-ec2-cloudwatch"
  role = aws_iam_role.ec2.id
  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [
      {
        Sid    = "CloudWatchLogsWrite"
        Effect = "Allow"
        Action = [
          "logs:CreateLogGroup",
          "logs:CreateLogStream",
          "logs:PutLogEvents",
          "logs:DescribeLogStreams",
          "logs:DescribeLogGroups",
        ]
        Resource = ["arn:aws:logs:${var.region}:*:log-group:/optionsr/*"]
      },
      {
        Sid    = "CloudWatchMetricsPush"
        Effect = "Allow"
        Action = [
          "cloudwatch:PutMetricData",
          "cloudwatch:GetMetricData",
          "cloudwatch:ListMetrics",
        ]
        Resource = ["*"]
      },
      {
        Sid    = "EC2DescribeForCWAgent"
        Effect = "Allow"
        Action = [
          "ec2:DescribeVolumes",
          "ec2:DescribeTags",
        ]
        Resource = ["*"]
      },
    ]
  })
}

resource "aws_iam_instance_profile" "ec2" {
  name = "optionsr-${var.environment}-ec2-profile"
  role = aws_iam_role.ec2.name
  tags = local.tags
}

# ---------- EC2 Instance ----------

resource "aws_instance" "this" {
  ami                    = var.ami_id
  instance_type          = var.instance_type
  key_name               = var.key_pair_name
  subnet_id              = var.subnet_id
  vpc_security_group_ids = [aws_security_group.ec2.id]
  iam_instance_profile   = aws_iam_instance_profile.ec2.name

  # Lock 14: 30 GB gp3 root volume
  root_block_device {
    volume_type           = "gp3"
    volume_size           = var.ebs_volume_size_gb
    encrypted             = true
    delete_on_termination = true
    tags                  = merge(local.tags, { Name = "optionsr-${var.environment}-root-vol" })
  }

  # ec2_bootstrap.sh is uploaded separately via scp by bootstrap.sh and
  # invoked here as user_data on first boot.
  user_data = base64encode(templatefile("${path.module}/user_data.sh.tpl", {
    environment        = var.environment
    region             = var.region
    github_repo_url    = var.github_repo_url
    github_secret_name = "optionsr/github/deploy_key"
    s3_logs_bucket     = var.s3_logs_bucket_name
  }))

  user_data_replace_on_change = false # prevent instance replacement on script edits

  metadata_options {
    http_endpoint               = "enabled"
    http_tokens                 = "required" # IMDSv2 only — security hardening
    http_put_response_hop_limit = 1
  }

  tags = merge(local.tags, { Name = "optionsr-${var.environment}-host" })

  lifecycle {
    # Prevent accidental instance replacement when only tags change
    ignore_changes = [user_data]
  }
}

# ---------- Elastic IP ----------
# Lock 14: Static IP required for IBKR allowlist.

resource "aws_eip" "this" {
  domain = "vpc"
  tags   = merge(local.tags, { Name = "optionsr-${var.environment}-eip" })
}

resource "aws_eip_association" "this" {
  instance_id   = aws_instance.this.id
  allocation_id = aws_eip.this.id
}
