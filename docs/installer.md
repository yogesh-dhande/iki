# Install Iki on one server

The Iki installer runs Iki on one Linux server or VM, for a lab, a department
or a pilot. It installs a single-node Kubernetes (k3s) and the same Helm chart
as larger deployments, with PostgreSQL and object storage on the machine or
your institution's own. It sets up TLS, stages the first administrator and
checks that Iki is ready. The design is in
[ADR 0360](adr/0360-a-signed-installer-runs-iki-on-one-machine.md).

Use a fresh Ubuntu Server 24.04 machine with systemd on amd64 or arm64. The
installation needs four usable CPUs, eight GiB of available RAM and forty
GiB of available data space. Allow additional RAM for Ubuntu itself. The
installer refuses a machine that already runs k3s or another installation.

## Verify the archive

On a machine with an authenticated GitHub CLI, download the versioned asset
from the Iki release. Verify the attestation before extracting or running
any of its contents. Use a private directory for the download and extraction.

```bash
set -euo pipefail
OWNER=yogesh-dhande
REPO="$OWNER/iki"
TAG=v0.1.0 # Replace with the Iki release you want to install.
REF="refs/tags/$TAG"
NAME="iki-installer-${TAG#v}"
ARCHIVE="$NAME.tar.gz"
WORK=$(mktemp -d)
cd "$WORK"
gh release download "$TAG" --repo "$REPO" \
  --pattern "$ARCHIVE" --pattern "$ARCHIVE.sha256"
gh attestation verify "$ARCHIVE" --repo "$REPO" \
  --cert-identity "https://github.com/$REPO/.github/workflows/release.yml@$REF" \
  --cert-oidc-issuer https://token.actions.githubusercontent.com --source-ref "$REF" \
  --predicate-type https://slsa.dev/provenance/v1 --deny-self-hosted-runners
# Check the copied archive on the Ubuntu machine if you downloaded it elsewhere.
sha256sum --strict --check "$ARCHIVE.sha256"
tar -xzf "$ARCHIVE"
cd "$NAME"
```

When copying the archive to the target machine, carry the checksum alongside
it over a trusted channel. Use the attestation to establish who built the
archive. Use the checksum to verify the copy against the verified download.
The archive includes the exact Iki chart, the release manifest with the server
image digest and migration anchor, and the k3s version and binary hashes.
See the [release evidence](supply-chain.md).

## Check the machine and see the plan

Use your own HTTPS names and the address that clients should resolve. Repeat
`--address` for each expected IPv4 and IPv6 address. For bundled object storage,
give it a separate hostname with the same addresses as Iki. This example uses
an institution-supplied certificate with both names in its subject alternative
names. Include `--ca-file` if a private CA issued the certificate.

```bash
python3 -IB preflight.py preflight \
  --hostname iki.lab.example.org --address 192.0.2.10 \
  --data-dir /var/lib/iki --access organization \
  --database bundled --object-store bundled \
  --object-hostname files.lab.example.org \
  --tls provided --certificate /path/to/fullchain.pem --private-key /path/to/key.pem \
  --ca-file /path/to/institution-ca.pem
```

Use `--access organization` when people sign in through your OIDC or SAML
identity provider, or `--access personal` for one owner who signs in with a
passkey. Use `--tls acme` and omit the certificate arguments for Let’s Encrypt.
Before installing, confirm public DNS and inbound ports 80 and 443 from outside
your network. The preflight checks local resolution and listeners. The install
tests actual certificate issuance and application reachability.

Use `--database external`, `--object-store external`, or both to use facilities
you already maintain. With an external bucket, omit `--object-hostname`.
The plan reports those choices. The install checks the actual connections
with credentials supplied privately. The preflight takes no service
credentials. A private key is read from its file for local matching.

The command prints the Iki release and proposed components, storage, TLS and
listeners, followed by the host checks. It reads host state and makes DNS
queries. The data directory may be absent. Run it again after addressing any
failures. Exit status 0 means all performed checks passed, 1 means a check
failed, and 2 means the invocation or package could not be read. Add `--json`
to get the plan and check results as `schema_version` 1 JSON.

## Install

Prepare the first administrator's settings in a private file, as for any
[operator bootstrap](operator-bootstrap.md). For organization access, the
file names your identity provider and the administrator's subject. For
personal access, it names the owner:

```bash
sudo install -d -m 700 /root/iki-setup
sudo sh -c 'umask 077; cat > /root/iki-setup/bootstrap.json' <<'JSON'
{"profile": "personal", "organization_name": "Kinase screening lab",
 "admin_name": "Priya Raman", "admin_email": "priya.raman@lab.example.org"}
JSON
```

Run the install as root with the same choices you gave preflight. It runs
the preflight first and stops if a check fails. Personal access also needs a
new private file for the owner's invitation code.

```bash
sudo python3 -IB install.py install \
  --hostname iki.lab.example.org --address 192.0.2.10 \
  --data-dir /var/lib/iki --access personal \
  --database bundled --object-store bundled \
  --object-hostname files.lab.example.org \
  --tls provided --certificate /path/to/fullchain.pem --private-key /path/to/key.pem \
  --ca-file /path/to/institution-ca.pem \
  --bootstrap-config /root/iki-setup/bootstrap.json \
  --invitation-out /root/iki-setup/invitation.code
```

The installer reports each step as it goes. It refuses private files that
other users can read, such as the bootstrap settings, a private key or
service credentials. Only Kubernetes Secrets and their encrypted datastore
hold their contents afterwards. At the end it prints the address, the
install receipt and what to do next. Give a personal invitation code to the
owner privately. It expires 30 minutes after the install staged it. For
organization access, the designated administrator signs in through the
identity provider within 30 minutes. Delete the bootstrap file afterwards.

### Use services you already run

For external PostgreSQL in Iki's supported versions, provide the
schema owner's and the restricted app role's `postgres://` URIs in private
files, the CA that signs the database's certificate, and the networks where
the database is reached. Iki connects with full certificate verification.
Prepare the roles as the [Helm chart](../deploy/helm/iki/values.yaml) describes
under `database`.

```bash
  --database external \
  --database-migrator-uri-file /root/iki-setup/migrator.uri \
  --database-app-uri-file /root/iki-setup/app.uri \
  --database-ca-file /path/to/database-ca.pem --database-network 10.20.4.0/24
```

For an external S3 bucket, versioning must already be on. Provide its
endpoint, region and an access key scoped to the bucket in a private JSON
file with `access_key_id` and `secret_access_key`. Add `--object-ca-file`
when an internal CA signs the endpoint's certificate, and
`--object-network` for each network a private endpoint is reached at.

```bash
  --object-store external --bucket lab-iki-files \
  --object-endpoint https://s3.lab.example.org --object-region us-east-1 \
  --object-credentials-file /root/iki-setup/s3.json
```

With `--tls acme`, add `--acme-email` for the Let's Encrypt account if you
want its notices. Where machines pull images through your institution's
registry mirror, add `--registry-mirror ghcr.io=https://mirror.lab.example.org`
for each registry and `--registry-ca` for the mirror's CA. Every image is
pinned by digest, so a mirror cannot substitute other content.

### What the install sets up

- k3s from the pinned binary and system images, checked against their
  SHA-256, with a systemd unit and configuration from the verified package.
  Its data and Iki's volumes live in the data directory. Kubernetes Secrets
  are encrypted at rest.
- A host firewall rule set that keeps the cluster's API server, kubelet,
  network overlay and node ports off the network. Ports 80 and 443 and your
  existing administration access are unchanged.
- Bundled PostgreSQL through CloudNativePG, with data checksums, a restricted
  app role and certificate-verified TLS, on a retained local volume.
- Bundled storage through a versioned SeaweedFS S3 gateway on its own HTTPS
  hostname and a retained local volume. Its keys only reach Iki's bucket.
- The production Iki chart with its network policies, TLS from your
  certificate or Let's Encrypt, and the release's server image by digest.

Before reporting readiness, the installer checks Iki's readiness endpoint
over HTTPS, verifying the certificate chain and hostname through the
machine's own ingress. It stores a file twice through signed upload URLs and
reads back the earlier version, then runs Iki's deployment checks.

### Resume, status and the receipt

Each completed step is recorded in `/var/lib/iki-installer/state.json`,
readable only by root. If an install is interrupted, or a step fails, correct
the cause and run exactly the same command again. It resumes the same
installation and skips completed steps. If Helm was interrupted after Iki's
first migration finished, the installer completes the release without
migrating again. A rerun with different choices or another release is
refused. Changing an installation is an upgrade. Only one installer command
runs at a time. Running the command after a completed install changes
nothing.

```bash
sudo python3 -IB install.py status
```

The status reports each completed step. A completed install writes a
read-only receipt under `/var/lib/iki-installer/receipts/`. It records the
operator, the times, the release and server image digest, the hashes of the
installer's files and every pinned dependency, the choices, the preflight
results, each step's evidence and the files the installer wrote. Keep it with
your installation records. The installer refuses to replace a file it wrote
that has since been changed by someone else.

Upgrades, managed laptop guests and moving work follow the design in
[ADR 0360](adr/0360-a-signed-installer-runs-iki-on-one-machine.md).

## Back up and restore test

Until backups are configured, the only copy of your records is on this
machine, and Admin → Backup health says so to Org Admins. Configure them
before anyone relies on Iki. A backup is a recovery point: the database, every
version of the files the database names, and the keys that read them back,
taken together and encrypted before they leave the machine. The restore test
proves a point can be restored: it restores the latest one into a separate,
isolated copy on this machine, checks it with Iki's own restore checks, and
records the result where Admin → Backup health shows it.

### Choose where backups go

Use a share or a bucket elsewhere, so that losing this machine doesn't lose
its backups. A directory on this machine, such as a second disk, protects
against mistakes and a damaged database, but not against losing the machine:
Backup health shows that as a warning.

| Target                  | `--backup-target`                                  | Credentials                                              |
| ----------------------- | -------------------------------------------------- | -------------------------------------------------------- |
| A directory             | `/srv/iki-backup`                                  | None                                                     |
| An NFS share            | `nfs://nas.lab.example.org/volume1/iki`            | None: export it to this machine, writable by root        |
| An SMB share            | `smb://files.lab.example.org/Backups/iki`          | JSON with `username`, `password` and optionally `domain` |
| An S3-compatible bucket | `s3://s3.eu-central-1.example.org/lab-backups/iki` | JSON with `access_key_id` and `secret_access_key`        |

The directory, share or prefix must be empty, and only this installation
writes to it. Shares need Ubuntu's mount helper: `sudo apt install
nfs-common` or `sudo apt install cifs-utils`. Iki mounts an SMB share with
SMB 3 encryption, and any share without devices or programs. Give a bucket
an access key scoped to that bucket and prefix, and add `--backup-region`
for its region and `--backup-ca-file` when an internal CA signs its
endpoint. Turn on the bucket's versioning or object lock if it offers them,
so that someone with the key can't remove the backups for good.

Keep credentials in a private file (`chmod 600`), never in the target: Iki
refuses one with credentials in it. The installer keeps a copy in
`/etc/iki/backup`, readable only by root, and never prints it.

### Configure backups

Configure backups once Iki is installed. Add the same options to the
`install` command to configure them as its last step.

```bash
sudo sh -c 'umask 077; cat > /root/iki-setup/backup-bucket.json' <<'JSON'
{"access_key_id": "…", "secret_access_key": "…"}
JSON
sudo python3 -IB install.py backup configure \
  --backup-target s3://s3.eu-central-1.example.org/lab-backups/iki \
  --backup-region eu-central-1 \
  --backup-credentials-file /root/iki-setup/backup-bucket.json \
  --recovery-kit-out /root/iki-setup/recovery-kit.txt
```

The installer checks that it can write to the target and, for a directory or
share, that there is room for the first recovery point, and says so in plain
words. It then takes the first point and runs the first restore test. It
stops with the reason if either fails. Delete the credentials file after a
successful run.

| Option                 | Default  |                                                                                  |
| ---------------------- | -------- | -------------------------------------------------------------------------------- |
| `--backup-every`       | `1h`     | How often a point is taken: `15m`, `30m`, `1h`, `2h`, `4h`, `6h`, `12h` or `24h` |
| `--keep-hourly`        | `48`     | Hourly points kept                                                               |
| `--keep-daily`         | `35`     | Daily points kept                                                                |
| `--keep-weekly`        | `26`     | Weekly points kept                                                               |
| `--keep-monthly`       | `24`     | Monthly points kept                                                              |
| `--restore-test-every` | `weekly` | `daily`, `weekly` (Sundays) or `monthly` (the 1st), at 03:30 machine time        |

The database is copied whole at each point, so at most one interval of work
is lost: an hour by default. The files are copied once per version: each
point adds only the versions written since the last. Retention keeps the
newest point always, and the database copies and file versions that any
kept point needs. A machine that was off takes its missed point when it
starts, and every machine takes one ten minutes after it starts, in case a
shutdown cut the last one off.

A backup that fails after one that worked runs again five minutes later, for
a moment when Iki or the target was briefly unavailable. Each failed attempt
still counts in Backup health. If Iki itself couldn't take a run's report, the
next run delivers it.

### Restart Iki without cutting off a backup

Restart k3s and Iki through the installer, for example after maintenance:

```bash
sudo python3 -IB install.py restart
```

A backup or restore test that is running finishes first, and none starts
until Iki is running again. The installer waits up to an hour, and says so.
Installs, upgrades and `backup configure` wait in the same way. Restarting
k3s with `systemctl` instead cuts off a running backup, which then counts as
a failed one.

### Keep the recovery kit

The backups are encrypted with a key that only this machine and the recovery
kit hold. Without it, nobody can read them, including you. The installer
writes the kit once, to the new private file you name. Move it to your
organization's password manager or safe, then delete the file. The kit
doesn't hold the share's or bucket's credentials: keep them where your
institution keeps such credentials.

Running `backup configure` again with the same target keeps the backups and
their key. It writes a new kit only if you name a file that doesn't exist.

### Run the restore test

The restore test runs on its schedule, and whenever you want one:

```bash
sudo python3 -IB install.py restore-test
```

It restores the latest point into the `iki-restore-test` namespace, with its
own PostgreSQL and object store on throwaway volumes, and the keys from the
point. Network policies keep the copy from reaching this installation and
the rest of the cluster. Iki's own build then checks the copy: the
database's schema, that the keys read its encrypted values, and the bytes of
every file version the records name. It records the time taken and how far
the restored data reaches, keeps the signed result with the backups, and
removes the copy. The machine needs free space in the data directory for one
more copy of the database and files while it runs.

Backup health shows the latest restore test. A failed test is an alert to
Org Admins until a later one passes, with what the test was doing when it
failed. So is a late recovery point, a failed backup, or a point that doesn't
hold the keys Iki uses.

```bash
sudo python3 -IB install.py backup status
```

The status shows where backups go, the schedule, and the latest backup and
restore test. `backup run` takes a point now. The systemd timers
`iki-backup.timer`, `iki-backup-after-boot.timer` and
`iki-restore-test.timer` run them, and
`journalctl -u iki-backup.service` shows their output.

### Change where backups go

Run `backup configure` with the new target and a new kit path. The new
target gets a new repository and key, and the installer takes a point and
tests it there. If anything fails, the earlier configuration keeps running
unchanged. Earlier backups stay where they were, readable with the earlier
kit, until you delete them.

### Read the backups on another machine

The backups are a [restic](https://restic.net) repository. With restic
0.20 or later, the repository's location and the kit's key, list the points:

```bash
read -rs RESTIC_PASSWORD && export RESTIC_PASSWORD
export RESTIC_REPOSITORY=s3:https://s3.eu-central-1.example.org/lab-backups/iki
restic snapshots --tag iki-part=point
restic dump <point snapshot> /run/iki-backup/point/point.json
```

Each point names its database dump (a PostgreSQL custom-format dump, which
`pg_restore` reads) and the file archives that hold its files' versions.
Restoring an installation on another machine from them comes with moving
work, in a later release of the installer.

With an external PostgreSQL, its backups are its operator's, and the
installer refuses to configure its own. With the bundled database and an
external bucket, the installer backs up both, reading the bucket through its
S3 API.

## Verify a maintainer's dry run

The Release workflow's `installer_dry_run` option builds an archive as a
workflow artifact. Run it on a branch. After the run succeeds, set `RUN` to the
GitHub Actions run ID shown in the run URL.

```bash
set -euo pipefail
REPO=yogesh-dhande/iki
RUN=123456789 # Replace with the workflow run ID.
REF="refs/heads/$(gh run view "$RUN" --repo "$REPO" --json headBranch --jq .headBranch)"
COMMIT="$(gh run view "$RUN" --repo "$REPO" --json headSha --jq .headSha)"
WORK=$(mktemp -d)
cd "$WORK"
gh run download "$RUN" --repo "$REPO" --name installer-dry-run
archives=(iki-installer-*.tar.gz)
test "${#archives[@]}" -eq 1
ARCHIVE="${archives[0]}"
gh attestation verify "$ARCHIVE" --repo "$REPO" \
  --cert-identity "https://github.com/$REPO/.github/workflows/release.yml@$REF" \
  --cert-oidc-issuer https://token.actions.githubusercontent.com --source-ref "$REF" \
  --source-digest "$COMMIT" --predicate-type https://slsa.dev/provenance/v1 \
  --deny-self-hosted-runners
sha256sum --strict --check "$ARCHIVE.sha256"
```
