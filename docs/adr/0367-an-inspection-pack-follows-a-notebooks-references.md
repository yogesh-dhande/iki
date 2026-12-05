# 0367. An inspection pack follows a notebook’s references

- Status: Accepted
- Date: 2026-12-05
- Refines: [0343](0343-inspection-copies-use-the-packs-frozen-evidence.md),
  [0335](0335-a-notebook-entry-is-an-entity-and-its-requests-track-each-sample.md)

## Context

ADR 0343 lets a linked pack start from one record and follow its links. It followed
graph edges, result-table captures, signed evidence and typed reference rows. A
notebook entry names records another way: a text mention, a mention or record block,
or a working table's cell (ADR 0335). None of these is a graph edge. A pack of a lot
left out the entries that mention it. A pack of a signed entry left out the record
revisions its signing checkpoint pinned. An inspector asking for a lot's evidence
needs both. Without a web page, only API, SDK and MCP callers could ask for a copy,
watch it, or check the file they received.

## Decision

Every pack follows the revisions a notebook revision pins: each record block's,
each record a working table pins and each record imported from a file block. A
linked pack also follows what a notebook names at its frozen revision, as the record
is now. It also follows each readable entry whose latest revision names a record in
the pack. The app's "Mentioned in" and "Used by" read the same index, through one
query. An unreadable entry naming a record is that entry's backlink and stays
invisible, as other backlinks do. A named record the exporter can't read counts as
withheld. A mention of a file or a run isn't a record and isn't counted.

A copy names each mention as the exporter can open it: a record by its ID, a file by
its name, a run by its ID. One they can't open stays a mention without a name, and
the copy lists that as an omission. The download check covers the mentioned records,
files and runs too. A copy with nothing missing says so.

The API names an export's picked records and, once ready, the record revisions it
holds, as the caller can read them now. A ready pack gives the deployment name and
public key that signed it, for `iki bundle verify --trust`.

The web app asks for a readable copy from a record's ⋯ menu or a revision's page.
Project Admins can also pack the record with everything linked to it. A project's
Inspection tab lists the caller's exports. Admins can pack a chosen set of records
there. An export's page watches it being written and says what it holds and left
out. It downloads the export and checks a downloaded file's SHA-256 in the browser,
without sending it. For a pack, it shows the offline verify command.

## Consequences

A linked pack of a widely mentioned record can reach many entries. The existing
caps refuse one that would pass 25,000 links or 1,000 revisions, and the person
packs a chosen set instead. Readers see the deployment's public bundle key on a
ready pack's page. Publishing it is safe, and it lets an inspector trust the pack
offline.
