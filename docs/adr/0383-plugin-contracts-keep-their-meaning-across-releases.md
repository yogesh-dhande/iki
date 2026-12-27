# 0383. Plugin contracts keep their meaning across releases

- Status: Accepted (refined by [0394](0394-an-lts-line-lasts-24-months-and-upgrades-to-the-next.md): an LTS line lasts 24 months; and by [0413](0413-a-stored-declaration-leaves-out-what-is-at-its-default.md): stored declarations leave out what is at its default, and run specs follow `run-spec/v1`)
- Date: 2026-12-11
- Amends: [0016](0016-versioned-specs-compatibility-and-lts.md) and
  [0293](0293-a-plugin-made-for-one-iki-release-keeps-working-on-the-next.md)
  (support windows and deprecation)
- Refines: [0286](0286-the-component-package-is-the-frame-protocols-one-source.md)
  (support for already built components),
  [0296](0296-plugin-migrations-use-ikis-operations-and-depend-on-release-anchors.md)
  (lifetime of applied operations), and
  [0314](0314-a-capability-makes-the-fields-it-needs.md) (new type capabilities)

## Context

A lab validates its plugin against an Iki release. It may keep the same
source, bundled code and signed records through several Iki upgrades. The
source header identifies the YAML grammar. A deployed module, a worker's run
document and a saved run also have readers of their own. In particular,
`manifest.json` puts `apiVersion` around a compiled payload, while the
plugin baseline and the saved action and workflow specs currently have no
independent format version. Their readers depend on the shape of Python
dataclasses. Renaming an internal attribute can make retained evidence
unreadable even when the source YAML is identical.

## Decision

**Nothing is removed within v1.** Starting at M1, supported Iki releases
that read v1 accept its published forms, including deprecated ones, and
preserve the behavior of its stable declarations. New optional fields and
equivalent spellings are additive when earlier declarations keep their
meaning. A new default that changes an earlier declaration's behavior
requires a new version. Put incompatible changes in v2 of the affected
contract. Version-specific readers normalize to one model consumed by the
validator, compiler or runtime, as appropriate. A supported upgrade
preserves the binding, effects and provenance recorded by an earlier
declaration. Artifact and record retention still govern whether a run can
be reproduced.

**Overlap spans an LTS line.** When a successor version ships, the
preceding reader stays available through the end of the first long-term
support (LTS) line that ships the successor, including its maintenance
releases. An LTS line is supported for 24 months from its first release
([ADR 0394](0394-an-lts-line-lasts-24-months-and-upgrades-to-the-next.md)), so the preceding reader stays available for
at least 24 months after the first LTS release that reads both forms. A
later LTS line may retire that reader with a published upgrade path,
subject to the longer obligations below. A lab on the line before upgrades
directly to the line that reads both, and moves its plugins there. The plugin's `iki:` range
still selects host releases it claims to support, and `x-iki-since` gives
newer declarations their minimum release. Source, storage, run documents,
frame events and the writer ABI advance independently.

| Boundary                | Discriminator                                                                                                                                                                                                                                                                                                                             | Support window                                                                                                                                                                                                                                                                                              |
| ----------------------- | ----------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- | ----------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| Source YAML             | `apiVersion: iki/v1` and `kind` select a versioned schema. `iki:` declares the supported host range.                                                                                                                                                                                                                                      | Every applicable release that reads v1, with the preceding reader kept for the LTS overlap.                                                                                                                                                                                                                 |
| Stored declarations     | The compiled `manifest.json` envelope currently has the source `apiVersion`. The deployment baseline, `ActionRun.spec` and `WorkflowRun.spec` use an implicit layout. Before an incompatible layout change, add an independent `format_version` to each stored envelope. The existing layout reads as format 1 when that field is absent. | Read compiled manifests from supported builds and baselines from supported upgrade and restore sources, including the LTS overlap. Decode retained run specs for their lifetime, either directly or through a lossless, audited storage upgrade. Preserve the original declaration and artifact provenance. |
| Action input and output | `apiVersion: iki/v1` plus `kind: RunInput` or `RunOutput`, under their own versioned schemas. This is the command contract. The worker transport's N-1 rule in [ADR 0010](0010-single-rust-worker.md) is separate.                                                                                                                        | Keep v1 I/O for installed v1 actions through the LTS overlap. A job already launched under a supported protocol keeps its contract through completion. Retained documents remain interpretable for audit for their lifetime.                                                                                |
| Component frame events  | The host and bridge name `protocol: 1` in `iki-connect` and `ready`. The module-side event names, payloads and supplied properties are part of that contract. Existing modules belong to version 1. A future incompatible change must identify the bundled module's version and select a compatible bridge.                               | Keep the v1 event and data contract for installed v1 bundles through the LTS overlap, including bundles built with the previous release's `@ikisci/component`.                                                                                                                                              |
| Migration operations    | Published operation names and signatures in `iki_server.plugins.operations`, their introduction releases in `migration_api.json`, and permanent `iki_anchors` dependencies.                                                                                                                                                               | Keep the operations and anchors needed by applied migrations for the lifetime of their supported history, including rebuild and supported rollback. Add a new operation for changed semantics.                                                                                                              |
| Writer ABI              | The integer returned by the module's `iki_abi()`. The host sends the request layout and encoding of that ABI and verifies the module digest.                                                                                                                                                                                              | Keep accepted ABIs through the LTS overlap. The host never drops an ABI during an LTS line. A changed request shape or encoding gets a new ABI, even for an added field.                                                                                                                                    |

**Keep the codemod gate.** A deprecated source form gets a warning,
a release and a replacement, and remains readable in v1. The first
deprecation or provisional shape change ships the `iki plugin upgrade`
runner, its codemod, an upgrade test and release notes together, as
[ADR 0293](0293-a-plugin-made-for-one-iki-release-keeps-working-on-the-next.md)
requires. An incompatible version needs an upgrade path before it becomes
the default. Codemods change author source. Readers and supported data
migrations preserve compiled and stored evidence.

**Mark provisional forms in the published schema.** Provisional forms
can evolve in minor releases under the codemod gate. A revised provisional
shape may be introduced alongside its earlier readable v1 form. An
incompatible replacement follows the version transition above. Promote a
form when independent uses and upgrade evidence justify a stable promise.
The number of consumers is one input to that decision. A form published
as stable stays stable in that version. Lab plugins using a provisional
form receive a `provisional-key` notice that leaves validation and strict
mode free to pass.

- Workflow steps' `when`, `each` and `approval` are provisional. Their
  conditional execution, fan-out and approval semantics have fixture
  coverage and limited use in shipped plugins. The basic workflow wiring
  has a separate contract.
- The plugin's Wasm `writers` declaration is provisional. The authored
  configuration has one worked example. The module ABI and the meaning
  of existing audited exports have the support window in the table.
- Component slots `search.results`, `project.page` and `person.home`
  are provisional. Few plugins exercise how their placements combine
  search, scope and permissions. The `entity.tab` slot and the frame
  protocol keep their own stability guarantees.

### New EntityType capabilities

- Give each capability a scoped block with a stated purpose and the
  existing primitive it composes with.
- Document and test its inheritance policy using the effective
  declaration, including how a subtype may narrow or add to it.
- Attribute made fields through `made_by`, with stable names and a
  documented owning declaration, as in
  [ADR 0314](0314-a-capability-makes-the-fields-it-needs.md).
- Define upgrade meaning for existing values and behavior, including
  schema-version implications, history and any required migration.
- Decide whether an extension may add the capability, whose namespace
  owns its additions, and how reviewers see the owner.
- Mark the new block provisional until real consumers and upgrade tests
  support its stable semantics.

## Consequences

- Later compatibility fixtures capture a compiled manifest, baseline and
  both saved run specs from released artifacts. They exercise the old
  readers against new code and compare effective meaning and provenance.
- The effective-record contract diff must detect changed
  semantics even when source layout or database columns stay the same.
- Dependency range work keeps per-type `schema_version`
  and exact field-group pins. An optional provider-plugin semver range
  can cover action, role, procedure and component compatibility, with
  breaking changes checked by the upgrade probe. A deployment still
  records the exact artifact it installs.
- Physical storage policy work must keep existing migration
  wrappers and applied history readable. Record release-owned physical
  changes in preflight and demonstrate them across both sides of an
  upgrade and supported rollback.
- This decision sets the policy and schema markers. The reader changes,
  fixture gate, effective-contract diff, dependency ranges and storage
  reconciliation are separate changes.
