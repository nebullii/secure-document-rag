# 🔒 Customer-managed KMS key: the bank controls (and can revoke) PII encryption
resource "aws_kms_key" "pii" {
  description             = "bank-rag PII: HMAC secret + token vault"
  enable_key_rotation     = true # new key material every year, automatically
  deletion_window_in_days = 7
}

resource "aws_kms_alias" "pii" {
  name          = "alias/bank-rag-pii"
  target_key_id = aws_kms_key.pii.key_id
}

# 🔑 HMAC secret key. Generated as "ephemeral" + write-only: never stored in Terraform state
ephemeral "random_password" "hmac" {
  length  = 64
  special = false
}

resource "aws_secretsmanager_secret" "hmac" {
  name                    = "bank-rag/pii-hmac-key"
  kms_key_id              = aws_kms_key.pii.arn
  recovery_window_in_days = 7
}

resource "aws_secretsmanager_secret_version" "hmac" {
  secret_id                = aws_secretsmanager_secret.hmac.id
  secret_string_wo         = ephemeral.random_password.hmac.result
  secret_string_wo_version = 1
}

# 🗄️ Token vault: token -> encrypted real value
resource "aws_dynamodb_table" "pii_vault" {
  name                        = "bank-rag-pii-vault"
  billing_mode                = "PAY_PER_REQUEST"
  hash_key                    = "token"
  deletion_protection_enabled = true

  attribute {
    name = "token"
    type = "S"
  }
  server_side_encryption {
    enabled     = true
    kms_key_arn = aws_kms_key.pii.arn
  }
  point_in_time_recovery {
    enabled = true # restore to any second in the last 35 days
  }
}

# Worker may READ the HMAC key and WRITE to the vault. It can never read the vault back.
resource "aws_iam_role_policy" "worker_pii" {
  name = "pii-tokenize-write-only"
  role = aws_iam_role.worker.id
  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [
      { Sid = "ReadHmacKey", Effect = "Allow", Action = ["secretsmanager:GetSecretValue"],
        Resource = aws_secretsmanager_secret.hmac.arn },
      { Sid = "UsePiiKey", Effect = "Allow",
        Action = ["kms:Encrypt", "kms:Decrypt", "kms:GenerateDataKey*", "kms:DescribeKey"],
        Resource = aws_kms_key.pii.arn },
      { Sid = "WriteVaultOnly", Effect = "Allow", Action = ["dynamodb:PutItem"],
        Resource = aws_dynamodb_table.pii_vault.arn }
    ]
  })
}
