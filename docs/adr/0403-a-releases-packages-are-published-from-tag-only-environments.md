# 0403. A release's packages are published from tag-only environments, by jobs that build nothing

- Status: Accepted
- Amended by [0422](0422-the-sdks-and-cli-ship-with-the-api.md)
- Date: 2026-12-25
- Amends: [0191](0191-web-components-are-published-by-entry-point.md) (how
  the npm packages are published),
  [0230](0230-plugins-write-export-formats-in-a-wasm-sandbox.md) (how
  `iki-writer` is published) and
  [0288](0288-plugins-share-readers-from-the-runtime-each-release-ships.md)
  (the `pypi` environment is one of three)

## Context

Each tagged release publishes three kinds of package with no stored token,
by each registry's trusted publishing: `@ikisci/component`, `science` and
`ui` to npm, `iki-plugin-runtime` to PyPI, and `iki-writer` to crates.io.
Each registry trusts `release.yml`'s GitHub identity (`id-token`), the same
identity Sigstore names in the signatures the worker and the installer check.
A job holding it can publish and sign as the release. A job that builds and
tests a package runs that package's dependencies' build and test code.

## Decision

**A job that holds the release's identity builds and tests nothing.** It
signs, attests or publishes what a job without the identity built and
checked:

- npm: the `npm` job installs, builds, tests and packs each package with
  `contents: read`, checks the tarball with `npm publish --dry-run`, and hands
  it on as an artifact. `publish-npm` holds `id-token` and nothing else, and
  runs `npm publish` on that tarball alone, with no checkout.
- PyPI: `plugin-runtime` builds the wheel twice and compares it;
  `publish-plugin-runtime` publishes it.
- crates.io: `iki-writer` packages the crate in the writer builder and checks
  it against its committed checksum; `publish-iki-writer` packages it again
  there, checks it, publishes it, and checks the crate crates.io serves.

A CI test reads every job of `release.yml` and `publish.yml` that holds
`id-token` and refuses one that runs a package manager's install, build, run
or test, apart from the release manifest's own small dependency group.

**Each registry trusts one environment, which only `v*` tags deploy to**:
`npm`, `pypi` and `crates-io`. Each registry's trusted publisher names this
repository, `release.yml` and that environment, so a workflow edited on a
branch and dispatched can't publish. The publishing jobs run only for a
tag's push.

## Consequences

- Positive: no dependency's build or test code runs where it could publish a
  package or sign as the release.
- Positive: publishing from a branch needs both a tag rule changed in the
  repository's settings and the registry's publisher changed, not just an
  edited workflow.
- Negative: each package is uploaded once more as an artifact, and the npm
  packages publish a few minutes later in the release.
- Negative: the environments and each registry's trusted publisher are set
  outside the repository, once, before the first tagged release.

## Alternatives considered

- **Drop `id-token` from the build step alone.** Permissions are a job's,
  not a step's: the identity is available to every step of a job that holds
  it.
- **Publish crates.io's package from the artifact.** `cargo publish` packages
  from the source, so the publishing job packages again in the same builder
  and checks the same committed checksum.
