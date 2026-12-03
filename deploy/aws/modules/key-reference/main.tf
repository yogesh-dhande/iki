# Read the keys in the Region of the resources that will use them.
terraform {
  required_version = ">= 1.11"

  required_providers {
    aws = {
      source  = "hashicorp/aws"
      version = ">= 6.73, < 7.0"
    }
  }
}

variable "keys" {
  description = "Purpose to existing key ARN. Null entries let the caller select its default."
  type        = map(string)
  default     = {}
  nullable    = false

  validation {
    condition = alltrue([
      for arn in values(var.keys) : arn == null || can(regex(
        "^arn:[^:]+:kms:[a-z0-9-]+:[0-9]{12}:key/([0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}|mrk-[0-9a-f]{32})$", arn
      ))
    ])
    error_message = "Supply full KMS key ARNs for external keys. Use the key ARN rather than the alias."
  }
}

locals {
  supplied = { for role, arn in var.keys : role => arn if arn != null }
}

data "aws_region" "here" {
  count = length(local.supplied) == 0 ? 0 : 1
}

data "aws_partition" "here" {
  count = length(local.supplied) == 0 ? 0 : 1
}

data "aws_kms_key" "external" {
  for_each = local.supplied
  key_id   = each.value

  lifecycle {
    precondition {
      condition = startswith(
        each.value,
        "arn:${data.aws_partition.here[0].partition}:kms:${data.aws_region.here[0].region}:"
      )
      error_message = "The ${each.key} key must be in the AWS partition and Region of its consuming resource (${data.aws_region.here[0].region})."
    }
    postcondition {
      condition = (
        self.arn == each.value &&
        self.enabled &&
        self.key_state == "Enabled" &&
        self.key_manager == "CUSTOMER" &&
        self.key_spec == "SYMMETRIC_DEFAULT" &&
        self.key_usage == "ENCRYPT_DECRYPT"
      )
      error_message = "The ${each.key} key must be an enabled customer-managed symmetric encryption key."
    }
  }
}

output "arns" {
  description = "The checked key ARN for each supplied purpose."
  value       = { for role, key in data.aws_kms_key.external : role => key.arn }
}
