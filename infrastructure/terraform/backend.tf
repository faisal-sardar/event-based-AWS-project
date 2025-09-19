terraform {
  required_version = ">= 1.3.0"

  backend "s3" {
    bucket = "quote-engine-tf-state"
    # keep the filename simple; the workspace is added below
    key = "terraform.tfstate"
    # final object path: infrastructure/<workspace>/terraform.tfstate
    workspace_key_prefix = "infrastructure"

    region         = "us-east-1"
    dynamodb_table = "quote-engine-tf-locks"
    encrypt        = true
  }
}
