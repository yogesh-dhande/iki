#!/usr/bin/env bash
# Rehearse the node collector and offline recovery in an isolated kind cluster.
# Run with uv sync --locked from the repository root. No cloud identity is used.
set -euo pipefail
work=$(mktemp -d)
cluster="iki-archive-$(openssl rand -hex 4)"
kc() { kubectl --kubeconfig "$work/config" "$@"; }
cleanup() {
  if (( $? )); then
    kc get pods -A >&2 || true
    kc logs -n iki-audit daemonset/iki-audit >&2 || true
    kc logs receiver >&2 || true
  fi
  kind delete cluster --name "$cluster" --kubeconfig "$work/config"
  rm -rf -- "$work"
}
trap cleanup EXIT
kind create cluster --name "$cluster" --config deploy/dev/kind-config.yaml \
  --kubeconfig "$work/config" --wait 120s
image=$(sed -n 's/^ARG PYTHON_IMAGE=//p' server/Dockerfile)
kc run receiver --image="$image" --port=8080 --expose --command -- python -u -c '
import http.server, pathlib
class Sink(http.server.BaseHTTPRequestHandler):
    def do_PUT(self):
        assert "/windows/" in self.path and self.headers["Content-MD5"]
        body = self.rfile.read(int(self.headers["Content-Length"]))
        with pathlib.Path("/tmp/windows").open("ab") as f:
            f.write(body)
        self.send_response(200)
        self.end_headers()
http.server.HTTPServer(("",8080),Sink).serve_forever()
'
kc wait --for=condition=ready pod/receiver --timeout=180s
kc create namespace iki
# The rendered production collector, pointed at the local S3 stand-in.
sed -e 's/[$]{bucket}/test-archive/g' -e 's/[$]{region}/us-east-1/g' \
  -e '/^        Name s3$/a\        endpoint http://receiver.default.svc:8080' \
  -e 's/upload_timeout 1m/upload_timeout 5s/' \
  -e '/^        - name: collector$/a\          env:\n            - {name: AWS_ACCESS_KEY_ID, value: fixture}\n            - {name: AWS_SECRET_ACCESS_KEY, value: fixture}' \
  deploy/aws/production/audit.yaml.tftpl | kc apply -f -
kc -n iki-audit rollout status daemonset/iki-audit --timeout=180s
# Use the same serializer as the tasks runner. Real CRI files exercise framing,
# metadata and routing. Only the two publishing containers should get through.
uv run --locked python - "$work" <<'PY'
import gzip
import json
import sys
from pathlib import Path
from uuid import uuid4
from iki_server.audit import transport as t

directory = Path(sys.argv[1])
deployment = str(uuid4())
parent = None
for n, name in enumerate(("tasks", "migrate", "other"), 1):
    key = uuid4()
    window = t.Window(deployment, n, str(uuid4()))
    stamp = "2026-12-01T00:00:00+00:00"
    event = dict(event=name, audit_id=str(key), occurred_at=stamp,
                 data={"body": "ä" * (420000 if n == 1 else 100)})
    checkpoint = dict(event=t.CHECKPOINT, occurred_at=stamp, predecessor=parent,
                      count=1, ids_sha256=t.digest([key]))
    lines = [json.dumps({"logger":"iki.request"}),*t.lines(event,window),*t.lines(checkpoint,window)]
    (directory / name).write_bytes(gzip.compress(("\n".join(lines)+"\n").encode()))
    parent = window.id
PY
kc -n iki create configmap fixture --from-file="$work/tasks" --from-file="$work/migrate" \
  --from-file="$work/other"
{
  cat <<'YAML'
apiVersion: v1
kind: Pod
metadata: {name: fixture, namespace: iki}
spec:
  volumes:
    - name: fixture
      configMap: {name: fixture}
  containers:
YAML
  for name in tasks migrate other; do
    cat <<YAML
    - name: $name
      image: $image
      command: [python, -u, -c, "import gzip,shutil,sys,time; shutil.copyfileobj(gzip.open('/fixture/$name','rb'),sys.stdout.buffer); time.sleep(300)"]
      volumeMounts: [{name: fixture, mountPath: /fixture}]
YAML
  done
} | kc apply -f -
kc -n iki wait --for=condition=ready pod/fixture --timeout=180s
deadline=$((SECONDS+120))
while (( SECONDS < deadline )); do
  if kc exec receiver -- cat /tmp/windows >"$work/archive" 2>/dev/null &&
    [[ $(grep -c stream.checkpoint "$work/archive") -ge 2 ]]; then break; fi
  sleep 2
done
uv run --locked python - "$work/archive" <<'PY'
import json
import sys
from iki_server.audit import archive, transport
with open(sys.argv[1]) as source:
    lines = source.readlines()
assert lines and all(json.loads(line)["logger"] == transport.LOGGER for line in lines)
assert max(len(line.encode()) for line in lines) <= transport.MAX_LINE
events = {e["event"]:e["data"]["body"] for e in archive.events(lines)}
assert events == {"tasks":"ä"*420000,"migrate":"ä"*100}
print("Verified",len(lines),"retained lines. Longest UTF-8 line",max(len(s.encode()) for s in lines))
PY
