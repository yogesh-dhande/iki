# The files bucket (ADR 0036, 0097): versioned, encrypted with a key of its own, private,
# TLS only, its access logged, and every version replicated to the DR region. Iki never
# overwrites what it stores. OpenTofu expires staged uploads only; durable
# versions have no lifecycle expiry in either region. Iki sets its own CORS.

data "aws_region" "here" {}

data "aws_caller_identity" "here" {}

data "aws_partition" "here" {}

data "aws_region" "dr" {
  provider = aws.dr
}

locals {
  account   = data.aws_caller_identity.here.account_id
  partition = data.aws_partition.here.partition
  region    = data.aws_region.here.region
  root      = "arn:${local.partition}:iam::${local.account}:root"
  tags      = merge(var.tags, { "iki.ikisci.org/deployment" = var.name })
  files     = "${var.name}-files-${local.account}"
  logs      = "${var.name}-s3-logs-${local.account}"
  dr        = "${var.name}-files-dr-${local.account}"
  # The files bucket and its key: made here, or adopted when recovering (var.adopt). Its
  # settings name the bucket by the same condition, written out: Checkov follows that to
  # the bucket it checks, not a local.
  adopted    = var.adopt != null
  bucket     = local.adopted ? data.aws_s3_bucket.adopted[0].id : aws_s3_bucket.files[0].id
  bucket_arn = local.adopted ? data.aws_s3_bucket.adopted[0].arn : aws_s3_bucket.files[0].arn
  kms_key_arn = local.adopted ? data.aws_kms_key.adopted[0].arn : (
    var.kms_key_arns.files == null ? aws_kms_key.files[0].arn : module.external_files_keys.arns["files"]
  )
  replica_key_arn     = var.kms_key_arns.replica == null ? aws_kms_key.dr[0].arn : module.external_replica_key.arns["replica"]
  historical_key_arns = [for arn in var.historical_file_key_arns : module.external_files_keys.arns[arn]]
}

module "external_files_keys" {
  source = "../key-reference"
  keys = merge(
    { files = var.kms_key_arns.files },
    { for arn in var.historical_file_key_arns : arn => arn },
  )
}

module "external_replica_key" {
  source    = "../key-reference"
  providers = { aws = aws.dr }
  keys      = { replica = var.kms_key_arns.replica }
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

resource "aws_kms_key" "files" {
  count                   = local.adopted || var.kms_key_arns.files != null ? 0 : 1
  description             = "${var.name}: files"
  enable_key_rotation     = true
  deletion_window_in_days = 30
  policy                  = data.aws_iam_policy_document.account_key.json
  tags                    = local.tags
}

resource "aws_kms_alias" "files" {
  count         = local.adopted || var.kms_key_arns.files != null ? 0 : 1
  name          = "alias/${var.name}-files"
  target_key_id = aws_kms_key.files[0].key_id
}

# Recovering: the lost deployment's copy, which this deployment's state didn't make. Its
# versioning, encryption, public access, ownership, policy, logging and replication are
# settings on it, and this state owns them from now on, as for a bucket it made.
data "aws_s3_bucket" "adopted" {
  count  = local.adopted ? 1 : 0
  bucket = var.adopt.bucket
}

data "aws_kms_key" "adopted" {
  count  = local.adopted ? 1 : 0
  key_id = var.adopt.kms_key
}

# --- The files bucket --------------------------------------------------------------------

resource "aws_s3_bucket" "files" {
  #checkov:skip=CKV2_AWS_62:Iki learns of uploads through its own API, not S3 events.
  count  = local.adopted ? 0 : 1
  bucket = local.files
  tags   = local.tags
}

resource "aws_s3_bucket_versioning" "files" {
  bucket = local.adopted ? data.aws_s3_bucket.adopted[0].id : aws_s3_bucket.files[0].id
  versioning_configuration {
    status = "Enabled"
  }
}

resource "aws_s3_bucket_lifecycle_configuration" "files" {
  bucket     = local.adopted ? data.aws_s3_bucket.adopted[0].id : aws_s3_bucket.files[0].id
  depends_on = [aws_s3_bucket_versioning.files]

  rule {
    id     = "iki-uploads"
    status = "Enabled"
    filter {
      prefix = "${join("/", compact([trim(var.prefix, "/"), "uploads"]))}/"
    }
    abort_incomplete_multipart_upload {
      days_after_initiation = 2
    }
    expiration {
      days = 2
    }
  }

  # Server-side copies of large files also use multipart uploads. Abort only
  # unfinished transfers, leaving every completed version outside uploads/ intact.
  rule {
    id     = "abort-incomplete-multipart-uploads"
    status = "Enabled"
    filter {}
    abort_incomplete_multipart_upload {
      days_after_initiation = 7
    }
  }
}

resource "aws_s3_bucket_server_side_encryption_configuration" "files" {
  bucket = local.adopted ? data.aws_s3_bucket.adopted[0].id : aws_s3_bucket.files[0].id
  rule {
    apply_server_side_encryption_by_default {
      sse_algorithm     = "aws:kms"
      kms_master_key_id = local.kms_key_arn
    }
    # One data key per bucket rather than per object: far fewer KMS calls.
    bucket_key_enabled = true
  }
}

resource "aws_s3_bucket_public_access_block" "files" {
  bucket                  = local.adopted ? data.aws_s3_bucket.adopted[0].id : aws_s3_bucket.files[0].id
  block_public_acls       = true
  block_public_policy     = true
  ignore_public_acls      = true
  restrict_public_buckets = true
}

resource "aws_s3_bucket_ownership_controls" "files" {
  bucket = local.adopted ? data.aws_s3_bucket.adopted[0].id : aws_s3_bucket.files[0].id
  rule {
    object_ownership = "BucketOwnerEnforced"
  }
}

data "aws_iam_policy_document" "tls_only" {
  for_each = { files = local.bucket_arn, logs = aws_s3_bucket.logs.arn, audit = aws_s3_bucket.audit.arn }
  statement {
    sid       = "DenyWithoutTLS"
    effect    = "Deny"
    actions   = ["s3:*"]
    resources = [each.value, "${each.value}/*"]
    principals {
      type        = "*"
      identifiers = ["*"]
    }
    condition {
      test     = "Bool"
      variable = "aws:SecureTransport"
      values   = ["false"]
    }
  }
  statement {
    sid       = "DenyOldTLS"
    effect    = "Deny"
    actions   = ["s3:*"]
    resources = [each.value, "${each.value}/*"]
    principals {
      type        = "*"
      identifiers = ["*"]
    }
    condition {
      test     = "NumericLessThan"
      variable = "s3:TlsVersion"
      values   = ["1.2"]
    }
  }
}

resource "aws_s3_bucket_policy" "files" {
  bucket     = local.adopted ? data.aws_s3_bucket.adopted[0].id : aws_s3_bucket.files[0].id
  policy     = data.aws_iam_policy_document.tls_only["files"].json
  depends_on = [aws_s3_bucket_public_access_block.files]
}

resource "aws_s3_bucket_logging" "files" {
  bucket        = local.adopted ? data.aws_s3_bucket.adopted[0].id : aws_s3_bucket.files[0].id
  target_bucket = aws_s3_bucket.logs.id
  target_prefix = "files/"
  target_object_key_format {
    partitioned_prefix {
      partition_date_source = "EventTime"
    }
  }
}

# --- Its access logs ---------------------------------------------------------------------

resource "aws_s3_bucket" "logs" {
  #checkov:skip=CKV_AWS_18:This is where access logs go; logging its own access would loop.
  #checkov:skip=CKV_AWS_144:Access logs are kept here only; the files they describe are replicated.
  #checkov:skip=CKV2_AWS_62:Nothing acts on new log files.
  #checkov:skip=CKV_AWS_145:S3 delivers access logs only to buckets encrypted with S3-managed keys (SSE-S3).
  bucket = local.logs
  tags   = local.tags
}

resource "aws_s3_bucket_versioning" "logs" {
  bucket = aws_s3_bucket.logs.id
  versioning_configuration {
    status = "Enabled"
  }
}

resource "aws_s3_bucket_server_side_encryption_configuration" "logs" {
  bucket = aws_s3_bucket.logs.id
  rule {
    apply_server_side_encryption_by_default {
      sse_algorithm = "AES256"
    }
  }
}

resource "aws_s3_bucket_public_access_block" "logs" {
  bucket                  = aws_s3_bucket.logs.id
  block_public_acls       = true
  block_public_policy     = true
  ignore_public_acls      = true
  restrict_public_buckets = true
}

resource "aws_s3_bucket_ownership_controls" "logs" {
  bucket = aws_s3_bucket.logs.id
  rule {
    object_ownership = "BucketOwnerEnforced"
  }
}

data "aws_iam_policy_document" "logs" {
  source_policy_documents = [data.aws_iam_policy_document.tls_only["logs"].json]
  statement {
    sid       = "S3DeliversAccessLogs"
    actions   = ["s3:PutObject"]
    resources = ["${aws_s3_bucket.logs.arn}/files/*", "${aws_s3_bucket.logs.arn}/audit/*"]
    principals {
      type        = "Service"
      identifiers = ["logging.s3.amazonaws.com"]
    }
    condition {
      test     = "ArnLike"
      variable = "aws:SourceArn"
      values   = [local.bucket_arn, aws_s3_bucket.audit.arn]
    }
    condition {
      test     = "StringEquals"
      variable = "aws:SourceAccount"
      values   = [local.account]
    }
  }
}

resource "aws_s3_bucket_policy" "logs" {
  bucket     = aws_s3_bucket.logs.id
  policy     = data.aws_iam_policy_document.logs.json
  depends_on = [aws_s3_bucket_public_access_block.logs]
}

resource "aws_s3_bucket_lifecycle_configuration" "logs" {
  bucket = aws_s3_bucket.logs.id
  rule {
    id     = "expire"
    status = "Enabled"
    filter {}
    expiration {
      days = var.access_log_retention_days
    }
    noncurrent_version_expiration {
      noncurrent_days = 30
    }
    abort_incomplete_multipart_upload {
      days_after_initiation = 7
    }
  }
}

# --- The copy in the DR region -----------------------------------------------------------

data "aws_iam_policy_document" "dr_key" {
  #checkov:skip=CKV_AWS_109:A key policy's "*" is the key itself; this is AWS's default statement, which hands the key's control to the account's IAM.
  #checkov:skip=CKV_AWS_111:As above: the account's IAM policies decide who may write with it.
  #checkov:skip=CKV_AWS_356:As above: in a key policy, "*" can only mean this key.
  provider = aws.dr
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

moved {
  from = aws_kms_key.dr
  to   = aws_kms_key.dr[0]
}

resource "aws_kms_key" "dr" {
  count                   = var.kms_key_arns.replica == null ? 1 : 0
  provider                = aws.dr
  description             = "${var.name}: files replicated from ${local.region}"
  enable_key_rotation     = true
  deletion_window_in_days = 30
  policy                  = data.aws_iam_policy_document.dr_key.json
  tags                    = local.tags
}

moved {
  from = aws_kms_alias.dr
  to   = aws_kms_alias.dr[0]
}

resource "aws_kms_alias" "dr" {
  count         = var.kms_key_arns.replica == null ? 1 : 0
  provider      = aws.dr
  name          = "alias/${var.name}-files-dr"
  target_key_id = aws_kms_key.dr[0].key_id
}

resource "aws_s3_bucket" "dr" {
  #checkov:skip=CKV_AWS_18:Only replication writes here; reading it, to recover, is an AWS API call CloudTrail records.
  #checkov:skip=CKV_AWS_144:This is the replica.
  #checkov:skip=CKV2_AWS_62:Nothing acts on replicated files.
  #checkov:skip=CKV2_AWS_61:Replica versions have no lifecycle expiry so any database recovery point can still read its files.
  provider = aws.dr
  bucket   = local.dr
  tags     = local.tags
}

resource "aws_s3_bucket_versioning" "dr" {
  provider = aws.dr
  bucket   = aws_s3_bucket.dr.id
  versioning_configuration {
    status = "Enabled"
  }
}

resource "aws_s3_bucket_server_side_encryption_configuration" "dr" {
  provider = aws.dr
  bucket   = aws_s3_bucket.dr.id
  rule {
    apply_server_side_encryption_by_default {
      sse_algorithm     = "aws:kms"
      kms_master_key_id = local.replica_key_arn
    }
    bucket_key_enabled = true
  }
}

resource "aws_s3_bucket_public_access_block" "dr" {
  provider                = aws.dr
  bucket                  = aws_s3_bucket.dr.id
  block_public_acls       = true
  block_public_policy     = true
  ignore_public_acls      = true
  restrict_public_buckets = true
}

resource "aws_s3_bucket_ownership_controls" "dr" {
  provider = aws.dr
  bucket   = aws_s3_bucket.dr.id
  rule {
    object_ownership = "BucketOwnerEnforced"
  }
}

data "aws_iam_policy_document" "dr_tls_only" {
  provider = aws.dr
  statement {
    sid       = "DenyWithoutTLS"
    effect    = "Deny"
    actions   = ["s3:*"]
    resources = [aws_s3_bucket.dr.arn, "${aws_s3_bucket.dr.arn}/*"]
    principals {
      type        = "*"
      identifiers = ["*"]
    }
    condition {
      test     = "Bool"
      variable = "aws:SecureTransport"
      values   = ["false"]
    }
  }
}

resource "aws_s3_bucket_policy" "dr" {
  provider   = aws.dr
  bucket     = aws_s3_bucket.dr.id
  policy     = data.aws_iam_policy_document.dr_tls_only.json
  depends_on = [aws_s3_bucket_public_access_block.dr]
}

data "aws_iam_policy_document" "replication_assume" {
  statement {
    actions = ["sts:AssumeRole"]
    principals {
      type        = "Service"
      identifiers = ["s3.amazonaws.com"]
    }
    condition {
      test     = "StringEquals"
      variable = "aws:SourceAccount"
      values   = [local.account]
    }
  }
}

resource "aws_iam_role" "replication" {
  name               = "${var.name}-files-replication"
  assume_role_policy = data.aws_iam_policy_document.replication_assume.json
  tags               = local.tags
}

# Reads versions from the files bucket and writes them to the copy, decrypting with one
# key and encrypting with the other, and nothing else.
data "aws_iam_policy_document" "replication" {
  statement {
    sid       = "ReadTheConfiguration"
    actions   = ["s3:GetReplicationConfiguration", "s3:ListBucket"]
    resources = [local.bucket_arn]
  }
  statement {
    sid       = "ReadVersions"
    actions   = ["s3:GetObjectVersionForReplication", "s3:GetObjectVersionAcl", "s3:GetObjectVersionTagging"]
    resources = ["${local.bucket_arn}/*"]
  }
  statement {
    sid       = "WriteThem"
    actions   = ["s3:ReplicateObject", "s3:ReplicateDelete", "s3:ReplicateTags"]
    resources = ["${aws_s3_bucket.dr.arn}/*"]
  }
  statement {
    sid       = "Decrypt"
    actions   = ["kms:Decrypt"]
    resources = distinct(concat([local.kms_key_arn], local.historical_key_arns))
    condition {
      test     = "StringEquals"
      variable = "kms:ViaService"
      values   = ["s3.${local.region}.${data.aws_partition.here.dns_suffix}"]
    }
    dynamic "condition" {
      for_each = var.kms_key_arns.files != null || length(local.historical_key_arns) > 0 ? [1] : []
      content {
        test     = "StringLike"
        variable = "kms:EncryptionContext:aws:s3:arn"
        values   = [local.bucket_arn, "${local.bucket_arn}/*"]
      }
    }
  }
  statement {
    sid       = "Encrypt"
    actions   = var.kms_key_arns.replica == null ? ["kms:Encrypt", "kms:GenerateDataKey"] : ["kms:Encrypt", "kms:GenerateDataKey", "kms:Decrypt"]
    resources = [local.replica_key_arn]
    condition {
      test     = "StringEquals"
      variable = "kms:ViaService"
      values   = ["s3.${data.aws_region.dr.region}.${data.aws_partition.here.dns_suffix}"]
    }
    dynamic "condition" {
      for_each = var.kms_key_arns.replica == null ? [] : [1]
      content {
        test     = "StringLike"
        variable = "kms:EncryptionContext:aws:s3:arn"
        values   = [aws_s3_bucket.dr.arn, "${aws_s3_bucket.dr.arn}/*"]
      }
    }
  }
  dynamic "statement" {
    for_each = var.recovery_copy == null ? [] : [var.recovery_copy]
    content {
      sid       = "WriteLockedVersions"
      actions   = ["s3:ReplicateObject"]
      resources = ["${statement.value.bucket_arn}/*"]
    }
  }
  dynamic "statement" {
    for_each = var.recovery_copy == null ? [] : [var.recovery_copy]
    content {
      sid       = "EncryptLockedVersions"
      actions   = ["kms:Encrypt", "kms:GenerateDataKey"]
      resources = [statement.value.key_arn]
      condition {
        test     = "StringEquals"
        variable = "kms:ViaService"
        values   = ["s3.${statement.value.region}.${data.aws_partition.here.dns_suffix}"]
      }
    }
  }
}

resource "aws_iam_role_policy" "replication" {
  name   = "replicate-files"
  role   = aws_iam_role.replication.id
  policy = data.aws_iam_policy_document.replication.json
}

resource "aws_s3_bucket_replication_configuration" "files" {
  bucket = local.adopted ? data.aws_s3_bucket.adopted[0].id : aws_s3_bucket.files[0].id
  role   = aws_iam_role.replication.arn

  rule {
    id       = "everything-to-${data.aws_region.dr.region}"
    status   = "Enabled"
    priority = 1
    filter {}

    delete_marker_replication {
      status = "Enabled"
    }

    source_selection_criteria {
      sse_kms_encrypted_objects {
        status = "Enabled"
      }
    }

    destination {
      bucket        = aws_s3_bucket.dr.arn
      storage_class = var.dr_storage_class
      encryption_configuration {
        replica_kms_key_id = local.replica_key_arn
      }

      dynamic "replication_time" {
        for_each = var.replication_time_control ? [1] : []
        content {
          status = "Enabled"
          time {
            minutes = 15
          }
        }
      }

      dynamic "metrics" {
        for_each = var.replication_time_control || var.replication_metrics ? [1] : []
        content {
          status = "Enabled"
          # S3 refuses an event threshold without Replication Time Control: it's RTC's
          # 15-minute promise that the threshold measures against.
          dynamic "event_threshold" {
            for_each = var.replication_time_control ? [1] : []
            content {
              minutes = 15
            }
          }
        }
      }
    }
  }

  dynamic "rule" {
    for_each = var.recovery_copy == null ? [] : [var.recovery_copy]
    content {
      id       = "locked-recovery"
      status   = "Enabled"
      priority = 2
      filter {}
      delete_marker_replication {
        status = "Disabled"
      }
      source_selection_criteria {
        sse_kms_encrypted_objects {
          status = "Enabled"
        }
      }
      destination {
        bucket = rule.value.bucket_arn
        encryption_configuration {
          replica_kms_key_id = rule.value.key_arn
        }
        replication_time {
          status = "Enabled"
          time {
            minutes = 15
          }
        }
        metrics {
          status = "Enabled"
          event_threshold {
            minutes = 15
          }
        }
      }
    }
  }

  # Replication needs versioning on both sides first.
  depends_on = [aws_s3_bucket_versioning.files, aws_s3_bucket_versioning.dr, aws_iam_role_policy.replication]
}
