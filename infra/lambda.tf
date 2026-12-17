resource "aws_cloudwatch_log_group" "api" {
  name              = "/aws/lambda/${var.name}-api"
  retention_in_days = 14
}

data "aws_iam_policy_document" "assume_lambda" {
  statement {
    actions = ["sts:AssumeRole"]
    principals {
      type        = "Service"
      identifiers = ["lambda.amazonaws.com"]
    }
  }
}

resource "aws_iam_role" "api" {
  name               = "${var.name}-api"
  assume_role_policy = data.aws_iam_policy_document.assume_lambda.json
}

data "aws_iam_policy_document" "api" {
  statement {
    sid       = "Logs"
    actions   = ["logs:CreateLogStream", "logs:PutLogEvents"]
    resources = ["${aws_cloudwatch_log_group.api.arn}:*"]
  }
  statement {
    sid       = "ReadSecrets"
    actions   = ["ssm:GetParameters"]
    resources = [for p in aws_ssm_parameter.secret : p.arn]
  }
}

resource "aws_iam_role_policy" "api" {
  name   = "${var.name}-api"
  role   = aws_iam_role.api.id
  policy = data.aws_iam_policy_document.api.json
}

resource "aws_lambda_function" "api" {
  count         = local.deployed ? 1 : 0
  function_name = "${var.name}-api"
  role          = aws_iam_role.api.arn
  package_type  = "Image"
  image_uri     = "${aws_ecr_repository.api.repository_url}:${var.image_tag}"
  architectures = ["x86_64"]
  memory_size   = var.lambda_memory_mb
  timeout       = var.lambda_timeout_s

  reserved_concurrent_executions = var.reserved_concurrency == null ? -1 : var.reserved_concurrency

  logging_config {
    log_format = "Text"
    log_group  = aws_cloudwatch_log_group.api.name
  }

  environment {
    variables = {
      API_AUTH_MODE           = "cognito"
      COGNITO_REGION          = var.region
      COGNITO_USER_POOL_ID    = aws_cognito_user_pool.users.id
      COGNITO_CLIENT_ID       = aws_cognito_user_pool_client.web.id
      API_CORS_ORIGINS        = jsonencode(concat([var.frontend_origin], var.extra_cors_origins))
      SSM_PARAMETERS          = join(",", [for env, name in local.secrets : "${env}=${name}"])
      LLM_PROVIDER            = "anthropic"
      LLM_MODEL               = var.llm_model
      LLM_EFFORT              = var.llm_effort
      LLM_MAX_TOKENS          = "4096"
      LLM_INPUT_USD_PER_MTOK  = tostring(var.llm_input_usd_per_mtok)
      LLM_OUTPUT_USD_PER_MTOK = tostring(var.llm_output_usd_per_mtok)
      AGENT_TIMEOUT_S         = "120"
      AGENT_MAX_COST_USD      = tostring(var.agent_max_cost_usd)
      AGENT_MIN_CONFIDENCE    = tostring(var.agent_min_confidence)
      API_DAILY_USD           = tostring(var.api_daily_usd)
      API_USER_DAILY_USD      = tostring(var.api_user_daily_usd)
      API_ASKS_PER_DAY        = tostring(var.api_asks_per_day)
      API_REQUESTS_PER_MINUTE = tostring(var.api_requests_per_minute)
      QUERY_TIMEOUT_MS        = "5000"
    }
  }

  depends_on = [aws_iam_role_policy.api]
}

# Public URL; the app itself checks Cognito tokens on every route except /health.
resource "aws_lambda_function_url" "api" {
  count              = local.deployed ? 1 : 0
  function_name      = aws_lambda_function.api[0].function_name
  authorization_type = "NONE"
  invoke_mode        = "RESPONSE_STREAM"
}

resource "aws_lambda_permission" "url" {
  count                  = local.deployed ? 1 : 0
  statement_id           = "FunctionUrlPublic"
  action                 = "lambda:InvokeFunctionUrl"
  function_name          = aws_lambda_function.api[0].function_name
  principal              = "*"
  function_url_auth_type = "NONE"
}

# Since late 2025 a public function URL also needs lambda:InvokeFunction, limited here to calls
# that arrive through the URL.
resource "aws_lambda_permission" "url_invoke" {
  count                    = local.deployed ? 1 : 0
  statement_id             = "FunctionUrlInvoke"
  action                   = "lambda:InvokeFunction"
  function_name            = aws_lambda_function.api[0].function_name
  principal                = "*"
  invoked_via_function_url = true
}
