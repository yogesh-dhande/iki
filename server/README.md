# iki-server

The Django project behind Iki's REST API, worker API, MCP server and web UI.
The import package is `iki_server`, so it never shadows the client SDK's
`import iki` (ADR 0020).

## Running

The server requires Python 3.14 or later. Iki's server image runs Python 3.14.

The `iki-server` command wraps Django's management commands:

```console
iki-server wait_for_database  # block until Postgres accepts connections
iki-server migrate_deployment --operator "$USER"  # migrate to this build, with its guards and grants, in one transaction (as the migrator role)
iki-server sync_plugins --operator "$USER"   # remake plugins' triggers, HRID sequences, comments and views alone
iki-server grant_app_privileges --operator "$USER"  # give the app role exactly the rights it needs, alone
iki-server serve          # run the ASGI server (uvicorn) on :8000
iki-server check --deploy # Django's production readiness checks
iki-server setup_link --operator "$USER"     # print a one-time link to the first-run wizard
iki-server setup_link --operator "$USER" --recover  # reconfigure sign-in on a set-up installation
iki-server rotate_encryption --operator "$USER"     # re-encrypt stored secrets with the first key
iki-server tasks          # run background tasks (email, …) until SIGTERM; health on :8001
iki-server maintain       # delete expired sessions, old rate-limit counters and finished tasks (the chart runs it hourly)
```

### First run

Iki has no passwords. Everyone signs in through the organization's identity
provider, over OpenID Connect or SAML 2.0 (ADRs 0023 and 0026). To set it up, run `iki-server setup_link --operator "$USER"`
inside the cluster and open the printed link within 60 minutes:

```console
kubectl exec deploy/iki-web -c web -- iki-server setup_link --operator "$USER"
```

The wizard:

1. names the organization;
2. checks the identity provider (its OIDC discovery document, or its SAML
   metadata, whose signing certificate it pins);
3. has you sign in through it;
4. makes you the first administrator.

The link works once; creating a new one revokes older ones. Run
`setup_link --recover` to change the provider later, including to renew a
SAML signing certificate.

### SCIM provisioning

Org Admins turn on SCIM on **Admin → Sign-in and provisioning** (`/admin/sign-in/`).
That shows the base URL (`https://<host>/scim/v2/`) and a bearer token, once,
to enter in Microsoft Entra ID, Okta or another SCIM client.

- **People:** the identity provider creates, updates and deactivates them,
  and only provisioned people can get new accounts.
- **Groups:** they appear on the same page. Linking one to a team makes the
  group decide who is on that team.

### Service accounts

Org Admins create service accounts under **People → Service accounts**, for
scripts, pipelines and instruments whose work shouldn't be done in a
person's name. Each gets an address under `service-accounts.iki.invalid`;
project Admins add it to projects with that address, like a person. Service
accounts can be Auditors or Compute Admins but not Org Admins, and don't
join teams. On a service account's page, Org Admins create credentials
(OAuth client credentials) with fixed scopes; the secret is shown once
(ADR 0027, ADR 0028).

### OAuth apps

Iki is an OAuth 2.1 server (ADR 0028). The CLI and the Python SDK
(`sdk/python`, ADR 0051) sign in with the device flow; MCP clients and
other tools register themselves and use the authorization code flow with
PKCE. Clients find everything from
`/.well-known/oauth-authorization-server`.

New self-registered apps wait for an Org Admin's approval under **Settings
→ Apps**, where Org Admins also block apps and can turn approval off.
People choose which scopes and projects each app gets, and revoke apps
under **Account → Apps** (the link on their name). Deactivating someone
ends all their tokens.

### Agents acting for a person

An agent that runs unattended, such as a nightly triage bot, can act for a
person instead of as its service account (ADR 0073). An Org Admin first lets
a service account's credential act for people, on the service account's
page. A person then lets it act for them under **Account → Apps → Let an
agent act for you**, choosing its projects and scopes and a day it stops, at
most 90 days away. The agent's operator configures it with the delegation's
grant ID, and the agent exchanges it at `/oauth/token/` (RFC 8693 token
exchange), authenticated with its credential:

```sh
curl -u "$CLIENT_ID:$CLIENT_SECRET" https://iki.example.com/oauth/token/ \
  -d grant_type=urn:ietf:params:oauth:grant-type:token-exchange \
  -d subject_token="$GRANT_ID" \
  -d subject_token_type=urn:ikisci:params:oauth:token-type:delegation
```

The token acts for the person, and can do only what both the person and the
service account may. What it changes is recorded as the person's, through
the agent. It stops when the delegation expires or is revoked, or when either
the person or the service account is deactivated, and it can't approve runs.

### Text search budget

`GET /entities` and `POST /entities/search` return HTTP 422
(`application/problem+json`) with `code: "search_too_broad"` when a text
search exceeds its budget. Check the required `narrow_by` member before
retrying. For `project`, supply a project ID. For `term`, use a longer or
more specific `q`. The problem carries no counts or matching records.
The Python and TypeScript SDKs expose both fields on the problem. The MCP
`search_entities` tool includes both in its error. A sort that needs an
index still returns `search_too_slow`. The `GET /search` palette can return
partial groups (ADR 0176).

### AI agents (MCP)

Iki's MCP server is at `/mcp`, over Streamable HTTP (ADR 0013, ADR 0049).
Agents sign in as the person they act for, with the OAuth apps flow above,
and can do only what that person can, within the scopes and projects they
grant. For example, to add it to Claude Code:

```sh
claude mcp add --transport http iki https://iki.example.com/mcp
```

Its tools search and read entities with their provenance, history and
lineage, and actions and runs with their logs. They also create, change,
archive and restore entities, giving a reason for each change, send requests
to other projects' services (ADR 0132), and start and cancel runs. Everything an agent does is recorded as the person's, through
the agent (ADR 0072): its client ID, the person's grant, its MCP session, and
what it says it is. Iki gives each session an `Mcp-Session-Id`. An agent may
say what model it is with the `Iki-Agent-Model` header, which works for the
REST API too. To add it to Claude Code with the header:

```sh
claude mcp add --transport http iki https://iki.example.com/mcp \
  --header "Iki-Agent-Model: claude-opus-5-5"
```

Iki can't check what an agent says it is, and labels it as the agent's own
word wherever it's shown.

An agent's runs on the container and VM tiers wait for the person to approve
them on the run's page, where a notification takes them (ADR 0050). No token
can approve them, so no agent can approve its own. Requests nobody decides
expire after 7 days, when `maintain` runs.

#### Tool areas

Iki's tools come in areas (ADR 0398). Every client lists the two default
areas, about 50 tools:

| Area       | What it's for                                                                                             |
| ---------- | --------------------------------------------------------------------------------------------------------- |
| `entities` | Find, read, make and change records, with their history, lineage and impact, and files and record exports |
| `runs`     | Actions and workflows: start them, follow and cancel their runs, read their logs and reproduce them       |

To list more, add `areas` to the server's address, with the area names
separated by commas, or `all` for every tool:

```sh
claude mcp add --transport http iki "https://iki.example.com/mcp?areas=notebooks,review"
```

| Area          | What it's for                                                                               |
| ------------- | ------------------------------------------------------------------------------------------- |
| `notebooks`   | Notebook entries: drafts, references, attached files, result tables, checkpoints and copies |
| `protocols`   | Protocols and notebook templates, entries started from them, and a protocol run's steps     |
| `review`      | Review assignments, electronic signatures and their checks, holds, and inspection exports   |
| `comments`    | Comment threads on records                                                                  |
| `folders`     | A project's folders and what's placed in them                                               |
| `inventory`   | Amounts of lots and samples: draws, transfers, adjustments and aliquots                     |
| `requests`    | Requests to core facilities and other projects' services                                    |
| `instruments` | The rules that collect instrument files, and what they collected                            |
| `apps`        | Apps, views and project dashboards                                                          |
| `admin`       | Teams and their rosters, lab roles, the worker fleet, backup health and usage               |

Areas choose only what a client lists: every tool answers at every address,
and the person's roles and the scopes they granted decide what an agent can
do. Each tool's listing names its area in `_meta["org.ikisci/area"]`. The
`list_tool_areas` tool, in the default areas, gives each area's tools and
the address that adds it, so an agent can tell the person which to add. An
unknown area name is refused with a 400 that lists the areas.
Each tool in the result lists the OpenAPI operation IDs it can call in `operations`.
For example, `get_batch` lists both `get_batch` and `list_runs`.
See the [names across clients](../docs/adr/0291-every-collection-is-a-page-and-filters-share-one-glossary.md#names-across-clients).

The MCP specification (revision 2026-07-28) keeps a server's tool list the
same for every request with the same authorization, so the address, which
the person configures, is what chooses the areas.

#### Deprecated tools

A tool keeps its name and its area, and its arguments keep their meaning. A
tool that's replaced is deprecated first. It stays listed, its description
starts with the notice, and its listing and every answer carry it in
`_meta["org.ikisci/deprecation"]`:

```json
{
  "deprecated_in": "1.2",
  "use": "search_entities",
  "removed_in": null,
  "kept_until": "the end of the first LTS line that includes its deprecation"
}
```

A deprecated tool stays through the end of the first LTS line that includes
its deprecation, at least 24 months, and goes in the next LTS line at the
earliest. `removed_in` gives the release it goes in once that's decided.
`list_tool_areas` gives each deprecated tool's notice too.

#### File tools

All three tools use the `read` scope. An unreadable file ID and an unknown
file ID both return 404.

- `find_files` returns `items`, `next_cursor`, `total`, `more_than_total`
  and `formats`. Use `project` (a project UUID) to search its Files tab,
  or omit it to search all files you can read. `q` matches part of the name
  in any case. `format` takes a list of installed format IDs such as `iki/core.csv`,
  media types or families such as `image/*`. `from` and `to`
  are inclusive ISO dates.
  `sample` and `run` take IDs or HRIDs. When choosing a file for a field
  or action parameter, `accepts` takes the same format selectors and `max_size`
  limits bytes. Sort by `created_at`, `name` or `acquired_at`. Prefix the
  field with `-` for descending order. The default is `-created_at`. Unknown acquisition dates
  sort last. Pass `next_cursor` as `cursor` with the same filters and sort.
  The total stops at 1,000. Each `formats` entry gives its format ID when declared,
  label, media type and count with all filters except `format` applied. Aliases count together.
- `get_file(file_id)` returns `file` with its byte size, SHA-256,
  acquisition and origin. A registration's origin includes its URI and
  pinned object version. `samples` lists the samples the file belongs to,
  each with the run it came through. `entities` lists revision spans and the
  fields that held the file. `runs` lists how each run used it. All three are
  pages with `items` and `next_cursor`. Continue them with `samples_cursor`,
  `entities_cursor` and `runs_cursor`, respectively. Both file tools that
  return pages take `limit` (1–100, default 50).
- `get_file_content_url(file_id)` returns `url`, `expires_at` and
  `sha256` when the file is usable. For a held file the tool returns the
  scan problem. Fetch the URL from object storage without an Iki token.
  Anyone holding the URL can read the file for five minutes. Iki records
  who requested the link and which agent acted for them.

For a worked example, see [Find and read a project's files](../docs/guides/find-and-read-project-files.md).

#### Run results

`get_run(ref)` returns the run, all attempts and a page of `artifacts`. For
a run that uses outside APIs it also returns a page of `api_calls`. Each
page has `items` and `next_cursor`. Continue one or both with
`artifacts_cursor` and `api_calls_cursor`. A continuation returns just the
pages requested. `get_batch(ref)` returns status counts and a page of
`runs`. Pass `runs_cursor` to continue, keeping the same `status` filter.
Each tool takes `limit` (1–100 per page, default 50).

To wait for a batch, call `list_runs(batch="BAT-000123", limit=100)`.
Pass each `next_cursor` as `cursor` with the same batch until you have
seen the runs you need. This pages `GET /api/v1/runs?batch=BAT-000123` in
launch order. Start the next poll at the first page and check just the
runs still pending.

#### Export tools

An agent with the `read` scope can export records using a built-in format
or the qualified ID of an installed writer. Choose a format from
`describe_entity_type` that supports multiple records.

- `export_entities(format, ...)` takes `entities` (IDs or HRIDs, in the
  file's order) or the same selection as `search_entities` (`type`,
  `exact_type`, `project`, `q`, `where`, `sort`, `archived`, `collection`, `run`).
  Pass the same `sort` array, such as `["-priority", "name"]`, to keep
  the order. Both tools default to current records. Set `archived` to
  `false` explicitly for the same selection in REST, which includes
  archived records by default. SDF accepts a list of `fields`. An export
  captures up to 10,000 records at their current revisions. Iki writes
  up to 100 immediately and larger exports in the background.
- `get_entity_export(export_id)` returns its `state`, `done` of `count`,
  and once ready its file's name, size, SHA-256 and `notes`, what it
  couldn't hold of each record. A failed export's `refused` says which
  records couldn't be written, and why.
- `get_entity_export_content_url(export_id)` returns `url`, `expires_at`
  and `sha256`, as `get_file_content_url` does. Each link is in the audit
  log as a download.

### Database roles

Iki connects to Postgres as two roles (ADR 0025):

- The **migrator** owns the schema. Run `migrate_deployment` as it, with
  `IKI_DATABASE_URL` set to the migrator's URL and `IKI_APP_DATABASE_URL`
  (or `IKI_DB_APP_ROLE`) naming the app role. After Iki's own migrations, it
  runs the plugins' migrations, `sync_plugins` and `grant_app_privileges` in
  one transaction, so nothing writes to a table whose guards haven't caught
  up with it (ADR 0134). The Helm migrate Job does this on every deploy.
  For an initialized deployment it first requires a
  [verified recovery point](../docs/disaster-recovery.md#prepare-a-recovery-point-for-an-upgrade).
- The **app role** is what web pods and maintenance jobs use. It reads and
  writes rows, but can't change the schema, truncate tables, write the
  migration history, or change or delete audit events. A web pod connected
  with more power than that never turns ready.

The container image (`server/Dockerfile`, built from the repo root) runs
`iki-server serve` as UID 10001.

### Server image Wasm artifacts

Publishing builds all three Wasm modules once on a native Linux AMD64 runner.
That runner also compiles the verified guard module for baseline Linux AMD64
and ARM64 CPUs. Both image jobs use the same export, check the portable and
native SHA-256 pins in Git, and install the native module for their architecture. The
pull-request image check uses this build path on both architectures and runs
the final ARM64 image on an ARM64 runner.

Each web worker loads the shared rule engine during ASGI startup, before it can
answer health probes. Maintenance processes load it when they first need it.
The loader checks the portable and native digests, Wasmtime version, target and
fuel settings before loading native code from the image-owned directory
`/opt/iki/wasm`. It logs a rejected artifact and compiles the packaged Wasm with
one thread. Python installations without an image artifact also use this bounded
fallback.

To reproduce the payload on native Linux AMD64, run this from the repository root.

```sh
docker buildx build --platform linux/amd64 --file server/Dockerfile \
  --target server-wasm-artifacts --output type=local,dest=build/server-wasm .
scripts/verify-server-wasm.sh build/server-wasm
```

When a source or toolchain update changes the output, review the SHA-256 values
and update the affected pins. The portable and native guard pins are in
`server/iki_wasm.wasm.sha256`, `server/iki_wasm.amd64.cwasm.sha256`, and
`server/iki_wasm.arm64.cwasm.sha256`. The other portable modules are pinned in
`web/app/iki_previews.wasm.sha256` (the file previews' readers, which only browsers
run), `plugins/plasmid/data/dna-annotation.wasm.sha256`,
`plugins/dna/data/oligo-measurement.wasm.sha256`,
`plugins/plasmid/data/plasmid-tools.wasm.sha256` and
`plugins/dna/data/oligo-checks.wasm.sha256`. To build an image from the verified
payload on either architecture, pass
`--build-context server-wasm-artifacts=build/server-wasm` to the image build.

## Configuration

Everything comes from environment variables. Required values have no default,
and the server refuses to start without them.

| Variable                              | Default       | Meaning                                                                                |
| ------------------------------------- | ------------- | -------------------------------------------------------------------------------------- |
| `IKI_SECRET_KEY`                      | required      | Django secret key                                                                      |
| `IKI_ALLOWED_HOSTS`                   | required      | Comma-separated host names the server answers to                                       |
| `IKI_ENVIRONMENT`                     | required      | Deployment name (`dev`, `prod`, …), attached to logs/traces                            |
| `IKI_ENCRYPTION_KEYS`                 | required      | Comma-separated Fernet keys for secrets at rest; first encrypts                        |
| `IKI_PUBLIC_URL`                      | unset         | Address people use, e.g. `https://iki.example.com`; for setup links                    |
| `IKI_DATABASE_URL`                    | required      | `postgres://user:pass@host:port/db`                                                    |
| `IKI_APP_DATABASE_URL`                | unset         | Migrate Job only: the app role's URL, to name the role to grant                        |
| `IKI_DB_APP_ROLE`                     | unset         | Migrate Job only: the app role's name, instead of the URL                              |
| `IKI_DB_REQUIRE_LEAST_PRIVILEGE`      | `true`        | Readiness fails if the database role has more power than the app needs                 |
| `IKI_DB_SSLMODE`                      | `verify-full` | libpq `sslmode`                                                                        |
| `IKI_DB_SSLROOTCERT`                  | unset         | CA bundle used to verify the database certificate                                      |
| `IKI_DB_POOL`                         | `true`        | Use psycopg's pool; a connection a thread drops goes back (`db.connection_dropped`)    |
| `IKI_DB_POOL_MIN_SIZE` / `_MAX_SIZE`  | `2` / `10`    | Pool size per process                                                                  |
| `IKI_HTTPS`                           | `true`        | Clients use HTTPS: redirects, secure cookies, HSTS                                     |
| `IKI_FORWARDED_ALLOW_IPS`             | `127.0.0.1`   | Proxies trusted for `X-Forwarded-*` headers                                            |
| `IKI_KEEP_ALIVE_SECONDS`              | `75`          | Idle connections stay open this long; keep above the load balancer's idle timeout      |
| `IKI_CSRF_TRUSTED_ORIGINS`            | unset         | Extra origins allowed to submit forms (comma-separated)                                |
| `IKI_SESSION_IDLE_TIMEOUT_MINUTES`    | `480`         | Sign out after this long without activity                                              |
| `IKI_SESSION_MAX_AGE_HOURS`           | `24`          | Sign out this long after signing in, active or not                                     |
| `IKI_API_RATE_LIMIT_PER_MINUTE`       | `600`         | `/api/v1` requests one caller may make per minute                                      |
| `IKI_OAUTH_ACCESS_TOKEN_MINUTES`      | `60`          | OAuth access token lifetime                                                            |
| `IKI_OAUTH_REFRESH_TOKEN_DAYS`        | `30`          | How long an OAuth sign-in lasts, however often it refreshes                            |
| `IKI_OAUTH_CLIENT_METADATA_DOCUMENTS` | `false`       | Fetch apps' Client ID Metadata Documents (needs internet egress)                       |
| `IKI_EMAIL_URL`                       | unset         | Mail server, `smtp+tls://user:pass@host:587` or `smtp+ssl://…:465`; unset: no email    |
| `IKI_EMAIL_FROM`                      | required\*    | \*With email: the sender, e.g. `Iki <iki@example.com>` (covered by SPF and DKIM)       |
| `IKI_EMAIL_ALLOW_PLAINTEXT`           | `false`       | Allow `smtp://` (no encryption) with HTTPS on: only for a relay in your network        |
| `IKI_WEBHOOK_ALLOWED_NETWORKS`        | unset         | Comma-separated CIDRs of internal networks webhooks may send to                        |
| `IKI_WEBHOOK_CA_FILE`                 | unset         | CA bundle (PEM) trusted for webhook receivers, as well as the public CAs               |
| `IKI_FILES_BACKEND`                   | `s3`          | `s3` (S3 or an S3-compatible store) or `gcs` (Google Cloud Storage's own API)          |
| `IKI_FILES_BUCKET`                    | unset         | S3 bucket for files; unset, the files API answers 503                                  |
| `IKI_FILES_PREFIX`                    | unset         | Prefix for every key Iki writes, so deployments can share a bucket                     |
| `IKI_FILES_REGION`                    | `us-east-1`   | The bucket's region                                                                    |
| `IKI_FILES_ENDPOINT_URL`              | unset         | An S3-compatible store's URL; unset for AWS S3 and Cloud Storage                       |
| `IKI_FILES_PUBLIC_ENDPOINT_URL`       | the endpoint  | Where browsers and workers reach the store, which signed URLs name                     |
| `IKI_FILES_MAX_UPLOAD_SIZE`           | `100GiB`      | The largest file one upload may add                                                    |
| `IKI_FILES_SCANNER`                   | clamd adapter | Deployment's Python scan adapter                                                       |
| `IKI_FILES_SCAN_MAX_SIZE`             | `100MiB`      | Largest object sent to the scanner                                                     |
| `IKI_FILES_SCAN_OVERSIZE_POLICY`      | `refuse`      | `refuse` or `allow` use of files recorded as `not_scanned` due to `too_large`          |
| `IKI_CLAMD_HOST`                      | `localhost`   | Private hostname of the ClamAV daemon                                                  |
| `IKI_CLAMD_PORT`                      | `3310`        | clamd TCP port                                                                         |
| `IKI_CLAMD_TIMEOUT_SECONDS`           | `120`         | Timeout for connect and socket operations                                              |
| `IKI_FILES_REGISTER_LOCATIONS`        | (none)        | JSON list of locations to register files from, with the teams and projects each serves |
| `IKI_WEBHOOK_ALLOW_HTTP`              | `false`       | Development only: plain `http://` receivers; refused with HTTPS on                     |
| `IKI_TASKS_CONCURRENCY`               | `4`           | `iki-server tasks`: tasks one runner runs at once, at most half of them long ones      |
| `IKI_TASKS_GRACE_SECONDS`             | `25`          | `iki-server tasks`: time running tasks get to finish after SIGTERM                     |
| `IKI_TASKS_HEALTH_PORT`               | `8001`        | `iki-server tasks`: port for `/healthz/live` and `/healthz/ready` (`0`: off)           |
| `IKI_COMPUTE_FILE`                    | unset         | Development and tests: a `compute.json` to use instead of the one the build wrote      |
| `IKI_STATIC_ROOT`                     | `.static`     | Collected static files (`/opt/iki/static` in the image)                                |
| `IKI_DEBUG`                           | `false`       | Django debug mode. Never in production                                                 |
| `IKI_WEB_DEV_SERVER`                  | `false`       | Development only: pages requested through Vite load the web app from it                |
| `IKI_LOG_LEVEL`                       | `INFO`        | Root log level                                                                         |
| `IKI_LOG_FORMAT`                      | `json`        | `json` or `console`                                                                    |
| `OTEL_EXPORTER_OTLP_ENDPOINT`         | unset         | OTLP/HTTP collector. Unset means traces are not exported                               |
| `OTEL_*`                              |               | Any standard OpenTelemetry SDK variable                                                |

Generate an encryption key with:

```console
python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"
```

To rotate, put the new key first, keep the old one after it, run
`iki-server rotate_encryption --operator "$USER"`, then remove the old key.

## File scanners

A task reads each verified object from the deployment's storage. Registered
objects use the pinned bucket version. The default adapter,
`iki_server.files.scanner.clamd`, streams to clamd over its private TCP
service and records the engine and signature database
versions. The daemon must support `IDSESSION`, `VERSION` and `INSTREAM`. Match
`StreamMaxLength` and `MaxFileSize` to the configured scan size and enable
`AlertExceedsMax` and `AlertEncrypted` so incomplete inspections produce a
finding. Clamd TCP has no authentication or encryption. Use the chart's
internal service and network policy. [ClamAV protocol](https://docs.clamav.net/manual/Usage/ClamdProtocol.html)

To use a deployment scanner, install its Python module in the server image
and set `IKI_FILES_SCANNER` to the dotted path of its function. Implement
the following signature.

```python
from iki_server.files.scanner import ScanResult, ScanStream


def scan(*, stream: ScanStream, sha256: str, size: int) -> ScanResult: ...
```

Read chunks with `stream.read(262144)` until it returns `b""`. Iki owns and
closes the stream. `size` is the verified byte count and `sha256` the lowercase
hex digest. Iki verifies both against the bytes consumed before recording
`clean` or `infected`. A cloud adapter can correlate submissions by digest
and reuse a completed inspection for that content. On an outage, missing
evidence or a provider job still in progress, raise an exception. Iki leaves
the file pending for retry.

Return a `ScanResult` with the scanner's name and version in `scanner` and
its signature database identifier in `signature_version` (up to 255
characters each). Use `status="clean"` for a complete inspection with no
finding. Use `status="infected"` with the signature name in `reason` for a
detection. Use `status="not_scanned"` with the reason for an incomplete
inspection, such as encrypted contents. Reasons can hold 1,024 characters.
Only Iki assigns the reserved `too_large` reason and the `allow_unscanned`
size exception, based on the deployment's settings.
Before applying an exception to a registered object, Iki verifies the
size and hash by streaming the pinned bucket version.

## REST API

The API lives at `/api/v1` (ADR 0027), described by the OpenAPI document at
`/api/v1/openapi.json`. Today it covers you (`/me`), people and their org
roles, service accounts, teams, projects and project access, entities,
actions and their runs, and your notifications. Live updates come from `/api/v1/events` (see below).

Programs can use operations whose `security` includes `OAuth2`. Each entry
lists the scopes for one way to call it. Project access and roles still
apply. The document publishes authorization code and client credentials
flows. `SessionAuth` alone means the person must use Iki’s web app.
Operations marked `x-iki-internal` assemble pages for that app and may
change with it. Use the resource endpoints for integrations.

To retry a create or launch, send the same `Idempotency-Key` header with the
same request within 24 hours. Choose a fresh key for new work. Use 1 to 128
visible ASCII characters excluding commas. A replay returns the resource
as you can read it now, the original status and `Idempotent-Replayed: true`.
Wait and retry on `409 in_progress`. A different request with that key
gets `422 idempotency_key_reused`. MCP tools take `idempotency_key` alongside
their other arguments. Both SDKs supply a key automatically. See
[ADR 0414](../docs/adr/0414-a-retried-post-reads-the-resource-it-created.md).

OpenAPI's `info.version` gives the Iki release. A deprecated operation,
parameter or field has `deprecated: true`, `x-iki-deprecated-since` and
`x-iki-use` (the replacement). The form stays through the end of the first
LTS line carrying that notice ([ADR 0411](../docs/adr/0411-deprecated-interfaces-stay-through-an-lts-line.md)).
A deprecated operation sends `Deprecation` with its release date, `Link`
when it has a guide, and `Sunset` once the retaining line's support end
is known. The TypeScript SDK's `createIkiClient({ onDeprecated })` calls
the hook with the method, path template and those three headers.

- **Authentication:** an OAuth access token (`Authorization: Bearer ...`),
  or the browser session with the CSRF token (from the page's `csrf-token`
  meta tag) in `X-CSRFToken` for unsafe methods. A token can do what both
  its scopes and its user's roles allow; a missing scope answers 403 with
  code `insufficient_scope`. A token given only some projects takes no
  organization-wide action (ADR 0152): that answers 403 with code
  `token_limited_to_projects`.
- **Errors:** RFC 9457 problem details (`application/problem+json`) with a
  stable `code`, and the invalid fields in `errors`.
- **Lists:** `?limit=` (1–100, default 50) and `?cursor=` from the previous
  page's `next_cursor`.
- **Rate limits:** per caller, reported in the `RateLimit` and
  `RateLimit-Policy` headers. Over the limit Iki answers 429 with `Retry-After`.
  One MCP request counts once, including the API calls its tool makes. An
  internal refusal with a retry delay gives the seconds in the tool text
  and in `_meta["org.ikisci/problem"].retry_after`.
- **Authorization:** the same rules as the web pages. Changes made with a
  token are audited with `via=api` and the OAuth client's name. The web app
  calls the API with the browser's session, and its changes are audited with
  `via=web`.

### Service accounts in scripts

Set `IKI_ISSUER` to the deployment origin and supply `IKI_CLIENT_ID` and
`IKI_CLIENT_SECRET` from a secret store. Python's `iki.Client()` and
TypeScript's `createIkiClient()` in a server program use these credentials
to obtain and renew tokens in memory. In TypeScript you can also pass
`{ issuer, clientId, clientSecret, scopes: ["read"] }` to request read
access. Keep secrets out of browser code. Use `unwrap` to raise an
`ApiError` whose `retryAfter` gives the delay in seconds if Iki sent one.
In Python the same field is `retry_after`.

### Filters and record references

Look up a project with `GET /projects?slug=kinase-atlas` and use its UUID
in paths and the `project` filter. Teams also support `?slug=`. A request
body can name a record by ID or HRID. If an HRID names several readable
records and the project cannot distinguish them, `409 choose_project`
lists the choices. Send the intended record's ID. For assignments, key
`expected_revisions` by the exact record IDs you read.

To order by descending priority and break ties by name, send
`"sort": ["-priority", "name"]` in a search body or MCP search. For the
CSV download use `?sort=-priority&sort=name`. Up to four fields take part.
The file and cost filters `from` and `to` include both dates. For example,
`GET /compute/costs?from=2026-03-14&to=2026-03-14` covers one UTC day.
Send money as decimal strings such as `"12.50"`. Prices, costs and budgets
use the same representation, including fractions of a cent.

### Entities

Every plugin's types share one API (ADR 0035):

- `GET /entity-types` and `GET /entity-types/{name}` give the installed
  `schema_version`, fields and `values_schema`. The schema’s top-level
  `required` lists fields for a create. For a partial edit, validate only
  the fields you send. Writable quantities accept a number in the field’s
  unit or an object such as `{"value": 310.15, "unit": "K"}`. Iki checks
  the unit and bounds, and returns the number in the field’s unit.
- `/entities` lists, creates and changes entities, addressed by ID or HRID
  (`/entities/DNA-000042`). Lists filter by `type` (with its subtypes),
  `project` and `archived`.
- Reads carry the entity's revision as the `ETag`. `PATCH` must send it back
  as `If-Match`. A change made since answers 412 (`stale`), and a missing
  `If-Match` answers 428, so nobody overwrites someone else's change.
- Quantities are numbers in the field's unit, or a value with any unit that
  converts, such as `{"value": 310.15, "unit": "K"}`.
- File fields take a file's ID (see [Files](#files)). The file must be one
  you can read, of a media type the field allows (`image/*` allows any
  image), and no larger than its `max_size`.
- `/entities/{ref}/revisions`, `…/revisions/{number}`, `…/provenance` and
  `…/projects` give the history: who changed what, how, when and why.
- Reading takes a role in any of the entity's projects. Changing it takes
  Editor in its owner project. Entities you can't read answer 404.

### Actions and runs

Plugins' actions run on entities (ADR 0042):

- `GET /actions` lists the installed actions: inputs, params, effects, tier,
  and whether this deployment can run each one (`available`, with
  `unavailable_reason`). An action can run when its environment is bound to
  compute templates on its tier in the deployment's `compute.yaml`.
- `POST /actions/{name}/runs` queues a run in a project, with its inputs
  (entity IDs) and params. Everything is checked before it's queued: your
  role for the tier (Editor for client and backend, Runner for container and
  vm), every input is an entity you can read, of the right type and not
  archived, entities it updates are ones you can edit, and every param
  fits. Defaults are filled in.
- `GET /runs` and `GET /runs/{ref}` (ID or `RUN-000123`) show runs to
  whoever can read their project: who ran what, on which revisions, with
  which params, and how it ended.
- `POST /runs/{ref}/cancel` cancels a queued run at once, or asks a running
  one's worker to stop. Whoever may run its tier in the project may cancel it.

### Workers

Workers run the jobs and pull them from the server over HTTPS (ADR 0043).
Nothing connects to a worker. A Compute admin manages them under
`/api/v1/compute`:

- `POST /compute/registration-tokens` makes a self-hosted registration
  token (`iki_wreg_…`), optionally with an expiry. Its value is shown once.
  It names the `teams` whose runs its machines take, perhaps narrowed to
  some of their `projects`, and their `labels` (ADR 0112). A machine
  registers with it once, with `iki-worker register`, and waits for a
  Compute admin other than the token's maker to approve it (ADR 0401). The
  operator makes the backend, container and VM tiers' tokens with
  `iki-server create_registration_token`. Supplying `tier` to this API
  gives 422.
- `POST /compute/registration-tokens/{id}/revoke` stops new registrations.
  Workers that already registered keep working, unless you pass
  `{"workers": true}` for a token that leaked.
- `GET /compute/workers` lists workers as online, offline or revoked, with
  the jobs each holds, and a self-hosted worker's labels, teams, projects
  and the runs it's running. `PATCH /compute/workers/{id}` changes a
  self-hosted worker's labels, teams and projects; narrowing them
  interrupts its jobs it no longer covers. `POST /compute/workers/{id}/revoke`
  ends a worker's token at once. Its jobs are interrupted and retried
  elsewhere. Each change is audited.
- `/compute/quotas` limits runs for the organization, a team or a project,
  on one tier or all of them (ADR 0045). `max_running` caps jobs running at
  once (0 pauses the scope). `max_queued` caps runs waiting to start;
  launching more is refused. A queued run held back by a quota says why in
  `waiting`.

`iki-worker` uses version 2 of the worker protocol, `/worker/v2`, with its
OpenAPI document at `/worker/v2/openapi.json` (ADR 0441):

1. `POST /register` with the registration token returns the worker's own
   token (`iki_wkr_…`).
2. `POST /lease?wait=30` waits for a job that fits the worker's capacity and
   returns its run input (`run-input/v1`), or 204 if none arrives.
3. While it holds jobs, one `POST /heartbeat` every 20 seconds renews all
   their leases, each with its state, and answers for each: renewed (and
   whether its run was cancelled), `stale`, or `refused`. One
   `POST /watch?wait=25` for all of them answers the moment any run is
   cancelled. A worker holding one job sends the same two as a Slurm
   cluster's worker holding 1,000. A lease that isn't renewed within 60
   seconds is ended, and the job retried.
4. It sends `progress`, and `logs` in ordered chunks with byte offsets; each
   job keeps up to 16 MiB of log.
5. `POST /jobs/{id}/uploads` starts uploading a result file, for the run's
   launcher in the run's project. The worker PUTs its parts, then calls
   `complete` until the upload is `ready`, and cites its file ID in
   `output.json`.
6. `fail` ends an attempt with no results. Attempts lost to `worker_lost` or
   `interrupted` are retried by default; failures in the command itself are
   not.

Every report carries the lease token from the job. A report with a stale
token answers 409 `stale_lease` (a heartbeat lists the job as `stale`), and
the worker drops that job. So does a self-hosted worker's report on a job in
a project it no longer covers.

A worker that speaks another version of the protocol gets 409 for whatever
it asks: `worker_outdated` if it's older, with the release to update to,
and `server_outdated` if it's newer. It stops when it signs in, saying so,
before it leases anything.

### Results

The worker sends the command's `output.json` with `POST /jobs/{id}/complete`
(ADR 0044). Iki checks it against what the action declares: which inputs it
updates and which fields, which types it creates and how many, and what each
new entity was made from. It then writes all of it in one transaction, as
the person who launched the run, or writes none of it.

- `GET /runs/{ref}` lists the entities a run created or updated (`effects`),
  with its `metrics` and `messages`. A failed run's `error.errors` points at
  each problem in its output.
- Revisions a run made have `via: "run"` and name the run, so
  `GET /entities/{ref}/provenance` shows which run set each value.
- `GET /entities/{ref}/upstream` lists what an entity was derived from, and
  `GET /entities/{ref}/downstream` what was derived from it (ADR 0123): through
  references, runs (at the revisions they read) and the files runs read,
  nearest first, each with the path that reached it.

Results that don't fit what the action declares end the run `failed`
(`invalid_output`), or `rejected` (`schema_changed`) if the plugin was
upgraded while it ran. If the launcher lost access, or an entity or the
project was archived meanwhile, the run ends `rejected`. The output is kept
either way.

## The graph

`iki_graph_edge` holds what depends on what (ADR 0123): `reference` (a ref
field names it), `run` (a run made or updated it from an input), `file` (a
run made it from a file an entity held, or a run wrote) and `entity` (a
project's record and its registry entry, both ways). Triggers keep it,
whatever writes: `iki_graph`'s migration puts them on runs' lineage and
effects and on records' entries, and `sync_plugins` on every plugin table
holding references, filling in what's there. The app's role can only read
it.

- `GET /entities/{ref}/upstream` and `…/downstream` walk it, as far as the
  caller can read, up to `depth` (10; at most 30), along `edges` of the kinds
  given, with results narrowed by `type` and `archived`. Upstream, trails
  into entities they can't read are counted in `hidden`, never named.
- `…/upstream.csv` and `…/downstream.csv` download everything at once (at
  most 100,000), each row with its path as text.
- `GET /entities/{ref}/graph?up=3&down=3` is a few steps each way, with the
  edges between, to draw.
- Search takes `upstream` and `downstream` as fields, with any other
  condition: `downstream` `of` `TUB-000001`, or of
  `{"entity": …, "depth": …, "edges": […]}`; `is_set` for anything that
  way. Each walk runs within search's time limit.
- A trigger's `related` gives its action's other inputs what's that way of
  the entity that fired it, in its project, as the Admin who turned it on
  reads it: all of it, or the firing fails (`too_many`, `too_slow`) or skips
  (`nothing_related`) and says why. Each firing keeps how many each input
  got.

## Web app

Home, notifications and the project pages are the React app in `web/app` (ADR 0029). The
server answers their addresses with one page that loads the built app from
`static/app/` and carries the CSRF token; the app reads everything from
`/api/v1`. Build it with `make web` (the image builds it in its own stage).
Without a build, those pages answer 503 and say so. Sign-in, setup, consent,
teams, people, settings and the audit log are server-rendered.

## Background tasks

Work done outside requests, such as sending email, runs as Django tasks
(`django.tasks`) on a queue in Postgres (ADR 0030). Code enqueues a task in
the same transaction as the change it belongs to, so a rolled-back change
never runs its tasks. `iki-server tasks` runs them: the chart deploys it as
the `iki-tasks` Deployment, and more replicas share the queue.

- Runners wake at once on `NOTIFY` and poll every few seconds as well.
- Each attempt holds a lease that the runner renews. When a runner dies, the
  lease runs out and another runner retries the attempt, so tasks must be
  idempotent.
- A task that can run for more than about a minute is declared
  `@task(long=True)`, or with a function of its arguments that says so from the
  size of its input. At most half of a runner's threads, but at least one, take
  long tasks, so the others stay free for short ones. A runner with one thread
  runs everything, in order: give it two or more for short tasks to start while
  a long one runs.
- Failing tasks retry with exponential backoff, up to their `max_attempts`.
- `iki-server maintain` deletes successful tasks after 7 days and failed
  ones after 30.

## Notifications and email

People are told in Iki when something concerns them: being added to a
project or team, a role change, (for Org Admins) an app awaiting
approval, or work assigned to them (ADR 0122). Nobody is told about their
own actions. The bell in the header counts unread notifications, and
`/notifications/` lists them.

A type also declares its own (ADR 0129): when a state or field changes,
its records tell the people their fields name, holders of a lab role in
their project, their creator or their watchers. Each person is told only
while they can read the record; a change an agent, a run or a trigger made
for someone tells them too, naming who did it ("Ada Lovelace, through
Claude Code"). Many at once fold into one notification about all of them,
and its email waits `IKI_NOTIFICATION_BATCH_SECONDS` (120) for others to
join it. Emails about records carry no values: what happened, and a link.
Each one sent is audited (`notification.sent`), naming who was told and who
wasn't, and why.

Each person chooses, per kind, in Iki and by email, in Iki only, or (for a
type's notification its plugin doesn't require) off, everywhere at
Account → Notifications, or in one project from its page. A record's page
lets them watch it, to hear what its type tells watchers, or mute it.

Email is off until `IKI_EMAIL_URL` is set. Encryption is required:
STARTTLS (`smtp+tls://`) or TLS from the start (`smtp+ssl://`), with the
server's certificate verified. Org Admins can send a test email at
Admin → Email, and can choose to leave the details out of emails, so
they only say there's something new in Iki. Emails are marked as automatic
(`Auto-Submitted`), so out-of-office replies stay quiet.

## Files

Files live in object storage (ADR 0036). Iki keeps each content once, under
its SHA-256, and checks every upload against the hash its sender declared.

1. `POST /api/v1/uploads` with the file's project, name, media type, size and
   SHA-256. The answer lists its parts (64 MiB each, or more for very large
   files), each with a URL signed for an hour.
2. `PUT` each part's bytes to its URL, in any order or in parallel.
   `POST /api/v1/uploads/{id}/parts` signs them again if the URLs expire.
3. `POST /api/v1/uploads/{id}/complete`. The upload is `checking` while Iki
   reads the bytes back, then `ready` with its `file`, or `failed` if they
   don't match. `upload.finished` arrives on `/api/v1/events`.

- `GET /api/v1/files/{id}` describes a file. `…/content` redirects to a URL
  that downloads it, signed for five minutes. Whoever can read the project a
  file was added to can read it, and so can whoever can read an entity that
  refers to it, at any revision.
- Uploads left unfinished for a day are cancelled by `iki-server maintain`.

Files already in a lab's own bucket can be **registered in place** instead
of uploaded. Administrators approve the locations, and name the teams and
projects each one serves by their slugs (`IKI_FILES_REGISTER_LOCATIONS`, such
as `[{"uri": "s3://lab-data/runs/", "teams": ["chemistry"], "projects":
["kinase-atlas"]}]`, ADR 0401). A location serves the projects it lists and
every project of the teams it lists, but a team some of whose projects it
lists gets only those. A project registers files only from a location that
serves it, and Iki's own files bucket is never a location. Each bucket must
keep versions. `POST /api/v1/registrations` with the project and
the object's `s3://` URI (and, optionally, a `version`) pins that version.
Iki then reads it once to learn its SHA-256, and the registration becomes
`ready` with its `file`. `registration.finished` arrives on
`/api/v1/events`. Objects stored before their bucket kept versions are
refused, since they could still be overwritten. Copying one onto itself
gives it a version. Give the pods' IAM role `s3:GetObject`,
`s3:GetObjectVersion`, `s3:GetBucketVersioning`, `s3:GetBucketLocation` and
`s3:ListBucket` on those locations. `GET /api/v1/registrations/locations`
lists those that serve a project you can see.

- On AWS, give the pods' service account an IAM role with `s3:GetObject`,
  `s3:PutObject`, `s3:DeleteObject`, `s3:ListMultipartUploadParts` and
  `s3:AbortMultipartUpload` on the keys under the prefix, and `s3:ListBucket`
  on the bucket for that prefix. Without `s3:ListBucket`, S3 answers 403
  rather than 404 for a missing object. Turn on versioning and default
  encryption. Browsers send parts straight to the bucket, so it needs a CORS
  rule allowing `PUT` from Iki's public URL. `iki-server setup_storage` adds
  that rule, and lifecycle rules that clear abandoned uploads; `--check`
  only reports what's missing, for buckets managed elsewhere (OpenTofu, for
  example).
- On Google Cloud, set `IKI_FILES_BACKEND=gcs` (ADR 0109): Iki speaks Cloud
  Storage's own APIs, with the pods' Google service account by Workload
  Identity and no key, records files as `gs://bucket/key`, and pins versions
  by their generation. It signs URLs through IAM's `signBlob`, so the
  service account needs `iam.serviceAccounts.signBlob` on itself, and
  `storage.objects.create`, `get`, `list` and `delete` and
  `storage.multipartUploads.create`, `abort` and `listParts` under the
  prefix. Uploads in parts are Cloud Storage's XML API multipart uploads, so
  clients send parts as they do to S3. The bucket should keep versions and
  encrypt with a customer-managed key of its own (`setup_storage` checks
  both, and sets CORS and lifecycle rules as on S3). Registered locations
  are `gs://`, and need `storage.buckets.get`, `storage.objects.get` and
  `storage.objects.list`.

### Instrument files: upload or register

An instrument's PC sends its exports with a service account's credential that
is an Editor in the facility's project only. The
[instrument intake example](../examples/plugins/instrument_intake/README.md)
is a lab template for this: an uploader for the PC, a record type, an import
action and an `event: created` trigger.

- **Upload** files up to about a gigabyte, such as qPCR, plate reader and most
  chromatography exports. Iki keeps them in its own bucket. A lab doesn't need
  a bucket of its own.
- **Register** large files, such as sequencer runs, imaging stacks and mass
  spectrometry raw files, and files the facility must keep in its own bucket
  under its own retention rules. The PC writes the file to the facility's
  versioned bucket, under a location the deployment approved, and registers
  it there. Iki reads the file once to hash and scan it, and never copies it.
  Write each file under a key that is its own, such as its SHA-256, so
  nothing is ever written over it.

Either way, the file can be used only once its scan finds it clean. Iki
refuses a record that holds a file still being scanned or held, so the
uploader makes the run's record after the scan. The record's trigger then
runs the import, and the worker gets the file. The record keeps the file's
SHA-256 in a `unique` field, so sending the same export again finds the
record instead of making a second one.

## Webhooks

Webhooks tell other systems, such as an ELN or LIMS, when something changes
(ADR 0031). Project Admins add them under a project's Automation tab, and Org
Admins add organization-wide ones at Admin → Webhooks. The API is under
`/api/v1/projects/{id}/webhooks` and `/api/v1/webhooks`; tokens need the
`webhooks` scope.

- Messages follow [Standard Webhooks](https://www.standardwebhooks.com/):
  verify the `webhook-signature` header with the secret shown when the
  webhook is added, using the standard's library for your language.
- Each signed body has `type`, `timestamp`, `payload_version` and `data`.
  Delivery is at least once. Deduplicate on `webhook-id`. Retries and
  redeliveries keep the message ID and original payload version.
- `GET /api/v1/webhook-payload-versions` lists supported versions, oldest
  first. Each entry names its first Iki release, summarises the contract
  and lists changes since the preceding version. Documentation links,
  deprecation dates and sunset dates appear when available.
- `GET /api/v1/webhook-events` lists the events for each scope. Pass the
  subscription's `payload_version` as a query parameter to see the schemas
  it receives. The default is the latest version. Follow each `schema_ref`
  in `/api/v1/openapi.json` to its data schema. The document's `webhooks`
  section describes the full messages, including `ping`.
- New subscriptions default to the latest version (currently 1). Compare
  `payload_version` with `latest_payload_version` on the subscription.
  When your receiver is ready, PATCH `/api/v1/webhooks/{id}` with any newer
  supported integer `payload_version`. This choice is one way. Repeating
  the same version is safe. Upgrades keep your selection. Accept extra
  fields within a version. ADRs 0031 and 0394 define the overlap period.
- Notifications identify changes by ID, event kind and changed field names.
  Attribution uses the actor's ID, recorded name and agent where disclosed.
  Reasons, descriptions, email and record values stay in Iki. Use the
  receiver's own token for details. Iki checks access on each request.

| Detail                                                 | Request under `/api/v1`                                                                                                                                         |
| ------------------------------------------------------ | --------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| Record revision                                        | `GET /entities/{ref}/revisions/{number}` using `data.entity.id` and `data.revision.number`                                                                      |
| Registry revision, including curation and supersession | `GET /entries/{ref}/revisions/{number}` using `data.entry.id` and `data.revision.number`. The reason is visible when Iki discloses the revision to that reader. |
| Storage movement                                       | Find `data.location_event` among the IDs in `GET /entities/{ref}/location/events` using `data.entity.id`.                                                       |
| Bundle import                                          | `GET /imports/{id}` using `data.import`                                                                                                                         |
| Person                                                 | `GET /users/{user_id}` using `data.actor.id`                                                                                                                    |

- Task runners send them, retrying failures over about a day. Each
  webhook's delivery log keeps 30 days, and a webhook failing for 5 days is
  turned off and its managers told.
- Iki sends only to public addresses over HTTPS, without following
  redirects. For receivers inside your network, list their networks in
  `IKI_WEBHOOK_ALLOWED_NETWORKS`, and add your CA with `IKI_WEBHOOK_CA_FILE`
  if it's private. The chart lets only task runners reach receivers
  (`networkPolicy.egress.webhooks`).
- Org Admins see every project's webhooks (the host, not the address), can
  turn any of them off, and choose whether project Admins may add them.

### Run and workflow events

Subscribe on the project. Each action run sends `run.ended` when it
finishes, including each step run in a workflow. The workflow itself
sends `workflow.ended`. A worker retry keeps the run open.

| Event            | Reference in `data`                          | `data.status`                                                           | Read with the receiver's token    |
| ---------------- | -------------------------------------------- | ----------------------------------------------------------------------- | --------------------------------- |
| `run.ended`      | `run` with `id`, `hrid`, `action`            | `succeeded`, `failed`, `cancelled`, `timed_out`, `rejected`, `declined` | `GET /api/v1/runs/{ref}`          |
| `workflow.ended` | `workflow_run` with `id`, `hrid`, `workflow` | `succeeded`, `failed`, `cancelled`                                      | `GET /api/v1/workflow-runs/{ref}` |

Both include `data.project.id`, `data.actor`, `data.agent` and
`data.error_code` (null when there is no code). Use the ID or HRID as
`ref` to read inputs, results and error messages. For example, a run
that ends successfully can send the following message.

```json
{
  "type": "run.ended",
  "timestamp": "2026-12-27T17:04:00+00:00",
  "payload_version": 1,
  "data": {
    "project": { "id": "01900000-0000-7000-8000-000000000001" },
    "run": {
      "id": "01900000-0000-7000-8000-000000000002",
      "hrid": "RUN-000045",
      "action": "iki/protein.compute_properties"
    },
    "status": "succeeded",
    "error_code": null,
    "actor": null,
    "agent": null
  }
}
```

For a private export, poll `GET /api/v1/entity-exports/{id}` or
`GET /api/v1/inspection-exports/{id}` as the requester until its
`state` is `ready`, `failed` or `expired`.

## Live updates

`GET /api/v1/events` is a Server-Sent Events stream: the browser session or
a token with the `read` scope. Events say _that_ something changed, with
ids and counts (`ready`, `notification`, `notifications_read`, `resync`),
never content. Each event is checked against the caller's access before
it's sent, and the session or token is checked again every 20 seconds:
when it has ended, the stream sends `signed_out` and closes. Streams last
at most 30 minutes, and clients reconnect. Holding a stream open doesn't
count as activity for the session's idle timeout.

Behind a proxy, turn off response buffering for that path (Iki sends
`X-Accel-Buffering: no` for nginx) and allow idle reads of at least a
minute.

## Health checks

- `GET /healthz/live`: the process is serving. Checks nothing else.
- `GET /healthz/ready`: Postgres answers, all migrations are applied, and the
  database role is least-privileged (see Database roles).

Both return JSON naming each check and `ok`/`fail`, never error details.

## Audit log

Every change, sign-in and setup step is recorded as an audit event in the same
transaction as the change (ADR 0025). Auditors read them at `/admin/audit/`. Each
event is also written to the `iki.audit` log stream once it commits, so a
SIEM fed from the logs keeps its own copy. Nobody, the table's owner
included, can update or delete events.

Events made by an agent name it beside the person. The log filters by an
app's client ID, and by one person's grant to it: everything it did with that
grant. People see what each of their grants did under **Account → Apps**.

## Observability

- Logs are JSON lines on stdout, one per request plus application events.
  Each line has `trace_id`/`span_id` and a `request_id`, which is also returned
  in the `X-Request-ID` header. Query strings are never logged.
- Traces and metrics go to an OTLP/HTTP collector, configured with the standard
  `OTEL_*` variables. Requests and SQL queries are instrumented. Health
  probes are not traced.

## Tests

`uv run pytest` starts a throwaway Postgres container (Docker required), unless
`IKI_TEST_DATABASE_URL` points at an existing server, as it does in CI.

`make check` and CI run the tests in parallel (`-n auto --dist worksteal`): a
worker for each CPU, each taking a run of a file's tests, and idle workers take
over what's left. The workers share one Postgres and one object store, which
the first process starts. Each worker has a test database and a bucket of its
own (`S3_BUCKET`), and each test its own object keys. So a test must not
change what the whole Postgres server shares: name a role after the worker
(`PYTEST_XDIST_WORKER`), and filter `pg_stat_activity` by
`datname = current_database()`. Nor may a test rely on another running before
it. `make check-python PYTEST_PARALLEL=` runs them one at a time.

The browser tests (`tests/test_browser.py`) run Chromium, Firefox and WebKit
against the real server, with axe and the production CSP. They need the built
web app (`make web`) and the browsers (`uv run playwright install`). Without
them they skip, except in CI, where they fail. `-m "not built_web_app"` leaves
them out.

### Reviewing held files

A file's `scan` in the REST API includes `state`, `usable`, `decision_id`,
the scanner and signature version, time, reason and release status. Use
`usable` to decide whether to enable a content action. An infected file can
have an audited release, and a deployment may allow an oversize file while
its state stays `not_scanned`. Content endpoints return HTTP 409 with
`file_scanning`, `file_quarantined` or `file_not_scanned` when held.
Poll a scanning upload or registration at its original URL. Its status and
history include `file.scan` only while the caller can read the resulting file.

An Org Admin assigns the **Quarantine Admin** organization role to the
person responsible for investigating detections. They review held files in
**Admin → Security → Quarantine**, or page through `GET /api/v1/quarantine-decisions`:
what's held, or with `released=true` what was released, narrowed by
`state` (`infected` or `not_scanned`) and `q` (part of a file name, or the
start of a SHA-256). Each entry lists the files that share the bytes, their
projects and who added them; `GET /api/v1/quarantine-decisions/{decision_id}` lists
every one. To release a false positive, send
`POST /api/v1/quarantine-decisions/{decision_id}/release` with a JSON body such as
`{"reason":"Vendor confirmed a false detection in review LAB-274."}`.
Only an entry with `releasable` can be: an incomplete inspection found
nothing to call false, and stays held.
A bearer token for this action needs the admin scope as well as the role.
The finding and the release are retained separately. The release applies
to every file that shares this blob. Ordinary project access still governs
who can download it.

After upgrading, the maintenance CronJob queues outstanding files and retained
worker uploads for inspection. Lower-priority tasks continue the backfill in
batches while new uploads take precedence. They are held until a decision is
available. To start a batch immediately, run `iki-server maintain` with the
deployment's settings. Monitor the task runner and clamd readiness for
outages. Once the scanner is available the retry path uses the retained
object, so users can keep polling the same upload or registration. Changes to
the size policy apply to future decisions. Existing decisions keep the policy
recorded at inspection time.

A run that reads a file still waiting for its scan, such as a record's file
from before the upgrade, is queued and waits (ADR 0234). That holds however
it was started: by a person, a trigger, a schedule or a workflow step. No
worker takes it and no machine starts for it until the scan finds the file
usable; then it starts by itself. If the file is quarantined or can't be
scanned completely, the run fails with `file_quarantined` or
`file_not_scanned` and says which file. Through a scanner outage it keeps
waiting. The run's `waiting_for_scan` names the files, each attempt's
`scan_wait` says when it waited, and the audit log records
`run.waiting_for_scan` and `run.scan_wait_ended` with the decisions that
ended the wait.
