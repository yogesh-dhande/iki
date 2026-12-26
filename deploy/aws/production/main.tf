# Iki's production deployment on AWS (ADR 0097): every module, put together. A starting
# point to copy into your own repository and change, not a module to call. What the chart
# needs from it comes out as values: tofu output -raw helm_values > values-aws.yaml.

data "aws_caller_identity" "here" {}

# S3 publishes latency in the replica's region. CloudWatch does not offer a cross-region
# PrivateLink endpoint or service-specific public prefix list. Only the backup collector
# can reach this region's published AWS addresses on HTTPS.
data "aws_ip_ranges" "backup_monitoring" {
  regions  = [var.dr_region]
  services = ["amazon"]
}

locals {
  vm_tier = var.vm_tier != null
  # Recovery attaches the serving database in the independently managed standby root.
  database = var.recovery == null ? {
    identifier          = var.name
    arn                 = module.database[0].arn
    address             = module.database[0].address
    security_group_id   = module.database[0].security_group_id
    master_user_arn     = module.database[0].master_user_arn
    parameter_group_arn = module.database[0].parameter_group_arn
    cidrs               = toset(module.network.database_subnet_cidrs)
  } : var.recovery.database
  # Recovering from a lost region: the lost deployment's files bucket, and its copy here.
  # These are the storage module's names.
  lost = var.recovery == null ? null : {
    files = var.recovery.source_files_bucket
    copy  = var.recovery.files_bucket
    key   = var.recovery.files_key_arn
  }
  supplied_keys = merge(
    { for role, arn in var.deployment_key_arns : role => arn if arn != null },
    try(var.recovery.files_key_arn, null) == null ? {} : { files = var.recovery.files_key_arn },
  )
}

module "network" {
  source             = "../modules/network"
  name               = var.name
  cidr               = var.vpc_cidr
  zones              = var.zones
  single_nat_gateway = var.single_nat_gateway
  backup_endpoint    = true
  flow_logs_key_arn  = var.deployment_key_arns.flow_logs
  tags               = var.tags
}

module "cluster" {
  source               = "../modules/cluster"
  name                 = var.name
  kubernetes_version   = var.kubernetes_version
  vpc_id               = module.network.vpc_id
  subnet_ids           = module.network.private_subnet_ids
  public_access_cidrs  = var.public_access_cidrs
  admin_principal_arns = var.admin_principal_arns
  node_pools           = var.node_pools
  kms_key_arns = {
    secrets = var.deployment_key_arns.eks_secrets
    nodes   = var.deployment_key_arns.eks_nodes
    logs    = var.deployment_key_arns.eks_logs
  }
  tags = var.tags
}

module "database" {
  source                    = "../modules/database"
  count                     = var.recovery == null ? 1 : 0
  name                      = var.name
  vpc_id                    = module.network.vpc_id
  subnet_ids                = module.network.database_subnet_ids
  client_security_groups    = { cluster = module.cluster.security_group_id }
  engine_version            = var.database.engine_version
  standby_wal_keep_mib      = try(var.standby.wal_keep_mib, null)
  instance_class            = var.database.instance_class
  allocated_storage_gib     = var.database.allocated_storage_gib
  max_allocated_storage_gib = var.database.max_allocated_storage_gib
  backup_retention_days     = var.database.backup_retention_days
  deletion_protection       = var.deletion_protection
  kms_key_arns = {
    storage              = try(local.supplied_keys.database, null)
    performance_insights = var.deployment_key_arns.database_performance_insights
    logs                 = var.deployment_key_arns.database_logs
  }
  tags = var.tags
}

module "storage" {
  source              = "../modules/storage"
  providers           = { aws = aws, aws.dr = aws.dr }
  name                = var.name
  prefix              = var.files_prefix
  replication_metrics = true
  kms_key_arns = {
    files   = try(local.supplied_keys.files, null)
    replica = var.deployment_key_arns.files_replica
  }
  historical_file_key_arns = try(var.recovery.historical_file_key_arns, [])
  recovery_copy = var.recovery_copies == null ? null : {
    bucket_arn = var.recovery_copies.bucket_arn
    key_arn    = var.recovery_copies.bucket_key_arn
    region     = var.recovery_copies.region
  }
  adopt = local.lost == null ? null : { bucket = local.lost.copy, kms_key = local.lost.key }
  tags  = var.tags
}

module "secrets" {
  source               = "../modules/secrets"
  providers            = { aws = aws, aws.dr = aws.dr }
  name                 = var.name
  optional_secrets     = var.optional_secrets
  recovery_window_days = var.secrets_recovery_window_days
  tags                 = var.tags
}

module "vm_tier" {
  source              = "../modules/vm-tier"
  count               = local.vm_tier ? 1 : 0
  name                = var.name
  vpc_id              = module.network.vpc_id
  vpc_cidr            = module.network.cidr
  s3_prefix_list_id   = module.network.s3_prefix_list_id
  ecr_repository_arns = var.vm_tier.ecr_repository_arns
  extra_https_cidrs   = var.vm_tier.extra_https_cidrs
  file_systems        = var.fsx == null ? [] : [{ kind = "lustre", security_group_id = module.fsx[0].security_group_id }]
  tags                = var.tags
}

module "fsx" {
  source                 = "../modules/fsx"
  count                  = var.fsx == null ? 0 : 1
  name                   = var.name
  vpc_id                 = module.network.vpc_id
  subnet_id              = module.network.private_subnet_ids[0]
  client_security_groups = { cluster = module.cluster.security_group_id }
  storage_capacity_gib   = var.fsx.storage_capacity_gib
  throughput_per_tib     = var.fsx.throughput_per_tib
  reference_bucket       = var.fsx.reference_bucket
  root_squash            = { except_nids = var.fsx.root_squash_except_nids }
  tags                   = var.tags
}

module "access" {
  source       = "../modules/access"
  name         = var.name
  cluster_name = module.cluster.name
  cluster_arn  = module.cluster.arn
  backup_health = {
    database_arn          = local.database.arn
    replica_region        = module.storage.dr_region
    recovery_observer_arn = try(var.recovery_copies.observer_arn, null)
    authority_object_arn  = try("arn:${data.aws_partition.standby.partition}:s3:::${var.standby.authority.bucket}/${var.standby.authority.key}", null)
  }
  files = {
    bucket_arn              = module.storage.bucket_arn
    kms_key_arn             = module.storage.kms_key_arn
    historical_kms_key_arns = module.storage.historical_file_key_arns
    prefix                  = var.files_prefix
  }
  register_locations = [
    for l in var.register_locations : { bucket_arn = l.bucket_arn, prefix = l.prefix, kms_key_arn = l.kms_key_arn }
  ]
  external_secrets = {
    secret_arns = values(module.secrets.secret_arns)
    kms_key_arn = module.secrets.kms_key_arn
  }
  vm_tier = local.vm_tier ? {
    owner            = var.name
    worker_role_arn  = module.vm_tier[0].worker_role_arn
    disk_kms_key_arn = module.vm_tier[0].disk_kms_key_arn
    regions          = [var.region]
  } : null
  external_dns = var.internal && var.internal_dns ? { zone_arn = aws_route53_zone.internal[0].arn } : null
  tags         = var.tags
}
