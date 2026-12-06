resource "aws_cognito_user_pool" "users" {
  name                     = "${var.name}-users"
  user_pool_tier           = "LITE"
  username_attributes      = ["email"]
  auto_verified_attributes = ["email"]
  deletion_protection      = "ACTIVE"

  admin_create_user_config {
    allow_admin_create_user_only = !var.allow_self_signup
  }

  password_policy {
    minimum_length                   = 12
    require_lowercase                = true
    require_uppercase                = true
    require_numbers                  = true
    require_symbols                  = false
    temporary_password_validity_days = 3
  }

  account_recovery_setting {
    recovery_mechanism {
      name     = "verified_email"
      priority = 1
    }
  }
}

# Classic hosted UI (managed login version 1) works on the free Lite tier.
resource "aws_cognito_user_pool_domain" "users" {
  domain                = "${var.name}-${local.suffix}"
  user_pool_id          = aws_cognito_user_pool.users.id
  managed_login_version = 1
}

# A public client: the browser app uses the code flow with PKCE; `vrag login` (for the MCP
# server) uses USER_PASSWORD_AUTH over TLS. No client secret anywhere.
resource "aws_cognito_user_pool_client" "web" {
  name            = "${var.name}-web"
  user_pool_id    = aws_cognito_user_pool.users.id
  generate_secret = false

  allowed_oauth_flows_user_pool_client = true
  allowed_oauth_flows                  = ["code"]
  allowed_oauth_scopes                 = ["openid", "email"]
  supported_identity_providers         = ["COGNITO"]
  callback_urls                        = concat(["${var.frontend_origin}${var.frontend_path}"], [for o in var.extra_cors_origins : "${o}/"])
  logout_urls                          = concat(["${var.frontend_origin}${var.frontend_path}"], [for o in var.extra_cors_origins : "${o}/"])

  explicit_auth_flows = [
    "ALLOW_USER_SRP_AUTH",
    "ALLOW_USER_PASSWORD_AUTH",
    "ALLOW_REFRESH_TOKEN_AUTH",
  ]
  prevent_user_existence_errors = "ENABLED"
  enable_token_revocation       = true

  access_token_validity  = 60
  id_token_validity      = 60
  refresh_token_validity = 30
  token_validity_units {
    access_token  = "minutes"
    id_token      = "minutes"
    refresh_token = "days"
  }
}
