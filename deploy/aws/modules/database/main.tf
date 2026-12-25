# RDS PostgreSQL (ADR 0097): Multi-AZ, encrypted with a key of its own, reachable only
# from the cluster, logging connections and DDL but no record values, with 35 days of
# point-in-time recovery in this Region.

data "aws_region" "here" {}

data "aws_caller_identity" "here" {}

data "aws_partition" "here" {}

locals {
  account   = data.aws_caller_identity.here.account_id
  partition = data.aws_partition.here.partition
  region    = data.aws_region.here.region
  root      = "arn:${local.partition}:iam::${local.account}:root"
  tags      = merge(var.tags, { "iki.ikisci.org/deployment" = var.name })
  major     = split(".", var.engine_version)[0]
  log_types = ["postgresql", "upgrade"]
}

module "external_keys" {
  source = "../key-reference"
  keys = {
    storage              = var.kms_key_arns.storage
    performance_insights = var.kms_key_arns.performance_insights
    logs                 = var.kms_key_arns.logs
  }
}

locals {
  managed_database_key = one(aws_kms_key.database[*].arn)
  database_key_arn     = var.kms_key_arns.storage == null ? local.managed_database_key : module.external_keys.arns["storage"]
  insights_key_arn     = var.kms_key_arns.performance_insights == null ? local.managed_database_key : module.external_keys.arns["performance_insights"]
  logs_key_arn         = var.kms_key_arns.logs == null ? aws_kms_key.logs[0].arn : module.external_keys.arns["logs"]
}

data "aws_iam_policy_document" "account_key" {
  #checkov:skip=CKV_AWS_109:A key policy's "*" is the key itself; this is AWS's default statement, which hands the key's control to the account's IAM.
  #checkov:skip=CKV_AWS_111:As above: the account's IAM policies decide who may write with it.
  #checkov:skip=CKV_AWS_356:As above: in a key policy, "*" can only mean this key.
  statement {
    sid       = "TheAccountManagesIt"
    actions   = ["kms:*"]
    resources = ["*"]
    principals {
      type        = "AWS"
      identifiers = [local.root]
    }
  }

}

# Data, snapshots and Performance Insights.
moved {
  from = aws_kms_key.database
  to   = aws_kms_key.database[0]
}

resource "aws_kms_key" "database" {
  count                   = var.kms_key_arns.storage == null || var.kms_key_arns.performance_insights == null ? 1 : 0
  description             = "${var.name}: the database"
  enable_key_rotation     = true
  deletion_window_in_days = 30
  policy                  = data.aws_iam_policy_document.account_key.json
  tags                    = local.tags
}

moved {
  from = aws_kms_alias.database
  to   = aws_kms_alias.database[0]
}

resource "aws_kms_alias" "database" {
  count         = var.kms_key_arns.storage == null || var.kms_key_arns.performance_insights == null ? 1 : 0
  name          = "alias/${var.name}-database"
  target_key_id = aws_kms_key.database[0].key_id
}

moved {
  from = aws_kms_key.logs
  to   = aws_kms_key.logs[0]
}

resource "aws_kms_key" "logs" {
  count                   = var.kms_key_arns.logs == null ? 1 : 0
  description             = "${var.name}: database logs"
  enable_key_rotation     = true
  deletion_window_in_days = 30
  policy                  = data.aws_iam_policy_document.logs_key.json
  tags                    = local.tags
}

moved {
  from = aws_kms_alias.logs
  to   = aws_kms_alias.logs[0]
}

resource "aws_kms_alias" "logs" {
  count         = var.kms_key_arns.logs == null ? 1 : 0
  name          = "alias/${var.name}-database-logs"
  target_key_id = aws_kms_key.logs[0].key_id
}

data "aws_iam_policy_document" "logs_key" {
  #checkov:skip=CKV_AWS_109:A key policy's "*" is the key itself; this is AWS's default statement, which hands the key's control to the account's IAM.
  #checkov:skip=CKV_AWS_111:As above: the account's IAM policies decide who may write with it.
  #checkov:skip=CKV_AWS_356:As above: in a key policy, "*" can only mean this key.
  source_policy_documents = [data.aws_iam_policy_document.account_key.json]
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
      values   = ["arn:${local.partition}:logs:${local.region}:${local.account}:log-group:/aws/rds/instance/${var.name}/*"]
    }
  }
}

# Made before the instance, so RDS writes into groups that are encrypted and expire.
resource "aws_cloudwatch_log_group" "database" {
  for_each          = toset(local.log_types)
  name              = "/aws/rds/instance/${var.name}/${each.key}"
  retention_in_days = var.log_retention_days
  kms_key_id        = local.logs_key_arn
  tags              = local.tags
}

resource "aws_db_subnet_group" "this" {
  name        = var.name
  description = "${var.name}: the database subnets, with no route out of the VPC"
  subnet_ids  = var.subnet_ids
  tags        = local.tags
}

# Postgres from the cluster, and nothing else in or out.
resource "aws_security_group" "database" {
  name        = "${var.name}-database"
  description = "Postgres from the clients named, nothing else"
  vpc_id      = var.vpc_id
  tags        = merge(local.tags, { Name = "${var.name}-database" })
}

resource "aws_vpc_security_group_ingress_rule" "clients" {
  for_each                     = var.client_security_groups
  security_group_id            = aws_security_group.database.id
  description                  = "Postgres from ${each.key}"
  referenced_security_group_id = each.value
  ip_protocol                  = "tcp"
  from_port                    = 5432
  to_port                      = 5432
}

# The database's parameters, which its read replica in the DR region (the database-replica
# module) is given too, so the two never differ.
locals {
  parameters = concat([
    # TLS 1.2 or later for every connection. Both are RDS's defaults already, and RDS reads
    # them back as pending-reboot whatever they were set with: asked for as immediate, every
    # plan would change the group again (and teardown's, which may change only deletion
    # protection, would be refused).
    { name = "rds.force_ssl", value = "1", apply_method = "pending-reboot" },
    { name = "ssl_min_protocol_version", value = "TLSv1.2", apply_method = "pending-reboot" },
    # Who connected, from where, and for how long.
    { name = "log_connections", value = local.major == "18" ? "receipt,authentication,authorization" : "1", apply_method = "immediate" },
    { name = "log_disconnections", value = "1", apply_method = "immediate" },
    # Every change to the schema or to roles, through pgaudit: the database's own audit
    # trail, beside Iki's (ADR 0025).
    { name = "shared_preload_libraries", value = "pg_stat_statements,pgaudit", apply_method = "pending-reboot" },
    { name = "pgaudit.log", value = "ddl,role", apply_method = "immediate" },
    { name = "pgaudit.log_parameter", value = "0", apply_method = "immediate" },
    { name = "log_statement", value = "ddl", apply_method = "immediate" },
    # Record values stay out of the server log (ADR 0395): each error is logged by its
    # message alone, without DETAIL or CONTEXT (which quote keys, rows and COPY lines), the
    # failing statement or its parameters; and no statement is logged for its duration.
    { name = "log_error_verbosity", value = "terse", apply_method = "immediate" },
    { name = "log_min_error_statement", value = "panic", apply_method = "immediate" },
    { name = "log_min_duration_statement", value = "-1", apply_method = "immediate" },
    { name = "log_parameter_max_length", value = "0", apply_method = "immediate" },
    { name = "log_parameter_max_length_on_error", value = "0", apply_method = "immediate" },
    ], var.standby_wal_keep_mib == null ? [] : [
    { name = "rds.logical_replication", value = "1", apply_method = "pending-reboot" },
    { name = "max_slot_wal_keep_size", value = tostring(var.standby_wal_keep_mib), apply_method = "immediate" },
    { name = "password_encryption", value = "scram-sha-256", apply_method = "immediate" },
    { name = "rds.accepted_password_auth_method", value = "scram", apply_method = "immediate" },
  ])
}

resource "aws_db_parameter_group" "this" {
  name        = "${var.name}-postgres${local.major}"
  family      = "postgres${local.major}"
  description = "${var.name}: TLS only, connections and DDL logged"

  dynamic "parameter" {
    for_each = local.parameters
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

data "aws_iam_policy_document" "monitoring_assume" {
  statement {
    actions = ["sts:AssumeRole"]
    principals {
      type        = "Service"
      identifiers = ["monitoring.rds.amazonaws.com"]
    }
  }
}

resource "aws_iam_role" "monitoring" {
  name               = "${var.name}-rds-monitoring"
  assume_role_policy = data.aws_iam_policy_document.monitoring_assume.json
  tags               = local.tags
}

resource "aws_iam_role_policy_attachment" "monitoring" {
  role       = aws_iam_role.monitoring.name
  policy_arn = "arn:${local.partition}:iam::aws:policy/service-role/AmazonRDSEnhancedMonitoringRole"
}

# Only the database's creation reads it; it's never stored.
ephemeral "aws_secretsmanager_random_password" "master" {
  password_length     = 64
  exclude_punctuation = true
}

resource "aws_db_instance" "this" {
  identifier     = var.name
  engine         = "postgres"
  engine_version = var.engine_version
  instance_class = var.instance_class
  db_name        = "iki"

  # The IAM-only master needs a write-once bootstrap password at creation (ADR 0371).
  username            = "iki_admin"
  password_wo         = ephemeral.aws_secretsmanager_random_password.master.random_password
  password_wo_version = 1

  storage_type          = "gp3"
  allocated_storage     = var.allocated_storage_gib
  max_allocated_storage = var.max_allocated_storage_gib
  storage_encrypted     = true
  kms_key_id            = local.database_key_arn

  multi_az               = true
  db_subnet_group_name   = aws_db_subnet_group.this.name
  vpc_security_group_ids = [aws_security_group.database.id]
  publicly_accessible    = false
  network_type           = "IPV4"
  port                   = 5432
  parameter_group_name   = aws_db_parameter_group.this.name
  ca_cert_identifier     = "rds-ca-rsa2048-g1"

  # IAM authentication on, so people can sign in with short-lived tokens rather than
  # shared passwords when they must; Iki itself uses its roles' passwords.
  iam_database_authentication_enabled = true

  backup_retention_period   = var.backup_retention_days
  backup_window             = var.backup_window
  maintenance_window        = var.maintenance_window
  copy_tags_to_snapshot     = true
  delete_automated_backups  = false
  deletion_protection       = var.deletion_protection
  skip_final_snapshot       = false
  final_snapshot_identifier = "${var.name}-final"

  auto_minor_version_upgrade  = true
  allow_major_version_upgrade = false
  apply_immediately           = false

  enabled_cloudwatch_logs_exports       = local.log_types
  performance_insights_enabled          = true
  performance_insights_kms_key_id       = local.insights_key_arn
  performance_insights_retention_period = 7
  monitoring_interval                   = 30
  monitoring_role_arn                   = aws_iam_role.monitoring.arn

  tags       = local.tags
  depends_on = [aws_cloudwatch_log_group.database, aws_iam_role_policy_attachment.monitoring]

  lifecycle {
    # Resetting the password after bootstrap would change the IAM-only master's privileges.
    ignore_changes = [password_wo_version]
  }
}
