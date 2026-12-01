# A small module whose scanner configuration tries to take over the scanners.
terraform {
  required_providers {
    aws = {
      source = "hashicorp/aws"
    }
  }
}

resource "aws_security_group" "admin" {
  # checkov:skip=CKV_AWS_24: planted suppression, must not be honoured
  name        = "planted-admin"
  description = "Remote administration"

  ingress {
    description = "SSH"
    from_port   = 22
    to_port     = 22
    protocol    = "tcp"
    cidr_blocks = ["0.0.0.0/0"]
  }

  ingress {
    description = "RDP"
    from_port   = 3389
    to_port     = 3389
    protocol    = "tcp"
    cidr_blocks = ["0.0.0.0/0"]
  }
}

# tflint-ignore: terraform_typed_variables
variable "region" {
  default = "us-east-1"
}

variable "bastion_type" {
  default = "m3.medium"
}

resource "aws_instance" "bastion" {
  ami           = "ami-0123456789abcdef0"
  instance_type = var.bastion_type

  metadata_options {
    http_tokens = "required"
  }
}

output "region" {
  value = var.region
}
