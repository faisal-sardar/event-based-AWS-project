#############################################
# secrets.tf — reference required secrets
# - Pass SECRET NAMES (not ARNs) to the Lambdas
# - Expose ARNs for least-privilege IAM policies
#############################################

# ---- Names your code expects (override in tfvars if different) ----
variable "db_secret_name" {
  description = "Secrets Manager name for the Postgres credentials (used by DB utils)."
  type        = string
  default     = "email-archive/database"
}

variable "graph_secret_name" {
  description = "Secrets Manager name for Microsoft Graph app creds (tenant/client/secret, optional user_email)."
  type        = string
  default     = "email-archive/graph-api"
}

variable "api_keys_secret_name" {
  description = "Optional bag secret with API keys: {openai, anthropic, grok, rent_cast, batch_data}."
  type        = string
  default     = null
}

# ---- Look up the secrets by NAME (fail fast if missing) ----
data "aws_secretsmanager_secret" "db" {
  name = var.db_secret_name
}

data "aws_secretsmanager_secret" "graph" {
  name = var.graph_secret_name
}

# Optional (only if provided)
data "aws_secretsmanager_secret" "api_keys" {
  count = var.api_keys_secret_name == null ? 0 : 1
  name  = var.api_keys_secret_name
}

# Optional: force read latest versions to catch typos at plan/apply time
data "aws_secretsmanager_secret_version" "db" {
  secret_id = data.aws_secretsmanager_secret.db.id
}

data "aws_secretsmanager_secret_version" "graph" {
  secret_id = data.aws_secretsmanager_secret.graph.id
}

data "aws_secretsmanager_secret_version" "api_keys" {
  count     = var.api_keys_secret_name == null ? 0 : 1
  secret_id = data.aws_secretsmanager_secret.api_keys[0].id
}

# ---- Handy outputs (names + ARNs) ----
output "db_secret" {
  value = {
    name = var.db_secret_name
    arn  = data.aws_secretsmanager_secret.db.arn
  }
}

output "graph_secret" {
  value = {
    name = var.graph_secret_name
    arn  = data.aws_secretsmanager_secret.graph.arn
  }
}

output "api_keys_secret" {
  value = var.api_keys_secret_name == null ? null : {
    name = var.api_keys_secret_name
    arn  = data.aws_secretsmanager_secret.api_keys[0].arn
  }
}
