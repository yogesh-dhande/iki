# Iki on AWS

Reference OpenTofu modules for running Iki in your own AWS account
([ADR 0097](../../docs/adr/0097-reference-aws-infrastructure-in-opentofu.md)).
They use the AWS provider alone, no third-party modules, so your platform
team can read and qualify every resource they make.

| Module                         | What it makes                                                                                                              |
| ------------------------------ | -------------------------------------------------------------------------------------------------------------------------- |
| [`network`](modules/network)   | A VPC over two to four zones: public, private and database subnets, NAT gateways, flow logs, endpoints                     |
| [`cluster`](modules/cluster)   | EKS with private Bottlerocket nodes: a system pool, and dedicated pools for runs and GPUs                                  |
| [`database`](modules/database) | RDS PostgreSQL, Multi-AZ, encrypted, TLS only, pgaudit, 35 days of point-in-time recovery, backups copied to the DR region |
| [`storage`](modules/storage)   | The files bucket: versioned, encrypted, private, TLS only, access logged, every version replicated to the DR region        |
| [`access`](modules/access)     | An IAM role for each pod that calls AWS, bound by EKS Pod Identity, each allowed only what it uses                         |
| [`secrets`](modules/secrets)   | Secrets Manager entries for Iki's secrets, encrypted and replicated to the DR region, with no values in OpenTofu's state   |
| [`vm-tier`](modules/vm-tier)   | The VM tier's machine role and instance profile, their disks' key, and a security group that lets nothing in               |
| [`fsx`](modules/fsx)           | Optional: FSx for Lustre for shared reference data, encrypted, root squashed, a bucket linked read-only                    |

[`production`](production) puts them together into one deployment, with
the chart's production values, and its README is the runbook: from an
empty account to Iki serving, in five steps. [`bootstrap`](bootstrap)
makes the bucket and key its state is kept in, first.

The database, storage and secrets modules take two AWS providers: the
default one, and `aws.dr` for the disaster-recovery region their copies go
to. After losing a region, `production` stands Iki up again in the DR
region from those copies, with `recovery` set
([the disaster-recovery runbook](../../docs/disaster-recovery.md)).

For a single owner, use the [personal bootstrap instructions](../../docs/operator-bootstrap.md#personal-passkey-setup)
after the deployment has migrated. The usual organization setup uses OIDC
or SAML.

## Secrets

OpenTofu makes the Secrets Manager entries, never their values.
`scripts/put-secrets.sh` generates the values straight into Secrets
Manager, and `scripts/create-database-roles.sh` creates the database's two
roles with them. Recovering from a lost region,
`scripts/recover-secrets.sh` copies them from their replicas instead.
None of them overwrites what exists, so each is safe to run again. External Secrets then copies the secrets into the cluster, with the
role the `access` module gives it. The production runbook runs all three.

## What they promise

- Nothing has a public address but load balancers and NAT gateways. The
  Kubernetes API is private unless you list networks that may reach it.
- Each purpose has its own customer-managed KMS key, rotated yearly.
- Logs are kept: VPC flow logs and every EKS control-plane log, encrypted.
- Pods can't take a node's role (IMDSv2, one hop), and a node's role can
  only join the cluster and pull images.
- NetworkPolicies are enforced (the VPC CNI's network policy agent).
- The database reaches back 35 days to any minute, and its backups are
  copied to the DR region, so losing the region loses at most 30 minutes of
  data; with a read replica there (`database_replica`, ADR 0368), about 5. No
  password of its master user is kept anywhere: it signs in with IAM tokens
  alone (ADR 0371).
- Every version of every file is replicated to the DR region.
- Each pod that calls AWS has its own role: web, task runners and the
  maintenance job reach only the files bucket under Iki's prefix (and read
  registered locations); the provisioner starts, tags and ends only
  machines, disks and snapshots carrying its deployment's tag (ADR 0074,
  0076); External Secrets reads only this deployment's secrets. Backend
  workers and runs get no role.
- The VM tier's machines can only pull their images, and their security
  group lets nothing in.
- Plugins' code runs on its own nodes. Pools other than `system` are
  tainted `iki.ikisci.org/pool=<pool>:NoSchedule`. Give backend workers
  and compute templates the pool's node selector and toleration, which the
  cluster module's `node_pools` output lists.

## Checking them

```console
make check-infra
```

It runs `tofu fmt`, `tofu validate` and `tofu test` for each module and
root, then
Checkov's AWS checks. The tests run against a mocked AWS provider, so they
need no account or credentials: they check what would be applied (a
database subnet has no route out, the API isn't open to the internet), not
that AWS accepts it. Each check Checkov skips says why, in the code.

The AWS provider is pinned in each module's `.terraform.lock.hcl`, with
checksums for Linux and macOS.

That AWS accepts it is what the live test checks, on request only:

```console
IKI_AWS_ROLE_ARN=<role> IKI_AWS_TOKEN_COMMAND=<command> make check-aws-live
```

It acts as the role, assumed with a web identity token the command prints
(no AWS keys, and none of your AWS configuration). It follows the
production runbook in the role's account, small (two `m7i-flex.large`
system nodes, a runs pool from none to one, a Multi-AZ `db.t4g.small`, one
NAT gateway), served only by an internal ALB named in the VPC's private
zone; checks Iki's readiness, the setup link, a project and entity, a file
through presigned URLs, a backend worker's run through the ALB, the bucket,
the ALB and the database's private TLS; then always tears it down with
`scripts/teardown.sh` and fails if anything of its own is left but what AWS
keeps (KMS keys pending deletion, and the service-linked roles AWS makes
for its services). It bills the account a few US dollars, stops at two
hours whatever it's doing, and never runs on CI. Last, it reports what the
run cost at list prices (`make aws-live-cost` does again;
`ESTIMATE=1 make aws-live-cost` prices a run before it). Its settings are
in `tests/test_aws_live.py`; what it shares with the Google Cloud one is in
[`../live`](../live).

It doesn't run on every commit. Run it when `make live-due` says AWS is
due: something it tests (`deploy/aws/`, the chart, the images, the server's
AWS code, the harness; `live_runs.py` lists them) changed since its last
passing run. A lockfile change counts when an image's
shipped dependencies change or the comparison fails. The report explains
which packages changed and which lockfiles it ignored.

A run that passes whole, of a clean tree, appends to
`deploy/live-runs.json`: commit it. A release tag needs one, of a commit it
descends from with nothing it tests changed since
([the release gate](../../docs/supply-chain.md#before-a-release)).

## What to know before you rely on them

- **Expired files stay in the DR copy.** Iki deletes an expired artifact
  or bundle by deleting every version of it (ADR 0068, 0096). S3 doesn't
  replicate deleting a version, by design, so the copy in the DR region
  keeps it. Where an expiry must reach every copy, delete it there too.
- **S3 access logs use S3-managed keys.** S3 delivers access logs only to
  buckets encrypted that way; everything else has a key of its own.
- **The VM tier's machines reach only the VPC, S3 and DNS.** Give them an
  address for Iki's server inside the VPC (`vmTier.serverUrl`), or list
  more networks in `extra_https_cidrs`. A public registry's images need its
  networks there too, through the NAT gateways.
- **The first spot machine needs EC2's spot service-linked role**, which
  an account makes once: `aws iam create-service-linked-role
--aws-service-name spot.amazonaws.com`.
- **FSx squashes root.** Make `/iki` for runs' user (UID 10001) from a
  machine listed in `root_squash.except_nids`, then take it off the list.
  A linked bucket encrypted with a KMS key must let FSx use that key.

## Moving the application database

Follow the [verified database cutover](../../docs/database-cutover.md) runbook to seal the source, verify a database-scoped copy and confirm the web reconnect before resuming writes. Keep the same pinned image, keys and versioned storage during the move.
