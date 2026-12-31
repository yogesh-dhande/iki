---
name: iki-upgrade-plugin
description: Version and preflight a change to an installed Iki plugin, verify its migrations against old records, and prepare a release that preserves history.
---

# Upgrade an Iki plugin

Record the exact deployed plugin commit and dependency pins from the deployment lockfile. Keep the plugin's qualified name and existing migration files. Start from a Git revision that contains old `ActionTest` entities for representative records and values.

1. Edit the manifests and bump the plugin `version`. Increase each affected type's `schema_version` when what a record may hold changes, such as a new field or tightened rule. Review dependent plugins' schema ranges before releasing. Add optional fields first if old records have no value.
2. Validate using the intended dependency versions, and against the Iki release you're moving to. Replace each key the validator calls deprecated (`deprecated-key`) with the one it names: Iki keeps reading a deprecated key in v1, and new declarations use its replacement. Read the release notes for any provisional key you use (`provisional-key`). If you adopt a key from a newer release, raise `iki:` to start at it. Run `iki plugin makemigrations` interactively for a rename and confirm the intended pair. Mark removed fields `removed: true` so historical values remain readable. If you remove a state, give stored records a valid destination and review the effect on signed history. [Generated migrations](https://github.com/yogesh-dhande/iki/blob/main/docs/adr/0033-plugin-codegen-and-migrations.md) · [State migrations](https://github.com/yogesh-dhande/iki/blob/main/docs/adr/0121-a-plugin-cant-strand-records-in-a-state-it-removes.md)
3. Review the migration and test against the base commit. Set `PLUGIN` to the plugin directory, `BASE` to the deployed Git revision, and `IKI_TEST_DATABASE_URL` to an isolated PostgreSQL server where the test can create a scratch database. Run with a compatible `iki-worker` on `PATH` or in `IKI_WORKER`. The template has no external dependencies. For a lab plugin with dependencies, use `--lock` for the candidate's pins. The rehearsal reads committed dependencies at `BASE`. For dependencies outside the repository, give it the deployed lock with `--from-lock`.

```sh
iki plugin validate "$PLUGIN"
iki plugin makemigrations "$PLUGIN"
iki plugin test "$PLUGIN" --upgrade-from "$BASE"
```

For a plugin with external dependencies, set `CANDIDATE_LOCK` and
`BASELINE_LOCK` to the paths of the candidate and deployed lockfiles.

```sh
iki plugin test "$PLUGIN" --upgrade-from "$BASE" \
  --lock "$CANDIDATE_LOCK" --from-lock "$BASELINE_LOCK"
```

Use `iki.MigrateValues` for a backfill, in a migration made with `iki plugin makemigrations --empty`, with a reason, plugin version and migration name. The callback returns the columns to set on each historical model instance. A plugin migration imports only `iki_server.plugins.operations` and the standard library: there's no `RunPython` or `RunSQL`, so every changed record gets a revision. If validation says a migration depends on a newer Iki's anchor than `iki:` admits, raise `iki:` to that release or make the migration with the oldest Iki you support. Add `after` to a current `upgrade: true` fixture to check the exact values on each sample, for example `after: { sample: [{ notes: S1 }] }`. A newly added field taking its manifest default needs no `after`. [Backfill example](https://github.com/yogesh-dhande/iki/blob/main/spec/README.md#backfilling-values)

Review every new migration as schema or data. Split mixed changes before running the upgrade test. If a backfill needs random values, the clock, session state or generated UUIDs, add a nullable column in a schema migration, fill it in a data migration and tighten the constraint in a later schema migration. Keep deterministic defaults and casts in schema migrations. Declare `hints={"iki_migration_kind": "schema"}` or `hints={"iki_migration_kind": "data"}` on each `iki.RunSQL`, including the effect of its reverse statement. Test against the deployed version with existing records. [Migration policy](https://github.com/yogesh-dhande/iki/blob/main/spec/README.md#keep-schema-and-data-changes-in-separate-migrations)

Read the upgrade output and confirm that it created representative samples, moved them forward with history intact and rolled them back with their previous values. Before the slow step, it lists the samples by type and names each changed type that no sample is of. Give such a type an action test whose inputs are complete records, marked `upgrade: true`. Add an explicit migration test when the base action fixtures don't cover important existing values or a signed revision. [Upgrade test contract](https://github.com/yogesh-dhande/iki/blob/main/docs/adr/0094-a-plugins-upgrade-is-tested-from-an-earlier-commit.md)

## Preflight the candidate and release

Select the deployment to check with the Iki SDK sign-in or `IKI_URL` and an all-project `IKI_TOKEN` with the `read` and `admin` scopes. Run as an Org Admin with read access to every project, including archived projects. Set `SKILL_DIR` to this skill directory and `PLUGIN_NAME` to the qualified plugin name. The script takes dependency directories as positional arguments. It uses `iki plugin build` to write a temporary compiled package, then runs `iki plugin preflight` with its `manifest.json`.

```sh
sh "$SKILL_DIR/scripts/build-and-preflight.sh" "$PLUGIN_NAME" "$PLUGIN"
```

Record the candidate and configuration revisions from the report. Exit 0 is clear, exit 1 calls for review of findings or incomplete sample coverage, and exit 2 is an input, connection or access error, a candidate that doesn't build among them. Resolve incompatible existing records through a reviewed migration or remediation plan and rerun the check. For a promotion, run preflight using the manifest built with the deployment's actual settings and pinned dependencies. [Preflight and promotion](https://github.com/yogesh-dhande/iki/blob/main/deploy/config-template/README.md#how-a-change-reaches-a-deployment)

Commit the version, schema, new migration, tests and upgrade notes together. Keep previous releases and their commit pins available. Document any intentional one-way migration and the recovery path before release. Once the change is approved, release the tested commit and update the deployment's lockfile through its normal promotion process. For a first-party plugin, include the updated tree list from `make first-party`.

## Worked example in Iki DNA

The [library annotation upgrade](https://github.com/yogesh-dhande/iki/commit/e1dd443ff4d2b4e909c363330a95a15b7ceb7bde) adds optional `library_features` and `library_annotated_with` to [DNASequence](https://github.com/yogesh-dhande/iki/blob/main/plugins/dna/types/dna_sequence.yaml). Its [manifest](https://github.com/yogesh-dhande/iki/blob/main/plugins/dna/plugin.yaml) moved from 0.11.0 to 0.12.0 and the type's schema from 3 to 4. Its [migration](https://github.com/yogesh-dhande/iki/blob/e1dd443ff4d2b4e909c363330a95a15b7ceb7bde/plugins/dna/migrations/0002_library_annotation.py) added nullable columns to the current and historical models; it predates ADR 0296, and `iki plugin makemigrations` now writes the same change as `iki.AddField` operations depending on the release anchor. Existing records keep their prior values until an annotation is produced.

In an Iki checkout, set `BASE` to `e1dd443f^` to test that release transition. In the source environment, [build Iki's shared Wasm](https://github.com/yogesh-dhande/iki/blob/main/scripts/build-wasm.sh), which also builds the measurement module used by DNA action fixtures. On a staging deployment loaded with earlier records, build and preflight the proposed `iki/dna` manifest and confirm no old record requires the new values.

```sh
iki plugin test plugins/dna --upgrade-from "$BASE"
sh "$SKILL_DIR/scripts/build-and-preflight.sh" iki/dna plugins/dna
```
