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

Backups, upgrades, managed laptop guests and moving work follow the design
in [ADR 0360](adr/0360-a-signed-installer-runs-iki-on-one-machine.md). The
installer does not take backups yet. Until its backup and verified restore
command is available, do not keep the only copy of records you must retain
on this machine. Admin → Backup health says so to Org Admins, and tells them
in Iki until backups are configured.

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
