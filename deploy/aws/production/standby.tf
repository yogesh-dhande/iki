variable "standby" {
  description = "The recovery-owned peer and authority journal, and this publisher's capacity plan."
  type = object({
    wal_keep_mib       = number
    policy_reader_arns = optional(set(string), [])
    peer = optional(object({
      connection_id  = string
      database_cidrs = set(string)
    }))
    authority = optional(object({
      bucket     = string
      key        = string
      region     = string
      generation = string
    }))
  })
  default = null
}

data "aws_partition" "standby" {}

locals {
  standby_peer           = try(var.standby.peer, null)
  standby_policy_readers = try(var.standby.policy_reader_arns, toset([]))
}

data "aws_iam_policy_document" "standby_policy_reader_trust" {
  count = length(local.standby_policy_readers) == 0 ? 0 : 1

  statement {
    actions = ["sts:AssumeRole"]
    principals {
      type        = "AWS"
      identifiers = local.standby_policy_readers
    }
  }
}

resource "aws_iam_role" "standby_policy_reader" {
  count = length(local.standby_policy_readers) == 0 ? 0 : 1

  name               = "${var.name}-standby-policy-reader"
  assume_role_policy = one(data.aws_iam_policy_document.standby_policy_reader_trust[*].json)
  tags               = var.tags

  lifecycle {
    precondition {
      condition = alltrue([
        for reader in local.standby_policy_readers :
        can(regex("^arn:${data.aws_partition.standby.partition}:iam::[0-9]{12}:role/.+$", reader)) &&
        !startswith(reader, "arn:${data.aws_partition.standby.partition}:iam::${data.aws_caller_identity.here.account_id}:")
      ])
      error_message = "Specify only the recovery account's operator and observer roles."
    }
  }
}

data "aws_iam_policy_document" "standby_policy_reader" {
  statement {
    actions   = ["rds:DescribeDBInstances"]
    resources = [module.database.arn]
  }
  statement {
    actions   = ["rds:DescribeDBParameters"]
    resources = [module.database.parameter_group_arn]
  }
}

resource "aws_iam_role_policy" "standby_policy_reader" {
  count = length(local.standby_policy_readers) == 0 ? 0 : 1

  name   = "describe-publisher-policy"
  role   = one(aws_iam_role.standby_policy_reader[*].name)
  policy = data.aws_iam_policy_document.standby_policy_reader.json
}

resource "aws_vpc_peering_connection_accepter" "standby" {
  count                     = local.standby_peer == null ? 0 : 1
  vpc_peering_connection_id = local.standby_peer.connection_id
  auto_accept               = true
  tags                      = var.tags
}

resource "aws_route" "standby_database" {
  for_each                  = local.standby_peer == null ? toset([]) : local.standby_peer.database_cidrs
  route_table_id            = module.network.database_route_table_id
  destination_cidr_block    = each.value
  vpc_peering_connection_id = one(aws_vpc_peering_connection_accepter.standby[*].id)
}

resource "aws_vpc_security_group_ingress_rule" "standby" {
  for_each          = local.standby_peer == null ? toset([]) : local.standby_peer.database_cidrs
  security_group_id = module.database.security_group_id
  description       = "PostgreSQL replication from the recovery standby subnet"
  cidr_ipv4         = each.value
  ip_protocol       = "tcp"
  from_port         = 5432
  to_port           = 5432
  tags              = var.tags
}

output "standby_publisher" {
  value = {
    vpc_id                 = module.network.vpc_id
    database_cidrs         = module.network.database_subnet_cidrs
    authority_reader       = module.access.backup_health_role_arn
    database_arn           = module.database.arn
    policy_reader_role_arn = one(aws_iam_role.standby_policy_reader[*].arn)
  }
}
