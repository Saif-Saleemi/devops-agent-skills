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

  validation {
    condition     = can(regex("^arn:aws:acm:", var.certificate_arn))
    error_message = "The certificate_arn must be an ACM certificate ARN."
  }
}

variable "ami_id" {
  description = "AMI for the app and bastion instances, built by the image pipeline."
  type        = string

  validation {
    condition     = can(regex("^ami-[0-9a-f]{8,17}$", var.ami_id))
    error_message = "The ami_id must look like ami-0123456789abcdef0."
  }
}
