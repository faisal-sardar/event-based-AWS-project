region      = "us-east-1"
environment = "dev"

# S3 buckets
log_bucket = "quote-engine-dev-logs" # created by Terraform (main.tf)
s3_bucket  = "deal-engine-prod"      # existing “deals” bucket used by the code (S3_BUCKET)

# Naming
project_prefix = "quote-engine"

# Optional: set this if you published the wkhtmltopdf layer
# wkhtmltopdf_layer_arn = "arn:aws:lambda:us-east-1:123456789012:layer:wkhtmltopdf:1"
