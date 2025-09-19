# ------------------------------------------------------------
# EventBridge (CloudWatch Events) schedules
# ------------------------------------------------------------

variable "pipeline_status_schedule" {
  description = "EventBridge schedule expression for pipeline-status-monitor"
  type        = string
  # e.g., "rate(5 minutes)" or "cron(0/5 * * * ? *)"
  default = "rate(5 minutes)"
}

# Rule: run the pipeline-status-monitor Lambda on a schedule
resource "aws_cloudwatch_event_rule" "pipeline_status" {
  name                = "${var.project_prefix}-${var.environment}-pipeline-status-monitor"
  description         = "Periodic check for stuck deals and requeue"
  schedule_expression = var.pipeline_status_schedule


}

# Target: the Lambda function
resource "aws_cloudwatch_event_target" "pipeline_status_target" {
  rule      = aws_cloudwatch_event_rule.pipeline_status.name
  target_id = "pipeline-status-monitor"
  arn       = aws_lambda_function.quote_lambdas["pipeline-status-monitor"].arn

  # Optional but useful: DLQ + retry policy
  dead_letter_config {
    arn = aws_sqs_queue.error_dlq.arn
  }

  retry_policy {
    maximum_event_age_in_seconds = 3600 # 1 hour
    maximum_retry_attempts       = 2
  }
}

# Allow EventBridge to invoke the Lambda
resource "aws_lambda_permission" "allow_events_pipeline_status" {
  statement_id  = "AllowExecutionFromEventBridgePipelineStatus"
  action        = "lambda:InvokeFunction"
  function_name = aws_lambda_function.quote_lambdas["pipeline-status-monitor"].function_name
  principal     = "events.amazonaws.com"
  source_arn    = aws_cloudwatch_event_rule.pipeline_status.arn
}
