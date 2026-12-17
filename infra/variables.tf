variable "region" {
  type    = string
  default = "us-east-1"
}

variable "name" {
  description = "Prefix for resource names."
  type        = string
  default     = "vrag"
}

variable "image_tag" {
  description = "API image tag in ECR. Empty on the first apply (creates ECR, Cognito, SSM, alerts); set after pushing an image to create the Lambda."
  type        = string
  default     = ""
}

variable "frontend_origin" {
  description = "Origin of the web app, e.g. https://<user>.github.io. Used for CORS and Cognito callbacks."
  type        = string
}

variable "frontend_path" {
  description = "Path of the web app under its origin (GitHub Pages: /<repo>/)."
  type        = string
  default     = "/verified-rag/"
}

variable "extra_cors_origins" {
  description = "More allowed origins, e.g. http://localhost:5173 to point a local frontend at the deployed API."
  type        = list(string)
  default     = []
}

variable "alert_email" {
  description = "Where alarms and budget alerts go. Keep it in terraform.tfvars (gitignored)."
  type        = string
}

variable "monthly_budget_usd" {
  description = "AWS Budget for the whole account (ADR-7: under $10 a month)."
  type        = number
  default     = 10
}

variable "allow_self_signup" {
  description = "Let anyone create an account. Off by default: an admin creates users."
  type        = bool
  default     = false
}

variable "lambda_memory_mb" {
  type    = number
  default = 3008
}

variable "lambda_timeout_s" {
  type    = number
  default = 180
}

variable "reserved_concurrency" {
  description = "Caps concurrent executions (cost and abuse). null = unreserved (accounts with a concurrency quota of 10 can't reserve)."
  type        = number
  default     = 3
  nullable    = true
}

# --- the answer model and spend limits (read by the app; see src/verified_rag/config.py) -------

variable "llm_model" {
  type    = string
  default = "claude-haiku-5-5"
}

variable "llm_input_usd_per_mtok" {
  description = "List price used by the per-request cost cap. Check the provider's current pricing."
  type        = number
  default     = 0.10
}

variable "llm_output_usd_per_mtok" {
  type    = number
  default = 0.50
}

variable "llm_effort" {
  description = "output_config.effort for the answer model; empty = provider default."
  type        = string
  default     = "low"
}

variable "api_daily_usd" {
  description = "Hard daily cap on model spend across all users."
  type        = number
  default     = 0.25
}

variable "api_user_daily_usd" {
  type    = number
  default = 0.10
}

variable "api_asks_per_day" {
  type    = number
  default = 30
}

variable "api_requests_per_minute" {
  type    = number
  default = 10
}

variable "agent_min_confidence" {
  description = "Confidence threshold for numeric answers, calibrated for the production model (evals/calibration.haiku.json, ADR-13). Local dev keeps the qwen value from config."
  type        = number
  default     = 0.0
}

variable "agent_max_cost_usd" {
  description = "Per-request cost cap; also what each question reserves against the daily caps."
  type        = number
  default     = 0.02
}
