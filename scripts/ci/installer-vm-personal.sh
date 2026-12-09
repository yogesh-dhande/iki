#!/usr/bin/env bash
# Cloud-init runs this in the personal drill's guest: Iki for one person, on this machine
# alone, with the sample data. All names and people are fixtures.
#   installer-vm-personal.sh NAME MIRROR_PORT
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
mv installer.tar.gz "$name.tar.gz"
sha256sum --strict --check installer.tar.gz.sha256
tar --no-same-owner -xzf "$name.tar.gz"
cd "$name"
. /etc/os-release
[[ "$ID" == ubuntu && "$VERSION_ID" == 24.04 && "$(cat /proc/1/comm)" == systemd ]]
echo "Testing personal access on $PRETTY_NAME ($(uname -m))"
kubectl() { /usr/local/bin/k3s kubectl --kubeconfig /etc/rancher/k3s/k3s.yaml "$@"; }
audit() {
  local pod
  pod=$(kubectl -n iki get pods -l cnpg.io/cluster=iki-db,cnpg.io/instanceRole=primary \
    -o jsonpath='{.items[0].metadata.name}')
  kubectl -n iki exec "$pod" -c postgres -- psql -qtAX -d iki -c "$1"
}

step "Preflight: Iki on this machine only"
plan=(--loopback --data-dir /var/lib/iki-drill/iki --access personal --database bundled
  --object-store bundled)
runuser -u ubuntu -- python3 -IB preflight.py preflight "${plan[@]}" --json > ../report.json
python3 -IB - <<'PY'
import json
from pathlib import Path

report = json.loads(Path("../report.json").read_text())
plan = report["plan"]
assert report["passed"], report
assert plan["origin"] == "http://localhost:8460" and plan["object_origin"] == "http://localhost:8461"
assert plan["listen"] == "This machine only (loopback)", plan
assert plan["ports"]["tcp"] == [8460, 8461, 6443, 10250], plan
assert "dns" not in [check["id"] for check in report["checks"]], report["checks"]
print("Loopback preflight passed:", plan["listen"], plan["origin"])
PY
# Names, addresses and certificates belong to the network install: a loopback one refuses them.
status=0
runuser -u ubuntu -- python3 -IB preflight.py preflight "${plan[@]}" --hostname iki.example.org \
  > ../refused.txt 2>&1 || status=$?
test "$status" = 2
grep -F 'leave out --hostname' ../refused.txt

# Another machine on the same network, as a network namespace joined by a virtual cable.
address=$(ip -4 -o route get 1.1.1.1 | sed -n 's/.* src \([0-9.]*\).*/\1/p')
ip netns add neighbour
ip link add iki-drill0 type veth peer name iki-drill1
ip link set iki-drill1 netns neighbour
ip addr add 192.168.250.1/30 dev iki-drill0
ip link set iki-drill0 up
ip -n neighbour addr add 192.168.250.2/30 dev iki-drill1
ip -n neighbour link set lo up
ip -n neighbour link set iki-drill1 up
ip -n neighbour route add default via 192.168.250.1
# scan OUT [HOST:PORT...]: from the neighbour, every TCP port that answers on this machine's
# two addresses, into OUT; and each HOST:PORT, routed through this machine, must not answer.
scan() {
  ip netns exec neighbour python3 -IB - "$address" "$@" <<'PY'
import asyncio
import errno
import json
import resource
import sys

address, out, *routed = sys.argv[1:]
hosts = ["192.168.250.1", address]
_, hard = resource.getrlimit(resource.RLIMIT_NOFILE)
resource.setrlimit(resource.RLIMIT_NOFILE, (min(hard, 16384), hard))
SILENT = {errno.ECONNREFUSED, errno.EHOSTUNREACH, errno.ENETUNREACH}


async def answers(host: str, port: int, limit: asyncio.Semaphore) -> bool:
    async with limit:
        try:
            _, writer = await asyncio.wait_for(asyncio.open_connection(host, port), 2)
        except TimeoutError:
            return False
        except OSError as error:
            if error.errno in SILENT:
                return False
            raise
        writer.close()
        return True


async def main() -> None:
    limit = asyncio.Semaphore(4000)
    found = {}
    for host in hosts:
        ok = await asyncio.gather(*(answers(host, p, limit) for p in range(1, 65536)))
        found[host] = [port for port, yes in zip(range(1, 65536), ok) if yes]
        print(f"From the neighbour, {host} answers on TCP {found[host]}")
    for target in routed:
        host, _, port = target.rpartition(":")
        assert not await answers(host, int(port), limit), f"{target} answered"
        print(f"From the neighbour, routing to {target} through this machine gets no answer")
    with open(out, "w") as stream:
        json.dump(found, stream)


asyncio.run(main())
PY
}
scan ../before.json

step "Install Iki for one owner, with the sample data"
install -d -m 700 /root/drill
(umask 077; cat > /root/drill/bootstrap.json <<'JSON'
{"profile": "personal", "organization_name": "Raman lab notebook",
 "admin_name": "Priya Raman", "admin_email": "priya.raman@example.org"}
JSON
)
install_command=(python3 -IB install.py install "${plan[@]}" --samples
  --bootstrap-config /root/drill/bootstrap.json --invitation-out /root/drill/enrolment.link
  --registry-mirror "ghcr.io=https://$mirror_host:$mirror_port" --registry-ca ../mirror-ca.crt)
"${install_command[@]}" 2>&1 | tee ../install.log
grep -F 'Iki is ready at http://localhost:8460' ../install.log
grep -F 'Listen on this machine only: done' ../install.log
grep -F 'Load the sample data: done' ../install.log
grep -F 'ssh -N -L 8460:localhost:8460 -L 8461:localhost:8461' ../install.log
test "$(stat -c '%a %U' /root/drill/enrolment.link)" = "600 root"
link=$(cat /root/drill/enrolment.link)
[[ "$link" =~ ^http://localhost:8460/accounts/passkey/setup/#code=[A-Za-z0-9_-]{20,}$ ]]
code=${link#*#code=}
# The code is in the private file alone: not in the record, receipt, output or journal.
if grep -rqF -- "$code" ../install.log /var/lib/iki-installer || journalctl --no-pager | grep -qF -- "$code"; then
  echo "The enrolment code was printed or recorded."
  exit 1
fi
python3 -IB - <<'PY'
import json
from pathlib import Path

state = json.loads(Path("/var/lib/iki-installer/state.json").read_text())
assert state["completed_at"] and state["settings"]["loopback_port"] == 8460, state["settings"]
steps = state["steps"]
assert "tls" not in steps and steps["loopback"]["origin"] == "http://localhost:8460", steps
assert steps["readiness"]["file_path"] == {"signed_upload": "ok", "earlier_version": "ok"}
assert steps["bootstrap"]["listen"] == "loopback" and steps["bootstrap"]["access"] == "personal"
assert steps["samples"]["created"] is True, steps["samples"]
receipt = json.loads(Path(state["receipt"]["path"]).read_text())
assert receipt["steps"]["samples"]["project_id"] == steps["samples"]["project_id"]
print("Installed for one owner on this machine; sample project", steps["samples"]["project_id"])
PY

step "Nothing answers from another machine"
# Iki and its files listen on the loopback addresses alone; nothing serves 80 or 443.
ss -ltnH > ../listening.txt
cat ../listening.txt
python3 -IB - <<'PY'
from pathlib import Path

local = {"127.0.0.1", "[::1]"}
for line in Path("../listening.txt").read_text().splitlines():
    address, _, port = line.split()[3].rpartition(":")
    if port in {"8460", "8461"}:
        assert address in local, line
    assert port not in {"80", "443"}, line
print("Iki listens on 127.0.0.1 and ::1 only, and nothing on 80 or 443.")
PY
# The neighbour scans again: Iki opened nothing to it. Nor do the cluster's own addresses
# answer when the neighbour routes to them through this machine.
traefik_pod=$(kubectl -n kube-system get pods -l app.kubernetes.io/name=traefik \
  -o jsonpath='{.items[0].status.podIP}')
scan ../after.json 10.43.0.80:80 10.43.0.80:8002 "$traefik_pod:8000" "$traefik_pod:8002"
python3 -IB - <<'PY'
import json
from pathlib import Path

before = json.loads(Path("../before.json").read_text())
after = json.loads(Path("../after.json").read_text())
assert after == before, (before, after)
assert not any({80, 443, 8460, 8461} & set(ports) for ports in after.values()), after
print("Iki opened no port to another machine:", after)
PY
# The control: with the firewall's rule bypassed for the neighbour alone, Kubernetes would
# deliver its packet to Traefik. So the check above is what the rule stops.
handle=$(nft --echo --handle insert rule inet iki_installer prerouting ip saddr 192.168.250.2 accept \
  | sed -n 's/.*# handle \([0-9]*\)$/\1/p')
[[ -n "$handle" ]]
ip netns exec neighbour python3 -IB -c 'import socket; socket.create_connection(("10.43.0.80", 80), 5).close()'
nft delete rule inet iki_installer prerouting handle "$handle"
echo "Without the firewall's rule, the neighbour would reach Traefik through this machine."
ip netns delete neighbour

step "The owner opens the link in a browser, creates a passkey and signs in"
export DEBIAN_FRONTEND=noninteractive NEEDRESTART_SUSPEND=1
apt-get -qq update
apt-get -qq install -y --no-install-recommends python3-venv libatomic1 >/dev/null
python3 -m venv /root/browser
/root/browser/bin/pip install --quiet --no-deps --require-hashes \
  -r "$drill_dir/browser-requirements.txt"
/root/browser/bin/python -m playwright install --with-deps chromium > ../playwright.log 2>&1 \
  || { cat ../playwright.log; exit 1; }
# browser MODE ARGS...: the owner's browser; on a failure, Iki's own account of it as well.
browser() {
  local status=0
  timeout 900 /root/browser/bin/python -IB "$drill_dir/installer_vm_browser.py" \
    "$@" || status=$?
  if [[ "$status" != 0 ]]; then
    kubectl -n iki logs deploy/iki-web -c web --tail=120 || true
    return "$status"
  fi
}
browser enroll /root/drill/enrolment.link /root/drill/owner.json
# The setup and the owner's first sign-in are in Iki's audit log, under the owner.
audit "SELECT action FROM iki_audit_event WHERE action LIKE 'setup.%' ORDER BY occurred_at" \
  | tee ../audit-setup.txt
grep -Fx 'setup.completed' ../audit-setup.txt

step "The sample project is there, its registry offered to no team; it archives"
browser samples /root/drill/owner.json archive

step "Loading the samples again changes nothing"
python3 -IB install.py samples load 2>&1 | tee ../samples.log
grep -F 'which is archived' ../samples.log
browser samples /root/drill/owner.json archived
python3 -IB - <<'PY'
import json
from pathlib import Path

state = json.loads(Path("/var/lib/iki-installer/state.json").read_text())
loaded = [event for event in state["events"] if event["event"] == "samples_loaded"]
assert loaded and loaded[-1]["created"] is False and loaded[-1]["archived"] is True, loaded
print("The second load found the archived project and left it.")
PY

step "Owner reset: a new link replaces the owner's passkey"
python3 -IB install.py owner-reset --invitation-out /root/drill/reset.link 2>&1 | tee ../reset.log
test "$(stat -c '%a %U' /root/drill/reset.link)" = "600 root"
reset=$(cat /root/drill/reset.link)
if grep -rqF -- "${reset#*#code=}" ../reset.log /var/lib/iki-installer; then
  echo "The reset code was printed or recorded."
  exit 1
fi
browser replace /root/drill/reset.link /root/drill/owner.json
audit "SELECT action FROM iki_audit_event WHERE action LIKE 'setup.owner%' ORDER BY occurred_at" \
  | tee ../audit-reset.txt
grep -Fx 'setup.owner_reset_invited' ../audit-reset.txt
grep -Fx 'setup.owner_passkey_replaced' ../audit-reset.txt

step "Status, a refused switch to SSO, and a rerun that changes nothing"
python3 -IB install.py status 2>&1 | tee ../status.log
grep -F 'Listens on this machine only' ../status.log
printf '{"protocol": "oidc", "organization_name": "Raman lab"}' > /root/drill/sso.json
chmod 600 /root/drill/sso.json
status=0
python3 -IB install.py switch-to-sso --bootstrap-config /root/drill/sso.json > ../sso.log 2>&1 \
  || status=$?
cat ../sso.log
test "$status" = 1
grep -F 'listens only on this machine' ../sso.log
"${install_command[@]}" 2>&1 | tee ../install-again.log
grep -F 'is complete' ../install-again.log
step "Personal installer drill passed"
