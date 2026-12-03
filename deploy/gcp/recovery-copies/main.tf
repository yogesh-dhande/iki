# Apply with the recovery project's identity and its separately encrypted state.
terraform {
  required_version = ">= 1.11"
  required_providers {
    google = {
      source  = "hashicorp/google"
      version = ">= 8.11, < 9.0"
    }
    google-beta = {
      source  = "hashicorp/google-beta"
      version = ">= 8.11, < 9.0"
    }
  }
  backend "gcs" {
    prefix = "iki/recovery-copies"
  }
}

provider "google" {
  project = var.project_id
  region  = var.region
}

provider "google-beta" {
  project = var.project_id
  region  = var.region
}

variable "project_id" {
  type = string
  validation {
    condition     = var.project_id != var.source_project_id
    error_message = "The files, vault and encryption keys must be in a separate recovery project."
  }
}
variable "region" {
  description = "The source Cloud SQL region, which also houses the recovery project's DB key."
  type        = string
}
variable "source_project_id" {
  type = string
}
variable "source_project_number" {
  type = string
}
variable "deployment" {
  type = string
}
variable "association_enabled" {
  description = "Associate the already provisioned production instance with the vault."
  type        = bool
  default     = false
}
variable "vault_lock_time" {
  description = "RFC3339 time after which the vault's minimum retention can no longer be lowered."
  type        = string
  validation {
    condition     = can(formatdate("YYYY", var.vault_lock_time))
    error_message = "Enter an RFC3339 vault lock effective time."
  }
}
variable "window_days" {
  type = number
  validation {
    condition     = floor(var.window_days) == var.window_days && var.window_days >= 7 && var.window_days <= 35
    error_message = "The shared recovery window must be 7 through 35 days."
  }
}
variable "files_prefix" {
  type    = string
  default = ""
}
variable "replicator_image" {
  description = "The released Iki server image mirrored into Artifact Registry controlled by the recovery administrators."
  type        = string
  validation {
    condition     = can(regex("^[a-z0-9-]+-docker[.]pkg[.]dev/${var.project_id}/.+@sha256:[0-9a-f]{64}$", var.replicator_image))
    error_message = "Pin the mirrored recovery replicator image by digest in the recovery project."
  }
}

locals {
  name          = "${var.deployment}-recovery"
  source_bucket = "${var.deployment}-files-${var.source_project_id}"
  source_sql    = "serviceAccount:service-${var.source_project_number}@gcp-sa-cloud-sql.iam.gserviceaccount.com"
  observer      = "serviceAccount:${substr(var.deployment, 0, 16)}-bkh-${substr(sha256(var.deployment), 0, 8)}@${var.source_project_id}.iam.gserviceaccount.com"
  seconds       = var.window_days * 86400
}

resource "google_project_service" "recovery" {
  for_each = toset([
    "artifactregistry.googleapis.com", "backupdr.googleapis.com", "cloudkms.googleapis.com",
    "cloudscheduler.googleapis.com", "run.googleapis.com", "storage.googleapis.com",
  ])
  service            = each.value
  disable_on_destroy = false
}

resource "google_project_service_identity" "backup_dr" {
  provider   = google-beta
  project    = var.project_id
  service    = "backupdr.googleapis.com"
  depends_on = [google_project_service.recovery]
}

data "google_storage_project_service_account" "recovery" {
  project    = var.project_id
  depends_on = [google_project_service.recovery]
}

resource "google_kms_key_ring" "recovery" {
  name       = local.name
  location   = var.region
  depends_on = [google_project_service.recovery]
}
resource "google_kms_crypto_key" "recovery" {
  #checkov:skip=CKV_GCP_82:Provider deletion protection retains the keys at every apply.
  for_each                   = toset(["files", "database", "vault"])
  name                       = each.value
  key_ring                   = google_kms_key_ring.recovery.id
  rotation_period            = "7776000s"
  destroy_scheduled_duration = "${local.seconds}s"
  deletion_policy            = "PREVENT"
}

resource "google_kms_crypto_key_iam_member" "files" {
  crypto_key_id = google_kms_crypto_key.recovery["files"].id
  role          = "roles/cloudkms.cryptoKeyEncrypterDecrypter"
  member        = "serviceAccount:${data.google_storage_project_service_account.recovery.email_address}"
}

resource "google_kms_crypto_key_iam_member" "source_database" {
  crypto_key_id = google_kms_crypto_key.recovery["database"].id
  role          = "roles/cloudkms.cryptoKeyEncrypterDecrypter"
  member        = local.source_sql
}

resource "google_storage_bucket" "files" {
  #checkov:skip=CKV_GCP_62:Read/write audit logging is administered on the dedicated project.
  name                        = "${local.name}-${var.project_id}"
  location                    = var.region
  uniform_bucket_level_access = true
  public_access_prevention    = "enforced"
  force_destroy               = false
  versioning {
    enabled = true
  }
  retention_policy {
    is_locked        = true
    retention_period = local.seconds
  }
  encryption {
    default_kms_key_name = google_kms_crypto_key.recovery["files"].id
  }
  depends_on = [google_project_service.recovery, google_kms_crypto_key_iam_member.files]
}

# The vault uses its own key. Cloud SQL backups inherit the instance's key, which is
# therefore also created here. The workload service agent only gets encrypt/decrypt.
resource "google_kms_crypto_key_iam_member" "vault" {
  for_each      = toset(["database", "vault"])
  crypto_key_id = google_kms_crypto_key.recovery[each.value].id
  role          = "roles/cloudkms.cryptoKeyEncrypterDecrypter"
  member        = google_project_service_identity.backup_dr.member
}

resource "google_backup_dr_backup_vault" "database" {
  backup_vault_id                            = local.name
  location                                   = var.region
  backup_minimum_enforced_retention_duration = "${local.seconds}s"
  effective_time                             = var.vault_lock_time
  access_restriction                         = "WITHIN_ORGANIZATION"
  encryption_config {
    kms_key_name = google_kms_crypto_key.recovery["vault"].id
  }
  depends_on = [google_kms_crypto_key_iam_member.vault]
}

resource "google_backup_dr_backup_plan" "database" {
  backup_plan_id     = local.name
  location           = var.region
  resource_type      = "sqladmin.googleapis.com/Instance"
  backup_vault       = google_backup_dr_backup_vault.database.id
  log_retention_days = var.window_days
  backup_rules {
    rule_id = "six-hourly"
    # Preserve a snapshot anchor for the oldest retained transaction logs.
    backup_retention_days = var.window_days + 1
    standard_schedule {
      recurrence_type  = "HOURLY"
      hourly_frequency = 6
      time_zone        = "UTC"
      backup_window {
        start_hour_of_day = 0
        end_hour_of_day   = 24
      }
    }
  }
}

resource "google_kms_crypto_key_iam_member" "vault_service_database" {
  crypto_key_id = google_kms_crypto_key.recovery["database"].id
  role          = "roles/cloudkms.cryptoKeyEncrypterDecrypter"
  member        = "serviceAccount:${google_backup_dr_backup_vault.database.service_account}"
}

resource "google_project_iam_member" "vault_service_source" {
  count   = var.association_enabled ? 1 : 0
  project = var.source_project_id
  role    = "roles/backupdr.cloudSqlOperator"
  member  = "serviceAccount:${google_backup_dr_backup_vault.database.service_account}"
}

resource "google_backup_dr_backup_plan_association" "source" {
  count                      = var.association_enabled ? 1 : 0
  project                    = var.source_project_id
  location                   = var.region
  backup_plan_association_id = local.name
  resource_type              = "sqladmin.googleapis.com/Instance"
  resource                   = "projects/${var.source_project_id}/instances/${var.deployment}"
  backup_plan                = google_backup_dr_backup_plan.database.id
  deletion_policy            = "PREVENT"
  depends_on                 = [google_project_iam_member.vault_service_source, google_kms_crypto_key_iam_member.vault_service_database]
}

resource "google_project_iam_custom_role" "observe" {
  role_id = "${replace(var.deployment, "-", "_")}_observe_recovery"
  title   = "Read locked Iki recovery copies"
  permissions = [
    "backupdr.backupPlans.get", "backupdr.backupVaults.get", "backupdr.bvdataSources.list",
    "backupdr.bvbackups.list",
  ]
}

resource "google_project_iam_member" "observe" {
  count   = var.association_enabled ? 1 : 0
  project = var.project_id
  role    = google_project_iam_custom_role.observe.name
  member  = local.observer
}
resource "google_storage_bucket_iam_member" "observe" {
  count  = var.association_enabled ? 1 : 0
  bucket = google_storage_bucket.files.name
  role   = "roles/storage.legacyBucketReader"
  member = local.observer
}

output "source_configuration" {
  description = "Set the production root's recovery_copies to these recovery-project identifiers."
  value = {
    project_id   = var.project_id
    window_days  = var.window_days
    database_key = google_kms_crypto_key.recovery["database"].id
    vault        = google_backup_dr_backup_vault.database.id
    plan         = google_backup_dr_backup_plan.database.id
    files_bucket = google_storage_bucket.files.name
    file_reader  = google_service_account.replicator.member
  }
}
