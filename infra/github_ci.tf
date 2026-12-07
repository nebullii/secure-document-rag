# CI eval gate: GitHub Actions gets short-lived AWS credentials through OIDC. No access keys stored anywhere.
# Cost: IAM roles are always free. Each CI run makes ~60 rewrite + ~120 embedding Bedrock calls.

# GitHub sends the "immutable" subject: owner and repo with their numeric IDs. A re-created repo
# with the same name gets a new ID, so it cannot match. (gh api repos/<repo>/actions/oidc/customization/sub)
locals { github_subject = "repo:nebullii@110523786/secure-document-rag@1476147791" }

# The account already has GitHub's OIDC provider (one per URL per account), so reuse it
data "aws_iam_openid_connect_provider" "github" {
  url = "https://token.actions.githubusercontent.com"
}

# Trusted ONLY for this repo's pull requests and main branch. The repo is public:
# GitHub gives no OIDC token to PRs from forks, so a stranger's PR cannot assume this role.
resource "aws_iam_role" "ci_eval" {
  name                 = "bank-rag-ci-eval"
  max_session_duration = 3600
  assume_role_policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Effect    = "Allow"
      Action    = "sts:AssumeRoleWithWebIdentity"
      Principal = { Federated = data.aws_iam_openid_connect_provider.github.arn }
      Condition = {
        StringEquals = { "token.actions.githubusercontent.com:aud" = "sts.amazonaws.com" }
        StringLike = { "token.actions.githubusercontent.com:sub" = [
          "${local.github_subject}:pull_request",
          "${local.github_subject}:ref:refs/heads/main",
        ] }
      }
    }]
  })
}

# Read-only: search the chunks index and call the two models the eval uses. Nothing else.
resource "aws_iam_role_policy" "ci_eval" {
  name = "least-privilege"
  role = aws_iam_role.ci_eval.id
  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [
      { Sid = "SearchOnly", Effect = "Allow", Action = ["es:ESHttpGet", "es:ESHttpPost"],
      Resource = "${aws_opensearch_domain.search.arn}/bank-rag-chunks*/_search" },
      { Sid = "FindEndpoint", Effect = "Allow", Action = ["es:DescribeDomain"],
      Resource = aws_opensearch_domain.search.arn },
      { Sid = "EvalModels", Effect = "Allow", Action = ["bedrock:InvokeModel"],
        Resource = [
          "arn:aws:bedrock:us-east-2::foundation-model/amazon.titan-embed-text-v2:0",
          "arn:aws:bedrock:us-east-2::foundation-model/amazon.nova-lite-v1:0",
      ] }
    ]
  })
}

output "ci_eval_role_arn" { value = aws_iam_role.ci_eval.arn }
