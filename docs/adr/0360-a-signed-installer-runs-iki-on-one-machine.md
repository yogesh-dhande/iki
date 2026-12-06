# 0360. A signed installer runs Iki on one machine

- Status: Proposed
- Date: 2026-12-04
- Builds on ADR 0002, [0014](0014-kubernetes-only-deployment.md),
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
independently of native Linux.

Require an explicit configuration for the public origin, access mode and
storage choices. A read-only preflight checks OS and architecture, usable
CPU, available memory and disk, required ports, DNS and the chosen TLS
mode. It reports the proposed versions and components, storage choices and
listeners in human-readable and machine-readable form. It reads
system state and queries DNS without creating files, binding sockets,
downloading packages or changing services. It checks the volumes on which
data will live. Begin qualification
at 4 CPUs, 8 GiB RAM and 40 GiB of available data space and record the
tested footprint. A failed check gives the operator a way to correct it.
Reserve one installer-managed cluster, release and data directory on
a machine. Refuse to adopt resources with a different identity. Lock
mutating commands and keep a root-readable record of completed steps and
the installed artifact digests. A retry resumes work for that installation.

Install one k3s server and the production Iki Helm chart. Use a durable
local volume for a single CloudNativePG PostgreSQL instance, or accept a
reachable external PostgreSQL in Iki's qualified window. Use the chart's
separate migrator and restricted application roles with CA-verified TLS.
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
separate recovery decision. For an external database, require evidence
and a restore target from its operator before apply.
See [Upgrade preflight](../upgrade-preflight.md),
[Disaster recovery](../disaster-recovery.md) and
[Verified database cutover](../database-cutover.md).

### Personal access and moving work

Give a personal installation one owner through the existing passkey
bootstrap. Issue the invitation through a private file and use a stable
browser origin. On a laptop, bind the application and file gateway to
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
fresh Ubuntu 24.04 guests. For installer pull requests, run the same drill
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
fingerprint is refused, because changing an installation is an upgrade. A
marker in the data directory identifies the installation, and the
installer refuses k3s, firewall files or data it did not create. It also
refuses to replace a file it wrote that was later changed.

k3s runs from the pinned binary and its pinned system image archive, with
encrypted Secrets, its data under the Iki data directory, and no local-path
provisioner. Bundled PostgreSQL and object data use retained local
persistent volumes bound to their claims. An nftables table drops traffic to
the API server, kubelet, VXLAN and node ports from other machines and
leaves all other host rules alone. Every image is pinned by digest, so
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

## Implementation of backups and the restore test

`install.py backup configure` takes a directory, an `nfs://` or `smb://`
share, or an `s3://` bucket, with any credentials in a private file. It
mounts a share with a systemd mount unit (`nosuid`, `nodev`, `noexec`, and
SMB 3 with encryption) and keeps credentials in `/etc/iki/backup`, readable
only by root. It writes a test file to a directory or share and checks room
for the first point. A bucket's capacity is its provider's. `install` takes
the same options and configures backups as its last step. The installer
refuses backups with an external database, whose backups are its
operator's. A failed reconfiguration puts the earlier configuration back.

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
versions again. A retention step blocked by a long restore test waits for
the next point. Every run is reported through `iki-server record_backup`,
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
