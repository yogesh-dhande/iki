# 0342. Discarded draft files age out of Files

- Status: Accepted
- Date: 2026-12-02
- Refines: [0036](0036-files-content-addressed-uploads.md),
  [0177](0177-a-projects-files-are-found-by-name-and-say-what-uses-them.md),
  [0335](0335-a-notebook-entry-is-an-entity-and-its-requests-track-each-sample.md)

## Context

Uploading an attachment creates a file before a form or notebook revision can
refer to it. A file taken out of a draft can then clutter the project's Files
list. The absence of a revision alone is ambiguous because Files also collects
standalone uploads and registered instrument data.

## Decision

Clients opt in with `draft: true` on `POST /uploads`. When an attachment is
removed before it reaches an autosave, or from a form outside the notebook,
a project editor sets `discarded: true` on `PUT /files/{id}/draft-discard`.
Notebook autosave records the removal itself for attachments it already held.
A current notebook draft, a `FileUse` from any revision, or a `RunFile` keeps
the file. An editor can set `discarded: false` to keep it during the grace
period. Reattaching it to a notebook draft also keeps it.

While the file awaits cleanup, Files list and detail return `unused: true`
and `cleanup_after`. List, count and format facets accept `unused` as a
filter. The hourly maintenance job retires the file from the catalog once
that time passes and audits the retirement in the same transaction. Projects
on legal hold keep their files. Saves and maintenance lock the upload so an
attachment cannot be retired underneath a new committed reference.

## Consequences

The grace period starts at discard and defaults to 30 days. Set
`IKI_FILES_DRAFT_GRACE` or Helm's `files.draftGrace` to a duration such as
`14d`. Uploads that predate this change keep their existing retention
because they carry no indication of whether they were draft attachments.

Retirement records a timestamp on the upload. The file metadata, audit
history and shared content-addressed bytes remain available for disaster
recovery. Iki's production storage identities already preserve these
durable versions. An earlier database restore can still resolve its file
references at their original keys.
