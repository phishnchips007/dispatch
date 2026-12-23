variable "region" {
  type    = string
  default = "us-east-1"
}

variable "budget_email" {
  description = "Where AWS budget alerts are sent."
  type        = string
}

variable "budget_limit_usd" {
  description = "Monthly budget for the whole account (see main.tf for why it is not tag-filtered)."
  type        = number
  default     = 75
}

variable "github_oidc_subject" {
  description = <<-EOT
    The GitHub OIDC `sub` claim for this repository's main branch, e.g. "repo:OWNER/atlas:ref:refs/heads/main".
    If the repo customises its subject claim (some accounts do), read the prefix with:
    gh api repos/OWNER/atlas/actions/oidc/customization/sub
  EOT
  type        = string
}

variable "session_ttl_hours" {
  description = "Hours after which the TTL guard scales every Atlas node group to zero if the session is still running."
  type        = number
  default     = 6
}
