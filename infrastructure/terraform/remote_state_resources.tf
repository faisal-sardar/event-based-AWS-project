#############################################
# Remote state backend (OPTIONAL in this root)
# Gate with var.manage_backend_resources
#############################################

locals {
  state_bucket_name = "quote-engine-tf-state" # must match backend.tf
  lock_table_name   = "quote-engine-tf-locks" # must match backend.tf
}

resource "aws_s3_bucket" "tf_state" {
  count         = var.manage_backend_resources ? 1 : 0
  bucket        = local.state_bucket_name
  force_destroy = true

  tags = {
    Name        = "Terraform Remote State Bucket"
    Environment = var.environment
  }
}

resource "aws_s3_bucket_public_access_block" "tf_state" {
  count                   = var.manage_backend_resources ? 1 : 0
  bucket                  = aws_s3_bucket.tf_state[0].id
  block_public_acls       = true
  block_public_policy     = true
  ignore_public_acls      = true
  restrict_public_buckets = true
}

resource "aws_s3_bucket_versioning" "tf_state" {
  count  = var.manage_backend_resources ? 1 : 0
  bucket = aws_s3_bucket.tf_state[0].id
  versioning_configuration { status = "Enabled" }
}

resource "aws_s3_bucket_server_side_encryption_configuration" "tf_state" {
  count  = var.manage_backend_resources ? 1 : 0
  bucket = aws_s3_bucket.tf_state[0].id
  rule {
    apply_server_side_encryption_by_default { sse_algorithm = "AES256" }
  }
}

resource "aws_s3_bucket_lifecycle_configuration" "tf_state" {
  count  = var.manage_backend_resources ? 1 : 0
  bucket = aws_s3_bucket.tf_state[0].id

  rule {
    id     = "expire-noncurrent-versions"
    status = "Enabled"
    filter {}
    noncurrent_version_expiration { noncurrent_days = 30 }
  }

  depends_on = [
    aws_s3_bucket_versioning.tf_state,
    aws_s3_bucket_server_side_encryption_configuration.tf_state,
    aws_s3_bucket_public_access_block.tf_state
  ]
}

resource "aws_s3_bucket_policy" "tf_state_tls_only" {
  count  = var.manage_backend_resources ? 1 : 0
  bucket = aws_s3_bucket.tf_state[0].id
  policy = jsonencode({
    Version = "2012-10-17",
    Statement = [{
      Sid       = "DenyInsecureTransport",
      Effect    = "Deny",
      Principal = "*",
      Action    = "s3:*",
      Resource = [
        aws_s3_bucket.tf_state[0].arn,
        "${aws_s3_bucket.tf_state[0].arn}/*"
      ],
      Condition = {
        Bool = { "aws:SecureTransport" : "false" }
      }
    }]
  })
}

resource "aws_dynamodb_table" "tf_lock" {
  count        = var.manage_backend_resources ? 1 : 0
  name         = local.lock_table_name
  billing_mode = "PAY_PER_REQUEST"
  hash_key     = "LockID"

  attribute {
    name = "LockID"
    type = "S"
  }

  point_in_time_recovery { enabled = true }

  tags = {
    Name        = "Terraform Lock Table"
    Environment = var.environment
  }
}
