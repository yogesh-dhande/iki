# Automate Iki with a service account

This guide builds a small protein pipeline from five Python programs in
[`examples/automate_iki`](../../examples/automate_iki). The programs search a
project's proteins, register new ones with safe retries, run a calculation
on each, follow a run as it happens, and check signed webhook deliveries.
Iki's test suite runs each program, so the commands here work as written.

You need:

- Python 3.12 or later, and the Python SDK: `pip install ikisci`. The SDK
  installs `httpx2`, which [`stream.py`](../../examples/automate_iki/stream.py)
  also uses.
- A deployment with the `iki/protein` plugin installed, and a project the
  pipeline may write to. This guide calls it `kinase-atlas`.
- A worker for backend actions, which runs `iki/protein.compute_properties`.
- A copy of the five programs. Run each one from that folder.

## 1. Sign in as a service account

A pipeline signs in as a service account, so its work isn't recorded as any
one person's. An Org Admin creates the account under **People → Service
accounts** and creates a credential on its page. Grant the credential the
`read`, `write` and `run` scopes and nothing more. Iki shows the secret
once. Keep it in your secret store. A project Admin then adds the account
to `kinase-atlas` with the Editor role, using its address under
`service-accounts.iki.invalid`. Add it only to the projects the pipeline
needs.

Set three variables in the environment the programs run in, and leave
`IKI_TOKEN` unset:

```sh
export IKI_ISSUER=https://iki.example.com
export IKI_CLIENT_ID=...       # from your secret store
export IKI_CLIENT_SECRET=...   # from your secret store
```

Each program asks for only the scopes it needs, with
`iki.Client(scopes=[...])`. The token carries the scopes you ask for, which
must be among the credential's, and the account's project roles still limit
what it can do. The SDK fetches the token on the first call and renews it
before it expires.

A project's slug, such as `kinase-atlas`, is a name for looking it up. The
SDK's methods accept a slug and look up the project for you. A request body
you write yourself needs the project's UUID. Find it with
`GET /api/v1/projects?slug=kinase-atlas`, or with
`iki.projects.get("kinase-atlas")["id"]`.

## 2. Search every page of results

[`proteins.py`](../../examples/automate_iki/proteins.py) searches a project's
proteins for text and prints each match's HRID and revision. It asks for the
`read` scope only.

```sh
python proteins.py kinase-atlas kinase --limit 1
```

```text
PRT-000012 2
PRT-000013 2
```

If the project has no proteins with "kinase" in them yet, register two in
the next step and come back.

`--limit` sets the page size, not the number of results. With `--limit 1`
the SDK reads one protein per request and asks for the next page with the
cursor from the last one, until there are no more. Keep the default of 50
for real work. Stop the loop early to leave the remaining pages unread.

For the first match, the program also reads the record's electronic
signatures with `verify=True`, which checks each one again now. The report
has two lists:

- `signatures`: each signature's manifestation (who signed, when and what
  it means), with `verification.valid`.
- `missing`: signatures that a state change on the record refers to but
  that aren't in the database. An empty list is what you expect. Anything
  here needs a person to look into it.

A token can check signatures but can't sign. Only a person signing in again
in the web app signs.

## 3. Register proteins and retry safely

[`register.py`](../../examples/automate_iki/register.py) registers a protein
by its sequence and then gives it a name. It asks for `read` and `write`.
It takes the project's UUID, because it writes the request body itself, then
a submission key, the sequence and the name:

```sh
python register.py 018fcb15-74a7-7197-b8aa-901c239d3f27 plate-7 MKVLEICLK 'ABL1 kinase'
python register.py 018fcb15-74a7-7197-b8aa-901c239d3f27 plate-8 MKWVTFISL 'ABL2 kinase'
```

Each prints the new record's HRID, such as `PRT-000012`. Use your project's
UUID in place of the one shown.

### Submission keys

The program sends its key as the `Idempotency-Key` header of
`POST /entities`. Choose one key per submission, such as the plate it came
from. Iki keeps the result under that key for 24 hours, for the service
account that sent it. If a request fails or you can't tell whether it
arrived, send the same key with the same body again. Iki returns the record
it made the first time, with `Idempotent-Replayed: true`, and makes no
second one.
Running `register.py` again with the same arguments prints the same HRID.

- **409 `in_progress`:** the first request with this key is still running.
  The SDK waits and sends it again, as below.
- **422 `idempotency_key_reused`:** the key was used with a different body.
  The program stops. Use a new key for a new submission.

A protein is identified by its sequence. Registering a sequence the project
already has returns its existing record, whatever the key. That's why the
second protein above has its own key and its own sequence.

### What the SDK retries for you

On HTTP 429, the SDK waits for the number of seconds in `Retry-After` and
sends the request again with the same body and `Idempotency-Key`. For GET,
HEAD and a submission with its key, it does the same on HTTP 502, 503 or
504 or a failed connection. A submission with its key also waits on
`in_progress`. Without `Retry-After`, it waits 1, 2, 4 and then 8 seconds.
It waits at most four times, and never longer than a minute at a time.
After that, or when `Retry-After` asks for more than a minute, it raises
the error. The error's `idempotency_key` is the key it was sent with.
`register.py` tells you when to try again with the same key.

A change without a key, such as setting the name below, is sent once. Any
other refusal, including every other 409, is raised the first time.

### Change a record you read

Next, the program sets the protein's name, and only if the name is blank.
It reads the record, then sends its revision with the change. The SDK sends
the revision as `If-Match`. If someone changed the record since, Iki
answers 412 and changes nothing, and the SDK raises `iki.Stale`. The program
then reads the record again:

- If the name now matches, someone already made the change, and it stops.
- If the name is still blank, the other change was to another field. It
  sends the name again with the new revision.
- If someone set a different name, it stops and leaves the name for a person
  to check.

If the second try is refused too, the program stops with the error.

A protein that already has a different name is never overwritten.

## 4. Run a calculation on each protein

[`batch.py`](../../examples/automate_iki/batch.py) starts one
`iki/protein.compute_properties` run for each protein, as one batch. It
asks for `read`, `write` and `run`. Running needs `run`. The action also
writes calculated fields, such as molecular weight, to each protein, and
that needs `write`. Pass the HRIDs that `register.py` printed:

```sh
python batch.py kinase-atlas PRT-000012 PRT-000013
```

```text
RUN-000045 succeeded
RUN-000046 succeeded
```

The batch starts all of the runs or none. If one protein can't run, nothing
starts and the error says which. A run identical to an earlier one reuses
that run's results.

`client.runs.wait` follows the batch with `GET /runs?batch=`, reading up to
100 runs a page, rather than reading each run on its own. It returns the
runs in the order you gave, and the program prints each one's status. A run
that doesn't succeed raises `iki.RunFailed`. After an hour the wait raises
`iki.TimedOut`, and the runs go on.

## 5. Follow a run as it happens

[`stream.py`](../../examples/automate_iki/stream.py) follows one run
through its live-update stream, `GET /api/v1/runs/{ref}/events`, and prints
its status at each event. It uses the same three variables as the other
programs, and asks for a token with only the `read` scope:

```sh
python stream.py RUN-000045
```

```text
RUN-000045 running
RUN-000045 succeeded
```

The SDK's client renews its own token, but this program makes its requests
with `httpx2` and gets tokens with the SDK's `iki.auth.client_grant`. Before
each request it checks the token, and gets a new one when it's close to
expiring.

A stream says that something changed, not what changed. The program
subscribes first and reads the run with `GET /runs/{ref}` whenever one of
these arrives:

- `ready`: the stream is open. Read now. Nothing after this is missed.
- `run`: the run's status, an attempt or its progress changed.
- `resync`: events may have been lost. Read again.

It stops once the run has ended. Iki checks the token again at least every
20 seconds. When it's no longer valid, for example because it expired, the
stream sends `signed_out` and closes. The program then drops the token and
gets a new one before it reconnects. A 401 from Iki does the
same. Each stream also closes after at most 30 minutes.

When a stream closes or the connection drops, the program waits 1, 2, 4 and
then 8 seconds between attempts, opens a new stream, and reads the run again
on its `ready`. After five streams it stops and asks you to check the run.

Six streams follow different things. Each starts with `ready` and sends
`resync`:

| Stream                                      | Sends                                                                         |
| ------------------------------------------- | ----------------------------------------------------------------------------- |
| `GET /api/v1/events`                        | `notification`, `notifications_read`, `work` and `notebook_amendment` for you |
| `GET /api/v1/entities/{ref}/comment-events` | `comments` when a record's discussion changes                                 |
| `GET /api/v1/runs/{ref}/events`             | `run`, and `log` when an attempt's log grows                                  |
| `GET /api/v1/batches/{ref}/events`          | `run`, with the run's ID, when one of the batch's runs changes status         |
| `GET /api/v1/workflow-runs/{ref}/events`    | `workflow` when the workflow run or one of its steps changes                  |
| `GET /api/v1/compute/setups/{ref}/events`   | `setup` when an environment build changes, for Compute Admins                 |

The reference at `/api/v1/openapi.json` describes each one. Behind a proxy,
see [Live updates](../../server/README.md#live-updates) for the settings a
stream needs.

## 6. Verify webhook deliveries

A webhook tells another system when something ends, so it needn't poll. A
project Admin adds one on the project's Automation tab, or with
`POST /api/v1/projects/{project_id}/webhooks` and the `webhooks` scope, and
chooses its events. For this pipeline, choose `run.ended`, or
`workflow.ended` for workflows. The body names the run and how it ended.
Read its results with `GET /runs/{ref}`.

Iki shows the webhook's secret, which starts with `whsec_`, only when the
webhook is added. Keep it where your receiver can read it as
`IKI_WEBHOOK_SECRET`.

Exports send no webhook. Whoever started an export polls
`GET /api/v1/entity-exports/{id}` or `GET /api/v1/inspection-exports/{id}`
until its `state` is `ready`, `failed` or `expired`.

[`webhook.py`](../../examples/automate_iki/webhook.py) checks one saved
delivery. Give it the request's headers as a JSON object in a file, and the
raw body on standard input, byte for byte as it arrived:

```sh
export IKI_WEBHOOK_SECRET=whsec_...
python webhook.py headers.json < body.bin
```

`headers.json` holds the three headers Iki signs with:

```json
{
  "webhook-id": "msg_6f0c2a9e4b1d4e7a9c3f5b2d8e1a7c40",
  "webhook-timestamp": "1767000000",
  "webhook-signature": "v1,K5oZfzN95Z9UVu1EsfQmfVNQhnkZ2pj9o9NDN/H/pI4="
}
```

The program prints the delivery's `webhook-id` and event type, or raises an
error. In your receiver, call its `verify` function on every request. It
checks:

- **The time.** `webhook-timestamp` is in Unix seconds. A delivery more than
  five minutes old, or five minutes ahead, is refused, so a recorded
  delivery can't be replayed later. Check a saved delivery within five
  minutes of receiving it.
- **The signature.** `webhook-signature` holds `v1,` and a base64
  HMAC-SHA256 of the ID, the timestamp and the body, keyed with the secret.
  Compute it over the raw bytes. Parsing and re-encoding the JSON changes
  them, and the check fails.
- **Rotation.** After you rotate the secret, Iki signs with both the new and
  the old secret for 24 hours, separated by a space. Either one passes, so
  move your receiver to the new secret within that day.

Answer with a 2xx status within 15 seconds. Iki treats anything else,
including a redirect, as a failure, and tries again over about 28 hours. The
webhook's managers can also send a delivery again. Every attempt and every
redelivery carries the same `webhook-id`, with a new timestamp and
signature. Record each `webhook-id` you've handled, and answer 2xx without
acting again when one repeats.

## Next steps

- The [Python SDK](../../sdk/python/README.md) covers files, imports,
  notifications and requests.
- The [TypeScript SDK](../../web/packages/sdk/README.md) uses the same
  credentials from a server program.
- The [CLI](../../cli/README.md) shares the service account variables.
- [Webhooks](../../server/README.md#webhooks) lists the events and their
  bodies.
