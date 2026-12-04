#!/usr/bin/env bash
# Build the installer and exercise it on a fresh, disposable Ubuntu server guest.
set -euo pipefail
cd "$(dirname "$0")/../.."
root=$PWD
work=$(mktemp -d)
trap 'rm -rf -- "$work"' EXIT

case "$(uname -m)" in
  x86_64) arch=amd64 ;;
  aarch64) arch=arm64 ;;
  *) echo "Use an amd64 or arm64 Linux host." >&2; exit 2 ;;
esac
commit=$(git rev-parse HEAD)
version=0.0.0-dryrun.1
name="iki-installer-$version"
helm package deploy/helm/iki --version "$version" --app-version "$version" -d "$work"
python3 -IB - "$work/manifest.json" "$version" "$commit" <<'PY'
import json
import sys
from pathlib import Path

path, version, commit = sys.argv[1:]
Path(path).write_text(json.dumps({
    "schema_version": 1,
    "tag": f"v{version}",
    "version": version,
    "commit": commit,
    "migration_anchor": {"server_image_digest": "sha256:" + "b" * 64},
}))
PY
python3 -IB scripts/ci/package_installer.py --chart "$work/iki-$version.tgz" \
  --manifest "$work/manifest.json" --output "$work" --repo yogesh-dhande/iki \
  --tag "v$version" --commit "$commit"

cd "$work"
base=https://cloud-images.ubuntu.com/releases/noble/release-20261017
image="ubuntu-24.04-server-cloudimg-$arch.img"
for file in SHA256SUMS SHA256SUMS.gpg "$image"; do
  curl --fail --silent --show-error --location --retry 3 --max-time 180 --remote-name "$base/$file"
done
gpgv --keyring /usr/share/keyrings/ubuntu-cloudimage-keyring.gpg SHA256SUMS.gpg SHA256SUMS
awk -v image="$image" '$2 == image || $2 == "*" image' SHA256SUMS \
  | sha256sum --strict --check -
qemu-img create -f qcow2 -F qcow2 -b "$image" guest.qcow2 64G

python3 -IB - "$name" "$root/scripts/ci/installer-vm-guest.sh" <<'PY'
import base64
import sys
from pathlib import Path

name, guest_script = sys.argv[1:]
files = {
    "installer.tar.gz": Path(f"{name}.tar.gz"),
    "installer.tar.gz.sha256": Path(f"{name}.tar.gz.sha256"),
    "guest.sh": Path(guest_script),
}
with Path("user-data").open("w") as config:
    config.write("#cloud-config\nusers: [default]\nwrite_files:\n")
    for filename, source in files.items():
        content = base64.b64encode(source.read_bytes()).decode("ascii")
        config.write(
            f"  - path: /var/tmp/iki-installer-drill/{filename}\n"
            f"    encoding: b64\n    content: {content}\n"
        )
    config.write(f"runcmd:\n  - [bash, /var/tmp/iki-installer-drill/guest.sh, {name}]\n")
Path("meta-data").write_text("instance-id: iki-installer-drill\nlocal-hostname: iki-installer-drill\n")
PY
cloud-localds seed.iso user-data meta-data

accel=tcg,thread=multi
if [[ "$arch" == amd64 ]]; then
  qemu=qemu-system-x86_64
  machine=(-machine q35)
  cpu=max
  disks=(-drive file=guest.qcow2,if=virtio -drive file=seed.iso,media=cdrom,readonly=on)
else
  qemu=qemu-system-aarch64
  machine=(-machine virt,gic-version=3 -bios /usr/share/qemu-efi-aarch64/QEMU_EFI.fd)
  cpu=cortex-a72
  disks=(
    -drive if=none,file=guest.qcow2,id=os -device virtio-blk-pci,drive=os
    -drive if=none,file=seed.iso,format=raw,readonly=on,id=seed -device virtio-blk-pci,drive=seed
  )
fi
if [[ -r /dev/kvm && -w /dev/kvm ]] && timeout 10s "$qemu" -accel kvm -cpu host \
  "${machine[@]}" -display none -nodefaults -S -monitor stdio <<< quit >/dev/null 2>&1; then
  accel=kvm
  cpu=host
fi

echo "Booting Ubuntu 24.04 $arch with $accel"
rc=0
timeout 22m "$qemu" "${machine[@]}" -accel "$accel" -cpu "$cpu" -smp 4 -m 11G \
  "${disks[@]}" -object rng-random,filename=/dev/urandom,id=rng -device virtio-rng-pci,rng=rng \
  -netdev user,id=guestnet,restrict=on -device virtio-net-pci,netdev=guestnet,romfile= \
  -display none -serial file:console.log -monitor none -no-reboot || rc=$?
if [[ -f console.log ]]; then tail -200 console.log; fi
[[ "$rc" -eq 0 ]] && grep -q '^IKI_INSTALLER_DRILL_RC=0' console.log
