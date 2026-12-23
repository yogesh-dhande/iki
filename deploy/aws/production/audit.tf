variable "audit_archive" {
  description = "Keep the application audit stream under S3 Object Lock. Only disposable rehearsals use locked=false."
  type = object({
    locked = optional(bool, true)
    days   = optional(number, 365)
  })
  default = {}
}

data "aws_iam_policy_document" "audit_trust" {
  statement {
    actions = ["sts:AssumeRole", "sts:TagSession"]
    principals {
      type        = "Service"
      identifiers = ["pods.eks.amazonaws.com"]
    }
    condition {
      test     = "StringEquals"
      variable = "aws:SourceAccount"
      values   = [data.aws_caller_identity.here.account_id]
    }
    condition {
      test     = "ArnEquals"
      variable = "aws:SourceArn"
      values   = [module.cluster.arn]
    }
  }
}

resource "aws_iam_role" "audit" {
  name               = "${var.name}-audit"
  assume_role_policy = data.aws_iam_policy_document.audit_trust.json
}

data "aws_iam_policy_document" "audit_write" {
  statement {
    actions   = ["s3:PutObject"]
    resources = ["${module.storage.audit.arn}/windows/*"]
  }
  statement {
    actions   = ["kms:GenerateDataKey"]
    resources = [module.storage.audit.key]
    condition {
      test     = "StringEquals"
      variable = "kms:ViaService"
      values   = ["s3.${var.region}.amazonaws.com"]
    }
  }
}

resource "aws_iam_role_policy" "audit" {
  name   = "PublishWindows"
  role   = aws_iam_role.audit.id
  policy = data.aws_iam_policy_document.audit_write.json
}

resource "aws_eks_pod_identity_association" "audit" {
  cluster_name    = module.cluster.name
  namespace       = "iki-audit"
  service_account = "iki-audit"
  role_arn        = aws_iam_role.audit.arn
}

output "audit_collector" {
  description = "Install before Iki. Node access is confined to the collector namespace."
  value = templatefile("${path.module}/audit.yaml.tftpl", {
    bucket = module.storage.audit.bucket
    region = var.region
  })
}

output "audit_archive" {
  description = "Give recovery readers ListBucketVersions, GetObjectVersion and kms:Decrypt separately."
  value       = module.storage.audit
}
