output "ecr_repository_url" {
  value = aws_ecr_repository.api.repository_url
}

output "api_url" {
  description = "The API (VITE_API_URL, VRAG_API_URL). Empty until image_tag is set."
  value       = local.deployed ? aws_lambda_function_url.api[0].function_url : ""
}

output "cognito_region" {
  value = var.region
}

output "cognito_user_pool_id" {
  value = aws_cognito_user_pool.users.id
}

output "cognito_client_id" {
  description = "Public app client ID (VITE_COGNITO_CLIENT_ID, COGNITO_CLIENT_ID). Not a secret."
  value       = aws_cognito_user_pool_client.web.id
}

output "cognito_domain" {
  description = "VITE_COGNITO_DOMAIN"
  value       = "https://${aws_cognito_user_pool_domain.users.domain}.auth.${var.region}.amazoncognito.com"
}

output "ssm_parameters" {
  description = "Set these with `aws ssm put-parameter --overwrite` (see docs/runbook.md)."
  value       = [for p in aws_ssm_parameter.secret : p.name]
}
