# 0016. Versioned specs, codemods, deprecation policy and LTS lines

- Status: Accepted (amended by [0293](0293-a-plugin-made-for-one-iki-release-keeps-working-on-the-next.md) for provisional keys and the codemod gate, and by [0383](0383-plugin-contracts-keep-their-meaning-across-releases.md) for support windows, and by [0394](0394-an-lts-line-lasts-24-months-and-upgrades-to-the-next.md) for how long an LTS line lasts and how it upgrades, and by [0411](0411-deprecated-interfaces-stay-through-an-lts-line.md) for the public API window)
- Date: 2026-11-09

## Context

Enterprises build their own plugins against Iki's specs and run their own
deployments. Many cannot upgrade on Iki's schedule because of validation
requirements, change freezes or limited staff. They still need security
fixes. Plugin authors need to know which spec a manifest targets and how to
move to the next one.

## Decision

- Source manifests carry `apiVersion: iki/v1`. The JSON Schemas live
  in `spec/` and are published at URLs such as
  `https://ikisci.org/schemas/plugin/v1`.
- The build checks each plugin's `apiVersion` against the platform.
- Plugin dependency constraints are expressed against entity **schema
  versions**, not git SHAs, because SHAs cannot be ordered.
- `iki plugin upgrade` will apply codemods that move plugin source to a
  newer form. [ADR 0293](0293-a-plugin-made-for-one-iki-release-keeps-working-on-the-next.md)
  requires the runner before the first deprecation or provisional shape change.
- Deprecated forms remain readable in their version. Incompatible changes
  ship in a new version, with the overlap in [0383](0383-plugin-contracts-keep-their-meaning-across-releases.md).
- Iki publishes **LTS (long-term support) lines** that receive security
  backports. Enterprises can delay upgrades and still get patches. A new
  line starts each year, each is supported for 24 months from its first
  release, and each upgrades directly to the next, as [0394](0394-an-lts-line-lasts-24-months-and-upgrades-to-the-next.md) sets out.
- REST operations, parameters and fields, both SDKs, the CLI and MCP tools
  keep a deprecated form through the end of the first LTS line that
  includes its deprecation ([0411](0411-deprecated-interfaces-stay-through-an-lts-line.md)).
- The worker protocol supports version N-1, so workers and servers can be
  upgraded independently (ADR 0010).

## Consequences

- Positive: enterprises can plan upgrades and stay patched in between.
- Positive: plugin authors get a mechanical upgrade path instead of reading
  release notes and editing by hand.
- Positive: published schemas let editors and CI validate manifests
  offline.
- Negative: maintaining LTS branches and backporting fixes is ongoing
  work.
- Negative: supporting overlapping readers adds release fixtures and
  compatibility tests.
- Negative: every spec change needs a compatibility decision and, often,
  a codemod.
