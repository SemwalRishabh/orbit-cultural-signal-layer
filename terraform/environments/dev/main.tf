################################################################################
# environments/dev/main.tf
# Dev environment — single AZ, no alarms, shorter log retention, low cost.
# This is where CI/CD deploys on every merge to main.
################################################################################

terraform {
  required_version = ">= 1.6"

  required_providers {
    aws = {
      source  = "hashicorp/aws"
      version = "~> 5.0"
    }
  }

  backend "s3" {
    bucket       = "orbit-tf-state-dev-example1"
    key          = "cultural-signal-layer/terraform.tfstate"
    region       = "us-east-1"
    use_lockfile = true
    encrypt      = true
  }
}

provider "aws" {
  region = "us-east-1"

  default_tags {
    tags = local.common_tags
  }
}

locals {
  environment = "dev"
  common_tags = {
    Project     = "orbit-cultural-signal-layer"
    Environment = local.environment
    ManagedBy   = "terraform"
  }
}

module "networking" {
  source = "../../modules/networking"

  environment        = local.environment
  aws_region         = "us-east-1"
  vpc_cidr           = "10.0.0.0/16"
  availability_zones = ["us-east-1a"]  # single AZ in dev — saves cost
  tags               = local.common_tags
}

module "storage" {
  source = "../../modules/storage"

  environment       = local.environment
  ingest_queue_arn  = module.compute.ingest_queue_arn
  tags              = local.common_tags
}

module "compute" {
  source = "../../modules/compute"

  environment           = local.environment
  private_subnet_ids    = module.networking.private_subnet_ids
  lambda_sg_id          = module.networking.lambda_sg_id
  raw_bucket_arn        = module.storage.raw_bucket_arn
  processed_bucket_arn  = module.storage.processed_bucket_arn
  processed_bucket_id   = module.storage.processed_bucket_id
  processed_bucket_name = module.storage.processed_bucket_name
  dynamodb_table_name   = module.storage.dynamodb_table_name
  dynamodb_table_arn    = module.storage.dynamodb_table_arn
  tags                  = local.common_tags
}

module "observability" {
  source = "../../modules/observability"

  environment        = local.environment
  enable_alarms      = false   # no pager alerts in dev
  log_retention_days = 7
  dlq_name           = module.compute.ingest_dlq_name
  alert_email        = var.alert_email
  tags               = local.common_tags
}

# ── OUTPUTS ───────────────────────────────────────────────────────────────────

output "api_endpoint" {
  value       = module.compute.api_endpoint
  description = "Base URL for the opportunities API"
}

output "raw_bucket_name" {
  value       = module.storage.raw_bucket_name
  description = "Upload seed data here: aws s3 cp events.json s3://<bucket>/raw/"
}
