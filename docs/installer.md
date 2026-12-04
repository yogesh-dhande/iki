# Check an Iki server before installing

The current Iki installer archive provides only the read-only server
preflight. It stops after reporting what it would install and the results of
the host checks. The command that installs Iki is planned for a later release.

Run preflight as an ordinary user on Ubuntu Server 24.04 with systemd on
amd64 or arm64. The proposed installation needs four usable CPUs, eight GiB
of available RAM and forty GiB of available data space. Allow additional RAM
for Ubuntu itself.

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
  --data-dir /var/lib/iki \
  --database bundled --object-store bundled \
  --object-hostname files.lab.example.org \
  --tls provided --certificate /path/to/fullchain.pem --private-key /path/to/key.pem \
  --ca-file /path/to/institution-ca.pem
```

Use `--tls acme` and omit the certificate arguments for Let’s Encrypt. Before
installing, confirm public DNS and inbound ports 80 and 443 from outside your
network. The preflight checks local resolution and listeners. The install will
test actual certificate issuance and application reachability.

Use `--database external`, `--object-store external`, or both to use facilities
you already maintain. With an external bucket, omit `--object-hostname`.
The plan reports those choices. The installation step will check the actual
connections with credentials supplied privately. The preflight takes no
service credentials. A private key is read from its file for local matching.

The command prints the Iki release and proposed components, storage, TLS and
listeners, followed by the host checks. It reads host state and makes DNS
queries. The data directory may be absent. Run it again after addressing any
failures. Exit status 0 means all performed checks passed, 1 means a check
failed, and 2 means the invocation or package could not be read. Add `--json`
to get the plan and check results as `schema_version` 1 JSON.

Installation, managed laptop guests, backups and upgrades follow the design
in [ADR 0360](adr/0360-a-signed-installer-runs-iki-on-one-machine.md).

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
