variable "vaulted_backups" {
  description = "Enable with recovery_copies after the recovery administrator attaches the Backup and DR plan."
  type        = bool
  default     = false
  validation {
    condition     = !var.vaulted_backups || var.recovery_copies != null
    error_message = "Provide recovery_copies before enabling vaulted backups."
  }
}
variable "recovery_copies" {
  description = "The source_configuration output from the independently administered Google Cloud recovery-copies root."
  type = object({
    project_id   = string
    window_days  = number
    files_bucket = string
    file_reader  = string
    database_key = string
    vault        = string
    plan         = string
  })
  default = null

  validation {
    condition = var.recovery_copies == null || (
      var.recovery == null &&
      var.recovery_copies.project_id != var.project_id &&
      var.recovery_copies.window_days == var.database_backup_retention_days &&
      var.files_soft_delete_days >= var.recovery_copies.window_days &&
      startswith(var.recovery_copies.database_key, "projects/${var.recovery_copies.project_id}/locations/${var.region}/keyRings/") &&
      startswith(var.recovery_copies.vault, "projects/${var.recovery_copies.project_id}/locations/${var.region}/backupVaults/") &&
      startswith(var.recovery_copies.plan, "projects/${var.recovery_copies.project_id}/locations/${var.region}/backupPlans/") &&
      endswith(var.recovery_copies.file_reader, "@${var.recovery_copies.project_id}.iam.gserviceaccount.com")
    )
    error_message = "Use an independent project's recovery key, vault and plan in the source database region, with matching PITR and sufficient file retention."
  }
}

resource "google_project_service" "backup_dr" {
  count              = var.recovery_copies == null ? 0 : 1
  project            = var.project_id
  service            = "backupdr.googleapis.com"
  disable_on_destroy = false
}

resource "google_storage_bucket_iam_member" "recovery_copy_reader" {
  count  = var.recovery_copies == null ? 0 : 1
  bucket = module.storage.bucket
  role   = "roles/storage.objectViewer"
  member = var.recovery_copies.file_reader
}
