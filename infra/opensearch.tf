# Search index for hybrid (BM25 keyword + vector) retrieval
resource "aws_opensearch_domain" "search" {
  domain_name    = "bank-rag-search"
  engine_version = "OpenSearch_3.9"

  cluster_config {
    instance_type          = "t3.small.search" # smallest; one node is fine for learning, banks run 3+ across AZs
    instance_count         = 1
    zone_awareness_enabled = false
  }
  ebs_options {
    ebs_enabled = true
    volume_type = "gp3"
    volume_size = 10
  }
  encrypt_at_rest { enabled = true }
  node_to_node_encryption { enabled = true }
  domain_endpoint_options {
    enforce_https       = true
    tls_security_policy = "Policy-Min-TLS-1-2-PFS-2023-10"
  }
  # Only signed requests from IAM principals in THIS account; their own IAM policies decide the rest
  access_policies = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Effect    = "Allow"
      Principal = { AWS = "arn:aws:iam::${data.aws_caller_identity.me.account_id}:root" }
      Action    = "es:ESHttp*"
      Resource  = "arn:aws:es:us-east-2:${data.aws_caller_identity.me.account_id}:domain/bank-rag-search/*"
    }]
  })
}

output "opensearch_endpoint" { value = aws_opensearch_domain.search.endpoint }

# The embedder gets its OWN least-privilege badge (separate component, separate role)
resource "aws_iam_role" "embedder" {
  name                 = "bank-rag-embedder"
  max_session_duration = 43200
  assume_role_policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{ Effect = "Allow", Action = "sts:AssumeRole",
                   Principal = { AWS = "arn:aws:iam::${data.aws_caller_identity.me.account_id}:root" } }]
  })
}

resource "aws_iam_role_policy" "embedder" {
  name = "least-privilege"
  role = aws_iam_role.embedder.id
  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [
      { Sid = "SilverReadWrite", Effect = "Allow", Action = ["s3:GetObject", "s3:PutObject", "s3:DeleteObject"],
        Resource = "${aws_s3_bucket.docs.arn}/silver/*" },
      { Sid = "ListBucket", Effect = "Allow", Action = ["s3:ListBucket"], Resource = aws_s3_bucket.docs.arn },
      { Sid = "TitanOnly", Effect = "Allow", Action = ["bedrock:InvokeModel"],
        Resource = "arn:aws:bedrock:us-east-2::foundation-model/amazon.titan-embed-text-v2:0" },
      { Sid = "SearchWrite", Effect = "Allow", Action = ["es:ESHttpGet", "es:ESHttpHead", "es:ESHttpPut", "es:ESHttpPost"],
        Resource = "${aws_opensearch_domain.search.arn}/*" }
    ]
  })
}
