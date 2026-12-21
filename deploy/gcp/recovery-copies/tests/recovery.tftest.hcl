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
  project_id        = "iki-recovery-test"
  source_project_id = "iki-workload-test"
  deployment        = "iki-test"
  region            = "europe-west1"
  window_days       = 35
  replicator_image  = "europe-west1-docker.pkg.dev/iki-recovery-test/recovery/iki@sha256:1111111111111111111111111111111111111111111111111111111111111111"
  escrow_writers    = ["group:platform@example.com"]
  image_pushers     = ["serviceAccount:release@iki-workload-test.iam.gserviceaccount.com"]
}

run "shared_retention_and_limited_identities" {
  command = plan
  variables {
    replication_enabled = true
  }
  assert {
    condition     = one(google_storage_bucket.files.retention_policy).is_locked && one(google_storage_bucket.files.versioning).enabled
    error_message = "The recovery bucket must be locked and preserve versions."
  }
  assert {
    condition     = google_storage_bucket_iam_member.write.role == "roles/storage.objectCreator" && google_storage_bucket_iam_member.read.role == "roles/storage.objectViewer"
    error_message = "The replication identity must never administer or delete recovery versions."
  }
  assert {
    condition     = jsonencode(one(one(one(google_cloud_run_v2_job.replicate[0].template).template).containers).args) == jsonencode(["gcs-replicate", "iki-test-files-iki-workload-test", google_storage_bucket.files.name])
    error_message = "With no files prefix, the copy job passes none: Cloud Run drops an empty argument, leaving --prefix without its value."
  }
}

run "the_copy_job_passes_a_files_prefix" {
  command = plan
  variables {
    replication_enabled = true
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

run "refuses_to_enable_replication_without_the_copy_job" {
  command = plan
  variables {
    replicator_image    = null
    replication_enabled = true
  }
  expect_failures = [var.replication_enabled]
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
