#!/usr/bin/env bash
# Cloud-init runs this in the test guest. All certificates and names are fixtures.
#   installer-vm-guest.sh NAME MIRROR_PORT NEXT_NAME
# NAME is the release installed first; NEXT_NAME the one the upgrade moves it to.
set -euo pipefail
started=$SECONDS
step() { printf '\n== %s (%d s)\n' "$*" "$((SECONDS - started))"; }

if [[ -z ${IKI_INSTALLER_DRILL_DIR:-} ]]; then
  exec > /dev/console 2>&1
  trap 'rc=$?; printf "IKI_INSTALLER_DRILL_RC=%s\n" "$rc"; sync; systemctl poweroff --force --force' EXIT
fi
drill_dir=${IKI_INSTALLER_DRILL_DIR:-/var/tmp/iki-installer-drill}
mirror_host=${IKI_INSTALLER_DRILL_MIRROR_HOST:-10.0.2.2}
cd "$drill_dir"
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
install -o ubuntu -g ubuntu -m 600 /dev/null ../preflight.trace
options=(--hostname iki.example.org --data-dir /var/lib/iki-drill/iki --access organization)
bundled=(--database bundled --object-store bundled --object-hostname files.example.org)
provided=(--tls provided --certificate ../fixture.crt --private-key ../fixture.key --ca-file ../fixture.crt)

runuser -u ubuntu -- strace -f -e trace=%file,%network -o ../preflight.trace \
  python3 -IB preflight.py preflight "${options[@]}" --address 8.8.8.8 \
  "${bundled[@]}" "${provided[@]}" --backup-target /srv/iki-backup --json > ../report.json
python3 -IB - "$name" <<'PY'
import json
import platform
import sys
from hashlib import sha256
from pathlib import Path

report = json.loads(Path("../report.json").read_text())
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
if grep -E 'open(at|at2)?\(.*O_(WRONLY|RDWR|CREAT|TRUNC|TMPFILE)| (mkdir(at)?|rename(at2?)?|unlink(at)?|rmdir|creat|chmod|fchmodat|chown|fchownat)\(| bind\(.*, .*sa_family=AF_INET6?,' \
  ../preflight.trace | grep -v '"/dev/null", O_RDWR'; then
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

# Interrupt the first run while Helm installs Iki and its migration Job runs.
setsid "${install_command[@]}" > ../install-1.log 2>&1 &
first=$!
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
assert data["steps"]["bootstrap"]["access"] == "personal"
assert "secret" not in json.dumps(data["settings"]).lower()
print("Install receipt", receipt, "records", ", ".join(data["steps"]))
PY
test "$(stat -c '%a %U' /root/drill/enrolment.link)" = "600 root"
nft list table inet iki_installer | grep -F 'tcp dport { 6443, 10250, 10256, 30000-32767 } drop'
test "$(stat -c '%a %U' /var/lib/iki-drill/iki)" = "700 root"
kubectl -n iki get networkpolicy iki-default-deny iki-objects iki-db-clients >/dev/null

step "Sign in as the owner and write a record"
export DEBIAN_FRONTEND=noninteractive NEEDRESTART_SUSPEND=1
apt-get -qq update
apt-get -qq install -y --no-install-recommends python3-fido2 >/dev/null
timeout 900 python3 -B ../installer_vm_check.py enroll /root/drill/ca.crt /root/drill/enrolment.link ../session.json

step "Run the install again: nothing changes"
"${install_command[@]}" 2>&1 | tee ../install-3.log
grep -F 'is complete' ../install-3.log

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

step "Take a point the way the timer does"
systemctl start iki-backup.service
test "$(systemctl show -P Result iki-backup.service)" = success
journalctl -u iki-backup.service --no-pager | tail -n 5
python3 -IB install.py backup status

step "A damaged backup fails the restore test, as an alert"
# The largest pack holds the database dump: without it the point can't be restored.
largest=$(find /srv/iki-backup/data -type f -printf '%s %p\n' | sort -n | tail -n 1 | cut -d' ' -f2-)
rm -- "$largest"
status=0
python3 -IB install.py restore-test > ../restore-damaged.log 2>&1 || status=$?
cat ../restore-damaged.log
test "$status" = 1
grep -F 'Restore test FAILED' ../restore-damaged.log
test -z "$(kubectl get namespace iki-restore-test --ignore-not-found -o name)"
timeout 900 python3 -B ../installer_vm_check.py health /root/drill/ca.crt ../session.json \
  failed /srv/iki-backup

backup_move_started=$(date +%s)
if [[ -n ${IKI_INSTALLER_DRILL_DIR:-} ]]; then
  # The guest verifies NFS mounts. On the runner, use a fresh local repository for recovery.
  step "Move the backups to a fresh local repository; the next restore test passes"
  backup_mount=/srv/iki-backup-replacement
  backup_target=$backup_mount
  install -d -m 700 "$backup_mount"
else
  step "Move the backups to an NFS share; the next restore test passes"
  backup_mount=/mnt/iki-backup
  backup_target=nfs://127.0.0.1/srv/nfs-backup
  apt-get -qq install -y --no-install-recommends nfs-kernel-server >/dev/null
  install -d -m 700 /srv/nfs-backup
  install -d -m 755 /etc/exports.d
  printf '/srv/nfs-backup 127.0.0.1(rw,sync,no_subtree_check,no_root_squash)\n' \
    > /etc/exports.d/iki-drill.exports
  exportfs -ra
fi
# Verification branch only: queue the service while configure still holds its lock
# and the on-disk configuration still names the damaged repository.
python3 -IB - "$backup_target" <<'PY' 2>&1 | tee ../backup-2.log
import contextlib
import subprocess
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path.cwd()))
import install

backup = install.backup_module()
install_restic = backup.Backups.install_restic

def start_scheduled_backup(manager):
    subprocess.run(["systemctl", "start", "--no-block", "iki-backup.service"], check=True)
    for _ in range(120):
        pid = subprocess.check_output(
            ["systemctl", "show", "-P", "MainPID", "iki-backup.service"], text=True
        ).strip()
        if pid != "0":
            with contextlib.suppress(FileNotFoundError):
                for fd in Path(f"/proc/{pid}/fd").iterdir():
                    with contextlib.suppress(FileNotFoundError):
                        if fd.readlink() == Path("/run/iki-installer.lock"):
                            print(f"Queued backup PID {pid} reached the configure lock", flush=True)
                            return install_restic(manager)
        time.sleep(0.25)
    raise RuntimeError("The scheduled backup did not reach the configure lock")

backup.Backups.install_restic = start_scheduled_backup
raise SystemExit(install.main([
    "backup", "configure", "--backup-target", sys.argv[1],
    "--recovery-kit-out", "/root/drill/kits/replacement.txt",
]))
PY
grep -F 'Restore test passed' ../backup-2.log
if [[ -z ${IKI_INSTALLER_DRILL_DIR:-} ]]; then
  findmnt --target "$backup_mount" --types nfs4
  grep -q '^Options=.*nosuid,nodev,noexec' '/etc/systemd/system/mnt-iki\x2dbackup.mount'
fi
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
systemctl start --no-block iki-backup.service || restart_drill_failed "could not start the backup"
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
systemctl start iki-backup.service || restart_drill_failed "could not take the next backup"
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
image_of() { python3 -IB -c 'import json, sys; print(json.load(open(sys.argv[1]))["server_image"])' "$1/release.json"; }
previous_image=$(image_of "$installed")
next_image=$(image_of "$next")
web_image() {
  kubectl -n iki get deploy iki-web -o jsonpath='{.spec.template.spec.containers[?(@.name=="web")].image}'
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
test "$(web_image)" = "$previous_image"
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
test "$(web_image)" = "$next_image"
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
systemctl start iki-backup.service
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
step "Installer drill passed"
