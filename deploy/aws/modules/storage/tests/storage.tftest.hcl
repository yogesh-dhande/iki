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
    defaults = { partition = "aws", dns_suffix = "amazonaws.com" }
  }
  mock_data "aws_iam_policy_document" {
    defaults = { json = "{\"Version\":\"2012-10-17\",\"Statement\":[]}" }
  }
  # The provider checks ARNs it's given, so mocked ones must look real.
  mock_resource "aws_kms_key" {
    defaults = { arn = "arn:aws:kms:eu-west-1:123456789012:key/00000000-0000-0000-0000-000000000000" }
  }
  mock_resource "aws_iam_role" {
    defaults = { arn = "arn:aws:iam::123456789012:role/iki-test-files-replication" }
  }
  mock_resource "aws_s3_bucket" {
    defaults = { arn = "arn:aws:s3:::iki-test-files-123456789012" }
  }
  # Recovering: the lost deployment's copy, in the region recovering.
  mock_data "aws_s3_bucket" {
    defaults = { id = "iki-lost-files-dr-123456789012", arn = "arn:aws:s3:::iki-lost-files-dr-123456789012" }
  }
  mock_data "aws_kms_key" {
    defaults = { arn = "arn:aws:kms:eu-west-1:123456789012:key/22222222-2222-2222-2222-222222222222" }
  }
}

mock_provider "aws" {
  alias = "dr"
  mock_data "aws_partition" {
    defaults = { partition = "aws" }
  }
  mock_data "aws_region" {
    defaults = { region = "eu-central-1" }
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
  name = "iki-test"
}

run "buckets_are_named_for_the_deployment_and_the_account" {
  assert {
    condition     = aws_s3_bucket.files[0].bucket == "iki-test-files-123456789012" && aws_s3_bucket.dr.bucket == "iki-test-files-dr-123456789012"
    error_message = "Bucket names are global: they should carry the account's ID."
  }
}

run "every_version_is_kept" {
  assert {
    condition     = one(aws_s3_bucket_versioning.files.versioning_configuration).status == "Enabled" && one(aws_s3_bucket_versioning.dr.versioning_configuration).status == "Enabled"
    error_message = "Both buckets should keep versions: a registered file pins one (ADR 0036)."
  }
}

run "files_are_encrypted_with_keys_of_their_own" {
  assert {
    condition     = one(one(aws_s3_bucket_server_side_encryption_configuration.files.rule).apply_server_side_encryption_by_default).kms_master_key_id == aws_kms_key.files[0].arn
    error_message = "Files should be encrypted with the files key."
  }
  assert {
    condition     = one(one(aws_s3_bucket_server_side_encryption_configuration.dr.rule).apply_server_side_encryption_by_default).kms_master_key_id == aws_kms_key.dr[0].arn
    error_message = "The copies should be encrypted with a key in the DR region."
  }
}

run "nothing_is_public" {
  assert {
    condition = alltrue([
      for b in [aws_s3_bucket_public_access_block.files, aws_s3_bucket_public_access_block.logs, aws_s3_bucket_public_access_block.dr] :
      b.block_public_acls && b.block_public_policy && b.ignore_public_acls && b.restrict_public_buckets
    ])
    error_message = "Every bucket should block public access entirely."
  }
  assert {
    condition = alltrue([
      for o in [aws_s3_bucket_ownership_controls.files, aws_s3_bucket_ownership_controls.logs, aws_s3_bucket_ownership_controls.dr] :
      one(o.rule).object_ownership == "BucketOwnerEnforced"
    ])
    error_message = "ACLs should be off: the bucket's owner owns every object."
  }
}

run "every_version_is_replicated_to_the_dr_region" {
  assert {
    condition     = aws_s3_bucket_replication_configuration.files.rule[0].status == "Enabled" && aws_s3_bucket_replication_configuration.files.rule[0].destination[0].bucket == aws_s3_bucket.dr.arn
    error_message = "The files bucket should replicate to the copy."
  }
  assert {
    condition     = aws_s3_bucket_replication_configuration.files.rule[0].destination[0].encryption_configuration[0].replica_kms_key_id == aws_kms_key.dr[0].arn
    error_message = "Replicas should be encrypted with the DR region's key."
  }
  assert {
    condition     = aws_s3_bucket_replication_configuration.files.rule[0].source_selection_criteria[0].sse_kms_encrypted_objects[0].status == "Enabled"
    error_message = "Files encrypted with KMS, which is all of them, should replicate."
  }
  assert {
    condition     = length(aws_s3_bucket_replication_configuration.files.rule[0].destination[0].replication_time) == 0
    error_message = "Replication Time Control costs extra: off unless asked."
  }
}

run "replication_time_control_when_asked" {
  variables {
    replication_time_control = true
  }
  assert {
    condition     = aws_s3_bucket_replication_configuration.files.rule[0].destination[0].replication_time[0].status == "Enabled"
    error_message = "replication_time_control should turn on S3 Replication Time Control."
  }
}

run "access_to_files_is_logged" {
  assert {
    condition     = aws_s3_bucket_logging.files.target_bucket == aws_s3_bucket.logs.id
    error_message = "The files bucket's access should be logged to the logs bucket."
  }
  assert {
    condition     = aws_s3_bucket_lifecycle_configuration.logs.rule[0].expiration[0].days == 365
    error_message = "Access logs should be kept a year by default."
  }
}

run "refuses_a_dr_storage_class_too_slow_to_recover_from" {
  command = plan
  variables {
    dr_storage_class = "DEEP_ARCHIVE"
  }
  expect_failures = [var.dr_storage_class]
}

run "recovering_it_takes_on_the_lost_deployments_copy_as_its_files_bucket" {
  variables {
    adopt = { bucket = "iki-lost-files-dr-123456789012", kms_key = "alias/iki-lost-files-dr" }
  }
  assert {
    condition     = length(aws_s3_bucket.files) == 0 && length(aws_kms_key.files) == 0
    error_message = "Recovering, it shouldn't make a files bucket or key: the copy already holds every file."
  }
  assert {
    condition     = output.bucket == "iki-lost-files-dr-123456789012" && output.bucket_arn == "arn:aws:s3:::iki-lost-files-dr-123456789012" && output.kms_key_arn == data.aws_kms_key.adopted[0].arn
    error_message = "Iki and the pods' roles should be given the copy and its key."
  }
  assert {
    condition = alltrue([
      for b in [aws_s3_bucket_versioning.files.bucket, aws_s3_bucket_server_side_encryption_configuration.files.bucket, aws_s3_bucket_public_access_block.files.bucket, aws_s3_bucket_ownership_controls.files.bucket, aws_s3_bucket_policy.files.bucket, aws_s3_bucket_logging.files.bucket, aws_s3_bucket_replication_configuration.files.bucket, aws_s3_bucket_lifecycle_configuration.files.bucket] :
      b == "iki-lost-files-dr-123456789012"
    ])
    error_message = "The copy should get every setting a files bucket has: versions, encryption, TLS only, no public access, logging, and its own copy elsewhere."
  }
  assert {
    condition     = one(one(aws_s3_bucket_server_side_encryption_configuration.files.rule).apply_server_side_encryption_by_default).kms_master_key_id == data.aws_kms_key.adopted[0].arn
    error_message = "New files should be encrypted with the key the copy's files already are."
  }
  assert {
    condition     = aws_s3_bucket_replication_configuration.files.rule[0].destination[0].bucket == aws_s3_bucket.dr.arn
    error_message = "The recovered deployment's files should be copied to its own DR region."
  }
}

run "the_file_bucket_expires_only_staged_uploads" {
  variables {
    prefix = "/prod/"
  }
  assert {
    condition     = toset([for r in aws_s3_bucket_lifecycle_configuration.files.rule : r.id if r.status == "Enabled"]) == toset(["iki-uploads", "abort-incomplete-multipart-uploads"])
    error_message = "OpenTofu should install staged upload cleanup and abort incomplete transfers."
  }
  assert {
    condition     = [for r in aws_s3_bucket_lifecycle_configuration.files.rule : one(r.filter).prefix if length(r.expiration) != 0] == ["prod/uploads/"]
    error_message = "Completed objects can expire only under the deployment's uploads prefix."
  }
  assert {
    condition     = alltrue([for r in aws_s3_bucket_lifecycle_configuration.files.rule : length(r.noncurrent_version_expiration) == 0])
    error_message = "The lifecycle configuration must not permanently delete any object versions."
  }
  assert {
    condition = [for r in aws_s3_bucket_lifecycle_configuration.files.rule :
      one(r.expiration).days == 2 && one(r.abort_incomplete_multipart_upload).days_after_initiation == 2 if r.id == "iki-uploads"
    ] == [true]
    error_message = "Staged objects and abandoned staging uploads expire after two days."
  }
  assert {
    condition = [for r in aws_s3_bucket_lifecycle_configuration.files.rule :
      one(r.abort_incomplete_multipart_upload).days_after_initiation == 7 && length(r.filter) == 1 && length(r.expiration) == 0 if r.id == "abort-incomplete-multipart-uploads"
    ] == [true]
    error_message = "The bucket-wide seven-day rule must abort incomplete transfers only."
  }
}

run "replication_metrics_do_not_require_time_control" {
  variables {
    replication_metrics = true
  }
  assert {
    condition     = aws_s3_bucket_replication_configuration.files.rule[0].destination[0].metrics[0].status == "Enabled"
    error_message = "The backup collector needs S3 to publish replication latency."
  }
  assert {
    condition     = length(aws_s3_bucket_replication_configuration.files.rule[0].destination[0].replication_time) == 0
    error_message = "Publishing metrics should not enable the RTC SLA."
  }
  assert {
    condition     = length(aws_s3_bucket_replication_configuration.files.rule[0].destination[0].metrics[0].event_threshold) == 0
    error_message = "S3 refuses metrics with an event threshold unless Replication Time Control is on."
  }
}

run "time_control_measures_replication_against_its_fifteen_minutes" {
  variables {
    replication_time_control = true
  }
  assert {
    condition     = aws_s3_bucket_replication_configuration.files.rule[0].destination[0].metrics[0].event_threshold[0].minutes == 15
    error_message = "With RTC on, replication metrics report objects past its 15 minutes."
  }
}


run "externally_administered_keys_are_read_only" {
  command = plan
  variables {
    kms_key_arns = {
      files   = "arn:aws:kms:eu-west-1:222222222222:key/11111111-1111-4111-8111-111111111111"
      replica = "arn:aws:kms:eu-central-1:222222222222:key/22222222-2222-4222-8222-222222222222"
    }
    historical_file_key_arns = ["arn:aws:kms:eu-west-1:222222222222:key/33333333-3333-4333-8333-333333333333"]
  }
  override_data {
    target = module.external_files_keys.data.aws_kms_key.external["files"]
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
    target = module.external_replica_key.data.aws_kms_key.external["replica"]
    values = {
      arn         = "arn:aws:kms:eu-central-1:222222222222:key/22222222-2222-4222-8222-222222222222"
      enabled     = true
      key_state   = "Enabled"
      key_manager = "CUSTOMER"
      key_spec    = "SYMMETRIC_DEFAULT"
      key_usage   = "ENCRYPT_DECRYPT"
    }
  }
  override_data {
    target = module.external_files_keys.data.aws_kms_key.external["arn:aws:kms:eu-west-1:222222222222:key/33333333-3333-4333-8333-333333333333"]
    values = {
      arn         = "arn:aws:kms:eu-west-1:222222222222:key/33333333-3333-4333-8333-333333333333"
      enabled     = true
      key_state   = "Enabled"
      key_manager = "CUSTOMER"
      key_spec    = "SYMMETRIC_DEFAULT"
      key_usage   = "ENCRYPT_DECRYPT"
    }
  }
  assert {
    condition     = one(one(aws_s3_bucket_server_side_encryption_configuration.files.rule).apply_server_side_encryption_by_default).kms_master_key_id == var.kms_key_arns.files
    error_message = "Current writes use the supplied primary key."
  }
  assert {
    condition     = one(one(aws_s3_bucket_server_side_encryption_configuration.dr.rule).apply_server_side_encryption_by_default).kms_master_key_id == var.kms_key_arns.replica && aws_s3_bucket_replication_configuration.files.rule[0].destination[0].encryption_configuration[0].replica_kms_key_id == var.kms_key_arns.replica
    error_message = "Replica copies and writes use the supplied remote key."
  }
  assert {
    condition     = one([for s in data.aws_iam_policy_document.replication.statement : s.resources if s.sid == "Decrypt"]) == setunion(toset([var.kms_key_arns.files]), var.historical_file_key_arns)
    error_message = "Replication may decrypt new and retained versions with their original keys."
  }
  assert {
    condition     = one([for s in data.aws_iam_policy_document.replication.statement : s.resources if s.sid == "Encrypt"]) == toset([var.kms_key_arns.replica])
    error_message = "Replication can write using only the supplied remote key."
  }
  assert {
    condition     = one(flatten([for s in data.aws_iam_policy_document.replication.statement : [for c in s.condition : c.values if c.variable == "kms:ViaService"] if s.sid == "Encrypt"])) == "s3.eu-central-1.amazonaws.com"
    error_message = "Only S3 in the replica Region may use the remote key."
  }
  assert {
    condition = one([
      for s in data.aws_iam_policy_document.replication.statement : toset(s.actions) if s.sid == "Encrypt"
    ]) == toset(["kms:Encrypt", "kms:GenerateDataKey", "kms:Decrypt"])
    error_message = "S3 needs decrypt permission to check the replica bucket key's integrity."
  }
  assert {
    condition     = length(aws_kms_key.files) == 0 && length(aws_kms_alias.files) == 0 && length(aws_kms_key.dr) == 0 && length(aws_kms_alias.dr) == 0
    error_message = "No storage keys or aliases will enter state or be destroyed."
  }
}

run "application_windows_are_locked" {
  assert {
    condition     = aws_s3_bucket.audit.object_lock_enabled && !aws_s3_bucket.audit.force_destroy && one(aws_s3_bucket_versioning.audit.versioning_configuration).status == "Enabled" && one(one(one(aws_s3_bucket_object_lock_configuration.audit).rule).default_retention).mode == "COMPLIANCE" && one(one(one(aws_s3_bucket_object_lock_configuration.audit).rule).default_retention).days == 365
    error_message = "Lock every version for a year by default."
  }
  assert {
    condition     = aws_s3_bucket_public_access_block.audit.block_public_policy && one(one(aws_s3_bucket_server_side_encryption_configuration.audit.rule).apply_server_side_encryption_by_default).kms_master_key_id == aws_kms_key.audit.arn
    error_message = "The archive must be private and use its own KMS key."
  }
}
run "disposable_rehearsal" {
  variables {
    audit_archive = { locked = false, days = 1 }
  }
  assert {
    condition     = !aws_s3_bucket.audit.object_lock_enabled && aws_s3_bucket.audit.force_destroy && length(aws_s3_bucket_object_lock_configuration.audit) == 0
    error_message = "A rehearsal must be able to clean up its archive."
  }
}
