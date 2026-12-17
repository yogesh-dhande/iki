variable "recovery_copies" {
  description = "The source_configuration output from the separately administered AWS recovery-copies root."
  type = object({
    account_id     = string
    bucket_arn     = string
    bucket_key_arn = string
    observer_arn   = string
    region         = string
    window_days    = number
  })
  default = null

  validation {
    condition = var.recovery_copies == null || (
      var.recovery_copies.region == var.dr_region &&
      var.recovery_copies.window_days == coalesce(var.database.backup_retention_days, 35) &&
      can(regex("^[0-9]{12}$", var.recovery_copies.account_id)) &&
      can(regex(":kms:${var.recovery_copies.region}:${var.recovery_copies.account_id}:key/", var.recovery_copies.bucket_key_arn)) &&
      can(regex(":iam::${var.recovery_copies.account_id}:role/", var.recovery_copies.observer_arn)) &&
      try(endswith(var.recovery_copies.bucket_arn, "-recovery-${var.recovery_copies.account_id}"), false)
    )
    error_message = "Recovery must use the recovery account's bucket, key and observer in dr_region, and the same window as database PITR."
  }
}
