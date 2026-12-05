# A cross-Region read replica of the database (ADR 0368): seconds behind it, so losing the
# database's Region loses about 5 minutes of data rather than the 30 its replicated
# automated backups can be behind (ADR 0097). Made in the DR Region, the provider's, with
# the database's parameters, encrypted with the DR Region's key, on a network of its own
# that nothing is routed to or from: RDS replicates over its own network, not the VPC's,
# so the replica needs no route and its security group admits no one. Recovering from a
# lost Region promotes it and restores the recovered deployment's database from it
# (docs/disaster-recovery.md).

data "aws_region" "here" {}

data "aws_caller_identity" "here" {}

data "aws_partition" "here" {}

locals {
  identifier = "${var.name}-dr"
  account    = data.aws_caller_identity.here.account_id
  partition  = data.aws_partition.here.partition
  region     = data.aws_region.here.region
  tags       = merge(var.tags, { "iki.ikisci.org/deployment" = var.name })
  log_types  = ["postgresql", "upgrade"]
  # A quarter of the range per zone: subnets only the replica's addresses use.
  subnet_cidrs = [for i in range(length(var.zones)) : cidrsubnet(var.cidr, 2, i)]
}

module "external_keys" {
  source = "../key-reference"
  keys   = { logs = var.kms_key_arns.logs, flow_logs = var.kms_key_arns.flow_logs }
}

locals {
  logs_key_arn      = var.kms_key_arns.logs == null ? aws_kms_key.logs["logs"].arn : module.external_keys.arns["logs"]
  flow_logs_key_arn = var.kms_key_arns.flow_logs == null ? aws_kms_key.logs["flow_logs"].arn : module.external_keys.arns["flow_logs"]
  # The groups each key encrypts, which CloudWatch Logs may use it for and no others.
  log_groups = {
    logs      = "log-group:/aws/rds/instance/${local.identifier}/*"
    flow_logs = "log-group:/aws/vpc/${local.identifier}/flow-logs"
  }
  made_keys = { for purpose, arn in var.kms_key_arns : purpose => purpose if arn == null }
}

# --- The network -------------------------------------------------------------------------

resource "aws_vpc" "this" {
  cidr_block           = var.cidr
  enable_dns_support   = true
  enable_dns_hostnames = true
  tags                 = merge(local.tags, { Name = local.identifier })
}

# The default security group allows nothing, so nothing lands in it by accident (CIS
# AWS 5.4).
resource "aws_default_security_group" "this" {
  vpc_id = aws_vpc.this.id
  tags   = merge(local.tags, { Name = "${local.identifier}-default-unused" })
}

# Subnets with no route out of the VPC, and no internet gateway to route to.
resource "aws_subnet" "this" {
  count                   = length(var.zones)
  vpc_id                  = aws_vpc.this.id
  cidr_block              = local.subnet_cidrs[count.index]
  availability_zone       = var.zones[count.index]
  map_public_ip_on_launch = false
  tags = merge(local.tags, {
    Name                  = "${local.identifier}-${var.zones[count.index]}"
    "iki.ikisci.org/tier" = "database"
  })
}

resource "aws_route_table" "this" {
  vpc_id = aws_vpc.this.id
  tags   = merge(local.tags, { Name = local.identifier })
}

resource "aws_route_table_association" "this" {
  count          = length(var.zones)
  subnet_id      = aws_subnet.this[count.index].id
  route_table_id = aws_route_table.this.id
}

resource "aws_db_subnet_group" "this" {
  name        = local.identifier
  description = "${var.name}: the database's read replica, with no route out of its VPC"
  subnet_ids  = aws_subnet.this[*].id
  tags        = local.tags
}

# Admits no one: nothing connects to the replica until it's promoted, and recovery then
# restores a database of the recovered deployment's own from it.
resource "aws_security_group" "this" {
  name        = "${local.identifier}-database"
  description = "Nothing in or out: RDS replicates outside the VPC"
  vpc_id      = aws_vpc.this.id
  tags        = merge(local.tags, { Name = "${local.identifier}-database" })
}

# --- Keys and logs -----------------------------------------------------------------------

data "aws_iam_policy_document" "logs_key" {
  #checkov:skip=CKV_AWS_109:A key policy's "*" is the key itself; this is AWS's default statement, which hands the key's control to the account's IAM.
  #checkov:skip=CKV_AWS_111:As above: the account's IAM policies decide who may write with it.
  #checkov:skip=CKV_AWS_356:As above: in a key policy, "*" can only mean this key.
  for_each = local.made_keys
  statement {
    sid       = "TheAccountManagesIt"
    actions   = ["kms:*"]
    resources = ["*"]
    principals {
      type        = "AWS"
      identifiers = ["arn:${local.partition}:iam::${local.account}:root"]
    }
  }
  statement {
    sid       = "CloudWatchLogsUsesIt"
    actions   = ["kms:Encrypt*", "kms:Decrypt*", "kms:ReEncrypt*", "kms:GenerateDataKey*", "kms:Describe*"]
    resources = ["*"]
    principals {
      type        = "Service"
      identifiers = ["logs.${local.region}.amazonaws.com"]
    }
    condition {
      test     = "ArnLike"
      variable = "kms:EncryptionContext:aws:logs:arn"
      values   = ["arn:${local.partition}:logs:${local.region}:${local.account}:${local.log_groups[each.key]}"]
    }
  }
}

resource "aws_kms_key" "logs" {
  for_each                = local.made_keys
  description             = "${var.name}: the database replica's ${each.key == "logs" ? "logs" : "flow logs"}"
  enable_key_rotation     = true
  deletion_window_in_days = 30
  policy                  = data.aws_iam_policy_document.logs_key[each.key].json
  tags                    = local.tags
}

resource "aws_kms_alias" "logs" {
  for_each      = local.made_keys
  name          = "alias/${local.identifier}-${each.key == "logs" ? "database-logs" : "flow-logs"}"
  target_key_id = aws_kms_key.logs[each.key].key_id
}

# Made before the replica, so RDS writes into groups that are encrypted and expire.
resource "aws_cloudwatch_log_group" "database" {
  for_each          = toset(local.log_types)
  name              = "/aws/rds/instance/${local.identifier}/${each.key}"
  retention_in_days = var.log_retention_days
  kms_key_id        = local.logs_key_arn
  tags              = local.tags
}

resource "aws_cloudwatch_log_group" "flow_logs" {
  name              = "/aws/vpc/${local.identifier}/flow-logs"
  retention_in_days = var.log_retention_days
  kms_key_id        = local.flow_logs_key_arn
  tags              = local.tags
}

data "aws_iam_policy_document" "flow_logs_assume" {
  statement {
    actions = ["sts:AssumeRole"]
    principals {
      type        = "Service"
      identifiers = ["vpc-flow-logs.amazonaws.com"]
    }
    condition {
      test     = "StringEquals"
      variable = "aws:SourceAccount"
      values   = [local.account]
    }
  }
}

resource "aws_iam_role" "flow_logs" {
  name               = "${local.identifier}-flow-logs"
  assume_role_policy = data.aws_iam_policy_document.flow_logs_assume.json
  tags               = local.tags
}

data "aws_iam_policy_document" "flow_logs" {
  statement {
    actions   = ["logs:CreateLogStream", "logs:PutLogEvents", "logs:DescribeLogStreams"]
    resources = ["${aws_cloudwatch_log_group.flow_logs.arn}:*"]
  }
}

resource "aws_iam_role_policy" "flow_logs" {
  name   = "write-flow-logs"
  role   = aws_iam_role.flow_logs.id
  policy = data.aws_iam_policy_document.flow_logs.json
}

resource "aws_flow_log" "this" {
  vpc_id                   = aws_vpc.this.id
  traffic_type             = "ALL"
  log_destination_type     = "cloud-watch-logs"
  log_destination          = aws_cloudwatch_log_group.flow_logs.arn
  iam_role_arn             = aws_iam_role.flow_logs.arn
  max_aggregation_interval = 60
  tags                     = local.tags
}

# --- The replica -------------------------------------------------------------------------

# The database's parameters, in a group of this Region's: a parameter group is regional.
resource "aws_db_parameter_group" "this" {
  name        = "${local.identifier}-${var.parameter_family}"
  family      = var.parameter_family
  description = "${var.name}: the database's parameters, for its read replica"

  dynamic "parameter" {
    for_each = var.parameters
    content {
      name         = parameter.value.name
      value        = parameter.value.value
      apply_method = parameter.value.apply_method
    }
  }

  tags = local.tags

  lifecycle {
    create_before_destroy = true
  }
}

resource "aws_db_instance" "this" {
  #checkov:skip=CKV_AWS_157:Multi-AZ is the multi_az variable, off by default: a zone lost in the DR Region only means recovering from the replicated backups instead, and it would double the replica's cost (ADR 0368).
  identifier = local.identifier
  # RDS keeps a replica on its source's engine and version, and upgrades it with its
  # source: neither is given here, and the parameter group's family pins the major.
  replicate_source_db = var.source_arn
  instance_class      = var.instance_class

  storage_type          = "gp3"
  max_allocated_storage = var.max_allocated_storage_gib
  storage_encrypted     = true
  kms_key_id            = var.kms_key_arn

  multi_az               = var.multi_az
  db_subnet_group_name   = aws_db_subnet_group.this.name
  vpc_security_group_ids = [aws_security_group.this.id]
  publicly_accessible    = false
  network_type           = "IPV4"
  port                   = 5432
  parameter_group_name   = aws_db_parameter_group.this.name
  ca_cert_identifier     = "rds-ca-rsa2048-g1"

  iam_database_authentication_enabled = true

  # Backups of its own, so the backup promotion takes is incremental. They're a copy's,
  # and go with it; the database's own are kept (the database module).
  backup_retention_period  = var.backup_retention_days
  backup_window            = var.backup_window
  maintenance_window       = var.maintenance_window
  copy_tags_to_snapshot    = true
  delete_automated_backups = true
  deletion_protection      = var.deletion_protection
  # RDS takes no final snapshot of a read replica; a promoted one is deleted by hand,
  # with one (docs/disaster-recovery.md).
  skip_final_snapshot = true

  auto_minor_version_upgrade  = true
  allow_major_version_upgrade = false
  apply_immediately           = false

  enabled_cloudwatch_logs_exports       = local.log_types
  performance_insights_enabled          = true
  performance_insights_kms_key_id       = var.kms_key_arn
  performance_insights_retention_period = 7
  monitoring_interval                   = 30
  monitoring_role_arn                   = var.monitoring_role_arn

  tags       = merge(local.tags, { "iki.ikisci.org/role" = "database-replica" })
  depends_on = [aws_cloudwatch_log_group.database]

  lifecycle {
    # Promoted in a recovery, it names no source any more: a later apply of this state
    # mustn't make it a replica again, which would replace what may be the only copy.
    ignore_changes = [replicate_source_db]
  }
}
