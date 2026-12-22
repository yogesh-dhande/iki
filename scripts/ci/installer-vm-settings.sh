# shellcheck shell=bash disable=SC2154
# Changes of external services' settings on a real installation (ADR 0393), sourced by
# installer-vm-external.sh between its restore test and its upgrades, which then run on the
# changed settings. PostgreSQL 17 changes its passwords, moves behind a pooler, fails once,
# is cut off once, and gets a new HTTPS certificate; PostgreSQL 18's S3 store changes its
# endpoint, key and CA, and its database moves to another server.

secret_name() {
  python3 -IB -c 'import json, sys
state = json.load(open("/var/lib/iki-installer/state.json"))
print(state.get("secret_names", {}).get(sys.argv[1], sys.argv[1]))' "$1"
}

# The least memory left free while a change ran, sampled twice a second.
watch_memory() {
  local least=999999999 now
  trap 'echo "$least" > ../memory.txt; exit 0' TERM
  while :; do
    now=$(awk '/^MemAvailable:/ {print $2}' /proc/meminfo)
    if (( now < least )); then least=$now; fi
    sleep 0.5
  done
}

# change_settings STATUS NAME OPTION...: run the command, expect its status, and keep its log.
change_settings() {
  local expected=$1 log=../change-$2.log status=0 watcher
  shift 2
  watch_memory &
  watcher=$!
  python3 -IB install.py change-settings "$@" > "$log" 2>&1 || status=$?
  kill "$watcher" && wait "$watcher" || true
  cat "$log"
  echo "The least memory left was $(($(cat ../memory.txt) / 1024)) MiB of $(awk '/^MemTotal:/ {print int($2 / 1024)}' /proc/meminfo) MiB"
  kubectl -n iki get events --field-selector reason=FailedScheduling -o name | grep -E 'iki-(web|tasks|db-check|settings)' |
    sort -u | sed 's/^/Not scheduled at first: /' || true
  if [[ "$status" != "$expected" ]]; then
    echo "change-settings exited with $status, not $expected"
    return 1
  fi
}

works() {
  timeout 900 python3 -B ../installer_vm_check.py read /root/drill/trust.crt ../session.json
}

# What a change may leave: one Secret of each kind, no check, and no password anywhere.
settled() {
  local secret
  test -z "$(kubectl -n iki get pod,networkpolicy -l app.kubernetes.io/instance=iki-db-check -o name)"
  test -z "$(kubectl -n iki get pod,secret iki-settings-hold --ignore-not-found -o name)"
  for secret in iki-db-runtime iki-db-migrator iki-db-preflight iki-db-ca iki-tls iki-object-credentials; do
    test "$(kubectl -n iki get secret -o name | grep -cE "^secret/$secret(-[0-9]{8}t|\$)")" = 1
    kubectl -n iki get secret "$(secret_name "$secret")" -o name
  done
  for secret in "$owner_password" "$app_password" "$check_password" "${known_secrets[@]}"; do
    if grep -rlF -- "$secret" /var/lib/iki-installer /etc/iki "$drill_dir"/change-*.log \
      /var/log/syslog; then
      echo "A secret was written to the files above."
      return 1
    fi
    if journalctl --boot --no-pager | grep -qF -- "$secret"; then
      echo "A secret is in the journal."
      return 1
    fi
  done
  works
}

new_passwords() {
  known_secrets+=("$owner_password" "$app_password" "$check_password")
  owner_password=$(openssl rand -hex 16)
  app_password=$(openssl rand -hex 16)
  check_password=$(openssl rand -hex 16)
}

# uri_files HOST PORT: the new connections' files, as an operator prepares them.
uri_files() {
  local role
  database_options=()
  for role in "app iki_runtime $app_password" "migrator iki_owner $owner_password" \
    "preflight iki_check $check_password"; do
    read -r what name password <<< "$role"
    (umask 077; printf 'postgresql://%s:%s@%s:%s/iki_lab' "$name" "$password" "$1" "$2" \
      > "/root/drill/new-$what.uri")
    database_options+=("--database-$what-uri-file" "/root/drill/new-$what.uri")
  done
}

# The DBA gives the roles new passwords, and ends the sessions that used the old ones.
rotate() {
  local old=${known_secrets[-2]}
  dba postgres "ALTER ROLE iki_owner PASSWORD '$owner_password'"
  dba postgres "ALTER ROLE iki_runtime PASSWORD '$app_password'"
  dba postgres "ALTER ROLE iki_check PASSWORD '$check_password'"
  dba postgres "SELECT count(pg_terminate_backend(pid)) FROM pg_stat_activity
    WHERE usename IN ('iki_owner', 'iki_runtime', 'iki_check')"
  if PGPASSWORD=$old psql -qtAX -c 'SELECT 1' "host=$db_host port=$db_port user=iki_runtime dbname=iki_lab sslmode=require"; then
    echo "The old password still works, so this drill would prove nothing."
    return 1
  fi
}

audited() {
  dba "$1" "SELECT action || ' ' || (data->>'same_database') FROM iki_audit_event
    WHERE action LIKE 'deployment.settings%' ORDER BY occurred_at DESC LIMIT 1"
}

change_postgresql_and_certificate() {
  step "The settings Iki uses now pass their own check"
  change_settings 0 check --check
  grep -F 'The settings Iki uses work.' ../change-check.log

  step "The passwords are rotated, so the old ones are dead, and Iki takes the new ones"
  new_passwords
  uri_files "$db_host" "$db_port"
  rotate
  change_settings 0 passwords "${database_options[@]}"
  grep -F "Iki uses the new settings:" ../change-passwords.log
  test "$(audited iki_lab)" = "deployment.settings_changed marker"
  settled

  step "Put PgBouncer in front of PostgreSQL, in session and in transaction mode"
  apt-get -qq install -y --no-install-recommends pgbouncer >/dev/null
  systemctl disable --now pgbouncer.service >/dev/null 2>&1 || true
  openssl req -x509 -newkey rsa:2048 -nodes -days 2 -subj '/CN=Iki drill pooler CA' \
    -addext 'basicConstraints=critical,CA:TRUE' -addext 'keyUsage=critical,keyCertSign' \
    -keyout /root/drill/pooler-ca.key -out /root/drill/pooler-ca.crt >/dev/null 2>&1
  install -d -m 755 /etc/drill-pooler
  openssl req -new -newkey rsa:2048 -nodes -subj "/CN=$address" \
    -keyout /etc/drill-pooler/tls.key -out /root/drill/pooler.csr >/dev/null 2>&1
  printf '%s\n' "subjectAltName=IP:$address" 'extendedKeyUsage=serverAuth' > /root/drill/pooler.ext
  openssl x509 -req -in /root/drill/pooler.csr -CA /root/drill/pooler-ca.crt \
    -CAkey /root/drill/pooler-ca.key -CAcreateserial -days 2 -extfile /root/drill/pooler.ext \
    -out /etc/drill-pooler/tls.crt >/dev/null 2>&1
  printf '"iki_owner" "%s"\n"iki_runtime" "%s"\n"iki_check" "%s"\n' \
    "$owner_password" "$app_password" "$check_password" > /etc/drill-pooler/users.txt
  local mode port
  for mode in session:6432 transaction:6433; do
    port=${mode#*:} mode=${mode%:*}
    cat > "/etc/drill-pooler/$mode.ini" <<INI
[databases]
* = host=$db_host port=$db_port
[pgbouncer]
listen_addr = $address
listen_port = $port
unix_socket_dir =
pool_mode = $mode
default_pool_size = 60
max_client_conn = 400
auth_type = plain
auth_file = /etc/drill-pooler/users.txt
ignore_startup_parameters = options
client_tls_sslmode = require
client_tls_cert_file = /etc/drill-pooler/tls.crt
client_tls_key_file = /etc/drill-pooler/tls.key
server_tls_sslmode = require
INI
    chown -R postgres: /etc/drill-pooler
    systemd-run --quiet --unit="drill-pooler-$mode" --uid=postgres \
      /usr/sbin/pgbouncer "/etc/drill-pooler/$mode.ini"
  done
  local pooler=(--database-ca-file /root/drill/pooler-ca.crt --database-network "$address/32")

  step "A transaction-mode pooler is refused, and Iki stays as it is"
  uri_files "$address" 6433
  change_settings 1 transaction-pooler "${database_options[@]}" "${pooler[@]}"
  grep -F "connection pooler that doesn't keep one session" ../change-transaction-pooler.log
  grep -F 'Iki still uses its old settings.' ../change-transaction-pooler.log
  settled

  step "A change that fails its health check puts the old settings back"
  cp "$drill_dir/drill_faults.py" .
  uri_files "$address" 6432
  IKI_INSTALLER_DRILL_FAULT=settings change_settings 1 failed "${database_options[@]}" "${pooler[@]}"
  grep -F 'Iki has its old settings back and works.' ../change-failed.log
  test "$(audited iki_lab)" = "deployment.settings_change_rolled_back lock"
  settled

  step "Iki moves behind the session-mode pooler: a new address, CA and network"
  change_settings 0 pooler "${database_options[@]}" "${pooler[@]}"
  test "$(audited iki_lab)" = "deployment.settings_changed lock"
  grep -E 'Iki (stayed available|was unavailable for .*) while it switched' ../change-pooler.log
  test "$(dba iki_lab "SELECT count(*) > 0 FROM pg_stat_activity WHERE usename = 'iki_runtime'")" = t
  settled
  python3 -IB install.py restore-test 2>&1 | tee ../restore-pooler.log
  grep -F 'Restore test passed' ../restore-pooler.log

  step "The machine is cut off during a change, the passwords are rotated again, and a rerun recovers"
  uri_files "$db_host" "$db_port"
  local direct=(--database-ca-file "$drill_dir/db-ca.crt" --database-network "$db_host/32")
  IKI_INSTALLER_DRILL_FAULT=interrupted change_settings 137 interrupted \
    "${database_options[@]}" "${direct[@]}"
  rm drill_faults.py
  new_passwords
  rotate
  python3 -IB install.py status | tee ../status.log
  grep -F "A change of settings didn't finish" ../status.log
  uri_files "$db_host" "$db_port"
  change_settings 0 recovered "${database_options[@]}" "${direct[@]}"
  grep -F "It's undone." ../change-recovered.log
  test "$(audited iki_lab)" = "deployment.settings_changed marker"
  settled
  systemctl stop drill-pooler-session drill-pooler-transaction

  step "Iki's HTTPS certificate comes from another CA"
  openssl req -x509 -newkey rsa:2048 -nodes -days 9 -subj '/CN=Iki drill next CA' \
    -addext 'basicConstraints=critical,CA:TRUE' -addext 'keyUsage=critical,keyCertSign,cRLSign' \
    -keyout /root/drill/next-ca.key -out /root/drill/next-ca.crt >/dev/null 2>&1
  openssl req -new -newkey rsa:2048 -nodes -subj /CN=iki.example.org \
    -keyout /root/drill/next.key -out /root/drill/next.csr >/dev/null 2>&1
  openssl x509 -req -in /root/drill/next.csr -CA /root/drill/next-ca.crt \
    -CAkey /root/drill/next-ca.key -CAcreateserial -days 9 -extfile /root/drill/tls.ext \
    -out /root/drill/next.crt >/dev/null 2>&1
  chmod 600 /root/drill/next.key
  change_settings 1 wrong-key --certificate /root/drill/next.crt \
    --private-key /root/drill/tls.key --ca-file /root/drill/next-ca.crt
  change_settings 0 certificate --certificate /root/drill/next.crt \
    --private-key /root/drill/next.key --ca-file /root/drill/next-ca.crt
  grep -F 'close to its end' ../change-certificate.log
  cp /root/drill/next-ca.crt /root/drill/ca.crt
  cp /root/drill/next-ca.crt /root/drill/trust.crt
  for name in iki files; do
    curl -sS -o /dev/null --max-time 10 --cacert /root/drill/next-ca.crt "https://$name.example.org/"
  done
  settled
  timeout 1500 python3 -B ../installer_vm_check.py upload /root/drill/trust.crt ../session.json
}

change_store_and_move_database() {
  step "The S3 store gets a new endpoint, key and CA"
  (umask 077; printf '{"access_key_id": "%s", "secret_access_key": "%s"}' \
    "$s3_access_second" "$s3_secret_second" > /root/drill/s3-new.json)
  known_secrets+=("$s3_secret_first" "$s3_secret_second")
  # The old key isn't known at the new endpoint.
  change_settings 1 store-old-key --object-endpoint "$s3_second" \
    --object-ca-file "$drill_dir/store-second-ca.crt"
  grep -F "store refused Iki's credentials" ../change-store-old-key.log
  change_settings 0 store --object-endpoint "$s3_second" \
    --object-credentials-file /root/drill/s3-new.json --object-ca-file "$drill_dir/store-second-ca.crt"
  settled
  timeout 1500 python3 -B ../installer_vm_check.py upload /root/drill/trust.crt ../session.json
  python3 -IB install.py restore-test 2>&1 | tee ../restore-store.log
  grep -F 'Restore test passed' ../restore-store.log

  step "A copy of the database on another server is refused while the old one answers"
  known_secrets+=("$owner_password" "$app_password" "$check_password")
  local old_port=$db_port
  copy_database "$old_port"
  owner_password=$new_owner_password app_password=$new_app_password
  check_password=$new_check_password
  uri_files "$db_host" "$new_db_port"
  local target=(--database-ca-file "$drill_dir/db-new-ca.crt")
  change_settings 1 copy "${database_options[@]}" "${target[@]}"
  grep -F "isn't the database Iki uses now, which still answers" ../change-copy.log
  works

  step "Iki is stopped, the move is finished, the old server is shut down, and Iki moves over"
  systemctl stop iki-backup.timer iki-restore-test.timer
  systemctl start iki-backup.service
  test "$(systemctl show -P Result iki-backup.service)" = success
  kubectl -n iki scale deployment/iki-web deployment/iki-tasks --replicas=0
  kubectl -n iki wait --for=delete pod -l app.kubernetes.io/component=web --timeout=180s
  kubectl -n iki wait --for=delete pod -l app.kubernetes.io/component=tasks --timeout=180s
  copy_database "$old_port"
  dba postgres "COPY (SELECT 1) TO PROGRAM 'kill -INT \$(head -n 1 \"\$PGDATA/postmaster.pid\")'" || true
  while dba postgres 'SELECT 1' >/dev/null 2>&1; do sleep 1; done
  db_port=$new_db_port
  cp "$drill_dir/db-new-ca.crt" "$drill_dir/db-ca.crt"
  change_settings 0 moved "${database_options[@]}" "${target[@]}"
  grep -F "Iki wasn't answering when the switch began" ../change-moved.log
  test "$(audited iki_lab)" = "deployment.settings_changed marker"
  systemctl start iki-backup.timer iki-restore-test.timer
  settled
}

# mail SERVER: what the institution's mail server (tls) or its relay (plain) received, one
# message a line: To, then Subject.
mail() {
  local api=mail_${1}_api
  curl -fsS "http://$db_host:${!api}/api/v1/messages" | python3 -IB -c 'import json, sys
for m in reversed(json.load(sys.stdin)["messages"]):
    print(",".join(t["Address"] for t in m["To"]), m["Subject"], sep="\t")'
}

# ours SERVER: the drill's own messages there, the test messages and what Iki sends when
# asked. Iki's notifications, such as about its backups, can come at any time.
ours() {
  mail "$1" | grep -E $'\t(\\[Iki\\] Email settings check|Test email from )' || true
}

# received SERVER COUNT SUBJECT: the server received COUNT of the drill's messages, the
# last to the owner with a subject that starts with SUBJECT.
received() {
  local found
  echo "Iki's own notifications at the $1 server: $(mail "$1" | grep -cvE $'\t(\\[Iki\\] Email settings check|Test email from )' || true)"
  found=$(ours "$1")
  echo "$found"
  test "$(grep -c . <<< "$found")" = "$2"
  [[ "$(tail -n 1 <<< "$found")" == "owner@example.org"$'\t'"$3"* ]]
}

# One Secret with the mail server's URL, or none, and its CA as given.
email_secrets() {
  test "$(kubectl -n iki get secret -o name | grep -cE '^secret/iki-email(-[0-9]{8}t[^/]*|$)' || true)" = "$1"
  test "$(kubectl -n iki get secret -o name | grep -cE '^secret/iki-email-ca(-[0-9]{8}t[^/]*|$)' || true)" = "$2"
}

# Iki itself sends, from its task runner, which sends its notifications.
iki_sends() {
  kubectl -n iki exec deploy/iki-tasks -c tasks -- iki-server sendtestemail owner@example.org
}

last_change() {
  dba iki_lab "SELECT data->'changes' FROM iki_audit_event
    WHERE action = 'deployment.settings_changed' ORDER BY occurred_at DESC LIMIT 1"
}

# What an operator and the person who reads the test message see, for review.
show_receipt_and_message() {
  echo "--- receipt"
  python3 -IB -c 'import json
state = json.load(open("/var/lib/iki-installer/state.json"))
print(open(state["changes"][-1]["receipt"]["path"]).read())'
  echo "--- test message"
  curl -fsS "http://$db_host:$mail_tls_api/api/v1/message/latest" | python3 -IB -c 'import json, sys
m = json.load(sys.stdin)
print("From:", m["From"]["Name"], "<" + m["From"]["Address"] + ">")
print("To:", ", ".join(t["Address"] for t in m["To"]))
print("Subject:", m["Subject"])
print()
print(m["Text"])'
  echo "--- the test message as sent, base64"
  curl -fsS "http://$db_host:$mail_tls_api/api/v1/message/latest/raw" | base64 -w 0
  echo
  echo "---"
}

# count SERVER: how many of the drill's own messages the server has received.
count() { ours "$1" | grep -c . || true; }

# The email steps are independent: each starts from what the one before should have left,
# and tells a failure apart from a knock-on of one before it.
email_results=()
email_failed=0
declare -A email_step_failed=()

# email_step NUMBER DEPENDS NAME FUNCTION: FUNCTION's commands stop it at the first that
# fails, as the drill's do; its result is recorded, and the drill goes on.
email_step() {
  local number=$1 depends=$2 name=$3 rc knock=() before
  shift 3
  step "$name"
  trap - ERR
  set +e
  (set -e; "$@")
  rc=$?
  set -e
  if (( rc == 0 )); then
    trap diagnose ERR
    email_results+=("$number passed: $name")
    return 0
  fi
  diagnose
  trap diagnose ERR
  email_failed=1
  email_step_failed[$number]=1
  for before in $depends; do
    if [[ -n ${email_step_failed[$before]:-} ]]; then knock+=("$before"); fi
  done
  if (( ${#knock[@]} )); then
    email_results+=("$number FAILED, maybe a knock-on of step ${knock[*]}: $name")
  else
    email_results+=("$number FAILED: $name")
  fi
  echo "Email step $number failed (exit $rc). The drill goes on to the next."
}

# Every email step's result; fails if one did.
email_report() {
  if (( ${#email_results[@]} == 0 )); then return 0; fi
  if [[ -s ../email-review.txt ]]; then cat ../email-review.txt; fi
  echo "Email steps:"
  printf '  %s\n' "${email_results[@]}"
  return "$email_failed"
}

email_check=(--email-test-to owner@example.org)
email_subject='[Iki] Email settings check'

email_installed() {
  received tls 1 "$email_subject"
  email_secrets 1 1
  iki_sends
  received tls 2 "Test email from"
  settled
}

email_wrong_login() {
  local before
  before=$(count tls)
  (umask 077; printf 'smtp+tls://iki-drill:%s@%s:%s' "$wrong_mail_password" "$db_host" \
    "$mail_tls_port" > /root/drill/email-wrong.url)
  change_settings 1 email-wrong-login --email-url-file /root/drill/email-wrong.url \
    "${email_check[@]}"
  grep -F "refused Iki's login" ../change-email-wrong-login.log
  test "$(count tls)" = "$before"
  email_secrets 1 1
  works
}

email_plain() {
  local before
  before=$(count plain)
  printf 'smtp://%s:%s' "$db_host" "$mail_plain_port" > /root/drill/email-plain.url
  chmod 600 /root/drill/email-plain.url
  change_settings 0 email-plain --email-url-file /root/drill/email-plain.url \
    --email-allow-plaintext --email-network "$db_host/32" "${email_check[@]}"
  grep -F "Email goes to the relay unencrypted" ../change-email-plain.log
  received plain "$((before + 1))" "$email_subject"
  email_secrets 1 0
  iki_sends
  received plain "$((before + 2))" "Test email from"
  settled
}

email_off() {
  local tls plain
  tls=$(count tls)
  plain=$(count plain)
  change_settings 0 email-off --no-email
  last_change | grep -F '"setting": "email.server"' | grep -F '"after": null'
  email_secrets 0 0
  test -z "$(kubectl -n iki get deploy iki-web iki-tasks -o json | grep -F IKI_EMAIL_URL)"
  iki_sends
  test "$(count tls)" = "$tls"
  test "$(count plain)" = "$plain"
  settled
}

email_on_again() {
  local before
  before=$(count tls)
  change_settings 0 email-on --email-url-file /root/drill/email.url \
    --email-from "Iki drill <iki@example.org>" --email-ca-file "$drill_dir/mail-ca.crt" \
    --email-network "$db_host/32" "${email_check[@]}"
  received tls "$((before + 1))" "$email_subject"
  email_secrets 1 1
  last_change | grep -F '"setting": "email.ca"'
  if last_change | grep -F "$mail_password"; then echo "The login is in the audit log."; return 1; fi
  # Kept for the end of the drill, whose console's last lines are all the drill prints.
  { echo "--- the change"; cat ../change-email-on.log; show_receipt_and_message; } \
    > ../email-review.txt
  settled
}

change_email() {
  wrong_mail_password=$(openssl rand -hex 16)
  known_secrets+=("$mail_password" "$wrong_mail_password")
  email_step 1 "" "The install sent its test message through the mail server, and Iki sends through it" \
    email_installed
  email_step 2 "" "A wrong mail password is refused before Iki changes" email_wrong_login
  email_step 3 "2" "Email moves to a relay inside the network, without a login or encryption" \
    email_plain
  email_step 4 "3" "Email is turned off: its Secrets go last, and notifications stay in Iki" email_off
  email_step 5 "3 4" "Email is on again through the mail server, with its CA and login" \
    email_on_again
}

# The DBA's copy, run by the new server itself, which has its own major's tools.
copy_database() {
  local new="host=$db_host port=$new_db_port user=postgres sslmode=verify-full sslrootcert=$drill_dir/db-new-ca.crt"
  local from="host=127.0.0.1 port=$1 user=postgres password=$admin_password dbname=iki_lab"
  if [[ -n ${IKI_INSTALLER_DRILL_DIR:-} ]]; then from=${from/127.0.0.1/$db_host}; fi
  PGPASSWORD=$admin_password psql -qtAX -v ON_ERROR_STOP=1 "$new dbname=postgres" \
    -c 'DROP DATABASE iki_lab' -c 'CREATE DATABASE iki_lab OWNER iki_owner' \
    -c "COPY (SELECT 1) TO PROGRAM 'pg_dump --format=custom \"$from\" |
        pg_restore --exit-on-error --username=postgres --port=$new_db_port --dbname=iki_lab'"
}

known_secrets=()
if [[ "$db_major" == 17 ]]; then
  change_postgresql_and_certificate
else
  change_store_and_move_database
  change_email
fi
