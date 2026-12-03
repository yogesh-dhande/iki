mock_provider "aws" {
  mock_data "aws_region" {
    defaults = { region = "eu-west-2" }
  }
  mock_data "aws_partition" {
    defaults = { partition = "aws", dns_suffix = "amazonaws.com" }
  }
  mock_data "aws_iam_policy_document" {
    defaults = { json = "{\"Version\":\"2012-10-17\",\"Statement\":[]}" }
  }
  mock_resource "aws_kms_key" {
    defaults = { arn = "arn:aws:kms:eu-west-2:222222222222:key/22222222-2222-2222-2222-222222222222" }
  }
  mock_resource "aws_backup_vault" {
    defaults = { arn = "arn:aws:backup:eu-west-2:222222222222:backup-vault:iki-test-recovery" }
  }
}
variables {
  deployment          = "iki-test"
  region              = "eu-west-2"
  source_account_id   = "111111111111"
  recovery_account_id = "222222222222"
  window_days         = 35
}

run "owned_by_a_different_account" {
  command = plan
  assert {
    condition     = one(one(aws_s3_bucket_object_lock_configuration.files.rule).default_retention).mode == "COMPLIANCE"
    error_message = "Use compliance mode, where the object retention cannot be shortened."
  }
  assert {
    condition     = one(one(aws_s3_bucket_object_lock_configuration.files.rule).default_retention).days == var.window_days && aws_backup_vault_lock_configuration.database.min_retention_days == var.window_days
    error_message = "The file object lock and the vault must cover the same window."
  }
  assert {
    condition     = aws_backup_vault_lock_configuration.database.changeable_for_days == 3
    error_message = "The vault requires compliance mode, including the required cooling-off period."
  }
  assert {
    condition     = one([for s in data.aws_iam_policy_document.files.statement : s.actions if s.sid == "ReceiveVersions"]) == toset(["s3:ReplicateObject"])
    error_message = "Only replication writes may be granted to the source."
  }
  assert {
    condition     = one([for s in data.aws_iam_policy_document.files.statement : s.not_actions if s.sid == "SourceHasNoOtherAccess"]) == toset(["s3:ReplicateObject"])
    error_message = "The source is expressly denied every other bucket or object operation."
  }
}
run "reject_source_account_even_with_another_bucket" {
  command = plan
  variables {
    recovery_account_id = "111111111111"
  }
  expect_failures = [var.recovery_account_id]
}
run "reject_a_short_window" {
  command = plan
  variables {
    window_days = 5
  }
  expect_failures = [var.window_days]
}


run "externally_administered_keys_are_read_only" {
  command = plan
  variables {
    kms_key_arns = {
      files = "arn:aws:kms:eu-west-2:222222222222:key/11111111-1111-4111-8111-111111111111"
      vault = "arn:aws:kms:eu-west-2:222222222222:key/22222222-2222-4222-8222-222222222222"
    }
  }
  override_data {
    target = module.external_keys.data.aws_kms_key.external["files"]
    values = {
      arn         = "arn:aws:kms:eu-west-2:222222222222:key/11111111-1111-4111-8111-111111111111"
      enabled     = true
      key_state   = "Enabled"
      key_manager = "CUSTOMER"
      key_spec    = "SYMMETRIC_DEFAULT"
      key_usage   = "ENCRYPT_DECRYPT"
    }
  }
  override_data {
    target = module.external_keys.data.aws_kms_key.external["vault"]
    values = {
      arn         = "arn:aws:kms:eu-west-2:222222222222:key/22222222-2222-4222-8222-222222222222"
      enabled     = true
      key_state   = "Enabled"
      key_manager = "CUSTOMER"
      key_spec    = "SYMMETRIC_DEFAULT"
      key_usage   = "ENCRYPT_DECRYPT"
    }
  }
  assert {
    condition     = one(one(aws_s3_bucket_server_side_encryption_configuration.files.rule).apply_server_side_encryption_by_default).kms_master_key_id == var.kms_key_arns.files && aws_backup_vault.database.kms_key_arn == var.kms_key_arns.vault
    error_message = "The locked copies use the recovery administrator’s supplied keys."
  }
  assert {
    condition     = output.source_configuration.bucket_key_arn == var.kms_key_arns.files && output.source_configuration.vault_key_arn == var.kms_key_arns.vault
    error_message = "The source-copy interface exposes the same key ARNs."
  }
  assert {
    condition     = length(aws_kms_key.files) == 0 && length(aws_kms_key.database) == 0
    error_message = "No recovery keys will enter state or be destroyed."
  }
}
