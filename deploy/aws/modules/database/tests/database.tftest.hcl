# Runs against mocked AWS providers, one per region: no account, no credentials. Each
# run checks a property ADR 0097 promises.

mock_provider "aws" {
  mock_data "aws_region" {
    defaults = { region = "eu-west-1" }
  }
  mock_data "aws_caller_identity" {
    defaults = { account_id = "123456789012" }
  }
  mock_data "aws_partition" {
    defaults = { partition = "aws" }
  }
  mock_data "aws_iam_policy_document" {
    defaults = { json = "{\"Version\":\"2012-10-17\",\"Statement\":[]}" }
  }
  # The provider checks ARNs it's given, so mocked ones must look real.
  mock_resource "aws_kms_key" {
    defaults = { arn = "arn:aws:kms:eu-west-1:123456789012:key/00000000-0000-0000-0000-000000000000" }
  }
  mock_resource "aws_iam_role" {
    defaults = { arn = "arn:aws:iam::123456789012:role/iki-test-rds-monitoring" }
  }
  mock_resource "aws_db_instance" {
    defaults = { arn = "arn:aws:rds:eu-west-1:123456789012:db:iki-test" }
  }
}

mock_provider "aws" {
  alias = "dr"
  mock_data "aws_region" {
    defaults = { region = "eu-central-1" }
  }
  mock_data "aws_partition" {
    defaults = { partition = "aws" }
  }
  mock_data "aws_caller_identity" {
    defaults = { account_id = "123456789012" }
  }
  mock_data "aws_iam_policy_document" {
    defaults = { json = "{\"Version\":\"2012-10-17\",\"Statement\":[]}" }
  }
  mock_resource "aws_kms_key" {
    defaults = { arn = "arn:aws:kms:eu-central-1:123456789012:key/11111111-1111-1111-1111-111111111111" }
  }
}

variables {
  name                   = "iki-test"
  vpc_id                 = "vpc-0123"
  subnet_ids             = ["subnet-a", "subnet-b", "subnet-c"]
  client_security_groups = { cluster = "sg-cluster" }
}

run "it_survives_losing_a_zone" {
  assert {
    condition     = aws_db_instance.this.multi_az
    error_message = "The database should be Multi-AZ."
  }
}

run "it_is_encrypted_with_a_rotated_key_of_its_own" {
  assert {
    condition     = aws_db_instance.this.storage_encrypted && aws_db_instance.this.kms_key_id == aws_kms_key.database[0].arn && aws_kms_key.database[0].enable_key_rotation
    error_message = "Storage should be encrypted with the database's own rotated key."
  }
  assert {
    condition     = aws_db_instance.this.performance_insights_kms_key_id == aws_kms_key.database[0].arn
    error_message = "Performance Insights holds query text: it should use the same key."
  }
}

run "nobody_outside_reaches_it" {
  assert {
    condition     = !aws_db_instance.this.publicly_accessible
    error_message = "The database should have no public address."
  }
  assert {
    condition     = length(aws_security_group.database.egress) == 0 && length(aws_security_group.database.ingress) == 0
    error_message = "The security group should have no inline rules: only the ingress rules below."
  }
  assert {
    condition = alltrue([
      for r in aws_vpc_security_group_ingress_rule.clients :
      r.from_port == 5432 && r.to_port == 5432 && r.referenced_security_group_id == "sg-cluster"
    ]) && length(aws_vpc_security_group_ingress_rule.clients) == 1
    error_message = "Only the named clients should reach it, and only on Postgres's port."
  }
}

run "connections_need_tls_and_are_logged" {
  assert {
    condition     = contains([for p in aws_db_parameter_group.this.parameter : "${p.name}=${p.value}"], "rds.force_ssl=1")
    error_message = "Every connection should use TLS."
  }
  assert {
    condition = toset([
      for p in aws_db_parameter_group.this.parameter : p.apply_method
      if contains(["rds.force_ssl", "ssl_min_protocol_version"], p.name)
    ]) == toset(["pending-reboot"])
    error_message = "RDS reads the TLS parameters back as pending-reboot: asked for otherwise, every plan changes the group."
  }
  assert {
    condition     = contains([for p in aws_db_parameter_group.this.parameter : "${p.name}=${p.value}"], "log_connections=receipt,authentication,authorization")
    error_message = "Connections should be logged."
  }
  assert {
    condition     = contains([for p in aws_db_parameter_group.this.parameter : "${p.name}=${p.value}"], "pgaudit.log=ddl,role")
    error_message = "pgaudit should log schema and role changes."
  }
  assert {
    condition     = toset(aws_db_instance.this.enabled_cloudwatch_logs_exports) == toset(["postgresql", "upgrade"]) && alltrue([for g in aws_cloudwatch_log_group.database : g.kms_key_id == aws_kms_key.logs[0].arn])
    error_message = "Postgres's logs should go to CloudWatch, encrypted."
  }
}

run "a_read_replica_gets_the_same_parameters" {
  assert {
    condition     = toset([for p in output.parameters : "${p.name}=${p.value}"]) == toset([for p in aws_db_parameter_group.this.parameter : "${p.name}=${p.value}"]) && output.parameter_family == "postgres18"
    error_message = "The parameters handed to the read replica should be exactly the database's."
  }
}

run "no_master_password_is_kept_anywhere" {
  # A random one is written once (write-only), and RDS manages none in Secrets Manager:
  # it couldn't make a read replica of the database if it did (ADR 0371).
  assert {
    condition     = aws_db_instance.this.password == null && aws_db_instance.this.password_wo == null && aws_db_instance.this.password_wo_version == 1
    error_message = "The master password should be write-only, never in state or plan."
  }
  assert {
    condition     = aws_db_instance.this.manage_master_user_password != true && length(aws_db_instance.this.master_user_secret) == 0
    error_message = "RDS shouldn't manage the master password in Secrets Manager: no read replica could be made."
  }
  assert {
    condition     = aws_db_instance.this.iam_database_authentication_enabled && aws_db_instance.this.username == "iki_admin"
    error_message = "The master user signs in with IAM tokens, so IAM authentication should be on."
  }
  assert {
    condition     = output.master_user_arn == "arn:aws:rds-db:eu-west-1:123456789012:dbuser:${aws_db_instance.this.resource_id}/iki_admin"
    error_message = "master_user_arn should be what rds-db:connect names for the master user."
  }
}

run "it_recovers_to_any_minute_of_the_last_35_days" {
  assert {
    condition     = aws_db_instance.this.backup_retention_period == 35
    error_message = "Point-in-time recovery should reach back 35 days."
  }
  assert {
    condition     = aws_db_instance.this.deletion_protection && !aws_db_instance.this.skip_final_snapshot && !aws_db_instance.this.delete_automated_backups
    error_message = "It shouldn't be deletable by accident, and destroying it should keep a final snapshot and its backups."
  }
}

run "its_backups_are_copied_to_the_dr_region" {
  assert {
    condition     = aws_db_instance_automated_backups_replication.dr.source_db_instance_arn == aws_db_instance.this.arn
    error_message = "The instance's automated backups should be replicated."
  }
  assert {
    condition     = aws_db_instance_automated_backups_replication.dr.kms_key_id == aws_kms_key.dr[0].arn && aws_db_instance_automated_backups_replication.dr.retention_period == 35
    error_message = "The copy should be encrypted with a key in the DR region and cover all 35 days of point-in-time recovery."
  }
}

run "refuses_too_short_a_recovery_window" {
  command = plan
  variables {
    backup_retention_days = 3
  }
  expect_failures = [var.backup_retention_days]
}

run "refuses_a_class_too_small_for_iki" {
  command = plan
  variables {
    instance_class = "db.t4g.micro"
  }
  expect_failures = [var.instance_class]
}

run "refuses_a_single_zone" {
  command = plan
  variables {
    subnet_ids = ["subnet-a"]
  }
  expect_failures = [var.subnet_ids]
}

run "it_refuses_to_be_deleted_unless_told" {
  assert {
    condition     = aws_db_instance.this.deletion_protection && !aws_db_instance.this.skip_final_snapshot
    error_message = "The database should refuse deletion, and keep a final snapshot when deleted."
  }
}

run "teardown_turns_deletion_protection_off" {
  variables {
    deletion_protection = false
  }
  assert {
    condition     = !aws_db_instance.this.deletion_protection && !aws_db_instance.this.skip_final_snapshot
    error_message = "Turning deletion protection off should let it go, still with a final snapshot."
  }
}

run "a_small_database_for_tests" {
  variables {
    instance_class            = "db.t4g.small"
    allocated_storage_gib     = 20
    max_allocated_storage_gib = 40
    backup_retention_days     = 7
  }
  assert {
    condition     = aws_db_instance.this.instance_class == "db.t4g.small" && aws_db_instance.this.allocated_storage == 20 && aws_db_instance.this.backup_retention_period == 7
    error_message = "The size given should be the size made."
  }
  assert {
    condition     = aws_db_instance.this.multi_az && aws_db_instance.this.storage_encrypted
    error_message = "A small database is still Multi-AZ and encrypted."
  }
}

run "null_keeps_the_defaults" {
  variables {
    instance_class            = null
    allocated_storage_gib     = null
    max_allocated_storage_gib = null
    backup_retention_days     = null
  }
  assert {
    condition     = aws_db_instance.this.instance_class == "db.r7g.large" && aws_db_instance.this.allocated_storage == 100 && aws_db_instance.this.max_allocated_storage == 1000 && aws_db_instance.this.backup_retention_period == 35
    error_message = "A root passing null should get the module's defaults."
  }
}

run "refuses_storage_that_cant_grow" {
  command = plan
  variables {
    allocated_storage_gib     = 100
    max_allocated_storage_gib = 100
  }
  expect_failures = [var.max_allocated_storage_gib]
}

run "refuses_less_than_gp3s_least" {
  command = plan
  variables {
    allocated_storage_gib     = 10
    max_allocated_storage_gib = 40
  }
  expect_failures = [var.allocated_storage_gib]
}

# A real first apply plans the database before the cluster exists.
run "it_plans_before_the_cluster_exists" {
  command = plan
  module {
    source = "./tests/cluster_made_alongside"
  }
}

run "refuses_dr_backups_shorter_than_the_recovery_window" {
  command = plan
  variables {
    backup_retention_days    = 28
    dr_backup_retention_days = 27
  }
  expect_failures = [var.dr_backup_retention_days]
}


run "externally_administered_keys_are_read_only" {
  command = plan
  variables {
    kms_key_arns = {
      storage              = "arn:aws:kms:eu-west-1:222222222222:key/11111111-1111-4111-8111-111111111111"
      performance_insights = "arn:aws:kms:eu-west-1:222222222222:key/22222222-2222-4222-8222-222222222222"
      logs                 = "arn:aws:kms:eu-west-1:222222222222:key/44444444-4444-4444-8444-444444444444"
      backup_replica       = "arn:aws:kms:eu-central-1:222222222222:key/55555555-5555-4555-8555-555555555555"
    }
  }
  override_data {
    target = module.external_keys.data.aws_kms_key.external["storage"]
    values = {
      arn         = "arn:aws:kms:eu-west-1:222222222222:key/11111111-1111-4111-8111-111111111111"
      enabled     = true
      key_state   = "Enabled"
      key_manager = "CUSTOMER"
      key_spec    = "SYMMETRIC_DEFAULT"
      key_usage   = "ENCRYPT_DECRYPT"
    }
  }
  override_data {
    target = module.external_keys.data.aws_kms_key.external["performance_insights"]
    values = {
      arn         = "arn:aws:kms:eu-west-1:222222222222:key/22222222-2222-4222-8222-222222222222"
      enabled     = true
      key_state   = "Enabled"
      key_manager = "CUSTOMER"
      key_spec    = "SYMMETRIC_DEFAULT"
      key_usage   = "ENCRYPT_DECRYPT"
    }
  }
  override_data {
    target = module.external_keys.data.aws_kms_key.external["logs"]
    values = {
      arn         = "arn:aws:kms:eu-west-1:222222222222:key/44444444-4444-4444-8444-444444444444"
      enabled     = true
      key_state   = "Enabled"
      key_manager = "CUSTOMER"
      key_spec    = "SYMMETRIC_DEFAULT"
      key_usage   = "ENCRYPT_DECRYPT"
    }
  }
  override_data {
    target = module.external_backup_key.data.aws_kms_key.external["backup_replica"]
    values = {
      arn         = "arn:aws:kms:eu-central-1:222222222222:key/55555555-5555-4555-8555-555555555555"
      enabled     = true
      key_state   = "Enabled"
      key_manager = "CUSTOMER"
      key_spec    = "SYMMETRIC_DEFAULT"
      key_usage   = "ENCRYPT_DECRYPT"
    }
  }
  assert {
    condition     = aws_db_instance.this.kms_key_id == var.kms_key_arns.storage && aws_db_instance.this.performance_insights_kms_key_id == var.kms_key_arns.performance_insights
    error_message = "RDS storage and Performance Insights use their own supplied keys."
  }
  assert {
    condition     = alltrue([for g in aws_cloudwatch_log_group.database : g.kms_key_id == var.kms_key_arns.logs])
    error_message = "Database logs use their own supplied key."
  }
  assert {
    condition     = aws_db_instance_automated_backups_replication.dr.kms_key_id == var.kms_key_arns.backup_replica
    error_message = "The remote backup copy uses the key in its Region."
  }
  assert {
    condition     = length(aws_kms_key.database) == 0 && length(aws_kms_alias.database) == 0 && length(aws_kms_key.logs) == 0 && length(aws_kms_alias.logs) == 0 && length(aws_kms_key.dr) == 0 && length(aws_kms_alias.dr) == 0
    error_message = "No database keys or aliases will enter state or be destroyed."
  }
}

run "defaults_to_postgres_18" {
  command = plan

  assert {
    condition     = aws_db_instance.this.engine_version == "18" && aws_db_parameter_group.this.family == "postgres18"
    error_message = "A new database defaults to PostgreSQL 18."
  }
}

run "supports_a_pinned_postgres_17_minor" {
  command = plan

  variables {
    engine_version = "17.12"
  }

  assert {
    condition     = aws_db_instance.this.engine_version == "17.12" && aws_db_parameter_group.this.family == "postgres17"
    error_message = "PostgreSQL 17 stays available with an optional minor version."
  }

  assert {
    condition     = anytrue([for p in aws_db_parameter_group.this.parameter : p.name == "log_connections" && p.value == "1"])
    error_message = "PostgreSQL 17 uses the boolean connection-logging parameter."
  }
}

run "rejects_postgres_16" {
  command = plan

  variables {
    engine_version = "16.12"
  }

  expect_failures = [var.engine_version]
}

run "rejects_postgres_19" {
  command = plan

  variables {
    engine_version = "19"
  }

  expect_failures = [var.engine_version]
}

run "standby_publisher_uses_private_scram" {
  command = plan

  variables {
    standby_wal_keep_mib = 102400
  }

  assert {
    condition = !aws_db_instance.this.publicly_accessible && alltrue([
      for name, value in {
        password_encryption                 = "scram-sha-256"
        "rds.accepted_password_auth_method" = "scram"
        log_parameter_max_length            = "0"
        log_parameter_max_length_on_error   = "0"
        } : one([
          for parameter in aws_db_parameter_group.this.parameter :
          parameter.value if parameter.name == name
      ]) == value
    ])
    error_message = "The standby publisher must be private and accept only SCRAM passwords without logging credentials."
  }
}
