# -------------------------------
# DynamoDB: Deals intake table
# -------------------------------
resource "aws_dynamodb_table" "deals" {
  name         = "${var.project_prefix}-${var.environment}-deals"
  billing_mode = "PAY_PER_REQUEST"

  hash_key = "deal_id"

  attribute {
    name = "deal_id"
    type = "S"
  }

  # Enable streams so deal-intake-trigger can react to INSERT/MODIFY
  stream_enabled   = true
  stream_view_type = "NEW_AND_OLD_IMAGES"

  tags = {
    Project     = var.project_prefix
    Environment = var.environment
  }
}

# ----------------------------------------------------------------
# Let the Lambda read from DynamoDB Streams (managed policy)
# ----------------------------------------------------------------
resource "aws_iam_role_policy_attachment" "lambda_ddb_streams" {
  role       = aws_iam_role.lambda_exec_role.name
  policy_arn = "arn:aws:iam::aws:policy/service-role/AWSLambdaDynamoDBExecutionRole"
}

# ----------------------------------------------------------------
# Event source mapping: DynamoDB Stream -> deal-intake-trigger
# ----------------------------------------------------------------
resource "aws_lambda_event_source_mapping" "deals_stream_to_lambda" {
  event_source_arn = aws_dynamodb_table.deals.stream_arn
  function_name    = aws_lambda_function.quote_lambdas["deal-intake-trigger"].arn

  starting_position                  = "LATEST"
  batch_size                         = 100
  maximum_batching_window_in_seconds = 1
  enabled                            = true
}
