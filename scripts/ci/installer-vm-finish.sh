#!/usr/bin/env bash
# Sourced by the bundled database drills. Capture progress before the guest disappears.
finish() {
  local rc=$?
  if (( rc != 0 )) && command -v k3s >/dev/null; then
    # A stalled API must not keep the guest running or replace the installer's status.
    # Print statuses and event reasons only. Pod specs and logs can contain credentials.
    local -a inspect=(timeout -k 2s 15s k3s kubectl --kubeconfig /etc/rancher/k3s/k3s.yaml
      --request-timeout=10s)
    echo "Installer drill failed. Cluster status and recent event reasons follow."
    "${inspect[@]}" get nodes,pods,pvc,clusters.postgresql.cnpg.io -A 2>&1 |
      head -n 60 | cut -c1-240 || true
    "${inspect[@]}" get events -A --sort-by=.lastTimestamp \
      -o 'custom-columns=TIME:.lastTimestamp,NAMESPACE:.metadata.namespace,OBJECT:.involvedObject.name,REASON:.reason,COUNT:.count' \
      2>&1 | tail -n 30 | cut -c1-240 || true
  fi
  printf 'IKI_INSTALLER_DRILL_RC=%s\n' "$rc"
  sync
  systemctl poweroff --force --force
  return "$rc"
}
trap finish EXIT
