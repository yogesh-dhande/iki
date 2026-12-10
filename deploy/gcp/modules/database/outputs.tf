output "address" {
  # With its final dot, as the certificate names it: libpq matches the host it's given
  # against the certificate's names exactly, and the name without the dot isn't one.
  description = "The database's host name, as its certificate names it (with its final dot), for sslmode=verify-full."
  value       = "${local.dns_name}."
}

output "private_ip" {
  description = "Its private address."
  value       = google_sql_database_instance.this.private_ip_address
}

output "port" {
  description = "Postgres's port."
  value       = 5432
}

output "instance" {
  description = "The instance's name, for gcloud sql."
  value       = google_sql_database_instance.this.name
}

output "connection_name" {
  description = "project:region:instance, for the Cloud SQL Auth Proxy."
  value       = google_sql_database_instance.this.connection_name
}

output "dr_instance" {
  description = "The replica in the DR region, to promote after losing this one; null without one."
  value       = one(google_sql_database_instance.dr[*].name)
}

output "adopted" {
  description = "The promoted replica this database is, recovering from a lost region; null for a database made new."
  value       = local.adopted ? local.instance : null
}

output "deletion_protection" {
  description = "Whether OpenTofu and Cloud SQL refuse to delete the database."
  value       = google_sql_database_instance.this.deletion_protection && one(google_sql_database_instance.this.settings).deletion_protection_enabled
}

output "recovery_days" {
  description = "The configured point-in-time recovery window, in days."
  value       = var.vaulted_backups ? var.backup_retention_days : one(one(google_sql_database_instance.this.settings).backup_configuration).transaction_log_retention_days
}

output "machine" {
  description = "The instance's edition and tier, for a restore that makes it outside OpenTofu."
  value       = { edition = var.edition, tier = var.tier }
}


output "standby_service_attachment" {
  description = "The publisher service attachment for the recovery project's PSC endpoint."
  value       = var.standby == null ? null : google_sql_database_instance.this.psc_service_attachment_link
}
