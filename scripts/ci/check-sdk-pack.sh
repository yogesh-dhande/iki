#!/usr/bin/env bash
# Install the packed SDK outside the workspace, using only its published entry point.
set -euo pipefail
tarball=$(realpath "${1:?give the packed SDK}")
work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT
cd "$work"
before=$(node -p 'new Date(Date.now() - 3 * 86400000).toISOString()')
npm install --ignore-scripts --no-audit --no-fund --before="$before" "$tarball"
node --input-type=module <<'JS'
import assert from "node:assert/strict";
import { createIkiClient, pages } from "@ikisci/sdk";
const client = createIkiClient({
  baseUrl: "https://iki.example.org",
  fetch: async () => Response.json({ items: [], next_cursor: null }),
});
const result = await pages(cursor =>
  client.GET("/api/v1/projects", { params: { query: { cursor } } })
).next();
assert.deepEqual(result.value, { items: [], next_cursor: null });
JS
