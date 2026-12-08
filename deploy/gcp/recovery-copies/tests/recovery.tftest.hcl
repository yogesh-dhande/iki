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
  administrators        = ["group:recovery-admins@example.com"]
  escrow_writers        = ["group:platform@example.com"]
  image_pushers         = ["serviceAccount:release@iki-workload-test.iam.gserviceaccount.com"]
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
  assert {
    condition     = jsonencode(one(one(one(google_cloud_run_v2_job.replicate[0].template).template).containers).args) == jsonencode(["gcs-replicate", "iki-test-files-iki-workload-test", google_storage_bucket.files.name])
    error_message = "With no files prefix, the copy job passes none: Cloud Run drops an empty argument, leaving --prefix without its value."
  }
}

run "the_copy_job_passes_a_files_prefix" {
  command = plan
  variables {
    association_enabled = true
    files_prefix        = "lab-a/"
  }
  assert {
    condition     = jsonencode(one(one(one(google_cloud_run_v2_job.replicate[0].template).template).containers).args) == jsonencode(["gcs-replicate", "iki-test-files-iki-workload-test", google_storage_bucket.files.name, "--prefix", "lab-a/"])
    error_message = "The copy job copies only the deployment's files prefix."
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

run "the_source_grants_what_attaching_needs" {
  command = plan
  assert {
    condition     = output.source_configuration.vault_service_account == "recovery-agent@vault-project.iam.gserviceaccount.com" && one(output.source_configuration.administrators) == "group:recovery-admins@example.com"
    error_message = "The source root is given the vault's service account and the administrators to grant in the source project."
  }
}

run "the_plan_follows_the_instance_the_source_serves_from" {
  command = plan
  variables {
    association_enabled = true
    instance            = "iki-test-r1"
  }
  assert {
    condition     = google_backup_dr_backup_plan_association.source[0].resource == "projects/iki-workload-test/instances/iki-test-r1"
    error_message = "After a rollback the plan protects the clone the deployment serves from."
  }
}

run "the_copy_job_waits_for_its_image" {
  command = plan
  variables {
    replicator_image = null
  }
  assert {
    condition     = length(google_cloud_run_v2_job.replicate) == 0 && length(google_cloud_scheduler_job.replicate) == 0
    error_message = "Without an image there's no copy job yet."
  }
}

run "refuses_to_attach_without_the_copy_job" {
  command = plan
  variables {
    replicator_image    = null
    association_enabled = true
  }
  expect_failures = [var.association_enabled]
}

run "escrow_writers_add_versions_and_nothing_more" {
  command = plan
  assert {
    condition     = alltrue([for m in google_secret_manager_secret_iam_member.escrow : m.role == "roles/secretmanager.secretVersionAdder"]) && length(google_secret_manager_secret_iam_member.escrow) == 8
    error_message = "The source's administrators may add each secret's versions, never read, disable or destroy one."
  }
  assert {
    condition = alltrue([
      for s in google_secret_manager_secret.escrow :
      s.deletion_protection && s.version_destroy_ttl == "${var.window_days * 86400}s"
    ])
    error_message = "Escrowed secrets survive a mistaken deletion for the recovery window."
  }
  assert {
    condition     = contains(keys(google_kms_crypto_key.recovery), "escrow") && google_kms_crypto_key_iam_member.escrow.role == "roles/cloudkms.cryptoKeyEncrypterDecrypter"
    error_message = "Escrowed secrets are under a key of the recovery project's own."
  }
  assert {
    condition     = output.escrow.prefix == "iki-test-recovery-escrow"
    error_message = "escrow-secrets.sh and recover-secrets.sh --from use the escrow's prefix."
  }
}

run "reject_no_administrators" {
  command = plan
  variables {
    administrators = []
  }
  expect_failures = [var.administrators]
}

run "release_automation_only_adds_images" {
  command = plan
  assert {
    condition     = one(google_artifact_registry_repository.images.docker_config).immutable_tags
    error_message = "A tag in the recovery registry names its image for good."
  }
  assert {
    condition = alltrue([
      for p in google_project_iam_custom_role.push.permissions :
      !can(regex("[.](delete|update|setIamPolicy)$|^artifactregistry[.](files|packages|attachments)[.]", p))
    ]) && contains(google_project_iam_custom_role.push.permissions, "artifactregistry.repositories.uploadArtifacts")
    error_message = "The source's release automation can push, and can't move a tag, delete or change an image."
  }
  assert {
    condition     = alltrue([for m in google_artifact_registry_repository_iam_member.push : m.role == google_project_iam_custom_role.push.id])
    error_message = "Pushers get only the add-only role."
  }
}
