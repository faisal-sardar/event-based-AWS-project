terraform {
  required_providers {
    archive = {
      source  = "hashicorp/archive"
      version = "~> 2.6"
    }
  }
}

# Creates a ~300B zip with handler.py so Lambda can be created.
data "archive_file" "lambda_placeholder" {
  type        = "zip"
  output_path = "${path.module}/.placeholder/lambda_placeholder.zip"

  source {
    filename = "handler.py"
    content  = <<-PY
      def lambda_handler(event, context):
          return {"statusCode": 200, "body": "placeholder"}
    PY
  }
}
