# -----------------------------
# General Configuration
# -----------------------------
variable "region" {
  description = "AWS region where resources will be deployed (e.g., us-east-1)"
  type        = string
}

variable "environment" {
  description = "Deployment environment name (e.g., dev, staging, prod)"
  type        = string
  default     = "prod"
}

# -----------------------------
# S3 Buckets
# -----------------------------
variable "log_bucket" {
  description = "S3 bucket name where Lambda logs will be stored"
  type        = string
}

variable "s3_bucket" {
  description = "Primary application bucket used by Lambdas for reads/writes (S3_BUCKET)"
  type        = string
}

# -----------------------------
# Naming
# -----------------------------
variable "project_prefix" {
  description = "Prefix for resource naming (used in tags, SQS names, etc.)"
  type        = string
  default     = "quote-engine"
}

# -----------------------------
# Lambda Packaging / Layers
# -----------------------------
variable "lambda_zip_dir" {
  description = "Directory containing the per-function deployment zips"
  type        = string
  default     = "../../deploy/manual"
}

variable "wkhtmltopdf_layer_arn" {
  description = "ARN of the wkhtmltopdf Lambda layer (optional). If unset, no layer is attached."
  type        = string
  default     = null
}

variable "manage_backend_resources" {
  description = "Create/own the remote backend resources (S3 bucket + DynamoDB lock) from this root."
  type        = bool
  default     = false
}