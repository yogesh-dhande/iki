# Recovering from a lost region (docs/disaster-recovery.md), in a file of its own: runs in
# a file share their state, and a deployment made new can't later become a recovery.

mock_provider "aws" {
  mock_data "aws_ssm_parameter" {
    defaults = { insecure_value = "1.70.0-01234567" }
  }
  mock_data "aws_ami" {
    defaults = {
      block_device_mappings = [
        { device_name = "/dev/xvda", ebs = { volume_size = "4" }, no_device = "", virtual_name = "" },
        { device_name = "/dev/xvdb", ebs = { volume_size = "16" }, no_device = "", virtual_name = "" },
      ]
    }
  }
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
  mock_resource "aws_kms_key" {
    defaults = { arn = "arn:aws:kms:eu-west-1:123456789012:key/00000000-0000-0000-0000-000000000000" }
  }
  mock_resource "aws_iam_role" {
    defaults = { arn = "arn:aws:iam::123456789012:role/iki-test" }
  }
  mock_resource "aws_iam_policy" {
    defaults = { arn = "arn:aws:iam::123456789012:policy/iki-test" }
  }
  mock_resource "aws_eks_cluster" {
    defaults = {
      arn                   = "arn:aws:eks:eu-west-1:123456789012:cluster/iki-test"
      certificate_authority = [{ data = "LS0tLS1CRUdJTg==" }]
    }
  }
  mock_resource "aws_launch_template" {
    defaults = { id = "lt-0123456789abcdef0", latest_version = 1 }
  }
  mock_resource "aws_s3_bucket" {
    defaults = { arn = "arn:aws:s3:::iki-test-files-123456789012" }
  }
  mock_resource "aws_cloudwatch_log_group" {
    defaults = { arn = "arn:aws:logs:eu-west-1:123456789012:log-group:iki-test" }
  }
  mock_resource "aws_secretsmanager_secret" {
    defaults = { arn = "arn:aws:secretsmanager:eu-west-1:123456789012:secret:iki-test/x-AbCdEf" }
  }
  mock_resource "aws_db_instance" {
    defaults = { arn = "arn:aws:rds:eu-west-1:123456789012:db:iki-test" }
  }
  # Recovering: the lost deployment's copy of the files, here.
  mock_data "aws_s3_bucket" {
    defaults = { id = "iki-lost-files-dr-123456789012", arn = "arn:aws:s3:::iki-lost-files-dr-123456789012" }
  }
  mock_data "aws_kms_key" {
    # The provider validates the key ARN even with mocked reads.
    defaults = {
      arn         = "arn:aws:kms:eu-west-1:123456789012:key/22222222-2222-4222-8222-222222222222"
      enabled     = true
      key_state   = "Enabled"
      key_manager = "CUSTOMER"
      key_spec    = "SYMMETRIC_DEFAULT"
      key_usage   = "ENCRYPT_DECRYPT"
    }
  }
}

mock_provider "aws" {
  alias = "dr"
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
  mock_resource "aws_kms_key" {
    defaults = { arn = "arn:aws:kms:eu-central-1:123456789012:key/11111111-1111-1111-1111-111111111111" }
  }
  mock_resource "aws_s3_bucket" {
    defaults = { arn = "arn:aws:s3:::iki-test-files-dr-123456789012" }
  }
}

variables {
  name                 = "iki-test"
  region               = "eu-west-1"
  dr_region            = "eu-central-1"
  zones                = ["eu-west-1a", "eu-west-1b", "eu-west-1c"]
  kubernetes_version   = "1.37"
  admin_principal_arns = ["arn:aws:iam::123456789012:role/platform"]
  state_kms_key_arn    = "arn:aws:kms:eu-west-1:123456789012:key/state"
  public_host          = "iki.example.com"
  certificate_arn      = "arn:aws:acm:eu-west-1:123456789012:certificate/abc"
}

# Subnets' IDs are mocked, so pin them: the chart's values are then known exactly.
override_resource {
  target = module.network.aws_subnet.public
  values = { id = "subnet-0000000000public" }
}

override_resource {
  target = module.network.aws_subnet.private
  values = { id = "subnet-000000000private" }
}

override_resource {
  target = module.storage.aws_s3_bucket.files
  values = { id = "iki-test-files-123456789012", arn = "arn:aws:s3:::iki-test-files-123456789012" }
}

run "attach_the_recovery_owned_database_and_adopt_the_files" {
  command = apply
  variables {
    recovery = {
      name                = "iki-lost"
      source_files_bucket = "iki-lost-files-111111111111"
      files_bucket        = "iki-lost-files-dr-123456789012"
      files_key_arn       = "arn:aws:kms:eu-west-1:123456789012:key/22222222-2222-4222-8222-222222222222"
      database = {
        identifier          = "iki-lost-standby"
        arn                 = "arn:aws:rds:eu-west-1:123456789012:db:iki-lost-standby"
        address             = "iki-lost-standby.internal.example.com"
        security_group_id   = "sg-00000000000000000"
        master_user_arn     = "arn:aws:rds-db:eu-west-1:123456789012:dbuser:db-standby/iki_admin"
        parameter_group_arn = "arn:aws:rds:eu-west-1:123456789012:pg:iki-lost-standby"
        cidrs               = ["10.91.0.0/24"]
      }
    }
  }
  assert {
    condition     = length(module.database) == 0 && output.database_address == var.recovery.database.address
    error_message = "Attach the serving recovery database without making another database."
  }
  assert {
    condition     = yamldecode(output.helm_values).backupHealth.database == var.recovery.database.identifier && yamldecode(output.helm_values).networkPolicy.egress.database.to[0].ipBlock.cidr == "10.91.0.0/24"
    error_message = "The backup collector and private network policy use the recovery database."
  }
  assert {
    condition     = yamldecode(output.helm_values).files.bucketAliases["iki-lost-files-111111111111"] == "iki-lost-files-dr-123456789012"
    error_message = "Read records naming the lost source bucket from the adopted files."
  }
  assert {
    condition     = module.storage.kms_key_arn == var.recovery.files_key_arn
    error_message = "The adopted files keep using their existing recovery-owned encryption key."
  }
}

run "refuses_a_database_outside_the_recovery_account" {
  command = plan
  variables {
    recovery = {
      name                = "iki-lost"
      source_files_bucket = "iki-lost-files-111111111111"
      files_bucket        = "iki-lost-files-dr-123456789012"
      files_key_arn       = "arn:aws:kms:eu-west-1:123456789012:key/22222222-2222-4222-8222-222222222222"
      database = {
        identifier          = "iki-lost-standby"
        arn                 = "arn:aws:rds:eu-west-1:111111111111:db:iki-lost-standby"
        address             = "iki-lost-standby.internal.example.com"
        security_group_id   = "sg-00000000000000000"
        master_user_arn     = "arn:aws:rds-db:eu-west-1:123456789012:dbuser:db-standby/iki_admin"
        parameter_group_arn = "arn:aws:rds:eu-west-1:123456789012:pg:iki-lost-standby"
        cidrs               = ["10.91.0.0/24"]
      }
    }
  }
  expect_failures = [var.recovery]
}
