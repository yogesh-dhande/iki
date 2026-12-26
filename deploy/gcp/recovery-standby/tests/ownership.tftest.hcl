mock_provider "google" {
  mock_data "google_sql_database_instances" {
    defaults = { instances = [] }
  }
  mock_resource "google_backup_dr_backup_vault" {
    defaults = { service_account = "vault@example-recovery.iam.gserviceaccount.com" }
  }
}
mock_provider "google-beta" {
  mock_resource "google_project_service_identity" {
    defaults = { member = "serviceAccount:service-222222222222@example-recovery.iam.gserviceaccount.com" }
  }
}
variables {
  deployment       = "example"
  project_id       = "example-recovery"
  region           = "us-east1"
  authority_bucket = "example-recovery-authority"
  vault_lock_time  = "2030-01-01T00:00:00Z"
  publisher = {
    project_id         = "example-publisher"
    region             = "us-central1"
    service_attachment = "projects/example-publisher/regions/us-central1/serviceAttachments/example"
    authority_reader   = "serviceAccount:observer@example-publisher.iam.gserviceaccount.com"
    seed_instance      = "example-seed"
    seed_backup        = 12345
  }
  network = {
    standby_cidr   = "10.20.1.0/24"
    publisher_cidr = "10.20.2.0/24"
  }
  database = {
    major          = "18"
    tier           = "db-perf-optimized-N-2"
    disk_gib       = 100
    disk_limit_gib = 1024
  }
  keys = {
    database = "projects/example-recovery/locations/us-east1/keyRings/example/cryptoKeys/database"
    vault    = "projects/example-recovery/locations/us-east1/keyRings/example/cryptoKeys/vault"
  }
}
run "private_recovery_owned_copy" {
  command = plan
  assert {
    condition     = !one(one(google_sql_database_instance.standby.settings).ip_configuration).ipv4_enabled && google_sql_database_instance.standby.encryption_key_name == var.keys.database
    error_message = "The standby must be private and use the recovery project's database key."
  }
  assert {
    condition = alltrue([
      for name, value in {
        log_parameter_max_length          = "0"
        log_parameter_max_length_on_error = "0"
        "pgaudit.log_parameter"           = "off"
        "cloudsql.pgaudit_mask_literals"  = "on"
        } : one([
          for flag in one(google_sql_database_instance.standby.settings).database_flags :
          flag.value if flag.name == name
      ]) == value
    ])
    error_message = "Cloud SQL must protect subscription credentials in parameter and audit logs."
  }
  assert {
    condition = alltrue([
      for name, value in {
        log_error_verbosity               = "terse"
        log_min_error_statement           = "panic"
        log_min_duration_statement        = "-1"
        log_parameter_max_length          = "0"
        log_parameter_max_length_on_error = "0"
        } : one([
          for flag in one(google_sql_database_instance.standby.settings).database_flags :
          flag.value if flag.name == name
      ]) == value
    ])
    error_message = "The standby's server log must keep record values out, as its publisher's does (ADR 0395)."
  }
  assert {
    condition = (
      one(one(google_sql_database_instance.standby.settings).insights_config).query_insights_enabled &&
      one(one(google_sql_database_instance.standby.settings).insights_config).query_string_length == 1024 &&
      one(one(google_sql_database_instance.standby.settings).insights_config).record_application_tags &&
      one(one(google_sql_database_instance.standby.settings).insights_config).record_client_address
    )
    error_message = "The standby's Query Insights should time queries by normalized text as its publisher's does (ADR 0395)."
  }
  assert {
    condition     = google_backup_dr_backup_vault.standby.access_restriction == "WITHIN_PROJECT" && google_backup_dr_backup_vault.standby.backup_minimum_enforced_retention_duration == "${var.window_days * 86400}s"
    error_message = "The vault must enforce retention within the recovery project."
  }
  assert {
    condition     = google_storage_bucket_iam_member.authority.role == "roles/storage.objectViewer" && strcontains(one(google_storage_bucket_iam_member.authority.condition).expression, "/objects/deployments/example/authority.json")
    error_message = "The publisher can read only its recovery authority object."
  }
}
run "publisher_secret_is_recovery_owned" {
  command = plan
  variables {
    database = {
      major            = "18"
      tier             = "db-perf-optimized-N-2"
      disk_gib         = 100
      disk_limit_gib   = 1024
      publisher_egress = true
    }
  }
  assert {
    condition = (
      google_secret_manager_secret.publisher.project == var.project_id &&
      var.project_id != var.publisher.project_id &&
      one(google_compute_forwarding_rule.publisher).target == var.publisher.service_attachment
    )
    error_message = "The publisher secret must be in the recovery project and the recovery PSC endpoint must target only the publisher."
  }
}

run "reject_publishers_encryption_key" {
  command = plan
  variables {
    keys = {
      database = "projects/example-publisher/locations/us-east1/keyRings/example/cryptoKeys/database"
      vault    = "projects/example-recovery/locations/us-east1/keyRings/example/cryptoKeys/vault"
    }
  }
  expect_failures = [google_sql_database_instance.standby]
}
run "promoted_database_drops_publisher_egress" {
  command = plan
  variables {
    database = {
      major          = "18"
      tier           = "db-perf-optimized-N-2"
      disk_gib       = 100
      disk_limit_gib = 1024
      serving        = true
    }
  }
  assert {
    condition = (
      one(one(one(google_sql_database_instance.standby.settings).ip_configuration).psc_config).network_attachment_uri == null &&
      one(google_sql_database_instance.standby.settings).availability_type == "REGIONAL"
    )
    error_message = "A promoted database must be regional and lose subscriber egress."
  }
}
