# ikisci: Iki's Python SDK

Work with [Iki](https://ikisci.org) from notebooks and scripts: search and read
entities, change them on the record, run actions and wait for them, and turn
what you find into pandas DataFrames.

The SDK version matches the Iki release in `info.version` at
`/api/v1/openapi.json`. It works with that server and later releases
through the end of the first LTS line that includes a deprecation of
an interface you use.

```sh
pip install 'ikisci[pandas]'    # or just ikisci, without DataFrames
```

```python
import iki

iki.login("https://iki.example.com")  # once: you enter a code in your browser

proteins = iki.entities.search("iki/protein.Protein", project="kinase-atlas")
table = proteins.to_pandas()  # one row per entity, a column per field
```

Everything you do is recorded in Iki as done by you, through the API, with this
SDK. Your organization's audit log and each entity's history show it.

A deprecated SDK method stays through the end of the first LTS line
that includes its deprecation. The SDK issues a `DeprecationWarning`
when an operation sends `Deprecation`. Run Python with `-Wd` to see these
warnings. The operation's `x-iki-use` in `/api/v1/openapi.json` names its
replacement.

## Signing in

`iki.login()` signs in with the device flow, as Iki's CLI does. It shows a code,
opens Iki in your browser (when it can), and you enter the code there. You sign
in to Iki with your organization's single sign-on, so the SDK never sees your
password. In Iki you choose what to allow:

- `read`: see projects and read their data
- `write`: create and change entities
- `run`: run actions

You can allow every project or only the ones you pick, and you can end the
sign-in at any time in Iki, under **Authorized apps**, or with `iki.logout()`.

The sign-in is kept in your system's keychain: macOS Keychain, Windows
Credential Manager, or the Secret Service on Linux. Where there's none, as on
many servers and clusters, it's kept in a file only you can read
(`~/.config/iki/credentials.json`). Access tokens last an hour and are renewed
as needed. A sign-in lasts 30 days, or as long as your deployment sets; then
`iki.NotSignedIn` asks you to run `iki.login()` again.

The CLI shares the sign-in. Use `iki login https://iki.example.com`,
`iki whoami` and `iki logout` from a terminal.

### Service accounts

For a pipeline, give the service account the project roles it needs. Set
`IKI_ISSUER` to the deployment origin, such as `https://iki.example.com`.
Supply `IKI_CLIENT_ID` and `IKI_CLIENT_SECRET` from your secret store.
`iki.Client()` fetches a token on the first call and renews it before expiry
and once on a 401. It keeps the credential and token in memory. If set,
`IKI_URL` must name the same origin and can supply the issuer.

The account's roles and the credential's scopes both apply. To request
fewer scopes, use `iki.Client(scopes=["read"])`. You can also pass
`issuer`, `client_id` and `client_secret` to the client directly. To rotate
a secret, create a second credential, switch jobs to it and revoke the
first. Revocation ends access for tokens issued with that credential.

[Automate Iki with a service account](../../docs/guides/automate-iki.md)
builds a pipeline step by step: searching every page, retrying writes,
running a batch, following a run and verifying webhook deliveries.

For a fixed bearer, set `IKI_URL` and `IKI_TOKEN`. The caller replaces
that token when it expires. Choose one kind of credential per process.

An AI agent using the SDK may say what model it is, with
`iki.Client(agent_model="claude-opus-5-5")` or `IKI_AGENT_MODEL`. What it
changes then records that, labelled as the agent's own word, next to you and
the app it signed in as.

Iki is reached only over HTTPS (plain HTTP works only on this machine), with
your system's trusted certificates, so it works behind corporate proxies that
inspect TLS.

## Entities

```python
# Search: a type (with its subtypes), a project (its slug or ID), text, conditions.
found = iki.entities.search(
    "iki/protein.Protein",
    project="kinase-atlas",
    q="kinase",
    where={
        "all": [
            {"field": "length", "op": "gte", "value": 300},
            {"field": "organism", "op": "eq", "value": "TAX-000001"},  # Homo sapiens
        ]
    },
    sort="-created_at",  # newest first
)
for protein in found:  # fetched a page at a time
    print(protein["hrid"], protein["values"]["name"])

# A notebook hit identifies the revision and can include matching text.
for hit in iki.entities.search(q="elution buffer"):
    for evidence in hit.get("notebook_matches", []):
        if excerpt := evidence.get("excerpt"):
            print(hit["hrid"], evidence["revision"], excerpt["match"])

found.first()  # the first, or None
found.to_pandas(limit=1000)  # a DataFrame, indexed by HRID

abl1 = iki.entities.get("PRT-000123")
# Look up a tube by its unique barcode in an Inventory project.
tube = iki.entities.lookup(
    "iki/inventory.Tube", "barcode", "TUBE-0042", project="kinase-atlas"
).first()

made = iki.entities.create(
    "iki/protein.Protein",
    {"name": "ABL1", "sequence": "MLEICLKLVG"},
    project="kinase-atlas",
    reason="From the paper's table 2",
)

# A change names the revision you read, sent as If-Match. If someone changed it
# since, iki.Stale is raised and nothing changes: read it again, then decide.
iki.entities.update(
    "PRT-000123", {"name": "ABL1 kinase"}, revision=abl1["revision"], reason="Full name"
)
iki.entities.archive("PRT-000123", revision=2, reason="Duplicate of PRT-000099")

# A state field is set on its own, to a state its lab roles may set:
# sample["values"]["status"], and sample["can"]["states"]["status"] with why not.
sample = iki.entities.get("SAM-000012")
iki.entities.set_state(
    "SAM-000012",
    "status",
    "in_testing",
    revision=sample["revision"],
    reason="Begin testing the received portion",
)

# A locked result may allow a correction. The same update returns it for review,
# and history records the reason alongside the state change and the edited values.
result = iki.entities.get("QCD-000012")
if result["can"]["correct"]:
    iki.entities.update(
        result["id"],
        {"purity": 97.5},
        revision=result["revision"],
        reason="Corrected the transcribed purity from the instrument report",
    )

# Read the measured values at the revision QA signed for a request.
for release in iki.entities.request("QCR-000007")["result_releases"]:
    if release["signed_revision"] is not None:
        values = iki.entities.revision(release["entity"], release["signed_revision"])["values"]

# Fields can name people (ADR 0122), by ID or email address; a state that locks
# a record locks whom it names too.
iki.entities.update("SAM-000013", {"reviewer": "ana@example.com"}, revision=4)
client = iki.client()  # uses the current sign-in
for item in client.work.mine(type="iki/samples.ReviewedSample"):  # yours now, soonest due first
    print(item["entity"]["hrid"], item["fields"], item["due"])
for item in client.work.open():  # nobody's yet, and open to your lab roles
    record = item["entity"]
    iki.entities.take(record["hrid"], item["fields"][0], revision=record["revision"])
# Many at once, each its own revision; what can't change is skipped, with why.
bos = {"field": "analyst", "op": "eq", "value": "bo@example.com"}
late = list(iki.entities.search("iki/samples.ReviewedSample", where=bos))
iki.entities.assign(late, "analyst", "ana@example.com", reason="Bo is away")["skipped"]
mine = {"field": "assigned", "op": "eq", "value": "{{ me }}"}  # whoever searches
```

Only a person signing in again in the web app signs. The SDK can check
those electronic signatures (21 CFR Part 11). The report's `missing`
list names signatures a state change refers to that are absent from the database.

```python
import iki

report = iki.signatures.list("SAM-000012", verify=True)
for problem in report["missing"]:
    print(problem)
for signature in report["signatures"]:
    print(signature["manifestation"], signature["verification"]["valid"])
```

```python
# What you were told (ADR 0129), how you're told of each kind, and what you watch.
for n in client.notifications.list(unread=True):
    print(n["title"], [r["hrid"] for r in n["entities"]])
client.notifications.choose({"iki/samples.ReviewedSample.in_review": "in_app"})
client.notifications.choose({"iki/samples.ReviewedSample.in_review": "off"}, project="stability")
client.notifications.watch("SAM-000013")  # or "muted", or "default"

# Requests between projects (ADR 0132): sent to a core that takes them, for good,
# with the samples it names. The core writes its own fields; you write yours.
core = iki.projects.services("kinase-atlas", type="iki/requests.Request").first()
lot = {"title": "Lot 12", "materials": [sample["id"]]}
asked = iki.entities.create("iki/requests.Request", lot, project="kinase-atlas")
iki.entities.submit(asked["hrid"], core["project"], revision=asked["revision"], reason="Lot 12")
iki.entities.request(asked["hrid"])["results"]  # what the core released back
queue = {"field": "sent_to", "op": "eq", "value": core["project"]["id"]}  # the core's queue

iki.entities.revisions("PRT-000123")  # who changed what, when, how and why
iki.entities.provenance("PRT-000123")  # where each value came from
iki.entities.origins("DNA-000042")  # the database record or file it was imported from

# Across the graph (ADR 0123): what it was derived from, and what was derived from it,
# through references, runs and files, nearest first, each with the path that reached it.
for item in iki.entities.upstream("SAM-000004"):
    print(item["depth"], item["entity"]["hrid"], [s["kind"] for s in item["path"]])
impact = iki.entities.downstream("TUB-000001", type="iki/inventory.Tube")
impact.to_pandas()  # hrid, title, type, project, depth, archived, path
impact.summary()["total"]  # in every page; "hidden" counts trails you can't read
iki.entities.downstream_csv("TUB-000001")  # everything at once, as the CSV has it
iki.entities.graph("PRT-000123", up=2, down=1)  # a few steps each way, to draw
# In a search, with any other condition: every sample drawn from a tube whose results are still pending.
from_tube = {"field": "downstream", "op": "of", "value": "TUB-000001"}
open_results = {"not": {"field": "state", "op": "eq", "value": "reviewed"}}
iki.entities.search("iki/samples.ReviewedSample", where={"all": [from_tube, open_results]})

# What plugins' rules caught (ADR 0127): what a rule holds for review, and what breaks a
# rule it was saved before, by the rule's name, or by any with is_set. Each says why.
held = {"field": "held", "op": "eq", "value": "mass_within_tolerance"}
breaking = {"field": "breaks", "op": "is_set", "value": True}
caught = iki.entities.search("iki/oligo.OligoLot", where={"any": [held, breaking]})
caught.to_pandas()[["held", "breaks"]]  # the rules, by name
for record in caught:
    print(record["hrid"], [(h["label"], h["reason"]) for h in record["holds"]])
```

Conditions take `op` as one of `eq`, `ne`, `in`, `lt`, `lte`, `gt`, `gte`,
`contains`, `starts_with`, `matches`, `has`, `of`, `motif` and `is_set`, and combine with
`{"all": [...]}`, `{"any": [...]}` and `{"not": ...}`.

A sequence field takes `motif` (ADR 0175): bases or residues in IUPAC codes, found on a
duplex's other strand too, and across a circular one's origin:

```python
# EcoRI's site; the M13/pUC reverse primer's, on either strand of a duplex.
for site in ("GAATTC", "CAGGAAACAGCTATGAC"):
    motif = {"field": "bases", "op": "motif", "value": site}
    iki.entities.search("iki/dna.DNASequence", where=motif)
# N, any residue, S or T: N-glycosylation sequons, in IUPAC codes for proteins.
sequon = {"any": [{"field": "sequence", "op": "motif", "value": v} for v in ("NXS", "NXT")]}
iki.entities.search("iki/protein.Protein", where=sequon)
```

A search's results also download as CSV, for a spreadsheet:
`GET /api/v1/entities/search.csv` takes the same search as parameters (`where` as
JSON), and writes the grid's columns, as you may read them, a page at a time. Each
download is in the audit log, and no cell is one a spreadsheet would run as a formula
(ADR 0175). The grid's Download CSV link is this download.

## Running actions

```python
iki.actions.list(takes=["iki/protein.Protein"])  # what can run on proteins
iki.actions.get("iki/protein.compute_properties")  # its inputs, params, tier

run = iki.run(
    "iki/protein.compute_properties",
    project="kinase-atlas",
    inputs={"protein": "PRT-000123"},  # by HRID, ID, or the entity itself
    params={"ph": 7.4},
    reason="Weights for the summary table",
)
run = iki.wait(run)  # raises iki.RunFailed if it fails
print(run["effects"])  # what it created or changed

# One run for each, all or none.
runs = iki.run_each(
    "iki/protein.compute_properties",
    [p for p in found],
    each="protein",
    project="kinase-atlas",
    reason="The whole set",
)
iki.wait(runs, timeout=3600)  # iki.TimedOut after an hour

print(iki.runs.log(run))  # what it printed
iki.runs.list(project="kinase-atlas", status="failed").to_pandas()
iki.runs.cancel("RUN-000045", reason="Wrong pH")
```

Pass the runs returned by `iki.run_each` to `iki.wait`, or pass a subset.
Each poll reads up to 100 runs per page per batch. The result keeps your
order and any duplicates. Use `check=False` to inspect failed or cancelled
runs. A timeout stops the wait and leaves the runs going. A bare ID or
HRID takes an individual read. To read a batch once in launch order,
iterate over `iki.runs.list(batch="BAT-000123")`.

Container and VM runs wait for your approval in Iki unless a monthly
pre-authorisation covers the launch. A waiting run has status
`awaiting_approval`. Its `approval` includes the reason when a budget
doesn’t cover it. A covered run names its `preauthorisation`.

An action that sends data to an outside API, such as a hosted model, says
what it sends and where in its `apis`. An Org Admin approves the destination
for the project. You agree to the transfer when approving the run in Iki
or including priced APIs in a pre-authorisation.
[ADR 0130](../../docs/adr/0130-outside-apis-are-approved-per-project-and-called-through-the-proxy.md)
describes how Iki records your decision.

This example assumes a test deployment with the
[hosted-model author example](../../examples/plugins/hosted_models/README.md)
and its fictional FoldCloud service. For a lab-owned provider, use the
action name from its manifest.

```python
try:
    run = iki.run(
        "acme/hosted_models.predict_structure",
        project="kinase-atlas",
        inputs={"protein": "PRT-000123"},
    )
except iki.NotApproved as refused:
    print(refused.detail, refused.approvers)  # who can approve it, in Iki's web app
    raise

if run["status"] == "awaiting_approval":
    print("Open this run in Iki to approve or decline it", run["hrid"])
run = iki.wait(run)
for call in iki.runs.api_calls(run):  # the model and version that answered, and hashes
    print(call["model"], call["version"], call["response_sha256"])
```

## Files

### Find a file and see what used it

`iki.files.list` returns a `Results[FileRowOut]` iterable that fetches pages
as needed. Use `.first()` to read one match. `iki.files.count` takes the same
filters and returns a `FileCountOut`. Its `total` stops at 1,000 and
`more_than_total` tells you whether there are further matches.

```python
from iki.file_types import FileFilters

filters: FileFilters = {
    "project": "plate-assays",  # your project's slug or UUID
    "q": "plate",
    "format": ["text/csv"],
    "from_": "2026-03-14",
    "to": "2026-03-14",
}
count = iki.files.count(**filters)
first = iki.files.list(**filters, sort="name").first()
if first is not None:
    file = iki.files.get(first["id"])
    print(file["name"], file["size"], file["sha256"], file["used_by"])
    for record in file["entities"]["items"]:
        print(record["hrid"], record["spans"])
    for run in file["runs"]["items"]:
        print(run["hrid"], run["roles"])
```

`q` matches part of the name, or of what the file states about itself (its
instrument, serial number, operator, software, protocol or read groups), ignoring
case. `format` accepts an installed
format ID such as `iki/core.csv`, a media type, a family such as `image/*`, or
a list of these. Both acquisition dates are inclusive and accept Python
dates or ISO date strings. `sample` and `run`
take an ID or HRID. Use `accepts` and `max_size` (bytes) to match a field
or action parameter. Omit `project` to include every file you can read.
`list` accepts `sort` and `limit` (1–100, 50 by default). Sort by
`created_at`, `name` or `acquired_at`. Prefix the field with `-` for descending
order. The default is `-created_at`. Both acquisition sorts put unknown dates last.

`get` returns an `iki.file_types.FileWithUses` dictionary with the file's
`facts`, `read_groups`, `origin`, readable `samples` and the two **Used by** pages.
`facts` holds what the file's format says of where its data came from, read when the
file was added: `instrument`, `manufacturer`, `serial`, `instrument_name`, `operator`,
`software` and `protocol`, each `None` or a `value` with where in the file it's stated
(`stated_in`, such as `FCS keyword $CYT`). A SAM or BAM file's `read_groups` are its
`@RG` lines' standard tags, such as `ID`, `SM` and `LB`. For a registration,
`origin["uri"]` and `origin["version"]` identify the object. Each page has
its own `next_cursor`. Pass these to `get(file_id, entities_cursor=...,
runs_cursor=...)` to continue the corresponding page. Set `limit` to
size each page. An unreadable or unknown file raises `iki.NotFound`.

### Register an object in place

Use `register` with the `write` scope and Editor access to the destination
project. Use an object under a prefix your administrator approved for that
project in `IKI_FILES_REGISTER_LOCATIONS`. Its bucket must keep versions and
the object must have a version. Iki pins the current version by default. Supply
`version=` to select a particular one. Later writes to the key leave the
registered file pinned to the selected version.

```python
registered = iki.files.register(
    "s3://lab-data/runs/plate-7.csv",
    project="plate-assays",
    media_type="text/csv",
    acquired="2026-03-14",
)
print(registered["id"], registered["sha256"])
```

Registration waits for Iki to hash the pinned version and record its malware
scan decision. The returned `FileOut` includes `scan["state"]` and
`scan["usable"]`. A quarantined version keeps its metadata and finding.
Pass `name=` to override the object's filename, `timeout=` to
limit the wait in seconds and `poll=` to set the polling interval.
Unapproved locations and unversioned objects raise `iki.Invalid`.

### Upload and download

Upload a path to a project where you can edit. The SDK computes the file's
SHA-256, sends each part directly to object storage, and waits for Iki to
verify the stored bytes and record a malware scan decision. The returned
`FileOut` includes the file's ID, name, size, media type, SHA-256 and scan
decision. A deployment can allow oversize files while recording their scan
state as `not_scanned`.

```python
project = "kinase-atlas"
coordinates = iki.files.upload("abl.pdb", project=project)
if not coordinates["scan"]["usable"]:
    raise RuntimeError(f"Held file: {coordinates['scan']['reason']}")

# An entity's file field takes the ID.
structure = iki.entities.create(
    "iki/protein.ProteinStructure", {"structure": coordinates["id"]}, project=project
)

# An import action takes the ID in its file parameter.
run = iki.run("iki/protein.import_structure", project=project, params={"file": coordinates["id"]})
```

You can also pass an open binary file or stream. The SDK reads from its
current position and leaves it open. It restores the position of a seekable
stream and uses a temporary file for a stream it can read only once.
Give an unnamed stream a filename with `name=`. Iki recognizes registered
formats from their bytes and filenames. You can supply a media type explicitly,
for example `media_type="chemical/seq-aa-fasta"` for a protein `.fasta` file.

Uploading requires project Editor access and the `write` scope. A reader
who tries to upload gets `iki.Forbidden`. If Iki rejects the bytes during
verification, `iki.IkiError` includes its reason. Pass `timeout=` in
seconds to raise `iki.TimedOut` if verification and scanning take longer.
Iki goes on checking the file. The error's `pending` names the upload or
registration, and `iki.files.wait(pending)` waits for it again later, so a
script run again doesn't send the file a second time:

```python
waiting = Path("run.txt.pending.json")
try:
    if waiting.exists():
        run_file = iki.files.wait(json.loads(waiting.read_text()), timeout=600)
    else:
        run_file = iki.files.upload("run.txt", project=project, timeout=600)
except iki.TimedOut as error:
    waiting.write_text(json.dumps(error.pending))  # {"upload": "…"}: try again later
```

```python
entity = iki.entities.get("STR-000007")
for file_id, file in entity["files"].items():
    iki.files.download(file_id, ".")  # checked against the checksum Iki recorded
```

## Importing spreadsheets

Import an XLSX workbook or a CSV file into a type's records in one call. Iki maps
its columns to the type's fields by their headers (or by a mapping the project
saved for sheets like it), checks every row as it would be written, then writes
them all in one run, or none of them. Each record's origin names the workbook,
its sheet and its row.

```python
imported = iki.spreadsheets.import_sheet(
    "manifest.xlsx",
    type="acme/protein.Sample",
    project="kinase-atlas",
    locale={"decimal": "comma", "dates": "day_first"},
    reason="Batch 12 from the core facility",
)
samples = iki.entities.search("acme/protein.Sample", run=imported["run"]["hrid"])
```

Iki never guesses how a sheet writes numbers and dates. Until `locale` says,
a cell that reads two ways, such as `1,234` or `03/04/2026`, is a problem.
Rows with problems raise `iki.ImportFailed`, whose `problems` give each one's
row, column and what's wrong. Pass `skip_problems=True` to import the other rows.

To look before importing, take it a step at a time:

```python
sheet = iki.spreadsheets.start("manifest.xlsx", type="acme/protein.Sample", project=project)
sheet["columns"]  # each column's header, the field Iki suggests, a few of its cells
sheet["readings"]  # how its numbers and dates read, cell by cell
sheet = iki.spreadsheets.change(sheet, columns=[{"index": 0, "field": "label"}, ...])
sheet = iki.spreadsheets.preview(sheet)
sheet["preview"]["counts"]  # rows to create, register, add, reuse, merge, or fix
for row in iki.spreadsheets.rows(sheet, outcome=["problem"]):
    print(row["row"], row["problems"])
imported = iki.spreadsheets.commit(sheet, reason="Batch 12")
template = iki.spreadsheets.save_mapping(imported, "Core facility manifest")
```

Pass the import returned by each step to the next one. Every new preview gets
its own import revision, even if the sheet and mapping stayed the same. Reading
rows with `rows(sheet)` keeps every page on that preview. If someone changes it
before you finish reviewing or committing it, the SDK raises `iki.Stale`.
Read the current import, review its preview and decide whether to commit it.

To replace a saved template, pass both the template you intend to replace and
the import you reviewed. For example, after reviewing the entries returned by
`iki.spreadsheets.mappings(project)`, call
`iki.spreadsheets.replace_mapping(template, sheet)`.
The server checks the template revision and the import revision together.
Saving a mapping on an open import can change its recorded mapping source.
Read that import again before previewing it.

Importing requires project Editor access and the `write` scope. In the REST
API, start with `POST /projects/{id}/spreadsheet-imports`, then send `PATCH`
and `POST …/preview` on `/spreadsheet-imports/{id}` with the import's
`If-Match` precondition. Use the new ETag returned by the preview for
`GET …/rows` and `POST …/commit`. To replace a template, send
`PUT /spreadsheet-mappings/{id}` with the template's ETag in `If-Match`, and
`name`, `import` and `import_revision` (the import whose mapping you reviewed)
in the body. HTTP 412 `stale` says either changed, and leaves the saved
mapping untouched.

## Retrying a submission

The SDK sends one `Idempotency-Key` per create or launch. Iki makes the
work once per key, and answers the same submission under the same key with
what it made. So the SDK sends a submission again, with the same body and
key, when the connection fails, on a 502, 503 or 504, and on `in_progress`
while the first copy is still running. These waits share the allowance
below. Each new call gets a new key.

When the waits run out, the error carries the key as `idempotency_key`, on
`iki.Unreachable` and on `iki.ApiError`. Send the same request again with
`headers={"Idempotency-Key": error.idempotency_key}` within 24 hours to get
what it made, or make it, with your current access. To recover across a
restart, save a UUID before sending and pass it the same way. Changing the
input needs a fresh key.

## Errors

When Iki refuses something, you get an `iki.ApiError` that says why, with a
`code` for programs, `errors` for invalid input, and a `request_id` to quote to
your administrator. Its subclasses let you catch what you'd handle differently:

| Exception                  | When                                                                                      |
| -------------------------- | ----------------------------------------------------------------------------------------- |
| `iki.Invalid`              | What you sent isn't valid; `errors` says what, field by field                             |
| `iki.NotFound`             | There's no such thing, or you can't see it                                                |
| `iki.Forbidden`            | Your role, or your sign-in's scopes, don't allow it                                       |
| `iki.Conflict`             | It can't be done as things are now                                                        |
| `iki.Stale`                | It changed since the revision you named (412): read it again                              |
| `iki.PreconditionRequired` | A change didn't name the revision it replaces (428)                                       |
| `iki.RateLimited`          | Too many requests. Check `retry_after` for the delay                                      |
| `iki.Unreachable`          | The connection failed. A write may have reached Iki: its `idempotency_key` sends it again |
| `iki.NotSignedIn`          | No sign-in, or it has expired: run `iki.login()`                                          |
| `iki.RunFailed`            | A run you waited for didn't succeed                                                       |
| `iki.TimedOut`             | The wait expired while the run or file check was in progress                              |

An unknown query parameter or request member raises `iki.Invalid` with
`code="validation_failed"`. Each entry in `errors` identifies the parameter
by name or the member by JSON Pointer. For example, a request to
`/notebook-templates` takes the project's UUID in `project`.

The SDK waits up to four times for a request. It retries a 429 on any
method. On GET, HEAD and a submission with its `Idempotency-Key`, it also
retries a 502, 503, 504 or a connection failure. Token renewal has a
separate allowance. If Iki asks for more than 60 seconds, the SDK raises
the refusal immediately. `ApiError.retry_after` is the delay in seconds,
or `None` when Iki gave none. A change without a key, such as an update,
is sent once: a connection failure raises `iki.Unreachable` at once,
because Iki may have made the change. Read what it changed before deciding
to send it again. Any other refusal, including every other 409, is raised
the first time.

Every code, its status and the members it carries are in Iki's OpenAPI
description (ADR 0290), and `error.problem` is typed from it: compare its
`code`, and a type checker knows what else it holds.

```python
try:
    iki.entities.set_state("SAM-000012", "status", "released", revision=4)
except iki.Conflict as error:
    problem = error.problem
    if problem["code"] == "guard_refused":
        print(f"{problem['guard']} refused it: {problem['detail']}")
```

## Lists

Every list the API answers is paged (ADR 0291), and every method that reads one
returns a `Results`: iterate over it and it fetches each page as you reach it,
following the API's `next_cursor`. `limit` sets how many each page holds, 1–100,
50 by default. `first()` reads one page at most, and `to_pandas()` makes a
DataFrame. `to_pandas(limit=n)` caps the total rows, fetching only the
pages needed for those rows. A cap of zero makes no request.

Iteration returns the original values. For entity DataFrames, the SDK reads
the definition of each type with references once per conversion. It uses
HRIDs for readable references, including those inside rows. Text stays
as written even if it matches a reference's ID.

Search by one sort field or give a sequence such as
`sort=["-priority", "name"]`. Give a project's slug or ID. The SDK looks up
a slug with `GET /projects?slug=…` and passes record IDs and HRIDs straight
to Iki, including a batch's inputs.

Cost reports include both UTC days in `from_` and `to`. For example,
`iki.costs.summary(from_="2026-03-14", to="2026-03-14")` covers one day.
Money comes as decimal strings. Use `decimal.Decimal` for calculations.

```python
for action in iki.actions.list(takes=["iki/protein.Protein"], limit=100):
    print(action["name"])
```

## Types

Answers are the API's JSON, as plain dicts and lists. `iki.schema` has a
`TypedDict` for each, generated from Iki's OpenAPI description, so editors
complete keys and type checkers check them:

```python
from iki.schema import EntityOut, RunOut
```

## More than one deployment

```python
staging = iki.Client("https://iki-staging.example.com")
staging.entities.search("iki/dna.DNASequence").first()
```

`iki.Client(url, token=...)` takes a token directly, too. For anything the SDK
doesn't wrap, `client.request("GET", "/entity-types")` calls the API itself.
