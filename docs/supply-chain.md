# Supply-chain security

Everything Iki publishes is signed, carries a record of how it was built, and
lists what's inside it. You can check all of this yourself before deploying.
The policy is set in [ADR 0017](adr/0017-supply-chain-security.md).

## What is published

| Artifact                                        | Where                                                 | Built by      |
| ----------------------------------------------- | ----------------------------------------------------- | ------------- |
| Server image (amd64, arm64)                     | `ghcr.io/yogesh-dhande/iki-server`                    | `publish.yml` |
| First-party server image (amd64, arm64)         | `ghcr.io/yogesh-dhande/iki-server-first-party`        | `publish.yml` |
| Worker image (amd64, arm64)                     | `ghcr.io/yogesh-dhande/iki-worker`                    | `publish.yml` |
| First-party worker image (amd64, arm64)         | `ghcr.io/yogesh-dhande/iki-worker-first-party`        | `publish.yml` |
| Protein plugin's structure tools (amd64, arm64) | `ghcr.io/yogesh-dhande/iki-protein-structure-tools`   | `publish.yml` |
| Helm chart                                      | `oci://ghcr.io/yogesh-dhande/charts/iki`              | `release.yml` |
| `iki-worker` binaries                           | GitHub release assets (Linux musl static, macOS)      | `release.yml` |
| Linux installer                                 | GitHub release asset `iki-installer-<version>.tar.gz` | `release.yml` |
| Release manifest                                | GitHub release asset `iki-release-manifest.json`      | `release.yml` |

They live under `yogesh-dhande`, the GitHub account that hosts the repository,
until it moves to the `ikisci` organization. `docs/tests/test_release_owner.py`
lists every place that names it, so the move is one change.

The worker image holds the worker and micromamba but no plugins; each
deployment builds its own worker image on top of it with its plugins' code and
environments (`deploy/worker.Dockerfile`).

The first-party server image is the server image with every plugin in
`plugins/`, pinned to the release commit and built with `iki deploy build` and
`deploy/plugins.Dockerfile`, as a deployment builds its own. The Linux
installer runs it, and the release manifest's `first_party` block names its
digest and its plugin lock's SHA-256
([ADR 0400](adr/0400-a-one-machine-installation-runs-every-first-party-plugin.md)).
It verifies as the server image does, with
`IMAGE=ghcr.io/$OWNER/iki-server-first-party`. The first-party worker image is
the worker image with the same plugins and their environments built, from
the same lock and `deploy/worker.Dockerfile`, and with the compute file that
binds their backend environments to the installer's one worker
(`deploy/first-party/compute.yaml`). The installer runs it beside the server,
and the manifest names it as `first_party.worker_image_digest`
([ADR 0402](adr/0402-a-one-machine-installation-runs-backend-actions-on-its-own-worker.md)).
It verifies the same way, with `IMAGE=ghcr.io/$OWNER/iki-worker-first-party`.

First-party plugins whose container-tier actions need more than a Python
environment, such as the protein plugin's DSSP, have their images built here
too, from the plugin's `images/` directory ([ADR 0065](adr/0065-first-party-plugins-images-are-built-and-signed-like-ikis.md)).
The plugin pins each by digest, and the cluster admits them as Iki-signed.

The `main` branch publishes each image as `:main` and `:sha-<commit>`. A
version tag `vX.Y.Z` publishes the images as `:X.Y.Z` and `:X.Y`, the chart
`X.Y.Z`, and a GitHub release.

### Before a release

The managed standby suite records five independent passes per cloud in
`deploy/live-standby-runs.json`. Stage A runs on PostgreSQL 17 and 18.
Stages B, C and D run on 18. Each receipt covers the paths that stage
exercises. Run `make live-due` to see which stages need a new pass.
Live tests bill real accounts and never run in CI.

For a changed lockfile, the report and the release gate compare what the
images ship at the tested commit and at the requested commit. They use
the server Dockerfile's Python groups and extras, the web app's production
dependencies through workspace links, and the worker and Wasm builds'
Cargo packages and targets. A change to a shipped package's name, version,
source or digest makes the test due. A test tool or a dependency used only
on another platform can change without invalidating a passing run.
A development group update can still change a library shared with the
server. For example, upgrading Playwright alone leaves the stages current,
but a change to the server's resolved psycopg version affects all ten.
Only stage B checks the worker lockfile in the standby suite.

Run `make live-due` with Git, uv and Cargo available. Cargo may fetch
locked crates on the first comparison. The report explains each ignored
lockfile and shows package changes. If it cannot resolve either build, it
marks the test due and prints the error. Fix the error and check again
before spending money on another run. With `STRICT=1`, the command fails
if any test is due.

Commit each clean stage's receipt. For releases before the standby suite,
the gate uses the original full runs in `deploy/live-runs.json`.
`release.yml` and `publish.yml` require every applicable pass on an
ancestor of the tag or on the tagged commit itself. Each pass must still
cover what ships. A manual run (workflow_dispatch) reports missing passes
without failing.

Every artifact comes with:

- **A cosign signature**, made with Sigstore's keyless flow. There is no
  long-lived signing key; the signing certificate is bound to the GitHub
  Actions workflow that built the artifact, and the signature is recorded in
  Sigstore's public transparency log (Rekor).
- **SLSA build provenance**: a signed statement of which repository, commit
  and workflow built it, stored as a GitHub artifact attestation (and, for
  images and charts, in the registry next to the artifact).
  Images, charts and worker binaries also carry a **CycloneDX SBOM** (software
  bill of materials). The chart inventory includes its packaged files and their
  SHA-256 digests. The release manifest inventories the OpenTofu modules and
  binds the server's migration anchor to the signed image index.

Publishing fails if any image has a high or critical vulnerability that has a
fix available. Each workflow verifies its own signatures and attestations
before it finishes.

## Verifying

You need [cosign](https://docs.sigstore.dev/cosign/system_config/installation/)
3.x and the [GitHub CLI](https://cli.github.com/).

### Server and worker images

The worker image and plugins' images verify the same way: set
`IMAGE=ghcr.io/$OWNER/iki-worker`, for instance.
Always deploy images by digest. Resolve a tag once, verify it, then pin the
digest in your Helm values (`image.digest`).

```console
OWNER=yogesh-dhande
IMAGE=ghcr.io/$OWNER/iki-server
DIGEST=$(docker buildx imagetools inspect $IMAGE:main --format '{{json .Manifest.Digest}}' | tr -d '"')

# Signature: made by Iki's publish workflow on GitHub Actions.
cosign verify $IMAGE@$DIGEST \
  --certificate-identity-regexp "^https://github.com/$OWNER/iki/.github/workflows/publish.yml@refs/(heads/main|tags/v.*)$" \
  --certificate-oidc-issuer https://token.actions.githubusercontent.com

# Build provenance and SBOM.
gh attestation verify oci://$IMAGE@$DIGEST --repo $OWNER/iki --predicate-type https://slsa.dev/provenance/v1
gh attestation verify oci://$IMAGE@$DIGEST --repo $OWNER/iki --predicate-type https://cyclonedx.org/bom \
  --format json | jq '.[0].verificationResult.statement.predicate' > sbom.cdx.json
```

The SBOM is attached to each platform image (amd64, arm64), so when
verifying the SBOM, use the platform digest
(`docker buildx imagetools inspect $IMAGE@$DIGEST` lists them).

### Worker binaries

Each release asset `iki-worker-<version>-<target>.tar.gz` has a signature
bundle `<asset>.sigstore.json` next to it.

```console
OWNER=yogesh-dhande
FILE=iki-worker-1.0.0-x86_64-unknown-linux-musl.tar.gz
cosign verify-blob $FILE --bundle $FILE.sigstore.json \
  --certificate-identity-regexp "^https://github.com/$OWNER/iki/.github/workflows/release.yml@refs/tags/v.*$" \
  --certificate-oidc-issuer https://token.actions.githubusercontent.com
gh attestation verify $FILE --repo $OWNER/iki
```

`iki-worker verify $FILE $FILE.sigstore.json --version 1.0.0` makes the same
signature check offline, with no cosign needed. Self-hosted workers make it
before updating themselves to a release
([ADR 0060](adr/0060-workers-update-themselves-to-signed-releases.md)).

### Helm chart

Each release includes `iki-chart-<version>.cdx.json` alongside the packaged chart.
Verify the SBOM against the archive you downloaded or the chart in the registry.

```console
OWNER=yogesh-dhande
cosign verify ghcr.io/$OWNER/charts/iki:1.0.0 \
  --certificate-identity-regexp "^https://github.com/$OWNER/iki/.github/workflows/release.yml@refs/tags/v.*$" \
  --certificate-oidc-issuer https://token.actions.githubusercontent.com
gh attestation verify iki-1.0.0.tgz --repo "$OWNER/iki" --predicate-type https://cyclonedx.org/bom
gh attestation verify "oci://ghcr.io/$OWNER/charts/iki:1.0.0" --repo "$OWNER/iki" --predicate-type https://cyclonedx.org/bom
```

### Linux installer

Verify the versioned installer archive with its signed GitHub build
attestation before extraction. Check the source repository, exact release
workflow, and selected tag. See [Verify the installer](installer.md#verify-the-archive)
for the commands and the read-only server preflight.

The archive carries the release manifest with the Sigstore bundle that signs
it, and the installation keeps both for every release it runs, so it can
prove offline, years later, which release ran
([Prove which release it runs](installer.md#prove-which-release-it-runs)).

### OpenTofu modules and the server migration anchor

Download the manifest and its Sigstore bundle for the tag you plan to deploy.
The manifest lists Git-tracked files and their SHA-256 digests for the AWS and
Google Cloud modules, plus local module dependencies. The server's release
anchor follows [ADR 0296](adr/0296-plugin-migrations-use-ikis-operations-and-depend-on-release-anchors.md).
Each minor release has one anchor. A patch can add migrations after that anchor.
Release CI checks the installed migration graph on both server architectures.
The manifest's `lts_lines` lists the minor releases, up to this one, that start
an LTS line ([ADR 0394](adr/0394-an-lts-line-lasts-24-months-and-upgrades-to-the-next.md)).
A release is LTS when its minor release is listed. The server image lists the
same ones, and the upgrade preflight decides which releases one hop reaches
from them. Release CI refuses to write a manifest when the two differ.

Run these commands in Bash with Git, jq, cosign, an authenticated GitHub CLI,
Docker with Buildx, and uv. Use a fresh checkout before running `tofu init`.

```bash
set -euo pipefail
OWNER=yogesh-dhande
REPO="$OWNER/iki"
TAG=v0.1.0 # Set this to the release you plan to deploy.
REF="refs/tags/$TAG"
WORK=$(mktemp -d)
FILE="$WORK/iki-release-manifest.json"
ISSUER=https://token.actions.githubusercontent.com
RELEASE_ID="https://github.com/$REPO/.github/workflows/release.yml@$REF"

gh release download "$TAG" --repo "$REPO" --dir "$WORK" \
  --pattern iki-release-manifest.json --pattern iki-release-manifest.json.sigstore.json
cosign verify-blob "$FILE" --bundle "$FILE.sigstore.json" \
  --certificate-identity "$RELEASE_ID" --certificate-oidc-issuer "$ISSUER"

git clone --depth 1 --branch "$TAG" "https://github.com/$REPO.git" "$WORK/iki"
cd "$WORK/iki"
COMMIT=$(git rev-parse "$REF^{commit}")
test "$(git rev-parse HEAD)" = "$COMMIT"
jq -e --arg tag "$TAG" --arg commit "$COMMIT" \
  '.schema_version == 1 and .tag == $tag and .version == ($tag | ltrimstr("v")) and .commit == $commit and (.lts_lines | type) == "array"' \
  "$FILE"
gh attestation verify "$FILE" --repo "$REPO" --cert-identity "$RELEASE_ID" \
  --source-ref "$REF" --source-digest "$COMMIT" --predicate-type https://slsa.dev/provenance/v1
```

Verify the pinned server index against the image workflow and the same tag and
commit. The GitHub CLI's OCI verification uses your Docker registry credentials.
Use a GitHub token with `read:packages` for the GHCR login.
[GitHub CLI attestation verification](https://cli.github.com/manual/gh_attestation_verify)

```bash
gh auth token | docker login ghcr.io -u "$(gh api user --jq .login)" --password-stdin
DIGEST=$(jq -er '.migration_anchor.server_image_digest | select(test("^sha256:[0-9a-f]{64}$"))' "$FILE")
IMAGE="ghcr.io/$OWNER/iki-server@$DIGEST"
PUBLISH_ID="https://github.com/$REPO/.github/workflows/publish.yml@$REF"
cosign verify "$IMAGE" --certificate-identity "$PUBLISH_ID" --certificate-oidc-issuer "$ISSUER"
gh attestation verify "oci://$IMAGE" --repo "$REPO" --cert-identity "$PUBLISH_ID" \
  --source-ref "$REF" --source-digest "$COMMIT" --predicate-type https://slsa.dev/provenance/v1
docker buildx imagetools inspect --raw "$IMAGE" | jq -e \
  '([.manifests[].platform | [.os, .architecture]] | sort) == [["linux","amd64"],["linux","arm64"]]'
for KIND in server worker; do
  FIRST_PARTY=$(jq -er --arg kind "$KIND" \
    '.first_party[$kind + "_image_digest"] | select(test("^sha256:[0-9a-f]{64}$"))' "$FILE")
  cosign verify "ghcr.io/$OWNER/iki-$KIND-first-party@$FIRST_PARTY" \
    --certificate-identity "$PUBLISH_ID" --certificate-oidc-issuer "$ISSUER"
  gh attestation verify "oci://ghcr.io/$OWNER/iki-$KIND-first-party@$FIRST_PARTY" --repo "$REPO" \
    --cert-identity "$PUBLISH_ID" --source-ref "$REF" --source-digest "$COMMIT" \
    --predicate-type https://slsa.dev/provenance/v1
done
```

Read the migration graph from your platform's image and regenerate the
manifest from the checkout. The regenerated manifest's `first_party` block
pins every plugin in the checkout's `plugins/` to its commit, so it matches
only when the plugin lock matches too. This checks the migration source in both places
and compares every tracked module file and local dependency. The checkout check
also rejects extra files under the module directories before OpenTofu sees them.

```bash
test -z "$(git ls-files --others -- deploy/aws/modules deploy/gcp/modules)"
docker pull "$IMAGE"
scripts/ci/server-release-anchor.sh "$IMAGE" > "$WORK/anchor.json"
uv run --locked --only-group release-manifest python scripts/ci/release_manifest.py \
  --tag "$TAG" --server-image-digest "$DIGEST" --first-party-image-digest "$FIRST_PARTY" \
  --built-anchor "$WORK/anchor.json" --output "$WORK/regenerated.json"
cmp "$FILE" "$WORK/regenerated.json"
```

Use the verified checkout for the modules and set Helm's `image.digest` to
`$DIGEST`.

## Admitting only signed images

Container-tier runs run plugins' images in the deployment's cluster
([ADR 0063](adr/0063-the-cluster-admits-only-images-iki-signed-or-the-deployment-approved.md)).
With `containerTier.imagePolicy` and Sigstore's
[policy-controller](https://docs.sigstore.dev/policy-controller/overview/),
the cluster starts Iki's run pods only with images that one of these
signed:

- Iki's release workflow: the worker binary each pod copies in comes from
  Iki's worker image.
- The deployment's own build: the config template's CI signs each image
  `iki deploy build --images` lists, the environments its compute binds.
  The images live in registries it can't write to, such as Docker Hub or a
  vendor's, so it signs them into a package of its own
  (`ghcr.io/<owner>/iki-<deployment>-approvals`).

Any other pod in the runs' namespace is refused. To check what a
deployment approved:

```console
COSIGN_REPOSITORY=ghcr.io/acme/iki-production-approvals cosign verify $IMAGE \
  --certificate-identity https://github.com/acme/iki-config/.github/workflows/build.yml@refs/heads/main \
  --certificate-oidc-issuer https://token.actions.githubusercontent.com
```

## Dependency policy (CI)

| Check                                   | Tool                                                                                     | Fails on                                                                     |
| --------------------------------------- | ---------------------------------------------------------------------------------------- | ---------------------------------------------------------------------------- |
| Known vulnerabilities                   | OSV-Scanner over `uv.lock`, `pnpm-lock.yaml`, `Cargo.lock`, `plugins/*/requirements.txt` | any advisory without a documented, time-limited exception                    |
| Licenses                                | OSV-Scanner + cargo-deny                                                                 | a license outside `scripts/supply-chain/allowed-licenses.txt`                |
| Release age                             | uv, pnpm, `scripts/supply-chain/release-age.py`                                          | a release less than 3 days old, or a plugin pin that `uv.lock` doesn't match |
| Rust crate sources                      | cargo-deny                                                                               | git dependencies or registries other than crates.io                          |
| New dependencies in PRs and main pushes | GitHub dependency review                                                                 | moderate+ advisories or disallowed licenses                                  |
| Container image                         | Grype (`.grype.yaml`)                                                                    | high/critical vulnerabilities with a fix available                           |

First-party plugins' environments install only what their pinned, hashed
`requirements.txt` lists. Each pin must be the release the repository's own
lockfile has, so the plugin's tests run exactly what its environment installs.

Exceptions live in `osv-scanner.toml` (vulnerabilities expire on a set date),
`.grype.yaml` and `worker/deny.toml`. Each covers one package and explains why it is safe:

- psycopg (the PostgreSQL driver), jwcrypto (required by django-oauth-toolkit),
  and fpdf2 (inspection PDFs) use LGPL-3.0. Iki imports the unmodified libraries
  and ships their license texts in the server image.
- Biopython, in the protein plugin's environment, is under its own permissive
  license, which has no SPDX identifier.
- numpy's vendored random-number routines are dedicated to the public domain
  (CC0-1.0).
- Data that only development tools read (caniuse-lite, language-subtag-registry,
  mdn-data), and a crate locked only for a platform Iki never builds for.
- regex (Apache-2.0 AND CNRI-Python, the permissive licence of Python 1.6.1),
  which python-hcl2 needs to read OpenTofu modules for the release manifest, in CI
  only.
- A denial-of-service advisory in minimatch, reachable only through ESLint's
  handling of our own lint config. Expires 2027-01-15.

CI tools are installed by `scripts/ci/install-tools.sh` at pinned versions with
SHA-256 checksums. GitHub Actions are pinned by commit SHA.

Run the same checks locally with `make check-deps` and `make check-image`
(`brew install osv-scanner cargo-deny grype syft`).
