variable "name" {
  description = "Names everything this module makes, such as iki-production. Buckets add the account's ID, since their names are global."
  type        = string

  validation {
    condition     = can(regex("^[a-z][a-z0-9-]{1,30}[a-z0-9]$", var.name))
    error_message = "Use 3 to 32 lowercase letters, digits and hyphens, starting with a letter."
  }
}

variable "prefix" {
  description = "Where in the bucket Iki writes: the chart's files.prefix."
  type        = string
  default     = ""
}

variable "access_log_retention_days" {
  description = "How long S3's access logs of the files bucket are kept."
  type        = number
  default     = 365
}

variable "dr_storage_class" {
  description = "The storage class of the copies in the DR region, which are rarely read: STANDARD_IA is cheaper to keep and dearer to read."
  type        = string
  default     = "STANDARD_IA"

  validation {
    condition     = contains(["STANDARD", "STANDARD_IA", "INTELLIGENT_TIERING", "GLACIER_IR"], var.dr_storage_class)
    error_message = "Use STANDARD, STANDARD_IA, INTELLIGENT_TIERING or GLACIER_IR: the copies must be readable at once to recover."
  }
}

variable "replication_time_control" {
  description = "S3 Replication Time Control: AWS commits to replicating 99.99% of objects within 15 minutes, and reports on it, for a fee per GB. Without it, most objects replicate within seconds, with no commitment."
  type        = bool
  default     = false
}

variable "adopt" {
  description = "Recovering from a lost region (docs/disaster-recovery.md): the lost deployment's copy here, its bucket and its key's ARN or alias, taken on as this deployment's files bucket rather than a new one made. Every file and run artifact is already in it. Null: a new bucket."
  type = object({
    bucket  = string
    kms_key = string
  })
  default = null
}

variable "tags" {
  description = "Tags on everything this module makes."
  type        = map(string)
  default     = {}
}

variable "replication_metrics" {
  description = "Publish S3 replication metrics to CloudWatch, independently of the RTC SLA."
  type        = bool
  default     = false
}

variable "recovery_copy" {
  description = "The separately administered S3 bucket and its encryption key."
  type = object({
    bucket_arn = string
    key_arn    = string
    region     = string
  })
  default = null
}

variable "kms_key_arns" {
  description = "Existing keys for the files and replica buckets in their respective Regions."
  type = object({
    files   = optional(string)
    replica = optional(string)
  })
  default  = {}
  nullable = false

  validation {
    condition     = var.adopt == null || var.kms_key_arns.files == null || var.kms_key_arns.files == var.adopt.kms_key
    error_message = "An adopted bucket keeps its existing key. Use the same ARN in both files key references."
  }
}

variable "historical_file_key_arns" {
  description = "Other keys needed to decrypt earlier versions of this bucket's objects, in the bucket's Region."
  type        = set(string)
  default     = []
  nullable    = false
}
