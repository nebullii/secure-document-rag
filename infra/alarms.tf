variable "alert_email" {
  type        = string
  description = "Where DLQ alerts go"
}

resource "aws_sns_topic" "alerts" {
  name = "bank-rag-alerts"
}

resource "aws_sns_topic_subscription" "email" {
  topic_arn = aws_sns_topic.alerts.arn
  protocol  = "email"
  endpoint  = var.alert_email
}

# Alarm 1: anything in the problem bin
resource "aws_cloudwatch_metric_alarm" "dlq_not_empty" {
  alarm_name          = "bank-rag-dlq-not-empty"
  namespace           = "AWS/SQS"
  metric_name         = "ApproximateNumberOfMessagesVisible"
  dimensions          = { QueueName = aws_sqs_queue.ingest_dlq.name }
  statistic           = "Maximum"
  period              = 300
  evaluation_periods  = 1
  comparison_operator = "GreaterThanThreshold"
  threshold           = 0
  treat_missing_data  = "notBreaching"
  alarm_actions       = [aws_sns_topic.alerts.arn]
  ok_actions          = [aws_sns_topic.alerts.arn]
}

# Alarm 2: notes waiting too long in the inbox tray
resource "aws_cloudwatch_metric_alarm" "ingest_backlog" {
  alarm_name          = "bank-rag-ingest-backlog"
  namespace           = "AWS/SQS"
  metric_name         = "ApproximateAgeOfOldestMessage"
  dimensions          = { QueueName = aws_sqs_queue.ingest.name }
  statistic           = "Maximum"
  period              = 300
  evaluation_periods  = 3
  comparison_operator = "GreaterThanThreshold"
  threshold           = 900
  treat_missing_data  = "notBreaching"
  alarm_actions       = [aws_sns_topic.alerts.arn]
}

# Alarm 3: dead man's switch, no clean embedder run in ~30 min
resource "aws_cloudwatch_log_metric_filter" "embedder_clean_runs" {
  name           = "embedder-clean-runs"
  log_group_name = aws_cloudwatch_log_group.embedding.name
  pattern        = "{ ($.msg = \"embed run finished\") && ($.failed = 0) }"
  metric_transformation {
    name      = "EmbedderCleanRuns"
    namespace = "BankRag"
    value     = "1"
  }
}

resource "aws_cloudwatch_metric_alarm" "embedder_stalled" {
  alarm_name          = "bank-rag-embedder-stalled"
  namespace           = "BankRag"
  metric_name         = "EmbedderCleanRuns"
  statistic           = "Sum"
  period              = 300
  evaluation_periods  = 6
  datapoints_to_alarm = 6
  comparison_operator = "LessThanThreshold"
  threshold           = 1
  treat_missing_data  = "breaching" # silence IS the problem
  alarm_actions       = [aws_sns_topic.alerts.arn]
  ok_actions          = [aws_sns_topic.alerts.arn]
}
