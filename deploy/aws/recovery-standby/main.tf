# Apply in the recovery account using its encrypted state and recovery administrators.
terraform {
  required_version = ">= 1.11"
  required_providers {
    aws = {
      source  = "hashicorp/aws"
      version = ">= 6.73, < 7.0"
    }
  }
  backend "s3" {
    key          = "iki/recovery-standby.tfstate"
    use_lockfile = true
    encrypt      = true
  }
}

variable "deployment" { type = string }
variable "region" { type = string }
variable "recovery_account_id" { type = string }
variable "publisher" {
  type = object({
    account_id       = string
    region           = string
    vpc_id           = string
    database_cidrs   = set(string)
    authority_reader = string
  })
}
variable "network" {
  type = object({
    cidr                  = string
    subnets               = map(string)
    admin_security_groups = set(string)
    flow_logs_bucket_arn  = string
  })
  validation {
    condition     = length(var.network.subnets) >= 2
    error_message = "Supply a standby subnet in each of at least two availability zones."
  }
}
variable "database" {
  type = object({
    major             = string
    class             = string
    snapshot          = string
    storage_limit_gib = number
    serving           = optional(bool, false)
    publisher_egress  = optional(bool, false)
  })
  validation {
    condition     = contains(["17", "18"], var.database.major)
    error_message = "The standby supports PostgreSQL 17 and 18."
  }
}
variable "kms_key_arn" { type = string }
variable "authority_bucket" { type = string }
variable "window_days" {
  type    = number
  default = 35
  validation {
    condition     = floor(var.window_days) == var.window_days && var.window_days >= 7 && var.window_days <= 35
    error_message = "The recovery window must be 7 through 35 days."
  }
}
variable "tags" {
  type    = map(string)
  default = {}
}

provider "aws" {
  region              = var.region
  allowed_account_ids = [var.recovery_account_id]
}

data "aws_partition" "here" {}

locals {
  name          = "${var.deployment}-standby"
  authority_key = "deployments/${var.deployment}/authority.json"
  # Fetch this public CA bundle during artifact preparation and verify the pin before installing it.
  publisher_ca_bundle = {
    url    = "https://truststore.pki.rds.amazonaws.com/global/global-bundle.pem"
    sha256 = "90a6f1a7978a1b1b096dca6c57511ca48d3b8cf052f8e704baf358f34ea2f21b"
  }
}

resource "aws_vpc" "standby" {
  cidr_block           = var.network.cidr
  enable_dns_support   = true
  enable_dns_hostnames = true
  tags                 = var.tags

  lifecycle {
    precondition {
      condition     = var.publisher.account_id != var.recovery_account_id && var.publisher.region != var.region
      error_message = "Use a separate account and Region for the recovery standby."
    }
  }
}


resource "aws_default_security_group" "closed" {
  vpc_id = aws_vpc.standby.id
  tags   = var.tags
}

resource "aws_flow_log" "standby" {
  vpc_id               = aws_vpc.standby.id
  traffic_type         = "ALL"
  log_destination_type = "s3"
  log_destination      = "${var.network.flow_logs_bucket_arn}/standby/"
  tags                 = var.tags
}

resource "aws_subnet" "database" {
  for_each                = var.network.subnets
  vpc_id                  = aws_vpc.standby.id
  availability_zone       = each.key
  cidr_block              = each.value
  map_public_ip_on_launch = false
  tags                    = var.tags
}

resource "aws_route_table" "database" {
  vpc_id = aws_vpc.standby.id
  tags   = var.tags
}

resource "aws_route_table_association" "database" {
  for_each       = aws_subnet.database
  subnet_id      = each.value.id
  route_table_id = aws_route_table.database.id
}

resource "aws_vpc_peering_connection" "source" {
  vpc_id        = aws_vpc.standby.id
  peer_vpc_id   = var.publisher.vpc_id
  peer_owner_id = var.publisher.account_id
  peer_region   = var.publisher.region
  auto_accept   = false
  tags          = var.tags
}

resource "aws_route" "publisher" {
  for_each                  = var.publisher.database_cidrs
  route_table_id            = aws_route_table.database.id
  destination_cidr_block    = each.value
  vpc_peering_connection_id = aws_vpc_peering_connection.source.id
}

resource "aws_db_subnet_group" "standby" {
  name       = local.name
  subnet_ids = [for subnet in aws_subnet.database : subnet.id]
  tags       = var.tags
}

resource "aws_security_group" "standby" {
  name        = local.name
  description = "Recovery-owned clients and publisher-only egress"
  vpc_id      = aws_vpc.standby.id
  tags        = var.tags
}

resource "aws_vpc_security_group_ingress_rule" "recovery_clients" {
  for_each                     = var.network.admin_security_groups
  security_group_id            = aws_security_group.standby.id
  referenced_security_group_id = each.value
  description                  = "PostgreSQL from recovery-owned clients"
  ip_protocol                  = "tcp"
  from_port                    = 5432
  to_port                      = 5432
  tags                         = var.tags
}

resource "aws_vpc_security_group_egress_rule" "publisher" {
  for_each          = var.database.publisher_egress && !var.database.serving ? var.publisher.database_cidrs : toset([])
  security_group_id = aws_security_group.standby.id
  cidr_ipv4         = each.value
  description       = "PostgreSQL to the approved publisher subnet"
  ip_protocol       = "tcp"
  from_port         = 5432
  to_port           = 5432
  tags              = var.tags
}

resource "aws_db_parameter_group" "standby" {
  name   = "${local.name}-postgres${var.database.major}"
  family = "postgres${var.database.major}"
  parameter {
    name         = "rds.force_ssl"
    value        = "1"
    apply_method = "pending-reboot"
  }
  parameter {
    name  = "password_encryption"
    value = "scram-sha-256"
  }
  # Record values stay out of the server log, as on the database it copies (ADR 0395).
  parameter {
    name         = "log_error_verbosity"
    value        = "terse"
    apply_method = "immediate"
  }
  parameter {
    name         = "log_min_error_statement"
    value        = "panic"
    apply_method = "immediate"
  }
  parameter {
    name         = "log_min_duration_statement"
    value        = "-1"
    apply_method = "immediate"
  }
  parameter {
    name         = "log_parameter_max_length"
    value        = "0"
    apply_method = "immediate"
  }
  parameter {
    name         = "log_parameter_max_length_on_error"
    value        = "0"
    apply_method = "immediate"
  }
  tags = var.tags
}


data "aws_iam_policy_document" "monitoring" {
  statement {
    actions = ["sts:AssumeRole"]
    principals {
      type        = "Service"
      identifiers = ["monitoring.rds.amazonaws.com"]
    }
    condition {
      test     = "StringEquals"
      variable = "aws:SourceAccount"
      values   = [var.recovery_account_id]
    }
  }
}

resource "aws_iam_role" "monitoring" {
  name               = "${local.name}-monitoring"
  assume_role_policy = data.aws_iam_policy_document.monitoring.json
  tags               = var.tags
}

resource "aws_iam_role_policy_attachment" "monitoring" {
  role       = aws_iam_role.monitoring.name
  policy_arn = "arn:${data.aws_partition.here.partition}:iam::aws:policy/service-role/AmazonRDSEnhancedMonitoringRole"
}

resource "aws_db_instance" "standby" {
  identifier                            = local.name
  snapshot_identifier                   = var.database.snapshot
  engine                                = "postgres"
  instance_class                        = var.database.class
  db_subnet_group_name                  = aws_db_subnet_group.standby.name
  vpc_security_group_ids                = [aws_security_group.standby.id]
  parameter_group_name                  = aws_db_parameter_group.standby.name
  storage_encrypted                     = true
  kms_key_id                            = var.kms_key_arn
  storage_type                          = "gp3"
  max_allocated_storage                 = var.database.storage_limit_gib
  multi_az                              = var.database.serving
  publicly_accessible                   = false
  iam_database_authentication_enabled   = true
  backup_retention_period               = var.window_days
  deletion_protection                   = true
  delete_automated_backups              = false
  auto_minor_version_upgrade            = true
  monitoring_interval                   = 30
  monitoring_role_arn                   = aws_iam_role.monitoring.arn
  performance_insights_enabled          = true
  performance_insights_kms_key_id       = var.kms_key_arn
  performance_insights_retention_period = 7
  enabled_cloudwatch_logs_exports       = ["postgresql", "upgrade"]
  copy_tags_to_snapshot                 = true
  skip_final_snapshot                   = false
  final_snapshot_identifier             = "${local.name}-final"
  tags                                  = var.tags
  depends_on                            = [aws_iam_role_policy_attachment.monitoring]

  lifecycle {
    ignore_changes = [snapshot_identifier]
    precondition {
      condition = (
        startswith(var.database.snapshot, "arn:${data.aws_partition.here.partition}:rds:${var.region}:${var.recovery_account_id}:snapshot:") &&
        startswith(var.kms_key_arn, "arn:${data.aws_partition.here.partition}:kms:${var.region}:${var.recovery_account_id}:key/")
      )
      error_message = "Use a seed snapshot and encryption key owned by the recovery account in its Region."
    }
  }
}

resource "aws_backup_vault" "standby" {
  name          = local.name
  kms_key_arn   = var.kms_key_arn
  force_destroy = false
  tags          = var.tags
}

resource "aws_backup_vault_lock_configuration" "standby" {
  backup_vault_name   = aws_backup_vault.standby.name
  changeable_for_days = 3
  min_retention_days  = var.window_days
}

data "aws_iam_policy_document" "backup_service" {
  statement {
    actions = ["sts:AssumeRole"]
    principals {
      type        = "Service"
      identifiers = ["backup.amazonaws.com"]
    }
  }
}

resource "aws_iam_role" "backup" {
  name               = "${local.name}-backup"
  assume_role_policy = data.aws_iam_policy_document.backup_service.json
  tags               = var.tags
}

resource "aws_iam_role_policy_attachment" "backup" {
  role       = aws_iam_role.backup.name
  policy_arn = "arn:${data.aws_partition.here.partition}:iam::aws:policy/service-role/AWSBackupServiceRolePolicyForBackup"
}

resource "aws_backup_plan" "standby" {
  name = local.name
  rule {
    rule_name         = "hourly"
    target_vault_name = aws_backup_vault.standby.name
    schedule          = "cron(0 * * * ? *)"
    start_window      = 60
    lifecycle {
      delete_after = var.window_days
    }
  }
  tags = var.tags
}

resource "aws_backup_selection" "standby" {
  name         = local.name
  plan_id      = aws_backup_plan.standby.id
  iam_role_arn = aws_iam_role.backup.arn
  resources    = [aws_db_instance.standby.arn]
  depends_on   = [aws_iam_role_policy_attachment.backup, aws_backup_vault_lock_configuration.standby]
}

resource "aws_s3_bucket" "authority" {
  #checkov:skip=CKV_AWS_18:The recovery account records authority object access with its CloudTrail data events.
  #checkov:skip=CKV_AWS_144:The recovery authority resides in the recovery Region. Only the recovery account owns its version history.
  #checkov:skip=CKV2_AWS_62:Source processes poll the authoritative value without an event dependency.
  #checkov:skip=CKV_AWS_145:Use SSE-S3 so the source's object reader does not receive access to recovery KMS keys.
  bucket        = var.authority_bucket
  force_destroy = false
  tags          = var.tags
}

resource "aws_s3_bucket_public_access_block" "authority" {
  bucket                  = aws_s3_bucket.authority.id
  block_public_acls       = true
  block_public_policy     = true
  ignore_public_acls      = true
  restrict_public_buckets = true
}

resource "aws_s3_bucket_versioning" "authority" {
  bucket = aws_s3_bucket.authority.id
  versioning_configuration {
    status = "Enabled"
  }
}


resource "aws_s3_bucket_server_side_encryption_configuration" "authority" {
  bucket = aws_s3_bucket.authority.id
  rule {
    apply_server_side_encryption_by_default {
      sse_algorithm = "AES256"
    }
  }
}

resource "aws_s3_bucket_lifecycle_configuration" "authority" {
  bucket = aws_s3_bucket.authority.id
  rule {
    id     = "prior-authority-records"
    status = "Enabled"
    filter {}
    noncurrent_version_expiration {
      noncurrent_days = var.window_days + 1
    }
    abort_incomplete_multipart_upload {
      days_after_initiation = 1
    }
  }
  depends_on = [aws_s3_bucket_versioning.authority]
}

data "aws_iam_policy_document" "authority" {
  statement {
    sid       = "ReadOnlyAuthorityRecord"
    actions   = ["s3:GetObject"]
    resources = ["${aws_s3_bucket.authority.arn}/${local.authority_key}"]
    principals {
      type        = "AWS"
      identifiers = [var.publisher.authority_reader]
    }
  }
  statement {
    sid       = "RequireTLS"
    effect    = "Deny"
    actions   = ["s3:*"]
    resources = [aws_s3_bucket.authority.arn, "${aws_s3_bucket.authority.arn}/*"]
    principals {
      type        = "*"
      identifiers = ["*"]
    }
    condition {
      test     = "Bool"
      variable = "aws:SecureTransport"
      values   = ["false"]
    }
  }
}

resource "aws_s3_bucket_policy" "authority" {
  bucket     = aws_s3_bucket.authority.id
  policy     = data.aws_iam_policy_document.authority.json
  depends_on = [aws_s3_bucket_public_access_block.authority]
}

output "authority" {
  value = {
    bucket = aws_s3_bucket.authority.bucket
    key    = local.authority_key
    region = var.region
  }
}

output "publisher_peer" {
  value = {
    connection_id  = aws_vpc_peering_connection.source.id
    database_cidrs = toset([for subnet in aws_subnet.database : subnet.cidr_block])
  }
}

output "standby" {
  value = {
    address = aws_db_instance.standby.address
    arn     = aws_db_instance.standby.arn
    vault   = aws_backup_vault.standby.name
  }
}


output "publisher_ca_bundle" {
  description = "Pinned RDS CA bundle for preparing the subscriber's publisher trust."
  value       = local.publisher_ca_bundle
}

resource "aws_secretsmanager_secret" "publisher" {
  #checkov:skip=CKV2_AWS_57:ADR 0377 rotates the publisher login on schedule and verifies reconnect on the original slot before revoking the old login.
  name        = "${local.name}/publisher"
  description = "Recovery-owned SCRAM publisher credentials"
  kms_key_id  = var.kms_key_arn
  tags        = var.tags
}

output "publisher_secret" {
  description = "Recovery-only secret ARN for the publisher credential."
  value       = aws_secretsmanager_secret.publisher.arn
}
