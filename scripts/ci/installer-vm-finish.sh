#!/usr/bin/env bash
# Sourced by the bundled database drills. Capture progress before the guest disappears.
finish() {
  local rc=$?
  if (( rc != 0 )) && command -v k3s >/dev/null; then
    # A stalled API must not keep the guest running or replace the installer's status.
    # Pod specs and arbitrary log messages can contain credentials.
    local -a inspect=(timeout -k 2s 15s k3s kubectl --kubeconfig /etc/rancher/k3s/k3s.yaml
      --request-timeout=10s)
    echo "Installer drill failed. Cluster status and recent event reasons follow."
    "${inspect[@]}" get nodes,pods,pvc,clusters.postgresql.cnpg.io -A 2>&1 |
      head -n 60 | cut -c1-240 || true
    "${inspect[@]}" get events -A --sort-by=.lastTimestamp \
      -o 'custom-columns=TIME:.lastTimestamp,NAMESPACE:.metadata.namespace,OBJECT:.involvedObject.name,REASON:.reason,COUNT:.count' \
      2>&1 | tail -n 30 | cut -c1-240 || true
    echo "Migration job and pod exit reasons"
    "${inspect[@]}" -n iki get job iki-migrate \
      -o 'custom-columns=START:.status.startTime,DEADLINE:.spec.activeDeadlineSeconds,REASON:.status.conditions[*].reason' \
      2>/dev/null | head -n 2 | cut -c1-240 || true
    "${inspect[@]}" -n iki get pods -l job-name=iki-migrate \
      -o 'custom-columns=POD:.metadata.name,INIT:.status.initContainerStatuses[*].state.terminated.reason,EXIT:.status.containerStatuses[*].state.terminated.exitCode,REASON:.status.containerStatuses[*].state.terminated.reason,END:.status.containerStatuses[*].state.terminated.finishedAt' \
      2>/dev/null | head -n 10 | cut -c1-240 || true
    local container
    for container in wait-for-database migrate; do
      echo "Recent $container failure categories"
      "${inspect[@]}" -n iki logs job/iki-migrate -c "$container" --tail=120 --limit-bytes=65536 2>/dev/null |
        grep -Eow 'OperationalError|IntegrityError|ProgrammingError|DatabaseError|RuntimeError|MemoryError|TimeoutError|PermissionError|CommandError|OOMKilled|SIGKILL|SIGTERM|database not reachable|connection refused|timed out|deadline exceeded|statement timeout|no space left on device|authentication failed' |
        tail -n 20 || true
    done
  fi
  printf 'IKI_INSTALLER_DRILL_RC=%s\n' "$rc"
  sync
  systemctl poweroff --force --force
  return "$rc"
}
trap finish EXIT
