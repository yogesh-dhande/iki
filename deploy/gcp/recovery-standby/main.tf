# Apply in the recovery project using its encrypted state and recovery administrators.
variable "deployment" { type = string }
variable "project_id" { type = string }
variable "region" { type = string }
variable "publisher" {
  type = object({
    project_id         = string
    region             = string
    service_attachment = string
    authority_reader   = string
    seed_instance      = string
    seed_backup        = number
  })
}
variable "network" {
  type = object({
    standby_cidr   = string
    publisher_cidr = string
  })
}
variable "database" {
  type = object({
    major            = string
    tier             = string
    disk_gib         = number
    disk_limit_gib   = number
    serving          = optional(bool, false)
    publisher_egress = optional(bool, false)
  })
  validation {
    condition     = contains(["17", "18"], var.database.major)
    error_message = "The standby supports PostgreSQL 17 and 18."
  }
}
variable "keys" {
  type = object({
    database = string
    vault    = string
  })
}
variable "vault_lock_time" { type = string }
variable "authority_bucket" { type = string }
variable "window_days" {
  type    = number
  default = 35
  validation {
    condition     = floor(var.window_days) == var.window_days && var.window_days >= 7 && var.window_days <= 35
    error_message = "The recovery window must be 7 through 35 days."
  }
}
variable "labels" {
  type    = map(string)
  default = {}
}

provider "google" {
  project = var.project_id
  region  = var.region
}

provider "google-beta" {
  project = var.project_id
  region  = var.region
}

locals {
  name          = "${var.deployment}-standby"
  authority_key = "deployments/${var.deployment}/authority.json"
}

resource "google_project_service" "recovery" {
  for_each           = toset(["backupdr.googleapis.com", "cloudkms.googleapis.com", "compute.googleapis.com", "sqladmin.googleapis.com", "storage.googleapis.com"])
  service            = each.key
  project            = var.project_id
  disable_on_destroy = false
}

resource "google_compute_network" "standby" {
  name                    = local.name
  auto_create_subnetworks = false
  routing_mode            = "GLOBAL"
  depends_on              = [google_project_service.recovery]

  lifecycle {
    precondition {
      condition     = var.publisher.project_id != var.project_id && var.publisher.region != var.region
      error_message = "Use a separate project and region for the recovery standby."
    }
  }
}

resource "google_compute_subnetwork" "standby" {
  name                     = local.name
  region                   = var.region
  network                  = google_compute_network.standby.id
  ip_cidr_range            = var.network.standby_cidr
  private_ip_google_access = true
  log_config {
    aggregation_interval = "INTERVAL_5_SEC"
    flow_sampling        = 0.5
    metadata             = "INCLUDE_ALL_METADATA"
  }
}

resource "google_compute_subnetwork" "publisher" {
  name                     = "${local.name}-publisher"
  region                   = var.publisher.region
  network                  = google_compute_network.standby.id
  ip_cidr_range            = var.network.publisher_cidr
  private_ip_google_access = true
  log_config {
    aggregation_interval = "INTERVAL_5_SEC"
    flow_sampling        = 0.5
    metadata             = "INCLUDE_ALL_METADATA"
  }
}


resource "google_compute_firewall" "recovery_clients" {
  name          = "${local.name}-postgres"
  network       = google_compute_network.standby.id
  source_ranges = [var.network.standby_cidr]
  direction     = "INGRESS"
  allow {
    protocol = "tcp"
    ports    = ["5432"]
  }
  log_config {
    metadata = "INCLUDE_ALL_METADATA"
  }
}

resource "google_compute_network_attachment" "standby" {
  name                  = local.name
  region                = var.region
  subnetworks           = [google_compute_subnetwork.standby.id]
  connection_preference = "ACCEPT_AUTOMATIC"
}

resource "google_compute_address" "publisher" {
  name         = "${local.name}-publisher"
  region       = var.publisher.region
  address_type = "INTERNAL"
  subnetwork   = google_compute_subnetwork.publisher.id
  labels       = var.labels
}

resource "google_compute_forwarding_rule" "publisher" {
  count                   = var.database.serving ? 0 : 1
  name                    = "${local.name}-publisher"
  region                  = var.publisher.region
  network                 = google_compute_network.standby.id
  subnetwork              = google_compute_subnetwork.publisher.id
  ip_address              = google_compute_address.publisher.id
  target                  = var.publisher.service_attachment
  allow_psc_global_access = true
  load_balancing_scheme   = ""
  labels                  = var.labels
}

resource "google_project_service_identity" "sql" {
  provider   = google-beta
  project    = var.project_id
  service    = "sqladmin.googleapis.com"
  depends_on = [google_project_service.recovery]
}

resource "google_project_service_identity" "backup" {
  provider   = google-beta
  project    = var.project_id
  service    = "backupdr.googleapis.com"
  depends_on = [google_project_service.recovery]
}

resource "google_kms_crypto_key_iam_member" "database" {
  crypto_key_id = var.keys.database
  role          = "roles/cloudkms.cryptoKeyEncrypterDecrypter"
  member        = google_project_service_identity.sql.member
}

resource "google_kms_crypto_key_iam_member" "backup" {
  for_each      = var.keys
  crypto_key_id = each.value
  role          = "roles/cloudkms.cryptoKeyEncrypterDecrypter"
  member        = google_project_service_identity.backup.member
}

data "google_sql_database_instances" "serving" {
  count   = var.database.serving ? 1 : 0
  project = var.project_id
  region  = var.region
}

resource "google_sql_database_instance" "standby" {
  #checkov:skip=CKV_GCP_6:ENCRYPTED_ONLY requires TLS for the database. The subscriber verifies the publisher hostname.
  #checkov:skip=CKV_GCP_14:The recovery-owned enhanced backup plan below manages PITR and locked retention.
  #checkov:skip=CKV_GCP_108:Log connection addresses without reverse DNS lookups on the apply path.
  #checkov:skip=CKV_GCP_109:log_min_error_statement is panic so failing statements, which hold record values, stay out of the server log (ADR 0395); every error is still logged by its message.
  project             = var.project_id
  name                = local.name
  region              = var.region
  database_version    = "POSTGRES_${var.database.major}"
  encryption_key_name = var.keys.database
  deletion_protection = true

  restore_backup_context {
    project       = var.publisher.project_id
    instance_id   = var.publisher.seed_instance
    backup_run_id = var.publisher.seed_backup
  }

  settings {
    edition                     = "ENTERPRISE_PLUS"
    tier                        = var.database.tier
    availability_type           = var.database.serving ? "REGIONAL" : "ZONAL"
    disk_type                   = "PD_SSD"
    disk_size                   = var.database.disk_gib
    disk_autoresize             = true
    disk_autoresize_limit       = var.database.disk_limit_gib
    deletion_protection_enabled = true
    user_labels                 = var.labels

    ip_configuration {
      ipv4_enabled                     = false
      ssl_mode                         = "ENCRYPTED_ONLY"
      server_ca_mode                   = "GOOGLE_MANAGED_CAS_CA"
      server_certificate_rotation_mode = "AUTOMATIC_ROTATION_DURING_MAINTENANCE"
      psc_config {
        psc_enabled               = true
        allowed_consumer_projects = [var.project_id]
        network_attachment_uri    = var.database.publisher_egress && !var.database.serving ? google_compute_network_attachment.standby.id : null
      }
    }
    database_flags {
      name  = "log_connections"
      value = "on"
    }
    database_flags {
      name  = "log_disconnections"
      value = "on"
    }
    database_flags {
      name  = "log_statement"
      value = "ddl"
    }
    database_flags {
      name  = "log_checkpoints"
      value = "on"
    }
    database_flags {
      name  = "log_lock_waits"
      value = "on"
    }
    # Record values stay out of the server log, as on the database it copies (ADR 0395).
    database_flags {
      name  = "log_error_verbosity"
      value = "terse"
    }
    database_flags {
      name  = "log_min_error_statement"
      value = "panic"
    }
    database_flags {
      name  = "log_min_duration_statement"
      value = "-1"
    }
    database_flags {
      name  = "log_parameter_max_length"
      value = "0"
    }
    database_flags {
      name  = "log_parameter_max_length_on_error"
      value = "0"
    }
    database_flags {
      name  = "cloudsql.enable_pgaudit"
      value = "on"
    }
    database_flags {
      name  = "cloudsql.pgaudit_mask_literals"
      value = "on"
    }
    database_flags {
      name  = "pgaudit.log"
      value = "ddl,role"
    }
    database_flags {
      name  = "pgaudit.log_parameter"
      value = "off"
    }
    database_flags {
      name  = "cloudsql.iam_authentication"
      value = "on"
    }
    database_flags {
      name  = "password_encryption"
      value = "scram-sha-256"
    }

    # As on the database it stands by for, once it serves (ADR 0395): normalized query
    # text only, and Iki binds every value, so none is kept.
    insights_config {
      query_insights_enabled  = true
      query_string_length     = 1024
      record_application_tags = true
      record_client_address   = true
    }
  }

  lifecycle {
    ignore_changes = [restore_backup_context, settings[0].disk_size]
    precondition {
      condition = alltrue([
        for instance in flatten(data.google_sql_database_instances.serving[*].instances) :
        try(length(instance.settings[0].ip_configuration[0].psc_config[0].network_attachment_uri), 0) == 0
        if instance.name == local.name
      ])
      error_message = "Run prepare-standby-serving.sh to remove the publisher PSC attachment before applying the serving configuration."
    }
    precondition {
      condition = alltrue([
        for role, key in var.keys : startswith(key, "projects/${var.project_id}/locations/${var.region}/")
      ])
      error_message = "Use database and vault keys owned by the recovery project in its region."
    }
  }

  depends_on = [google_kms_crypto_key_iam_member.database]
}

resource "google_compute_address" "standby" {
  name         = local.name
  region       = var.region
  address_type = "INTERNAL"
  subnetwork   = google_compute_subnetwork.standby.id
  labels       = var.labels
}

resource "google_compute_forwarding_rule" "standby" {
  name                  = local.name
  region                = var.region
  network               = google_compute_network.standby.id
  subnetwork            = google_compute_subnetwork.standby.id
  ip_address            = google_compute_address.standby.id
  target                = google_sql_database_instance.standby.psc_service_attachment_link
  load_balancing_scheme = ""
  labels                = var.labels
}

resource "google_backup_dr_backup_vault" "standby" {
  backup_vault_id                            = local.name
  location                                   = var.region
  backup_minimum_enforced_retention_duration = "${var.window_days * 86400}s"
  effective_time                             = var.vault_lock_time
  access_restriction                         = "WITHIN_PROJECT"
  encryption_config {
    kms_key_name = var.keys.vault
  }
  depends_on = [google_kms_crypto_key_iam_member.backup]
}

resource "google_kms_crypto_key_iam_member" "vault_service" {
  crypto_key_id = var.keys.database
  role          = "roles/cloudkms.cryptoKeyEncrypterDecrypter"
  member        = "serviceAccount:${google_backup_dr_backup_vault.standby.service_account}"
}

resource "google_backup_dr_backup_plan" "standby" {
  backup_plan_id     = local.name
  location           = var.region
  resource_type      = "sqladmin.googleapis.com/Instance"
  backup_vault       = google_backup_dr_backup_vault.standby.id
  log_retention_days = var.window_days
  backup_rules {
    rule_id               = "six-hourly"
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

resource "google_backup_dr_backup_plan_association" "standby" {
  project                    = var.project_id
  location                   = var.region
  backup_plan_association_id = local.name
  resource_type              = "sqladmin.googleapis.com/Instance"
  resource                   = "projects/${var.project_id}/instances/${google_sql_database_instance.standby.name}"
  backup_plan                = google_backup_dr_backup_plan.standby.id
  deletion_policy            = "PREVENT"
  depends_on                 = [google_kms_crypto_key_iam_member.vault_service]
}

resource "google_storage_bucket" "authority" {
  #checkov:skip=CKV_GCP_62:Data Access audit logs are managed in the recovery project's Cloud Audit Logs.
  name                        = var.authority_bucket
  location                    = var.region
  uniform_bucket_level_access = true
  public_access_prevention    = "enforced"
  force_destroy               = false
  labels                      = var.labels
  versioning {
    enabled = true
  }
  lifecycle_rule {
    action { type = "Delete" }
    condition {
      with_state                 = "ARCHIVED"
      days_since_noncurrent_time = var.window_days + 1
    }
  }
  depends_on = [google_project_service.recovery]
}

resource "google_storage_bucket_iam_member" "authority" {
  bucket = google_storage_bucket.authority.name
  role   = "roles/storage.objectViewer"
  member = var.publisher.authority_reader
  condition {
    title      = "ReadOnlyAuthorityRecord"
    expression = "resource.name == 'projects/_/buckets/${google_storage_bucket.authority.name}/objects/${local.authority_key}'"
  }
}

output "authority" {
  value = {
    bucket = google_storage_bucket.authority.name
    key    = local.authority_key
  }
}

output "standby" {
  value = {
    instance          = google_sql_database_instance.standby.name
    address           = google_compute_address.standby.address
    publisher_address = google_compute_address.publisher.address
    vault             = google_backup_dr_backup_vault.standby.id
  }
}

resource "google_project_service" "secret_manager" {
  project            = var.project_id
  service            = "secretmanager.googleapis.com"
  disable_on_destroy = false
}

resource "google_secret_manager_secret" "publisher" {
  project   = var.project_id
  secret_id = "${local.name}-publisher"
  labels    = var.labels

  replication {
    auto {}
  }

  depends_on = [google_project_service.secret_manager]
}

output "publisher_secret" {
  description = "Recovery-only Secret Manager resource for the publisher credential."
  value       = google_secret_manager_secret.publisher.id
}
