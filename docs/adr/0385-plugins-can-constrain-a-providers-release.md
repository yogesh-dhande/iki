# 0385. Plugins can constrain a provider's release

- Status: Accepted
- Date: 2026-12-11
- Implements the dependency policy of [0383](0383-plugin-contracts-keep-their-meaning-across-releases.md)
- Refines [0095](0095-a-plugin-says-which-iki-it-works-with-and-versions-its-changes.md) and [0298](0298-a-plugin-can-run-its-dependencies-actions.md)

## Context

A workflow can still bind to the same action after a change to its effects.
A lab needs to say which releases it has tested. Migrations cannot tell us
when behavior changed.

## Decision

The [v1 plugin schema](../../spec/src/iki_spec/schemas/plugin/v1.json)
adds an optional string under each dependency.

```yaml
dependencies:
  acme/tools:
    version: ">=1.2,<2"
    types: { Sample: ">=3" }
    groups: { Reading: 2 }
```

All comparisons must hold. Use `==`, `!=`, `>=`, `>`, `<=` or `<` with one
to three decimal numbers, separated by dots, without leading zeroes.
Missing numbers are zero. Ranges take at most 200 characters, admit only
stable SemVer releases and ignore build metadata. Omission, including
`{}`, still requires the provider and adds no release check. Type ranges
and exact field-group pins apply independently. Compiled manifests and
baselines omit an empty `dependency_versions` map and read its absence as empty.

`iki plugin validate` checks the supplied directories. `iki deploy build`
checks each consumer against the one provider selected by the lockfile.
Core comes from Iki. Every consumer must accept the same release. The build
still records the exact commit and artifact. A bad range points to
`dependencies.acme/tools.version` with an example. A mismatch reports
`acme/lab requires acme/tools >=1.2,<2, but the selected version is 2.0.0`
(`dependency-plugin-version`). Pin a matching release or test the consumer
before changing the range.

Plugin preflight replaces one manifest in the saved deployment.
`iki deploy build --baseline FILE`, deployment preflight and apply check the
whole proposal, including unchanged consumers. For providers with a range
they compare the deployed and proposed contracts from older to newer, even
on rollback. Deployment preflight refuses an incompatible dependency with
`plugin_dependency_incompatible`. Acknowledging record findings cannot
override it. `iki plugin test --upgrade-from` checks the plugin's own
earlier commit even without consumers. It also checks ranged dependencies
against the earlier sources from the base commit or `--from-lock`.

A break requires the next major release or later, or at least the next
minor while the major is zero. The diagnostic names the change and suggests
restoring the contract or releasing the required version.

**A range must not span a breaking change.** If the comparison finds a
break at 2.0, a consumer declaring `>=1.2` is refused even though 2.0
satisfies it. Cap the old range at `<2` and keep a 1.x provider, or test
and release the consumer with `>=2`. The boundary is the newer provider's
major line (minor for 0.x). Excluding one patch still leaves the range
invalid if it admits releases on both sides. A compatible change needs no cap.

Removing or renaming any of the following declarations breaks compatibility.

- **Actions** keep existing input and parameter contracts, including defaults,
  effects, calculations, launch checks, required settings, project calendar,
  API use, determinism and artifact patterns. New required arguments and
  lost metrics break callers. Optional arguments and new metrics can be added.
- **Lab roles** keep their qualified name and declared distinction from
  shared roles. Labels and descriptions can change.
- **Review procedures** keep each published `name@version` immutable even
  across major releases. Publish changed procedures under a new integer
  version. Removing an active version leaves installed history intact.
- **Components** keep their element, placements and searches, entity and
  selection contracts and offered actions. They can add placements and offers
  and replace the bundle under the existing frame protocol.

## Consequences

The check compares declarations conservatively. It can flag a widening
that the author considers safe. It cannot see behavior inside commands or
JavaScript. Authors still test the supported combinations and version
behavior changes. Existing run evidence and procedure pins keep their
original meaning.
