variable "name" {
  description = "The deployment's name, such as iki-production: the replica is <name>-dr, as on Google Cloud."
  type        = string

  validation {
    condition     = can(regex("^[a-z][a-z0-9-]{1,30}[a-z0-9]$", var.name))
    error_message = "Use 3 to 32 lowercase letters, digits and hyphens, starting with a letter."
  }
}

variable "source_arn" {
  description = "The database it replicates, from the database module: an ARN, since it's in another Region."
  type        = string

  validation {
    condition     = can(regex("^arn:[^:]+:rds:[^:]+:[0-9]{12}:db:", var.source_arn))
    error_message = "Give the source database's ARN, arn:aws:rds:<region>:<account>:db:<name>."
  }
}

variable "parameters" {
  description = "The database's parameters, from the database module, so the replica's are the same."
  type = list(object({
    name         = string
    value        = string
    apply_method = string
  }))
}

variable "parameter_family" {
  description = "The parameter group family, from the database module, such as postgres18: the replica runs the same major version as its source."
  type        = string
}

variable "kms_key_arn" {
  description = "The key its storage and Performance Insights are encrypted with: one in this Region, from the database module (the key its replicated backups use)."
  type        = string
}

variable "instance_class" {
  description = "The replica's instance class: the database's, so a promoted replica takes the same load."
  type        = string
}

variable "max_allocated_storage_gib" {
  description = "How far RDS may grow its storage: the database's, so it never fills before its source does."
  type        = number
}

variable "multi_az" {
  description = "Keep the replica in two zones of its Region. Off: a zone lost there only delays recovery, by restoring from the replicated backups instead, and it doubles the replica's cost."
  type        = bool
  default     = false
  nullable    = false
}

variable "zones" {
  description = "Availability zones in this Region for the replica's subnets, by name: two or more, as RDS needs."
  type        = list(string)

  validation {
    condition     = length(var.zones) >= 2 && length(var.zones) <= 4 && length(distinct(var.zones)) == length(var.zones)
    error_message = "Name 2 to 4 different zones in the replica's Region: an RDS subnet group needs at least two."
  }
}

variable "cidr" {
  description = "The replica's network's range. Nothing is routed to or from it; pick one your other networks don't use, all the same."
  type        = string
  default     = "10.41.0.0/16"
  nullable    = false

  validation {
    condition     = can(cidrhost(var.cidr, 0)) && tonumber(split("/", var.cidr)[1]) >= 16 && tonumber(split("/", var.cidr)[1]) <= 24
    error_message = "Give a CIDR block from /16 to /24, such as 10.41.0.0/16."
  }
}

variable "monitoring_role_arn" {
  description = "Enhanced Monitoring's role, from the database module. IAM is global, so the database's serves both."
  type        = string
}

variable "backup_retention_days" {
  description = "How long the replica keeps backups of its own. Promoting it then takes an incremental backup rather than a whole one, so recovery restores from it sooner."
  type        = number
  default     = 7
  nullable    = false

  validation {
    condition     = var.backup_retention_days >= 1 && var.backup_retention_days <= 35
    error_message = "Keep 1 to 35 days of the replica's backups."
  }
}

variable "backup_window" {
  description = "When its daily snapshot is taken, in UTC."
  type        = string
  default     = "03:00-04:00"
}

variable "maintenance_window" {
  description = "When RDS may patch it, in UTC: the database's, so source and replica are upgraded together."
  type        = string
  default     = "sun:04:30-sun:05:30"
}

variable "log_retention_days" {
  description = "How long its Postgres logs and its network's flow logs are kept."
  type        = number
  default     = 365
}

variable "deletion_protection" {
  description = "Refuse to delete the replica. Turn it off only to tear the deployment down or to turn the replica off."
  type        = bool
  default     = true
  nullable    = false
}

variable "kms_key_arns" {
  description = "Existing KMS key ARNs in this Region by purpose: the replica's Postgres logs, and its network's flow logs. Null: a key of the module's own for each."
  type = object({
    logs      = optional(string)
    flow_logs = optional(string)
  })
  default  = {}
  nullable = false
}

variable "tags" {
  description = "Tags on everything this module makes."
  type        = map(string)
  default     = {}
}
