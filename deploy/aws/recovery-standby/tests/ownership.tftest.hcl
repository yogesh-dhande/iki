mock_provider "aws" {
  mock_resource "aws_iam_role" {
    defaults = { arn = "arn:aws:iam::222222222222:role/example-backup" }
  }
  mock_resource "aws_db_instance" {
    defaults = { arn = "arn:aws:rds:us-west-2:222222222222:db:example-standby" }
  }
  mock_data "aws_partition" {
    defaults = { partition = "aws" }
  }
  mock_data "aws_iam_policy_document" {
    defaults = { json = "{\"Version\":\"2012-10-17\",\"Statement\":[]}" }
  }
}
variables {
  deployment          = "example"
  region              = "us-west-2"
  recovery_account_id = "222222222222"
  authority_bucket    = "example-recovery-authority"
  kms_key_arn         = "arn:aws:kms:us-west-2:222222222222:key/22222222-2222-4222-8222-222222222222"
  publisher = {
    account_id       = "111111111111"
    region           = "us-east-1"
    vpc_id           = "vpc-11111111111111111"
    database_cidrs   = ["10.10.1.0/24"]
    authority_reader = "arn:aws:iam::111111111111:role/example-observer"
  }
  network = {
    cidr                  = "10.20.0.0/16"
    subnets               = { us-west-2a = "10.20.1.0/24", us-west-2b = "10.20.2.0/24" }
    admin_security_groups = ["sg-22222222222222222"]
    flow_logs_bucket_arn  = "arn:aws:s3:::example-recovery-flow-logs"
  }
  database = {
    major             = "18"
    class             = "db.r7g.large"
    snapshot          = "arn:aws:rds:us-west-2:222222222222:snapshot:example-seed"
    storage_limit_gib = 1024
  }
}
run "private_recovery_owned_copy" {
  command = plan
  assert {
    condition     = !aws_db_instance.standby.publicly_accessible && aws_db_instance.standby.storage_encrypted && aws_db_instance.standby.deletion_protection
    error_message = "The standby must be private, encrypted, and protected against unintended deletion."
  }
  assert {
    condition = (
      aws_db_instance.standby.parameter_group_name == aws_db_parameter_group.standby.name &&
      alltrue([
        for name in ["log_parameter_max_length", "log_parameter_max_length_on_error"] :
        one([for p in aws_db_parameter_group.standby.parameter : p.value if p.name == name]) == "0"
      ])
    )
    error_message = "The recovery-owned subscriber parameter group must suppress bind parameter values in normal and error logs."
  }
  assert {
    condition = alltrue([
      for name, value in {
        log_error_verbosity        = "terse"
        log_min_error_statement    = "panic"
        log_min_duration_statement = "-1"
      } : one([for p in aws_db_parameter_group.standby.parameter : p.value if p.name == name]) == value
    ])
    error_message = "The standby's server log must keep record values out, as its publisher's does (ADR 0395)."
  }
  assert {
    condition     = aws_db_instance.standby.performance_insights_enabled && aws_db_instance.standby.performance_insights_retention_period == 7 && aws_db_instance.standby.performance_insights_kms_key_id == var.kms_key_arn
    error_message = "The standby's Performance Insights should keep 7 days of statement text under the recovery key, as its publisher's does (ADR 0395)."
  }
  assert {
    condition     = aws_backup_vault_lock_configuration.standby.changeable_for_days == 3 && aws_backup_vault_lock_configuration.standby.min_retention_days == var.window_days
    error_message = "The recovery vault must enforce compliance retention."
  }
  assert {
    condition = (
      output.publisher_ca_bundle.url == "https://truststore.pki.rds.amazonaws.com/global/global-bundle.pem" &&
      can(regex("^[0-9a-f]{64}$", output.publisher_ca_bundle.sha256))
    )
    error_message = "The recovery root must publish the upstream RDS trust artifact and pin its digest."
  }
  assert {
    condition     = one([for statement in data.aws_iam_policy_document.authority.statement : statement.actions if statement.sid == "ReadOnlyAuthorityRecord"]) == toset(["s3:GetObject"])
    error_message = "The publisher can read only its recovery authority object."
  }
}
run "publisher_secret_and_egress_are_recovery_owned" {
  command = plan
  variables {
    database = {
      major             = "18"
      class             = "db.r7g.large"
      snapshot          = "arn:aws:rds:us-west-2:222222222222:snapshot:example-seed"
      storage_limit_gib = 1024
      publisher_egress  = true
    }
  }
  assert {
    condition = (
      aws_secretsmanager_secret.publisher.kms_key_id == var.kms_key_arn &&
      toset(keys(aws_vpc_security_group_egress_rule.publisher)) == toset(var.publisher.database_cidrs) &&
      alltrue([for rule in aws_vpc_security_group_egress_rule.publisher : rule.from_port == 5432 && rule.to_port == 5432])
    )
    error_message = "The recovery key must encrypt the publisher secret and egress must reach only the approved publisher subnets over PostgreSQL."
  }
}

run "reject_the_publishers_snapshot" {
  command = plan
  variables {
    database = {
      major             = "18"
      class             = "db.r7g.large"
      snapshot          = "arn:aws:rds:us-west-2:111111111111:snapshot:example-seed"
      storage_limit_gib = 1024
    }
  }
  expect_failures = [aws_db_instance.standby]
}
run "promoted_database_drops_publisher_egress" {
  command = plan
  variables {
    database = {
      major             = "18"
      class             = "db.r7g.large"
      snapshot          = "arn:aws:rds:us-west-2:222222222222:snapshot:example-seed"
      storage_limit_gib = 1024
      serving           = true
    }
  }
  assert {
    condition     = length(aws_vpc_security_group_egress_rule.publisher) == 0 && aws_db_instance.standby.multi_az
    error_message = "A promoted database must use HA and drop publisher egress."
  }
}
