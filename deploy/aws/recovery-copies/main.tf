# Apply under the recovery account's administrators, using their encrypted state.
terraform {
  required_version = ">= 1.11"
  required_providers {
    aws = {
      source  = "hashicorp/aws"
      version = ">= 6.73, < 7.0"
    }
  }
  backend "s3" {
    key          = "iki/recovery-copies.tfstate"
    use_lockfile = true
    encrypt      = true
  }
}

provider "aws" {
  region              = var.region
  allowed_account_ids = [var.recovery_account_id]
}

variable "region" {
  type = string
}
variable "deployment" {
  type = string
}
variable "source_account_id" {
  type = string
}
variable "recovery_account_id" {
  type = string
  validation {
    condition     = var.recovery_account_id != var.source_account_id && alltrue([for id in [var.recovery_account_id, var.source_account_id] : can(regex("^[0-9]{12}$", id))])
    error_message = "Use distinct source and recovery AWS account IDs."
  }
}
variable "window_days" {
  type = number
  validation {
    condition     = floor(var.window_days) == var.window_days && var.window_days >= 7 && var.window_days <= 35
    error_message = "The shared recovery window must be 7 through 35 days."
  }
}

variable "kms_key_arns" {
  description = "Existing recovery-account keys in the recovery Region. Their administrator provisions the policies for replication and backup."
  type = object({
    files = optional(string)
    vault = optional(string)
  })
  default  = {}
  nullable = false

  validation {
    condition = alltrue([
      for arn in values(var.kms_key_arns) : arn == null || try(split(":", arn)[4] == var.recovery_account_id, false)
    ])
    error_message = "The recovery keys must be owned by the independent recovery account."
  }
}

module "external_keys" {
  source = "../modules/key-reference"
  keys   = var.kms_key_arns
}

locals {
  files_key_arn = var.kms_key_arns.files == null ? aws_kms_key.files[0].arn : module.external_keys.arns["files"]
  vault_key_arn = var.kms_key_arns.vault == null ? aws_kms_key.database[0].arn : module.external_keys.arns["vault"]
}

data "aws_partition" "here" {}

locals {
  partition        = data.aws_partition.here.partition
  recovery_root    = "arn:${local.partition}:iam::${var.recovery_account_id}:root"
  source_root      = "arn:${local.partition}:iam::${var.source_account_id}:root"
  replication_role = "arn:${local.partition}:iam::${var.source_account_id}:role/${var.deployment}-files-replication"
  backup_role      = "arn:${local.partition}:iam::${var.source_account_id}:role/${var.deployment}-recovery-backup"
  backup_service   = "arn:${local.partition}:iam::${var.source_account_id}:role/aws-service-role/backup.amazonaws.com/AWSServiceRoleForBackup"
  observer_role    = "arn:${local.partition}:iam::${var.source_account_id}:role/${var.deployment}-backup-health"
  bucket           = "${var.deployment}-recovery-${var.recovery_account_id}"
  bucket_arn       = "arn:${local.partition}:s3:::${local.bucket}"
  vault_name       = "${var.deployment}-recovery"
  database_services = [
    "rds.${var.region}.${data.aws_partition.here.dns_suffix}",
    "backup.${var.region}.${data.aws_partition.here.dns_suffix}",
  ]
  storage_service = "s3.${var.region}.${data.aws_partition.here.dns_suffix}"
  key_administration = {
    Sid       = "RecoveryAccountAdministersKey"
    Effect    = "Allow"
    Principal = { AWS = local.recovery_root }
    Action    = "kms:*"
    Resource  = "*"
  }
}

moved {
  from = aws_kms_key.files
  to   = aws_kms_key.files[0]
}

resource "aws_kms_key" "files" {
  count                   = var.kms_key_arns.files == null ? 1 : 0
  description             = "${var.deployment} isolated file and receipt copies"
  enable_key_rotation     = true
  deletion_window_in_days = 30
  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [local.key_administration, {
      Sid       = "EncryptReplicas"
      Effect    = "Allow"
      Principal = { AWS = local.source_root }
      Action    = ["kms:Encrypt", "kms:GenerateDataKey"]
      Resource  = "*"
      Condition = {
        ArnEquals    = { "aws:PrincipalArn" = local.replication_role }
        StringEquals = { "kms:ViaService" = local.storage_service }
        StringLike   = { "kms:EncryptionContext:aws:s3:arn" = "${local.bucket_arn}/*" }
      }
    }]
  })
  lifecycle {
    prevent_destroy = true
  }
}

resource "aws_s3_bucket" "files" {
  #checkov:skip=CKV_AWS_18:Use recovery-account CloudTrail data events for access to this independent copy.
  #checkov:skip=CKV_AWS_144:This is the cross-account replica.
  #checkov:skip=CKV2_AWS_62:Nothing acts on replica arrival.
  #checkov:skip=CKV2_AWS_61:Durable versions remain usable by retained database backups, even if the file predates the database window.
  bucket              = local.bucket
  object_lock_enabled = true
  lifecycle {
    prevent_destroy = true
  }
}

resource "aws_s3_bucket_versioning" "files" {
  bucket = aws_s3_bucket.files.id
  versioning_configuration {
    status = "Enabled"
  }
}
resource "aws_s3_bucket_object_lock_configuration" "files" {
  bucket = aws_s3_bucket.files.id
  rule {
    default_retention {
      mode = "COMPLIANCE"
      days = var.window_days
    }
  }
  depends_on = [aws_s3_bucket_versioning.files]
}
resource "aws_s3_bucket_public_access_block" "files" {
  bucket                  = aws_s3_bucket.files.id
  block_public_acls       = true
  block_public_policy     = true
  ignore_public_acls      = true
  restrict_public_buckets = true
}
resource "aws_s3_bucket_ownership_controls" "files" {
  bucket = aws_s3_bucket.files.id
  rule {
    object_ownership = "BucketOwnerEnforced"
  }
}
resource "aws_s3_bucket_server_side_encryption_configuration" "files" {
  bucket = aws_s3_bucket.files.id
  rule {
    apply_server_side_encryption_by_default {
      sse_algorithm     = "aws:kms"
      kms_master_key_id = local.files_key_arn
    }
  }
}

data "aws_iam_policy_document" "files" {
  statement {
    sid       = "ReceiveVersions"
    actions   = ["s3:ReplicateObject"]
    resources = ["${local.bucket_arn}/*"]
    principals {
      type        = "AWS"
      identifiers = [local.source_root]
    }
    condition {
      test     = "ArnEquals"
      variable = "aws:PrincipalArn"
      values   = [local.replication_role]
    }
  }
  statement {
    sid         = "SourceHasNoOtherAccess"
    effect      = "Deny"
    not_actions = ["s3:ReplicateObject"]
    resources   = [local.bucket_arn, "${local.bucket_arn}/*"]
    principals {
      type        = "AWS"
      identifiers = [local.source_root]
    }
  }
  statement {
    sid       = "DenyWithoutTLS"
    effect    = "Deny"
    actions   = ["s3:*"]
    resources = [local.bucket_arn, "${local.bucket_arn}/*"]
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

resource "aws_s3_bucket_policy" "files" {
  bucket     = aws_s3_bucket.files.id
  policy     = data.aws_iam_policy_document.files.json
  depends_on = [aws_s3_bucket_object_lock_configuration.files, aws_s3_bucket_public_access_block.files]
}

moved {
  from = aws_kms_key.database
  to   = aws_kms_key.database[0]
}

resource "aws_kms_key" "database" {
  count                   = var.kms_key_arns.vault == null ? 1 : 0
  description             = "${var.deployment} isolated database snapshots"
  enable_key_rotation     = true
  deletion_window_in_days = 30
  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [local.key_administration, {
      Sid       = "EncryptCopies"
      Effect    = "Allow"
      Principal = { AWS = local.source_root }
      Action    = ["kms:Encrypt", "kms:Decrypt", "kms:ReEncryptTo", "kms:GenerateDataKey*", "kms:DescribeKey"]
      Resource  = "*"
      Condition = {
        ArnEquals    = { "aws:PrincipalArn" = [local.backup_role, local.backup_service] }
        StringEquals = { "kms:ViaService" = local.database_services }
      }
      }, {
      Sid       = "AllowGrantForManagedBackup"
      Effect    = "Allow"
      Principal = { AWS = local.source_root }
      Action    = "kms:CreateGrant"
      Resource  = "*"
      Condition = {
        ArnEquals    = { "aws:PrincipalArn" = [local.backup_role, local.backup_service] }
        StringEquals = { "kms:ViaService" = local.database_services }
        Bool         = { "kms:GrantIsForAWSResource" = "true" }
      }
    }]
  })
  lifecycle {
    prevent_destroy = true
  }
}

resource "aws_backup_vault" "database" {
  name        = local.vault_name
  kms_key_arn = local.vault_key_arn
  lifecycle {
    prevent_destroy = true
  }
}

resource "aws_backup_vault_lock_configuration" "database" {
  backup_vault_name   = aws_backup_vault.database.name
  changeable_for_days = 3
  min_retention_days  = var.window_days
}

resource "aws_backup_vault_policy" "database" {
  backup_vault_name = aws_backup_vault.database.name
  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Sid       = "SourceMayOnlyCopyIntoVault"
      Effect    = "Allow"
      Principal = { AWS = local.source_root }
      Action    = "backup:CopyIntoBackupVault"
      Resource  = aws_backup_vault.database.arn
      Condition = {
        ArnEquals = { "aws:PrincipalArn" = [local.backup_role, local.backup_service] }
      }
    }]
  })
  depends_on = [aws_backup_vault_lock_configuration.database]
}

resource "aws_iam_role" "observer" {
  name = "${var.deployment}-read-locked-backups"
  assume_role_policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Effect    = "Allow"
      Principal = { AWS = local.source_root }
      Action    = "sts:AssumeRole"
      Condition = { ArnEquals = { "aws:PrincipalArn" = local.observer_role } }
    }]
  })
}
resource "aws_iam_role_policy" "observer" {
  role = aws_iam_role.observer.name
  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Effect   = "Allow"
      Action   = ["backup:DescribeBackupVault", "backup:ListRecoveryPointsByBackupVault"]
      Resource = aws_backup_vault.database.arn
      }, {
      Effect   = "Allow"
      Action   = "rds:DescribeDBSnapshots"
      Resource = "arn:${local.partition}:rds:${var.region}:${var.recovery_account_id}:snapshot:awsbackup:*"
      }, {
      Effect   = "Allow"
      Action   = "s3:GetBucketObjectLockConfiguration"
      Resource = local.bucket_arn
    }]
  })
}

output "source_configuration" {
  description = "Pass these non-secret identifiers to production as recovery_copies."
  value = {
    account_id     = var.recovery_account_id
    region         = var.region
    window_days    = var.window_days
    bucket_arn     = aws_s3_bucket.files.arn
    bucket_key_arn = local.files_key_arn
    vault_arn      = aws_backup_vault.database.arn
    vault_key_arn  = local.vault_key_arn
    observer_arn   = aws_iam_role.observer.arn
  }
}

output "external_deployment_keys" {
  description = "Referenced keys for the operator's saved-plan check."
  value       = { for role, arn in module.external_keys.arns : "recovery_${role}" => arn }
}
