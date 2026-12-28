# 0428. Frozen examples of stored formats

- Status: Accepted
- Date: 2026-12-28

## Context

A writer and its reader can change together and still pass a round trip.
Someone opening a signed file years later has the original bytes. They
may have only the published description and the keys they kept.

## Decision

[The format index](../stored-formats.md) names the layout, version,
schema or defining code, documentation and an example for each format.
Tests check the index against the schema registry and the tags in code.

Keep [frozen examples](../../spec/tests/data/archives/README.md) from the
project, inspection and signed report writers. Keep the public test keys
separately. Check the files on the server, with the offline lab package,
and with an independent example reader using only Python's standard
library. Check the audit log copy against the events in the signed project.
The report proves that a renamed field still leads to what was signed.

Repeat the same experiment through the current writers and compare its
member order and JSON shapes, including the documents inside signatures.
The order of optional members follows the declared module order even
when a caller has already loaded one module. Members of the same module
keep their relative order so a child immediately follows its parent.
Readers follow each archived manifest's own order.

For a change of shape, add a generation and point the writer check at it.
Keep all earlier bytes, digests and reader checks.

## Consequences

A change to an optional field needs an explicit example too. Keys, times
and IDs vary between exports, so fresh exports compare structure while
the historical examples are pinned byte for byte. The independent reader
covers these specific examples. Production verifiers still need their own
trust policy, resource limits and a maintained signature library.
