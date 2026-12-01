variable "environment" {
  description = "Deployment environment name."
  type        = string
  default     = "dev"

  validation {
    condition     = contains(["dev", "staging", "prod"], var.environment)
    error_message = "The environment must be dev, staging or prod."
  }
}

variable "azs" {
  description = "Availability zones for the dev network."
  type        = list(string)
  default     = ["us-east-1a", "us-east-1b", "us-east-1c"]
}
