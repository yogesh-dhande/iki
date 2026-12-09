#!/usr/bin/env bash
# Build the installer and exercise it on a fresh, disposable Ubuntu server guest: the
# read-only preflight and its refusals, then a real install that is interrupted while
# Helm installs Iki and resumed, Iki's readiness, the owner's passkey sign-in, a record
# written and read back, a no-op rerun, backups to a directory and an NFS share with
# restore tests (one on a damaged backup, which must fail as an alert), a restart during a
# backup that waits for it, and the record again after the restart. Then upgrades: one
# made to fail after its migration, through the drill's fault injection, which rolls back
# to its recovery point; one that moves to the next release; and the refusals of a rerun
# and of an earlier release.
#
# A second guest installs Iki for one person on that machine alone, with the sample data:
# nothing answers from another machine, not even by routing to the cluster's addresses;
# the owner opens the installer's one-time link in Chromium, creates a passkey with its
# virtual authenticator and signs in; the sample project is there, its registry offered
# to no team, and it archives; loading the samples again changes nothing; and owner-reset
# gives a link that replaces the passkey.
#
# The server images are built here from this commit: the installed release, under a
# revision of its own, and the next one. The guest's k3s pulls them by digest
# through a local HTTPS registry mirror, as an institution's mirror would serve it; every
# other pinned input comes from its upstream. Uses KVM when this host grants it, and
# QEMU's software virtualization otherwise. Without QEMU here, QEMU runs in a container.
#   IKI_INSTALLER_DRILL_MINUTES    each guest's time limit (default 240)
#   IKI_INSTALLER_DRILL_SCENARIOS  which guests boot: server, personal or both (the default)
#   --native                       one scenario directly on a disposable ARM64 Actions runner
set -euo pipefail
cd "$(dirname "$0")/../.."
root=$PWD
native=0
scenarios=${IKI_INSTALLER_DRILL_SCENARIOS:-server personal}
if [[ ${1:-} == --native && $# == 1 ]]; then
  if [[ ${GITHUB_ACTIONS:-} != true || ${RUNNER_ENVIRONMENT:-} != github-hosted ||
        ${RUNNER_ARCH:-} != ARM64 || $(uname -m) != aarch64 ||
        ( "$scenarios" != server && "$scenarios" != personal ) ]]; then
    echo "Native installation requires a disposable hosted ARM64 runner and one scenario." >&2
    exit 2
  fi
  native=1
elif [[ $# != 0 ]]; then
  echo "Usage: $0 [--native]" >&2
  exit 2
fi
work=$(mktemp -d)
mirror_pid=""
cleanup() {
  if [[ -n "$mirror_pid" ]]; then kill "$mirror_pid" 2>/dev/null || true; fi
  if (( native )); then
    sudo rm -rf -- "$work"
  else
    rm -rf -- "$work"
  fi
}
trap cleanup EXIT

case "$(uname -m)" in
  x86_64) arch=amd64 ;;
  aarch64) arch=arm64 ;;
  *) echo "Use an amd64 or arm64 Linux host." >&2; exit 2 ;;
esac
# Ubuntu 24.04, published 2026-11-23, for running QEMU where the host has none.
qemu_base=docker.io/library/ubuntu:24.04@sha256:168a88cc61bdd95c8f871e3903d4e0a525e340c2b28a70dadd6d1503ecc7c391
# The server images and the two installer archives, from this commit.
bash scripts/ci/installer-drill-inputs.sh "$work" "$arch"
# shellcheck source=/dev/null
. "$work/inputs.env"
name="iki-installer-$version"
next_name="iki-installer-$next_version"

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
for served in "$previous_digest" "$digest"; do
  curl -fsS --cacert mirror-ca.crt -o /dev/null \
    "https://127.0.0.1:$port/v2/$owner/iki-server/manifests/$served"
done

# The browser the personal guest drives, pinned by the hashes in uv.lock.
python3 -IB - "$root/uv.lock" > browser-requirements.txt <<'PY'
import sys
import tomllib

packages = {p["name"]: p for p in tomllib.load(open(sys.argv[1], "rb"))["package"]}
wanted = ["playwright", *(d["name"] for d in packages["playwright"].get("dependencies", []))]
for name in wanted:
    package = packages[name]
    hashes = " ".join(f"--hash={w['hash']}" for w in package.get("wheels", []))
    print(f"{name}=={package['version']} {hashes}")
PY

# Stage the scenario's fixtures on the runner or encode them in the guest's cloud-init.
user_data() {
  python3 -IB - "$1" "$name" "$port" "$root" "$next_name" "$native" <<'PY'
import base64
import shutil
import sys
from pathlib import Path

scenario, name, port, root, next_name, native = sys.argv[1:]
root_path = Path(root)
files = {
    "installer.tar.gz": Path(f"{name}.tar.gz"),
    "installer.tar.gz.sha256": Path(f"{name}.tar.gz.sha256"),
    "mirror-ca.crt": Path("mirror-ca.crt"),
    "installer_vm_check.py": root_path / "scripts/ci/installer_vm_check.py",
    "deploy/dev/virtual_passkey.py": root_path / "deploy/dev/virtual_passkey.py",
}
if scenario == "server":
    files |= {
        "next.tar.gz": Path(f"{next_name}.tar.gz"),
        "next.tar.gz.sha256": Path(f"{next_name}.tar.gz.sha256"),
        # The drill's fault injection, which no release ships, for the upgrade that must fail.
        "drill_faults.py": root_path / "deploy/installer/drill_faults.py",
        "guest.sh": root_path / "scripts/ci/installer-vm-guest.sh",
    }
    command = f"[bash, /var/tmp/iki-installer-drill/guest.sh, {name}, '{port}', {next_name}]"
else:
    files |= {
        "guest.sh": root_path / "scripts/ci/installer-vm-personal.sh",
        "installer_vm_browser.py": root_path / "scripts/ci/installer_vm_browser.py",
        "browser-requirements.txt": Path("browser-requirements.txt"),
    }
    command = f"[bash, /var/tmp/iki-installer-drill/guest.sh, {name}, '{port}']"
if native == "1":
    for filename, source in files.items():
        destination = Path(filename)
        if source.resolve() != destination.resolve():
            destination.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(source, destination)
    sys.exit()
with Path("user-data").open("w") as config:
    config.write("#cloud-config\nusers: [default]\nwrite_files:\n")
    for filename, source in files.items():
        content = base64.b64encode(source.read_bytes()).decode("ascii")
        config.write(
            f"  - path: /var/tmp/iki-installer-drill/{filename}\n"
            f"    encoding: b64\n    content: {content}\n"
        )
    config.write(f"runcmd:\n  - {command}\n")
Path("meta-data").write_text(
    f"instance-id: iki-installer-drill-{scenario}\nlocal-hostname: iki-installer-drill\n"
)
PY
}

if (( native )); then
  user_data "$scenarios"
  # The runner account owns the fixtures; ubuntu runs the read-only preflight.
  chmod 0711 "$work"
  getent passwd ubuntu >/dev/null || sudo useradd --create-home ubuntu
  echo "Installing on the fresh Ubuntu ARM64 runner for the $scenarios drill"
  # The installer asks systemd to mount the backup export. Check and use that same host mount.
  sudo nsenter --target 1 --mount env \
    IKI_INSTALLER_DRILL_DIR="$work" IKI_INSTALLER_DRILL_MIRROR_HOST=127.0.0.1 \
    bash "$work/guest.sh" "$name" "$port" "$next_name"
  echo "IKI_INSTALLER_DRILL_SCENARIO $scenarios passed"
  exit
fi

base=https://cloud-images.ubuntu.com/releases/noble/release-20261017
image="ubuntu-24.04-server-cloudimg-$arch.img"
for file in SHA256SUMS SHA256SUMS.gpg "$image"; do
  curl --fail --silent --show-error --location --retry 3 --max-time 180 --remote-name "$base/$file"
done
gpgv --keyring /usr/share/keyrings/ubuntu-cloudimage-keyring.gpg SHA256SUMS.gpg SHA256SUMS
awk -v image="$image" '$2 == image || $2 == "*" image' SHA256SUMS | sha256sum --strict --check -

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
  bash -c 'rm -f guest.qcow2 seed.iso && cloud-localds seed.iso user-data meta-data &&
    qemu-img create -f qcow2 -F qcow2 -b "$1" guest.qcow2 64G >/dev/null && shift &&
    exec "$@"' guest "$image"
  timeout "${minutes}m" "$qemu" "${machine[@]}" "${accel[@]}" -smp 8 -m 12G
  "${disks[@]}" -object rng-random,filename=/dev/urandom,id=rng -device virtio-rng-pci,rng=rng
  -netdev user,id=guestnet -device virtio-net-pci,netdev=guestnet,romfile=
  -display none -monitor none -no-reboot
)
if ! { command -v "$qemu" >/dev/null && command -v cloud-localds >/dev/null; }; then
  docker build --quiet --tag iki-installer-drill-qemu - >/dev/null <<EOF
FROM $qemu_base
RUN apt-get update && DEBIAN_FRONTEND=noninteractive apt-get install -y \
    --no-install-recommends ${packages[*]} qemu-utils cloud-image-utils \
 && rm -rf /var/lib/apt/lists/*
EOF
  guest=(docker run --rm --network host --user "$(id -u):$(id -g)" "${devices[@]}"
    -v "$work:$work" -w "$work" iki-installer-drill-qemu "${guest[@]}")
fi

# boot SCENARIO: a fresh guest runs that scenario, with its console in console-SCENARIO.log.
boot() {
  local rc=0 began=$SECONDS console="console-$1.log"
  user_data "$1"
  touch "$console"
  echo "Booting Ubuntu 24.04 $arch (${accel[1]%%,*}) for the $1 drill, up to $minutes minutes"
  # The guest's steps as it reaches them; its whole console follows at the end.
  tail -n +1 -F --pid=$$ "$console" 2>/dev/null | grep -a --line-buffered '^== ' &
  "${guest[@]}" -serial "file:$console" || rc=$?
  tail -400 "$console"
  echo "The $1 drill took $(((SECONDS - began) / 60)) min $(((SECONDS - began) % 60)) s"
  [[ "$rc" -eq 0 ]] && grep -q '^IKI_INSTALLER_DRILL_RC=0' "$console"
}

status=0
for scenario in $scenarios; do
  case "$scenario" in
    server | personal) ;;
    *) echo "Unknown drill scenario: $scenario" >&2; exit 2 ;;
  esac
  if boot "$scenario"; then
    echo "IKI_INSTALLER_DRILL_SCENARIO $scenario passed"
  else
    echo "IKI_INSTALLER_DRILL_SCENARIO $scenario FAILED"
    status=1
  fi
done
exit "$status"
