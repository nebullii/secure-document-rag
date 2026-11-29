# Where ingestion logs live. Retention set explicitly: the default is "keep forever"
resource "aws_cloudwatch_log_group" "ingestion" {
  name              = "/bank-rag/ingestion"
  retention_in_days = 30
}

# Fluent Bit's own badge: may ONLY write logs into this one group
resource "aws_iam_role" "fluent_bit" {
  name                 = "bank-rag-fluent-bit"
  max_session_duration = 43200
  assume_role_policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Effect    = "Allow"
      Principal = { AWS = "arn:aws:iam::${data.aws_caller_identity.me.account_id}:root" }
      Action    = "sts:AssumeRole"
    }]
  })
}

resource "aws_iam_role_policy" "fluent_bit" {
  name = "write-ingestion-logs-only"
  role = aws_iam_role.fluent_bit.id
  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Sid      = "WriteIngestionLogs"
      Effect   = "Allow"
      Action   = ["logs:CreateLogStream", "logs:PutLogEvents", "logs:DescribeLogStreams"]
      Resource = ["${aws_cloudwatch_log_group.ingestion.arn}:*", "${aws_cloudwatch_log_group.embedding.arn}:*"]
    }]
  })
}

# Embedder logs: their own group, so access, retention and alarms stay separate
resource "aws_cloudwatch_log_group" "embedding" {
  name              = "/bank-rag/embedding"
  retention_in_days = 30
}
