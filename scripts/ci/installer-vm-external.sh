#!/usr/bin/env bash
# Cloud-init runs this in the test guest. All certificates and names are fixtures.
#   installer-vm-external.sh NAME MIRROR_PORT NEXT_NAME
# Iki on an institution's PostgreSQL (db.env: its address, major and the DBA's role
# passwords; db-ca.crt: its CA), from NAME's installer, then upgraded to NEXT_NAME.
set -euo pipefail
started=$SECONDS
step() { printf '\n== %s (%d s)\n' "$*" "$((SECONDS - started))"; }

finish() {
  local rc=$?
  if (( rc != 0 )); then
    echo "Backup and restore-test journals:"
    journalctl --boot --no-pager --output=short-iso-precise \
      --unit=iki-backup.service --unit=iki-restore-test.service || true
  fi
  if [[ -z ${IKI_INSTALLER_DRILL_DIR:-} ]]; then
    printf 'IKI_INSTALLER_DRILL_RC=%s\n' "$rc"
    sync
    systemctl poweroff --force --force
  fi
  return "$rc"
}
trap finish EXIT
if [[ -z ${IKI_INSTALLER_DRILL_DIR:-} ]]; then
  exec > /dev/console 2>&1
fi
drill_dir=${IKI_INSTALLER_DRILL_DIR:-/var/tmp/iki-installer-drill}
mirror_host=${IKI_INSTALLER_DRILL_MIRROR_HOST:-10.0.2.2}
cd "$drill_dir"
name=$1
mirror_port=$2
next_name=$3
# shellcheck source=/dev/null
. ./db.env
mv installer.tar.gz "$name.tar.gz"
mv next.tar.gz "$next_name.tar.gz"
sha256sum --strict --check installer.tar.gz.sha256 next.tar.gz.sha256
tar --no-same-owner -xzf "$name.tar.gz"
tar --no-same-owner -xzf "$next_name.tar.gz"
installed=$PWD/$name
next=$PWD/$next_name
cd "$installed"
echo "Testing $(. /etc/os-release && echo "$PRETTY_NAME") ($(uname -m)) on PostgreSQL $db_major"

export DEBIAN_FRONTEND=noninteractive NEEDRESTART_SUSPEND=1
apt-get -qq update
apt-get -qq install -y --no-install-recommends python3-fido2 postgresql-client >/dev/null
kubectl() { /usr/local/bin/k3s kubectl --kubeconfig /etc/rancher/k3s/k3s.yaml "$@"; }
# What Iki's pods were doing when a step failed, for the console.
diagnose() {
  trap - ERR
  kubectl -n iki get pods -o wide || true
  kubectl -n iki get events --sort-by=.lastTimestamp | tail -n 30 || true
  for deployment in iki-web iki-tasks; do
    kubectl -n iki logs "deploy/$deployment" --all-containers --tail=40 || true
  done
}
trap diagnose ERR
# The DBA's own connection, for what only the DBA does: never the installer's.
dba() {
  PGPASSWORD=$admin_password psql -qtAX -v ON_ERROR_STOP=1 -c "$2" \
    "host=$db_host port=$db_port user=postgres dbname=$1 sslmode=verify-full sslrootcert=$drill_dir/db-ca.crt"
}
uri() { printf 'postgresql://%s:%s@%s:%s/iki_lab' "$1" "$2" "$db_host" "$db_port"; }

if [[ -n ${published_image:-} ]]; then
  step "Publish PostgreSQL on the Iki host through Docker"
  apt-get -qq install -y --no-install-recommends docker.io >/dev/null
  docker run -d --name published --publish "$db_host:$db_port:5432" \
    --env POSTGRES_PASSWORD="$admin_password" --volume "$drill_dir/db:/drill:ro" \
    "$published_image" bash -c 'install -m 600 -o postgres /drill/server.key /tmp/server.key &&
      cp /drill/roles.sql /docker-entrypoint-initdb.d/ &&
      exec docker-entrypoint.sh postgres -c ssl=on -c ssl_cert_file=/drill/server.crt \
        -c ssl_key_file=/tmp/server.key' >/dev/null
  for _ in {1..60}; do
    if dba iki_lab 'SELECT 1' >/dev/null 2>&1; then break; fi
    sleep 1
  done
  # The server answers on the host, and its end of the connection is translated.
  test "$(dba iki_lab 'SELECT inet_server_port()')" = 5432
else
  # Catch an endpoint translated to another port or address before installing
  # k3s. Only QEMU translates the guest's 10.0.2.2 to the host loopback.
  expected_host=$db_host
  if [[ -z ${IKI_INSTALLER_DRILL_DIR:-} ]]; then expected_host=127.0.0.1; fi
  test "$(dba iki_lab 'SELECT host(inet_server_addr()), inet_server_port()')" = "$expected_host|$db_port"
fi

step "Install Iki on the institution's PostgreSQL $db_major, with backups"
address=$(ip -4 -o route get 1.1.1.1 | sed -n 's/.* src \([0-9.]*\).*/\1/p')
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
(
  umask 077
  cat > /root/drill/bootstrap.json <<'JSON'
{"profile": "personal", "organization_name": "Installer drill lab",
 "admin_name": "Drill owner", "admin_email": "owner@example.org"}
JSON
  uri iki_runtime "$app_password" > /root/drill/db-app.uri
  uri iki_owner "$owner_password" > /root/drill/db-owner.uri
  uri iki_check "$check_password" > /root/drill/db-check.uri
)
# The institution's PostgreSQL 18 comes with its S3 store; with 17, Iki keeps its own files.
cp /root/drill/ca.crt /root/drill/trust.crt
objects=(--object-store bundled --object-hostname files.example.org)
if [[ -n ${s3_first:-} ]]; then
  (umask 077; printf '{"access_key_id": "%s", "secret_access_key": "%s"}' \
    "$s3_access_first" "$s3_secret_first" > /root/drill/s3.json)
  objects=(--object-store external --bucket drill-iki-files --object-endpoint "$s3_first"
    --object-credentials-file /root/drill/s3.json --object-network "$db_host/32"
    --object-ca-file "$drill_dir/store-first-ca.crt")
  cat "$drill_dir"/store-*-ca.crt >> /root/drill/trust.crt
fi
# With PostgreSQL 18, Iki also sends email through the institution's mail server: STARTTLS
# from a CA of its own, with a login.
email=()
if [[ -n ${mail_tls_port:-} ]]; then
  (umask 077; printf 'smtp+tls://iki-drill:%s@%s:%s' "$mail_password" "$db_host" "$mail_tls_port" \
    > /root/drill/email.url)
  email=(--email-url-file /root/drill/email.url --email-from "Iki drill <iki@example.org>"
    --email-test-to owner@example.org --email-ca-file "$drill_dir/mail-ca.crt"
    --email-network "$db_host/32")
fi
install_iki() {
  timeout "${install_timeout:-0}" python3 -IB install.py install --hostname iki.example.org --address "$address" \
  --data-dir /var/lib/iki-drill/iki --access personal --database external \
  --database-app-uri-file /root/drill/db-app.uri \
  --database-migrator-uri-file /root/drill/db-owner.uri \
  --database-preflight-uri-file /root/drill/db-check.uri \
  --database-ca-file "$drill_dir/db-ca.crt" --database-network "$db_host/32" \
  "${objects[@]}" "${email[@]}" --tls provided \
  --certificate /root/drill/tls.crt --private-key /root/drill/tls.key --ca-file /root/drill/ca.crt \
  --bootstrap-config /root/drill/bootstrap.json --invitation-out /root/drill/enrolment.link \
  --backup-target /srv/iki-backup --recovery-kit-out /root/drill/kit.txt \
  --registry-mirror "ghcr.io=https://$mirror_host:$mirror_port" --registry-ca ../mirror-ca.crt
}
if [[ -n ${published_image:-} ]]; then
  install_timeout=20m
  if install_iki 2>&1 | tee ../install.log; then exit 1; fi
  grep -F "the connection was refused" ../install.log
  grep -F "Nothing was installed in the database." ../install.log
  test -z "$(kubectl -n iki get job iki-migrate --ignore-not-found -o name)"
  test -z "$(kubectl -n iki get pod,networkpolicy -l app.kubernetes.io/instance=iki-db-check -o name)"
  test "$(dba iki_lab "SELECT count(*) FROM pg_tables WHERE schemaname='public'")" = 0
  exit 0
fi
install_iki 2>&1 | tee ../install.log
grep -F 'Iki is ready at https://iki.example.org' ../install.log
grep -F 'Restore test passed' ../install.log
test -z "$(kubectl get cluster.postgresql.cnpg.io -A -o name)"
test -z "$(kubectl -n iki get pods -l installer.ikisci.org/job=database -o name)"
test "$(dba iki_lab "SELECT pg_get_userbyid(relowner) FROM pg_class WHERE relname = 'iki_audit_event'")" = iki_owner

step "Sign in as the owner, write a record and add a file"
timeout 900 python3 -B ../installer_vm_check.py enroll /root/drill/trust.crt /root/drill/enrolment.link ../session.json
timeout 1500 python3 -B ../installer_vm_check.py upload /root/drill/trust.crt ../session.json

step "Take a point; it restores on PostgreSQL $db_major with the institution's roles"
systemctl start iki-backup.service
test "$(systemctl show -P Result iki-backup.service)" = success
python3 -IB install.py restore-test 2>&1 | tee ../restore.log
grep -F 'Restore test passed' ../restore.log
python3 -IB - "$db_major" <<'PY'
import json
import os
import subprocess
import sys
from pathlib import Path


def restic(*args):
    ran = subprocess.run(
        ["/var/lib/iki-installer/bin/restic", "--no-lock", *args],
        env=os.environ | {"RESTIC_REPOSITORY": "/srv/iki-backup",
                          "RESTIC_PASSWORD_FILE": "/etc/iki/backup/repository.key",
                          "RESTIC_CACHE_DIR": str(Path.cwd().parent / "restic-cache")},
        capture_output=True, text=True,
    )
    assert ran.returncode == 0, ran.stderr
    return ran.stdout


latest = json.loads(restic("snapshots", "--json", "--tag", "iki-part=point"))[-1]
point = json.loads(restic("dump", latest["id"], "/run/iki-backup/point/point.json"))
assert point["database"]["major"] == sys.argv[1], point["database"]
assert point["database"]["roles"] == {"owner": "iki_owner", "app": "iki_runtime"}, point
print("Point", point["id"], "holds PostgreSQL", sys.argv[1], "with", point["database"]["roles"])
PY

# shellcheck source=scripts/ci/installer-vm-settings.sh
. "$drill_dir/settings.sh"

image_of() { python3 -IB -c 'import json, sys; print(json.load(open(sys.argv[1]))["server_image"])' "$1/release.json"; }
previous_image=$(image_of "$installed")
next_image=$(image_of "$next")
web_image() {
  kubectl -n iki get deploy iki-web -o jsonpath='{.spec.template.spec.containers[?(@.name=="web")].image}'
}
secret_database() {
  kubectl -n iki get secret "$(secret_name "$1")" -o jsonpath='{.data.uri}' | base64 -d | sed 's|.*/||; s|?.*||'
}
upgrades="SELECT action || ' ' || coalesce(data->>'result', '') || ' ' ||
  coalesce(data->>'database_restored', '-') FROM iki_audit_event
  WHERE action LIKE 'deployment.upgrade%' ORDER BY occurred_at"

step "An upgrade without a database for its rollback is refused, and changes nothing"
cd "$next"
status=0
python3 -IB install.py upgrade > ../upgrade-refused.log 2>&1 || status=$?
cat ../upgrade-refused.log
test "$status" = 1
grep -F 'CREATE DATABASE iki_rollback OWNER iki_owner' ../upgrade-refused.log
status=0
python3 -IB install.py upgrade --rollback-database iki_lab --database-free-gib 20 \
  > ../upgrade-refused-2.log 2>&1 || status=$?
test "$status" = 1
grep -F "other than Iki's iki_lab" ../upgrade-refused-2.log
test "$(web_image)" = "$previous_image"

step "The candidate connection check leaves the running web service and its policies alone"
live_policies() {
  kubectl -n iki get networkpolicy -l app.kubernetes.io/instance=iki \
    -o 'custom-columns=NAME:.metadata.name,UID:.metadata.uid,VERSION:.metadata.resourceVersion' | sort
}
before=$(live_policies)
grep -F 'iki-egress' <<< "$before"
(
  kubectl -n iki wait --for=create pod/iki-db-check --timeout=300s
  test "$(live_policies)" = "$before"
  curl -fsS --max-time 10 --cacert /root/drill/ca.crt https://iki.example.org/healthz/ready >/dev/null
  test -n "$(kubectl -n iki get networkpolicy -l app.kubernetes.io/instance=iki-db-check -o name)"
) &
traffic=$!

step "An upgrade that fails after its migration restores its point into the rollback database"
cp "$drill_dir/drill_faults.py" "$next/"
status=0
IKI_INSTALLER_DRILL_FAULT=health python3 -IB install.py upgrade --rollback-database iki_rollback \
  --database-free-gib 20 > ../upgrade-failed.log 2>&1 || status=$?
cat ../upgrade-failed.log
wait "$traffic"
grep -F "Checking that Iki can reach the database from inside the cluster" ../upgrade-failed.log
test -z "$(kubectl -n iki get pod,networkpolicy -l app.kubernetes.io/instance=iki-db-check -o name)"
rm "$next/drill_faults.py"
test "$status" = 1
grep -F 'The installer drill failed this upgrade' ../upgrade-failed.log
grep -F 'failed and was rolled back' ../upgrade-failed.log
grep -F 'Iki now uses the database iki_rollback. iki_lab is as the attempt left it' ../upgrade-failed.log
test "$(web_image)" = "$previous_image"
for secret in iki-db-runtime iki-db-migrator iki-db-preflight; do
  test "$(secret_database "$secret")" = iki_rollback
done
timeout 900 python3 -B ../installer_vm_check.py read /root/drill/trust.crt ../session.json
dba iki_rollback "$upgrades" | tee ../audit-1.txt
grep -E '^deployment\.upgrade_rolled_back rolled_back true$' ../audit-1.txt
# The failed attempt's database is left as the attempt left it, for its operator.
dba iki_lab "SELECT count(*) FROM iki_audit_event WHERE action = 'deployment.migration_started'" |
  grep -qx '[1-9][0-9]*'
# Points and restore tests name their database, so iki_rollback got a point of its own,
# which the next restore test restores and records on it.
grep -F 'Taking the first recovery point of iki_rollback' ../upgrade-failed.log
step "Finish a backup while the restore test still needs its point"
# After rollback use the original package to start the two services.
ln -s "$installed" ../deploy/installer
python3 -B ../installer_vm_check.py overlap
test "$(systemctl show -P Result iki-restore-test.service)" = success
dba iki_rollback "SELECT count(*) FROM iki_audit_event d JOIN iki_audit_event m
  ON m.id::text = d.data->>'marker' WHERE d.action = 'recovery.drill_passed'
  AND m.data->'database'->>2 = 'iki_rollback'" | grep -qx '[1-9][0-9]*'
# Its database client pods are gone once they finish terminating.
client_pods() { kubectl -n iki get pods -l installer.ikisci.org/job=database -o name; }
for _ in $(seq 60); do test -z "$(client_pods)" && break; sleep 2; done
test -z "$(client_pods)"

step "The operator empties the failed database, and the upgrade to the next release passes"
dba postgres "DROP DATABASE iki_lab"
dba postgres "CREATE DATABASE iki_lab OWNER iki_owner"
python3 -IB install.py upgrade --rollback-database iki_lab --database-free-gib 20 2>&1 |
  tee ../upgrade.log
grep -F "is running at https://iki.example.org and open for changes" ../upgrade.log
test "$(web_image)" = "$next_image"
test "$(secret_database iki-db-migrator)" = iki_rollback
test "$(dba iki_lab "SELECT count(*) FROM pg_class WHERE relname = 'iki_audit_event'")" = 0
dba iki_rollback "$upgrades" | tee ../audit-2.txt
grep -E '^deployment\.upgraded upgraded -$' ../audit-2.txt
timeout 900 python3 -B ../installer_vm_check.py read /root/drill/trust.crt ../session.json
python3 -IB install.py status
if ! email_report; then
  echo "An email step failed: see its result above."
  exit 1
fi
step "Installer drill passed"
