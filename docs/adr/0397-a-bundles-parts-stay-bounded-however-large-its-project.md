# 0397. A bundle's parts stay bounded however large its project

- Status: Accepted (a member's extended header is at most 64 KiB, amended by
  [0406](0406-a-workbooks-span-and-a-bundles-headers-are-bounded-before-theyre-read.md);
  `types.ndjson` and a fifth step of checking a bundle without Iki by
  [0415](0415-a-bundle-describes-the-types-its-values-are-of.md); a trigger's
  firings and a folder's records a line each by
  [0416](0416-a-rows-children-are-a-line-each.md))
- Date: 2026-12-25
- Amends: [0096](0096-bundles-carry-entities-between-deployments-with-their-history.md)
  and [0378](0378-a-whole-project-moves-in-its-bundle-with-its-history.md)

## Context

A bundle is how a project's records leave one deployment for another with
their history (ADR 0096), and how a whole project moves (ADR 0378, ADR 0380).
Its reader keeps what it reads bounded, so a bundle from anywhere can't
exhaust the deployment reading it: `bundle.json` may take up to 16 MiB, and
each NDJSON line up to 64 MiB. The writer refuses to write what the reader
would refuse.

A format with a part that grows with the project would turn those bounds
into a limit on how large a project may be, and a larger project couldn't
move at all. Two parts are the ones that grow:

- The list of files' bytes. Each entry, a SHA-256 and a size, takes about
  220 bytes in `bundle.json`, so about 77,000 files would fill it.
- A record's history. A notebook entry's body can be 2 MiB, so about 33
  revisions of a full entry would fill one line, and a record's history
  only grows.

A bundle is also a record kept for years: an auditor may need to check one
long after the Iki that wrote it is gone. So the format must be one a reader
can follow from its description alone.

Iki has no releases yet, so the format can change in place, with no reader
kept for an earlier form (ADR 0096).

## Decision

**`bundle/v2` has no part that grows with the project.** Its `bundle.json`
lists a fixed set of members. Each NDJSON line is one thing: a person, a
file, a record without its history, one revision of a record, a run, a
signature or one optional member's row. Lists of any length are NDJSON
members, which are read a line at a time, so only `IKI_BUNDLE_MAX_BYTES`
bounds a project's bundle. The format is the same on every deployment and
every cloud.

**The archive is in a fixed order.** It's a `.tar.gz` of regular files:

1. `bundle.json`: the manifest. It says `"format": "bundle/v2"`, and lists
   each NDJSON member with its SHA-256 and size, in archive order.
   `contents.ndjson` is listed last.
2. `bundle.json.sig`: the source deployment's Ed25519 signature of
   `bundle.json`'s exact bytes, 64 bytes, by the key `source.key` names.
3. The NDJSON members, in the order `bundle.json` lists them.
4. The members `contents.ndjson` lists, in its order: each file's bytes at
   `blobs/sha256/<its SHA-256>`, once each, and an inspection pack's PDF
   copies under `copies/`.

**`contents.ndjson` lists the files' bytes.** Each line is a member's path,
SHA-256 and size. The lines are in ascending order of path, so no member
is listed twice. The manifest lists the SHA-256 of `contents.ndjson`, and
`contents.ndjson` lists the SHA-256 of every member after it. So the one
signature still covers every byte of the archive.

**A record's history is a line per revision.** `entities.ndjson` holds
each entity without its history. `entity-history.ndjson` holds one line
for each of its revisions: the record's ID, the revision (who made it,
when, through what and why), and each table the revision changed, with
every field the table has had. A record's revisions are consecutive lines,
numbered from 1 without a gap. The records come in the order
`entities.ndjson` lists them. Registry entries are the same:
`entries.ndjson` and `entry-history.ndjson`. An entry whose history goes
says when it was registered and by whom. One whose history doesn't go, as
ADR 0378 lists, has no lines. A record's values at a revision are each
table's values at the latest revision up to it that changed that table.

**The reader holds a fixed amount.** It reads the archive forward once. It
checks the signature before anything else, then each NDJSON member against
the manifest. Then a second pass reads `contents.ndjson` beside the first,
and checks each member after it in step. It holds the manifest, one line
and one chunk of a member at a time, and no index of the archive. It gives
an import each record with its history, joined from the two members as
both are read. Iki refuses a bundle whose members aren't these, in this order, or whose
history isn't whole or in order. A bundle signed again by its own key
must agree with itself too.

**The writer's checks stay.** As ADR 0096 requires, the writer measures
`bundle.json`, every line and the uncompressed total against the reader's
limits before it reports a bundle written. It also checks each record's
revisions are numbered from 1 without a gap. Each line now holds one
revision, so only a single revision whose values come to more than 64 MiB
is refused. The writer names the member, the line, the record and the
revision.

**The format names its version.** `bundle.json` carries
`"format": "bundle/v2"`, and its schema is
[`bundle/v2`](../../spec/src/iki_spec/schemas/bundle/v2.json): the
manifest's schema, whose `$defs` are the NDJSON members' lines. A reader
refuses a bundle of another format, saying so. From the first release
(M1), each release reads every bundle format an earlier release wrote
(ADR 0096). Bundles made before `bundle/v2` aren't read: export them again.

**Checking a bundle without Iki.** Only standard tools are needed:

1. List the archive (`tar -tzvf`). Its members must be in the order above.
2. Read `bundle.json` as JSON. `source.key` is `ed25519:` and the 32-byte
   public key in unpadded base64url. Check `bundle.json.sig` against
   `bundle.json`'s exact bytes with any Ed25519 implementation (RFC 8032).
   Trust the key only if the source deployment published it.
3. Check each member `bundle.json` lists against its SHA-256 and size.
   Then check each member `contents.ndjson` lists the same way. A file's
   bytes must hash to the SHA-256 in their name.
4. Rebuild a record's history from its member's history: group the lines by
   `record`, in order. `bundle/v2`'s `$defs` describe every line's fields.

## Consequences

- A project of any size can move, within `IKI_BUNDLE_MAX_BYTES`.
  `bundle.json`'s size doesn't depend on how many records, revisions or
  files go.
- Reading a bundle makes a second pass over its NDJSON part. Its files'
  bytes are read once per pass that stores or checks them, as before.
- A tool that repacks a bundle must keep the members' order, or Iki
  refuses it. The signature already forbids changing their bytes.
- Inspection packs (ADR 0343) are `bundle/v2` bundles and follow the same
  layout. Their copies are listed in `contents.ndjson`.
