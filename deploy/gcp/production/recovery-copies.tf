variable "recovery_copies" {
  description = "The recovery project's locked file copy configuration."
  type = object({
    project_id   = string
    window_days  = number
    files_bucket = string
    file_reader  = string
  })
  default = null

  validation {
    condition = var.recovery_copies == null || try(
      var.recovery_copies.project_id != var.project_id &&
      var.recovery_copies.window_days == var.database_backup_retention_days &&
      var.files_soft_delete_days >= var.recovery_copies.window_days &&
      endswith(var.recovery_copies.file_reader, "@${var.recovery_copies.project_id}.iam.gserviceaccount.com"), false
    )
    error_message = "Use an independent project's file reader and a file retention window that covers the database recovery window."
  }
}

resource "google_storage_bucket_iam_member" "recovery_copy_reader" {
  count  = var.recovery_copies == null ? 0 : 1
  bucket = module.storage.bucket
  role   = "roles/storage.objectViewer"
  member = var.recovery_copies.file_reader
}
