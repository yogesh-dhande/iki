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
  description = "Associate the already provisioned production instance with the vault, and start the file copy job. Needs replicator_image, and the source root applied with this root's source_configuration (it grants the vault's service account and the administrators what attaching needs)."
  type        = bool
  default     = false
  validation {
    condition     = !var.association_enabled || var.replicator_image != null
    error_message = "Mirror the released server image into this project and set replicator_image before attaching."
  }
}
variable "instance" {
  description = "The source's Cloud SQL instance the backup plan protects: the deployment's own, or, after a rollback or a restore in the same project, the instance the deployment now serves from (ADR 0375). Moving the plan to another instance replaces the association: attach the new one before detaching the old."
  type        = string
  default     = null
}
variable "administrators" {
  description = "The recovery project's administrators, as IAM members: the source root lets them attach the backup plan to its instance and start backups there, and nothing else in the source project."
  type        = list(string)
  validation {
    condition     = length(var.administrators) > 0 && alltrue([for m in var.administrators : can(regex("^(user|group|serviceAccount):", m))])
    error_message = "Name at least one administrator, as user:, group: or serviceAccount:."
  }
}
variable "deletion_protection" {
  description = "Refuse to delete the copy job and the escrowed secrets. Set false and apply only to retire these copies once their window has passed; the locked bucket and vault hold theirs regardless."
  type        = bool
  default     = true
}
variable "image_pushers" {
  description = "Who may push released images into the recovery registry, as IAM members (the source's release automation): add-only, under <deployment>_release_push. They can upload and tag, never move a tag, delete or change an image (ADR 0375)."
  type        = list(string)
  default     = []
}
variable "image_readers" {
  description = "Who may pull from the recovery registry, as IAM members: a deployment restored from these copies (its nodes' and VM tier's service accounts), once it's made."
  type        = list(string)
  default     = []
}
variable "escrow_writers" {
  description = "Who may add versions of the source's secrets to the escrow here, as IAM members (the source's administrators or their automation): they can add a version, and never read, disable or destroy one."
  type        = list(string)
  default     = []
}
variable "vault_lock_time" {
  description = "RFC3339 time from which the vault's minimum retention can no longer be lowered: 1 to 30 days after the apply that makes the vault, Backup and DR's limit. Until then Backup Health shows the locked window and the locked backup as unverified."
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
  description = "The released Iki server image mirrored into Artifact Registry controlled by the recovery administrators. It may be left unset until attaching: the copy job is made once it's given."
  type        = string
  default     = null
  validation {
    condition     = var.replicator_image == null || can(regex("^[a-z0-9-]+-docker[.]pkg[.]dev/${var.project_id}/.+@sha256:[0-9a-f]{64}$", var.replicator_image))
    error_message = "Pin the mirrored recovery replicator image by digest in the recovery project."
  }
}

locals {
  name          = "${var.deployment}-recovery"
  source_bucket = "${var.deployment}-files-${var.source_project_id}"
  source_sql    = "serviceAccount:service-${var.source_project_number}@gcp-sa-cloud-sql.iam.gserviceaccount.com"
  observer      = "serviceAccount:${substr(var.deployment, 0, 16)}-bkh-${substr(sha256(var.deployment), 0, 8)}@${var.source_project_id}.iam.gserviceaccount.com"
  seconds       = var.window_days * 86400
  instance      = coalesce(var.instance, var.deployment)
  # The source's secrets, escrowed here (ADR 0375): what a deployment restored from these
  # copies needs to read what the restored database encrypted, signed and can sign in with.
  escrowed = toset([
    "secret-key", "encryption-keys", "bundle-signing-key", "database", "database-migrator",
    "run-secrets", "email", "backend-worker-token",
  ])
}

resource "google_project_service" "recovery" {
  for_each = toset([
    "artifactregistry.googleapis.com", "backupdr.googleapis.com", "cloudkms.googleapis.com",
    "cloudscheduler.googleapis.com", "run.googleapis.com", "secretmanager.googleapis.com",
    "storage.googleapis.com",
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
  for_each                   = toset(["files", "database", "vault", "escrow", "images"])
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

resource "google_backup_dr_backup_plan_association" "source" {
  count                      = var.association_enabled ? 1 : 0
  project                    = var.source_project_id
  location                   = var.region
  backup_plan_association_id = local.name
  resource_type              = "sqladmin.googleapis.com/Instance"
  resource                   = "projects/${var.source_project_id}/instances/${local.instance}"
  backup_plan                = google_backup_dr_backup_plan.database.id
  deletion_policy            = "PREVENT"
  # The vault's service account is a Cloud SQL operator in the source project, and the
  # administrators may attach there, by the source root's grants (source_configuration).
  depends_on = [google_kms_crypto_key_iam_member.vault_service_database]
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
    # What the source root grants in the source project: the vault's service account
    # operates Cloud SQL's backups, and the administrators attach the plan and start
    # backups (ADR 0375).
    vault_service_account = google_backup_dr_backup_vault.database.service_account
    administrators        = var.administrators
  }
}

output "escrow" {
  description = "Where the source's secrets are escrowed: the project and the prefix of each secret's name, for scripts/escrow-secrets.sh and, after losing the source, scripts/recover-secrets.sh --from."
  value = {
    project = var.project_id
    prefix  = "${local.name}-escrow"
  }
}

# --- The source's secrets, in escrow (ADR 0375) ------------------------------------------------

# A deployment restored from these copies reads what the restored database encrypted and
# signed, and signs in to it, with the source's keys: they're escrowed here, under a key of
# this project's. The source's administrators may add versions, and nothing more: they
# can't read, disable or destroy one, so losing their credentials loses nothing escrowed.
resource "google_project_service_identity" "secrets" {
  provider   = google-beta
  project    = var.project_id
  service    = "secretmanager.googleapis.com"
  depends_on = [google_project_service.recovery]
}

resource "google_kms_crypto_key_iam_member" "escrow" {
  crypto_key_id = google_kms_crypto_key.recovery["escrow"].id
  role          = "roles/cloudkms.cryptoKeyEncrypterDecrypter"
  member        = google_project_service_identity.secrets.member
}

resource "google_secret_manager_secret" "escrow" {
  for_each  = local.escrowed
  secret_id = "${local.name}-escrow-${each.key}"
  labels    = { iki-deployment = var.deployment, secret = each.key }
  replication {
    user_managed {
      replicas {
        location = var.region
        customer_managed_encryption {
          kms_key_name = google_kms_crypto_key.recovery["escrow"].id
        }
      }
    }
  }
  # A version destroyed by mistake can be restored for the whole recovery window.
  version_destroy_ttl = "${local.seconds}s"
  deletion_protection = var.deletion_protection
  depends_on          = [google_kms_crypto_key_iam_member.escrow]
}

resource "google_secret_manager_secret_iam_member" "escrow" {
  for_each = {
    for pair in setproduct(local.escrowed, var.escrow_writers) : "${pair[0]} ${pair[1]}" => {
      secret = pair[0], member = pair[1]
    }
  }
  secret_id = google_secret_manager_secret.escrow[each.value.secret].id
  role      = "roles/secretmanager.secretVersionAdder"
  member    = each.value.member
}

# --- Released images, kept for a restore (ADR 0375) --------------------------------------------

# The images a deployment restored from these copies runs: the released server and worker
# images, and plugins' environment images, pushed here by digest as they're released. Tags
# can't be moved, and the source's release automation may only add: so an image the source's
# records pin is here, unchanged, after the source is lost.
resource "google_project_service_identity" "registry" {
  provider   = google-beta
  project    = var.project_id
  service    = "artifactregistry.googleapis.com"
  depends_on = [google_project_service.recovery]
}

resource "google_kms_crypto_key_iam_member" "images" {
  crypto_key_id = google_kms_crypto_key.recovery["images"].id
  role          = "roles/cloudkms.cryptoKeyEncrypterDecrypter"
  member        = google_project_service_identity.registry.member
}

resource "google_artifact_registry_repository" "images" {
  location      = var.region
  repository_id = "${local.name}-images"
  description   = "${var.deployment}'s released images, for a restore"
  format        = "DOCKER"
  kms_key_name  = google_kms_crypto_key.recovery["images"].id
  labels        = { iki-deployment = var.deployment }
  docker_config {
    immutable_tags = true
  }
  # Nothing is cleaned up: a restored deployment's records pin these.
  depends_on = [google_kms_crypto_key_iam_member.images]
}

# Add-only: upload, tag once, read. No tags.update (moving a tag), no delete, no
# files/packages/attachments changes: roles/artifactregistry.writer has all of those.
resource "google_project_iam_custom_role" "push" {
  role_id     = "${replace(var.deployment, "-", "_")}_release_push"
  title       = "Push ${var.deployment}'s released images for recovery"
  description = "Adds images to ${var.deployment}'s recovery registry; can't move a tag, delete or change one."
  permissions = [
    "artifactregistry.dockerimages.get",
    "artifactregistry.dockerimages.list",
    "artifactregistry.repositories.downloadArtifacts",
    "artifactregistry.repositories.get",
    "artifactregistry.repositories.uploadArtifacts",
    "artifactregistry.tags.create",
    "artifactregistry.tags.get",
    "artifactregistry.tags.list",
    "artifactregistry.versions.get",
    "artifactregistry.versions.list",
  ]
}

resource "google_artifact_registry_repository_iam_member" "push" {
  for_each   = toset(var.image_pushers)
  location   = var.region
  repository = google_artifact_registry_repository.images.name
  role       = google_project_iam_custom_role.push.id
  member     = each.value
}

resource "google_artifact_registry_repository_iam_member" "read" {
  for_each   = toset(var.image_readers)
  location   = var.region
  repository = google_artifact_registry_repository.images.name
  role       = "roles/artifactregistry.reader"
  member     = each.value
}

output "images" {
  description = "The recovery registry: push released images here by digest (crane copy keeps it), and point a restored deployment's restored_images at it."
  value = {
    repository = google_artifact_registry_repository.images.id
    url        = "${var.region}-docker.pkg.dev/${var.project_id}/${google_artifact_registry_repository.images.repository_id}"
  }
}
