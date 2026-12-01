output "bucket" {
  description = "The files bucket's name: the chart's files.bucket."
  value       = google_storage_bucket.files.name
}

output "location" {
  description = "Where it is."
  value       = google_storage_bucket.files.location
}

output "kms_key" {
  description = "The key new files are encrypted with."
  value       = var.kms_key
}

output "soft_delete_days" {
  description = "The configured window to restore deleted objects and generations, in days."
  value       = one(google_storage_bucket.files.soft_delete_policy).retention_duration_seconds / 86400
}
