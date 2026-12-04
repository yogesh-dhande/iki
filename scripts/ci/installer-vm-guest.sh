#!/usr/bin/env bash
# Cloud-init runs this in the test guest. All certificates and names are fixtures.
set -euo pipefail
exec > /dev/console 2>&1
trap 'rc=$?; printf "IKI_INSTALLER_DRILL_RC=%s\n" "$rc"; sync; systemctl poweroff --force --force' EXIT

cd /var/tmp/iki-installer-drill
name=$1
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
options=(--hostname iki.example.org --data-dir /var/lib/iki-drill/iki)
bundled=(--database bundled --object-store bundled --object-hostname files.example.org)
provided=(--tls provided --certificate ../fixture.crt --private-key ../fixture.key --ca-file ../fixture.crt)

runuser -u ubuntu -- strace -f -e trace=%file,%network -o ../preflight.trace \
  python3 -IB preflight.py preflight "${options[@]}" --address 8.8.8.8 \
  "${bundled[@]}" "${provided[@]}" --json > ../report.json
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
print("Bundled preflight and chart digest checked.")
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
test ! -e /usr/local/bin/k3s
test ! -e /etc/systemd/system/k3s.service
test -z "$(find . -name __pycache__ -print -quit)"
echo "Installer preflight drill passed."
