locals {
  tags = merge(var.tags, { Module = "ecs_fargate" })

  # Per Phase 3 task-definition matrix (roadmap §4.3). Sleeve scanners are
  # baked into the hypothesis container until Lock 19 lands.
  agents = {
    scanner = {
      cpu    = 256
      memory = 512
      image  = "scanner-agent:latest"
    }
    execution = {
      cpu    = 512
      memory = 1024
      image  = "execution-agent:latest"
    }
    risk = {
      cpu    = 512
      memory = 1024
      image  = "risk-agent:latest"
    }
    hypothesis = {
      cpu    = 512
      memory = 1024
      image  = "hypothesis-agent:latest"
    }
  }
}

data "aws_caller_identity" "current" {}
data "aws_region" "current" {}

# ---------- Cluster ----------
resource "aws_ecs_cluster" "this" {
  name = var.cluster_name

  setting {
    name  = "containerInsights"
    value = "enabled"
  }

  tags = merge(local.tags, { Name = var.cluster_name })
}

resource "aws_ecs_cluster_capacity_providers" "this" {
  cluster_name       = aws_ecs_cluster.this.name
  capacity_providers = ["FARGATE", "FARGATE_SPOT"]

  default_capacity_provider_strategy {
    capacity_provider = "FARGATE"
    weight            = 1
  }
}

# ---------- Log groups (one per agent) ----------
resource "aws_cloudwatch_log_group" "agent" {
  for_each          = local.agents
  name              = "/optionsr/prod/${each.key}"
  retention_in_days = var.log_retention_days
  tags              = merge(local.tags, { Agent = each.key })
}

# ---------- IAM: execution role (pull image, write logs, read secrets) ----------
data "aws_iam_policy_document" "ecs_assume" {
  statement {
    actions = ["sts:AssumeRole"]
    principals {
      type        = "Service"
      identifiers = ["ecs-tasks.amazonaws.com"]
    }
  }
}

resource "aws_iam_role" "execution" {
  name               = "${var.cluster_name}-task-execution"
  assume_role_policy = data.aws_iam_policy_document.ecs_assume.json
  tags               = local.tags
}

resource "aws_iam_role_policy_attachment" "execution_managed" {
  role       = aws_iam_role.execution.name
  policy_arn = "arn:aws:iam::aws:policy/service-role/AmazonECSTaskExecutionRolePolicy"
}

# Execution role also needs to read secrets so it can hydrate `secrets`
# blocks in the container definition at task-launch time.
data "aws_iam_policy_document" "execution_secrets" {
  statement {
    actions   = ["secretsmanager:GetSecretValue"]
    resources = values(var.secret_arns)
  }
}

resource "aws_iam_role_policy" "execution_secrets" {
  name   = "secrets-read"
  role   = aws_iam_role.execution.id
  policy = data.aws_iam_policy_document.execution_secrets.json
}

# ---------- IAM: per-agent task roles (narrow) ----------

# Common policy fragments used by multiple agents.
data "aws_iam_policy_document" "research_bucket_read" {
  statement {
    actions = [
      "s3:GetObject",
      "s3:ListBucket",
      "s3:GetBucketLocation",
    ]
    resources = [
      var.research_artifacts_bucket_arn,
      "${var.research_artifacts_bucket_arn}/*",
    ]
  }
}

data "aws_iam_policy_document" "secrets_read_ibkr" {
  statement {
    actions = ["secretsmanager:GetSecretValue"]
    resources = [
      var.secret_arns["ibkr_username"],
      var.secret_arns["ibkr_password"],
    ]
  }
}

data "aws_iam_policy_document" "secrets_read_thetadata" {
  statement {
    actions   = ["secretsmanager:GetSecretValue"]
    resources = [var.secret_arns["thetadata_token"]]
  }
}

data "aws_iam_policy_document" "secrets_read_modal" {
  statement {
    actions = ["secretsmanager:GetSecretValue"]
    resources = [
      var.secret_arns["modal_token_id"],
      var.secret_arns["modal_token_secret"],
    ]
  }
}

data "aws_iam_policy_document" "dynamo_rw" {
  statement {
    actions = [
      "dynamodb:GetItem",
      "dynamodb:PutItem",
      "dynamodb:UpdateItem",
      "dynamodb:DeleteItem",
      "dynamodb:Query",
      "dynamodb:BatchGetItem",
      "dynamodb:BatchWriteItem",
    ]
    resources = var.dynamodb_table_arns
  }
}

# Per-agent role + inline policies.
resource "aws_iam_role" "task" {
  for_each           = local.agents
  name               = "${var.cluster_name}-${each.key}-task"
  assume_role_policy = data.aws_iam_policy_document.ecs_assume.json
  tags               = merge(local.tags, { Agent = each.key })
}

# scanner-agent: research bucket read, no secrets (scanner is data-only)
resource "aws_iam_role_policy" "scanner_bucket" {
  name   = "research-bucket-read"
  role   = aws_iam_role.task["scanner"].id
  policy = data.aws_iam_policy_document.research_bucket_read.json
}

# execution-agent: IBKR creds read, dynamo orders/positions rw
resource "aws_iam_role_policy" "execution_ibkr" {
  name   = "ibkr-secrets-read"
  role   = aws_iam_role.task["execution"].id
  policy = data.aws_iam_policy_document.secrets_read_ibkr.json
}

resource "aws_iam_role_policy" "execution_dynamo" {
  name   = "dynamo-rw"
  role   = aws_iam_role.task["execution"].id
  policy = data.aws_iam_policy_document.dynamo_rw.json
}

# risk-agent: dynamo read on positions/orders, no secrets needed
resource "aws_iam_role_policy" "risk_dynamo" {
  name   = "dynamo-rw"
  role   = aws_iam_role.task["risk"].id
  policy = data.aws_iam_policy_document.dynamo_rw.json
}

# hypothesis-agent: ThetaData + Modal secrets, dynamo runs rw, research bucket
resource "aws_iam_role_policy" "hypothesis_thetadata" {
  name   = "thetadata-read"
  role   = aws_iam_role.task["hypothesis"].id
  policy = data.aws_iam_policy_document.secrets_read_thetadata.json
}

resource "aws_iam_role_policy" "hypothesis_modal" {
  name   = "modal-read"
  role   = aws_iam_role.task["hypothesis"].id
  policy = data.aws_iam_policy_document.secrets_read_modal.json
}

resource "aws_iam_role_policy" "hypothesis_dynamo" {
  name   = "dynamo-rw"
  role   = aws_iam_role.task["hypothesis"].id
  policy = data.aws_iam_policy_document.dynamo_rw.json
}

resource "aws_iam_role_policy" "hypothesis_bucket" {
  name   = "research-bucket-read"
  role   = aws_iam_role.task["hypothesis"].id
  policy = data.aws_iam_policy_document.research_bucket_read.json
}

# ---------- Task definitions ----------
resource "aws_ecs_task_definition" "agent" {
  for_each = local.agents

  family                   = "${var.cluster_name}-${each.key}"
  cpu                      = each.value.cpu
  memory                   = each.value.memory
  network_mode             = "awsvpc"
  requires_compatibilities = ["FARGATE"]
  execution_role_arn       = aws_iam_role.execution.arn
  task_role_arn            = aws_iam_role.task[each.key].arn

  runtime_platform {
    cpu_architecture        = "ARM64"
    operating_system_family = "LINUX"
  }

  container_definitions = jsonencode([
    {
      name      = each.key
      image     = "${data.aws_caller_identity.current.account_id}.dkr.ecr.${data.aws_region.current.name}.amazonaws.com/optionsr/${each.value.image}"
      essential = true
      environment = concat(
        [
          { name = "OPTIONSR_ENV", value = "prod" },
          { name = "AGENT_NAME", value = each.key },
          { name = "AWS_REGION", value = data.aws_region.current.name },
        ],
        each.key == "execution" ? [
          { name = "IBKR_HOST", value = var.ib_gateway_private_ip },
          { name = "IBKR_PORT", value = "4002" },
          { name = "IBKR_TRADING_MODE", value = "paper" },
        ] : [],
      )
      secrets = each.key == "execution" ? [
        { name = "IBKR_USERNAME", valueFrom = var.secret_arns["ibkr_username"] },
        { name = "IBKR_PASSWORD", valueFrom = var.secret_arns["ibkr_password"] },
        ] : each.key == "hypothesis" ? [
        { name = "THETADATA_TOKEN", valueFrom = var.secret_arns["thetadata_token"] },
        { name = "MODAL_TOKEN_ID", valueFrom = var.secret_arns["modal_token_id"] },
        { name = "MODAL_TOKEN_SECRET", valueFrom = var.secret_arns["modal_token_secret"] },
      ] : []
      logConfiguration = {
        logDriver = "awslogs"
        options = {
          awslogs-group         = aws_cloudwatch_log_group.agent[each.key].name
          awslogs-region        = data.aws_region.current.name
          awslogs-stream-prefix = each.key
        }
      }
    }
  ])

  tags = merge(local.tags, { Agent = each.key })
}
