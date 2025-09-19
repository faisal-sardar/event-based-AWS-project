# -------------------------------
# Lambda outputs (as a map)
# -------------------------------
output "lambda_functions" {
  description = "Lambda name → {name, arn, role_arn}"
  value = {
    for k, f in aws_lambda_function.quote_lambdas :
    k => {
      name     = f.function_name
      arn      = f.arn
      role_arn = f.role
    }
  }
}

# Keep list-style outputs if you like them, but these are optional now
output "lambda_function_names" {
  description = "Deployed Lambda function names"
  value       = [for _, f in aws_lambda_function.quote_lambdas : f.function_name]
}

output "lambda_function_arns" {
  description = "Lambda function ARNs"
  value       = [for _, f in aws_lambda_function.quote_lambdas : f.arn]
}

# -------------------------------
# Lambda ↔ SQS event source mappings
# -------------------------------
output "event_source_mappings" {
  description = "Mapping key → UUID"
  value       = { for k, m in aws_lambda_event_source_mapping.lambda_triggers : k => m.uuid }
}

# -------------------------------
# IAM Role
# -------------------------------
output "lambda_execution_role_arn" {
  description = "ARN of the Lambda execution IAM role"
  value       = aws_iam_role.lambda_exec_role.arn
}

# -------------------------------
# S3 Logging Bucket
# -------------------------------
output "log_bucket_name" {
  description = "S3 bucket for Lambda logs"
  value       = aws_s3_bucket.lambda_logs.bucket
}

output "log_bucket_arn" {
  description = "S3 bucket ARN for Lambda logs"
  value       = aws_s3_bucket.lambda_logs.arn
}

# -------------------------------
# SQS Queues
# -------------------------------
output "sqs_queue_urls" {
  description = "Queue key → URL"
  value       = { for k, q in aws_sqs_queue.main_queues : k => q.id }
}

output "sqs_queue_arns" {
  description = "Queue key → ARN"
  value       = { for k, q in aws_sqs_queue.main_queues : k => q.arn }
}

output "error_dlq_url" {
  description = "Error DLQ URL"
  value       = aws_sqs_queue.error_dlq.id
}

output "error_dlq_arn" {
  description = "Error DLQ ARN"
  value       = aws_sqs_queue.error_dlq.arn
}

# -------------------------------
# Terraform Backend (Optional)
# -------------------------------

output "terraform_state_bucket" {
  description = "S3 bucket for storing Terraform state (optional)"
  value       = var.manage_backend_resources ? aws_s3_bucket.tf_state[0].id : "not_created_in_this_module"
}

output "terraform_lock_table" {
  description = "DynamoDB table for Terraform locking (optional)"
  value       = var.manage_backend_resources ? aws_dynamodb_table.tf_lock[0].name : "not_created_in_this_module"
}
