################################################################################
# environments/prod/main.tf
# Prod environment — multi-AZ, alarms enabled, longer log retention, PITR on.
# Deployed only via manual approval in CI/CD pipeline.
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
    bucket         = "orbit-tf-state-prod"
    key            = "cultural-signal-layer/terraform.tfstate"
    region         = "us-east-1"
    dynamodb_table = "orbit-tf-lock-prod"
    encrypt        = true
  }
}

provider "aws" {
  region = "us-east-1"

  default_tags {
    tags = local.common_tags
  }
}

locals {
  environment = "prod"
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
  vpc_cidr           = "10.1.0.0/16"
  availability_zones = ["us-east-1a", "us-east-1b"]  # multi-AZ in prod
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
  enable_alarms      = true    # alarms active in prod
  log_retention_days = 90
  dlq_name           = module.compute.ingest_dlq_name
  alert_email        = var.alert_email
  tags               = local.common_tags
}

output "api_endpoint" {
  value       = module.compute.api_endpoint
  description = "Production API endpoint"
}
