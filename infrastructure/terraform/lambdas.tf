# -------------------------------------
# Lambda Function Definitions + IAM Role
# -------------------------------------

locals {
  lambda_functions = [
    "s3-folder-creator",
    "contact-validator",
    "property-api-caller",
    "market-analysis-researcher",
    "loan-request-summarizer",
    "property-data-summarizer",
    "eligibility-analyzer",
    "pricing-calculator",
    "quote-generator",
    "pdf-prefiller",
    "document-converter",
    "action-item-creator",
    "outlook-integration",
    "error-handler",
    "deal-intake-trigger",
    "deal-orchestrator",
    "pipeline-status-monitor",
  ]

  # Per-function resource overrides
  lambda_timeouts = {
    for n in local.lambda_functions : n => 30
  }
  lambda_memory = {
    for n in local.lambda_functions : n => 256
  }

  # Heavier functions
  lambda_timeouts_overrides = {
    "document-converter" = 90
    "quote-generator"    = 90
  }
  lambda_memory_overrides = {
    "document-converter" = 512
    "quote-generator"    = 512
  }

  # Merge defaults + overrides
  eff_timeouts = merge(local.lambda_timeouts, local.lambda_timeouts_overrides)
  eff_memory   = merge(local.lambda_memory, local.lambda_memory_overrides)

  # Optional layers (wkhtmltopdf) per function
  layers_by_lambda = {
    "document-converter" = var.wkhtmltopdf_layer_arn == null ? [] : [var.wkhtmltopdf_layer_arn]
    "quote-generator"    = var.wkhtmltopdf_layer_arn == null ? [] : [var.wkhtmltopdf_layer_arn]
  }
}

# -------------------------------------
# IAM Role for Lambda Execution
# -------------------------------------

resource "aws_iam_role" "lambda_exec_role" {
  name = "${var.project_prefix}-${var.environment}-lambda-exec"

  assume_role_policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Effect    = "Allow"
      Principal = { Service = "lambda.amazonaws.com" }
      Action    = "sts:AssumeRole"
    }]
  })

  tags = {
    Name        = "${var.project_prefix}-${var.environment}-lambda-exec"
    Project     = var.project_prefix
    Environment = var.environment
  }
}

resource "aws_iam_role_policy_attachment" "basic_execution_role" {
  policy_arn = "arn:aws:iam::aws:policy/service-role/AWSLambdaBasicExecutionRole"
  role       = aws_iam_role.lambda_exec_role.name
}

resource "aws_iam_role_policy_attachment" "s3_full_access" {
  policy_arn = "arn:aws:iam::aws:policy/AmazonS3FullAccess"
  role       = aws_iam_role.lambda_exec_role.name
}

resource "aws_iam_role_policy_attachment" "sqs_full_access" {
  policy_arn = "arn:aws:iam::aws:policy/AmazonSQSFullAccess"
  role       = aws_iam_role.lambda_exec_role.name
}

resource "aws_iam_role_policy_attachment" "secrets_manager_read_write" {
  policy_arn = "arn:aws:iam::aws:policy/SecretsManagerReadWrite"
  role       = aws_iam_role.lambda_exec_role.name
}

# -------------------------------------
# Lambda Functions
# -------------------------------------

resource "aws_lambda_function" "quote_lambdas" {
  for_each = { for name in local.lambda_functions : name => name }

  function_name = "${var.project_prefix}-${var.environment}-${each.key}"
  runtime       = "python3.11"
  architectures = ["x86_64"] # wkhtmltopdf compatibility
  handler       = "handler.lambda_handler"
  role          = aws_iam_role.lambda_exec_role.arn

  timeout     = lookup(local.eff_timeouts, each.key, 30)
  memory_size = lookup(local.eff_memory, each.key, 256)

  filename         = data.archive_file.lambda_placeholder.output_path
  source_code_hash = data.archive_file.lambda_placeholder.output_base64sha256

  # Attach layers when defined for this lambda
  layers = lookup(local.layers_by_lambda, each.key, [])

  environment {
    variables = {
      # Core
      ENV_MODE = "LAMBDA"
      REGION   = var.region

      # Buckets
      S3_BUCKET  = var.s3_bucket
      LOG_BUCKET = var.log_bucket

      # Secrets (names, not ARNs — Secrets Manager accepts either)
      DB_SECRET_NAME    = var.db_secret_name
      GRAPH_SECRET_NAME = var.graph_secret_name

      # Outlook helper expects this for user lookup (your lambda also reads this)
      EMAIL_ARCHIVE_API_SECRET_NAME = var.graph_secret_name

      # Optional: bag of API keys (if you have one). Leave blank if not used.
      API_KEYS_SECRET_NAME = var.api_keys_secret_name != null ? var.api_keys_secret_name : ""


      # SQS URLs (used by shared.sqs_utils QUEUE_MAP)
      DEAL_PROCESSING_QUEUE_URL      = aws_sqs_queue.main_queues["deal-processing-queue"].id
      FOLDER_CREATION_QUEUE_URL      = aws_sqs_queue.main_queues["folder-creation-queue"].id
      CONTACT_VALIDATION_QUEUE_URL   = aws_sqs_queue.main_queues["contact-validation-queue"].id
      PROPERTY_API_QUEUE_URL         = aws_sqs_queue.main_queues["property-api-queue"].id
      MARKET_RESEARCH_QUEUE_URL      = aws_sqs_queue.main_queues["market-research-queue"].id
      LOAN_SUMMARY_QUEUE_URL         = aws_sqs_queue.main_queues["loan-summary-queue"].id
      PROPERTY_SUMMARY_QUEUE_URL     = aws_sqs_queue.main_queues["property-summary-queue"].id
      ELIGIBILITY_ANALYSIS_QUEUE_URL = aws_sqs_queue.main_queues["eligibility-analysis-queue"].id
      PRICING_CALCULATION_QUEUE_URL  = aws_sqs_queue.main_queues["pricing-calculation-queue"].id
      QUOTE_GENERATION_QUEUE_URL     = aws_sqs_queue.main_queues["quote-generation-queue"].id
      PDF_PREFILL_QUEUE_URL          = aws_sqs_queue.main_queues["pdf-prefill-queue"].id
      DOCUMENT_CONVERSION_QUEUE_URL  = aws_sqs_queue.main_queues["document-conversion-queue"].id
      ACTION_ITEM_QUEUE_URL          = aws_sqs_queue.main_queues["action-item-queue"].id
      EMAIL_DRAFT_QUEUE_URL          = aws_sqs_queue.main_queues["email-draft-queue"].id

      # Use DLQ as simple error sink for now
      ERROR_QUEUE_URL = aws_sqs_queue.main_queues["error-queue"].id
      ERROR_DLQ_URL   = aws_sqs_queue.error_dlq.id
      # wkhtmltopdf binary (layer puts it at /opt/bin)
      WKHTMLTOPDF_PATH = "/opt/bin/wkhtmltopdf"
    }
  }

  tags = {
    Project     = var.project_prefix
    Lambda      = each.key
    Environment = var.environment
  }


  lifecycle {
    create_before_destroy = true
    ignore_changes = [
      filename,
      s3_bucket,
      s3_key,
      s3_object_version,
      image_uri,
      source_code_hash
    ]
  }

  depends_on = [
    aws_iam_role.lambda_exec_role,
    aws_sqs_queue.main_queues["deal-processing-queue"],
  ]
}
