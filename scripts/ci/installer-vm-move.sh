#!/usr/bin/env bash
# Cloud-init runs this in the move drill's guests (ADR 0380). All certificates and names are
# fixtures; the host passes the move's folder between them at 10.0.2.2.
#   installer-vm-move.sh source|target|end NAME MIRROR_PORT EXCHANGE_PORT
# source: a postdoc's personal Iki, with their work, starts a move and hands over its folder.
# target: the lab's Iki trusts that Iki's key, imports the move, applies it and checks it.
# end: the personal guest again, from its own disk, ends the move with the lab's receipt.
set -euo pipefail
started=$SECONDS
step() { printf '\n== %s (%d s)\n' "$*" "$((SECONDS - started))"; }

exec > /dev/console 2>&1
# On a failure, Iki's own errors, with their request IDs, follow the drill's.
errors() {
  [[ -x /usr/local/bin/k3s ]] || return 0
  for component in web worker; do
    /usr/local/bin/k3s kubectl --kubeconfig /etc/rancher/k3s/k3s.yaml -n iki logs \
      "deploy/iki-$component" --all-containers --since=2h 2>/dev/null |
      grep -E '"level": "(error|critical)"' | tail -20 || true
  done
}
trap 'rc=$?; [[ "$rc" == 0 ]] || errors; printf "IKI_INSTALLER_DRILL_RC=%s\n" "$rc"; sync; systemctl poweroff --force --force' EXIT
drill_dir=/var/tmp/iki-installer-drill
role=$1
name=$2
mirror_port=$3
exchange="http://10.0.2.2:$4"
cd "$drill_dir"
fetch() { curl -fsS --retry 5 --max-time 600 -o "$2" "$exchange/$1"; }
send() { curl -fsS --retry 5 --max-time 600 -T "$1" "$exchange/$2"; }
move=/root/drill/move
ca=/root/drill/ca.crt

if [[ "$role" == end ]]; then
  step "Back on the personal Iki: wait for it after the restart"
  for _ in {1..120}; do
    curl -fsS --cacert "$ca" -o /dev/null https://iki.example.org/healthz/ready && break
    sleep 10
  done
  fetch receipt.json "$move/receipt.json"
  step "End the move with the lab's receipt"
  timeout 900 python3 -B installer_vm_move.py end "$ca" /root/drill/state.json "$move"
  exit 0
fi

mv installer.tar.gz "$name.tar.gz"
sha256sum --strict --check installer.tar.gz.sha256
tar --no-same-owner -xzf "$name.tar.gz"
cd "$name"
step "Install Iki for the $role of the move"
address=$(ip -4 -o route get 1.1.1.1 | sed -n 's/.* src \([0-9.]*\).*/\1/p')
printf '%s iki.example.org files.example.org\n' "$address" >> /etc/hosts
install -d -m 700 /root/drill "$move"
openssl req -x509 -newkey rsa:2048 -nodes -days 2 -subj '/CN=Iki drill institutional CA' \
  -addext 'basicConstraints=critical,CA:TRUE' -addext 'keyUsage=critical,keyCertSign,cRLSign' \
  -keyout /root/drill/ca.key -out "$ca" >/dev/null 2>&1
openssl req -new -newkey rsa:2048 -nodes -subj /CN=iki.example.org \
  -keyout /root/drill/tls.key -out /root/drill/tls.csr >/dev/null 2>&1
printf '%s\n' 'subjectAltName=DNS:iki.example.org,DNS:files.example.org' \
  'extendedKeyUsage=serverAuth' 'basicConstraints=critical,CA:FALSE' > /root/drill/tls.ext
openssl x509 -req -in /root/drill/tls.csr -CA "$ca" -CAkey /root/drill/ca.key \
  -CAcreateserial -days 2 -extfile /root/drill/tls.ext -out /root/drill/tls.crt >/dev/null 2>&1
chmod 600 /root/drill/tls.key
# Both are personal installs, as a postdoc's laptop and a small lab's server both may be:
# the same environment name, told apart by their deployment IDs.
if [[ "$role" == source ]]; then
  who='"organization_name": "Alex Rivera", "admin_name": "Alex Rivera"'
else
  who='"organization_name": "Ramirez lab", "admin_name": "Lab admin"'
fi
(umask 077; printf '{"profile": "personal", %s, "admin_email": "owner@example.org"}\n' "$who" \
  > /root/drill/bootstrap.json)
python3 -IB install.py install --hostname iki.example.org --address "$address" \
  --data-dir /var/lib/iki-drill/iki --access personal --database bundled --object-store bundled \
  --object-hostname files.example.org --tls provided --certificate /root/drill/tls.crt \
  --private-key /root/drill/tls.key --ca-file "$ca" \
  --bootstrap-config /root/drill/bootstrap.json --invitation-out /root/drill/enrolment.link \
  --registry-mirror "ghcr.io=https://10.0.2.2:$mirror_port" --registry-ca ../mirror-ca.crt \
  2>&1 | tee ../install.log
grep -F 'Iki is ready at https://iki.example.org' ../install.log
export DEBIAN_FRONTEND=noninteractive NEEDRESTART_SUSPEND=1
apt-get -qq update
apt-get -qq install -y --no-install-recommends python3-fido2 >/dev/null

if [[ "$role" == source ]]; then
  step "Write the work and start the move"
  timeout 3600 python3 -B ../installer_vm_move.py source "$ca" /root/drill/enrolment.link \
    /root/drill/state.json "$move"
  (cd "$move" && ls) > ../files.txt
  while read -r file; do send "$move/$file" "move/$file"; done < ../files.txt
  send ../files.txt move/files.txt
  exit 0
fi

step "Trust the personal Iki's key, as its owner gave it"
fetch move/files.txt ../files.txt
while read -r file; do fetch "move/$file" "$move/$file"; done < ../files.txt
python3 -IB install.py trust-bundle-key "$(cat "$move/trust.txt")"
python3 -IB install.py trust-bundle-key --list | grep -F "$(cat "$move/trust.txt")"
step "Import the move, review it and apply it"
timeout 3600 python3 -B ../installer_vm_move.py target "$ca" /root/drill/enrolment.link \
  /root/drill/state.json "$move"
send "$move/receipt.json" receipt.json
