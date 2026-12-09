#!/usr/bin/env bash
# Snapshot the disposable guest's cluster before cloud-init powers it off.
echo "== Collect cluster status after install failure"
k=(timeout 90 /usr/local/bin/k3s kubectl
  --kubeconfig /etc/rancher/k3s/k3s.yaml --request-timeout=25s)
systemctl show k3s -p ActiveState -p NRestarts
"${k[@]}" get pods,deployments,jobs -A -o wide
columns="NAME:.metadata.name,PHASE:.status.phase,DETAIL:.status.phaseReason,READY:.status.readyInstances"
"${k[@]}" -n iki get cluster.postgresql.cnpg.io -o "custom-columns=$columns"
"${k[@]}" -n iki logs job/iki-migrate --all-containers --tail=50
"${k[@]}" get events -A --sort-by=.metadata.creationTimestamp 2>&1 | tail -n 80
journalctl -u k3s --no-pager -n 60
