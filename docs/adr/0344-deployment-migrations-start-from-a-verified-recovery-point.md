# 0344. Deployment migrations start from a verified recovery point

- Status: Accepted (amended 2026-12-06: Iki's own commands roll back to the recorded point;
  amended 2026-12-07: a migration run that changes nothing needs no recovery point;
  amended 2026-12-27: a backup taken under one release restores onto the next)
- Date: 2026-12-02
- Refines: [0034](0034-deployment-lockfile-and-plugin-builds.md),
  [0099](0099-restores-are-checked-and-tested-automatically.md) and
  [0134](0134-a-deploys-migrations-and-their-guards-are-one-transaction.md)

## Context

Core migrations can commit before a plugin migration fails. Rolling the
image back may leave it unable to read the resulting schema. Database
backup schedules say nothing about whether a particular restore contains
the corresponding bytes in object storage.

## Decision

The operator writes a marker on the source database using the current
image and restores to a time after the marker. A read-only check on an
isolated copy uses that same image, lockfile and key versions. It checks
the schema and encrypted values, hashes each referenced file at its
exact version and signs the resulting evidence with a domain-separated
HMAC using the source encryption key. The operator keeps the file
manifest, evidence and tested recovery artifact under their backup
retention policy. The Helm migration Job receives the evidence through a
pre-created Secret.

The migrator serializes deployment attempts with a Postgres session
advisory lock. It checks the source database and applied migration set,
validates the signature and refuses stale or previously consumed evidence.
Before running any core or plugin migrations, it writes an append-only
audit event with the verified point, source and candidate image digests,
plugin lockfiles and key versions. An emergency attempt names its
operator and reason in its own append-only event. These events also go
to the external audit stream.

Provider telemetry is independent. A dedicated workload reads database
PITR, reported backup failures and file replication lag. Iki publishes
the freshness of those observations and the age of a verified restore
drill to organization administrators. It exports the same alert
conditions to Prometheus. Unreadable protection and explicitly disabled
PITR have distinct states.

## Amendment of 2026-12-06 — Iki's own commands roll back to the recorded point

The runbook's rollback was a list of steps an operator carried out by hand, with no
command to check that they had restored what the deploy record names. Three management
commands now do the steps Iki can do or check:

- **`rollback_point`** reads the deploy record (`deployment.migration_started`) and writes
  the rollback point: the attempt, the verified point's evidence (backup, `restorable_at`,
  manifest SHA-256), the source build and key versions, and the candidate. It reads the
  archived `iki.audit` stream (`--audit-stream`) when the database is lost or can't be
  trusted, or the database otherwise. A line shipped twice is one event; two different
  events with one audit ID are refused. Without `--attempt` it takes the newest attempt,
  so an operator names an older one. An emergency override names no point and has none.
- **`restore_file_versions`** takes the rollback point and the archived manifest. The
  manifest must have the SHA-256 and line count the evidence signed. A pinned version is
  only checked; one that's gone is named, never replaced by another. An unpinned object
  whose current bytes differ from the manifest's has its manifest version made current
  again (a copy on S3, a rewrite from the generation on Cloud Storage), and the bytes are
  checked. It records `recovery.file_versions_restored` when it changed something, and
  `--dry-run` says what it would change.
- **`verify_rollback`** checks a restored database, run with the source image, against
  the rollback point, in one read-only repeatable-read transaction. The evidence's
  signature must verify with the database's key. The marker must be in it, before the
  point, with the record's source and key versions. The attempt and any later deploy
  attempt must not be: a database the failed upgrade touched is refused. Its migrations
  must be the marker's. The running image, plugin lockfile, Iki version and build
  revision, and installed plugin baseline must be the source's, and the key versions the
  record's. The files its records name, at the manifest's versions, must be exactly the
  manifest's, by size and SHA-256. With `--operator` a pass is recorded as
  `deployment.rollback_verified`. `check_restore --external --hashes` follows it.

Restoring the database, repointing the deployment and changing its image are the
provider's and Helm's steps, as before; the runbook names them. The dev cluster's release
exercise (`make dev-release-exercise`, `deploy/dev/release-exercise.sh`) runs the whole
flow on every nightly and before recovery changes merge: a fixture plugin upgraded from
1.0.0 to 1.1.0 from a verified point, with no override; a check that finds 1.1.0's
deliberate defect; then the rollback from the archived stream. It passes only if 1.0.0 is
active, the records, files and audit history are as they were at the point, and the
archived stream still holds the failed upgrade's events. The live harness shares the
upgrade's shape (`iki_live.upgrade_from_verified_point`) for the cloud runs to come.

## Amendment of 2026-12-07 — a migration run that changes nothing needs no recovery point

The gate stopped every run of the migrate Job that had migrations behind it, including
the last step of every recovery: the normal Helm upgrade that leaves recovery mode after
a rollback or a restore. That run deploys the build the database already holds and has
nothing to migrate, yet it could pass only with an emergency override, and on a restored
database even fresh evidence fails, because the marker names the source database. So the
runbook's own recovery ended in an override, and an override invalidates every earlier
recovery marker.

**Rule.** The migrate Job lets a run without evidence or an override through when it
proves, under the deploy lock and before anything runs, that the run changes nothing. All
of these must hold, read from the database and the running build only:

- The candidate's image digest and plugin lockfile digest equal the candidate of the
  database's latest `deployment.migration_finished` record. A restored database holds the
  source's record, so a restore running the source's build passes, from any registry that
  serves the same digest. A database rolled back to its recorded point holds the old
  release's record, so the chart running that release passes.
- The applied migrations are the ones that record finished with (its migration revision).
- The plugin baseline's revision is the lockfile digest, and its manifests are the
  running build's plugins.
- Nothing is pending, nothing is applied that the build doesn't have, and the deploy plan
  has no plugin migration to reverse and no purge due. A plan the deploy would refuse
  isn't unchanged either.

Such a run records `deployment.unchanged` with its candidate, the finish record it
matched, each fact it compared, and the key versions; the Job prints its audit record as
for any run, and `deployment.migration_finished` follows as before, naming it. A finish
that finds the applied migrations changed after all fails the Job. `deployment.unchanged`
isn't a migration attempt: it doesn't invalidate a recovery marker, and rollback points
still come only from `deployment.migration_started`. The preflight gate (ADR 0350) skips
the same proved run, as it skipped a same-build run before, now with the stricter facts.

**It can't be forced.** There's no option, setting, environment variable or chart value
that declares a run unchanged. The only input that isn't read from the database or the
running build is the image digest, which is the one the Job runs: the chart pins the
Job's image by that digest, and the running build's migrations, lockfile and plugins are
checked against the database whatever the digest claims. A run with evidence or an
override takes its own path, exactly as before, so an operator can still choose the
verified point or the audited override.

**Key versions don't count.** Rotating an encryption or deployment key changes no schema
and no data the migrate Job writes; re-encryption is its own command. A restored
deployment after losing its source runs under its own deployment key versions (ADR 0375),
so counting them would refuse the very run this exists for. They're recorded in the
event, so a rotation stays visible in the audit history.

## Amendment of 2026-12-27 — a backup taken under one release restores onto the next

A backup is read by the release that took it or by the next one, through one upgrade
hop ([ADR 0350](0350-deployment-preflight-checks-one-upgrade-hop.md)): it is restored as
the deployment's database, as the runbook restores one, and the next release's migration
Job upgrades it from the point's verified evidence, with no override. The evidence names
the source database by its endpoint and name, which a restored instance takes over, and a
restored copy holds no migration attempt after its marker. A later release is reached one
hop at a time.

The release exercise proves the hop on every run. While the deployment is fenced for the
rollback, it restores the verified point's backup with the cluster's own pinned PostgreSQL
(`pg_restore` of the `pg_dump` custom-format dump) as the deployment's database and runs
1.1.0's migration Job on it with the point's evidence. With 1.1.0's image it then reads
back what 1.0.0 recorded: the deploy record names the point and both builds, every stock's
values and certificate digest match what the scientist entered, the 1.1.0 migration has
filled each one's new field, the volume versions and the audit history up to the point
are unchanged, and `check_restore --external --hashes` reads every file's bytes. Then the
failed attempt's database comes back, and the rollback goes on as before.

## Consequences

An upgrade requires a restored copy and time to read its files. The
verified file list comes from that copy, so newer writes on the live
database cannot conceal missing files from the selected time. The
operator keeps cleanup fenced and retains the referenced versions
through the rollback window. The database migration record and external
audit stream identify the exact starting point if a migration fails. An unreleased anchor can gain core prerequisites after an
earlier development deployment applied it. The migrator reads the prior
schema, then applies the new prerequisites from the full migration graph.

See the [disaster recovery runbook](../disaster-recovery.md) for the
upgrade, override and rollback procedures.
