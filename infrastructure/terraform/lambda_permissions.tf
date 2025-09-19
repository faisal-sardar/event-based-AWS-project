# ---------------------------------------------------
# Lambda Event Source Mappings: SQS → Lambda Trigger
# ---------------------------------------------------

locals {
  lambda_sqs_bindings = {
    # "deal-intake-trigger"      = "deal-processing-queue"      # ❌ DynamoDB stream, not SQS
    "deal-orchestrator"          = "deal-processing-queue"
    "s3-folder-creator"          = "folder-creation-queue"
    "contact-validator"          = "contact-validation-queue"
    "property-api-caller"        = "property-api-queue"
    "market-analysis-researcher" = "market-research-queue"
    "loan-request-summarizer"    = "loan-summary-queue"
    "property-data-summarizer"   = "property-summary-queue"
    "eligibility-analyzer"       = "eligibility-analysis-queue"
    "pricing-calculator"         = "pricing-calculation-queue"
    "quote-generator"            = "quote-generation-queue"
    "pdf-prefiller"              = "pdf-prefill-queue"
    "document-converter"         = "document-conversion-queue"
    "action-item-creator"        = "action-item-queue"
    "outlook-integration"        = "email-draft-queue"
    "error-handler"              = "error-queue"
    # "pipeline-status-monitor"   = "deal-processing-queue"      # ❌ scheduled by EventBridge
  }
}

resource "aws_lambda_event_source_mapping" "lambda_triggers" {
  for_each = local.lambda_sqs_bindings

  event_source_arn = aws_sqs_queue.main_queues[each.value].arn
  function_name    = aws_lambda_function.quote_lambdas[each.key].arn

  batch_size = 10
  enabled    = true
}
