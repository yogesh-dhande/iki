# Runs against mocked AWS providers, one per region: no account, no credentials. It
# checks that the modules fit together, and what the chart is told.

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
  mock_data "aws_ip_ranges" {
    defaults = { cidr_blocks = ["192.0.2.0/24"] }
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
  # S3's ranges in eu-west-1, as its gateway endpoint's prefix list holds them.
  mock_data "aws_ec2_managed_prefix_list" {
    defaults = {
      entries = [
        { cidr = "52.218.0.0/17", description = "" },
        { cidr = "3.5.64.0/21", description = "" },
        { cidr = "52.92.40.0/21", description = "" },
      ]
    }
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
  mock_resource "aws_db_parameter_group" {
    defaults = { arn = "arn:aws:rds:eu-west-1:123456789012:pg:iki-test-postgres18" }
  }
  mock_resource "aws_route53_zone" {
    defaults = { arn = "arn:aws:route53:::hostedzone/Z0123456789", zone_id = "Z0123456789" }
  }
  # Recovering: the lost deployment's copy of the files, here.
  mock_data "aws_s3_bucket" {
    defaults = { id = "iki-lost-files-dr-123456789012", arn = "arn:aws:s3:::iki-lost-files-dr-123456789012" }
  }
  mock_data "aws_kms_key" {
    defaults = { arn = "arn:aws:kms:eu-west-1:123456789012:key/22222222-2222-2222-2222-222222222222" }
  }
}

run "standby_policy_reader_can_only_read_the_publisher_configuration" {
  command = apply

  variables {
    standby = {
      wal_keep_mib       = 1024
      policy_reader_arns = ["arn:aws:iam::210987654321:role/standby-maintenance"]
    }
  }

  assert {
    condition = (
      length(data.aws_iam_policy_document.standby_policy_reader_trust[0].statement) == 1 &&
      toset(one(data.aws_iam_policy_document.standby_policy_reader_trust[0].statement).actions) == toset(["sts:AssumeRole"]) &&
      toset(one(one(data.aws_iam_policy_document.standby_policy_reader_trust[0].statement).principals).identifiers) == toset(["arn:aws:iam::210987654321:role/standby-maintenance"])
    )
    error_message = "The source reader must only trust the named recovery role."
  }

  assert {
    condition = (
      length(data.aws_iam_policy_document.standby_policy_reader.statement) == 2 &&
      alltrue([for statement in data.aws_iam_policy_document.standby_policy_reader.statement :
        toset(statement.actions) == toset(["rds:DescribeDBInstances"]) ?
        toset(statement.resources) == toset(["arn:aws:rds:eu-west-1:123456789012:db:iki-test"]) :
        toset(statement.actions) == toset(["rds:DescribeDBParameters"]) &&
        toset(statement.resources) == toset(["arn:aws:rds:eu-west-1:123456789012:pg:iki-test-postgres18"])
      ])
    )
    error_message = "The recovery role may describe only this RDS publisher and its parameter group."
  }
}

run "standby_policy_reader_refuses_source_principals" {
  command = plan

  variables {
    standby = {
      wal_keep_mib       = 1024
      policy_reader_arns = ["arn:aws:iam::123456789012:role/source-maintenance"]
    }
  }

  expect_failures = [aws_iam_role.standby_policy_reader]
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
  mock_resource "aws_iam_role" {
    defaults = { arn = "arn:aws:iam::123456789012:role/iki-test-dr-flow-logs" }
  }
  mock_resource "aws_cloudwatch_log_group" {
    defaults = { arn = "arn:aws:logs:eu-central-1:123456789012:log-group:/aws/vpc/iki-test-dr/flow-logs" }
  }
  mock_resource "aws_db_instance" {
    defaults = { arn = "arn:aws:rds:eu-central-1:123456789012:db:iki-test-dr" }
  }
}

override_resource {
  target = module.storage.aws_s3_bucket.dr
  values = {
    id  = "iki-test-files-dr-123456789012"
    arn = "arn:aws:s3:::iki-test-files-dr-123456789012"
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

run "the_chart_gets_exactly_the_values_its_tests_use" {
  # deploy/helm/iki/tests renders the chart with this file and deploy/helm/values-production.yaml.
  assert {
    condition     = yamldecode(output.helm_values) == yamldecode(file("tests/helm-values.yaml"))
    error_message = "helm_values changed: update tests/helm-values.yaml to match, and the chart's tests will check it."
  }
}

run "every_secret_reaches_the_cluster_under_the_name_the_chart_is_given" {
  assert {
    condition = toset([
      for d in split("---\n", output.external_secrets) : yamldecode(d).spec.target.name if yamldecode(d).kind == "ExternalSecret"
      ]) == toset([
      for v in [
        yamldecode(output.helm_values).secretKey, yamldecode(output.helm_values).encryptionKeys,
        yamldecode(output.helm_values).bundles.signingKey, yamldecode(output.helm_values).runSecrets,
        yamldecode(output.helm_values).database, yamldecode(output.helm_values).database.migrator,
      ] : v.existingSecret
    ])
    error_message = "Each Secret the chart is told of should be made by an ExternalSecret, and no others."
  }
}

run "the_alb_speaks_only_modern_tls" {
  assert {
    condition     = yamldecode(output.helm_values).ingress.annotations["alb.ingress.kubernetes.io/listen-ports"] == "[{\"HTTPS\":443}]"
    error_message = "The ALB should listen on HTTPS alone."
  }
  assert {
    condition     = startswith(yamldecode(output.helm_values).ingress.annotations["alb.ingress.kubernetes.io/ssl-policy"], "ELBSecurityPolicy-TLS13-1-2-")
    error_message = "And accept TLS 1.2 or later only."
  }
}

run "an_internal_alb_sits_in_the_private_subnets" {
  variables {
    internal = true
  }
  assert {
    condition     = yamldecode(output.helm_values).ingress.annotations["alb.ingress.kubernetes.io/scheme"] == "internal"
    error_message = "An internal ALB should be internal."
  }
  assert {
    condition     = [for r in yamldecode(output.helm_values).networkPolicy.ingressFrom : r.ipBlock.cidr] == module.network.private_subnet_cidrs
    error_message = "And web pods should admit it from the private subnets."
  }
}

run "the_vm_tier_when_asked" {
  variables {
    vm_tier = { ecr_repository_arns = ["arn:aws:ecr:eu-west-1:123456789012:repository/iki/worker"] }
  }
  assert {
    condition     = yamldecode(output.helm_values).vmTier == { enabled = true, owner = "iki-test", region = "eu-west-1" }
    error_message = "The chart should be told the VM tier's owner and region."
  }
  assert {
    condition     = module.access.provisioner_role_arn != null && output.vm_tier.instance_profile != null
    error_message = "The provisioner should get a role, and templates an instance profile."
  }
}

run "refuses_the_same_region_for_dr" {
  command = plan
  variables {
    dr_region = "eu-west-1"
  }
  expect_failures = [var.dr_region]
}

# The modules' own tests check the sizes and protections they're given; here, that the
# load balancer, which only the chart's values make, follows deletion_protection too.
run "the_load_balancer_refuses_deletion_by_default" {
  assert {
    condition     = strcontains(yamldecode(output.helm_values).ingress.annotations["alb.ingress.kubernetes.io/load-balancer-attributes"], "deletion_protection.enabled=true")
    error_message = "The ALB should refuse deletion."
  }
}

run "teardown_lets_the_load_balancer_go" {
  variables {
    database                     = { instance_class = "db.t4g.small", allocated_storage_gib = 20, max_allocated_storage_gib = 40, backup_retention_days = 7 }
    single_nat_gateway           = true
    deletion_protection          = false
    secrets_recovery_window_days = 7
  }
  assert {
    condition     = strcontains(yamldecode(output.helm_values).ingress.annotations["alb.ingress.kubernetes.io/load-balancer-attributes"], "deletion_protection.enabled=false")
    error_message = "With deletion_protection off, the ALB should let itself be deleted."
  }
}

run "an_internal_deployment_is_named_inside_its_vpc" {
  variables {
    internal = true
  }
  assert {
    condition     = length(aws_route53_zone.internal) == 1 && aws_route53_zone.internal[0].name == "iki.example.com" && one(aws_route53_zone.internal[0].vpc).vpc_id == module.network.vpc_id
    error_message = "A private zone for public_host alone, in this VPC only."
  }
  assert {
    condition     = output.controller_roles.external_dns != null && yamldecode(output.external_dns_values).domainFilters == ["iki.example.com"]
    error_message = "ExternalDNS gets a role, and values that keep it to that name."
  }
  assert {
    condition     = contains(yamldecode(output.external_dns_values).extraArgs, "--zone-id-filter=Z0123456789") && contains(yamldecode(output.external_dns_values).extraArgs, "--aws-zone-type=private")
    error_message = "And to that zone, which is private."
  }
  assert {
    condition     = [for r in yamldecode(output.helm_values).networkPolicy.egress.server.to : r.ipBlock.cidr] == module.network.private_subnet_cidrs
    error_message = "Workers should reach the internal ALB, in the private subnets."
  }
}

run "an_internal_deployment_named_by_your_own_dns" {
  variables {
    internal     = true
    internal_dns = false
  }
  assert {
    condition     = length(aws_route53_zone.internal) == 0 && output.external_dns_values == null && output.controller_roles.external_dns == null
    error_message = "Without internal_dns, no zone and no ExternalDNS."
  }
}

run "an_internet_facing_deployment_has_no_private_zone" {
  assert {
    condition     = length(aws_route53_zone.internal) == 0 && !contains(keys(yamldecode(output.helm_values).networkPolicy.egress), "server")
    error_message = "A public ALB's addresses change: the operator names where workers reach the server."
  }
}

run "pods_reach_s3_only_at_its_endpoints_ranges" {
  assert {
    condition     = tolist([for r in yamldecode(output.helm_values).networkPolicy.egress.objectStorage.to : r.ipBlock.cidr]) == module.network.s3_cidrs && length(module.network.s3_cidrs) > 0
    error_message = "Pods should reach object storage at the S3 gateway endpoint's ranges, and nowhere else on the internet."
  }
}

run "recovery_copies_keep_hourly_database_snapshots" {
  command = plan
  variables {
    recovery_copies = {
      account_id     = "222222222222"
      bucket_arn     = "arn:aws:s3:::iki-test-recovery-222222222222"
      bucket_key_arn = "arn:aws:kms:eu-west-2:222222222222:key/22222222-2222-2222-2222-222222222222"
      observer_arn   = "arn:aws:iam::222222222222:role/iki-test-read-locked-backups"
      region         = "eu-west-2"
      vault_arn      = "arn:aws:backup:eu-west-2:222222222222:backup-vault:iki-test-recovery"
      vault_key_arn  = "arn:aws:kms:eu-west-2:222222222222:key/22222222-2222-2222-2222-222222222222"
      window_days    = 35
    }
    dr_region = "eu-west-2"
  }
  assert {
    condition     = one(aws_backup_plan.recovery[0].rule).schedule == "cron(15 * ? * * *)"
    error_message = "AWS Backup should start one retained snapshot copy every hour."
  }
  assert {
    condition     = one(one(one(aws_backup_plan.recovery[0].rule).copy_action).lifecycle).delete_after == 35
    error_message = "The locked snapshot copies must cover the production PITR window."
  }
}

run "refuses_shorter_recovery_copy_window" {
  command = plan
  variables {
    recovery_copies = {
      account_id     = "222222222222"
      bucket_arn     = "arn:aws:s3:::iki-test-recovery-222222222222"
      bucket_key_arn = "arn:aws:kms:eu-west-2:222222222222:key/22222222-2222-2222-2222-222222222222"
      observer_arn   = "arn:aws:iam::222222222222:role/iki-test-read-locked-backups"
      region         = "eu-west-2"
      vault_arn      = "arn:aws:backup:eu-west-2:222222222222:backup-vault:iki-test-recovery"
      vault_key_arn  = "arn:aws:kms:eu-west-2:222222222222:key/22222222-2222-2222-2222-222222222222"
      window_days    = 34
    }
    dr_region = "eu-west-2"
  }
  expect_failures = [var.recovery_copies]
}

run "without_a_read_replica_the_copy_is_the_replicated_backups" {
  command = plan
  assert {
    condition     = length(module.database_replica) == 0 && output.database_replica == null
    error_message = "No read replica unless asked for."
  }
  assert {
    condition     = yamldecode(output.helm_values).backupHealth.replicaInstance == "" && yamldecode(output.helm_values).backupHealth.replica == "eu-central-1"
    error_message = "Backup Health should read the replicated backups, against AWS's 30-minute default."
  }
  assert {
    condition     = module.database.dr_backups_arn != null
    error_message = "The database's backups are copied to the DR region either way."
  }
}

run "a_read_replica_in_the_dr_region_when_asked" {
  variables {
    database_replica = { zones = ["eu-central-1a", "eu-central-1b"] }
  }
  assert {
    condition     = module.database_replica[0].source_arn == module.database.arn && module.database_replica[0].identifier == "iki-test-dr"
    error_message = "It should replicate this deployment's database, as <name>-dr."
  }
  assert {
    condition     = module.database_replica[0].kms_key_arn == module.database.backup_key_arn
    error_message = "It should be encrypted with the database's key in the DR region, its replicated backups' key."
  }
  assert {
    condition     = module.database_replica[0].region == "eu-central-1"
    error_message = "It should be in the DR region."
  }
  assert {
    condition     = module.database_replica[0].instance_class == module.database.instance_class && !module.database_replica[0].multi_az
    error_message = "By default, the database's class, in one zone."
  }
  assert {
    condition     = module.database_replica[0].parameter_family == module.database.parameter_family
    error_message = "It should run the database's major version, with its parameters."
  }
  assert {
    condition     = module.database_replica[0].deletion_protection
    error_message = "It should refuse deletion."
  }
  assert {
    condition     = module.database.dr_backups_arn != null
    error_message = "The replicated backups stay, for when the replica can't be used."
  }
  assert {
    condition     = yamldecode(output.helm_values).backupHealth.replicaInstance == "iki-test-dr" && yamldecode(output.helm_values).backupHealth.replica == "eu-central-1"
    error_message = "Backup Health should read the replica's lag, and still the replicated backups."
  }
  assert {
    condition     = output.database_replica == { identifier = "iki-test-dr", arn = "arn:aws:rds:eu-central-1:123456789012:db:iki-test-dr", region = "eu-central-1" }
    error_message = "The runbook's output names the replica recovery promotes."
  }
}

run "a_read_replica_of_another_class_in_two_zones" {
  command = plan
  variables {
    database_replica = { zones = ["eu-central-1a", "eu-central-1b"], instance_class = "db.r7g.xlarge", multi_az = true }
  }
  assert {
    condition     = module.database_replica[0].instance_class == "db.r7g.xlarge" && module.database_replica[0].multi_az
    error_message = "The class and Multi-AZ given should be the replica's."
  }
}

run "teardown_lets_the_read_replica_go" {
  command = plan
  variables {
    database_replica    = { zones = ["eu-central-1a", "eu-central-1b"] }
    deletion_protection = false
  }
  assert {
    condition     = !module.database_replica[0].deletion_protection
    error_message = "Turning deletion protection off should let the replica go too."
  }
}

run "turning_the_tier_off_lets_only_the_read_replica_go" {
  command = plan
  variables {
    database_replica = { zones = ["eu-central-1a", "eu-central-1b"], deletion_protection = false }
  }
  assert {
    condition     = !module.database_replica[0].deletion_protection && var.deletion_protection
    error_message = "The replica's own switch should let it go, and leave the database protected."
  }
}
