# Stored declarations, format 1

These snapshots came from Iki at `21824faaa32633e8047bb8fef6d2011aaba77e39`,
before the writers emitted `format_version`. The current readers interpret
its absence as format 1 under ADR 0383.

- `ActionRun.spec` and `WorkflowRun.spec` came from launching the
  `acme/protein.weigh_and_align` workflow in the server's test deployment
  and reading the saved workflow and its first action from PostgreSQL.
- `manifest.json` and the plugin baseline came from the compiler and the
  deployment's baseline writer for a test plugin with one record type and
  a required, length-limited field. The baseline fixture is the saved
  `manifests` payload. The database keeps its revision alongside it.

Keep these snapshots when a new layout ships. Add fixtures for the new
layout and exercise both through the current readers.

The database stores the format marker beside each JSON payload. A database
row without a marker still uses format 1. The separate column keeps the
payload readable by an older server during a deployment or rollback.
