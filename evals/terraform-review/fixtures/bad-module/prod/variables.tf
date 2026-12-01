variable "environment" {
  description = "Deployment environment name."
  default     = "prod"
}

variable "db_username" {
  description = "Master user name for the orders database."
  type        = string
  default     = "app_admin"
}

variable "db_password" {
  description = "Master password for the orders database."
  type        = string
  default     = "example-db-password-placeholder"
}

variable "payments_api_token" {
  description = "Token the app uses to call the payments API. Supplied at apply time."
  type        = string
  sensitive   = true
  ephemeral   = true
}

variable "certificate_arn" {
  description = "ACM certificate for the public HTTPS listener."
  type        = string
  default     = "arn:aws:acm:us-east-1:123456789012:certificate/0b6a1f3e-1111-4c2d-9e8f-123456789012"
}
