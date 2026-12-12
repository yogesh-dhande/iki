# 0391. Plugin record tests run in the server

- Status: Accepted
- Date: 2026-12-12
- Extends: [0093](0093-plugin-action-tests-run-fixtures-through-the-worker.md)
  and [0094](0094-a-plugins-upgrade-is-tested-from-an-earlier-commit.md)

## Context

Plugin authors can check what an action proposes to write. A successful worker
proposal says little about what Iki will save, who can change a state, or
whom the server will notify. These outcomes depend on the installed types,
a project's grants and review choices, and the record's existing history.

## Decision

`iki plugin test` also reads `kind: RecordTest` documents under `tests/`.
Each describes a project with named people, their project and lab roles,
optional review choices, and ordered create, edit, state or sign steps.
Steps can name earlier records and fixture people in values. Authors can
assert a refusal, saved field values, revision and author, the signer's
recorded meaning, or whom a declared notification told.

Record tests use the same resolved plugin sources and compiled installation
as the upgrade harness. The CLI migrates a scratch PostgreSQL database once.
Each scenario runs in its own rolled-back transaction and calls the
server's record, review, signing and notification paths. The signing fixture
supplies fresh synthetic identity-provider evidence. The server still decides
whether that actor may sign, what the signature binds and whether the state
can change. Outbound delivery and background jobs are outside the scenario.

## Consequences

A lab can test its declarations and deployment pins with one command. Record
tests require the server tools and a PostgreSQL user that can create a scratch
database. Action fixtures still run on the worker and continue to check its
proposed effects.
