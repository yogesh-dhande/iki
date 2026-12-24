# Committed windows are independent of the files and their restore lifecycle (ADR 0025).
variable "audit_archive" {
  description = "Lock each version in compliance mode. Disposable rehearsals alone use an unlocked bucket."
  type = object({
    locked = optional(bool, true)
    days   = optional(number, 365)
  })
  default = {}
  validation {
    condition     = var.audit_archive.days >= 1 && var.audit_archive.days <= 3650 && floor(var.audit_archive.days) == var.audit_archive.days
    error_message = "Choose a whole number of days from 1 to 3650."
  }
}

resource "aws_kms_key" "audit" {
  description             = "${var.name}: committed audit stream"
  enable_key_rotation     = true
  deletion_window_in_days = 30
  policy                  = data.aws_iam_policy_document.account_key.json
  tags                    = local.tags
}

resource "aws_kms_alias" "audit" {
  name          = "alias/${var.name}-audit"
  target_key_id = aws_kms_key.audit.key_id
}

resource "aws_s3_bucket" "audit" {
  #checkov:skip=CKV_AWS_144:The independent evidence archive is regional, like the Cloud Logging bucket.
  #checkov:skip=CKV2_AWS_62:Recovery reads retained windows directly.
  bucket              = "${var.name}-audit-${local.account}"
  object_lock_enabled = var.audit_archive.locked
  force_destroy       = !var.audit_archive.locked
  tags                = local.tags
}

resource "aws_s3_bucket_versioning" "audit" {
  bucket = aws_s3_bucket.audit.id
  versioning_configuration {
    status = "Enabled"
  }
}

resource "aws_s3_bucket_object_lock_configuration" "audit" {
  count  = var.audit_archive.locked ? 1 : 0
  bucket = aws_s3_bucket.audit.id
  rule {
    default_retention {
      mode = "COMPLIANCE"
      days = var.audit_archive.days
    }
  }
  depends_on = [aws_s3_bucket_versioning.audit]
}

resource "aws_s3_bucket_public_access_block" "audit" {
  bucket                  = aws_s3_bucket.audit.id
  block_public_acls       = true
  block_public_policy     = true
  ignore_public_acls      = true
  restrict_public_buckets = true
}

resource "aws_s3_bucket_ownership_controls" "audit" {
  bucket = aws_s3_bucket.audit.id
  rule {
    object_ownership = "BucketOwnerEnforced"
  }
}

resource "aws_s3_bucket_server_side_encryption_configuration" "audit" {
  bucket = aws_s3_bucket.audit.id
  rule {
    apply_server_side_encryption_by_default {
      kms_master_key_id = aws_kms_key.audit.arn
      sse_algorithm     = "aws:kms"
    }
  }
}

resource "aws_s3_bucket_logging" "audit" {
  bucket        = aws_s3_bucket.audit.id
  target_bucket = aws_s3_bucket.logs.id
  target_prefix = "audit/"
  depends_on    = [aws_s3_bucket_policy.logs]
}

resource "aws_s3_bucket_policy" "audit" {
  bucket     = aws_s3_bucket.audit.id
  policy     = data.aws_iam_policy_document.tls_only["audit"].json
  depends_on = [aws_s3_bucket_public_access_block.audit]
}

resource "aws_s3_bucket_lifecycle_configuration" "audit" {
  bucket = aws_s3_bucket.audit.id
  rule {
    id     = "AfterRetention"
    status = "Enabled"
    filter {}
    expiration {
      days = var.audit_archive.days + 1
    }
    noncurrent_version_expiration {
      noncurrent_days = 1
    }
    abort_incomplete_multipart_upload {
      days_after_initiation = 1
    }
  }
  depends_on = [aws_s3_bucket_versioning.audit]
}

output "audit" {
  description = "Destination for the node collector."
  value = {
    bucket = aws_s3_bucket.audit.bucket
    arn    = aws_s3_bucket.audit.arn
    key    = aws_kms_key.audit.arn
  }
}
