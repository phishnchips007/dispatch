# Session TTL guard: protects against the "forgot to run down.sh" case.
# Every 30 minutes a small Lambda looks at EKS clusters tagged project=atlas. If a cluster's
# `atlas-session-expires` tag (epoch seconds, set by up.sh) is in the past — or, without the tag,
# the cluster is older than session_ttl_hours — it scales every node group of that cluster to zero.
# The control plane ($0.10/h) keeps running until down.sh; the budget alarm covers that.
# Cost: within the Lambda and EventBridge Scheduler free tiers.

data "archive_file" "ttl_guard" {
  type        = "zip"
  source_file = "${path.module}/ttl_guard/handler.py"
  output_path = "${path.module}/.build/ttl_guard.zip"
}

resource "aws_iam_role" "ttl_guard" {
  name = "atlas-ttl-guard"
  assume_role_policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Effect    = "Allow"
      Principal = { Service = "lambda.amazonaws.com" }
      Action    = "sts:AssumeRole"
    }]
  })
}

resource "aws_iam_role_policy" "ttl_guard" {
  role = aws_iam_role.ttl_guard.id
  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [
      {
        Effect   = "Allow"
        Action   = ["eks:ListClusters", "eks:DescribeCluster", "eks:ListNodegroups", "eks:DescribeNodegroup"]
        Resource = "*"
      },
      {
        # Only node groups carrying the Atlas tag can be scaled.
        Effect    = "Allow"
        Action    = "eks:UpdateNodegroupConfig"
        Resource  = "arn:aws:eks:${var.region}:${local.account_id}:nodegroup/*/*/*"
        Condition = { StringEquals = { "aws:ResourceTag/project" = "atlas" } }
      },
      {
        Effect   = "Allow"
        Action   = ["logs:CreateLogStream", "logs:PutLogEvents"]
        Resource = "${aws_cloudwatch_log_group.ttl_guard.arn}:*"
      },
    ]
  })
}

resource "aws_cloudwatch_log_group" "ttl_guard" {
  name              = "/aws/lambda/atlas-ttl-guard"
  retention_in_days = 14
}

resource "aws_lambda_function" "ttl_guard" {
  function_name    = "atlas-ttl-guard"
  role             = aws_iam_role.ttl_guard.arn
  runtime          = "python3.13"
  handler          = "handler.handler"
  filename         = data.archive_file.ttl_guard.output_path
  source_code_hash = data.archive_file.ttl_guard.output_base64sha256
  timeout          = 60
  memory_size      = 128

  environment {
    variables = {
      DEFAULT_TTL_HOURS = tostring(var.session_ttl_hours)
    }
  }

  depends_on = [aws_cloudwatch_log_group.ttl_guard]
}

resource "aws_iam_role" "ttl_guard_scheduler" {
  name = "atlas-ttl-guard-scheduler"
  assume_role_policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Effect    = "Allow"
      Principal = { Service = "scheduler.amazonaws.com" }
      Action    = "sts:AssumeRole"
    }]
  })
}

resource "aws_iam_role_policy" "ttl_guard_scheduler" {
  role = aws_iam_role.ttl_guard_scheduler.id
  policy = jsonencode({
    Version   = "2012-10-17"
    Statement = [{ Effect = "Allow", Action = "lambda:InvokeFunction", Resource = aws_lambda_function.ttl_guard.arn }]
  })
}

resource "aws_scheduler_schedule" "ttl_guard" {
  name                = "atlas-ttl-guard"
  schedule_expression = "rate(30 minutes)"

  flexible_time_window {
    mode = "OFF"
  }

  target {
    arn      = aws_lambda_function.ttl_guard.arn
    role_arn = aws_iam_role.ttl_guard_scheduler.arn
  }
}
