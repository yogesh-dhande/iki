variable "recovery_copies" {
  description = "The source_configuration output from the separately administered AWS recovery-copies root."
  type = object({
    account_id     = string
    bucket_arn     = string
    bucket_key_arn = string
    observer_arn   = string
    region         = string
    vault_arn      = string
    vault_key_arn  = string
    window_days    = number
  })
  default = null

  validation {
    condition = var.recovery_copies == null || (
      var.recovery_copies.region == var.dr_region &&
      var.recovery_copies.window_days == coalesce(var.database.backup_retention_days, 35) &&
      can(regex("^[0-9]{12}$", var.recovery_copies.account_id)) &&
      can(regex(":backup:${var.recovery_copies.region}:${var.recovery_copies.account_id}:backup-vault:", var.recovery_copies.vault_arn)) &&
      can(regex(":kms:${var.recovery_copies.region}:${var.recovery_copies.account_id}:key/", var.recovery_copies.vault_key_arn)) &&
      can(regex(":kms:${var.recovery_copies.region}:${var.recovery_copies.account_id}:key/", var.recovery_copies.bucket_key_arn)) &&
      can(regex(":iam::${var.recovery_copies.account_id}:role/", var.recovery_copies.observer_arn)) &&
      try(endswith(var.recovery_copies.bucket_arn, "-recovery-${var.recovery_copies.account_id}"), false)
    )
    error_message = "Recovery must use the recovery account's bucket, vault, keys and observer in dr_region, and the same window as database PITR."
  }
}

data "aws_partition" "recovery" {
  count = var.recovery_copies == null ? 0 : 1
}

resource "aws_backup_vault" "recovery_source" {
  count       = var.recovery_copies == null ? 0 : 1
  name        = "${var.name}-copy-source"
  kms_key_arn = module.database.kms_key_arn

  lifecycle {
    precondition {
      condition     = local.account != var.recovery_copies.account_id
      error_message = "Locked copies must be in an AWS account other than the source account."
    }
  }
}

resource "aws_iam_role" "recovery_backup" {
  count = var.recovery_copies == null ? 0 : 1
  name  = "${var.name}-recovery-backup"
  assume_role_policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Effect    = "Allow"
      Principal = { Service = "backup.amazonaws.com" }
      Action    = "sts:AssumeRole"
    }]
  })
}

resource "aws_iam_role_policy_attachment" "recovery_backup" {
  count      = var.recovery_copies == null ? 0 : 1
  role       = aws_iam_role.recovery_backup[0].name
  policy_arn = "arn:${data.aws_partition.recovery[0].partition}:iam::aws:policy/service-role/AWSBackupServiceRolePolicyForBackup"
}

resource "aws_iam_role_policy" "recovery_backup" {
  count = var.recovery_copies == null ? 0 : 1
  role  = aws_iam_role.recovery_backup[0].name
  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [
      {
        Effect   = "Allow"
        Action   = "backup:CopyIntoBackupVault"
        Resource = var.recovery_copies.vault_arn
      },
      {
        Effect   = "Allow"
        Action   = ["kms:Encrypt", "kms:Decrypt", "kms:ReEncryptTo", "kms:GenerateDataKey*", "kms:DescribeKey", "kms:CreateGrant"]
        Resource = var.recovery_copies.vault_key_arn
        Condition = {
          StringEquals = {
            "kms:ViaService" = [
              "rds.${var.recovery_copies.region}.${data.aws_partition.recovery[0].dns_suffix}",
              "backup.${var.recovery_copies.region}.${data.aws_partition.recovery[0].dns_suffix}",
            ]
          }
        }
      }
    ]
  })
}

resource "aws_backup_plan" "recovery" {
  count = var.recovery_copies == null ? 0 : 1
  name  = "${var.name}-hourly-locked-snapshots"
  rule {
    rule_name                = "hourly-snapshot"
    target_vault_name        = aws_backup_vault.recovery_source[0].name
    schedule                 = "cron(15 * ? * * *)"
    start_window             = 60
    completion_window        = 180
    enable_continuous_backup = false
    lifecycle {
      delete_after = 7
    }
    copy_action {
      destination_vault_arn = var.recovery_copies.vault_arn
      lifecycle {
        delete_after = var.recovery_copies.window_days
      }
    }
  }
}

resource "aws_backup_selection" "recovery" {
  count        = var.recovery_copies == null ? 0 : 1
  name         = "${var.name}-database"
  plan_id      = aws_backup_plan.recovery[0].id
  iam_role_arn = aws_iam_role.recovery_backup[0].arn
  resources    = [module.database.arn]
  depends_on   = [aws_iam_role_policy.recovery_backup, aws_iam_role_policy_attachment.recovery_backup]
}
