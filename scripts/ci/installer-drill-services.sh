# shellcheck shell=bash
# The institution's services for the external installer drills, sourced by
# test-installer-vm.sh: PostgreSQL servers and an S3 store with certificates from CAs of
# their own, in containers on the host's network, at addresses that no port publishing
# translates. Expects $work, $host (as the installation reaches this machine) and $bind.

# Give a failed probe its own diagnostics before the cleanup trap removes the service.
# wait_ready SERVICE LOG-FILE-OR-CONTAINER ATTEMPTS INTERVAL COMMAND...
wait_ready() {
  local service=$1 log=$2 attempts=$3 interval=$4 i
  shift 4
  for ((i=0; i<attempts; i++)); do
    if "$@" >/dev/null 2>&1; then return 0; fi
    sleep "$interval"
  done
  echo "Installer drill: $service did not become ready after $attempts probes." >&2
  if [[ -f $log ]]; then
    tail -n 40 "$log" >&2
  else
    docker logs --tail 40 "$log" >&2 || true
  fi
  return 1
}

# service_certificate DIR CA_FILE: a new CA, and a certificate for $host that it signs.
service_certificate() {
  rm -rf -- "$1" && mkdir -m 755 "$1"
  openssl req -x509 -newkey rsa:2048 -nodes -days 2 -subj "/CN=Iki drill $(basename "$1") CA" \
    -addext 'basicConstraints=critical,CA:TRUE' -addext 'keyUsage=critical,keyCertSign' \
    -keyout "$1/ca.key" -out "$2" >/dev/null 2>&1
  openssl req -new -newkey rsa:2048 -nodes -subj "/CN=$host" \
    -keyout "$1/server.key" -out "$1/server.csr" >/dev/null 2>&1
  printf '%s\n' "subjectAltName=IP:$host" 'extendedKeyUsage=serverAuth' > "$1/server.ext"
  openssl x509 -req -in "$1/server.csr" -CA "$2" -CAkey "$1/ca.key" \
    -CAcreateserial -days 2 -extfile "$1/server.ext" -out "$1/server.crt" >/dev/null 2>&1
  chmod 644 "$1/server.key"
}

# run_postgres CONTAINER IMAGE DIR PORT ADMIN_PASSWORD: with DIR's certificate and roles.sql.
# The image trusts any connection from loopback by default, which is where the guest's come
# from here: a dead password would work.
run_postgres() {
  docker run --detach --name "$1" --network host \
    --env POSTGRES_PASSWORD="$5" --env POSTGRES_INITDB_ARGS=--auth-host=scram-sha-256 \
    --volume "$3:/drill:ro" \
    "$2" bash -c 'install -d -o postgres /etc/drill-tls &&
      install -o postgres -m 600 /drill/server.key /drill/server.crt /etc/drill-tls/ &&
      cp /drill/roles.sql /docker-entrypoint-initdb.d/ &&
      exec docker-entrypoint.sh postgres -c listen_addresses="$1" -p "$2" \
        -c ssl=on -c ssl_cert_file=/etc/drill-tls/server.crt \
        -c ssl_key_file=/etc/drill-tls/server.key' postgres "$bind" "$4" >/dev/null
  wait_ready "PostgreSQL on $4" "$1" 60 1 \
    docker exec "$1" pg_isready -q -h "$bind" -p "$4" -d iki_lab || return 1
  docker exec "$1" psql -qtAX -p "$4" -U postgres -c 'SHOW server_version'
}

# The store sizes its volumes as Iki's own do: with SeaweedFS's 30 GB default, -volume.max=0
# gives a host with little free disk too few volumes for a new bucket, and uploads fail.
# run_store CONTAINER IMAGE DIR: one store with two gateways, each with a CA and a key of
# its own, as when an institution replaces its S3 endpoint. Writes DIR/store.env.
run_store() {
  local first second access_a secret_a access_b secret_b
  access_a=IKIDRILLA$(openssl rand -hex 6) secret_a=$(openssl rand -hex 20)
  access_b=IKIDRILLB$(openssl rand -hex 6) secret_b=$(openssl rand -hex 20)
  first=${ports[https-first]} second=${ports[https-second]}
  mkdir -p "$3"
  service_certificate "$3/first" "$3/first-ca.crt"
  service_certificate "$3/second" "$3/second-ca.crt"
  store_identity "$access_a" "$secret_a" > "$3/first/s3.json"
  store_identity "$access_b" "$secret_b" > "$3/second/s3.json"
  printf '%s\n' "s3_first=https://$host:$first" "s3_second=https://$host:$second" \
    "s3_access_first=$access_a" "s3_secret_first=$secret_a" \
    "s3_access_second=$access_b" "s3_secret_second=$secret_b" > "$3/store.env"
  docker run --detach --name "$1" --network host --user 0 --volume "$3:/drill:ro" \
    --entrypoint sh "$2" -c '
      bind=$1 first=$2 second=$3 master=$4 volume=$5 filer=$6
      gateway() {
        weed s3 -filer="$bind:$filer" -ip.bind="$bind" -config="/drill/$1/s3.json" \
          -port="$3" -port.https="$2" -port.iceberg=0 -port.lance=0 -autoCreateBucket=false \
          -cert.file="/drill/$1/server.crt" -key.file="/drill/$1/server.key" &
      }
      mkdir -p /data
      weed server -dir=/data -ip="$bind" -ip.bind="$bind" -filer -s3=false \
        -master.port="$master" -volume.port="$volume" -filer.port="$filer" \
        -master.volumeSizeLimitMB=1024 -volume.max=0 &
      until wget -q -O /dev/null "http://$bind:$filer/"; do sleep 1; done
      printf "s3.bucket.create -name drill-iki-files\ns3.bucket.versioning -name drill-iki-files -enable\n" |
        weed shell -master="$bind:$master"
      gateway first "$first" "$7"
      gateway second "$second" "$8"
      wait' store "$bind" "$first" "$second" "${ports[master]}" "${ports[volume]}" \
        "${ports[filer]}" "${ports[http-first]}" "${ports[http-second]}" >/dev/null
  local gateway port
  for gateway in first second; do
    port=${ports[https-$gateway]}
    wait_ready "SeaweedFS $gateway S3 gateway on $port" "$1" 60 1 \
      curl -s --max-time 3 --noproxy '*' --cacert "$3/$gateway-ca.crt" \
        --connect-to "$host:$port:$bind:$port" "https://$host:$port/" || return 1
  done
}

# Mailpit, a mail server that keeps what it receives, pinned by digest.
mailpit_image=docker.io/axllent/mailpit:v1.35.1@sha256:1f1a10999bb1ff72519f4d2693b1e08d878dd90f3beeb6abb5ecf1889f960721

# run_mail CONTAINER DIR: the institution's mail server, with STARTTLS from a CA of its own and
# a login, and a relay inside its network that takes mail without either. Each has an API
# that says what it received. Writes DIR/mail.env.
run_mail() {
  local password tls tls_api plain plain_api
  password=$(openssl rand -hex 16)
  tls=${ports[mail-tls]} tls_api=${ports[mail-tls-api]}
  plain=${ports[mail-plain]} plain_api=${ports[mail-plain-api]}
  service_certificate "$2" "$2/ca.crt"
  printf 'iki-drill:%s\n' "$(openssl passwd -apr1 "$password")" > "$2/auth"
  chmod 644 "$2/auth"
  printf '%s\n' "mail_password=$password" "mail_tls_port=$tls" "mail_tls_api=$tls_api" \
    "mail_plain_port=$plain" "mail_plain_api=$plain_api" > "$2/mail.env"
  docker run --detach --name "$1-tls" --network host --volume "$2:/drill:ro" "$mailpit_image" \
    --smtp "$bind:$tls" --listen "$bind:$tls_api" --smtp-require-starttls \
    --smtp-tls-cert /drill/server.crt --smtp-tls-key /drill/server.key \
    --smtp-auth-file /drill/auth >/dev/null
  docker run --detach --name "$1-plain" --network host "$mailpit_image" \
    --smtp "$bind:$plain" --listen "$bind:$plain_api" >/dev/null
  local mode
  for mode in tls plain; do
    wait_ready "Mailpit $mode" "$1-$mode" 60 1 \
      curl -fsS --max-time 3 "http://$bind:${ports[mail-$mode-api]}/api/v1/messages" || return 1
  done
}

store_identity() {
  printf '{"identities": [{"name": "iki", "credentials": [{"accessKey": "%s", "secretKey": "%s"}],
  "actions": ["Admin:drill-iki-files", "Read:drill-iki-files", "Write:drill-iki-files",
              "List:drill-iki-files", "Tagging:drill-iki-files"]}]}\n' "$1" "$2"
}
