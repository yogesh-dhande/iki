# Export deployment usage

Use the journal to compare worker pools, plan capacity, or reconcile a local
resource report. An entry contains the reserved quantities and observed
execution interval of an attempt, or the deployment's measured storage for
a day. The export carries no research records, file names or logs.
[ADR 0345](adr/0345-operators-can-replay-deployment-usage.md) explains the journal.

## Access

Give a dedicated service account the Auditor org role and issue a credential
with only the `usage:read` scope. The scope also works for a Compute Admin
or Org Admin. A credential limited to selected projects cannot read the
deployment feed. The API requires a bearer token.

- REST uses `GET /api/v1/usage?cursor=…`.
- Python uses `client.usage_page(cursor)`.
- MCP uses `get_usage` with the same cursor, in the `admin` tool area (`/mcp?areas=admin`).
- A deployment operator can run `iki-server usage_export --cursor …` from the server shell.

Leave the cursor empty to start. Process each page and save its `next_cursor`
only after storing the page durably. Continue until `records` is empty, then
poll again at that cursor. Preserve JSON integers exactly. Some byte counts
are beyond the exact integer range of JavaScript's `number` type.

## Page and revision contract

An answer contains exactly `schema` (`iki.usage/v1`), `deployment_id`, `cursor`,
`next_cursor`, and `records`. A nonempty ordered page has up to 1,000 facts
and advances to a new nonempty cursor. An empty page repeats its input cursor.
An input that previously returned a nonempty page continues to return the
same facts and next cursor even after later writes.

Keep the cursor with the deployment ID. New installations generate their own
identity. An isolated restore keeps the identity of its source. An in-place
restore preserves the pages committed at its recovery point, including their
cursor boundaries. A cursor beyond that point is unavailable. An HTTP 410
`usage_cursor_unavailable` directs the reader to verify the deployment and
recovery point and resume from a confirmed earlier cursor or replay from the
start. Compare a replay against the receiving journal after a restore,
including the possibility of entries the receiver saw after the recovered point.
[Disaster recovery](disaster-recovery.md).

Every fact includes `id`, `revision`, and `kind`. A first observation is
revision 1 even when it arrives late. Later revisions for that ID increase
by one and carry its full replacement. A retraction has exactly `id`,
`revision`, `kind` and `"void": true`. Keep the record kind for every
revision. Deduplicate by deployment, ID and revision.

Identifiers have 1 to 128 ASCII characters. They start with a letter or digit
and may then include letters, digits, `_`, `.`, `:`, and `-`. The `storage:`
prefix is reserved for daily sample IDs. Cursor tokens use up to 512 ASCII
letters, digits, `_`, `.`, `~`, `=`, or `-`. Numbers are JSON integers.
Byte counts range from 0 through 2⁶³ − 1. Revision, millicore and GPU counts fit
in a signed 32-bit integer. Dates and timestamps range from years 2000 through 9998.

### Attempts

An `attempt` fact uses the stable attempt ID. It adds these fields.

| Field                                | Meaning                                                                                                                                                                        |
| ------------------------------------ | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------ |
| `run_id`, `retry_of`                 | The logical run's ID and the immediately preceding attempt's ID for a repeat, or null                                                                                          |
| `pool_id`, `pool`                    | Opaque pool ID and ownership drawn from admission and registration. `managed` is a machine Iki launched. `self_hosted` includes registered pools and registered Slurm clusters |
| `cpu_millis`, `memory_bytes`, `gpus` | Reserved quantities during execution. An executed `managed` attempt has positive CPU or GPU allocation                                                                         |
| `start`, `end`                       | Process or Slurm execution timestamps in UTC ending in `Z`, with up to six fractional digits. Confirmed failed or cancelled attempts that never started have two nulls         |
| `outcome`, `failure_reason`          | `succeeded`, `failed` or `cancelled`, with a reason code for failures and null otherwise                                                                                       |

Queue wait, file staging and result uploads are outside the execution
interval. One allocation covers a packed command. Backend work with no
independent allocation is outside this feed. For an outside job that parks
and later resumes, an ended command can be recorded as a successful attempt.
The resume can have its own allocation.

Use `node_loss` and `preemption` when a trusted runtime reported them.
A known workload exit or limit uses `user_exit` or `resource_limit`.
An operator can reconcile a documented deployment incident as
`platform_incident`. Unclassified failures use `unknown`. Missing timing or
allocation data remains outstanding. The task runner exports
`iki.usage.unresolved_attempts` for operator monitoring.

### Storage

A `storage` fact has ID `storage:YYYY-MM-DD` and field `day` in the same date
format. The task runner schedules a sample at the opening of the UTC day.
A sample can start during the first five minutes. The journal publishes
`bucket_bytes` and `database_bytes` after the day ends. A measured empty
resource is zero. An unavailable measurement is null. A day missed while
the sampler was down stays missing until independently reconciled.

The bucket sample lists committed payload versions in the deployment's
assigned bucket or prefix. It includes retained noncurrent versions and
durable results from all worker pools. Delete markers and staging uploads
are outside the count. Keep independent backups in a separate bucket or
prefix. The object-store listing observes a changing bucket, so treat the
result as an opening sample. Iki needs permission to list versions in the
assigned namespace.
[Amazon S3 version listing](https://docs.aws.amazon.com/AmazonS3/latest/API/API_ListObjectVersions.html),
[Google Cloud Storage version listing](https://cloud.google.com/storage/docs/json_api/v1/objects/list).

The database sample uses `pg_database_size(current_database())` and includes
tables and indexes in that database. It excludes other databases,
independent backups and provisioned headroom.
[PostgreSQL database size](https://www.postgresql.org/docs/current/functions-admin.html#FUNCTIONS-ADMIN-DBSIZE).

## Reconcile a fact

A deployment operator can submit a complete observation without its
`revision` to `iki-server record_usage_revision <file> --operator <name> --reason <evidence>`.
This also accepts a retraction with `id`, `kind` and `"void": true`. Iki
assigns the next revision, keeps the original available, and records the
named operator and reason in its audit history. Provide resource facts
and an evidence reference. Keep research content out of the explanation.
