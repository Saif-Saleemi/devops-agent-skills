variable "environment" {
  description = "Deployment environment name."
  type        = string
  default     = "prod"

  validation {
    condition     = contains(["dev", "staging", "prod"], var.environment)
    error_message = "The environment must be dev, staging or prod."
  }
}

variable "vpc_id" {
  description = "The shared production VPC."
  type        = string
  default     = "vpc-0a1b2c3d4e5f60718"
}

variable "private_subnet_ids" {
  description = "Private subnets in two availability zones."
  type        = list(string)
  default     = ["subnet-0a1b2c3d4e5f60711", "subnet-0a1b2c3d4e5f60722"]
}

variable "db_security_group_id" {
  description = "Security group of the orders database, managed by the network stack."
  type        = string
  default     = "sg-0a1b2c3d4e5f60733"
}

variable "app_ami_id" {
  description = "AMI for the orders service, built by the image pipeline."
  type        = string
  default     = "ami-0123456789abcdef0"

  validation {
    condition     = can(regex("^ami-[0-9a-f]{8,17}$", var.app_ami_id))
    error_message = "The app_ami_id must look like ami-0123456789abcdef0."
  }
}
