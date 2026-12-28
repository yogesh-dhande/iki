# 0427. A record is an entity in client identifiers

- Status: Accepted
- Date: 2026-12-28
- Amends [0291](0291-every-collection-is-a-page-and-filters-share-one-glossary.md)
  and [0398](0398-mcp-tools-come-in-areas-and-retire-after-an-lts-line.md).

## Context

A person might read a record in the app, check its revisions in Python,
then have a program follow its upstream references. Knowing the resource
name and the filters should be enough to find the same operation each time.

## Decision

Use `entity` and `entities` in identifiers. Use “record” in explanations
and in the app. The [glossary](0291-every-collection-is-a-page-and-filters-share-one-glossary.md#names-across-clients)
gives the names for each client, including the task verbs that set a field
or update an entry. TypeScript uses the REST method and path. CLI commands
select an entity with `--entity` and the offline signature report identifies
it with `entity`.

Each row of the MCP catalogue lists its REST operation IDs in `operations`.
A tool lists every operation it can call, including conditional calls. For
example, `get_batch` reads the batch and lists its runs. The local
`list_tool_areas` calls none and reports these lists alongside the tool names.
A test follows the calls and checks the catalogue against OpenAPI. It checks
the published names against the glossary across the clients.

### What is stored

Use the same names in ordinary storage. This includes the entity export
selection, inspection plans, batches and results, event data,
notification and registry relations, folder actions, graph edges, comment anchors, pending import
references, notebook capture rows and the result search index. The initial
migrations create these names directly.

A notebook's saved edits and checkpoints are evidence. They travel in
signed bundles, and an entry signature covers the document in the revision.
Keep those documents, signature contents and bundle members in their
declared formats. The API translates block kinds and reference keys in the
notebook document, including working table cells and pins, file pins and
the type description. Drafts, entity reads and revision changes use that
same translation. Typed start pins and signature summaries also use the
public names. A bundle's manifest counts and comment anchors follow its
schema when writing and reading the archive.

Plugin data keeps its declared keys. This includes the pin rows a plugin
declares in its values (ADR 0189), the names a formula reads, and the names
a user gives columns. The notebook fields that Iki defines
for an entry's origins and amendments use the same translation as the
body. A protocol pin in the signature
carries `record_id` and `record_revision`. The API shows `entity_id` and
`entity_revision` in both `protocol_start` and `values.protocol_version`.

## Consequences

A client can follow the catalogue to the REST operation and use its terms
for arguments and results. Tools that assemble several pages describe
their full set of sources. The generated clients and the development
baseline move together before the first release anchor. Each public name
then follows the deprecation window in ADR 0411.
