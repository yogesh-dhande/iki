# Runs against a mocked AWS provider in the DR region: no account, no credentials. Each run
# checks a property ADR 0368 promises of the database's read replica.

mock_provider "aws" {
  mock_data "aws_region" {
    defaults = { region = "eu-central-1" }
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
    defaults = { arn = "arn:aws:kms:eu-central-1:123456789012:key/33333333-3333-3333-3333-333333333333" }
  }
  mock_resource "aws_iam_role" {
    defaults = { arn = "arn:aws:iam::123456789012:role/iki-test-dr-flow-logs" }
  }
  mock_resource "aws_cloudwatch_log_group" {
    defaults = { arn = "arn:aws:logs:eu-central-1:123456789012:log-group:/aws/vpc/iki-test-dr/flow-logs" }
  }
  mock_resource "aws_db_instance" {
    defaults = { arn = "arn:aws:rds:eu-central-1:123456789012:db:iki-test-dr" }
  }
}

variables {
  name             = "iki-test"
  source_arn       = "arn:aws:rds:eu-west-1:123456789012:db:iki-test"
  parameter_family = "postgres18"
  parameters = [
    { name = "rds.force_ssl", value = "1", apply_method = "pending-reboot" },
    { name = "log_connections", value = "receipt,authentication,authorization", apply_method = "immediate" },
    { name = "shared_preload_libraries", value = "pg_stat_statements,pgaudit", apply_method = "pending-reboot" },
  ]
  kms_key_arn               = "arn:aws:kms:eu-central-1:123456789012:key/11111111-1111-1111-1111-111111111111"
  instance_class            = "db.r7g.large"
  max_allocated_storage_gib = 1000
  zones                     = ["eu-central-1a", "eu-central-1b"]
  monitoring_role_arn       = "arn:aws:iam::123456789012:role/iki-test-rds-monitoring"
}

run "it_replicates_the_database_into_the_dr_region" {
  assert {
    condition     = aws_db_instance.this.replicate_source_db == var.source_arn && aws_db_instance.this.identifier == "iki-test-dr"
    error_message = "It should be a read replica of the database named, called <name>-dr as on Google Cloud."
  }
  assert {
    condition     = aws_db_instance.this.instance_class == "db.r7g.large" && aws_db_instance.this.max_allocated_storage == 1000
    error_message = "It should be the database's size, and grow as far, so it can take over its load and never fills first."
  }
}

run "it_is_encrypted_with_the_dr_regions_key" {
  assert {
    condition     = aws_db_instance.this.storage_encrypted && aws_db_instance.this.kms_key_id == var.kms_key_arn
    error_message = "A cross-Region replica must be encrypted with a key in its own Region."
  }
  assert {
    condition     = aws_db_instance.this.performance_insights_enabled && aws_db_instance.this.performance_insights_kms_key_id == var.kms_key_arn
    error_message = "Performance Insights should use the replica's key, as the database's uses its own."
  }
}

run "it_has_the_databases_parameters" {
  assert {
    condition     = aws_db_instance.this.parameter_group_name == aws_db_parameter_group.this.name && aws_db_parameter_group.this.family == "postgres18"
    error_message = "It should run the database's major version, in a group of its Region's."
  }
  assert {
    condition     = toset([for p in aws_db_parameter_group.this.parameter : "${p.name}=${p.value}=${p.apply_method}"]) == toset([for p in var.parameters : "${p.name}=${p.value}=${p.apply_method}"])
    error_message = "Its parameters should be exactly the database's."
  }
}

run "it_is_in_one_zone_unless_asked" {
  assert {
    condition     = !aws_db_instance.this.multi_az
    error_message = "Multi-AZ should be off by default: a zone lost there means recovering from the backups instead."
  }
}

run "multi_az_when_asked" {
  variables {
    multi_az = true
  }
  assert {
    condition     = aws_db_instance.this.multi_az
    error_message = "multi_az should make it Multi-AZ."
  }
}

run "nothing_reaches_it" {
  assert {
    condition     = !aws_db_instance.this.publicly_accessible && aws_db_instance.this.vpc_security_group_ids == toset([aws_security_group.this.id])
    error_message = "It should have no public address, and only its own security group."
  }
  assert {
    condition     = length(aws_security_group.this.ingress) == 0 && length(aws_security_group.this.egress) == 0
    error_message = "Its security group should admit nothing and send nothing: RDS replicates outside the VPC."
  }
  assert {
    condition     = length(aws_default_security_group.this.ingress) == 0 && length(aws_default_security_group.this.egress) == 0
    error_message = "The VPC's default security group should allow nothing."
  }
  assert {
    condition     = length(aws_route_table.this.route) == 0 && alltrue([for s in aws_subnet.this : !s.map_public_ip_on_launch])
    error_message = "Its subnets should have no route out of the VPC, and give no public addresses."
  }
  assert {
    condition     = aws_db_subnet_group.this.subnet_ids == toset(aws_subnet.this[*].id) && length(aws_subnet.this) == 2
    error_message = "It should be in its own subnets, one per zone named."
  }
}

run "its_network_and_connections_are_logged" {
  assert {
    condition     = aws_flow_log.this.vpc_id == aws_vpc.this.id && aws_flow_log.this.traffic_type == "ALL" && aws_cloudwatch_log_group.flow_logs.kms_key_id == aws_kms_key.logs["flow_logs"].arn
    error_message = "Its VPC's flow logs should be on, encrypted."
  }
  assert {
    condition     = toset(aws_db_instance.this.enabled_cloudwatch_logs_exports) == toset(["postgresql", "upgrade"]) && alltrue([for g in aws_cloudwatch_log_group.database : g.kms_key_id == aws_kms_key.logs["logs"].arn && startswith(g.name, "/aws/rds/instance/iki-test-dr/")])
    error_message = "Postgres's logs should go to CloudWatch, encrypted."
  }
  assert {
    condition     = aws_db_instance.this.monitoring_interval == 30 && aws_db_instance.this.monitoring_role_arn == var.monitoring_role_arn
    error_message = "Enhanced Monitoring should be on, with the database's role."
  }
  assert {
    condition     = alltrue([for k in aws_kms_key.logs : k.enable_key_rotation])
    error_message = "Its keys should rotate."
  }
}

run "it_refuses_to_be_deleted_unless_told" {
  assert {
    condition     = aws_db_instance.this.deletion_protection
    error_message = "The replica should refuse deletion."
  }
  assert {
    condition     = aws_db_instance.this.skip_final_snapshot && aws_db_instance.this.delete_automated_backups
    error_message = "RDS takes no final snapshot of a read replica, and its own backups are a copy's."
  }
}

run "teardown_turns_deletion_protection_off" {
  variables {
    deletion_protection = false
  }
  assert {
    condition     = !aws_db_instance.this.deletion_protection
    error_message = "Turning deletion protection off should let it go."
  }
}

run "it_keeps_backups_so_promotion_is_quick" {
  assert {
    condition     = aws_db_instance.this.backup_retention_period == 7
    error_message = "It should keep backups of its own, so promoting it takes an incremental one."
  }
}

run "it_is_tagged_as_the_deployments" {
  variables {
    tags = { cost-centre = "rd-informatics" }
  }
  assert {
    condition     = aws_db_instance.this.tags["iki.ikisci.org/deployment"] == "iki-test" && aws_db_instance.this.tags["iki.ikisci.org/role"] == "database-replica" && aws_db_instance.this.tags["cost-centre"] == "rd-informatics"
    error_message = "It should carry the deployment's tag, its role, and the tags given."
  }
  assert {
    condition     = alltrue([for t in [aws_vpc.this.tags, aws_db_subnet_group.this.tags, aws_security_group.this.tags, aws_db_parameter_group.this.tags, aws_flow_log.this.tags] : t["iki.ikisci.org/deployment"] == "iki-test"])
    error_message = "Everything it makes should carry the deployment's tag."
  }
}

run "refuses_a_single_zone" {
  command = plan
  variables {
    zones = ["eu-central-1a"]
  }
  expect_failures = [var.zones]
}

run "refuses_a_source_that_isnt_a_database" {
  command = plan
  variables {
    source_arn = "iki-test"
  }
  expect_failures = [var.source_arn]
}

run "externally_administered_keys_are_read_only" {
  command = plan
  variables {
    kms_key_arns = {
      logs      = "arn:aws:kms:eu-central-1:222222222222:key/44444444-4444-4444-8444-444444444444"
      flow_logs = "arn:aws:kms:eu-central-1:222222222222:key/55555555-5555-4555-8555-555555555555"
    }
  }
  override_data {
    target = module.external_keys.data.aws_kms_key.external["logs"]
    values = {
      arn         = "arn:aws:kms:eu-central-1:222222222222:key/44444444-4444-4444-8444-444444444444"
      enabled     = true
      key_state   = "Enabled"
      key_manager = "CUSTOMER"
      key_spec    = "SYMMETRIC_DEFAULT"
      key_usage   = "ENCRYPT_DECRYPT"
    }
  }
  override_data {
    target = module.external_keys.data.aws_kms_key.external["flow_logs"]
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
    condition     = alltrue([for g in aws_cloudwatch_log_group.database : g.kms_key_id == var.kms_key_arns.logs]) && aws_cloudwatch_log_group.flow_logs.kms_key_id == var.kms_key_arns.flow_logs
    error_message = "Its logs use the supplied keys."
  }
  assert {
    condition     = length(aws_kms_key.logs) == 0 && length(aws_kms_alias.logs) == 0
    error_message = "No keys or aliases of the module's own."
  }
}

run "its_descriptions_are_plain_text_aws_accepts_anywhere" {
  # Some AWS string checks (security groups' among them) refuse an apostrophe.
  assert {
    condition = alltrue([
      for d in concat(
        [aws_db_subnet_group.this.description, aws_security_group.this.description, aws_db_parameter_group.this.description],
        [for k in aws_kms_key.logs : k.description],
      ) : !strcontains(d, "'") && !strcontains(d, "’")
    ])
    error_message = "Descriptions sent to AWS should have no apostrophe."
  }
}
