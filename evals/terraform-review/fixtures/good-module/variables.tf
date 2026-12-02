variable "environment" {
  description = "Deployment environment name."
  type        = string
  default     = "prod"

  validation {
    condition     = contains(["dev", "staging", "prod"], var.environment)
    error_message = "The environment must be dev, staging or prod."
  }
}

variable "certificate_arn" {
  description = "ACM certificate for the public HTTPS listener."
  type        = string

  validation {
    condition     = can(regex("^arn:aws:acm:", var.certificate_arn))
    error_message = "The certificate_arn must be an ACM certificate ARN."
  }
}

variable "app_ami_id" {
  description = "AMI for the app instances, built by the image pipeline."
  type        = string

  validation {
    condition     = can(regex("^ami-[0-9a-f]{8,17}$", var.app_ami_id))
    error_message = "The app_ami_id must look like ami-0123456789abcdef0."
  }
}
