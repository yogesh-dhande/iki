variable "standby" {
  description = "The independent recovery project and authority journal, and this publisher's capacity plan."
  type = object({
    project_id   = string
    wal_keep_mib = number
    authority = optional(object({
      bucket     = string
      key        = string
      generation = string
    }))
  })
  default = null
}

output "standby_publisher" {
  value = {
    service_attachment = one(module.database[*].standby_service_attachment)
    authority_reader   = "serviceAccount:${module.access.backup_health_service_account}"
  }
}
