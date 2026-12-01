module "network" {
  source = "git::https://git.example.com/example-org/terraform-aws-network.git"

  name = "example-app-${var.environment}"
  cidr = "10.1.0.0/16"
  azs  = var.azs
}

resource "aws_eip" "nat" {
  count  = length(var.azs)
  domain = "vpc"
}

resource "aws_nat_gateway" "main" {
  count         = length(var.azs)
  allocation_id = aws_eip.nat[count.index].id
  subnet_id     = module.network.public_subnet_ids[count.index]
}

# Runs the weekly load test against the dev stack.
resource "aws_instance" "load_test" {
  ami           = "ami-0123456789abcdef0"
  instance_type = "m5.8xlarge"
  subnet_id     = module.network.private_subnet_ids[0]

  metadata_options {
    http_tokens = "required"
  }

  root_block_device {
    volume_type = "gp3"
    encrypted   = true
  }
}

resource "aws_db_instance" "orders" {
  identifier                  = "example-app-${var.environment}-orders"
  engine                      = "postgres"
  engine_version              = "17.6"
  instance_class              = "db.t4g.medium"
  allocated_storage           = 20
  storage_type                = "gp3"
  db_name                     = "orders"
  username                    = "app_admin"
  manage_master_user_password = true
  db_subnet_group_name        = module.network.database_subnet_group_name
  storage_encrypted           = true
  multi_az                    = false
  backup_retention_period     = 1
  deletion_protection         = false
  skip_final_snapshot         = true
}
