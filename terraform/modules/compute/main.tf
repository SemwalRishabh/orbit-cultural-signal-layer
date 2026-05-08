################################################################################
# compute/main.tf
# SQS queue + DLQ, three Lambda functions (ingest/score/serve), API Gateway.
# Each Lambda gets its own IAM role with least-privilege permissions.
################################################################################

locals {
  name_prefix = "orbit-${var.environment}"
}

# ── SQS: INGEST QUEUE + DLQ ───────────────────────────────────────────────────
# DLQ captures messages that fail 3 retries. CloudWatch alarm fires on DLQ depth > 0.

resource "aws_sqs_queue" "ingest_dlq" {
  name                       = "${local.name_prefix}-ingest-dlq"
  message_retention_seconds  = 1209600 # 14 days — enough time to investigate
  tags                       = merge(var.tags, { Name = "${local.name_prefix}-ingest-dlq" })
}

resource "aws_sqs_queue" "ingest" {
  name                       = "${local.name_prefix}-ingest"
  visibility_timeout_seconds = 300  # must be >= Lambda timeout
  message_retention_seconds  = 86400

  redrive_policy = jsonencode({
    deadLetterTargetArn = aws_sqs_queue.ingest_dlq.arn
    maxReceiveCount     = 3
  })

  tags = merge(var.tags, { Name = "${local.name_prefix}-ingest" })
}

# Allow S3 to publish to this queue
resource "aws_sqs_queue_policy" "ingest" {
  queue_url = aws_sqs_queue.ingest.id

  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Effect    = "Allow"
      Principal = { Service = "s3.amazonaws.com" }
      Action    = "sqs:SendMessage"
      Resource  = aws_sqs_queue.ingest.arn
      Condition = {
        ArnLike = { "aws:SourceArn" = var.raw_bucket_arn }
      }
    }]
  })
}

# ── LAMBDA: INGEST ───────────────────────────────────────────────────────────

data "archive_file" "ingest" {
  type        = "zip"
  source_dir  = "${path.root}/../../../src/lambdas/ingest"
  output_path = "${path.module}/builds/ingest.zip"
}

resource "aws_lambda_function" "ingest" {
  function_name    = "${local.name_prefix}-ingest"
  filename         = data.archive_file.ingest.output_path
  source_code_hash = data.archive_file.ingest.output_base64sha256
  handler          = "handler.lambda_handler"
  runtime          = "python3.12"
  timeout          = 300
  memory_size      = 256
  role             = aws_iam_role.ingest.arn

  vpc_config {
    subnet_ids         = var.private_subnet_ids
    security_group_ids = [var.lambda_sg_id]
  }

  environment {
    variables = {
      PROCESSED_BUCKET = var.processed_bucket_name
      ENVIRONMENT      = var.environment
      LOG_LEVEL        = var.environment == "prod" ? "INFO" : "DEBUG"
    }
  }

  tracing_config { mode = "Active" }

  tags = merge(var.tags, { Name = "${local.name_prefix}-ingest" })
}

resource "aws_lambda_event_source_mapping" "ingest_sqs" {
  event_source_arn = aws_sqs_queue.ingest.arn
  function_name    = aws_lambda_function.ingest.arn
  batch_size       = 10
}

# ── LAMBDA: SCORE ────────────────────────────────────────────────────────────

data "archive_file" "score" {
  type        = "zip"
  source_dir  = "${path.root}/../../../src/lambdas/score"
  output_path = "${path.module}/builds/score.zip"
}

resource "aws_lambda_function" "score" {
  function_name    = "${local.name_prefix}-score"
  filename         = data.archive_file.score.output_path
  source_code_hash = data.archive_file.score.output_base64sha256
  handler          = "handler.lambda_handler"
  runtime          = "python3.12"
  timeout          = 300
  memory_size      = 256
  role             = aws_iam_role.score.arn

  vpc_config {
    subnet_ids         = var.private_subnet_ids
    security_group_ids = [var.lambda_sg_id]
  }

  environment {
    variables = {
      DYNAMODB_TABLE = var.dynamodb_table_name
      ENVIRONMENT    = var.environment
      LOG_LEVEL      = var.environment == "prod" ? "INFO" : "DEBUG"
    }
  }

  tracing_config { mode = "Active" }

  tags = merge(var.tags, { Name = "${local.name_prefix}-score" })
}

# Score Lambda triggered when Ingest writes to processed/ prefix
resource "aws_s3_bucket_notification" "processed_to_score" {
  bucket = var.processed_bucket_id

  lambda_function {
    lambda_function_arn = aws_lambda_function.score.arn
    events              = ["s3:ObjectCreated:*"]
    filter_prefix       = "processed/"
  }
}

resource "aws_lambda_permission" "score_s3" {
  statement_id  = "AllowS3Invoke"
  action        = "lambda:InvokeFunction"
  function_name = aws_lambda_function.score.function_name
  principal     = "s3.amazonaws.com"
  source_arn    = var.processed_bucket_arn
}

# ── LAMBDA: SERVE ────────────────────────────────────────────────────────────

data "archive_file" "serve" {
  type        = "zip"
  source_dir  = "${path.root}/../../../src/lambdas/serve"
  output_path = "${path.module}/builds/serve.zip"
}

resource "aws_lambda_function" "serve" {
  function_name    = "${local.name_prefix}-serve"
  filename         = data.archive_file.serve.output_path
  source_code_hash = data.archive_file.serve.output_base64sha256
  handler          = "handler.lambda_handler"
  runtime          = "python3.12"
  timeout          = 30
  memory_size      = 128
  role             = aws_iam_role.serve.arn

  vpc_config {
    subnet_ids         = var.private_subnet_ids
    security_group_ids = [var.lambda_sg_id]
  }

  environment {
    variables = {
      DYNAMODB_TABLE = var.dynamodb_table_name
      ENVIRONMENT    = var.environment
    }
  }

  tracing_config { mode = "Active" }

  tags = merge(var.tags, { Name = "${local.name_prefix}-serve" })
}

# ── API GATEWAY ───────────────────────────────────────────────────────────────

resource "aws_api_gateway_rest_api" "main" {
  name        = "${local.name_prefix}-api"
  description = "Cultural Signal Layer — opportunity card API"

  tags = merge(var.tags, { Name = "${local.name_prefix}-api" })
}

resource "aws_api_gateway_resource" "opportunities" {
  rest_api_id = aws_api_gateway_rest_api.main.id
  parent_id   = aws_api_gateway_rest_api.main.root_resource_id
  path_part   = "opportunities"
}

resource "aws_api_gateway_method" "get_opportunities" {
  rest_api_id   = aws_api_gateway_rest_api.main.id
  resource_id   = aws_api_gateway_resource.opportunities.id
  http_method   = "GET"
  authorization = "NONE"
}

resource "aws_api_gateway_integration" "serve_lambda" {
  rest_api_id             = aws_api_gateway_rest_api.main.id
  resource_id             = aws_api_gateway_resource.opportunities.id
  http_method             = aws_api_gateway_method.get_opportunities.http_method
  integration_http_method = "POST"
  type                    = "AWS_PROXY"
  uri                     = aws_lambda_function.serve.invoke_arn
}

resource "aws_api_gateway_deployment" "main" {
  rest_api_id = aws_api_gateway_rest_api.main.id
  depends_on  = [aws_api_gateway_integration.serve_lambda]

  lifecycle {
    create_before_destroy = true
  }
}

resource "aws_api_gateway_stage" "main" {
  deployment_id = aws_api_gateway_deployment.main.id
  rest_api_id   = aws_api_gateway_rest_api.main.id
  stage_name    = var.environment

  xray_tracing_enabled = true

  tags = var.tags
}

resource "aws_lambda_permission" "api_gateway" {
  statement_id  = "AllowAPIGatewayInvoke"
  action        = "lambda:InvokeFunction"
  function_name = aws_lambda_function.serve.function_name
  principal     = "apigateway.amazonaws.com"
  source_arn    = "${aws_api_gateway_rest_api.main.execution_arn}/*/*"
}

# ── IAM ROLES (least privilege per Lambda) ────────────────────────────────────

resource "aws_iam_role" "ingest" {
  name = "${local.name_prefix}-lambda-ingest"
  assume_role_policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Effect    = "Allow"
      Principal = { Service = "lambda.amazonaws.com" }
      Action    = "sts:AssumeRole"
    }]
  })
  tags = var.tags
}

resource "aws_iam_role_policy" "ingest" {
  name = "ingest-policy"
  role = aws_iam_role.ingest.id
  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [
      {
        Effect   = "Allow"
        Action   = ["sqs:ReceiveMessage", "sqs:DeleteMessage", "sqs:GetQueueAttributes"]
        Resource = aws_sqs_queue.ingest.arn
      },
      {
        Effect   = "Allow"
        Action   = ["s3:GetObject"]
        Resource = "${var.raw_bucket_arn}/*"
      },
      {
        Effect   = "Allow"
        Action   = ["s3:PutObject"]
        Resource = "${var.processed_bucket_arn}/processed/*"
      },
      {
        Effect   = "Allow"
        Action   = ["logs:CreateLogGroup", "logs:CreateLogStream", "logs:PutLogEvents"]
        Resource = "arn:aws:logs:*:*:*"
      },
      {
        Effect   = "Allow"
        Action   = ["xray:PutTraceSegments", "xray:PutTelemetryRecords"]
        Resource = "*"
      },
      {
        Effect   = "Allow"
        Action   = ["ec2:CreateNetworkInterface", "ec2:DescribeNetworkInterfaces", "ec2:DeleteNetworkInterface"]
        Resource = "*"
      }
    ]
  })
}

resource "aws_iam_role" "score" {
  name = "${local.name_prefix}-lambda-score"
  assume_role_policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Effect    = "Allow"
      Principal = { Service = "lambda.amazonaws.com" }
      Action    = "sts:AssumeRole"
    }]
  })
  tags = var.tags
}

resource "aws_iam_role_policy" "score" {
  name = "score-policy"
  role = aws_iam_role.score.id
  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [
      {
        Effect   = "Allow"
        Action   = ["s3:GetObject"]
        Resource = "${var.processed_bucket_arn}/processed/*"
      },
      {
        Effect   = "Allow"
        Action   = ["dynamodb:PutItem", "dynamodb:UpdateItem"]
        Resource = var.dynamodb_table_arn
      },
      {
        Effect   = "Allow"
        Action   = ["logs:CreateLogGroup", "logs:CreateLogStream", "logs:PutLogEvents"]
        Resource = "arn:aws:logs:*:*:*"
      },
      {
        Effect   = "Allow"
        Action   = ["xray:PutTraceSegments", "xray:PutTelemetryRecords"]
        Resource = "*"
      },
      {
        Effect   = "Allow"
        Action   = ["ec2:CreateNetworkInterface", "ec2:DescribeNetworkInterfaces", "ec2:DeleteNetworkInterface"]
        Resource = "*"
      }
    ]
  })
}

resource "aws_iam_role" "serve" {
  name = "${local.name_prefix}-lambda-serve"
  assume_role_policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Effect    = "Allow"
      Principal = { Service = "lambda.amazonaws.com" }
      Action    = "sts:AssumeRole"
    }]
  })
  tags = var.tags
}

resource "aws_iam_role_policy" "serve" {
  name = "serve-policy"
  role = aws_iam_role.serve.id
  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [
      {
        Effect   = "Allow"
        Action   = ["dynamodb:Query", "dynamodb:GetItem", "dynamodb:Scan"]
        Resource = [var.dynamodb_table_arn, "${var.dynamodb_table_arn}/index/*"]
      },
      {
        Effect   = "Allow"
        Action   = ["logs:CreateLogGroup", "logs:CreateLogStream", "logs:PutLogEvents"]
        Resource = "arn:aws:logs:*:*:*"
      },
      {
        Effect   = "Allow"
        Action   = ["xray:PutTraceSegments", "xray:PutTelemetryRecords"]
        Resource = "*"
      },
      {
        Effect   = "Allow"
        Action   = ["ec2:CreateNetworkInterface", "ec2:DescribeNetworkInterfaces", "ec2:DeleteNetworkInterface"]
        Resource = "*"
      }
    ]
  })
}
