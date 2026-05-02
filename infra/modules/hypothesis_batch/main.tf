terraform {
  required_version = ">= 1.6.0"
  required_providers {
    aws = {
      source  = "hashicorp/aws"
      version = ">= 5.40"
    }
  }
}

# hypothesis_batch — Phase 6.
#
# AWS Batch (Spot Fargate, ARM64) compute environment + job queue + job
# definition. EventBridge cron(0 6 * * ? *) UTC = 02:00 ET. CloudWatch
# Logs. IAM with R/W on optionsr-hypothesis-runs DynamoDB and the
# research-artifacts S3 bucket; R on Modal + GitHub PAT in Secrets Manager.
#
# Auto-merge stays OFF on Hypothesis-Agent PRs. The stack assumes a
# pre-built ARM64 image at var.image_uri (built by CI from
# agents/hypothesis/Dockerfile).

locals {
  tags = merge(
    {
      Project    = "optionsr"
      Env        = var.environment
      ManagedBy  = "terraform"
      Phase      = "6"
      Subsystem  = "hypothesis"
    },
    var.tags,
  )
}

# ----------------------------------------------------------------------
# Networking is provided by the caller — we just consume subnets + sg.
# ----------------------------------------------------------------------

# ----------------------------------------------------------------------
# IAM — task role + execution role
# ----------------------------------------------------------------------

data "aws_iam_policy_document" "task_assume" {
  statement {
    actions = ["sts:AssumeRole"]
    principals {
      type        = "Service"
      identifiers = ["ecs-tasks.amazonaws.com"]
    }
  }
}

resource "aws_iam_role" "task" {
  name               = "${var.name_prefix}-task"
  assume_role_policy = data.aws_iam_policy_document.task_assume.json
  tags               = local.tags
}

resource "aws_iam_role" "execution" {
  name               = "${var.name_prefix}-execution"
  assume_role_policy = data.aws_iam_policy_document.task_assume.json
  tags               = local.tags
}

resource "aws_iam_role_policy_attachment" "execution_ecs" {
  role       = aws_iam_role.execution.name
  policy_arn = "arn:aws:iam::aws:policy/service-role/AmazonECSTaskExecutionRolePolicy"
}

data "aws_iam_policy_document" "task_inline" {
  # DynamoDB R/W on optionsr-hypothesis-runs only.
  statement {
    sid     = "DynamoDBHypothesisRuns"
    effect  = "Allow"
    actions = [
      "dynamodb:GetItem",
      "dynamodb:PutItem",
      "dynamodb:UpdateItem",
      "dynamodb:Query",
      "dynamodb:Scan",
    ]
    resources = [var.hypothesis_runs_table_arn]
  }

  # S3 R/W on the research-artifacts bucket only.
  statement {
    sid     = "S3ResearchArtifacts"
    effect  = "Allow"
    actions = [
      "s3:GetObject",
      "s3:PutObject",
      "s3:ListBucket",
    ]
    resources = [
      var.research_artifacts_bucket_arn,
      "${var.research_artifacts_bucket_arn}/*",
    ]
  }

  # Secrets Manager R on the named secrets only.
  statement {
    sid     = "SecretsManagerRead"
    effect  = "Allow"
    actions = ["secretsmanager:GetSecretValue"]
    resources = [
      var.modal_token_secret_arn,
      var.github_token_secret_arn,
      var.anthropic_token_secret_arn,
    ]
  }

  # CloudWatch Logs.
  statement {
    sid     = "Logs"
    effect  = "Allow"
    actions = [
      "logs:CreateLogStream",
      "logs:PutLogEvents",
    ]
    resources = ["${aws_cloudwatch_log_group.this.arn}:*"]
  }
}

resource "aws_iam_role_policy" "task_inline" {
  name   = "${var.name_prefix}-task-inline"
  role   = aws_iam_role.task.id
  policy = data.aws_iam_policy_document.task_inline.json
}

# ----------------------------------------------------------------------
# CloudWatch Logs
# ----------------------------------------------------------------------

resource "aws_cloudwatch_log_group" "this" {
  name              = "/optionsr/${var.environment}/hypothesis-nightly"
  retention_in_days = 90
  tags              = local.tags
}

# ----------------------------------------------------------------------
# AWS Batch — Spot Fargate ARM64
# ----------------------------------------------------------------------

resource "aws_batch_compute_environment" "this" {
  compute_environment_name = "${var.name_prefix}-ce"
  type                     = "MANAGED"
  service_role             = var.batch_service_role_arn

  compute_resources {
    type               = "FARGATE_SPOT"
    max_vcpus          = var.max_vcpus
    subnets            = var.subnet_ids
    security_group_ids = var.security_group_ids
  }

  tags = local.tags
}

resource "aws_batch_job_queue" "this" {
  name     = "${var.name_prefix}-queue"
  state    = "ENABLED"
  priority = 10

  compute_environment_order {
    order               = 1
    compute_environment = aws_batch_compute_environment.this.arn
  }

  tags = local.tags
}

resource "aws_batch_job_definition" "this" {
  name = "${var.name_prefix}-jobdef"
  type = "container"

  platform_capabilities = ["FARGATE"]

  retry_strategy {
    attempts = 1
  }

  timeout {
    attempt_duration_seconds = var.attempt_duration_seconds
  }

  container_properties = jsonencode({
    image            = var.image_uri
    jobRoleArn       = aws_iam_role.task.arn
    executionRoleArn = aws_iam_role.execution.arn

    resourceRequirements = [
      { type = "VCPU",   value = tostring(var.vcpus) },
      { type = "MEMORY", value = tostring(var.memory_mib) },
    ]

    runtimePlatform = {
      operatingSystemFamily = "LINUX"
      cpuArchitecture       = "ARM64"
    }

    logConfiguration = {
      logDriver = "awslogs"
      options = {
        "awslogs-group"         = aws_cloudwatch_log_group.this.name
        "awslogs-region"        = var.region
        "awslogs-stream-prefix" = "hypothesis"
      }
    }

    environment = [
      { name = "HYPOTHESIS_RUNS_TABLE",          value = var.hypothesis_runs_table_name },
      { name = "RESEARCH_ARTIFACTS_BUCKET",      value = var.research_artifacts_bucket_name },
      { name = "AWS_REGION",                     value = var.region },
      { name = "GITHUB_REPO",                    value = var.github_repo },
      { name = "OPTIONSR_VIX_BLACKOUT_CEILING",  value = "35" },
      { name = "OPTIONSR_PHASE",                 value = "6" },
    ]

    secrets = [
      { name = "MODAL_TOKEN_ID",     valueFrom = "${var.modal_token_secret_arn}:token_id::" },
      { name = "MODAL_TOKEN_SECRET", valueFrom = "${var.modal_token_secret_arn}:token_secret::" },
      { name = "GITHUB_TOKEN",       valueFrom = "${var.github_token_secret_arn}:token::" },
      { name = "ANTHROPIC_API_KEY",  valueFrom = "${var.anthropic_token_secret_arn}:api_key::" },
    ]
  })

  tags = local.tags
}

# ----------------------------------------------------------------------
# DynamoDB — optionsr-hypothesis-runs (created here so the module owns it)
# ----------------------------------------------------------------------

resource "aws_dynamodb_table" "runs" {
  count = var.create_runs_table ? 1 : 0

  name         = var.hypothesis_runs_table_name
  billing_mode = "PAY_PER_REQUEST"
  hash_key     = "run_id"
  range_key    = "created_at"

  attribute {
    name = "run_id"
    type = "S"
  }
  attribute {
    name = "created_at"
    type = "S"
  }
  attribute {
    name = "sleeve_id"
    type = "S"
  }

  global_secondary_index {
    name            = "by_sleeve"
    hash_key        = "sleeve_id"
    range_key       = "created_at"
    projection_type = "ALL"
  }

  point_in_time_recovery {
    enabled = true
  }

  tags = local.tags
}

# ----------------------------------------------------------------------
# EventBridge — nightly cron at 02:00 ET (06:00 UTC)
# ----------------------------------------------------------------------

resource "aws_cloudwatch_event_rule" "nightly" {
  name                = "${var.name_prefix}-nightly"
  description         = "Nightly hypothesis-agent sweep at 02:00 America/New_York."
  schedule_expression = var.schedule_expression
  state               = var.eventbridge_state
  tags                = local.tags
}

data "aws_iam_policy_document" "events_assume" {
  statement {
    actions = ["sts:AssumeRole"]
    principals {
      type        = "Service"
      identifiers = ["events.amazonaws.com"]
    }
  }
}

resource "aws_iam_role" "events" {
  name               = "${var.name_prefix}-events"
  assume_role_policy = data.aws_iam_policy_document.events_assume.json
  tags               = local.tags
}

data "aws_iam_policy_document" "events_inline" {
  statement {
    sid       = "BatchSubmitJob"
    effect    = "Allow"
    actions   = ["batch:SubmitJob"]
    resources = [
      aws_batch_job_definition.this.arn,
      aws_batch_job_queue.this.arn,
    ]
  }
}

resource "aws_iam_role_policy" "events_inline" {
  name   = "${var.name_prefix}-events-inline"
  role   = aws_iam_role.events.id
  policy = data.aws_iam_policy_document.events_inline.json
}

resource "aws_cloudwatch_event_target" "nightly" {
  rule     = aws_cloudwatch_event_rule.nightly.name
  arn      = aws_batch_job_queue.this.arn
  role_arn = aws_iam_role.events.arn

  batch_target {
    job_definition = aws_batch_job_definition.this.arn
    job_name       = "${var.name_prefix}-nightly"
  }
}
