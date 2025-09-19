#############################################
# sqs.tf — All SQS queues + shared DLQ
#############################################

# -------------------------------
# Dead Letter Queue (shared)
# -------------------------------
resource "aws_sqs_queue" "error_dlq" {
  name                      = "${var.project_prefix}-${var.environment}-error-dlq"
  message_retention_seconds = 1209600 # 14 days

  # SSE (AWS-managed key)
  kms_master_key_id = "alias/aws/sqs"

  tags = {
    Project     = var.project_prefix
    Environment = var.environment
    Purpose     = "DLQ"
  }
}

# -------------------------------
# Main Queues (fan-out pipeline)
# -------------------------------
locals {
  # Hyphenated names match your lambda_permissions.tf bindings
  sqs_queues = [
    "deal-processing-queue",
    "folder-creation-queue",
    "contact-validation-queue",
    "property-api-queue",
    "market-research-queue",
    "loan-summary-queue",
    "property-summary-queue",
    "eligibility-analysis-queue",
    "pricing-calculation-queue",
    "quote-generation-queue",
    "pdf-prefill-queue",
    "document-conversion-queue",
    "action-item-queue",
    "email-draft-queue",
    "error-queue" # dedicated error events queue (consumed by error-handler)
  ]
}

resource "aws_sqs_queue" "main_queues" {
  for_each = toset(local.sqs_queues)

  name = "${var.project_prefix}-${var.environment}-${each.key}"

  # Visibility timeout should be > Lambda timeout (we use 120s to cover 30–60s handlers)
  visibility_timeout_seconds = 120

  # Retention: 4d for normal queues; 14d for the error-queue
  message_retention_seconds = each.key == "error-queue" ? 1209600 : 345600

  # Long polling to reduce empty receives
  receive_wait_time_seconds = 10

  # DLQ for all queues EXCEPT the dedicated error-queue
  redrive_policy = each.key == "error-queue" ? null : jsonencode({
    deadLetterTargetArn = aws_sqs_queue.error_dlq.arn
    maxReceiveCount     = 5
  })

  # SSE (AWS-managed key)
  kms_master_key_id = "alias/aws/sqs"

  tags = {
    Project     = var.project_prefix
    Environment = var.environment
    Queue       = each.key
  }
}

