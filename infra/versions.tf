terraform {
  required_version = ">= 1.10"
  required_providers {
    aws = {
      source  = "hashicorp/aws"
      version = "~> 6.75"
    }
  }
  # State stays local (gitignored) for this single-maintainer project. See docs/runbook.md.
}

provider "aws" {
  region = var.region
  default_tags {
    tags = {
      Project   = "verified-rag"
      ManagedBy = "terraform"
    }
  }
}

data "aws_caller_identity" "current" {}

locals {
  account_id = data.aws_caller_identity.current.account_id
  # Cognito domain prefixes are global; a short hash keeps ours unique without the account ID.
  suffix   = substr(sha256("${local.account_id}-${var.name}"), 0, 8)
  deployed = var.image_tag != ""
}
