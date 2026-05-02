locals {
  tags = merge(var.tags, { Module = "ib_gateway" })
}

# Latest Amazon Linux 2023 ARM AMI is unsuitable here — IB Gateway has no
# arm64 build. Stick to x86_64 for this host only.
data "aws_ami" "al2023" {
  most_recent = true
  owners      = ["amazon"]

  filter {
    name   = "name"
    values = ["al2023-ami-*-x86_64"]
  }
  filter {
    name   = "virtualization-type"
    values = ["hvm"]
  }
}

# ---------- IAM ----------
data "aws_iam_policy_document" "assume" {
  statement {
    actions = ["sts:AssumeRole"]
    principals {
      type        = "Service"
      identifiers = ["ec2.amazonaws.com"]
    }
  }
}

resource "aws_iam_role" "ib_gateway" {
  name               = "optionsr-prod-ib-gateway"
  assume_role_policy = data.aws_iam_policy_document.assume.json
  tags               = local.tags
}

# SSM Session Manager so we can land on the host without SSH keys / public IPs.
resource "aws_iam_role_policy_attachment" "ssm" {
  role       = aws_iam_role.ib_gateway.name
  policy_arn = "arn:aws:iam::aws:policy/AmazonSSMManagedInstanceCore"
}

# CloudWatch agent.
resource "aws_iam_role_policy_attachment" "cw_agent" {
  role       = aws_iam_role.ib_gateway.name
  policy_arn = "arn:aws:iam::aws:policy/CloudWatchAgentServerPolicy"
}

# Read paper IBKR creds only — narrowly scoped to the two ARNs.
data "aws_iam_policy_document" "secrets_read" {
  statement {
    actions = ["secretsmanager:GetSecretValue"]
    resources = [
      var.ibkr_username_secret_arn,
      var.ibkr_password_secret_arn,
    ]
  }
}

resource "aws_iam_role_policy" "secrets_read" {
  name   = "ibkr-paper-secrets-read"
  role   = aws_iam_role.ib_gateway.id
  policy = data.aws_iam_policy_document.secrets_read.json
}

resource "aws_iam_instance_profile" "ib_gateway" {
  name = "optionsr-prod-ib-gateway"
  role = aws_iam_role.ib_gateway.name
  tags = local.tags
}

# ---------- EC2 instance ----------
resource "aws_instance" "ib_gateway" {
  ami                         = data.aws_ami.al2023.id
  instance_type               = var.instance_type
  subnet_id                   = var.subnet_id
  vpc_security_group_ids      = [var.security_group_id]
  iam_instance_profile        = aws_iam_instance_profile.ib_gateway.name
  associate_public_ip_address = false
  key_name                    = var.ssh_key_name == "" ? null : var.ssh_key_name

  user_data = templatefile("${path.module}/user_data.sh.tpl", {
    region                   = data.aws_region.current.name
    ibkr_username_secret_arn = var.ibkr_username_secret_arn
    ibkr_password_secret_arn = var.ibkr_password_secret_arn
  })

  metadata_options {
    http_endpoint               = "enabled"
    http_tokens                 = "required"
    http_put_response_hop_limit = 2
  }

  root_block_device {
    volume_type           = "gp3"
    volume_size           = var.ebs_size_gb
    encrypted             = true
    delete_on_termination = true
    tags                  = merge(local.tags, { Name = "optionsr-prod-ib-gateway-root" })
  }

  tags = merge(local.tags, { Name = "optionsr-prod-ib-gateway" })

  lifecycle {
    ignore_changes = [ami, user_data]
  }
}

resource "aws_eip" "ib_gateway" {
  count    = var.allocate_eip ? 1 : 0
  instance = aws_instance.ib_gateway.id
  domain   = "vpc"
  tags     = merge(local.tags, { Name = "optionsr-prod-ib-gateway-eip" })
}

data "aws_region" "current" {}
