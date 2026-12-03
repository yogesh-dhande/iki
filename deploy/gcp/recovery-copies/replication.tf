resource "google_service_account" "replicator" {
  account_id   = "${substr(var.deployment, 0, 15)}-copy-${substr(sha256(var.deployment), 0, 8)}"
  display_name = "Copy Iki generations into the locked recovery bucket"
}

resource "google_storage_bucket_iam_member" "write" {
  bucket = google_storage_bucket.files.name
  role   = "roles/storage.objectCreator"
  member = google_service_account.replicator.member
}

resource "google_storage_bucket_iam_member" "read" {
  bucket = google_storage_bucket.files.name
  role   = "roles/storage.objectViewer"
  member = google_service_account.replicator.member
}

resource "google_cloud_run_v2_job" "replicate" {
  name                = local.name
  location            = var.region
  deletion_protection = true
  template {
    template {
      service_account = google_service_account.replicator.email
      max_retries     = 1
      timeout         = "3600s"
      containers {
        image   = var.replicator_image
        command = ["python", "-m", "iki_server.core.recovery_files"]
        args    = ["gcs-replicate", local.source_bucket, google_storage_bucket.files.name, "--prefix", var.files_prefix]
        resources {
          limits = { cpu = "1", memory = "512Mi" }
        }
      }
    }
  }
  depends_on = [google_project_service.recovery, google_storage_bucket_iam_member.write, google_storage_bucket_iam_member.read]
}

resource "google_service_account" "scheduler" {
  account_id   = "${substr(var.deployment, 0, 14)}-sched-${substr(sha256(var.deployment), 0, 8)}"
  display_name = "Start Iki's recovery copy job"
}

resource "google_cloud_run_v2_job_iam_member" "scheduler" {
  location = var.region
  name     = google_cloud_run_v2_job.replicate.name
  role     = "roles/run.invoker"
  member   = google_service_account.scheduler.member
}

resource "google_cloud_scheduler_job" "replicate" {
  name      = local.name
  region    = var.region
  schedule  = "*/5 * * * *"
  time_zone = "Etc/UTC"
  paused    = !var.association_enabled
  http_target {
    http_method = "POST"
    uri         = "https://run.googleapis.com/v2/${google_cloud_run_v2_job.replicate.id}:run"
    oauth_token {
      service_account_email = google_service_account.scheduler.email
      scope                 = "https://www.googleapis.com/auth/cloud-platform"
    }
  }
  depends_on = [google_cloud_run_v2_job_iam_member.scheduler]
}
