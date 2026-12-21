#!/usr/bin/env bash
# Only the disposable service container of this shard. A scratch database drop
# forces a checkpoint across all the workers' databases on the same server.
set -euo pipefail

psql=(docker exec "${POSTGRES_CONTAINER:?}" psql -X -qAt -v ON_ERROR_STOP=1 -U iki -d iki)
"${psql[@]}" -c 'ALTER SYSTEM SET fsync = off' -c 'ALTER SYSTEM SET full_page_writes = off'
if [[ $("${psql[@]}" -c 'SELECT pg_reload_conf()') != t ]]; then
  echo "PostgreSQL could not reload the test settings." >&2
  exit 1
fi

# Reload is asynchronous. Check what a new connection sees before starting the tests.
for _ in {1..30}; do
  settings=$("${psql[@]}" -c "SELECT current_setting('fsync'), current_setting('full_page_writes')")
  if [[ $settings == 'off|off' ]]; then
    exit 0
  fi
  sleep 0.2
done
echo "Expected fsync and full_page_writes to be off. PostgreSQL reported $settings." >&2
exit 1
