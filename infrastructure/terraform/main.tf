provider "aws" {
  region = var.region

  default_tags {
    tags = {
      Project     = var.project_prefix
      Environment = var.environment
    }
  }
}

# -------------------------------
# S3 Bucket for Lambda Logs
# -------------------------------
resource "aws_s3_bucket" "lambda_logs" {
  bucket        = var.log_bucket
  force_destroy = true
}

# Required for provider v5 when using lifecycle rules/ACLs
resource "aws_s3_bucket_ownership_controls" "lambda_logs" {
  bucket = aws_s3_bucket.lambda_logs.id
  rule {
    object_ownership = "BucketOwnerPreferred"
  }
}

resource "aws_s3_bucket_public_access_block" "lambda_logs" {
  bucket                  = aws_s3_bucket.lambda_logs.id
  block_public_acls       = true
  block_public_policy     = true
  ignore_public_acls      = true
  restrict_public_buckets = true
}

resource "aws_s3_bucket_versioning" "lambda_logs" {
  bucket = aws_s3_bucket.lambda_logs.id
  versioning_configuration {
    status = "Enabled"
  }
}

resource "aws_s3_bucket_server_side_encryption_configuration" "lambda_logs" {
  bucket = aws_s3_bucket.lambda_logs.id
  rule {
    apply_server_side_encryption_by_default {
      sse_algorithm = "AES256"
    }
  }
}

# -------------------------------
# Lifecycle Rule: Auto-Expire Logs after 30 Days
# -------------------------------
resource "aws_s3_bucket_lifecycle_configuration" "log_expiry" {
  bucket = aws_s3_bucket.lambda_logs.id

  rule {
    id     = "expire-logs"
    status = "Enabled"

    filter {} # Applies to all objects

    expiration {
      days = 30
    }

    noncurrent_version_expiration {
      noncurrent_days = 30
    }
  }

  depends_on = [
    aws_s3_bucket_versioning.lambda_logs,
    aws_s3_bucket_server_side_encryption_configuration.lambda_logs,
    aws_s3_bucket_ownership_controls.lambda_logs
  ]
}

# Keep this output if you rely on it elsewhere (data source defined in secrets.tf)
output "secret_arns" {
  description = "ARNs of loaded secrets"
  value = {
    db       = data.aws_secretsmanager_secret.db.arn
    graph    = data.aws_secretsmanager_secret.graph.arn
    api_keys = try(data.aws_secretsmanager_secret.api_keys[0].arn, null)
  }
}
