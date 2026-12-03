mock_provider "google" {
  mock_data "google_project" {
    defaults = { number = "222222222222" }
  }
  mock_data "google_storage_project_service_account" {
    defaults = { email_address = "service-222222222222@gs-project-accounts.iam.gserviceaccount.com" }
  }
  mock_resource "google_backup_dr_backup_vault" {
    defaults = { service_account = "recovery-agent@vault-project.iam.gserviceaccount.com" }
  }
  mock_resource "google_service_account" {
    defaults = {
      email  = "replicator@iki-recovery-test.iam.gserviceaccount.com"
      member = "serviceAccount:replicator@iki-recovery-test.iam.gserviceaccount.com"
    }
  }
}

mock_provider "google-beta" {
  mock_resource "google_project_service_identity" {
    defaults = {
      member = "serviceAccount:service-222222222222@gcp-sa-backupdr.iam.gserviceaccount.com"
    }
  }
}

variables {
  project_id            = "iki-recovery-test"
  source_project_id     = "iki-workload-test"
  source_project_number = "111111111111"
  deployment            = "iki-test"
  region                = "europe-west1"
  window_days           = 35
  vault_lock_time       = "2030-01-01T00:00:00Z"
  replicator_image      = "europe-west1-docker.pkg.dev/iki-recovery-test/recovery/iki@sha256:1111111111111111111111111111111111111111111111111111111111111111"
}

run "shared_retention_and_limited_identities" {
  command = plan
  variables {
    association_enabled = true
  }
  assert {
    condition     = one(google_storage_bucket.files.retention_policy).is_locked && one(google_storage_bucket.files.versioning).enabled
    error_message = "The recovery bucket must be locked and preserve versions."
  }
  assert {
    condition = (
      tonumber(one(google_storage_bucket.files.retention_policy).retention_period) == var.window_days * 86400 &&
      google_backup_dr_backup_vault.database.backup_minimum_enforced_retention_duration == "${var.window_days * 86400}s" &&
      google_backup_dr_backup_plan.database.log_retention_days == var.window_days &&
      one(google_backup_dr_backup_plan.database.backup_rules).backup_retention_days > var.window_days &&
      alltrue([for k in google_kms_crypto_key.recovery : k.destroy_scheduled_duration == "${var.window_days * 86400}s"])
    )
    error_message = "File and key version retention must cover the vaulted PITR window."
  }
  assert {
    condition     = google_storage_bucket_iam_member.write.role == "roles/storage.objectCreator" && google_storage_bucket_iam_member.read.role == "roles/storage.objectViewer"
    error_message = "The replication identity must never administer or delete recovery versions."
  }
  assert {
    condition     = google_kms_crypto_key_iam_member.source_database.role == "roles/cloudkms.cryptoKeyEncrypterDecrypter"
    error_message = "The source SQL agent can use its key without administering versions or policy."
  }
  assert {
    condition     = alltrue([for permission in google_project_iam_custom_role.observe.permissions : endswith(permission, ".get") || endswith(permission, ".list")])
    error_message = "The source health role must not be able to change the backup plan, vault or any recovery point."
  }
}

run "reject_same_project" {
  command = plan
  variables {
    source_project_id = "iki-recovery-test"
  }
  expect_failures = [var.project_id]
}
run "reject_short_window" {
  command = plan
  variables {
    window_days = 5
  }
  expect_failures = [var.window_days]
}
