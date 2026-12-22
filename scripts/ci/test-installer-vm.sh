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
# The move scenario (ADR 0380) boots three times: a personal Iki writes a postdoc's work and
# starts a move, read-only; a second guest, the lab's Iki, trusts its key with the installer,
# imports the move, applies it and checks the records, their history and where they're from;
# then the personal guest again, from its own disk, ends the move with the lab's receipt and
# is writable again. The host passes the move's folder between them.
#
# Two more guests install Iki on an institution's PostgreSQL, one per supported major (17
# and 18), which runs here in a container with its own CA and the roles a DBA would make:
# the restore test restores each point on the same major with the same roles; an upgrade
# without a rollback database is refused; one made to fail after its migration restores its
# point into the operator's empty database and moves Iki to it, leaving the failed one; and,
# once the operator has emptied that one, the upgrade to the next release passes. Before the
# upgrades, the institution changes its services under each (ADR 0393): on 17, passwords, a
# connection pooler, and Iki's HTTPS certificate and its CA, with a change that fails and one
# that is cut off; on 18, the S3 store's endpoint, key and CA, and a move of the database to
# another server. Every later step runs on the changed settings.
#
# The server images are built here from this commit: the installed release, under a
# revision of its own, and the next one. The guest's k3s pulls them by digest
# through a local HTTPS registry mirror, as an institution's mirror would serve it; every
# other pinned input comes from its upstream. Uses KVM when this host grants it, and
# QEMU's software virtualization otherwise. Without QEMU here, QEMU runs in a container.
#   IKI_INSTALLER_DRILL_MINUTES    each guest's time limit (default 240)
#   IKI_INSTALLER_DRILL_SCENARIOS  which guests boot, of server, personal, external-17,
#                                  external-18, external-published and move (move isn't
#                                  native, since it needs two machines)
#   IKI_INSTALLER_DRILL_CPUS, _MEMORY  each guest's size (default 8 and 12G); 4 and 9G is
#                                  about the smallest server the installer accepts
#   --native                       one scenario directly on a disposable ARM64 Actions runner
set -euo pipefail
cd "$(dirname "$0")/../.."
root=$PWD
native=0
scenarios=${IKI_INSTALLER_DRILL_SCENARIOS:-server personal external-17 external-18 external-published move}
if [[ ${1:-} == --native && $# == 1 ]]; then
  if [[ ${GITHUB_ACTIONS:-} != true || ${RUNNER_ENVIRONMENT:-} != github-hosted ||
        ${RUNNER_ARCH:-} != ARM64 || $(uname -m) != aarch64 ||
        ! "$scenarios" =~ ^(server|personal|external-1[78])$ ]]; then
    echo "Native installation requires a disposable hosted ARM64 runner and one scenario." >&2
    exit 2
  fi
  native=1
elif [[ $# != 0 ]]; then
  echo "Usage: $0 [--native]" >&2
  exit 2
fi
work=$(mktemp -d)
# shellcheck source=scripts/ci/installer-drill-services.sh
. scripts/ci/installer-drill-services.sh
mirror_pid=""
services=()
exchange_port=""
exchange_pid=""
cleanup() {
  if [[ -n "$mirror_pid" ]]; then kill "$mirror_pid" 2>/dev/null || true; fi
  if (( ${#services[@]} )); then docker rm --force "${services[@]}" >/dev/null 2>&1 || true; fi
  if [[ -n "$exchange_pid" ]]; then kill "$exchange_pid" 2>/dev/null || true; fi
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

# The institution's PostgreSQL for an external scenario: the official image of the major, with
# TLS from a CA of its own and the roles its DBA makes for Iki (docs/installer.md). QEMU's user
# network forwards the guest's 10.0.2.2 to this host's loopback; a native run reaches this
# host's own address.
declare -A postgres_images=(
  [17]=docker.io/library/postgres:17.11-bookworm@sha256:665dc7b37ac52a17e298511414c21d23ffa4e6a6ef6225b3e5d59c7afb35e994
  [18]=docker.io/library/postgres:18.6-bookworm@sha256:f1ea2a1a4fb7b68d4836be1fdcb8a6466a89b072158bf9d97663600538c294c5
)
start_database() {
  local major=$1 host bind db_port admin owner app check container server
  if (( native )); then
    host=$(ip -4 -o route get 1.1.1.1 | sed -n 's/.* src \([0-9.]*\).*/\1/p')
    bind=$host
  else
    host=10.0.2.2
    # QEMU's default guest address. The negative fixture runs inside the guest.
    if [[ ${2:-} == published ]]; then host=10.0.2.15; fi
    bind=127.0.0.1
  fi
  db_port=$(free_port)
  service_certificate "$work/db" "$work/db-ca.crt"
  admin=$(openssl rand -hex 16) owner=$(openssl rand -hex 16)
  app=$(openssl rand -hex 16) check=$(openssl rand -hex 16)
  # The DBA's part: Iki's schema owner, its app role, a read-only role for upgrade checks,
  # Iki's database, and an empty one for an upgrade's rollback.
  database_roles "$owner" "$app" "$check" > "$work/db/roles.sql"
  printf '%s\n' "db_host=$host" "db_port=$db_port" "db_major=$major" "admin_password=$admin" \
    "owner_password=$owner" "app_password=$app" "check_password=$check" > "$work/db.env"
  if [[ ${2:-} == published ]]; then
    echo "published_image=${postgres_images[$major]}" >> "$work/db.env"
    return
  fi
  container=iki-installer-drill-postgres-$major-$$
  services+=("$container")
  server=$(run_postgres "$container" "${postgres_images[$major]}" "$work/db" "$db_port" "$admin")
  grep -qE "^$major\." <<< "$server"
  echo "PostgreSQL $major for the drill answers at $host:$db_port"
  if [[ "$major" == 18 ]]; then start_new_services "$major" "$admin"; fi
}

database_roles() {
  cat <<SQL
CREATE ROLE iki_owner LOGIN PASSWORD '$1';
CREATE ROLE iki_runtime LOGIN PASSWORD '$2';
CREATE ROLE iki_check LOGIN PASSWORD '$3' IN ROLE pg_read_all_data;
ALTER ROLE iki_check SET default_transaction_read_only = on;
CREATE DATABASE iki_lab OWNER iki_owner;
CREATE DATABASE iki_rollback OWNER iki_owner;
SQL
}

# What the institution changes to: a second PostgreSQL server with other passwords and
# another CA, and an S3 store with an endpoint, key and CA to change to.
start_new_services() {
  local owner app check port image
  owner=$(openssl rand -hex 16) app=$(openssl rand -hex 16) check=$(openssl rand -hex 16)
  port=$(free_port)
  service_certificate "$work/db-new" "$work/db-new-ca.crt"
  database_roles "$owner" "$app" "$check" > "$work/db-new/roles.sql"
  printf '%s\n' "new_db_port=$port" "new_owner_password=$owner" "new_app_password=$app" \
    "new_check_password=$check" >> "$work/db.env"
  services+=("iki-installer-drill-postgres-new-$$" "iki-installer-drill-store-$$"
    "iki-installer-drill-mail-$$-tls" "iki-installer-drill-mail-$$-plain")
  run_postgres "iki-installer-drill-postgres-new-$$" "${postgres_images[$1]}" \
    "$work/db-new" "$port" "$2" >/dev/null
  image=$(python3 -IB -c 'import json, sys
print(json.load(open(sys.argv[1]))["seaweedfs"]["image"])' "$root/deploy/installer/dependencies.json")
  run_store "iki-installer-drill-store-$$" "$image" "$work/store"
  cat "$work/store/store.env" >> "$work/db.env"
  run_mail "iki-installer-drill-mail-$$" "$work/mail"
  cat "$work/mail/mail.env" >> "$work/db.env"
  echo "The drill's second PostgreSQL, its S3 store and its mail servers answer"
}

# Stage the scenario's fixtures on the runner or encode them in the guest's cloud-init.
user_data() {
  python3 -IB - "$1" "$name" "$port" "$root" "$next_name" "$native" "${exchange_port:-0}" <<'PY'
import base64
import shutil
import sys
from pathlib import Path

scenario, name, port, root, next_name, native, exchange = sys.argv[1:]
root_path = Path(root)
files = {
    "installer.tar.gz": Path(f"{name}.tar.gz"),
    "installer.tar.gz.sha256": Path(f"{name}.tar.gz.sha256"),
    "mirror-ca.crt": Path("mirror-ca.crt"),
    "installer_vm_check.py": root_path / "scripts/ci/installer_vm_check.py",
    "deploy/dev/virtual_passkey.py": root_path / "deploy/dev/virtual_passkey.py",
}
if scenario.startswith("move-"):
    role = scenario.removeprefix("move-")
    files = {
        "mirror-ca.crt": Path("mirror-ca.crt"),
        "installer_vm_move.py": root_path / "scripts/ci/installer_vm_move.py",
        "deploy/dev/virtual_passkey.py": root_path / "deploy/dev/virtual_passkey.py",
        "guest.sh": root_path / "scripts/ci/installer-vm-move.sh",
    }
    if role != "end":
        files |= {
            "installer.tar.gz": Path(f"{name}.tar.gz"),
            "installer.tar.gz.sha256": Path(f"{name}.tar.gz.sha256"),
        }
    command = (
        f"[bash, /var/tmp/iki-installer-drill/guest.sh, {role}, {name}, '{port}', '{exchange}']"
    )
elif scenario.startswith("external-"):
    files |= {
        "next.tar.gz": Path(f"{next_name}.tar.gz"),
        "next.tar.gz.sha256": Path(f"{next_name}.tar.gz.sha256"),
        "drill_faults.py": root_path / "deploy/installer/drill_faults.py",
        "guest.sh": root_path / "scripts/ci/installer-vm-external.sh",
        "settings.sh": root_path / "scripts/ci/installer-vm-settings.sh",
        "db-ca.crt": Path("db-ca.crt"),
        "db.env": Path("db.env"),
    }
    if scenario == "external-18":
        files |= {
            "db-new-ca.crt": Path("db-new-ca.crt"),
            "store-first-ca.crt": Path("store/first-ca.crt"),
            "store-second-ca.crt": Path("store/second-ca.crt"),
            "mail-ca.crt": Path("mail/ca.crt"),
        }
    if scenario == "external-published":
        for fixture in ("server.crt", "server.key", "roles.sql"):
            files[f"db/{fixture}"] = Path("db") / fixture
    command = f"[bash, /var/tmp/iki-installer-drill/guest.sh, {name}, '{port}', {next_name}]"
elif scenario == "server":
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
    config.write("#cloud-config\nusers: [default]\n")
    # The image's own upgrades would restart systemd under the drill: a run once lost its
    # systemctl call to systemd re-executing itself. The drill installs what it needs.
    config.write(
        "bootcmd:\n  - [systemctl, mask, --now, apt-daily.timer, apt-daily-upgrade.timer, "
        "apt-daily.service, apt-daily-upgrade.service, unattended-upgrades.service]\n"
    )
    config.write("write_files:\n")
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
  # On some disposable ARM runners a loopback listener already owns 443.
  # Record the owner, and close only that socket. Preflight still checks
  # every listener, including any that reappears or binds another address.
  sudo ss -Hltpn 'sport = :443'
  sudo ss -K -4tn state listening 'src 127.0.0.2 and sport = :443'
  if [[ "$scenarios" == external-* ]]; then start_database "${scenarios#external-}"; fi
  user_data "$scenarios"
  # The runner account owns the fixtures; ubuntu runs the read-only preflight.
  chmod 0711 "$work"
  getent passwd ubuntu >/dev/null || sudo useradd --create-home ubuntu
  echo "Installing on the fresh Ubuntu ARM64 runner for the $scenarios drill"
  sudo env IKI_INSTALLER_DRILL_DIR="$work" IKI_INSTALLER_DRILL_MIRROR_HOST=127.0.0.1 \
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
# A guest booted again keeps its disk (keep-disk): the move scenario's personal Iki.
guest=(
  bash -c 'rm -f seed.iso && cloud-localds seed.iso user-data meta-data &&
    if [[ -e keep-disk ]]; then rm -f keep-disk; else rm -f guest.qcow2 &&
      qemu-img create -f qcow2 -F qcow2 -b "$1" guest.qcow2 64G >/dev/null; fi && shift &&
    exec "$@"' guest "$image"
  timeout "${minutes}m" "$qemu" "${machine[@]}" "${accel[@]}" -smp "${IKI_INSTALLER_DRILL_CPUS:-8}" -m "${IKI_INSTALLER_DRILL_MEMORY:-12G}"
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

# The move scenario: the host keeps what one guest hands the next, at 10.0.2.2.
start_exchange() {
  mkdir -p "$work/exchange"
  exchange_port=$(python3 -IB -c 'import socket; s = socket.socket(); s.bind(("127.0.0.1", 0)); print(s.getsockname()[1])')
  python3 -IB - "$work/exchange" "$exchange_port" 2> "$work/exchange.log" <<'PY' &
import sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

root = Path(sys.argv[1])


class Exchange(BaseHTTPRequestHandler):
    def _path(self) -> Path | None:
        name = self.path.lstrip("/")
        found = (root / name).resolve()
        return found if found.is_relative_to(root.resolve()) and name else None

    def do_PUT(self) -> None:
        path = self._path()
        if path is None:
            self.send_error(400)
            return
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(self.rfile.read(int(self.headers["Content-Length"])))
        self.send_response(201)
        self.end_headers()

    def do_GET(self) -> None:
        path = self._path()
        if path is None or not path.is_file():
            self.send_error(404)
            return
        data = path.read_bytes()
        self.send_response(200)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)


ThreadingHTTPServer(("127.0.0.1", int(sys.argv[2])), Exchange).serve_forever()
PY
  exchange_pid=$!
}

# move: the personal guest, the lab's guest, then the personal guest again from its disk.
drill_move() {
  start_exchange
  boot move-source || return 1
  mv guest.qcow2 personal.qcow2
  boot move-target || return 1
  mv personal.qcow2 guest.qcow2
  touch keep-disk
  boot move-end || return 1
  kill "$exchange_pid" 2>/dev/null || true
}

status=0
for scenario in $scenarios; do
  if [[ "$scenario" == move ]]; then
    if drill_move; then
      echo "IKI_INSTALLER_DRILL_SCENARIO move passed"
    else
      echo "IKI_INSTALLER_DRILL_SCENARIO move FAILED"
      status=1
    fi
    continue
  fi
  case "$scenario" in
    server | personal) ;;
    external-published) start_database 18 published ;;
    external-17 | external-18) start_database "${scenario#external-}" ;;
    *) echo "Unknown drill scenario: $scenario" >&2; exit 2 ;;
  esac
  if boot "$scenario"; then
    echo "IKI_INSTALLER_DRILL_SCENARIO $scenario passed"
  else
    echo "IKI_INSTALLER_DRILL_SCENARIO $scenario FAILED"
    status=1
    # The drill's own services' logs, as they go with their containers.
    for container in "${services[@]}"; do
      echo "--- the last of $container's log"
      docker logs --tail 80 "$container" 2>&1 || true
    done
  fi
  if (( ${#services[@]} )); then
    docker rm --force "${services[@]}" >/dev/null
    services=()
  fi
done
exit "$status"
