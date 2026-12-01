resource "aws_kms_key" "data" {
  description             = "example-app data at rest"
  enable_key_rotation     = true
  deletion_window_in_days = 30

  lifecycle {
    prevent_destroy = true
  }
}

resource "aws_kms_alias" "data" {
  name          = "alias/example-app-data"
  target_key_id = aws_kms_key.data.key_id
}
