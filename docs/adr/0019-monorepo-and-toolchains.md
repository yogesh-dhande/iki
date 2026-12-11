# 0019. Monorepo with uv, pnpm and cargo workspaces and hardened CI

- Status: Accepted
- Date: 2026-11-09

## Context

Iki has a Python server, CLI, codegen and SDK; a TypeScript web host,
component library and SDK; and a Rust worker, protocol crate and WASM
parsers. All three share the specs in `spec/` and change together. Each
commit must pass full CI on its own and leave `main` deployable. CI also
builds the signed artifacts enterprises run (ADR 0017), so it is part of
the attack surface.

## Decision

All code lives in one repo, `ikisci/iki`, with one workspace per language.

- **Python**: a uv workspace. ruff for lint and format, mypy in strict mode,
  pytest. The server requires Python 3.14 or later, and development and server
  images use 3.14. The CLI, Python SDK, spec and codegen support Python 3.12 and
  newer. The plugin runtime supports Python 3.8 and newer. The pre-commit hook
  imports staged lab package modules on 3.12. CI and `make check-python`
  import those packages on 3.12 as well.
- **TypeScript**: a pnpm workspace on Node 24 LTS. TypeScript 6.0, ESLint
  10 with flat config and typescript-eslint, Prettier, and Vitest.
- **Rust**: a cargo workspace in `worker/` with a pinned toolchain.
  rustfmt, and clippy with warnings denied.
- **CI**: GitHub Actions.
  - Every third-party action is pinned by commit SHA, not by tag.
  - Each workflow requests the least token permissions it needs.
  - Workflows are linted with actionlint (correctness) and zizmor
    (security issues such as injection or excess permissions).
  - Light CI runs the API and repository contract checks on every code PR.
    Missing route coverage, stale schemas or migrations, and untracked live-test
    inputs fail before merge. The job uses the Python shard planner and plain
    shard setup. The broader Python suites also run these checks under their
    existing post-merge and nightly selection rules.
  - Post-merge and nightly Python browser jobs use the same browser installation,
    system-package cache, and trace upload. The suite and shard identify its
    artifact within each run attempt. Failed browser contexts are kept for three
    days, including when a test passes on retry.
  - Dependabot updates dependencies for every ecosystem, including the
    pinned actions, after a 7-day cooldown.
- **Dependencies**: all lockfiles are committed and CI installs from them
  exactly. Nothing released less than 3 days ago is locked, which blunts
  hijacked releases (usually caught and pulled within days): pnpm refuses
  such versions (`minimumReleaseAge`), uv resolves without them
  (`exclude-newer`), and CI checks every lockfile, including cargo's, which
  has no such setting. pnpm runs no dependency install scripts unless they
  are explicitly allowed, which blunts typosquatting.
- **Entry point**: `make check` runs exactly what CI runs, and one
  aggregate job ("CI passed") is the only required status check.

## Consequences

- Positive: a spec change and every generated type that depends on it land
  in one reviewed commit.
- Positive: strict linting and type checking from the first commit, so
  there is no later cleanup.
- Positive: SHA pinning and least-privilege tokens protect the pipeline
  that signs releases.
- Positive: testing the oldest and newest supported Python versions catches
  version-specific breakage.
- Negative: contributors need three toolchains installed.
- Negative: CI runs for several ecosystems on every commit, which costs
  time.
- Negative: SHA pins and Dependabot produce a steady stream of update PRs
  to review.
