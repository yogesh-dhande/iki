variable "name" {
  description = "This deployment's name: it prefixes everything made, and tags its VM tier's machines."
  type        = string
  default     = "iki-production"
}

variable "region" {
  description = "Where Iki runs, such as eu-west-1."
  type        = string
}

variable "dr_region" {
  description = "Where the recovery standby, file copies and secret copies are placed, to recover from losing region."
  type        = string

  validation {
    condition     = var.dr_region != var.region
    error_message = "The DR region must differ from the region Iki runs in."
  }
}

variable "zones" {
  description = "Zones in region to spread over, by name (eu-west-1a, ...): three for production."
  type        = list(string)
}

variable "vpc_cidr" {
  description = "The VPC's range. Pick one your other networks don't use, if they'll ever be peered."
  type        = string
  default     = "10.40.0.0/16"
}

variable "single_nat_gateway" {
  description = "One NAT gateway for every zone, rather than one in each: cheaper, but losing its zone cuts the others off from the internet. For staging and tests, not production."
  type        = bool
  default     = false
}

variable "kubernetes_version" {
  description = "The EKS version, such as \"1.37\": one in standard support."
  type        = string
}

variable "admin_principal_arns" {
  description = "IAM roles that administer the cluster: your platform team's, and your CI's if it deploys."
  type        = list(string)
}

variable "public_access_cidrs" {
  description = "Networks that may reach the Kubernetes API from outside the VPC, such as your office's. Empty: from inside the VPC only."
  type        = list(string)
  default     = []
}

variable "node_pools" {
  description = "The cluster module's node pools, if not its defaults (system, runs, gpu)."
  type        = any
  default     = null
}

variable "database" {
  description = "The database version and capacity. Omit fields to use the module defaults (PostgreSQL 18, db.r7g.large, 100 GiB growing to 1000, 35 days of backups)."
  type = object({
    engine_version            = optional(string)
    instance_class            = optional(string)
    allocated_storage_gib     = optional(number)
    max_allocated_storage_gib = optional(number)
    backup_retention_days     = optional(number)
  })
  default  = {}
  nullable = false
}

variable "deletion_protection" {
  description = "Refuse to delete the database and the load balancer. Turn it off only to tear the deployment down: deploy/aws/scripts/teardown.sh does, with -var deletion_protection=false."
  type        = bool
  default     = true
}

variable "secrets_recovery_window_days" {
  description = "How long a deleted secret can still be restored: 7 to 30 days."
  type        = number
  default     = 30
}

variable "state_kms_key_arn" {
  description = "The key the state is encrypted with: the bootstrap's state_kms_key_arn output."
  type        = string
}

variable "files_prefix" {
  description = "Where in the files bucket Iki writes: the chart's files.prefix. Empty: anywhere."
  type        = string
  default     = ""
}

variable "register_locations" {
  description = "Buckets (and prefixes) where files may be registered in place, and the teams and projects each serves, by their slugs (ADR 0401). Iki reads them (the access module's register_locations), and helm_values carries them as the chart's files.registerLocations."
  type = list(object({
    bucket_arn  = string
    prefix      = optional(string, "")
    kms_key_arn = optional(string)
    teams       = optional(list(string), [])
    projects    = optional(list(string), [])
  }))
  default = []
  validation {
    condition     = alltrue([for l in var.register_locations : length(l.teams) + length(l.projects) > 0])
    error_message = "Each register location serves the teams or projects it names: name at least one."
  }
}

variable "optional_secrets" {
  description = "Secrets for features you turn on: email, backend-worker-token."
  type        = set(string)
  default     = []
}

variable "vm_tier" {
  description = "Turn on the VM tier (ADR 0074): the ECR repositories its machines pull from (Iki's worker and your plugins' images), and other networks they reach on 443."
  type = object({
    ecr_repository_arns = optional(list(string), [])
    extra_https_cidrs   = optional(list(string), [])
  })
  default = null
}

variable "fsx" {
  description = "Add FSx for Lustre for shared reference data (ADR 0077): its size, and a bucket to link read-only at /reference."
  type = object({
    storage_capacity_gib = optional(number, 2400)
    throughput_per_tib   = optional(number, 250)
    reference_bucket = optional(object({
      arn    = string
      prefix = optional(string, "")
    }))
    root_squash_except_nids = optional(list(string), [])
  })
  default = null
}

variable "recovery" {
  description = "The recovery-owned serving database and the lost deployment's files. Keep it set while serving from those resources."
  type = object({
    name = string
    database = object({
      identifier          = string
      arn                 = string
      address             = string
      security_group_id   = string
      master_user_arn     = string
      parameter_group_arn = string
      cidrs               = set(string)
    })
    source_files_bucket      = string
    files_bucket             = string
    files_key_arn            = string
    historical_file_key_arns = optional(set(string), [])
  })
  default = null

  validation {
    condition     = var.recovery == null || try(var.recovery.name != var.name, false)
    error_message = "Recover under a new name, such as iki-production-r1: bucket and role names are global, and the lost deployment's still exist."
  }
  validation {
    condition = var.recovery == null || try(
      startswith(var.recovery.database.arn, "arn:") &&
      split(":", var.recovery.database.arn)[2] == "rds" &&
      split(":", var.recovery.database.arn)[3] == var.region &&
      split(":", var.recovery.database.arn)[4] == data.aws_caller_identity.here.account_id &&
      split(":", var.recovery.database.arn)[6] == var.recovery.database.identifier &&
      length(var.recovery.database.cidrs) > 0 &&
      alltrue([for cidr in var.recovery.database.cidrs : can(cidrnetmask(cidr))]),
      false
    )
    error_message = "Attach a recovery-owned RDS database in this account and Region with private IPv4 subnet CIDRs."
  }
}

variable "deployment_key_arns" {
  description = "Externally administered KMS keys by purpose. files_replica is in dr_region; the other roles are in region."
  type = object({
    database                      = optional(string)
    database_performance_insights = optional(string)
    database_logs                 = optional(string)
    files                         = optional(string)
    files_replica                 = optional(string)
    flow_logs                     = optional(string)
    eks_secrets                   = optional(string)
    eks_nodes                     = optional(string)
    eks_logs                      = optional(string)
  })
  default  = {}
  nullable = false

  validation {
    condition = var.recovery == null || (
      (var.deployment_key_arns.files == null || var.deployment_key_arns.files == var.recovery.files_key_arn)
    )
    error_message = "Use the adopted bucket's existing key. Set its ARN in recovery rather than replacing it."
  }
}

variable "tags" {
  description = "Tags on everything made, such as your cost centre's."
  type        = map(string)
  default     = {}
}

variable "public_host" {
  description = "Iki's host name, such as iki.example.com: the chart's publicUrl and allowedHosts, and the ALB's certificate's."
  type        = string
}

variable "certificate_arn" {
  description = "The ACM certificate the ALB serves for public_host."
  type        = string
}

variable "internal" {
  description = "Put the ALB in the private subnets, reachable only from your network (through a VPN, Direct Connect or peering), rather than the internet. Backend workers and container-tier runs then reach it in the private subnets. An internet-facing ALB's addresses change, so with one, they need networkPolicy.egress.server.to set in deploy/helm/values-production.yaml: addresses that reach the server, such as an ingress controller's in the cluster (ADR 0155)."
  type        = bool
  default     = false
}

variable "internal_dns" {
  description = "With internal, name public_host inside the VPC: a private Route 53 zone for that name alone, which ExternalDNS points at the internal ALB (the runbook installs it). Backend workers, run pods and the VM tier's machines reach Iki at publicUrl through it. Turn it off where your own DNS already names it in the VPC."
  type        = bool
  default     = true
}

variable "ingress_cidrs" {
  description = "Networks that may reach the ALB, such as your company's egress ranges. Everyone, by default: Iki signs people in itself."
  type        = list(string)
  default     = ["0.0.0.0/0"]

  validation {
    condition     = length(var.ingress_cidrs) > 0 && alltrue([for c in var.ingress_cidrs : can(cidrhost(c, 0))])
    error_message = "Give at least one network, in CIDR notation."
  }
}

variable "waf_acl_arn" {
  description = "A WAFv2 web ACL to put in front of the ALB, if you have one."
  type        = string
  default     = null
}
