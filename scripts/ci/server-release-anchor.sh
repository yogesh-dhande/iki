#!/usr/bin/env bash
# Read the installed graph with the image's Python, without connecting to a database.
set -euo pipefail

image=${1:?Pass the server image reference.}
docker run --rm --pull=never --network none --entrypoint python \
  -e DJANGO_SETTINGS_MODULE=iki_server.settings \
  -e IKI_SECRET_KEY="$(openssl rand -base64 48)" \
  -e IKI_ENCRYPTION_KEYS="$(openssl rand -base64 32 | tr '+/' '-_')" \
  -e IKI_ALLOWED_HOSTS=localhost -e IKI_ENVIRONMENT=build \
  -e IKI_DATABASE_URL=postgres://iki:unused@db.invalid/iki \
  "$image" -m iki_server.anchors.release
