resource "aws_secretsmanager_secret" "payments_api" {
  name       = "example-app/payments-api-token"
  kms_key_id = aws_kms_key.data.arn
}

resource "aws_secretsmanager_secret_version" "payments_api" {
  secret_id                = aws_secretsmanager_secret.payments_api.id
  secret_string_wo         = var.payments_api_token
  secret_string_wo_version = 1
}
