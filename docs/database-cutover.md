# Move Iki to another PostgreSQL endpoint

Use the same digest-pinned Iki build, plugin lock, PostgreSQL major version, deployment
keys and file locations throughout the move. Keep the old database and the independently
verified [recovery point](disaster-recovery.md#prepare-a-recovery-point-for-an-upgrade) available for the
rollback window. Use a separate deployment change for an upgrade or key rotation.

The operator chooses the database-scoped copy or logical replication mechanism. The
procedure below keeps the source and the destination isolated from writers while Iki
verifies a committed copy boundary and reconnects web pods to the destination.

## Prepare a verified recovery point

1. Use [the recovery procedure](disaster-recovery.md) to prepare a marker on the source,
   take the backup, restore it to an isolated database, and run
   `verify_recovery_point` against the restore. Archive its signed evidence, backup and object
   version manifest. Keep them available through the rollback window. The seal requires
   recovery evidence less than 24 hours old, prepared for the current build and keys.
2. For logical replication, prepare a publication and initial copy of this database. Plan
   a separate transfer of schema and sequence state, including each sequence's `is_called` flag.
   A database-scoped dump from the fenced source can also serve as the final copy.
3. Have a direct PostgreSQL connection to each primary with privileges to inspect the
   schema, read every row and sequence, and run the recovery checks. Run the operator jobs
   with the deployed image and storage configuration. Set `IKI_DEPLOYMENT_IMAGE` to the
   digest-pinned image and `IKI_DB_POOL=false`. Keep the direct endpoint identical across
   the destination verifier and preview web pods. A connection address or PostgreSQL
   restart changes the evidence and requires a fresh seal or verification.

## Fence and seal the source

1. Enter audited [read-only mode](read-only-mode.md) and enable the persisted **recovery
   pause** from the source deployment's operator Job.

   ```sh
   iki-server read_only_mode enable --reason "Move the database" --operator "$operator"
   iki-server recovery_mode enable --reason "Drain work for the move" --operator "$operator"
   ```

2. Block public and internal application traffic, including worker callbacks. Set Helm
   `recoveryMode: true` and `recoveryVerificationOnly: true` and wait for the web, tasks,
   worker and provisioner pods to terminate. Stop or drain any outstanding Jobs,
   maintenance, backups, protection tasks and external writers. Maintenance read-only
   mode still permits activity such as sign-in, token operations and export housekeeping.
   Web and task processes can also write audit and protection records. Wait for these paths
   to finish, including work admitted before the pause. Fence any schedulers and workers
   outside the release.
3. Fence storage writes through the provider for the deployment's object prefixes,
   including direct writers, lifecycle changes that could expire checked versions, and
   credentials used by workers or issued upload URLs. Revoke the write authorization
   behind already-issued URLs or allow them to expire with ingress and write paths
   closed. Check outstanding multipart uploads and active writes before sealing.
   Preserve versioned objects and any external-effect receipts. Keep read access for
   verification and scope access changes to the prefixes used for the move.
4. Isolate this database from direct client and pool connections, except the operator
   verifier and the database-scoped copy transport. Disable automatic reconnects from
   stopped processes and restrict privileges and network access to approved identities.
   Set the read-only default for the source from an administrative connection to another database.

   ```sql
   ALTER DATABASE iki SET default_transaction_read_only = on;
   ```

   Use the actual source database name. This setting is a second fence and applies to
   new sessions. Privileged sessions can override it. Drain or terminate the existing
   client sessions of this database and resolve its prepared transactions. Leave sessions
   for neighboring databases alone. The seal leaves autovacuum and positively identified
   outbound streaming sessions in place. A client still blocks the seal when PostgreSQL
   hides its type from the verifier. The verifier can distinguish a hidden autovacuum
   worker by its lack of a session user [as described in ADR 0353](adr/0353-database-cutover-seals-one-source-position.md).
   If the verifier cannot inspect an outbound stream, disconnect it for the seal.
   Use a direct connection for the seal job.

5. Seal the source. This command makes one deliberate write, the
   `deployment.database_cutover_sealed` audit event, in an explicit read-write
   transaction. The command checks the drain before and after the transaction. A passing
   JSON verdict is the positive signal that the database was sealed.

   ```sh
   iki-server database_cutover seal \
     --recovery-evidence evidence.json --operator "$operator" \
     --seal-output seal.json > source-result.json
   ```

   Keep the source fenced and keep the signed seal. The seal contains the committed marker
   and the source's flushed WAL position at or after that commit. If the command fails,
   keep the fence in place, address the reported reason, and use a fresh seal output file.
   A new seal establishes a new copy boundary.

## Verify the copy

For a dump or provider copy, record the source position observed after the seal and before
starting the snapshot. Keep the source fenced through completion of the copy. For
logical replication, use the transport's **applied** source position for the subscription
or replication origin and verify that it belongs to the same source stream. A position
merely received by the destination is insufficient. Stop the subscription or other apply
writer once the copy has reached the boundary, then apply any required final sequence
state while the destination is isolated. Use the source WAL coordinate in
`--replayed-through`. The destination's local WAL coordinate is a different stream.
Record the backup, snapshot or replication progress reference in `--copy-reference`.
The verifier independently checks that the copied audit marker matches the seal.

Set the same database-specific read-only default on the destination and drain every
other client from it. Keep application processes and storage writers stopped.

```sh
iki-server database_cutover verify --seal seal.json \
  --copy-reference "$copy_reference" --replayed-through "$source_position" > report.json
```

The verifier emits `iki.database-cutover-report/v1` to stdout and returns nonzero for
failed checks. It includes both endpoints as soon as they can be read, the boundary,
build and key identities, recovery timestamp, usage and file evidence, and stable
reason codes. Examples include `sessions_active`, `target_behind`, `marker_missing`,
`state_mismatch`, `usage_cursor_unavailable` and `stale_evidence`.
Table differences can name counts, data digests or definitions. Sequence differences
can name missing objects, values or the call flag. A passing `verify` report is signed
for the exact seal, endpoint, deployment, schema revision and loaded keys. Keep the
artifacts with the operator's copy record. Retry after repairing or replacing the
copy while the fences are held.

The checks read one repeatable snapshot per check. They compare every durable table and
sequence in `public`, including plugin data, migrations, audit events, the recovery
pause and usage data. They compare table columns, constraints, indexes, triggers,
public functions and the view definitions in `public` and `iki_views`.
An ordinary PostgreSQL 18 dump and restore can move the built-in binary
`varchar[]` to `text[]` cast onto the individual string literals in a CHECK,
partial-index predicate or trigger condition. The verifier treats these forms as equivalent. Other schema
differences still require a repaired or replacement copy.
Rows are ordered by their PostgreSQL composite text in C collation and hashed with
a length prefix. SQL null and an empty string are distinct. Physical pages, tuple IDs,
statistics, role grants, cluster configuration and the unlogged rate-limit table and
its sequence are excluded. Provider system schemas are outside this database copy
contract. Foreign tables, materialized views and other unlogged relations in the app
schema fail verification. Database roles and ACLs are configured independently and
the web preview proves its database credential cannot write.

Iki also checks migration completeness, decrypts all registered encrypted fields,
and reads and hashes each referenced stored object version through the existing
restore checks. It checks the usage deployment identity and replays the first and
last committed pages, including a read at the saved terminal cursor. Size the
maintenance window for exact row and object checks.

The report lists audit actions written after the seal, up to the first 100 with
an explicit overflow flag. For example, `deployment.recovery_mode_enabled`,
`deployment.recovery_evidence_checked` and `deployment.recovery_item_settled`
identify recovery and reconciliation activity. Those events and their data are
still compared. Opening a restored recovery session or reconciling on the
destination before verification changes the copied state and causes verification to
fail.

## Reconnect and confirm while writes stay fenced

1. Keep ingress and storage mutations fenced. Create a separate temporary PostgreSQL
   login for preview web pods, with CONNECT on the destination, USAGE on the Iki
   schemas, and SELECT on their tables, views and sequences. It must have no writer-role
   membership, schema creation, durable mutation privileges, or access to
   security-definer functions in those schemas. A PostgreSQL grant to PUBLIC also
   applies to the preview role. Check its effective function grants before starting the pods.

   ```sql
   SELECT p.oid::regprocedure
   FROM pg_proc p JOIN pg_namespace n ON n.oid = p.pronamespace
   WHERE p.prosecdef AND n.nspname IN ('public', 'iki_views')
     AND has_function_privilege('iki_cutover_reader', p.oid, 'EXECUTE');
   ```

   On the destination, revoke public execution of any listed functions and retain
   execution via explicit grants to the appropriate runtime roles. Keep the
   database-level read-only default on after the destination is verified.

2. Put the signed passing `report.json` into an immutable Kubernetes Secret. Update the
   Helm values for the destination credentials and CA, keep `recoveryMode` and
   `recoveryVerificationOnly` true, and set `databaseCutover.reportSecret` to the Secret.
   The chart brings up fresh web pods and keeps tasks, other writers and the migration hook
   suspended. A fresh pod and direct destination URL prevent
   reuse of a source connection pool. Wait for all new pods to report ready and for the
   Service to list only those pods. Check `/healthz/ready` through each pod and through
   the intended private route. The `database_cutover` check must be `ok`. It checks
   the signed destination identity, build and marker, the active pause, and the
   read-only database role and default.
3. Run the final comparison with the same credentials and environment as those
   web pods, while the destination is still fenced. Archive its verdict with the
   rollout and readiness results.

   ```sh
   iki-server database_cutover confirm --seal seal.json --approval report.json > confirm.json
   ```

4. Record the decision to release or roll back. To release, close the preview,
   remove the report mount, and prepare the regular destination runtime credentials.
   Keep ingress and workers stopped until the destination is ready for write traffic.
   The first new application write ends the rollback window. If there is uncertainty
   about external effects, begin [recovery reconciliation](disaster-recovery.md) on
   the destination as the first deliberate writes, after accepting the cutover.
   Record those event IDs with the confirmation. Resolve the recovery items before
   dispatch resumes. For a cleanly drained move, disable the recovery pause and
   audited read-only mode with an operator and reason once you've opened destination
   database writes. These audit writes also end the rollback window. Restore normal
   web and worker settings and reopen ingress and storage writes in coordination
   with the runtime rollout. Keep the source isolated and retain the recovery artifacts.

## Roll back before destination writes

Keep the destination fenced and stop its preview pods. Check the retained source with
its original image, key set and direct PostgreSQL connection.

```sh
iki-server database_cutover rollback --seal seal.json --destination-stayed-fenced > rollback.json
```

The flag records the operator's confirmation that the target never accepted a new
application write. The command proves the source still matches the seal. After it
passes, reconnect to the source using fresh pods, check readiness there, then remove
the source database and storage write fences and clear the audited pauses. Keep the
destination isolated. If new writes occurred at the destination, use verified reverse
synchronization or prepare a new recovery plan that preserves those writes.
