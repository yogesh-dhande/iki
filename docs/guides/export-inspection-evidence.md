# Export inspection evidence

Use a readable copy for a PDF of one saved record revision. It carries the
content, signature manifestations, revision history, and audit events. A
PDF of a notebook entry also lays out its blocks, completed protocol steps,
tables, and inline images and lists attachment checksums. Every copy is
PDF/A-2b (ISO 19005-2), the ISO standard for PDFs kept long term: its fonts
are embedded, its colours are sRGB, and its metadata names the profile, so
it renders the same in any conforming viewer.

Use an inspection pack to send those readable copies together with original
files and verifiable evidence. A project Admin can pack a selected set or
start from one record and follow its links. A project reader can request a
single readable copy. The export freezes its revisions as soon as it is
requested and runs in the background.

## In the web app

Open the record and choose **Export for inspection** from its ⋯ menu, or press
**Export for inspection** on one of its revisions. Choose a readable copy or, as a
project Admin, an inspection pack of the record and everything linked to it. Choose
the revision: the current one, any revision a signature signed, or the revision
you're looking at. Say why you need it. Iki freezes the revisions and opens the
export's page, which follows it until it's ready.

The project's **Inspection** tab lists your exports. Project Admins can also pack a
chosen set of records there: add each record, then export the pack. With one record,
the pack can include everything linked to it.

An export's page says what it holds and what it left out. It downloads the PDF or
the pack. Choose a downloaded file under **Verify a download**: your browser checks
its SHA-256 against the one Iki recorded, without sending the file. A pack's page
also gives the `iki bundle verify` command, with the key this deployment signed it
with.

## Read the reasons for a notebook correction

In the revision history, each reason for a checkpointed revision appears
once, numbered. Under it are the edits that gave it, each with its number,
who made it, when, and the blocks it changed. Edits are numbered in the
order the entry's saves were made, counting checkpoints. For example, if
edits 12 and 14 gave the same reason and edit 13 gave another, the copy
shows Reason 1 with edits 12 and 14, then Reason 2 with edit 13. A reason
the revision author gave at the checkpoint is listed as the checkpoint,
even when an earlier edit gave the same reason.

The edits are listed only if you can read the entry's owning project.
Otherwise the copy shows the revision's reasons without them, and says so
under Completeness. Autosaves without a reason, draft text, blocks that
never reached a revision, and anything saved after the revision are left
out. The audit trail still lists every autosave.

## What a linked pack follows

A linked pack follows references, aliquots, transfers and material drawn into an
experiment, both ways. From a notebook entry it follows each record the entry
mentions, shows as a record block or names in a working table, as the record is now.
It also takes each revision that a signing checkpoint or a signature pinned. From
any record it follows each readable entry that names it. For a lot, that means the
entries that mention it or used it. It also means the results those entries
captured or pinned.

## API and SDK

Post to `/api/v1/projects/{project_id}/inspection-exports`. This example
requests a linked pack for one lot.

```json
{
  "kind": "pack",
  "records": [{ "record": "LOT-000042" }],
  "linked": true,
  "reason": "Evidence requested by Quality Assurance"
}
```

Set `kind` to `copy` for a single PDF. Specify a `revision` alongside a
record's UUID or HRID to choose a saved revision. A pack without `linked`
takes the selected records and their explicitly pinned evidence. A linked
pack also follows the graph from its anchor. A request needs at least one
readable selection in the project. When a pack includes a readable
selection, inaccessible records are counted as withheld.

The POST returns HTTP 202 and the export ID. Poll
`/api/v1/inspection-exports/{id}` through `queued` and `writing`. When
`ready`, show `result.records`, `result.copies`, `result.withheld`, and
`result.omissions` beside the file name. Treat a nonzero withheld count or
an omission as an incomplete copy. `selected` names the records you picked, and a
ready export's `contents` names each record revision it holds that you can still
read. A ready pack's `verify_with` gives the deployment name and key for
`iki bundle verify --trust`. The download endpoint
`/api/v1/inspection-exports/{id}/content` redirects to the file. Scripts can
get the expiring URL and checksum from `/content-url` and fetch it without
their Iki token. Check the download against its SHA-256. A GET to the
project's inspection exports endpoint lists your jobs, newest first.

In Python, use `client.inspections.start(project_id, "pack", records, reason=...)`,
`client.inspections.get(export_id)`, and `client.inspections.download_link(export_id)`.
Use `client.inspections.list(project_id)` to find earlier requests.
The matching MCP tools are `export_inspection`, `get_inspection_export`, and
`get_inspection_export_download_link`, and `list_inspection_exports`, in the
`review` area: connect the client to `/mcp?areas=review`
([tool areas](../../server/README.md#tool-areas)). A copy needs the token's read scope.
A pack also requires its admin scope. A ready download stays available for
seven days unless held under the project's retention policy.

A pack can hold up to 512 MiB of evidence, including its PDFs and one
copy of each included file by content. The deployment's bundle limit
also applies to the expanded pack including its manifest and signature.
If the evidence exceeds the limit, the failed export names the record
or, for a group, the record with the most evidence.

The edits listed under notebook reasons can take up to 1 MiB per notebook
entry and 16 MiB per export. If they would take more, the export fails.
Over the limit for one entry, it names the entry: choose an earlier
revision of it. Over the limit for the export, export fewer notebook
entries at a time.

## Verify a pack offline

Run `iki bundle verify FILE --trust DEPLOYMENT=KEY` using the deployment's
published bundle verification key. Each PDF in `copies/` is indexed by
record and revision in `inspection.ndjson`. The signed `bundle.json` names
the SHA-256 of each evidence member, and its `contents.ndjson` the SHA-256
of each PDF and file. Each revision of a record is a line of
`entity-history.ndjson`, and `types.ndjson` gives each field's label, kind
and unit, by its path, so its values read without Iki. The `inspection`
section of `bundle.json` records withheld and omitted evidence without
identifying unreadable records.
The original signature proofs are in `signatures.ndjson`. Inspection packs
are for review and cannot be imported.

Copy limitations are stated in the PDF and pack. Each copy lists the
discussion on its revision as it stood when you asked for the export: who
opened, replied, edited, deleted, resolved or reopened, any agent acting for
them, and the text of each version. Later replies stay out, and discussion
on records you can't read is never included. Files held by scan
policy retain a checksum entry and their bytes stay out. A registered
external original remains at its recorded location. Multi-frame inline
previews show the first frame.
