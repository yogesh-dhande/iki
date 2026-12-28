#!/usr/bin/env bash
# The installer drills' inputs, built from this commit: the first-party server and worker
# images for ARCH twice (ADRs 0400 and 0402), as the release installed first (on images
# under a revision of its own, so each pair differs) and the next one it upgrades to, in
# one OCI layout (OUT/server) as one registry would serve them; and the installer archive
# of each release, with its .sha256.
#   installer-drill-inputs.sh OUT amd64|arm64
# OUT/inputs.env names the versions, digests and image repository for the drill to source.
# IKI_SERVER_WASM names a folder of the server's verified Wasm (build-server-wasm.yml's
# artifact) for the builds to use instead of building it: the Wasm is built on amd64
# alone, which an arm64 runner can't emulate.
set -euo pipefail
# A failed step inside build's command substitution stops the build there.
shopt -s inherit_errexit
cd "$(dirname "$0")/../.."
out=$1
arch=$2
mkdir -p "$out"
commit=$(git rev-parse HEAD)
previous_commit=$(printf 'Iki installer drill: the release before %s' "$commit" | sha1sum | cut -c1-40)
version=0.0.0-dryrun.1
next_version=0.0.0-dryrun.2
owner=yogesh-dhande
repository=$owner/iki-server-first-party
worker_repository=$owner/iki-worker-first-party

wasm=()
if [[ -n "${IKI_SERVER_WASM:-}" ]]; then
  scripts/verify-server-wasm.sh "$IKI_SERVER_WASM" >&2
  wasm=(--build-context "server-wasm-artifacts=$IKI_SERVER_WASM")
fi

# layout NAME: OUT/NAME.tar's OCI layout, extracted as OUT/NAME; prints its image's digest.
layout() {
  mkdir "$out/$1"
  tar -xf "$out/$1.tar" -C "$out/$1"
  rm "$out/$1.tar"
  python3 -IB -c 'import json, sys; (m,) = json.load(open(sys.argv[1]))["manifests"]; print(m["digest"])' \
    "$out/$1/index.json"
}
# build REVISION NAME: the server image built at REVISION, its digest in OUT/NAME.base,
# and the first-party server image on it, as the OCI layout OUT/NAME; prints its digest.
build() {
  echo "Building the server image for linux/$arch at revision $1" >&2
  docker buildx build --platform "linux/$arch" --file server/Dockerfile "${wasm[@]}" \
    --build-arg "IKI_BUILD_REVISION=$1" --provenance=false --sbom=false \
    --output "type=oci,dest=$out/$2-base.tar" . >&2
  layout "$2-base" > "$out/$2.base"
  echo "Building the first-party server image on $(cat "$out/$2.base")" >&2
  scripts/ci/first-party-image.sh server \
    "oci-layout://$(cd "$out" && pwd)/$2-base@$(cat "$out/$2.base")" \
    --platform "linux/$arch" --output "type=oci,dest=$out/$2.tar" >&2
  python3 -IB -c 'import shutil, sys; shutil.rmtree(sys.argv[1])' "$out/$2-base"
  layout "$2"
}
# build_worker REVISION NAME: the first-party worker image on the worker image, labelled
# with REVISION so each release's differs, as the OCI layout OUT/NAME; prints its digest.
build_worker() {
  echo "Building the first-party worker image for linux/$arch at revision $1" >&2
  scripts/ci/first-party-image.sh worker \
    "oci-layout://$(cd "$out" && pwd)/worker-base@$(cat "$out/worker.base")" \
    --platform "linux/$arch" --label "org.opencontainers.image.revision=$1" \
    --output "type=oci,dest=$out/$2.tar" >&2
  layout "$2"
}
# merge NAME: OUT/NAME's images into OUT/server, which then serves them all, as one
# registry would.
merge() {
  python3 -IB - "$out/server" "$out/$1" <<'PY'
import json
import shutil
import sys
from pathlib import Path

into, other = Path(sys.argv[1]), Path(sys.argv[2])
for blob in (other / "blobs" / "sha256").iterdir():
    if not (into / "blobs" / "sha256" / blob.name).exists():
        shutil.copyfile(blob, into / "blobs" / "sha256" / blob.name)
index = json.loads((into / "index.json").read_text())
index["manifests"] += json.loads((other / "index.json").read_text())["manifests"]
(into / "index.json").write_text(json.dumps(index))
shutil.rmtree(other)
PY
}
previous_digest=$(build "$previous_commit" server)
digest=$(build "$commit" next)
echo "First-party server images $previous_digest (installed first) and $digest (the upgrade)"
merge next
echo "Building the worker image for linux/$arch" >&2
docker buildx build --platform "linux/$arch" --file worker/Dockerfile \
  --provenance=false --sbom=false --output "type=oci,dest=$out/worker-base.tar" . >&2
layout worker-base > "$out/worker.base"
previous_worker_digest=$(build_worker "$previous_commit" worker)
worker_digest=$(build_worker "$commit" next-worker)
python3 -IB -c 'import shutil, sys; shutil.rmtree(sys.argv[1])' "$out/worker-base"
echo "First-party worker images $previous_worker_digest (installed first) and $worker_digest"
merge worker
merge next-worker

# package VERSION COMMIT DIGEST BASE WORKER: the installer archive of that release, whose
# first-party server image DIGEST is built on the server image BASE, and whose first-party
# worker image is WORKER.
package() {
  helm package deploy/helm/iki --version "$1" --app-version "$1" -d "$out"
  python3 -B - "$out/manifest-$1.json" "$1" "$2" "$3" "$4" "$5" <<'PY'
import json
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, "scripts/ci")
import first_party_lock

path, version, commit, digest, base, worker = sys.argv[1:]
head = subprocess.check_output(["git", "rev-parse", "HEAD"], text=True).strip()
lock = first_party_lock.lock_text(Path("."), head)
# Both images come from this checkout, so they list its table's LTS lines, as a release does.
anchors = json.loads(Path("spec/src/iki_spec/migration_api.json").read_text())["anchors"]
Path(path).write_text(json.dumps({
    "schema_version": 1,
    "tag": f"v{version}",
    "version": version,
    "commit": commit,
    "migration_anchor": {"server_image_digest": base},
    "first_party": {
        "server_image_digest": digest,
        "worker_image_digest": worker,
        "plugin_lockfile_sha256": first_party_lock.sha256(lock),
        "plugins": first_party_lock.plugins(Path("."), head),
    },
    "lts_lines": [row["release"] for row in anchors if row["lts"]],
}))
PY
  # Signed as the release signs it, by a Sigstore of the drill's own: the package carries
  # the bundle beside the manifest, and the installation keeps both.
  uv run --frozen python -I scripts/ci/fake_sigstore.py "$out/manifest-$1.json" \
    "https://github.com/$owner/iki/.github/workflows/release.yml@refs/tags/v$1"
  python3 -IB scripts/ci/package_installer.py --chart "$out/iki-$1.tgz" \
    --manifest "$out/manifest-$1.json" --output "$out" --repo "$owner/iki" \
    --tag "v$1" --commit "$2"
}
package "$version" "$previous_commit" "$previous_digest" "$(cat "$out/server.base")" \
  "$previous_worker_digest"
package "$next_version" "$commit" "$digest" "$(cat "$out/next.base")" "$worker_digest"

cat > "$out/inputs.env" <<ENV
version=$version
next_version=$next_version
owner=$owner
repository=$repository
worker_repository=$worker_repository
previous_digest=$previous_digest
digest=$digest
previous_worker_digest=$previous_worker_digest
worker_digest=$worker_digest
ENV
