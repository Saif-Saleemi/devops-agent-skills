variable "environment" {
  description = "Deployment environment name."
  type        = string
  default     = "dev"

  validation {
    condition     = contains(["dev", "staging", "prod"], var.environment)
    error_message = "The environment must be dev, staging or prod."
  }
}

variable "ami_id" {
  description = "AMI for the load-test instance."
  type        = string

  validation {
    condition     = can(regex("^ami-[0-9a-f]{8,17}$", var.ami_id))
    error_message = "The ami_id must look like ami-0123456789abcdef0."
  }
}

variable "azs" {
  description = "Availability zones for the dev network."
  type        = list(string)
  default     = ["us-east-1a", "us-east-1b", "us-east-1c"]
}
