output "positions_table_arn" {
  value = aws_dynamodb_table.positions.arn
}

output "positions_table_name" {
  value = aws_dynamodb_table.positions.name
}

output "orders_table_arn" {
  value = aws_dynamodb_table.orders.arn
}

output "orders_table_name" {
  value = aws_dynamodb_table.orders.name
}

output "hypothesis_runs_table_arn" {
  value = aws_dynamodb_table.hypothesis_runs.arn
}

output "hypothesis_runs_table_name" {
  value = aws_dynamodb_table.hypothesis_runs.name
}

output "all_table_arns" {
  value = [
    aws_dynamodb_table.positions.arn,
    "${aws_dynamodb_table.positions.arn}/index/*",
    aws_dynamodb_table.orders.arn,
    "${aws_dynamodb_table.orders.arn}/index/*",
    aws_dynamodb_table.hypothesis_runs.arn,
    "${aws_dynamodb_table.hypothesis_runs.arn}/index/*",
  ]
}
