locals {
  tags = merge(var.tags, { Module = "state_store" })
}

# ---------- Positions ----------
# PK = "account#timestamp" so the same account history is colocated and
# query-by-account is a single partition scan with sort-key range filter.
resource "aws_dynamodb_table" "positions" {
  name         = "optionsr-positions"
  billing_mode = "PAY_PER_REQUEST"
  hash_key     = "account_ts"

  attribute {
    name = "account_ts"
    type = "S"
  }

  point_in_time_recovery {
    enabled = true
  }

  server_side_encryption {
    enabled = true
  }

  tags = merge(local.tags, { Name = "optionsr-positions" })
}

# ---------- Orders ----------
# PK = order_id (the agent-side UUID). GSI on perm_id so reconciliation can
# look up by the IBKR-assigned permanent order number.
resource "aws_dynamodb_table" "orders" {
  name         = "optionsr-orders"
  billing_mode = "PAY_PER_REQUEST"
  hash_key     = "order_id"

  attribute {
    name = "order_id"
    type = "S"
  }

  attribute {
    name = "perm_id"
    type = "S"
  }

  global_secondary_index {
    name            = "perm_id-index"
    hash_key        = "perm_id"
    projection_type = "ALL"
  }

  point_in_time_recovery {
    enabled = true
  }

  server_side_encryption {
    enabled = true
  }

  tags = merge(local.tags, { Name = "optionsr-orders" })
}

# ---------- Hypothesis runs ----------
# PK = run_id (sweep UUID). Sort key = created_at so a per-sleeve history
# query orders chronologically without an extra index.
resource "aws_dynamodb_table" "hypothesis_runs" {
  name         = "optionsr-hypothesis-runs"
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

  point_in_time_recovery {
    enabled = true
  }

  server_side_encryption {
    enabled = true
  }

  tags = merge(local.tags, { Name = "optionsr-hypothesis-runs" })
}
