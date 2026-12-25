# 0094. A plugin's upgrade is tested from an earlier commit

- Status: Accepted (history refined by [0158](0158-an-upgrade-test-compares-each-revisions-values.md))
- Date: 2026-11-15
- Refines: [0034](0034-deployment-lockfile-and-plugin-builds.md),
  [0093](0093-plugin-action-tests-run-fixtures-through-the-worker.md)

## Context

A deployment upgrades a plugin by pinning a newer commit. Its migrate Job
then applies the plugin's new migrations to years of entities and their
history. A migration that works on an empty database can still fail on
real rows: a field made required that some entities lack, a type change
their values don't fit, a data migration with a bug. And if the upgrade
has to be undone, the rollback reverses those migrations from their kept
copies (ADR 0034), which only works if each can be reversed.

`iki plugin makemigrations --check` shows the migrations match the
manifests. It doesn't run them.

## Decision

**`iki plugin test --upgrade-from REF` upgrades sample data.** It takes
the plugin as it was at a Git commit and as it is now. Each build resolves
its own dependencies. On a scratch database it makes on the server given
by `--database` (or `$IKI_TEST_DATABASE_URL`), it then:

1. migrates to the earlier build, as a deploy would (`migrate_deployment`,
   then `sync_plugins`), and creates the sample entities;
2. migrates to the current build, and checks that every sample is still
   there, at the same revision, with every revision of its history still
   readable;
3. deploys the earlier build again, as a rollback would, and checks the
   samples have the values they started with.

The database is dropped at the end, passed or not.

The earlier build and rollback take dependencies from the base commit in
the plugin's repository, or from the baseline `PluginLock` passed with
`--from-lock`. The candidate can use its own `--lock` or local directories.
Both lockfiles use the deployment source resolver (ADR 0034). The earlier
fixture inputs are checked against the earlier build's plugin types and
the candidate's expectations are read against its own types. A missing
base dependency names the plugin to pin with `--from-lock`.
The rehearsal compares each plugin present in both builds using the same
contract checks as `iki deploy build --baseline`.

When the earlier commit contains Iki's source and generated core app,
the earlier build uses those core manifests, models and migrations.
This lets the probe test a plugin whose field has moved into a core type
since the earlier commit. Builds from standalone plugin repositories use
the core bundled with the installed Iki CLI.

**By default its samples come from the earlier commit.** They are the input
entities of the action tests in `tests/` at that commit (ADR 0093),
which its authors wrote to be valid then. Nobody keeps a second set of
data in step with the first. A value that names a file is left out of
its sample.

A plugin whose action fixtures include partial worker snapshots can mark
complete fixtures with `upgrade: true`. The probe uses the earlier commit's
marked fixtures when available. For an earlier commit without such fixtures,
the current plugin can supply them. Their inputs must be valid against
the earlier build. Included records are created first, and the root inputs
hold the stored references to them. The probe compares those root samples
and their history through the same upgrade and rollback.

**What fails it.** A migration that fails, a sample that's gone or
changed revision, a revision of its history that can't be read, or a
rollback that loses a value. A rollback the deploy refuses also fails it,
with the deploy's reason. Such an upgrade can't be undone once it's
deployed, and that should be decided in review, not found in production.
`--no-rollback` skips step 3 for an upgrade meant to be one-way.

A field rename deploys and rolls back when the same migration renames both its live and
history columns from and to the names recorded by `RecordRename`.

**The template's CI runs it** against the pull request's base commit,
with a PostgreSQL service.

## Consequences

- Positive: an upgrade is run on data before a deployment runs it, and
  its rollback is proven too.
- Positive: it needs no fixtures of its own.
- Negative: it needs PostgreSQL, so it's slower than the action tests,
  and samples are only as varied as the earlier commit's tests.
