provider "aws" {
  region = "us-east-1"

  default_tags {
    tags = {
      Application = "example-app"
      Environment = var.environment
      Owner       = "platform-team"
    }
  }
}
