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
    # The vault's service account, a Cloud SQL operator here so it can back the instance
    # up, and the recovery administrators, who may attach the plan and start backups here
    # and nothing else (ADR 0375).
    vault_service_account = string
    administrators        = list(string)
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
      endswith(var.recovery_copies.file_reader, "@${var.recovery_copies.project_id}.iam.gserviceaccount.com") &&
      length(var.recovery_copies.administrators) > 0 &&
      alltrue([for m in var.recovery_copies.administrators : can(regex("^(user|group|serviceAccount):", m))])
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

# The vault's service account backs the instance up as a Cloud SQL operator here: the
# recovery administrators can't grant that in this project, so this root does.
resource "google_project_iam_member" "recovery_vault" {
  count   = var.recovery_copies == null ? 0 : 1
  project = var.project_id
  role    = "roles/backupdr.cloudSqlOperator"
  member  = "serviceAccount:${var.recovery_copies.vault_service_account}"
}

# What attaching the recovery project's backup plan to this deployment's instance, and
# starting a backup into its vault, needs here, and nothing else (ADR 0375): the recovery
# administrators attach it from their own project, under their own credentials.
locals {
  recovery_attach = [
    "backupdr.backupPlanAssociations.createForCloudSqlInstance",
    "backupdr.backupPlanAssociations.deleteForCloudSqlInstance",
    "backupdr.backupPlanAssociations.fetchForCloudSqlInstance",
    "backupdr.backupPlanAssociations.getForCloudSqlInstance",
    "backupdr.backupPlanAssociations.list",
    "backupdr.backupPlanAssociations.triggerBackupForCloudSqlInstance",
    "backupdr.backupPlanAssociations.updateForCloudSqlInstance",
    "backupdr.dataSourceReferences.fetchForCloudSqlInstance",
    "backupdr.dataSourceReferences.getForCloudSqlInstance",
    "backupdr.dataSourceReferences.list",
    "backupdr.locations.get",
    "backupdr.operations.get",
    "backupdr.operations.list",
    "cloudsql.instances.get",
    # Cloud SQL's side of attaching: which plan protects the instance. Live run
    # ikic-12070343 was refused the association without it.
    "cloudsql.instances.updateBackupDrConfig",
  ]
}

resource "google_project_iam_custom_role" "recovery_attach" {
  count       = var.recovery_copies == null ? 0 : 1
  project     = var.project_id
  role_id     = "${replace(var.name, "-", "_")}_recovery_attach"
  title       = "Attach ${var.name}'s recovery copies"
  description = "Lets the recovery project's administrators attach its backup plan to ${var.name}'s database and start backups into its vault."
  permissions = local.recovery_attach
}

resource "google_project_iam_member" "recovery_attach" {
  for_each = toset(var.recovery_copies == null ? [] : var.recovery_copies.administrators)
  project  = var.project_id
  role     = google_project_iam_custom_role.recovery_attach[0].id
  member   = each.value
}

# A point-in-time restore from the vault into the recovery project is checked as a clone of
# this deployment's instance, here: live run ikic-12071144's restore was refused
# cloudsql.instances.clone on the source instance, which Google's documentation doesn't
# say (ADR 0375). Its own role, granted only on the instance that serves, so the recovery
# administrators can clone nothing else here; the attach role stays unconditional because
# its permissions name associations and data sources, not the instance.
resource "google_project_iam_custom_role" "recovery_clone" {
  count       = var.recovery_copies == null ? 0 : 1
  project     = var.project_id
  role_id     = "${replace(var.name, "-", "_")}_recovery_clone"
  title       = "Restore ${var.name}'s database from its recovery copies"
  description = "Lets the recovery project's administrators restore ${var.name}'s serving database to a point in time from their vault."
  permissions = ["cloudsql.instances.clone"]
}

resource "google_project_iam_member" "recovery_clone" {
  for_each = toset(var.recovery_copies == null ? [] : var.recovery_copies.administrators)
  project  = var.project_id
  role     = google_project_iam_custom_role.recovery_clone[0].id
  member   = each.value
  condition {
    title       = "Only ${module.database.instance}"
    description = "The instance this deployment serves from, and no other."
    expression  = "resource.name == \"projects/${var.project_id}/instances/${module.database.instance}\""
  }
}
