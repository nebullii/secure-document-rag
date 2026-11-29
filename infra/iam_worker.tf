# Who may wear this role: only people in this account (us, for local kind).
# On EKS this trust would name the cluster's OIDC provider (IRSA) instead.
resource "aws_iam_role" "worker" {
  name                 = "bank-rag-ingest-worker"
  max_session_duration = 43200 # 12 hours
  assume_role_policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Effect    = "Allow"
      Principal = { AWS = "arn:aws:iam::${data.aws_caller_identity.me.account_id}:root" }
      Action    = "sts:AssumeRole"
    }]
  })
}

# What the role may do: nothing more than the worker needs
resource "aws_iam_role_policy" "worker" {
  name = "least-privilege"
  role = aws_iam_role.worker.id
  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [
      { Sid = "ReadRaw", Effect = "Allow", Action = ["s3:GetObject"],
        Resource = "${aws_s3_bucket.docs.arn}/raw/*" },
      { Sid = "WriteSilver", Effect = "Allow", Action = ["s3:GetObject", "s3:PutObject", "s3:DeleteObject"],
        Resource = "${aws_s3_bucket.docs.arn}/silver/*" },
      { Sid = "ListBucket", Effect = "Allow", Action = ["s3:ListBucket"],
        Resource = aws_s3_bucket.docs.arn },
      { Sid = "UseIngestQueue", Effect = "Allow",
        Action = ["sqs:ReceiveMessage", "sqs:DeleteMessage", "sqs:ChangeMessageVisibility", "sqs:GetQueueUrl", "sqs:GetQueueAttributes"],
        Resource = aws_sqs_queue.ingest.arn },
      { Sid = "SendPoisonToDlq", Effect = "Allow",
        Action = ["sqs:SendMessage", "sqs:GetQueueUrl"],
        Resource = aws_sqs_queue.ingest_dlq.arn }
    ]
  })
}

output "worker_role_arn" { value = aws_iam_role.worker.arn }
