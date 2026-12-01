resource "aws_db_subnet_group" "orders" {
  name       = "example-app-orders"
  subnet_ids = [aws_subnet.public_a.id, aws_subnet.public_b.id]
}

resource "aws_db_instance" "orders" {
  identifier              = "example-app-${var.environment}-orders"
  engine                  = "postgres"
  engine_version          = "17.6"
  instance_class          = "db.m7g.large"
  allocated_storage       = 100
  storage_type            = "gp3"
  db_name                 = "orders"
  username                = var.db_username
  password                = var.db_password
  db_subnet_group_name    = aws_db_subnet_group.orders.name
  vpc_security_group_ids  = [aws_security_group.db.id]
  publicly_accessible     = true
  storage_encrypted       = false
  multi_az                = false
  backup_retention_period = 0
  deletion_protection     = false
  skip_final_snapshot     = true
}
