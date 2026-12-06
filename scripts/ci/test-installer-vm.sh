#!/usr/bin/env bash
# Build the installer and exercise it on a fresh, disposable Ubuntu server guest: the
# read-only preflight and its refusals, then a real install that is interrupted while
# Helm installs Iki and resumed, Iki's readiness, the owner's passkey sign-in, a record
# written and read back, a no-op rerun, backups to a directory and an NFS share with
# restore tests (one on a damaged backup, which must fail as an alert), a restart during a
# backup that waits for it, and the record again after the restart.
#
# The server image is built here from this commit. The guest's k3s pulls it by digest
# through a local HTTPS registry mirror, as an institution's mirror would serve it; every
# other pinned input comes from its upstream. Uses KVM when this host grants it, and
# QEMU's software virtualization otherwise. Without QEMU here, QEMU runs in a container.
#   IKI_INSTALLER_DRILL_MINUTES  the guest's time limit (default 240)
set -euo pipefail
cd "$(dirname "$0")/../.."
root=$PWD
work=$(mktemp -d)
mirror_pid=""
cleanup() {
  if [[ -n "$mirror_pid" ]]; then kill "$mirror_pid" 2>/dev/null || true; fi
  rm -rf -- "$work"
}
trap cleanup EXIT

case "$(uname -m)" in
  x86_64) arch=amd64 ;;
  aarch64) arch=arm64 ;;
  *) echo "Use an amd64 or arm64 Linux host." >&2; exit 2 ;;
esac
# Ubuntu 24.04, published 2026-11-23, for running QEMU where the host has none.
qemu_base=docker.io/library/ubuntu:24.04@sha256:168a88cc61bdd95c8f871e3903d4e0a525e340c2b28a70dadd6d1503ecc7c391
commit=$(git rev-parse HEAD)
version=0.0.0-dryrun.1
name="iki-installer-$version"
owner=yogesh-dhande

echo "Building the server image for linux/$arch"
docker buildx build --platform "linux/$arch" --file server/Dockerfile \
  --build-arg "IKI_BUILD_REVISION=$commit" --provenance=false --sbom=false \
  --output "type=oci,dest=$work/server.tar" .
mkdir "$work/server"
tar -xf "$work/server.tar" -C "$work/server"
rm "$work/server.tar"
digest=$(python3 -IB -c 'import json, sys; (m,) = json.load(open(sys.argv[1]))["manifests"]; print(m["digest"])' \
  "$work/server/index.json")
echo "Server image $digest"

helm package deploy/helm/iki --version "$version" --app-version "$version" -d "$work"
python3 -IB - "$work/manifest.json" "$version" "$commit" "$digest" <<'PY'
import json
import sys
from pathlib import Path

path, version, commit, digest = sys.argv[1:]
Path(path).write_text(json.dumps({
    "schema_version": 1,
    "tag": f"v{version}",
    "version": version,
    "commit": commit,
    "migration_anchor": {"server_image_digest": digest},
}))
PY
python3 -IB scripts/ci/package_installer.py --chart "$work/iki-$version.tgz" \
  --manifest "$work/manifest.json" --output "$work" --repo "$owner/iki" \
  --tag "v$version" --commit "$commit"

cd "$work"
# The mirror's certificate, from a CA that only the guest's k3s trusts. QEMU's user
# network forwards the guest's 10.0.2.2 to this host's loopback.
openssl req -x509 -newkey rsa:2048 -nodes -days 2 -subj '/CN=Iki drill mirror CA' \
  -addext 'basicConstraints=critical,CA:TRUE' -addext 'keyUsage=critical,keyCertSign' \
  -keyout mirror-ca.key -out mirror-ca.crt >/dev/null 2>&1
openssl req -new -newkey rsa:2048 -nodes -subj /CN=10.0.2.2 \
  -keyout mirror.key -out mirror.csr >/dev/null 2>&1
printf '%s\n' 'subjectAltName=IP:10.0.2.2,IP:127.0.0.1' 'extendedKeyUsage=serverAuth' > mirror.ext
openssl x509 -req -in mirror.csr -CA mirror-ca.crt -CAkey mirror-ca.key -CAcreateserial \
  -days 2 -extfile mirror.ext -out mirror.crt >/dev/null 2>&1
port=$(python3 -IB -c 'import socket; s = socket.socket(); s.bind(("127.0.0.1", 0)); print(s.getsockname()[1])')
python3 -IB "$root/scripts/ci/oci_mirror.py" "$work/server" mirror.crt mirror.key "$port" \
  "$owner/iki-server" 2> mirror.log &
mirror_pid=$!
for _ in {1..50}; do
  curl -fsS --cacert mirror-ca.crt "https://127.0.0.1:$port/v2/" >/dev/null 2>&1 && break
  sleep 0.2
done
curl -fsS --cacert mirror-ca.crt -o /dev/null \
  "https://127.0.0.1:$port/v2/$owner/iki-server/manifests/$digest"

base=https://cloud-images.ubuntu.com/releases/noble/release-20261017
image="ubuntu-24.04-server-cloudimg-$arch.img"
for file in SHA256SUMS SHA256SUMS.gpg "$image"; do
  curl --fail --silent --show-error --location --retry 3 --max-time 180 --remote-name "$base/$file"
done
gpgv --keyring /usr/share/keyrings/ubuntu-cloudimage-keyring.gpg SHA256SUMS.gpg SHA256SUMS
awk -v image="$image" '$2 == image || $2 == "*" image' SHA256SUMS \
  | sha256sum --strict --check -

python3 -IB - "$name" "$port" "$root" <<'PY'
import base64
import sys
from pathlib import Path

name, port, root = sys.argv[1:]
root_path = Path(root)
files = {
    "installer.tar.gz": Path(f"{name}.tar.gz"),
    "installer.tar.gz.sha256": Path(f"{name}.tar.gz.sha256"),
    "mirror-ca.crt": Path("mirror-ca.crt"),
    "guest.sh": root_path / "scripts/ci/installer-vm-guest.sh",
    "installer_vm_check.py": root_path / "scripts/ci/installer_vm_check.py",
    "deploy/dev/virtual_passkey.py": root_path / "deploy/dev/virtual_passkey.py",
}
with Path("user-data").open("w") as config:
    config.write("#cloud-config\nusers: [default]\nwrite_files:\n")
    for filename, source in files.items():
        content = base64.b64encode(source.read_bytes()).decode("ascii")
        config.write(
            f"  - path: /var/tmp/iki-installer-drill/{filename}\n"
            f"    encoding: b64\n    content: {content}\n"
        )
    config.write(f"runcmd:\n  - [bash, /var/tmp/iki-installer-drill/guest.sh, {name}, '{port}']\n")
Path("meta-data").write_text("instance-id: iki-installer-drill\nlocal-hostname: iki-installer-drill\n")
PY

if [[ "$arch" == amd64 ]]; then
  qemu=qemu-system-x86_64
  machine=(-machine q35)
  cpu=max
  disks=(-drive file=guest.qcow2,if=virtio -drive file=seed.iso,media=cdrom,readonly=on)
  packages=(qemu-system-x86)
else
  qemu=qemu-system-aarch64
  machine=(-machine virt,gic-version=3 -bios /usr/share/qemu-efi-aarch64/QEMU_EFI.fd)
  cpu=cortex-a72
  disks=(
    -drive if=none,file=guest.qcow2,id=os -device virtio-blk-pci,drive=os
    -drive if=none,file=seed.iso,format=raw,readonly=on,id=seed -device virtio-blk-pci,drive=seed
  )
  packages=(qemu-system-arm qemu-efi-aarch64)
fi
# Hosted runners may expose KVM without granting access to it.
accel=(-accel tcg,thread=multi -cpu "$cpu")
devices=()
if [[ -r /dev/kvm && -w /dev/kvm ]]; then
  accel=(-accel kvm -cpu host)
  devices=(--device /dev/kvm)
fi
minutes=${IKI_INSTALLER_DRILL_MINUTES:-240}
guest=(
  bash -c 'cloud-localds seed.iso user-data meta-data &&
    qemu-img create -f qcow2 -F qcow2 -b "$1" guest.qcow2 64G >/dev/null && shift &&
    exec "$@"' guest "$image"
  timeout "${minutes}m" "$qemu" "${machine[@]}" "${accel[@]}" -smp 8 -m 12G
  "${disks[@]}" -object rng-random,filename=/dev/urandom,id=rng -device virtio-rng-pci,rng=rng
  -netdev user,id=guestnet -device virtio-net-pci,netdev=guestnet,romfile=
  -display none -serial file:console.log -monitor none -no-reboot
)
echo "Booting Ubuntu 24.04 $arch (${accel[1]%%,*}) for up to $minutes minutes"
# The guest's steps as it reaches them; its whole console follows at the end.
tail -n +1 -F --pid=$$ console.log 2>/dev/null | grep -a --line-buffered '^== ' &
rc=0
if command -v "$qemu" >/dev/null && command -v cloud-localds >/dev/null; then
  "${guest[@]}" || rc=$?
else
  docker build --quiet --tag iki-installer-drill-qemu - >/dev/null <<EOF
FROM $qemu_base
RUN apt-get update && DEBIAN_FRONTEND=noninteractive apt-get install -y \
    --no-install-recommends ${packages[*]} qemu-utils cloud-image-utils \
 && rm -rf /var/lib/apt/lists/*
EOF
  docker run --rm --network host --user "$(id -u):$(id -g)" "${devices[@]}" \
    -v "$work:$work" -w "$work" iki-installer-drill-qemu "${guest[@]}" || rc=$?
fi
if [[ -f console.log ]]; then tail -400 console.log; fi
[[ "$rc" -eq 0 ]] && grep -q '^IKI_INSTALLER_DRILL_RC=0' console.log
