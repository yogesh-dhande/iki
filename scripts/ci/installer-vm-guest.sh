#!/usr/bin/env bash
# Cloud-init runs this in the test guest. All certificates and names are fixtures.
#   installer-vm-guest.sh NAME MIRROR_PORT NEXT_NAME
# NAME is the release installed first; NEXT_NAME the one the upgrade moves it to.
set -euo pipefail
drill_dir=/var/tmp/iki-installer-drill
cd "$drill_dir"
mirror_host=10.0.2.2
started=$SECONDS
step() { printf '\n== %s (%d s)\n' "$*" "$((SECONDS - started))"; }

exec > /dev/console 2>&1
# shellcheck source=scripts/ci/installer-vm-finish.sh
. ./finish.sh
name=$1
mirror_port=$2
next_name=$3
mv installer.tar.gz "$name.tar.gz"
sha256sum --strict --check installer.tar.gz.sha256
tar --no-same-owner -xzf "$name.tar.gz"
cd "$name"
. /etc/os-release
[[ "$ID" == ubuntu && "$VERSION_ID" == 24.04 && "$(cat /proc/1/comm)" == systemd ]]
echo "Testing $PRETTY_NAME ($(uname -m))"

# Local host resolution keeps these checks independent of public DNS.
printf '8.8.8.8 iki.example.org files.example.org\n' >> /etc/hosts
openssl req -x509 -newkey rsa:2048 -nodes -days 1 -subj /CN=iki.example.org \
  -addext 'subjectAltName=DNS:iki.example.org,DNS:files.example.org' \
  -addext 'extendedKeyUsage=serverAuth' \
  -keyout ../fixture.key -out ../fixture.crt >/dev/null 2>&1
chown ubuntu:ubuntu ../fixture.key
chmod 600 ../fixture.key
bash ../ports.sh
install -o ubuntu -g ubuntu -m 600 /dev/null ../preflight.trace
options=(--hostname iki.example.org --data-dir /var/lib/iki-drill/iki --access organization)
bundled=(--database bundled --object-store bundled --object-hostname files.example.org)
provided=(--tls provided --certificate ../fixture.crt --private-key ../fixture.key --ca-file ../fixture.crt)

# Show the failed checks even when the read-only command exits nonzero.
preflight_rc=0
runuser -u ubuntu -- strace -f -e trace=%file,%network -o ../preflight.trace \
  python3 -IB preflight.py preflight "${options[@]}" --address 8.8.8.8 \
  "${bundled[@]}" "${provided[@]}" --backup-target /srv/iki-backup --json > ../report.json || preflight_rc=$?
python3 -IB - "$name" "$preflight_rc" <<'PY'
import json
import platform
import sys
from hashlib import sha256
from pathlib import Path

rc = int(sys.argv[2])
try:
    report = json.loads(Path("../report.json").read_text())
except json.JSONDecodeError:
    print("No valid preflight report.", file=sys.stderr)
    sys.exit(rc or 1)
if rc:
    for check in report["checks"]:
        if not check["passed"]:
            print(f"FAIL {check['id']}: {check['detail']}", file=sys.stderr)
    sys.exit(rc)
plan = report["plan"]
assert report["schema_version"] == 1 and report["operation"] == "preflight"
assert report["passed"] and all(check["passed"] for check in report["checks"]), report
assert plan["k3s"]["architecture"] == {"x86_64": "amd64", "aarch64": "arm64"}[platform.machine()]
assert plan["release"]["tag"] == sys.argv[1].replace("iki-installer-", "v", 1)
assert sha256(Path(plan["release"]["chart"]).read_bytes()).hexdigest() == plan["release"]["chart_sha256"]
assert plan["database"] == "CloudNativePG PostgreSQL" and plan["object_store"] == "SeaweedFS S3 gateway"
assert plan["origin"] == "https://iki.example.org" and plan["object_origin"] == "https://files.example.org"
assert plan["backups"] == "Encrypted recovery points in a directory on this machine", plan
backup = [check for check in report["checks"] if check["id"] == "backup"]
assert backup and "survive losing it" in backup[0]["detail"], report["checks"]
print("Bundled preflight, backup target and chart digest checked.")
PY
# apt-config also opens /dev/null for output while querying dpkg's architectures.
if grep -E 'open(at|at2)?\(.*O_(WRONLY|RDWR|CREAT|TRUNC|TMPFILE)| (mkdir(at)?|rename(at2?)?|unlink(at)?|rmdir|creat|chmod|fchmodat|chown|fchownat)\(| bind\(.*, .*sa_family=AF_INET6?,' \
  ../preflight.trace | grep -Ev '"/dev/null", O_(RDWR|WRONLY)'; then
  exit 1
fi

runuser -u ubuntu -- python3 -IB preflight.py preflight "${options[@]}" --address 8.8.8.8 \
  --database external --object-store external --tls acme > ../report.txt
grep -F 'Proposed Iki installation (read-only preflight)' ../report.txt
grep -F 'Database: External PostgreSQL' ../report.txt
grep -F 'Object storage: External S3 bucket' ../report.txt
grep -F 'Preflight passed.' ../report.txt

python3 -IB - <<'PY' &
import socket
import time
from pathlib import Path

with socket.socket() as listener:
    listener.bind(("127.0.0.1", 443))
    listener.listen()
    Path("../listener.ready").touch()
    time.sleep(60)
PY
listener=$!
for _ in {1..100}; do
  [[ ! -f ../listener.ready ]] || break
  sleep 0.1
done
test -f ../listener.ready
status=0
first_cpu=$(sed -n 's/^Cpus_allowed_list:[[:space:]]*\([0-9]*\).*/\1/p' /proc/self/status)
runuser -u ubuntu -- taskset -c "$first_cpu" python3 -IB preflight.py \
  preflight "${options[@]}" --address 8.8.4.4 "${bundled[@]}" "${provided[@]}" \
  --json > ../refusal.json || status=$?
kill "$listener"
test "$status" = 1
python3 -IB - <<'PY'
import json
from pathlib import Path

report = json.loads(Path("../refusal.json").read_text())
assert not report["passed"]
failures = [check["id"] for check in report["checks"] if not check["passed"]]
assert failures == ["cpu", "ports", "dns", "dns"], report
assert any("TCP 443" in check["detail"] for check in report["checks"] if check["id"] == "ports")
print("Refusal checks:", ", ".join(failures))
PY
test ! -e /var/lib/iki-drill
test ! -e /srv/iki-backup
test ! -e /usr/local/bin/k3s
test ! -e /etc/systemd/system/k3s.service
test -z "$(find . -name __pycache__ -print -quit)"
echo "Installer preflight drill passed."

step "Install Iki"
# The footprint ADR 0360 records: the least memory available and each pod's peak.
python3 -IB "$drill_dir"/installer_vm_memory.py sample "$drill_dir"/memory.json &
# The names now resolve to this machine, and an institution's CA signs its certificate.
address=$(ip -4 -o route get 1.1.1.1 | sed -n 's/.* src \([0-9.]*\).*/\1/p')
sed -i '/ iki.example.org files.example.org$/d' /etc/hosts
printf '%s iki.example.org files.example.org\n' "$address" >> /etc/hosts
install -d -m 700 /root/drill
openssl req -x509 -newkey rsa:2048 -nodes -days 2 -subj '/CN=Iki drill institutional CA' \
  -addext 'basicConstraints=critical,CA:TRUE' -addext 'keyUsage=critical,keyCertSign,cRLSign' \
  -keyout /root/drill/ca.key -out /root/drill/ca.crt >/dev/null 2>&1
openssl req -new -newkey rsa:2048 -nodes -subj /CN=iki.example.org \
  -keyout /root/drill/tls.key -out /root/drill/tls.csr >/dev/null 2>&1
printf '%s\n' 'subjectAltName=DNS:iki.example.org,DNS:files.example.org' \
  'extendedKeyUsage=serverAuth' 'basicConstraints=critical,CA:FALSE' > /root/drill/tls.ext
openssl x509 -req -in /root/drill/tls.csr -CA /root/drill/ca.crt -CAkey /root/drill/ca.key \
  -CAcreateserial -days 2 -extfile /root/drill/tls.ext -out /root/drill/tls.crt >/dev/null 2>&1
chmod 600 /root/drill/tls.key
(umask 077; cat > /root/drill/bootstrap.json <<'JSON'
{"profile": "personal", "organization_name": "Installer drill lab",
 "admin_name": "Drill owner", "admin_email": "owner@example.org"}
JSON
)
install_command=(python3 -IB install.py install --hostname iki.example.org --address "$address"
  --data-dir /var/lib/iki-drill/iki --access personal --database bundled --object-store bundled
  --object-hostname files.example.org --tls provided --certificate /root/drill/tls.crt
  --private-key /root/drill/tls.key --ca-file /root/drill/ca.crt
  --bootstrap-config /root/drill/bootstrap.json --invitation-out /root/drill/enrolment.link
  --registry-mirror "ghcr.io=https://$mirror_host:$mirror_port" --registry-ca ../mirror-ca.crt)
kubectl() { /usr/local/bin/k3s kubectl --kubeconfig /etc/rancher/k3s/k3s.yaml "$@"; }

# In the VM, run the guest's own daily script on both sides of the installer's lock.
# Only these two extra invocations skip package work. The timers and their jobs keep
# Ubuntu's settings. Observe the real flock on fd 3 and pause the first job there.
# Keep the test executable beside the other root-only fixtures. /run can be noexec.
probe=/root/drill/daily
daily_job() {
  APT_CONFIG="$probe/apt.conf" PATH="$probe:$PATH" /usr/lib/apt/apt.systemd.daily install
}
timers_running() {
  for unit in apt-daily.timer apt-daily-upgrade.timer; do
    systemctl is-enabled --quiet "$unit"
    systemctl is-active --quiet "$unit"
  done
}
timers_running
grep -F "waits up to 15 minutes" ../report.txt
install -d -m 700 "$probe" "$probe/empty" /run/systemd/system/iki-firewall.service.d
cat > "$probe/apt.conf" <<'CONF'
Dir::Etc::Parts "/root/drill/daily/empty";
APT::Periodic::Enable "0";
CONF
cat > "$probe/flock" <<'SH'
#!/bin/sh
set -eu
cd /root/drill/daily
if test -e release; then
  # The firewall is starting. A real nonblocking attempt must fail.
  if /usr/bin/flock -n 3; then exit 1; fi
  touch blocked
  /usr/bin/flock "$@"
  touch resumed
else
  /usr/bin/flock "$@"
  touch holding
  timeout 300 sh -c 'until test -e release; do sleep 0.2; done'
fi
SH
chmod 700 "$probe/flock"
test "$(PATH="$probe:$PATH" sh -c 'command -v flock')" = "$probe/flock"
cat > /run/systemd/system/iki-firewall.service.d/drill.conf <<'CONF'
[Service]
ExecStartPre=/usr/bin/touch /root/drill/daily/firewall
ExecStartPre=/usr/bin/timeout 60 /bin/sh -c 'until test -e /root/drill/daily/blocked; do sleep 0.2; done'
CONF
daily_job &
daily=$!
timeout 930 bash -c 'until test -e "$1/holding"; do kill -0 "$2" || exit 1; sleep 1; done' \
  _ "$probe" "$daily" || { echo "The daily job did not acquire the lock."; exit 1; }

# Interrupt the first run while Helm installs Iki and its migration Job runs.
setsid "${install_command[@]}" > ../install-1.log 2>&1 &
first=$!
timeout 240 bash -c 'until grep -q "Waiting up to 15 minutes" ../install-1.log; do sleep 1; done' \
  || { cat ../install-1.log; exit 1; }
test ! -e "$probe/firewall"
touch "$probe/release"
wait "$daily"
timeout 930 bash -c 'until test -e "$1/firewall"; do sleep 1; done' _ "$probe" \
  || { cat ../install-1.log; exit 1; }
daily_job
test -e "$probe/resumed"
echo "Iki waited for Ubuntu, then Ubuntu waited for the firewall and resumed."
until kubectl -n iki get job iki-migrate >/dev/null 2>&1; do
  if ! kill -0 "$first" 2>/dev/null; then
    cat ../install-1.log
    echo "The first install ended before Helm started the migration."
    exit 1
  fi
  sleep 5
done
kill -KILL -- "-$first"
wait "$first" || true
cat ../install-1.log
python3 -IB - <<'PY'
import json
from pathlib import Path

state = json.loads(Path("/var/lib/iki-installer/state.json").read_text())
assert "iki" not in state["steps"] and "objects" in state["steps"], state["steps"]
assert not state["completed_at"]
print("Interrupted during the Iki release, after", ", ".join(state["steps"]))
PY

timers_running
step "Resume the interrupted install"
"${install_command[@]}" 2>&1 | tee ../install-2.log
grep -F 'Resuming Iki' ../install-2.log
grep -F 'Iki is ready at https://iki.example.org' ../install-2.log
python3 -IB - <<'PY'
import json
import stat
from hashlib import sha256
from pathlib import Path

state = json.loads(Path("/var/lib/iki-installer/state.json").read_text())
assert state["completed_at"], state
events = [event["event"] for event in state["events"]]
assert events[:2] == ["started", "resumed"], events
assert "iki_release_cleared" in events and "iki_release_deployed" in events, events
receipt = Path(state["receipt"]["path"])
assert sha256(receipt.read_bytes()).hexdigest() == state["receipt"]["sha256"]
assert stat.S_IMODE(receipt.stat().st_mode) == 0o400 and receipt.stat().st_uid == 0
data = json.loads(receipt.read_text())
assert data["installation_id"] == state["installation_id"]
assert data["steps"]["readiness"]["file_path"] == {"signed_upload": "ok", "earlier_version": "ok"}
assert data["steps"]["firewall"]["automatic_updates"]["status"] == "coordinated"
assert data["steps"]["bootstrap"]["access"] == "personal"
assert "secret" not in json.dumps(data["settings"]).lower()
print("Install receipt", receipt, "records", ", ".join(data["steps"]))
PY
test "$(stat -c '%a %U' /root/drill/enrolment.link)" = "600 root"
nft list table inet iki_installer | grep -F 'tcp dport { 6443, 10250, 10256, 30000-32767 } drop'
test "$(stat -c '%a %U' /var/lib/iki-drill/iki)" = "700 root"
kubectl -n iki get networkpolicy iki-default-deny iki-objects iki-db-clients >/dev/null

python3 -IB "$drill_dir"/installer_vm_memory.py report "$drill_dir"/memory.json "after the install" --database-pods-not-oom-killed
# The database is sized from this machine (ADR 0360), and runs with it.
python3 -IB "$drill_dir"/installer_vm_memory.py database

step "Sign in as the owner and write a record"
export DEBIAN_FRONTEND=noninteractive NEEDRESTART_SUSPEND=1
# This guest alone installs test dependencies. Wait for both daily jobs and dpkg.
packages() { flock -w 900 -o /var/lib/apt/daily_lock apt-get -o DPkg::Lock::Timeout=900 -qq "$@"; }
packages update
packages install -y --no-install-recommends python3-fido2 >/dev/null
timeout 900 python3 -B ../installer_vm_check.py enroll /root/drill/ca.crt /root/drill/enrolment.link ../session.json

step "Run the install again: nothing changes"
"${install_command[@]}" 2>&1 | tee ../install-3.log
grep -F 'is complete' ../install-3.log
grep -F 'Time zone: ' ../install-2.log

step "Raise the file scan ceiling: ClamAV and Iki's pods take the new one"
python3 -IB install.py change-settings --scan-max-bytes 268435456 2>&1 | tee ../scan.log
grep -F 'The largest file ClamAV scans, in bytes: 104857600 → 268435456' ../scan.log
kubectl -n iki get configmap iki-clamd -o 'jsonpath={.data.clamd\.conf}' | grep -Fx 'StreamMaxLength 268435456'
test "$(kubectl -n iki exec deploy/iki-web -c web -- printenv IKI_FILES_SCAN_MAX_SIZE)" = 268435456B
kubectl -n iki rollout status deploy/iki-clamd --timeout=600s
kubectl -n iki get pods -l iki.science/scan-max-bytes=268435456,app.kubernetes.io/component=clamd \
  -o 'jsonpath={.items[*].status.phase}' | grep -F Running
python3 -IB - <<'PY'
import json
from pathlib import Path

state = json.loads(Path("/var/lib/iki-installer/state.json").read_text())
assert state["settings"]["scan_max_bytes"] == 268435456, state["settings"]
assert state["changes"][-1]["settings"] == ["scanning.max_bytes"], state["changes"]
assert state["changes"][-1]["result"] == "changed", state["changes"]
print("The scan ceiling changed, with its receipt", state["changes"][-1]["receipt"]["path"])
PY

step "Back up to a directory and run the restore test"
timeout 1500 python3 -B ../installer_vm_check.py upload /root/drill/ca.crt ../session.json
install -d -m 700 /root/drill/kits
python3 -IB install.py backup configure --backup-target /srv/iki-backup \
  --recovery-kit-out /root/drill/kits/disk.txt 2>&1 | tee ../backup-1.log
grep -F 'PASS backup_writable' ../backup-1.log
grep -F 'Restore test passed' ../backup-1.log
test "$(stat -c '%a %U' /root/drill/kits/disk.txt)" = "600 root"
test "$(stat -c '%a %U' /etc/iki/backup/repository.key)" = "400 root"
systemctl is-enabled iki-backup.timer iki-restore-test.timer iki-backup-after-boot.timer
test ! -e /run/iki-backup/point
test -z "$(kubectl get namespace iki-restore-test --ignore-not-found -o name)"
test -z "$(ls -A /var/lib/iki-drill/iki/restore-test 2>/dev/null)"
timeout 900 python3 -B ../installer_vm_check.py health /root/drill/ca.crt ../session.json \
  passed /srv/iki-backup

step "Finish a backup while the restore test still needs its point"
# Let the drill use the extracted package for its own synchronous service starts.
ln -s "$PWD" ../deploy/installer
python3 -B ../installer_vm_check.py overlap
test "$(systemctl show -P Result iki-backup.service)" = success
journalctl -u iki-backup.service --no-pager | tail -n 5
python3 -IB install.py backup status

step "A damaged backup fails the restore test, as an alert"
# Without its packs no point can be restored. The largest pack isn't always the latest
# point's: a later dump can be in a smaller one, and that point then restores.
find /srv/iki-backup/data -type f -delete
status=0
python3 -IB install.py restore-test > ../restore-damaged.log 2>&1 || status=$?
cat ../restore-damaged.log
test "$status" = 1
grep -F 'Restore test FAILED' ../restore-damaged.log
test -z "$(kubectl get namespace iki-restore-test --ignore-not-found -o name)"
timeout 900 python3 -B ../installer_vm_check.py health /root/drill/ca.crt ../session.json \
  failed /srv/iki-backup

backup_move_started=$(date +%s)
step "Move the backups to an NFS share; the next restore test passes"
backup_mount=/mnt/iki-backup
backup_target=nfs://127.0.0.1/srv/nfs-backup
packages install -y --no-install-recommends nfs-kernel-server >/dev/null
install -d -m 700 /srv/nfs-backup
install -d -m 755 /etc/exports.d
printf '/srv/nfs-backup 127.0.0.1(rw,sync,no_subtree_check,no_root_squash)\n' \
  > /etc/exports.d/iki-drill.exports
exportfs -ra
python3 -IB install.py backup configure --backup-target "$backup_target" \
  --recovery-kit-out /root/drill/kits/replacement.txt 2>&1 | tee ../backup-2.log
grep -F 'Restore test passed' ../backup-2.log
findmnt --target "$backup_mount" --types nfs4
grep -q '^Options=.*nosuid,nodev,noexec' '/etc/systemd/system/mnt-iki\x2dbackup.mount'
timeout 900 python3 -B ../installer_vm_check.py health /root/drill/ca.crt ../session.json \
  passed "$backup_target"
# The repository keys are in the kits and nowhere the installer printed or logged.
for kit in /root/drill/kits/disk.txt /root/drill/kits/replacement.txt; do
  key=$(sed -n 's/^Repository key: //p' "$kit")
  test "${#key}" = 64
  if grep -rqF -- "$key" ../*.log /var/lib/iki-installer/state.json /var/lib/iki-installer/backup \
    || journalctl --no-pager | grep -qF -- "$key"; then
    echo "A repository key was printed or logged."
    exit 1
  fi
done

python3 -IB "$drill_dir"/installer_vm_memory.py report "$drill_dir"/memory.json "after the restore tests" --database-pods-not-oom-killed

step "Restart k3s while a backup runs: it finishes first; read the record back"
# Whether a process holds a lock, read from /proc/locks as the installer does: trying it
# would make the backup find it taken.
lock_held() {
  local dev ino
  read -r dev ino < <(stat -c '%d %i' "$1" 2>/dev/null) || return 1
  grep -qE " $(printf '%02x:%02x' $((dev >> 8 & 0xfff)) $(((dev & 0xff) | (dev >> 12 & 0xfff00)))):$ino " \
    /proc/locks
}
restarted=$(date +%s)
restart_drill_failed() {
  echo "Restart drill failed: $*" >&2
  systemctl show -p Id -p ActiveState -p SubState -p Result -p ExecMainCode -p ExecMainStatus \
    -p ExecMainExitTimestamp -p InvocationID iki-backup.service k3s.service >&2 || true
  journalctl --no-pager -u iki-backup.service --since "@$backup_move_started" >&2 || true
  exit 1
}
flock -w 900 -o /var/lib/apt/daily_lock systemctl start --no-block iki-backup.service || restart_drill_failed "could not start the backup"
for _ in {1..300}; do
  if lock_held /run/iki-backup.lock; then break; fi
  sleep 1
done
lock_held /run/iki-backup.lock || restart_drill_failed "the backup did not hold its lock"
python3 -IB install.py restart 2>&1 | tee ../restart.log \
  || restart_drill_failed "the installer restart exited unsuccessfully"
grep -F 'Waiting for the backup that is running to finish' ../restart.log \
  || restart_drill_failed "the installer did not report waiting for the backup"
grep -Fx 'Iki is running again.' ../restart.log \
  || restart_drill_failed "the installer did not report a completed restart"
result=$(systemctl show -P Result iki-backup.service) \
  || restart_drill_failed "could not read the backup result after the restart"
[[ "$result" == success ]] || restart_drill_failed "first backup Result=$result"
journal=$(journalctl --no-pager -u iki-backup.service --since "@$restarted") \
  || restart_drill_failed "could not read the backup journal"
if grep -F 'Failed with result' <<< "$journal"; then
  restart_drill_failed "systemd recorded a failed backup around the restart"
fi
ready=0
for _ in {1..120}; do
  if ready_error=$(curl -fsS --max-time 10 --cacert /root/drill/ca.crt \
    https://iki.example.org/healthz/ready 2>&1 >/dev/null); then
    ready=1
    break
  fi
  sleep 10
done
[[ "$ready" == 1 ]] || restart_drill_failed "readiness request never succeeded: $ready_error"
timeout 900 python3 -B ../installer_vm_check.py read /root/drill/ca.crt ../session.json \
  || restart_drill_failed "could not read back the record"
python3 -IB install.py status || restart_drill_failed "could not read installation status"
python3 -B ../installer_vm_check.py backup-lost-reply || restart_drill_failed "could not take the next backup"
result=$(systemctl show -P Result iki-backup.service) \
  || restart_drill_failed "could not read the post-restart backup result"
[[ "$result" == success ]] || restart_drill_failed "post-restart backup Result=$result"
python3 -IB install.py backup status || restart_drill_failed "could not read backup status"

# --- Upgrades -----------------------------------------------------------------------------
# The next release's archive, verified as the installed one was.
cd "$drill_dir"
mv next.tar.gz "$next_name.tar.gz"
sha256sum --strict --check next.tar.gz.sha256
tar --no-same-owner -xzf "$next_name.tar.gz"
test ! -e "$next_name/drill_faults.py"
installed=$PWD/$name
next=$PWD/$next_name
image_of() { python3 -IB -c 'import json, sys; print(json.load(open(sys.argv[1]))[sys.argv[2]])' "$1/release.json" "$2"; }
previous_image=$(image_of "$installed" server_image)
next_image=$(image_of "$next" server_image)
previous_worker_image=$(image_of "$installed" worker_image)
next_worker_image=$(image_of "$next" worker_image)
web_image() {
  kubectl -n iki get deploy iki-web -o jsonpath='{.spec.template.spec.containers[?(@.name=="web")].image}'
}
worker_image() {
  kubectl -n iki get deploy iki-worker -o jsonpath='{.spec.template.spec.containers[?(@.name=="worker")].image}'
}
audit() {
  local pod
  pod=$(kubectl -n iki get pods -l cnpg.io/cluster=iki-db,cnpg.io/instanceRole=primary \
    -o jsonpath='{.items[0].metadata.name}')
  kubectl -n iki exec "$pod" -c postgres -- psql -qtAX -d iki -c "$1"
}
upgrades="SELECT action || ' ' || coalesce(data->>'result', '') || ' ' ||
  coalesce(data->>'database_restored', '-') || ' ' || jsonb_array_length(data->'attempt_events')
  FROM iki_audit_event WHERE action LIKE 'deployment.upgrade%' ORDER BY occurred_at"

step "Take PostgreSQL back to its defaults, as an installation from before sizing has it"
python3 -IB "$drill_dir"/installer_vm_memory.py unsize
python3 -IB "$drill_dir"/installer_vm_memory.py database unsized

step "An upgrade that fails after its migration rolls back to its recovery point"
cp "$drill_dir/drill_faults.py" "$next/"
cd "$next"
status=0
IKI_INSTALLER_DRILL_FAULT=health python3 -IB install.py upgrade > ../upgrade-failed.log 2>&1 \
  || status=$?
cat ../upgrade-failed.log
rm "$next/drill_faults.py"
test "$status" = 1
grep -F 'The installer drill failed this upgrade' ../upgrade-failed.log
grep -F 'failed and was rolled back' ../upgrade-failed.log
grep -F 'nothing was lost' ../upgrade-failed.log
# The upgrade applied the database's settings once Iki was paused; its rollback keeps them.
grep -F 'PostgreSQL settings 2.00 GiB, shared_buffers 128 MiB, 0 of 11 settings → ' ../upgrade-failed.log
python3 -IB "$drill_dir"/installer_vm_memory.py database
test "$(web_image)" = "$previous_image"
test "$(worker_image)" = "$previous_worker_image"
test -z "$(audit "SELECT datname FROM pg_database WHERE datname LIKE 'iki\_%'")"
audit "$upgrades" | tee ../audit-1.txt
grep -E '^deployment\.upgrade_rolled_back rolled_back true [1-9]' ../audit-1.txt
timeout 900 python3 -B ../installer_vm_check.py read /root/drill/ca.crt ../session.json
python3 -IB - "$name" <<'PY'
import json
import sys
from pathlib import Path

state = json.loads(Path("/var/lib/iki-installer/state.json").read_text())
assert state["plan"]["release"]["tag"] == sys.argv[1].replace("iki-installer-", "v", 1), state["plan"]
assert state["upgrade"] is None and state["upgrades"][-1]["result"] == "rolled_back", state["upgrades"]
receipt = json.loads(Path(state["upgrades"][-1]["receipt"]["path"]).read_text())
upgrade = receipt["upgrade"]
assert upgrade["failure"]["stage"] == "health" and upgrade["rollback"]["database"] == "restored"
assert any(e["action"] == "deployment.migration_started" for e in upgrade["attempt_events"])
print("Rolled back from point", upgrade["point"]["id"], "with", len(upgrade["attempt_events"]),
      "attempt events kept")
PY

step "Upgrade to the next release"
python3 -IB install.py upgrade 2>&1 | tee ../upgrade.log
grep -E '^\[[0-9]+/[0-9]+\] .*: done in ' ../upgrade.log
grep -F "is running at https://iki.example.org and open for changes" ../upgrade.log
# The same machine and settings: nothing to apply, and no restart for it.
if grep -F 'PostgreSQL settings' ../upgrade.log; then exit 1; fi
python3 -IB "$drill_dir"/installer_vm_memory.py database
test "$(web_image)" = "$next_image"
test "$(worker_image)" = "$next_worker_image"
audit "$upgrades" | tee ../audit-2.txt
grep -E '^deployment\.upgraded upgraded - 0$' ../audit-2.txt
timeout 900 python3 -B ../installer_vm_check.py read /root/drill/ca.crt ../session.json
python3 -IB - "$next_name" "$backup_mount" <<'PY'
import json
import os
import subprocess
import sys
from pathlib import Path

tag = sys.argv[1].replace("iki-installer-", "v", 1)
state = json.loads(Path("/var/lib/iki-installer/state.json").read_text())
assert state["plan"]["release"]["tag"] == tag and state["upgrade"] is None
run = state["upgrades"][-1]
assert run["result"] == "upgraded" and run["candidate"] == tag, run
upgrade = json.loads(Path(run["receipt"]["path"]).read_text())["upgrade"]
point = upgrade["point"]["id"]
assert upgrade["restore_test"]["result"] == "passed" and upgrade["restore_test"]["point"]["id"] == point
# The point the upgrade started from is in the backups, with its restore test's evidence.
# Read-only and lock-free, with its own cache: the backup timers may hold the repository.
def restic(*args):
    ran = subprocess.run(
        ["/var/lib/iki-installer/bin/restic", "--no-lock", *args],
        env=os.environ | {"RESTIC_REPOSITORY": sys.argv[2],
                          "RESTIC_PASSWORD_FILE": "/etc/iki/backup/repository.key",
                          "RESTIC_CACHE_DIR": str(Path.cwd().parent / "restic-cache")},
        capture_output=True, text=True,
    )
    assert ran.returncode == 0, ran.stderr
    return ran.stdout

found = json.loads(restic("snapshots", "--json", "--tag", f"iki-point={point}"))
parts = {tag.removeprefix("iki-part="): s["id"] for s in found for tag in s["tags"]
         if tag.startswith("iki-part=")}
assert {"database", "point", "evidence"} <= parts.keys(), parts
# Retention keeps it past the new release's first point, taken within the same hour.
assert any("iki-keep=upgrade" in s["tags"] for s in found), found
# Its files are archived once per version: the archives it names, its own or earlier
# points', are all still there.
named = json.loads(restic("dump", parts["point"], "/run/iki-backup/point/point.json"))
archives = {s["id"] for s in json.loads(restic("snapshots", "--json", "--tag", "iki-part=files"))}
assert named["files"]["snapshots"] and set(named["files"]["snapshots"]) <= archives, named
copy = json.loads(Path("/var/lib/iki-installer/installer/release.json").read_text())
assert copy["tag"] == tag, copy
print("Upgraded to", tag, "from point", point, "kept as", ", ".join(sorted(parts)),
      "with", len(named["files"]["snapshots"]), "file archive(s)")
for step in upgrade["steps"]:
    print(f"  {step['seconds']:>5} s  {step['name']}")
PY
# The timers run the new release's installer.
python3 -B ../installer_vm_check.py backup
test "$(systemctl show -P Result iki-backup.service)" = success

step "Rerun the upgrade, and try an earlier release: neither changes Iki"
python3 -IB install.py upgrade 2>&1 | tee ../upgrade-again.log
grep -F 'is already installed' ../upgrade-again.log
cd "$installed"
status=0
python3 -IB install.py upgrade > ../upgrade-back.log 2>&1 || status=$?
cat ../upgrade-back.log
test "$status" = 1
grep -F 'Iki never moves back to an earlier release' ../upgrade-back.log
test "$(web_image)" = "$next_image"
python3 -IB install.py status
timers_running
python3 -IB "$drill_dir"/installer_vm_memory.py report "$drill_dir"/memory.json "after the upgrades" --database-pods-not-oom-killed
step "Installer drill passed"
