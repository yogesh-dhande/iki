mock_provider "aws" {
  mock_data "aws_region" {
    defaults = { region = "eu-west-1" }
  }
  mock_data "aws_partition" {
    defaults = { partition = "aws" }
  }
  mock_data "aws_kms_key" {
    defaults = {
      arn         = "arn:aws:kms:eu-west-1:111111111111:key/11111111-1111-4111-8111-111111111111"
      enabled     = true
      key_state   = "Enabled"
      key_manager = "CUSTOMER"
      key_spec    = "SYMMETRIC_DEFAULT"
      key_usage   = "ENCRYPT_DECRYPT"
    }
  }
}

variables {
  keys = { logs = "arn:aws:kms:eu-west-1:111111111111:key/11111111-1111-4111-8111-111111111111" }
}

run "valid_symmetric_key" {
  command = plan
  assert {
    condition     = output.arns["logs"] == var.keys["logs"]
    error_message = "The caller must receive the exact checked ARN."
  }
}

run "aliases_are_not_key_identities" {
  command = plan
  variables {
    keys = { logs = "arn:aws:kms:eu-west-1:111111111111:alias/logs" }
  }
  expect_failures = [var.keys]
}

run "wrong_region_is_refused" {
  command = plan
  variables {
    keys = { logs = "arn:aws:kms:eu-west-2:111111111111:key/11111111-1111-4111-8111-111111111111" }
  }
  expect_failures = [data.aws_kms_key.external]
}

run "pending_deletion_is_refused" {
  command = plan
  override_data {
    target = data.aws_kms_key.external["logs"]
    values = { enabled = false, key_state = "PendingDeletion" }
  }
  expect_failures = [data.aws_kms_key.external]
}
