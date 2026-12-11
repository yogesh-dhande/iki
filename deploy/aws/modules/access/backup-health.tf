# The collector has no permissions for secrets, object bytes or backup changes.
data "aws_iam_policy_document" "backup_health" {
  count = var.backup_health == null ? 0 : 1

  dynamic "statement" {
    for_each = var.backup_health.authority_object_arn == null ? [] : [var.backup_health.authority_object_arn]
    content {
      sid       = "ReadRecoveryAuthority"
      actions   = ["s3:GetObject"]
      resources = [statement.value]
    }
  }

  statement {
    sid       = "ReadItsDatabase"
    actions   = ["rds:DescribeDBInstances"]
    resources = [var.backup_health.database_arn]
  }

  # The database's read replica in the replica region, if it has one: whether it's there
  # and still replicating. Its lag comes from CloudWatch, below.
  dynamic "statement" {
    for_each = var.backup_health.replica_instance_arn == null ? [] : [var.backup_health.replica_instance_arn]
    content {
      sid       = "ReadItsReadReplica"
      actions   = ["rds:DescribeDBInstances"]
      resources = [statement.value]
    }
  }

  # These read APIs do not support resource ARNs. Keep each in the region that owns
  # its telemetry. The collector sends the exact database and bucket filters.
  statement {
    sid       = "ReadRegionalBackupEvents"
    actions   = ["rds:DescribeEvents"]
    resources = ["*"]
    condition {
      test     = "StringEquals"
      variable = "aws:RequestedRegion"
      values   = [data.aws_region.here.region]
    }
  }
  # S3's replication latency, and the read replica's ReplicaLag, both published there.
  statement {
    sid       = "ReadReplicationMetricsInTheReplicaRegion"
    actions   = ["cloudwatch:GetMetricStatistics"]
    resources = ["*"]
    condition {
      test     = "StringEquals"
      variable = "aws:RequestedRegion"
      values   = [var.backup_health.replica_region]
    }
  }
  # The database's automated backups as copied to the replica region: how far behind
  # they are. The collector names the copy's ARN, which the instance lists.
  statement {
    sid       = "ReadReplicatedBackupsInTheReplicaRegion"
    actions   = ["rds:DescribeDBInstanceAutomatedBackups"]
    resources = ["*"]
    condition {
      test     = "StringEquals"
      variable = "aws:RequestedRegion"
      values   = [var.backup_health.replica_region]
    }
  }
  dynamic "statement" {
    for_each = var.backup_health.recovery_observer_arn == null ? [] : [var.backup_health.recovery_observer_arn]
    content {
      sid       = "ReadTheLockedVaultThroughItsObserver"
      actions   = ["sts:AssumeRole"]
      resources = [statement.value]
    }
  }
}

resource "aws_iam_role" "backup_health" {
  count              = var.backup_health == null ? 0 : 1
  name               = "${var.name}-backup-health"
  description        = "Read-only backup health telemetry for ${var.name}"
  assume_role_policy = data.aws_iam_policy_document.assume.json
  tags               = local.tags
}

resource "aws_iam_role_policy" "backup_health" {
  count  = var.backup_health == null ? 0 : 1
  name   = "backup-health"
  role   = aws_iam_role.backup_health[0].name
  policy = data.aws_iam_policy_document.backup_health[0].json
}

resource "aws_eks_pod_identity_association" "backup_health" {
  count           = var.backup_health == null ? 0 : 1
  cluster_name    = var.cluster_name
  namespace       = var.namespace
  service_account = "${var.release}-backup-health"
  role_arn        = aws_iam_role.backup_health[0].arn
  tags            = local.tags
}
