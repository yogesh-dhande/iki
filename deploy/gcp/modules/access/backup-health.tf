variable "backup_health" {
  description = "Give the dedicated collector read access to Cloud SQL and Monitoring."
  type        = bool
  default     = false
}

resource "google_service_account" "backup_health" {
  count        = var.backup_health ? 1 : 0
  project      = var.project_id
  account_id   = "${substr(var.name, 0, 16)}-bkh-${substr(sha256(var.name), 0, 8)}"
  display_name = "${var.name}: backup health"
}

resource "google_service_account_iam_member" "backup_health" {
  count              = var.backup_health ? 1 : 0
  service_account_id = google_service_account.backup_health[0].name
  role               = "roles/iam.workloadIdentityUser"
  member             = "serviceAccount:${local.pool}[${var.namespace}/${var.release}-backup-health]"
}

# Cloud SQL backup listing and Monitoring time-series queries are project permissions.
# The collector requests only this deployment's instance and bucket.
resource "google_project_iam_custom_role" "backup_health" {
  count       = var.backup_health ? 1 : 0
  project     = var.project_id
  role_id     = "${local.role_prefix}_backup_health"
  title       = "${var.name}: backup health"
  permissions = ["cloudsql.instances.get", "cloudsql.backupRuns.list", "monitoring.timeSeries.list"]
}

resource "google_project_iam_member" "backup_health" {
  count      = var.backup_health ? 1 : 0
  project    = var.project_id
  role       = google_project_iam_custom_role.backup_health[0].id
  member     = google_service_account.backup_health[0].member
  depends_on = [time_sleep.roles]
}

output "backup_health_service_account" {
  description = "The collector's Google identity, when configured."
  value       = one(google_service_account.backup_health[*].email)
}
