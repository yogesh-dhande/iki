# 0360. A signed installer runs Iki on one machine

- Status: Accepted (the installer runs the first-party server image, with every first-party plugin, amended by [0400](0400-a-one-machine-installation-runs-every-first-party-plugin.md); the machine's memory includes the worker that runs actions, amended by [0402](0402-a-one-machine-installation-runs-backend-actions-on-its-own-worker.md); the installation keeps the proof of each release it runs, amended by [0424](0424-an-installation-keeps-the-proof-of-each-release-it-runs.md))
- Date: 2026-12-04
- Amends: [0014](0014-kubernetes-only-deployment.md) (one machine runs Iki on single-node Kubernetes)
- Builds on ADR 0002,
  [0350](0350-deployment-preflight-checks-one-upgrade-hop.md),
  [0358](0358-personal-setup-uses-a-passkey-for-one-owner.md) and
  [0359](0359-support-two-postgresql-majors.md).

## Context

A lab can run Iki on one server before it needs a larger deployment.
A person can use the same software on a laptop with a passkey. Both
installations need the same record history, upgrade checks and restore
evidence as other Iki deployments.

## Decision

### Release and verification

Publish a versioned installer archive with each Iki release. It contains
a Python 3 command, the packaged Iki Helm chart, the release manifest and
the installer dependency lock. The release workflow attests the archive.
Before extraction or execution, verify its GitHub build provenance for
the Iki repository, the exact release workflow and the selected tag.
Publish a checksum for checking a copied download. The manifest binds the
Iki server image digest to its migration anchor. Pin the chart and every
image the installer applies to verified bytes or a digest. An installer
release and the Iki release it installs are identified together.
See [Verify an Iki release](../supply-chain.md).

The extracted directory is one Python package. `install.py` registers it
when run as a script, including in isolated Python mode, and shares its
module with the preflight, backup and upgrade commands.

As with the PostgreSQL window in ADR 0359, the installer supports the
newest qualified k3s minor and its immediate
predecessor while both receive upstream fixes. Initially 1.36 is the only
qualified minor. New installations use the newest qualified minor.
Existing installations can stay on the previous minor while it remains
supported. Pin the full patch, publication date and SHA-256 for each
architecture in the dependency lock. Packages, binaries and images must
have been published for at least 72 hours when qualified.

Qualifying the next minor requires upstream support, compatibility with
the Iki chart, CloudNativePG and the bundled ingress and storage, passing
installer checks for both minors in the proposed window, and a rehearsal
of the one-minor upgrade and recovery. Announce the change and the last
supported dates in advance. The release that adds the newly qualified
minor drops the oldest one and records both changes in the release notes.
Record the earliest published end of maintenance fixes for that k3s
minor or its Kubernetes base in the signed lock. If upstream support
ends first, retire that minor and narrow the window
until the replacement is qualified. The installer refuses a fresh
installation with an expired pin and refuses an Iki upgrade on a cluster
outside the supported window. Keep the existing installation running and
direct the operator to the verified backup and sequential k3s upgrade
procedure. Never advance k3s automatically or skip a minor. Ship the
pinned binary and settings with a verified systemd unit.
See [k3s manual upgrades](https://docs.k3s.io/upgrades/manual),
[Kubernetes patch releases](https://kubernetes.io/releases/patch-releases/) and
[CloudNativePG release support](https://cloudnative-pg.io/docs/1.31/supported_releases/).

### Platforms and install

Use Ubuntu Server 24.04 LTS with systemd on x86-64 and arm64. Qualify each
architecture on a fresh machine before publishing it as supported.
Personal mode uses the same Linux installation. On Apple silicon macOS,
use [Lima](https://github.com/lima-vm/lima) (Apache-2.0) with the platform's
Virtualization.framework. Lima manages a stock Ubuntu VM and supports
explicit loopback forwarding and mount controls. On x86-64 Windows 11,
use a dedicated Ubuntu instance under [WSL 2](https://github.com/microsoft/WSL)
(MIT) with systemd. WSL 2 is maintained with Windows and supports the Linux
kernel and systemd services the installer needs. Use the platform
virtualization features already available on each host and keep guest
settings scoped to the Iki instance. Qualify both host and guest pairs
independently of native Linux. [ADR 0376](0376-laptops-run-personal-iki-in-a-managed-linux-guest.md)
builds this as `iki-personal`, a host tool for macOS and Windows.

Ubuntu's apt daily jobs can re-execute systemd. Preflight verifies the
installed `apt.systemd.daily` protocol and resolves `Dir::State` through
`apt-config`. The installer checks it again for each group of service
changes. Take the daily job's own exclusive `flock` on `daily_lock` for
those changes, after Iki's lock. Release it before waiting for cluster
readiness, contacting the backup repository or taking recovery points.
The kernel releases it on process exit, including interruption. Leave
timers, services and package manager locks alone. Record when the daily
protocol cannot be verified.

Use one controller for service changes. A lost reply permits read-only
checks of systemd's current state and monotonic transition times. Require
fresh evidence for every affected unit, including a successful exit for
a completed one-shot job. Stop on uncertainty. Replaying a start could
take a second recovery point.

Require an explicit configuration for the public origin, access mode and
storage choices. A read-only preflight checks OS and architecture, usable
CPU, available memory and disk, required ports, DNS and the chosen TLS
mode. It reports the proposed versions and components, storage choices and
listeners in human-readable and machine-readable form. It reads
system state and queries DNS without creating files, binding sockets,
downloading packages or changing services. It checks the volumes on which
data will live. Begin qualification
at 4 CPUs, 8 GiB of available RAM and 40 GiB of available data space and
record the tested footprint. The machine's RAM also sizes the bundled
database, by one rule for every machine (see
[Implementation of the database's memory](#implementation-of-the-databases-memory)). A failed check gives the operator a way to correct it.
Reserve one installer-managed cluster, release and data directory on
a machine. Refuse to adopt resources with a different identity. Lock
mutating commands and keep a root-readable record of completed steps and
the installed artifact digests. A retry resumes work for that installation.

Preflight and install report the bundled scanner's ceiling and oversize
policy. The operator can raise the ceiling within ClamAV's supported range
or explicitly allow larger objects with the audited exception in
[ADR 0216](0216-files-wait-for-a-scan.md). A deployment that needs a custom
scanner adapter supplies its own server image through the Helm chart.

Install one k3s server and the production Iki Helm chart. The tasks pod
inherits the chart's 512 MiB memory request and 1 GiB limit so issuing
an owner invitation can run alongside the task worker. Use a durable
local volume for a single CloudNativePG PostgreSQL instance, or accept a
reachable external PostgreSQL in Iki's qualified window. Use the chart's
separate migrator and restricted application roles with CA-verified TLS.
An external database's operator also gives a role that reads every table
and writes none, for upgrade preflight.
Use a durable volume for the bundled, versioned SeaweedFS S3 gateway, or
use an external versioned bucket with scoped access and a trusted
endpoint. An external database or bucket remains under its operator's
control. Qualify restart and persistent-volume behavior, direct browser
uploads, and reading an earlier object version. With bundled storage,
expose the S3 gateway on its own HTTPS hostname for a server or a
separate loopback port for personal mode. Keep the signed object path and
host intact through ingress.

Use the k3s ingress controller for TLS with an institution-supplied
certificate and key or Let's Encrypt through cert-manager and HTTP-01.
Public DNS and ports 80 and 443 must work for HTTP-01. Check the certificate
chain and hostname before reporting readiness. Give the operator an
explicit private path for the bootstrap configuration and use Iki's
existing OIDC or SAML operator bootstrap Job. A usable install reaches
readiness with the chart's network policies, verified database TLS and
a working file path. Limit host ingress to the selected application
ports and the operator's existing administration access.

### Backup and upgrade

Write encrypted backup artifacts to an operator-selected disk directory,
mounted share or versioned object bucket. Include the database, the
selected file and receipt versions and hashes, the release and plugin
identities, and the deployment key versions. Keep the secrets needed
to recover in an encrypted recovery envelope or a separately recoverable
secret store. Use a distinct backup destination and keep backup and
retention credentials scoped to it. A directory on the machine gives a
local restore point. Recovery from disk loss needs a copy off the machine.

The restore command recreates the database in an isolated target with
outbound work fenced. It verifies schema, key use and each referenced
object version with Iki's restore commands. It records the result in
backup health and archives the evidence with the backup. A backup becomes
eligible for an upgrade only after verification with the source build.

A single upgrade command selects a signed candidate, observes the exact
running source, and checks the release path and migration preflight for
one hop. It stops before replacing the workload if preflight refuses.
It fences writes, takes and verifies a recovery point, and submits the
approved report and one-use evidence to the migration Job. It keeps the
previous chart and build, configuration, keys and object versions until
the rollback window closes. After apply starts, a rollback restores the
verified source data and file versions and previews the previous build
before enabling writers. A Helm revision alone cannot reverse a schema
change. After new writes are admitted, restoring the old point is a
separate recovery decision. For an external database, the installer takes
and verifies the point the same way. Before apply, the operator provides an
empty restore target on the same server and the server's free space.
See [Upgrade preflight](../upgrade-preflight.md),
[Disaster recovery](../disaster-recovery.md) and
[Verified database cutover](../database-cutover.md).

### Personal access and moving work

Give a personal installation one owner through the existing passkey
bootstrap. Issue the invitation as a one-time link, printed only to the
operator's terminal or written to a private file, and use a stable browser
origin. On a laptop, bind the application and file gateway to
loopback. The managed guest has its own disk and explicit loopback
forwarding, with automatic forwarding and shared home mounts disabled.
Qualify that another machine cannot connect and that the same passkey
works after restarting the guest. On a server use an SSH tunnel to that
loopback origin or a stable hostname with TLS. Keep static credentials,
invitation codes and private keys out of URLs and logs. Keep object
query strings out of ingress logs.

Offer sample data explicitly at setup and use the same seeds as the
development checks. Place it in its own project and registry, excluded
from the registry choices for new projects. The owner can archive it
through normal project operations. Keep both behind when exporting work.

Move the owner's work with signed bundles and the destination's existing
reviewed import. Verify the destination's schema and trust configuration,
preserve revisions and their attribution, and carry file bytes, runs,
signatures and provenance as the bundle format specifies. Show unresolved
outside references in the plan and report any that need attention before
apply. Scope the move to the selected real work. Identity setup on the
destination is separate from the data transfer.
See [Bundles with history](0096-bundles-carry-entities-between-deployments-with-their-history.md).

### Delivery slices

1. **Signed package and preflight.** Package and attest the installer in
   release CI. Add the read-only Ubuntu preflight, dependency lock and
   verification guide.
2. **Linux server install.** Install k3s, the stock chart, bundled or
   external PostgreSQL and object storage, TLS, and OIDC or SAML bootstrap.
3. **Backup and verified restore.** Support disk, share and bucket targets,
   isolated restore verification, and recorded backup health.
4. **One-command upgrade.** Use the existing preflight and one-use verified
   recovery point. Test refusing an unsupported hop and rolling back after
   a failed migration or rollout.
5. **Personal installation.** Use the Linux install directly or via the
   managed laptop guest, loopback access, passkey bootstrap and optional
   sample data. Provide setup inputs and status for the wizard.
6. **Move personal work.** Export and preview a signed bundle on another
   deployment while preserving history and leaving sample data behind.
7. **Agent setup guide.** Ship an agent skill and a docs page for checking
   the machine, installing Iki and verifying the result.

Each slice has an automated regression check. Nightly runs the archive on
fresh amd64 Ubuntu 24.04 guests. Weekly on main and for verified release
candidates the same QEMU driver runs four arm64 guests in parallel with
`--parallel`. They share a build and require KVM because software emulation
can exhaust the installer deadlines. The guests isolate port checks from
listeners on the host. For installer pull requests, run the same drill
with `scripts/ci/test-installer-vm.sh` on a test VM as part of the local gate.
The server install slice extends that drill to install Iki and verify readiness.
Obtain approval before using a live cloud VM. Exercise successful restore
and upgrade rollback as part of qualification. Setup pages consume the
installer and server interfaces in a separate change.

## Consequences

The installer uses the same application and recovery contracts as Iki's
other deployments. One machine is one failure domain. An administrator
still needs off-machine backups for recovery from machine loss, and
moving to another deployment uses the existing bundle trust boundary.

## Implementation of the server install

`install.py install` takes the preflight's options, with `--access` naming
organization or personal access, and the private inputs for the bootstrap,
external services, ACME and registry mirrors. It runs the full preflight
before a new installation and refuses private inputs that other users can
read. The record in `/var/lib/iki-installer` holds the installation's
identity and a fingerprint of its choices and release. A rerun with another
fingerprint is refused. An upgrade changes the release, and
`install.py change-settings` changes external services' settings
([ADR 0393](0393-one-command-changes-external-services-settings.md)). A
marker in the data directory identifies the installation, and the
installer refuses k3s, firewall files or data it did not create. It also
refuses to replace a file it wrote that was later changed.

k3s runs from the pinned binary and its pinned system image archive, with
encrypted Secrets, its data under the Iki data directory, and no local-path
provisioner. Bundled PostgreSQL and object data use retained local
persistent volumes bound to their claims. An nftables table drops traffic to
the API server, kubelet, VXLAN and node ports from other machines and
leaves all other host rules alone. Replies to the machine's own connections
pass on any port, since flannel masquerades pods' traffic to random ports,
cluster ports among them. Every image is pinned by digest, so
registry mirrors only change where layers come from.

Pods reach the bundled S3 gateway at its public HTTPS name, which CoreDNS
rewrites to the ingress controller, so the host and signature are the same
for the server and the browser. A store certificate from an internal CA is
trusted through the chart's `files.caSecret`. The installer runs the chart's
migration hook. If an install was interrupted after Helm started Iki, the
installer clears the incomplete release without hooks. The next install
skips the hooks only when the earlier migration Job succeeded with the same
image. A failed first migration recreates a never-used bundled database. On
an external database, the installer stops and the operator restores the
database to empty.

The operator bootstrap runs with `operator_bootstrap` in the server pod,
using the documented path from the server, rather than as a Helm hook Job.
A failed or interrupted bootstrap can then be retried by rerunning the
install, without another Helm release. Personal access on a server uses the
passkey invitation file of ADR 0358. Loopback access and the managed laptop
guest are delivered with personal installations.

Readiness requires every deployment to be available, Iki's readiness
endpoint over HTTPS with the certificate chain and hostname verified
through the machine's ingress, Iki's deployment checks, two signed uploads
returning versions and a read of the earlier version. A completed install
writes a read-only receipt with the release, file and dependency hashes,
choices, preflight results, each step's evidence and the files written.
The fresh-guest drill interrupts the first install during the Helm release,
resumes it, enrolls the owner's passkey, writes and reads a notebook entry,
and reads it again after k3s restarts. Backup health uses the `installer`
provider, which says that no backups are configured until the backup slice
reports them.

## Implementation of the database's memory

The bundled PostgreSQL gets the machine's RAM that everything else leaves
it. Its pod's memory limit is `MemTotal` less 6.5 GiB, rounded down to
256 MiB, so that a kernel update that changes `MemTotal` by a few MiB
rarely changes the database. `MemTotal`, not `MemAvailable`, is the input:
it is the same at install, at every upgrade and on a resumed run, whatever
is running. The 6.5 GiB is three parts:

| Part                    | Reserve | What it holds                                                                                         |
| ----------------------- | ------- | ----------------------------------------------------------------------------------------------------- |
| Ubuntu and k3s          | 1.5 GiB | The OS, k3s, CoreDNS, Traefik, metrics-server, the CloudNativePG operator and cert-manager            |
| Iki's own pods          | 3 GiB   | Web, tasks, ClamAV with its signatures (1,500 MiB requested) and SeaweedFS: their requests, 3,068 MiB |
| The restore test's pods | 2 GiB   | Its database at the floor (1 GiB requested), its object store and the pod that verifies the copy      |

A reserve is what those pods hold, not their limits. Limits on one machine
overcommit by design: their sum, 8.75 GiB without the database, is more
than the smallest machine. The database's limit is its own ceiling, and the
reserve is what still stands beside it when it fills that ceiling. The
database gets at least 2 GiB, the size every drill qualified before
sizing. So the smallest machine has 8.5 GiB of RAM, and preflight and an
upgrade refuse a smaller one with the numbers: "This machine has 7.7 GiB of
memory, and Iki needs 8.5 GiB: 6.5 GiB for Ubuntu, k3s, Iki's own pods and
its restore test, and 2 GiB for its PostgreSQL. Add memory, or use a larger
machine." Preflight's 8 GiB of `MemAvailable` still applies. A machine
sold as 8 GiB has about 7.7 GiB once its kernel starts, so the smallest
practical machine has 9 GiB or more.

The settings follow from the limit, with the guidance PostgreSQL ties to
each:

- `shared_buffers` is a quarter of the limit, up to 8 GiB. PostgreSQL's
  [starting point](https://www.postgresql.org/docs/18/runtime-config-resource.html#GUC-SHARED-BUFFERS)
  on a dedicated server is 25% of its memory, and it relies on the kernel's
  cache for the rest. CloudNativePG gives the same ratio for a container
  ([resource management](https://cloudnative-pg.io/docs/1.30/resource_management/)).
  The cap holds the kernel's page tables for shared memory in check: without
  huge pages, each backend that touches all of shared_buffers maps it in 4 KiB
  pages, 2 MiB of page tables per GiB, charged to the pod.
- `effective_cache_size` is three quarters of the limit: shared_buffers and
  the kernel's cache of the database's files, which the pod's limit bounds
  ([effective_cache_size](https://www.postgresql.org/docs/18/runtime-config-query.html#GUC-EFFECTIVE-CACHE-SIZE)).
  It allocates nothing. PostgreSQL's 4 GB default overstated a 2 GiB pod.
- `work_mem` is what's left beside shared_buffers, divided by four for
  each of the 100 connections, between PostgreSQL's 4 MB and 64 MB, the
  test server's value that Iki's performance and scale budgets are
  measured with. A query can run several sorts and hashes at once, each
  with work_mem, and a hash twice that (`hash_mem_multiplier` 2), on every
  connection ([work_mem](https://www.postgresql.org/docs/18/runtime-config-resource.html#GUC-WORK-MEM)).
  `max_connections` stays at CloudNativePG's and PostgreSQL's 100.
- `maintenance_work_mem` is a sixteenth of the limit, between PostgreSQL's
  64 MB and 1 GiB. It speeds index builds, as in restoring a dump, and
  vacuum, and each of the three autovacuum workers may use as much
  ([maintenance_work_mem](https://www.postgresql.org/docs/18/runtime-config-resource.html#GUC-MAINTENANCE-WORK-MEM)).
  `autovacuum_work_mem` keeps its default, which uses this value.
- `max_wal_size` is twice shared_buffers, between PostgreSQL's 1 GB and the
  test server's 4 GB. Larger shared_buffers need a larger max_wal_size, so
  that checkpoints spread their writes (the shared_buffers guidance above).
  `wal_buffers` keeps its default, 1/32 of shared_buffers.
- The pod requests shared_buffers and 512 MiB more, what the database
  holds for certain. Under memory pressure the kubelet evicts pods using
  more than they requested first, and a larger request lowers the OOM score
  Kubernetes gives the database's processes
  ([node-pressure eviction](https://kubernetes.io/docs/concepts/scheduling-eviction/node-pressure-eviction/)).

| Machine  | Database limit | Request   | shared_buffers | effective_cache_size | work_mem | maintenance_work_mem | max_wal_size |
| -------- | -------------- | --------- | -------------- | -------------------- | -------- | -------------------- | ------------ |
| 8.5 GiB  | 2 GiB          | 1,024 MiB | 512 MB         | 1,536 MB             | 4 MB     | 128 MB               | 1,024 MB     |
| 9 GiB    | 2.5 GiB        | 1,152 MiB | 640 MB         | 1,920 MB             | 4 MB     | 160 MB               | 1,280 MB     |
| 16 GiB   | 9.5 GiB        | 2,944 MiB | 2,432 MB       | 7,296 MB             | 18 MB    | 608 MB               | 4,096 MB     |
| 32 GiB   | 25.5 GiB       | 7,040 MiB | 6,528 MB       | 19,584 MB            | 48 MB    | 1,024 MB             | 4,096 MB     |
| 38.5 GiB | 32 GiB (cap)   | 8,704 MiB | 8,192 MB       | 24,576 MB            | 61 MB    | 1,024 MB             | 4,096 MB     |
| 64 GiB   | 57.5 GiB       | 8,704 MiB | 8,192 MB       | 44,160 MB            | 64 MB    | 1,024 MB             | 4,096 MB     |
| 256 GiB  | 249.5 GiB      | 8,704 MiB | 8,192 MB       | 191,616 MB           | 64 MB    | 1,024 MB             | 4,096 MB     |

The restore test's database is the floor's, 2 GiB, on every machine: it
restores one copy and checks it, beside the running database.

The install applies the Cluster with its resources and every parameter Iki
sets, these and the log settings of
[ADR 0395](0395-postgresqls-server-log-keeps-record-values-out.md), and
waits until the primary runs in a pod with that limit, with each parameter
in effect and none pending a restart. The install's record and receipt keep
what it applied. Every upgrade computes the settings again: the resources
from the machine and the parameters from the new release. When they differ
from the running Cluster's, the upgrade plans them as a component change,
"PostgreSQL settings 2.00 GiB, shared_buffers 128 MiB, 0 of 11 settings →
9.50 GiB, shared_buffers 2432 MiB, all 11 settings", applied after the
restore test while Iki is paused, before CloudNativePG's own change. So a
release that changes a parameter reaches a machine whose memory didn't
change. The comparison covers the parameters Iki sets: CloudNativePG's webhook
writes its own defaults, such as `archive_mode` and `wal_level`, into the
spec beside them, and those stay the operator's. CloudNativePG reloads PostgreSQL for a parameter that needs no
restart, and restarts the primary once for a new limit or a parameter that
does, into a pod with the new limit and the settings sized for it
together, so PostgreSQL never runs with buffers for a larger pod than its
own. An upgrade that stops before Iki changes puts the previous settings
back, as it puts back every component. One that rolls back after the
migration keeps the new ones, as it keeps the other components. The same
machine and release compute the same settings, and their upgrades restart
nothing for them. Installations from before sizing have PostgreSQL's
defaults in a 2 GiB pod, and their next upgrade applies the settings. A
smaller result never goes below the floor, and a machine below the minimum
is refused before anything changes.
The sizing was checked under load at the floor and at the cap: PostgreSQL
18.6 in a container whose memory cgroup is the pod's limit, with the
settings above, `fsync` on as in production, and Iki's 10M-record import
running beside `make check-performance`'s budgets on a second database in
the same server. At 2 GiB the budgets passed during the import, the
cgroup's peak reached its limit with the kernel's cache, and nothing was
killed for memory: shared_buffers and the backends held under 1 GiB of it.
The import itself was bound by reading its tables back through a 2 GiB
cache, writing 4,073 entities a second, and was stopped after two hours in
its one transaction. At 32 GiB, shared_buffers 8 GiB, the import finished,
writing 17,232 entities a second, and the budgets passed during it. On the
installer drill's 8.7 GiB guest, sized at the floor, the machine kept at
least 4.6 GiB available through the install, the restore tests and the
upgrades, with no out-of-memory kill; ClamAV peaked at 1.8 GiB, web at
550 MiB, tasks at 520 MiB and PostgreSQL at 290 MiB.

## Implementation of backups and the restore test

`install.py backup configure` takes a directory, an `nfs://` or `smb://`
share, or an `s3://` bucket, with any credentials in a private file. It
mounts a share with a systemd mount unit (`nosuid`, `nodev`, `noexec`, and
SMB 3 with encryption) and keeps credentials in `/etc/iki/backup`, readable
only by root. It writes a test file to a directory or share and checks room
for the first point. A bucket's capacity is its provider's. `install` takes
the same options and configures backups as its last step. An external
database is backed up too, as [External PostgreSQL](#implementation-of-external-postgresql)
describes. A failed reconfiguration puts the earlier configuration back.

The repository is restic's, pinned like the other tools. restic encrypts on
this machine, so a share or bucket only ever holds ciphertext, and it
handles every target with one format, retention and locking. The key is
generated on this machine and handed to the operator once, as a recovery kit
in a new private file. It never appears in a command line, a log or the
installation record: commands receive it and bucket credentials through
their environment.

A recovery point is up to three restic snapshots tagged with one point ID:

- the database, as a custom-format `pg_dump`, taken just after an
  `iki-server prepare_recovery_point` marker;
- the object versions written since the previous point, as one tar archive
  streamed from a pod built from the web Deployment, reading the bucket as
  Iki does. Uploads in progress are skipped, as the recovery copies skip
  them;
- the point itself: the marker, the times, the release, the size of each
  part, the three key Secrets and their fingerprints, and every object version
  the point needs with the archive that holds it.

The database is copied whole rather than as continuous WAL. The CloudNativePG
backup plugin only writes to object stores, encrypts only on the store's
side and needs cert-manager. A logical dump reaches every target, encrypted
before it leaves the machine, so the recovery point objective is the
schedule, hourly by default. The chart's recovery key versions are the
fingerprints of the key Secrets. Each point records them, and Backup health
fails its keys check when the latest point holds other keys.

Retention forgets points with restic's hourly, daily, weekly and monthly
policy, then the database copies, file archives and evidence that no kept
point names, and prunes once a day. A run that fails before its point is
complete leaves an archive no point names, so the next run archives those
versions again. If restic itself stays locked, the next backup retries
retention. Every run is reported through `iki-server record_backup`,
including failures with their stage. If Iki itself is down, the point
becomes late in Backup health.

`install.py restore-test` restores the latest point into the
`iki-restore-test` namespace. It runs its own CloudNativePG cluster and
SeaweedFS store on throwaway local volumes, with the point's keys. Network
policies admit only the verifier pod to them. The verifier reaches DNS, the
copy and HTTPS outside the machine for registered files, and never the
cluster's or the machine's addresses. The database is restored with
`pg_restore --exit-on-error`. The files are chosen with Iki's recovery
rule, the newest version at the point plus later receipts, and written to
the copy's bucket. The verifier runs the source image with the point's key
versions and runs `verify_recovery_point`, which checks the schema, the
keys and every referenced file version's bytes and signs the evidence.
`check_restore` gives how far the data reaches. The evidence and its file
manifest are archived as a snapshot of the point. `record_restore_test`
records a pass as a verified drill with its timings, or a failure with its
stage, which Backup health raises as an alert until a later test passes. The
namespace, volumes and directories are removed afterwards, also after an
interrupted test.

The lock order on this machine is installer, job (backup before restore
test when taking both), retention, then the restore point. The test picks
the latest snapshot and writes its ID under a process-held file lock before
releasing the retention lock. It holds the point through cleanup, evidence
and reporting, even if paused. Exiting releases it, including after a crash.
Retention holds the same short lock from planning through forgetting points
and their unused dumps, files and evidence. It checks the point lock without
waiting and keeps a locked snapshot alongside the upgrade points. The next
backup after release applies normal retention. Neither taking a backup nor
pruning needs the retention lock. These locks cannot protect a reader on
another machine.

systemd timers run backups (hourly by default, catching up after downtime)
and the restore test (weekly by default) from a verified copy of the
installer package. Each holds the installer's lock shared while it runs, so
it waits for an install or upgrade. An installer command waits up to an hour
for a running backup or restore test instead of cutting it off. Meanwhile, a
marker beside the lock holds back jobs that would start, and
`install.py restart` uses the same wait. A lock's holder is read from
`/proc/locks`, because trying a lock to find out would make a job starting at
that moment find it taken. A failed backup after a good one exits 75, and the
unit runs it again five minutes later (`Restart=on-failure` with
`RestartPreventExitStatus=1 2`, since a oneshot service can't force a restart
on one status). The same happens to a run killed by a signal, such as running
out of memory. A shutdown records the run it stops as a failure. A separate
timer, `iki-backup-after-boot.timer`, takes a point ten minutes after each
boot. It is never started by hand, because a timer started after its
`OnBootSec` has passed elapses at once. A report Iki couldn't take is queued and sent before the next
one, so Backup health counts every failed run.

The fresh-guest drill uploads a file, configures backups to a directory, takes
a point through the timer's service, fails a restore test on a damaged
repository and sees the alert, then moves backups to an NFS share and passes
again. It restarts Iki during a backup and checks that the backup finished
first. The drill runs outside the pull request gate, nightly and before an
installer change merges. It uses KVM where the host
offers it. Without KVM it falls back to QEMU's emulation, and the drill takes
one and a half to two hours there, so a KVM-capable host runs it much faster.

## Implementation of the upgrade

`install.py upgrade` runs as root from the next release's extracted package,
verified with the same attestation and checksum as an install. It holds the
installer's lock alone for the whole upgrade, so backups and restore tests
wait for it. Before anything changes, it checks that the package's chart
matches its `release.json`, that the release manifest's tag, version and
migration anchor match the server image, and that the image comes from the
installed image's repository. The package must be later than the installed
release by semantic-version precedence. The same release reports that it is
already installed, and an earlier one is refused with the advice to restore a
point. It refuses an installation whose Helm release isn't `deployed` with the
values the installer gave it, and one without configured backups. An
external PostgreSQL needs its operator's restore target and free space, as
[External PostgreSQL](#implementation-of-external-postgresql) describes. k3s moves forward at most one
minor version, and a PostgreSQL major version change is refused, as the
[PostgreSQL version guide](../postgresql-versions.md) handles it.

The preflight runs the candidate's own build. The installer renders the new
chart's migration Job with `helm template` and runs its pod spec as a
sleeping pod, without the wait container. The pod connects as
`iki_preflight`, a CloudNativePG managed role in `pg_read_all_data` whose
transactions are read-only by default. New installs create the role, and an
upgrade adds it to installations without it. The pod runs
`deployment_preflight` with the observed source build: every web pod's image,
and the version, build revision and plugin lock the running build reports.
The request includes the free space in the data directory and one database's
size of growth. A verdict other than an approval stops the upgrade with
Iki unchanged. `intermediates_required` names the first intermediate release
to install, and the stop is recorded as `deployment.upgrade_stopped`. The
approval is bound to the database server's address, so an upgrade that
restarts PostgreSQL to change components runs the preflight again afterwards.

Changes then pause with read-only mode, whose earlier reason, if any, is
restored at the end, and the maintenance and backup-health cron jobs are
suspended. The point is taken by the backup code with the installed release's
image and pins. Its marker names the upgrading operator, and the restore test
of that point must pass. The point is tagged as an upgrade's. Retention
keeps the points of the last three upgrades past its schedule, because the
schedule keeps one point an hour and the new release's first point would
otherwise drop it. Its evidence and the preflight report go into
immutable one-use Secrets that the chart's `migrate.preflightSecret` and
`migrate.recovery.evidenceSecret` name. The installer never sets the
emergency override or `acknowledgePreflight`. Components whose pins changed
are upgraded next with the install's own steps, k3s first. Before k3s
restarts, the installer stops it and copies its datastore. If a later
component fails, each one goes back to its previous pins, and k3s goes back
with that datastore copy, as k3s documents its rollback. Then
`helm upgrade --wait` runs, and the health check repeats the install's
readiness checks and confirms the new image serves.

A failure before the Helm upgrade reopens Iki and records
`deployment.upgrade_stopped`. A failure during the Helm upgrade or health
check rolls back.
The installer scales Iki's deployments to zero, deletes its jobs and reads
the audit events written after the point's marker. If a migration began, it
restores the point's dump into a new database and swaps it in by renaming.
The swap resumes from whichever rename finished. Then
`helm rollback --no-hooks` restores the previous revision, which Helm
keeps. `check_restore` checks the previous build's data before writes reopen.
The point's backup and restore-test reports, which the restore removed, are
sent again. `deployment.upgrade_rolled_back` carries the attempt's events.
The file store needs no restore because writes were fenced throughout, so
the restored database names only versions the store still holds. The
installer reverts components only before the Helm upgrade. After that, the
previous release runs on the new pins, which the release qualifies for both.
The automatic rollback window closes when writes reopen. After that,
returning to the old point is the separate recovery decision this ADR
describes.

`iki-server record_upgrade` audits each outcome against the database:

- `deployment.upgraded` needs the latest successful deployment to be the
  candidate, with a migration started from the report's marker.
- A rollback or stop needs the source deployment and no migration after the
  marker.

Once the new release is healthy, the installer stages the backup and
restore-test timers' files in a sibling directory under the installer lock.
It checks the files, publishes them together with a single rename (Linux
`RENAME_EXCHANGE` for an existing directory) and saves the staged hashes
before reporting success and reopening writes. This is part of the resumable
`finishing` phase. Running the same release again checks the live copy
against those hashes and reinstalls it if needed.

The installation record keeps the upgrade's phase. A rerun after a crash
finishes an upgrade that was already healthy, stops one that hadn't reached
Helm, and otherwise finishes the rollback. A rollback that can't finish exits
3 and leaves Iki paused. Every run writes a read-only receipt. The record
keeps fields written by a later installer, so the previous release's timers
don't drop them after a rollback. The drill's fault hook, `drill_faults.py`,
is never packaged. The upgrade loads it only from beside its own script and
only when `IKI_INSTALLER_DRILL_FAULT` names a fault.

The fresh-guest drill builds two server images from one commit under different
revisions. It installs the first, makes an upgrade to the second fail its
health check after the migration, and checks the rollback. Iki must run the
first image, have no leftover databases, show a `deployment.upgrade_rolled_back`
event with a restored database and the attempt's events, and still serve the
owner's record. The drill then upgrades successfully. It checks the new
image, `deployment.upgraded`, the record, the point's snapshots in restic and
the timers' installer copy. It also checks that a rerun changes nothing and
that the earlier release's installer is refused.

## Implementation of external PostgreSQL

An installation on an institution's PostgreSQL takes its upgrades from a
verified recovery point, as the bundled database does. The installer takes
the point and proves it. Operator-supplied PITR evidence was considered and
not chosen. The installer can't verify it, and Iki's migration gate needs a
point that `verify_recovery_point` checked against the source build and its
file versions. The institution's own backups still run. The installer's
points also hold Iki's file versions and keys at the same marker.

The installer creates no roles or databases on the institution's server and
needs no privilege beyond the schema owner's. The operator provides three
roles' URIs at install: the schema owner, the app role and a preflight role
in `pg_read_all_data` with read-only transactions by default. All three
name one database on one server. The chart's egress policy allows the port they name, so
Iki's pods reach the database on that port alone. Role and database names are lowercase
identifiers, because the installer uses them in CloudNativePG specs and
psql variables. The preflight URI goes in `iki-db-preflight`, the Secret
the bundled read-only role's connection uses. The preflight pod uses the
same path for both databases. External installations also get the
CloudNativePG operator, for their restore tests only.

Before the first migration or an upgrade, connect as the app role with
full TLS verification from a short-lived pod. Helm's install hook runs
before the release's policies exist. Render the candidate chart's policies
and web template under a separate release name so the check has the web
pod's network access without changing a running release. Use the runtime
Secret and CA references. Wait for the policy to permit DNS while
blocking a known live metrics port on the same CoreDNS pod. Pod readiness
alone does not guarantee that k3s has applied its rules. If the distinction
cannot be verified within a minute, stop without connecting. Delete the pod
before the policies on every exit and remove marked leftovers on retry.
A failed check or cleanup stops the operation before it changes the database.

Before the first Helm attempt a retry can replace the three database URIs,
CA and networks together. Keep all other settings and the release fixed.
Record the replacement without the inputs, then persist the end of this
window before Helm can start a migration.

The installer reaches the external database from a client pod for each
operation. The pod uses the pinned PostgreSQL image of the server's major.
The dependency lock pins the bundled major and the previous one (ADR 0359),
both by digest. The previous major must be one less than the bundled one.
Iki reports the server's major, and an unsupported one is refused. The pod
is labelled as maintenance so the chart's egress policy lets it reach the
database networks. It runs as PostgreSQL's unprivileged user with no
service-account token and a read-only root filesystem. It connects as the
schema owner through a short-lived Secret with `sslmode=verify-full` and
Iki's database CA, whatever the URI asks for. Passwords never appear in a
command line. Both databases use one path for SQL and dumps. The bundled
primary is reached over its socket and the external server through the
client.

Each point records its database's major and its owner and app role names.
The restore test creates its isolated cluster from the image of that major,
with those role names. It restores the dump with `pg_restore --role` set to
the owner, for the bundled database too. So the test proves that the schema
owner alone can restore the point, as a rollback would. Points from before
these fields restore as the bundled database's.

An upgrade of an external installation needs `--rollback-database` and
`--database-free-gib`. Without them it is refused before anything changes,
with the SQL to give the operator. The rollback database must be another
database on the same server, empty and owned by the schema owner. The
installer checks that through the client and grants the app role `CONNECT`
on it. The free space is the operator's figure. The installer can't measure
another machine's disks. It goes into the preflight's capacity request with
that evidence, beside one database size for the migration's growth.

A rollback after the migration began restores the point into the rollback
database with `pg_restore --single-transaction`. A failed restore leaves it
empty for a retry. Then the installer rewrites `iki-db-runtime`,
`iki-db-migrator` and `iki-db-preflight` to name that database, and
`helm rollback` starts the previous build on it. It renames and drops
nothing on the institution's server. The failed database stays as the
attempt left it, for the operator and their auditors. The message names
both databases and says the next upgrade needs another empty one. A rerun
after an interruption finds the point's marker in the rollback database
and doesn't restore twice. It also skips the restore once the Secrets
already name that database. Iki's audit records the rollback in the
restored database as for the bundled one, and the point's backup report is
replayed. Its restore test is not: ADR 0344's evidence is bound to the
database it was taken from, and Iki now runs on another one. So once Iki is
open again, the installer takes a first recovery point of the new database,
and the next scheduled restore test proves it there. The receipt records which
database was restored into and which failed. After a completed install,
running the installer again doesn't rewrite the Secrets, so it can't
point Iki back at the failed database.

The VM drill runs two more guests, one on PostgreSQL 17 and one on 18. Each
uses the official image with its own CA and the roles a DBA would create.
Each guest installs Iki with backups and checks the point's major and roles.
It refuses an upgrade without a rollback database. It makes one upgrade fail
after its migration and checks that Iki runs on the rollback database with
the failed one kept. A restore test then passes there and is recorded against
that database. Then it empties the failed database as the operator would,
and the next upgrade passes.

## Implementation of personal installations

`--access personal --loopback` installs Iki for one person on this machine
alone. It needs no hostname, address or certificate. The origin is
`http://localhost:8460`, and bundled files are at the next port. `--port`
chooses another pair. Browsers treat `localhost` as a secure context, so
passkeys work there. The passkey's relying party is `localhost`, and Iki
still checks the exact origin. Nothing crosses a network, so the chart runs
with `https: false`. `ALLOWED_HOSTS` holds only `localhost`, which stops
DNS rebinding. Django's CSRF checks still apply.

Nothing in the cluster binds a host port. k3s runs without its service load
balancer. Traefik is a ClusterIP Service at a fixed address, with one
entrypoint for Iki and one for its files. Two systemd socket units listen
on `127.0.0.1` and, where the machine has IPv6, `[::1]`. Each starts a
sandboxed `systemd-socket-proxyd` (dynamic user, no capabilities) that
forwards to Traefik. Iki's pods reach SeaweedFS by its in-cluster Service.
The browser reaches it at the files port. SeaweedFS verifies each signature
against the request's own Host, so both paths verify. The firewall also drops
packets that other machines route to the cluster's pod and service ranges
through this one, before Kubernetes' NAT would deliver them. A server
install gets the same rule.

The installer gets the owner's code from `operator_bootstrap`, or for a
reset from `owner_link`, through a private file in the pod. It builds the
link `<origin>/accounts/passkey/setup/#code=<code>`. Browsers never send the
fragment, and the page removes it from the address bar and history before
use. The installer prints the link only to a terminal. With
`--invitation-out`, it writes the link to a new 0600 file in a root-only
directory instead. The installer's record and receipt keep the expiry and
the file's path, never the code. A server install with personal access uses
the same link at its HTTPS origin.

`install.py owner-reset` is ADR 0358's recovery for a lost passkey. It needs
root on the machine and the installer's lock. Before setup, it replaces the
unused invitation. After setup, it issues a single-use, 30-minute invitation
to replace the owner's passkey. Enrolling the new passkey removes the old
one and ends the owner's sessions. Iki audits the invitation and the
replacement. The installer's record notes who asked for it.

`install.py switch-to-sso` stages ADR 0358's switch to organization sign-in
on a personal installation with its own hostname. On `localhost` it refuses,
because nobody else could sign in there. That owner installs Iki for the lab
and moves the work, which is slice 6. The installer records the access mode
and the listen mode. `install.py status` shows both, with the SSH tunnel
command for a loopback install. Admin → Sign-in and provisioning shows the
mode to the owner.

Sample data is off unless the operator asks for it. `--samples` loads it;
at a terminal, without `--samples` or `--no-samples`, the installer asks and
defaults to no. `iki-server load_samples` loads it, and the dev cluster's
seed runs the same command, so one copy of the data ships in the server
image. Every installation's Iki has only core types, so the sample uses only
core types: the public Tox21 luciferase screen (PubChem AID 1224835, U.S.
government data in the public domain). A service account writes it into a
project and registry named for the sample. The registry is offered to no
team. A service account can't choose how records are reviewed (ADR 0370), so
the notebook entries wait for a person. When the owner first enrolls, Iki
makes them the project's Admin, chooses author-signed review in their name
and writes the entries. The owner archives the project like any other.
Richer samples, such as a plate assay with its fitted curves, come with
plugin support in the installer.
`install.py samples load` runs the same load later. Running it again changes
nothing, and an archived sample stays archived.

The fresh-guest drill boots a second guest for personal access. A network
namespace stands in for another machine on the same network. It scans every
TCP port before and after the install, and Iki opens none of them. It
routes to Traefik's service and pod addresses through the guest and gets no
answer. Chromium, with a virtual WebAuthn authenticator, opens the
installer's link. The drill checks that the code leaves the address bar,
creates the passkey and signs in. It also checks that the link is refused a
second time. The drill finds the sample project and checks that its
registry is offered to no team. It archives the project, loads the samples
again without change, and follows an owner-reset link that replaces the
passkey and ends the earlier session.

## Implementation on laptops

[ADR 0376](0376-laptops-run-personal-iki-in-a-managed-linux-guest.md) has
the details. `iki-personal` makes the guest and runs this installer in it
with `--loopback --managed-guest lima|wsl`. The guest is a Lima VM under the
Virtualization framework on a Mac, or a WSL 2 distribution on Windows. It
mounts nothing of the laptop but a backup folder the person gives it. Only
Iki's two ports reach the laptop, on its loopback. The installer's
loopback mode keeps pods off every address of the machine and, in a managed
guest, off the laptop's addresses as the guest sees them, so pods never
reach a service on the laptop's loopback. `install.py stop` powers a
managed guest off once a backup or restore test finishes. The laptop drill (`laptop-drill.yml`, and `laptop-drill-mac.sh` on a real
Apple-silicon Mac) qualifies Apple-silicon Macs and Windows with WSL's NAT
networking, as this ADR asks.
