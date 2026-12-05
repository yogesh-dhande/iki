# Export inspection evidence

Use a readable copy for a PDF of one saved record revision. It carries the
content, signature manifestations, revision history, and audit events. A
PDF of a notebook entry also lays out its blocks, completed protocol steps,
tables, and inline images and lists attachment checksums.

Use an inspection pack to send those readable copies together with original
files and verifiable evidence. A project Admin can pack a selected set or
start from one record and follow its links. A project reader can request a
single readable copy. The export freezes its revisions as soon as it is
requested and runs in the background.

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
an omission as an incomplete copy. The download endpoint
`/api/v1/inspection-exports/{id}/content` redirects to the file. Scripts can
get the expiring URL and checksum from `/content-url` and fetch it without
their Iki token. Check the download against its SHA-256. A GET to the
project's inspection exports endpoint lists your jobs, newest first.

In Python, use `client.inspections.start(project_id, "pack", records, reason=...)`,
`client.inspections.get(export_id)`, and `client.inspections.download_link(export_id)`.
Use `client.inspections.list(project_id)` to find earlier requests.
The matching MCP tools are `export_inspection`, `get_inspection_export`, and
`get_inspection_export_download_link`, and `list_inspection_exports`. A copy needs the token's read scope.
A pack also requires its admin scope. A ready download stays available for
seven days unless held under the project's retention policy.

## Verify a pack offline

Run `iki bundle verify FILE --trust DEPLOYMENT=KEY` using the deployment's
published bundle verification key. Each PDF in `copies/` is indexed by
record and revision in `inspection.ndjson`. The signed `bundle.json` names
the SHA-256 of each PDF and evidence member. Its `inspection` section
records withheld and omitted evidence without identifying unreadable records.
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
