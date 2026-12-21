# Iki's production deployment on AWS

Every module in [`../modules`](../modules) put together ([ADR 0097](../../../docs/adr/0097-reference-aws-infrastructure-in-opentofu.md)).
The chart uses the [shared production values](../../helm/values-production.yaml)
and the infrastructure values this deployment generates. Copy the production
directory, `../modules` and the shared values into your repository as starting
points for the deployment.

You need OpenTofu 1.11 or later, Python 3, the AWS CLI, kubectl, Helm, jq and curl,
credentials for the account, and an ACM certificate for Iki's host name.

This production template requires two distinct AWS regions, one for
the deployment and one for its recovery copies. Confirm that your data
placement policy permits both before applying.
[Deployment and recovery regions](../../../docs/disaster-recovery.md#deployment-and-recovery-regions).

[Deployment cost floors](../../../docs/deployment-costs.md) gives a monthly
base estimate for this deployment.

## 1. The state's bucket and key, once

```console
cd deploy/aws/bootstrap
tofu init
tofu apply -var region=eu-west-1
tofu output -raw backend_hcl > ../production/backend.hcl
tofu output state_kms_key_arn
```

Its own state holds no secrets. Keep it beside the deployment's:
`aws s3 cp terraform.tfstate s3://<bucket>/bootstrap/terraform.tfstate`.

## 2. The infrastructure

```console
cd deploy/aws/production
cp terraform.tfvars.example terraform.tfvars   # and fill it in
tofu init -backend-config=backend.hcl
umask 077
tofu plan -out=reviewed.tfplan
python3 ../modules/key-reference/check_plan.py reviewed.tfplan
tofu apply reviewed.tfplan
unlink reviewed.tfplan
```

The state is encrypted by OpenTofu with the bootstrap's key before it's
written, and locked while anyone applies. A first apply takes about 40
minutes, most of it the cluster and the database.

The cluster plan reads the published Bottlerocket release and disk sizes.
The provisioning identity needs `ssm:GetParameter` for the public
`/aws/service/bottlerocket/` parameters and `ec2:DescribeImages`. Review any node
group rollout when the selected release changes.
[Bottlerocket AMI parameters](https://docs.aws.amazon.com/eks/latest/userguide/retrieve-ami-id-bottlerocket.html)

For an existing deployment, extending the retention of the RDS automated
backup copy replaces the backup replication configuration. Schedule that
change with time to check the copy's `RestoreWindow` afterwards. RDS
retains existing replicated backups through their original retention
period, so use `RestoreWindow.EarliestTime` to see how far back the copy
actually reaches as the longer window fills. [RDS backup replication](https://docs.aws.amazon.com/AmazonRDS/latest/UserGuide/AutomatedBackups.StopReplicating.html)

### Existing AWS KMS keys

Set `deployment_key_arns` in `terraform.tfvars` for the roles you want
to administer independently. Each ARN names an enabled, customer-managed
symmetric encryption key. Refer to the specific key rather than an
alias. Omit a role to keep its module-created default. For example:

```hcl
deployment_key_arns = {
  files         = "arn:aws:kms:eu-west-1:111111111111:key/11111111-1111-4111-8111-111111111111"
  files_replica = "arn:aws:kms:eu-central-1:222222222222:key/22222222-2222-4222-8222-222222222222"
}
```

Use the saved-plan commands above with the same AWS identity throughout.
OpenTofu validates the partition, Region, key type and state. The
preflight checks the operator's key access and refuses replacement or
changes to existing database and bucket encryption. Keep the plan private
because it can contain infrastructure values. After a change to inputs
or permissions, generate and review a new plan. The teardown script
checks its plans before applying them: the first may only turn off the
databases' deletion protection (and update the parameter groups they
use in place, which RDS can read back differently from how they were
set: the databases go next, and a parameter group holds no data), and
the destroy plan may only delete ([ADR 0356](../../../docs/adr/0356-aws-deployments-can-use-independently-managed-keys.md)).

Prepare the key policies and AWS service grants in both Regions first.
Scope the operator's `kms:DescribeKey` to these ARNs. Where an AWS
service provisions a grant, allow the provisioning identity
`kms:CreateGrant` on that key with `kms:GrantIsForAWSResource` where
supported. Cross-account use requires both the key policy and the
calling role's IAM policy (and a service that supports the chosen key
location). Keep key and alias administration with the owner.

| Input                                                 | Region      | Identities and permissions to prepare                                                                                                                                                                                                                                                                                                                                                                                           |
| ----------------------------------------------------- | ----------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `database`                                            | `region`    | Allow the RDS provisioning identity to describe the key and let RDS create its resource grant. Bind service use to `rds.<region>.<dns-suffix>` as applicable. If using independent RDS copies, the source key policy also needs the recovery account's RDS-mediated `kms:Decrypt`, `kms:DescribeKey` and `kms:ReEncryptFrom`. [RDS encryption](https://docs.aws.amazon.com/AmazonRDS/latest/UserGuide/Overview.Encryption.html) |
| `database_performance_insights`                       | `region`    | Permit RDS-mediated `kms:GenerateDataKey` and `kms:Decrypt` for Performance Insights and the identities that read it. Use the RDS service and database encryption context. [Performance Insights key policies](https://docs.aws.amazon.com/AmazonRDS/latest/UserGuide/USER_PerfInsights.access-control.cmk-policy.html)                                                                                                         |
| `database_logs`, `flow_logs`, `eks_logs`              | `region`    | Grant the regional CloudWatch Logs service principal use of only its key for its log groups. Scope `kms:EncryptionContext:aws:logs:arn` to `/aws/rds/instance/<name>/postgresql` and `upgrade`, `/aws/vpc/<name>/flow-logs`, or `/aws/eks/<name>/cluster`, respectively. [CloudWatch Logs key policies](https://docs.aws.amazon.com/AmazonCloudWatch/latest/logs/encrypt-log-data-kms.html)                                     |
| `database_backup_replica`                             | `dr_region` | Allow the provisioning identity and RDS to create and use the destination grant. Ensure the recovery identity can describe and use this key through RDS in the destination Region. This ARN is recorded with the replicated automated backups. [RDS regional backup replication](https://docs.aws.amazon.com/AmazonRDS/latest/UserGuide/AutomatedBackups.Replicating.Enable.html)                                               |
| `database_replica_logs`, `database_replica_flow_logs` | `dr_region` | With `database_replica` only. Grant the DR region's CloudWatch Logs service principal use of only its key for its log groups: `/aws/rds/instance/<name>-dr/postgresql` and `upgrade`, or `/aws/vpc/<name>-dr/flow-logs`. The replica's storage uses `database_backup_replica`.                                                                                                                                                  |
| `files`                                               | `region`    | Allow the Iki pod identity to generate data keys and decrypt its objects, and `<name>-files-replication` to decrypt source versions via S3. Scope the S3 encryption context to the deployment bucket or object prefix. S3 Bucket Keys use the bucket ARN as the context.                                                                                                                                                        |
| `files_replica`                                       | `dr_region` | Allow `<name>-files-replication` to encrypt, generate data keys, and decrypt for S3 Bucket Key integrity checks through destination S3, on the exact replica bucket. Allow the destination recovery identity to decrypt the retained versions. [S3 replication with KMS](https://docs.aws.amazon.com/AmazonS3/latest/userguide/replication-config-for-kms-objects.html)                                                         |
| `eks_secrets`                                         | `region`    | The identity creating the cluster needs `kms:DescribeKey` and `kms:CreateGrant` on this key for EKS. Follow the EKS API guidance for its grant conditions. [EKS envelope encryption](https://docs.aws.amazon.com/eks/latest/userguide/enable-kms.html)                                                                                                                                                                          |
| `eks_nodes`                                           | `region`    | Allow the deployment's EC2 Auto Scaling service-linked role to use the key for EBS volumes and to create the needed grants. The key administrator arranges cross-account grants before launch. [Auto Scaling EBS permissions](https://docs.aws.amazon.com/autoscaling/ec2/userguide/key-policy-requirements-EBS-encryption.html)                                                                                                |

Record `tofu output -json regional_recovery_keys`, the database's
`DbiResourceId` and the replica bucket ID in the recovery record.
Confirm the keys on the actual backup and version when you recover.

Use separate keys for roles with different administrators or permissions.
The check confirms the operator can describe each key. Validate
service-mediated permissions in an authorized drill with the same roles
and Regions. The AWS live suite accepts a path to a JSON mapping of
`deployment_key_arns` through `IKI_AWS_LIVE_DEPLOYMENT_KEY_ARNS` for this
purpose. It is opt-in and runs outside CI.

For an initialized deployment, arrange an explicit cutover to change the
database or bucket key. Preserve the old encryption keys for as long as
objects, snapshots, backups, or logs depend on them. When only transferring
administration of an existing key, coordinate the policy and state handoff
with the key owner before supplying its unchanged ARN. A managed key or
alias still in state can otherwise be scheduled for deletion.
[ADR 0356](../../../docs/adr/0356-aws-deployments-can-use-independently-managed-keys.md)

## 3. The cluster's controllers

From here on, run commands from the repository's root, with:

```console
out() { tofu -chdir=deploy/aws/production output -raw "$1"; }
```

The example uses EKS 1.37 and Cluster Autoscaler chart 9.60.0, which runs
Autoscaler 1.37.0. If you choose a different EKS minor, use a chart that
installs the matching Autoscaler minor.
See the [Cluster Autoscaler release guidance](https://github.com/kubernetes/autoscaler/blob/master/cluster-autoscaler/README.md#releases).

For a new installation, EKS chooses compatible versions of the managed
add-ons. Before upgrading an existing cluster, review the node images
and [managed add-on versions](https://docs.aws.amazon.com/eks/latest/userguide/addon-compat.html)
for the target minor, and [upgrade one minor at a time](https://docs.aws.amazon.com/eks/latest/userguide/update-cluster.html).

```console
aws eks update-kubeconfig --name "$(out cluster_name)"
helm repo add eks https://aws.github.io/eks-charts
helm repo add external-secrets https://charts.external-secrets.io
helm repo add autoscaler https://kubernetes.github.io/autoscaler
helm repo add external-dns https://kubernetes-sigs.github.io/external-dns

helm install aws-load-balancer-controller eks/aws-load-balancer-controller \
  --namespace kube-system --set clusterName="$(out cluster_name)" \
  --set region="$(out region)" --set vpcId="$(out vpc_id)" \
  --set serviceAccount.name=aws-load-balancer-controller
helm install external-secrets external-secrets/external-secrets \
  --namespace external-secrets --create-namespace
helm install cluster-autoscaler autoscaler/cluster-autoscaler --version 9.60.0 \
  --namespace kube-system --set autoDiscovery.clusterName="$(out cluster_name)" \
  --set awsRegion="$(out region)" --set rbac.serviceAccount.name=cluster-autoscaler
```

With `internal = true`, ExternalDNS too: it names the internal ALB
`public_host` in a private zone of this VPC alone, so backend workers, run
pods and the VM tier's machines reach Iki at its URL from inside
(`internal_dns`; turn that off if your own DNS already does).

Backend workers and container-tier run pods reach only the server, S3 at
its gateway endpoint's ranges, and the egress proxy
([ADR 0155](../../../docs/adr/0155-workers-and-runs-reach-only-the-server-storage-and-the-proxy.md)).
With an internal ALB, the server is in the private subnets. An
internet-facing ALB's addresses change, so OpenTofu can't name them: with
one, set `networkPolicy.egress.server.to` in `values-production.yaml` to
addresses that reach the server, such as an ingress controller's in the
cluster, or the chart won't render workers.

```console
out external_dns_values | helm install external-dns external-dns/external-dns \
  --namespace kube-system -f -
```

Pin each with `--version`, to the release you qualified (the live test,
`make check-aws-live`, qualifies those in `tests/test_aws_live.py`). They
need no annotations: the `access` module bound each one's service account
to its role through EKS Pod Identity (`tofu output controller_roles`).

The key that encrypts the nodes' volumes lets EC2 Auto Scaling's
service-linked role use it, so the account needs that role before the first apply. AWS makes it
when the account first uses Auto Scaling; in a new account, make it with
`aws iam create-service-linked-role --aws-service-name autoscaling.amazonaws.com`.

## 4. Secrets and the database's roles, once

Keep the [shared role setup SQL](../../sql/create-database-roles.sql) in
`deploy/sql` if you copy the deployment scripts.

```console
eval "$(out put_secrets)"
deploy/aws/scripts/create-database-roles.sh iki-production
out external_secrets | kubectl apply -f -
```

The first generates Iki's secrets straight into Secrets Manager. The second
creates the two database roles with their passwords (ADR 0025), and stores
RDS's CA as the `iki-database-ca` Secret. The third has External Secrets
copy each secret into namespace `iki`, refreshing hourly.

RDS's master user signs in with IAM tokens alone, and no password of it is
kept anywhere ([ADR 0371](../../../docs/adr/0371-the-aws-database-master-signs-in-with-iam-tokens-alone.md)).
RDS makes the database with a random password that's written once and
never stored. The first time, `create-database-roles.sh` sets another one,
held only in its memory, to grant the master `rds_iam`. Then it shows that
password no longer signs in. CloudTrail records the change as
`ModifyDBInstance`. Everything else runs with a token, so your identity
needs `rds-db:connect` on `$(out database_master_user_arn)`. To regain the
master's access later, see
[the break-glass procedure](../../../docs/disaster-recovery.md#signing-in-as-the-databases-master-user).

## 5. Iki

```console
out helm_values > deploy/aws/production/values-aws.yaml
helm upgrade --install iki deploy/helm/iki --namespace iki \
  -f deploy/helm/values-production.yaml -f deploy/aws/production/values-aws.yaml
```

`values-aws.yaml` is what the infrastructure decided: the bucket, the
Secrets' names, the ALB, the networks pods may reach. Change those in
OpenTofu and write it again. `values-production.yaml` holds the choices
that are yours (replicas, the egress proxy); pin the image by digest there.

OpenTofu manages the bucket's lifecycle configuration and expires staged
uploads only. On an existing bucket, inspect its lifecycle rules before
applying because the OpenTofu configuration replaces the bucket's rules.
Let Iki set CORS for direct browser transfers and check that the staging
rule is in place.

```console
kubectl -n iki exec deploy/iki-web -- iki-server setup_storage --managed-lifecycle
```

Run it again if `publicUrl` changes. Use `--check` to report missing settings
without changing the bucket.

Point your DNS name at the ALB (`kubectl -n iki get ingress iki-web`), then
open the one-time setup link
`kubectl -n iki exec deploy/iki-web -- iki-server setup_link --operator "$USER"` prints.

## 6. Metrics, dashboards and alerts

Iki sends traces and metrics over OTLP to your collector: set
`otel.endpoint` in `values-production.yaml` (an OpenTelemetry Collector,
or Amazon Managed Service for Prometheus through one). With
kube-prometheus-stack in the cluster, also set:

```yaml
monitoring:
  dashboards: { enabled: true } # for Grafana's dashboard sidecar
  alerts: { enabled: true, labels: { release: kube-prometheus-stack } }
```

Otherwise import `deploy/helm/iki/files/dashboards/iki.json` into Grafana
and load `deploy/helm/iki/files/alerts.yaml` as a rules file. ADR 0098 lists
the metrics and what each alert means.

## Recovering

[The disaster-recovery runbook](../../../docs/disaster-recovery.md):
restoring the database in this region, or standing Iki up again in the DR
region after losing this one, and the drills that prove both.

## Checking it

`make check-infra` plans this root against a mocked AWS and checks the
chart's values it writes. The chart's own tests render the chart with
those values (`tests/helm-values.yaml`) and `values-production.yaml`, so a
change to either that the chart can't take fails there.

## Independently administered recovery copies

Have the recovery account's administrators run [the recovery-copies root](../recovery-copies)
with their own state and credentials. The two accounts must be in the same AWS
Organization with AWS Backup cross-account copying enabled. Administrators of
the workload receive no recovery account role that can change retention, keys
or access policies.

Set `recovery_copies` to that root's `source_configuration` output. The
recovery root must use the production `dr_region`. Its `window_days` must
equal `database.backup_retention_days` (35 by default). The production root
retains native RDS PITR, schedules hourly snapshot copies and adds a second
S3 replication destination with deletion marker replication disabled. Allow the
collector to reach regional STS, RDS, Backup, S3 and CloudWatch endpoints
through the configured backup network policy.

Use [S3 Batch Replication](https://docs.aws.amazon.com/AmazonS3/latest/userguide/s3-batch-replication-batch.html)
to seed applicable historical versions and verify the completion report. Check
the effective window and newest snapshot age in Backup Health once the
compliance lock's cooling-off period has passed. Follow
[account-loss recovery](../../../docs/disaster-recovery.md#recovering-after-loss-of-source-credentials)
to restore a snapshot and the corresponding object versions.

## Idle activation

See [Wake idle web and managed workers](../../../docs/idle-activation.md) for the Helm, routing and autoscaler settings.

## Upgrade preflight for stock images

Deployments that use only built-in plugins can record an empty deployment lock
with the verified published server image. Follow
[Preflight an Iki upgrade](../../../docs/upgrade-preflight.md#deploy-with-only-the-built-in-plugins)
for a fresh install or to reconcile the exact image already serving your database.

## PostgreSQL versions

This configuration uses the database module's PostgreSQL 18 default. For an
existing PostgreSQL 17 deployment, pin `database.engine_version` to `"17"` before applying
module updates. Use the [PostgreSQL upgrade procedure](../../../docs/postgresql-versions.md)
when scheduling the move to 18.
