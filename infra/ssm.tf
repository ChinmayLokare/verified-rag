# Secrets live in Parameter Store as SecureStrings (ADR-7). Terraform creates each parameter with
# a placeholder and never tracks its value, so secrets stay out of state. Set real values with:
#   aws ssm put-parameter --name /vrag/database_url --type SecureString --overwrite --value '...'

locals {
  secrets = {
    DATABASE_URL      = "/${var.name}/database_url"
    ANTHROPIC_API_KEY = "/${var.name}/anthropic_api_key"
  }
}

resource "aws_ssm_parameter" "secret" {
  for_each = local.secrets
  name     = each.value
  type     = "SecureString"
  value    = "set-me-with-aws-cli"

  lifecycle {
    ignore_changes = [value]
  }
}
