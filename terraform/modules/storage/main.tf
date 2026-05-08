################################################################################
# storage/main.tf
# S3 buckets (raw + processed events) and DynamoDB (opportunity cards).
# Versioning enabled on raw bucket — full replay is always possible.
################################################################################

locals {
  name_prefix = "orbit-${var.environment}"
}

# ── S3: RAW SIGNALS ───────────────────────────────────────────────────────────
# Events land here first. S3 event notification triggers SQS.
# Versioning means we can replay from any point in time.

resource "aws_s3_bucket" "raw" {
  bucket        = "${local.name_prefix}-signals-raw"
  force_destroy = var.environment != "prod"

  tags = merge(var.tags, { Name = "${local.name_prefix}-signals-raw" })
}

resource "aws_s3_bucket_versioning" "raw" {
  bucket = aws_s3_bucket.raw.id
  versioning_configuration { status = "Enabled" }
}

resource "aws_s3_bucket_server_side_encryption_configuration" "raw" {
  bucket = aws_s3_bucket.raw.id
  rule {
    apply_server_side_encryption_by_default {
      sse_algorithm = "AES256"
    }
  }
}

resource "aws_s3_bucket_public_access_block" "raw" {
  bucket                  = aws_s3_bucket.raw.id
  block_public_acls       = true
  block_public_policy     = true
  ignore_public_acls      = true
  restrict_public_buckets = true
}

# ── S3: PROCESSED SIGNALS ─────────────────────────────────────────────────────
# Normalised, deduplicated events written by the Ingest Lambda.
# Versioning off — this data is always derivable from raw/.

resource "aws_s3_bucket" "processed" {
  bucket        = "${local.name_prefix}-signals-processed"
  force_destroy = var.environment != "prod"

  tags = merge(var.tags, { Name = "${local.name_prefix}-signals-processed" })
}

resource "aws_s3_bucket_server_side_encryption_configuration" "processed" {
  bucket = aws_s3_bucket.processed.id
  rule {
    apply_server_side_encryption_by_default {
      sse_algorithm = "AES256"
    }
  }
}

resource "aws_s3_bucket_public_access_block" "processed" {
  bucket                  = aws_s3_bucket.processed.id
  block_public_acls       = true
  block_public_policy     = true
  ignore_public_acls      = true
  restrict_public_buckets = true
}

# SQS notification when a new raw event lands
resource "aws_s3_bucket_notification" "raw_to_sqs" {
  bucket = aws_s3_bucket.raw.id

  queue {
    queue_arn     = var.ingest_queue_arn
    events        = ["s3:ObjectCreated:*"]
    filter_prefix = "raw/"
  }
}

# ── DYNAMODB: OPPORTUNITY CARDS ───────────────────────────────────────────────
# On-demand billing — $0 at low volume, scales automatically.
# Primary key: community (PK) + event_date (SK) — supports "show me Tamil
# events sorted by date" queries without a scan.
# GSI on city — supports "show me events in Edison" queries.

resource "aws_dynamodb_table" "opportunities" {
  name         = "${local.name_prefix}-opportunities"
  billing_mode = "PAY_PER_REQUEST"
  hash_key     = "community"
  range_key    = "event_date"

  attribute {
    name = "community"
    type = "S"
  }
  attribute {
    name = "event_date"
    type = "S"
  }
  attribute {
    name = "city"
    type = "S"
  }

  global_secondary_index {
    name            = "city-index"
    hash_key        = "city"
    range_key       = "event_date"
    projection_type = "ALL"
  }

  point_in_time_recovery {
    enabled = var.environment == "prod"
  }

  server_side_encryption {
    enabled = true
  }

  tags = merge(var.tags, { Name = "${local.name_prefix}-opportunities" })
}
