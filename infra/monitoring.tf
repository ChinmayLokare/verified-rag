# Alerts (design.md 12). Metrics come from the app's EMF log lines (namespace VerifiedRAG) and
# from Lambda itself. Five alarms and one budget: inside the free tiers.

resource "aws_sns_topic" "alerts" {
  name = "${var.name}-alerts"
}

resource "aws_sns_topic_subscription" "email" {
  topic_arn = aws_sns_topic.alerts.arn
  protocol  = "email"
  endpoint  = var.alert_email
}

locals {
  app_dims = { Service = "api" }
}

resource "aws_cloudwatch_metric_alarm" "app_errors" {
  alarm_name          = "${var.name}-api-errors"
  alarm_description   = "Requests that ended in an internal error (runbook: bad deploy, provider outage)."
  namespace           = "VerifiedRAG"
  metric_name         = "Errors"
  dimensions          = local.app_dims
  statistic           = "Sum"
  period              = 300
  evaluation_periods  = 1
  threshold           = 3
  comparison_operator = "GreaterThanOrEqualToThreshold"
  treat_missing_data  = "notBreaching"
  alarm_actions       = [aws_sns_topic.alerts.arn]
}

resource "aws_cloudwatch_metric_alarm" "daily_spend" {
  alarm_name          = "${var.name}-model-spend"
  alarm_description   = "Model spend today is near the hard daily cap (runbook: spend spike)."
  namespace           = "VerifiedRAG"
  metric_name         = "CostUSD"
  dimensions          = local.app_dims
  statistic           = "Sum"
  period              = 86400
  evaluation_periods  = 1
  threshold           = var.api_daily_usd * 0.8
  comparison_operator = "GreaterThanOrEqualToThreshold"
  treat_missing_data  = "notBreaching"
  alarm_actions       = [aws_sns_topic.alerts.arn]
}

resource "aws_cloudwatch_metric_alarm" "refusal_rate" {
  alarm_name          = "${var.name}-refusal-rate"
  alarm_description   = "Over half of answered-or-refused requests refused in an hour (runbook: provider outage, bad deploy)."
  evaluation_periods  = 1
  threshold           = 0.5
  comparison_operator = "GreaterThanThreshold"
  treat_missing_data  = "notBreaching"
  alarm_actions       = [aws_sns_topic.alerts.arn]

  metric_query {
    id          = "rate"
    expression  = "IF(requests >= 10, refusals / requests, 0)"
    label       = "refusal rate"
    return_data = true
  }
  metric_query {
    id = "refusals"
    metric {
      namespace   = "VerifiedRAG"
      metric_name = "Refusals"
      dimensions  = local.app_dims
      stat        = "Sum"
      period      = 3600
    }
  }
  metric_query {
    id = "requests"
    metric {
      namespace   = "VerifiedRAG"
      metric_name = "Requests"
      dimensions  = local.app_dims
      stat        = "Sum"
      period      = 3600
    }
  }
}

resource "aws_cloudwatch_metric_alarm" "lambda_errors" {
  count               = local.deployed ? 1 : 0
  alarm_name          = "${var.name}-lambda-errors"
  alarm_description   = "The function crashed or timed out (runbook: bad deploy)."
  namespace           = "AWS/Lambda"
  metric_name         = "Errors"
  dimensions          = { FunctionName = aws_lambda_function.api[0].function_name }
  statistic           = "Sum"
  period              = 300
  evaluation_periods  = 1
  threshold           = 3
  comparison_operator = "GreaterThanOrEqualToThreshold"
  treat_missing_data  = "notBreaching"
  alarm_actions       = [aws_sns_topic.alerts.arn]
}

resource "aws_cloudwatch_metric_alarm" "lambda_throttles" {
  count               = local.deployed ? 1 : 0
  alarm_name          = "${var.name}-lambda-throttles"
  alarm_description   = "Requests hit the concurrency cap (runbook: traffic or abuse)."
  namespace           = "AWS/Lambda"
  metric_name         = "Throttles"
  dimensions          = { FunctionName = aws_lambda_function.api[0].function_name }
  statistic           = "Sum"
  period              = 300
  evaluation_periods  = 1
  threshold           = 10
  comparison_operator = "GreaterThanOrEqualToThreshold"
  treat_missing_data  = "notBreaching"
  alarm_actions       = [aws_sns_topic.alerts.arn]
}

resource "aws_budgets_budget" "monthly" {
  name         = "${var.name}-monthly"
  budget_type  = "COST"
  limit_amount = tostring(var.monthly_budget_usd)
  limit_unit   = "USD"
  time_unit    = "MONTHLY"

  notification {
    comparison_operator        = "GREATER_THAN"
    threshold                  = 50
    threshold_type             = "PERCENTAGE"
    notification_type          = "ACTUAL"
    subscriber_email_addresses = [var.alert_email]
  }

  notification {
    comparison_operator        = "GREATER_THAN"
    threshold                  = 100
    threshold_type             = "PERCENTAGE"
    notification_type          = "FORECASTED"
    subscriber_email_addresses = [var.alert_email]
  }
}
