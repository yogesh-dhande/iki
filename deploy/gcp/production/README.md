# Iki's production deployment on Google Cloud

Every module in [`../modules`](../modules) put together ([ADR 0107](../../../docs/adr/0107-reference-gcp-infrastructure-in-opentofu.md)).
The chart uses the [shared production values](../../helm/values-production.yaml)
and the infrastructure values this deployment generates. Copy the production
directory, `../modules` and the shared values into your repository as starting
points for the deployment.

You need OpenTofu 1.11 or later, the gcloud CLI, kubectl, Helm, jq, curl
and openssl; a project of its own for the deployment, with billing; and
the project's Owner role, or roles covering what it makes, to apply it.

This production template requires two distinct Google Cloud regions, one for
the deployment and one for its recovery copies. Confirm that your data
placement policy permits both before applying. Also check the allowed
geography for the multi-region resources and the third region needed
during recovery.
[Deployment and recovery regions](../../../docs/disaster-recovery.md#deployment-and-recovery-regions).

[Deployment cost floors](../../../docs/deployment-costs.md) gives a monthly
base estimate for this deployment.

## 1. The APIs, and the state's bucket and key, once

```console
cd deploy/gcp/bootstrap
tofu init
tofu apply -var project_id=acme-iki-production -var location=europe
tofu output -raw backend_hcl > ../production/backend.hcl
tofu output state_kms_key
```

The state's bucket and key are multi-regional (`europe` here: pick the one
holding your region and DR region), so they outlive losing either. Its own
state holds no secrets. Keep it beside the deployment's:
`gcloud storage cp terraform.tfstate gs://<bucket>/bootstrap/terraform.tfstate`.

It also makes the service agents of Cloud SQL, Secret Manager, Artifact
Registry and Filestore, which a project makes only when first asked, and
which the deployment's keys are granted to.

## 2. The infrastructure

```console
cd deploy/gcp/production
cp terraform.tfvars.example terraform.tfvars   # and fill it in
tofu init -backend-config=backend.hcl
tofu apply
```

The state is encrypted by OpenTofu with the bootstrap's key before it's
written, and locked while anyone applies. A first apply takes about 40
minutes, most of it the cluster and the database.

## 3. The cluster's controllers

From here on, run commands from the repository's root, with:

```console
out() { tofu -chdir=deploy/gcp/production output -raw "$1"; }
```

```console
eval "$(out get_credentials)"
helm repo add external-secrets https://charts.external-secrets.io
helm install external-secrets external-secrets/external-secrets \
  --namespace external-secrets --create-namespace
```

Pin it with `--version`, to the release you qualified. It needs no
annotation: the `access` module lets its Kubernetes service account
(`external-secrets/external-secrets`) read this deployment's secrets, as
itself, through Workload Identity. GKE brings the rest: the Gateway
controller, the cluster autoscaler, and the CSI drivers.

The cluster starts only images Binary Authorization allows
(`out allowed_images`): this deployment's repositories (`out images`),
Iki's, the chart's pinned ClamAV image, External Secrets', the first-party
plugins', and GKE's own. Before installing anything else, add its images
to `extra_images` and apply;
otherwise GKE refuses its pods, and the audit logs say which image.
Your CI can push its plugin builds to the `server` and `worker` repositories
using `image_writers`. If you use the config template's GHCR builds, set
`config_image_files` to the paths of the reviewed `image.yaml` files for this
deployment. Binary Authorization admits the server and backend worker by their
exact digests. Before merging the deployment PR, apply with the current and
incoming files from their respective config checkouts. Remove the old file
after rollout, or keep its pins for rollback. Grant the cluster pull access
to private GHCR packages through the chart's `imagePullSecrets`.

## 4. Secrets and the database's roles, once

Keep the [shared role setup SQL](../../sql/create-database-roles.sql) in
`deploy/sql` if you copy the deployment scripts.

```console
eval "$(out put_secrets)"
eval "$(out create_database_roles)"
out external_secrets | kubectl apply -f -
```

The first generates Iki's secrets straight into Secret Manager and sets
Cloud SQL's `postgres` password. The second creates the two database roles with their passwords
(ADR 0025), and stores Cloud SQL's CAs as the `iki-database-ca` Secret.
The third has External Secrets copy each secret into namespace `iki`,
refreshing hourly.

## 5. Iki

The production root locks a separate Cloud Logging bucket for Iki's audit
stream. Set `log_retention_days` before creating it. Locking is permanent.
Use `audit_archive = { locked = false }` only for disposable tests. After
installation, [verify the locked route](../../../docs/disaster-recovery.md#read-the-independent-audit-stream).
Once recovery readers can see its checkpoints, set
`audit_archive = { verified = true }` and apply to exclude this stream
from `_Default`. Use the bucket view for operational queries.

```console
out helm_values > deploy/gcp/production/values-gcp.yaml
helm upgrade --install iki deploy/helm/iki --namespace iki \
  -f deploy/helm/values-production.yaml -f deploy/gcp/production/values-gcp.yaml
out gateway | kubectl apply -f -
```

`values-gcp.yaml` is what the infrastructure decided: the bucket, the
Secrets' names, the networks pods may reach. Change those in OpenTofu and
write it again. `values-production.yaml` holds the choices that are yours
(replicas, the egress proxy); pin the image by digest there.

The gateway output is Iki's load balancer: a Gateway at the address
OpenTofu reserved, an HTTPRoute to web pods, and GKE's policies for its
TLS policy (1.2 or later, modern ciphers), its health check and Cloud
Armor. Point your DNS name at `out load_balancer_address`; Google issues
the certificate once it resolves there, which takes up to an hour. With
`internal`, the load balancer serves the certificate you uploaded, and a
private zone already names it inside the VPC (`internal_dns`), so backend
workers and the VM tier's machines reach it; point your own network's DNS
at the address too. Then open the one-time setup link
`kubectl -n iki exec deploy/iki-web -- iki-server setup_link --operator "$USER"` prints.

OpenTofu set the bucket's CORS and lifecycle rules, which the server's
account can't change. `kubectl -n iki exec deploy/iki-web -- iki-server setup_storage --check`
checks them, with the bucket's versioning and default key.

## 6. Metrics, dashboards and alerts

Iki sends traces and metrics over OTLP to your collector: set
`otel.endpoint` in `values-production.yaml` (an OpenTelemetry Collector,
which can write to Google Cloud Managed Service for Prometheus and Cloud
Trace). With kube-prometheus-stack in the cluster, also set:

```yaml
monitoring:
  dashboards: { enabled: true } # for Grafana's dashboard sidecar
  alerts: { enabled: true, labels: { release: kube-prometheus-stack } }
```

Otherwise import `deploy/helm/iki/files/dashboards/iki.json` into Grafana
and load `deploy/helm/iki/files/alerts.yaml` as a rules file. ADR 0098 lists
the metrics and what each alert means.

## Recovering

For a restore within the region, first
[fence the deployment](../../../docs/disaster-recovery.md#fence-the-deployment).
Use `gcloud sql instances clone --point-in-time` to recover to the chosen
moment in the Cloud SQL recovery window, 35 days by default. Point Iki's
database secrets at the clone and refresh them in Kubernetes. Use the
[earlier file versions](../../../docs/disaster-recovery.md#recover-earlier-file-versions)
in the same bucket where needed and
[verify the restore before resuming writes](../../../docs/disaster-recovery.md#verify-before-resuming-writes).
Use `--set recoveryMode=true,recoveryVerificationOnly=true` if you need Helm to update the web Deployment's
configuration for the check.

### Recovering from a lost region

Follow the [recovery standby runbook](../../../docs/recovery-standby.md).
As recovery administrators, confirm the source is drained or unreachable,
detach the standby and convert it to private regional serving. Set
`recovery.database` to the recovery instance and its private endpoint and
CIDRs. Rebuild the cluster from the pinned release, using recovery-owned
serving secrets and files. Verify before switching DNS and keep dispatch paused
until reconciliation clears it.

## Tearing it down

For a test deployment, or one decommissioned once its records are kept elsewhere:

```console
deploy/gcp/scripts/teardown.sh acme-iki-production iki-production --bootstrap
```

It uninstalls Iki and External Secrets first, so the load balancer GKE made for the
Gateway goes, and deletes any machines, disks and images the VM tier left. Then it
turns `deletion_protection` off (the cluster, the database and the secrets), empties
the files bucket, with soft delete off so nothing waits there, destroys this root, and
deletes the database's retained backups. Cloud KMS keys and key rings can't be deleted:
OpenTofu forgets them, and the script stops each key's rotation and schedules every
version's destruction, 30 days out. `--bootstrap` then does the same for the
bootstrap's state bucket and key, keeping the APIs on. Cloud Logging deletes the log
bucket after 7 days, and IAM the custom roles; their names can't be reused until then.

If an install stopped after the bootstrap but before this root was ever applied,
`--bootstrap` tears down what there is without this root initialized. It goes ahead
only when the bootstrap's bucket has no state of this root. If it holds some, or
can't be listed, initialize this root first.

## Checking it

`make check-infra` plans this root against a mocked Google provider and
checks the chart's values it writes. The chart's own tests render the
chart with those values (`tests/helm-values.yaml`) and
`values-production.yaml`, so a change to either that the chart can't take
fails there. OpenTofu's tests can't import, so a recovery's imports are
checked only for the names they expect; the database and storage modules'
tests check adopting what they import.

## Independently administered recovery

Run [`deploy/gcp/recovery-standby`](../recovery-standby) in the recovery
project. Seed it from the source's quiet window, then verify native apply and
the recovery-owned vault. Follow the
[standby runbook](../../../docs/recovery-standby.md) for promotion and historical
restore.

The independent [file and release copies](../recovery-copies/README.md) use
the separate `recovery-copies` root. Pass its `source_configuration` as
`recovery_copies` and enable its file replication job. Put each release's
images and secret versions in the recovery project before depending on it.

## A restored database

For a local rollback, set `restored_database` to the source instance, clone
name and RFC 3339 cutoff. [Fence the deployment](../../../docs/disaster-recovery.md#fence-the-deployment).
Run the command in `restore_database`, remove the failed instance's database
address from the production OpenTofu state, and apply to adopt the clone. Keep
the failed instance for reconciliation. On a regional recovery, attach the
recovery-side serving instance through `recovery.database` and keep its
existing recovery state.

## Idle activation

See [Wake idle web and managed workers](../../../docs/idle-activation.md) for the Helm, routing and autoscaler settings.

## Upgrade preflight for stock images

Deployments that use only built-in plugins can record an empty deployment lock
with the verified published server image. Follow
[Preflight an Iki upgrade](../../../docs/upgrade-preflight.md#deploy-with-only-the-built-in-plugins)
for a fresh install or to reconcile the exact image already serving your database.

## PostgreSQL versions

This configuration uses the database module's PostgreSQL 18 default. For an
existing PostgreSQL 17 deployment, pin `database_engine_version` to `"17"` before applying
module updates. Use the [PostgreSQL upgrade procedure](../../../docs/postgresql-versions.md)
when scheduling the move to 18.
