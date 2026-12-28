# Stored and exported formats

Start with the tag **in the document**. The version column identifies the
layout, independently of the Iki release that wrote it. A dash means there
is no separate version field. Where there is no published JSON Schema,
the shape link points to the definition in the writer or reader. A fixture
link points to saved bytes or to the test that makes an example.

The [frozen examples](../spec/tests/data/archives/README.md) include the
public keys to check them. [ADR 0428](adr/0428-frozen-examples-of-stored-formats.md)
describes how to add another generation.

## Published schemas

<!-- prettier-ignore -->
| Format | Tag or discriminator | Version | Schema or shape | Document | Fixture |
| --- | --- | --- | --- | --- | --- |
| action | `iki/v1`, `Action` | v1 | [Schema](../spec/src/iki_spec/schemas/action/v1.json) | [Spec](../spec/README.md) | [Test](../spec/tests/test_actions.py) |
| action-test | `iki/v1`, `ActionTest` | v1 | [Schema](../spec/src/iki_spec/schemas/action-test/v1.json) | [Spec](../spec/README.md) | [Test](../spec/tests/test_action_tests.py) |
| api-price | `iki/v1`, `ApiPrice` | v1 | [Schema](../spec/src/iki_spec/schemas/api-price/v1.json) | [Spec](../spec/README.md) | [Test](../spec/tests/test_compute.py) |
| bundle | `iki/v1`, `Bundle`, `bundle/v2` | v2 | [Schema](../spec/src/iki_spec/schemas/bundle/v2.json) | [ADR 0397](adr/0397-a-bundles-parts-stay-bounded-however-large-its-project.md) | [Example](../spec/tests/data/archives/first/project.tar.gz) |
| component | `iki/v1`, `Component` | v1 | [Schema](../spec/src/iki_spec/schemas/component/v1.json) | [Spec](../spec/README.md) | [Test](../spec/tests/test_components.py) |
| compute | `iki/v1`, `ComputeTemplate`, `EnvironmentBinding`, `EnvironmentImageBinding`, `ApiPrice` | v1 | [Schema](../spec/src/iki_spec/schemas/compute/v1.json) | [Spec](../spec/README.md) | [Test](../spec/tests/test_compute.py) |
| compute-template | `iki/v1`, `ComputeTemplate` | v1 | [Schema](../spec/src/iki_spec/schemas/compute-template/v1.json) | [Spec](../spec/README.md) | [Test](../spec/tests/test_compute.py) |
| entity-type | `iki/v1`, `EntityType` | v1 | [Schema](../spec/src/iki_spec/schemas/entity-type/v1.json) | [Spec](../spec/README.md) | [Test](../spec/tests/test_validate.py) |
| entity-type-extension | `iki/v1`, `EntityTypeExtension` | v1 | [Schema](../spec/src/iki_spec/schemas/entity-type-extension/v1.json) | [Spec](../spec/README.md) | [Test](../spec/tests/test_validate.py) |
| environment | `iki/v1`, `Environment` | v1 | [Schema](../spec/src/iki_spec/schemas/environment/v1.json) | [Spec](../spec/README.md) | [Test](../spec/tests/test_validate.py) |
| environment-binding | `iki/v1`, `EnvironmentBinding` | v1 | [Schema](../spec/src/iki_spec/schemas/environment-binding/v1.json) | [Spec](../spec/README.md) | [Test](../spec/tests/test_compute.py) |
| environment-image-binding | `iki/v1`, `EnvironmentImageBinding` | v1 | [Schema](../spec/src/iki_spec/schemas/environment-image-binding/v1.json) | [Spec](../spec/README.md) | [Test](../spec/tests/test_compute.py) |
| field | Embedded | v1 | [Schema](../spec/src/iki_spec/schemas/field/v1.json) | [Spec](../spec/README.md) | [Test](../spec/tests/test_validate.py) |
| field-group | `iki/v1`, `FieldGroup` | v1 | [Schema](../spec/src/iki_spec/schemas/field-group/v1.json) | [Spec](../spec/README.md) | [Test](../spec/tests/test_field_groups.py) |
| list | `iki/v1`, `Vocabulary`, `List` | v1 | [Schema](../spec/src/iki_spec/schemas/list/v1.json) | [Spec](../spec/README.md) | [Test](../spec/tests/test_lists.py) |
| manifest | `iki/v1`, `Plugin`, `EntityType`, `EntityTypeExtension`, `Vocabulary`, `List`, `FieldGroup`, `Action`, `Environment`, `Workflow`, `Trigger`, `Component`, `ActionTest`, `RecordTest`, `ReviewProcedure`, `Starter` | v1 | [Schema](../spec/src/iki_spec/schemas/manifest/v1.json) | [Spec](../spec/README.md) | [Test](../spec/tests/test_validate.py) |
| move | `iki/v1`, `Move` | v1 | [Schema](../spec/src/iki_spec/schemas/move/v1.json) | [ADR 0380](adr/0380-a-deployments-work-moves-project-by-project-under-one-signed-move.md) | [Test](../server/tests/test_moves.py) |
| plugin | `iki/v1`, `Plugin` | v1 | [Schema](../spec/src/iki_spec/schemas/plugin/v1.json) | [Spec](../spec/README.md) | [Test](../spec/tests/test_validate.py) |
| plugin-lock | `iki/v1`, `PluginLock` | v1 | [Schema](../spec/src/iki_spec/schemas/plugin-lock/v1.json) | [Spec](../spec/README.md) | [Example](../deploy/dev/plugins.lock.yaml) |
| record-test | `iki/v1`, `RecordTest` | v1 | [Schema](../spec/src/iki_spec/schemas/record-test/v1.json) | [Spec](../spec/README.md) | [Test](../spec/tests/test_validate.py) |
| review-procedure | `iki/v1`, `ReviewProcedure` | v1 | [Schema](../spec/src/iki_spec/schemas/review-procedure/v1.json) | [Spec](../spec/README.md) | [Test](../spec/tests/test_procedures.py) |
| rule | Embedded | v1 | [Schema](../spec/src/iki_spec/schemas/rule/v1.json) | [Spec](../spec/README.md) | [Test](../spec/tests/test_rules.py) |
| run-input | `iki/v1`, `RunInput` | v1 | [Schema](../spec/src/iki_spec/schemas/run-input/v1.json) | [Spec](../spec/README.md) | [Test](../spec/tests/test_action_helper.py) |
| run-output | `iki/v1`, `RunOutput` | v1 | [Schema](../spec/src/iki_spec/schemas/run-output/v1.json) | [Spec](../spec/README.md) | [Test](../spec/tests/test_action_helper.py) |
| run-spec | `format_version` | v1 | [Schema](../spec/src/iki_spec/schemas/run-spec/v1.json) | [ADR 0413](adr/0413-a-stored-declaration-leaves-out-what-is-at-its-default.md) | [Example](../server/tests/data/stored-declarations/v1/action-run.spec.json) |
| settings | Embedded | v1 | [Schema](../spec/src/iki_spec/schemas/settings/v1.json) | [Spec](../spec/README.md) | [Test](../spec/tests/test_validate.py) |
| setup-input | `iki/v1`, `SetupInput` | v1 | [Schema](../spec/src/iki_spec/schemas/setup-input/v1.json) | [Spec](../spec/README.md) | [Test](../server/tests/test_setup_builds.py) |
| starter | `iki/v1`, `Starter` | v1 | [Schema](../spec/src/iki_spec/schemas/starter/v1.json) | [Spec](../spec/README.md) | [Test](../spec/tests/test_starters.py) |
| trigger | `iki/v1`, `Trigger` | v1 | [Schema](../spec/src/iki_spec/schemas/trigger/v1.json) | [Spec](../spec/README.md) | [Test](../spec/tests/test_triggers.py) |
| unit | Embedded | v1 | [Schema](../spec/src/iki_spec/schemas/unit/v1.json) | [Spec](../spec/README.md) | [Test](../spec/tests/test_units.py) |
| workflow | `iki/v1`, `Workflow` | v1 | [Schema](../spec/src/iki_spec/schemas/workflow/v1.json) | [Spec](../spec/README.md) | [Test](../spec/tests/test_workflows.py) |

## Evidence and exports

<!-- prettier-ignore -->
| Format | Tag or discriminator | Version | Schema or shape | Document | Fixture |
| --- | --- | --- | --- | --- | --- |
| Inspection pack and PDF copies | `bundle/v2`, `inspection.ndjson` | v2 | [Shape](../server/src/iki_server/bundles/inspection_evidence.py) | [ADR 0343](adr/0343-inspection-copies-use-the-packs-frozen-evidence.md) | [Example](../spec/tests/data/archives/first/inspection.tar.gz) |
| Move receipt | `MoveReceipt` | — | [Shape](../server/src/iki_server/bundles/moves.py) | [ADR 0380](adr/0380-a-deployments-work-moves-project-by-project-under-one-signed-move.md) | [Test](../server/tests/test_moves.py) |
| Signature | `iki/signature/v1` | v1 | [Shape](../spec/src/iki_spec/bundles/proof.py) | [ADR 0126](adr/0126-an-electronic-signature-is-bound-to-the-revision-it-signs.md) | [Example](../spec/tests/data/archives/first/project.tar.gz) |
| Signed content | `iki/signed-content/v3` | v3 | [Shape](../spec/src/iki_spec/bundles/proof.py) | [ADR 0126](adr/0126-an-electronic-signature-is-bound-to-the-revision-it-signs.md) | [Example](../spec/tests/data/archives/first/project.tar.gz) |
| Read-through | `iki/read-through/v1` | v1 | [Shape](../spec/src/iki_spec/bundles/proof.py) | [ADR 0148](adr/0148-a-signature-reads-its-record-through-what-migrations-did-since.md) | [Example](../spec/tests/data/archives/first/report.json) |
| History change | `iki/history-change/v1` | v1 | [Shape](../server/src/iki_server/plugins/models.py) | [ADR 0148](adr/0148-a-signature-reads-its-record-through-what-migrations-did-since.md) | [Test](../server/tests/test_signature_migrations.py) |
| Report JSON and evidence in HTML | `iki/signed-report/v1` | v1 | [Shape](../server/src/iki_server/entities/signed_reports.py) | [ADR 0171](adr/0171-a-types-records-export-as-files-iki-writes-from-its-fields.md) | [Example](../spec/tests/data/archives/first/report.json) |
| Certificate of analysis | `iki/coa/v3` | v3 | [Shape](../plugins/qc_release/scripts/qc_release.py) | [ADR 0320](adr/0320-a-lot-is-released-on-its-final-certificate-and-never-with-an-open-investigation.md) | [Test](../server/tests/test_qc_release_workflow.py) |
| Certificate of analysis evidence | `iki/coa-evidence/v3` | v3 | [Shape](../plugins/qc_release/scripts/qc_release.py) | [ADR 0320](adr/0320-a-lot-is-released-on-its-final-certificate-and-never-with-an-open-investigation.md) | [Test](../server/tests/test_qc_release_workflow.py) |
| Audit event and log copy | `iki.audit`, `event_sha256` | — | [Shape](../server/src/iki_server/audit/log.py) | [ADR 0423](adr/0423-a-copy-of-the-audit-log-reconciles-by-event-id.md) | [Example](../spec/tests/data/archives/first/audit-log.ndjson) |
| Activity CSV | Header | — | [Shape](../server/src/iki_server/audit/exports.py) | [ADR 0423](adr/0423-a-copy-of-the-audit-log-reconciles-by-event-id.md) | [Test](../server/tests/test_activity_exports.py) |
| Record trail CSV | Header | — | [Shape](../server/src/iki_server/api/trails.py) | [ADR 0423](adr/0423-a-copy-of-the-audit-log-reconciles-by-event-id.md) | [Test](../server/tests/test_audit_trail.py) |
| Record files | FASTA, GenBank, SDF or ZIP | — | [Shape](../server/src/iki_server/entities/record_exports.py) | [ADR 0171](adr/0171-a-types-records-export-as-files-iki-writes-from-its-fields.md) | [Test](../server/tests/test_record_exports.py) |
| Search CSV | Header | — | [Shape](../server/src/iki_server/entities/search_exports.py) | [ADR 0175](adr/0175-a-searchs-results-download-as-csv-and-a-sequence-is-found-by-a-motif.md) | [Test](../server/tests/test_search_exports.py) |
| Blob | `blobs/sha256/` | — | [Shape](../server/src/iki_server/files/storage.py) | [ADR 0036](adr/0036-files-content-addressed-uploads.md) | [Example](../spec/tests/data/archives/first/project.tar.gz) |
| Record values and revisions | Type and schema version | — | [Shape](../server/src/iki_server/entities/models.py) | [ADR 0378](adr/0378-a-whole-project-moves-in-its-bundle-with-its-history.md) | [Example](../spec/tests/data/archives/first/project.tar.gz) |
| Notebook body and edit | `edits.ndjson` | — | [Shape](../spec/src/iki_spec/core/groups/notebook_document.yaml) | [ADR 0378](adr/0378-a-whole-project-moves-in-its-bundle-with-its-history.md) | [Example](../spec/tests/data/archives/first/project.tar.gz) |
| Notebook run snapshot | `snapshots.ndjson` | — | [Shape](../server/src/iki_server/entities/notebook_references.py) | [ADR 0378](adr/0378-a-whole-project-moves-in-its-bundle-with-its-history.md) | [Test](../server/tests/test_notebook_references.py) |
| Computed values | Evaluator digest | — | [Shape](../server/src/iki_server/entities/computing.py) | [ADR 0419](adr/0419-a-computed-value-names-the-evaluator-that-worked-it-out.md) | [Test](../spec/tests/test_computed.py) |
| Identity digest | `v` | 2 | [Shape](../spec/src/iki_spec/identity.py) | [ADR 0138](adr/0138-an-identity-reads-sequences-and-sets-of-parts-as-what-they-are.md) | [Test](../spec/tests/test_identity.py) |
| Storage label | `IKI:` and UUID hex | — | [Shape](../server/src/iki_server/storage/scan_identity.py) | [Spec](../spec/README.md) | [Test](../server/tests/test_storage_scan_identity.py) |
| Webhook | `payload_version` | 1 | [Shape](../server/src/iki_server/webhooks/events.py) | [ADR 0031](adr/0031-signed-webhooks.md) | [Test](../server/tests/test_webhook_contract.py) |

## Builds, operations and recovery

<!-- prettier-ignore -->
| Format | Tag or discriminator | Version | Schema or shape | Document | Fixture |
| --- | --- | --- | --- | --- | --- |
| Compiled manifest | `apiVersion` and `format_version` | 1 | [Shape](../codegen/src/iki_codegen/build.py) | [ADR 0413](adr/0413-a-stored-declaration-leaves-out-what-is-at-its-default.md) | [Example](../server/tests/data/stored-declarations/v1/manifest.json) |
| Deployment baseline | `format_version` | 1 | [Shape](../server/src/iki_server/plugins/baseline.py) | [ADR 0413](adr/0413-a-stored-declaration-leaves-out-what-is-at-its-default.md) | [Example](../server/tests/data/stored-declarations/v1/plugin-baseline.json) |
| Workflow run and step specs | `format_version` | 1 | [Shape](../server/src/iki_server/runs/workflows.py) | [ADR 0413](adr/0413-a-stored-declaration-leaves-out-what-is-at-its-default.md) | [Example](../server/tests/data/stored-declarations/v1/workflow-run.spec.json) |
| Setup build spec | Setup declaration | — | [Shape](../server/src/iki_server/runs/setups.py) | [ADR 0075](adr/0075-environment-setup-builds-and-managed-volumes.md) | [Test](../server/tests/test_setup_builds.py) |
| Plugin writer | `iki_abi` | 1 | [Shape](../spec/src/iki_spec/writers/abi.py) | [ADR 0230](adr/0230-plugins-write-export-formats-in-a-wasm-sandbox.md) | [Test](../spec/tests/test_writer_abi.py) |
| Migration operations and anchors | Introduction release | — | [Schema](../spec/src/iki_spec/migration_api.json) | [ADR 0296](adr/0296-plugin-migrations-use-ikis-operations-and-depend-on-release-anchors.md) | [Test](../spec/tests/test_migration_api.py) |
| Worker egress | `iki/egress/v1` | v1 | [Shape](../server/src/iki_server/runs/egress.py) | [ADR 0053](adr/0053-runs-reach-the-internet-through-an-egress-proxy.md) | [Test](../server/tests/test_egress.py) |
| Deployment preflight | `iki.deployment-preflight/v1`, seal `iki/deployment-preflight/v1` | v1 | [Shape](../server/src/iki_server/plugins/upgrade_preflight.py) | [ADR 0350](adr/0350-deployment-preflight-checks-one-upgrade-hop.md) | [Test](../server/tests/test_upgrade_preflight.py) |
| Usage export | `iki.usage/v1` | v1 | [Shape](../server/src/iki_server/usage/journal.py) | [ADR 0345](adr/0345-operators-can-replay-deployment-usage.md) | [Test](../server/tests/test_usage_export.py) |
| Recovery evidence | `iki/recovery-point/v1` | v1 | [Shape](../server/src/iki_server/core/recovery.py) | [ADR 0344](adr/0344-deployment-migrations-start-from-a-verified-recovery-point.md) | [Test](../server/tests/test_recovery_point.py) |
| External effect receipt | `version` | 1 | [Shape](../server/src/iki_server/core/recovery_receipts.py) | [ADR 0418](adr/0418-a-recovery-receipt-a-later-release-wrote-is-read.md) | [Test](../server/tests/test_recovery_authority.py) |
| Cutover report | `iki.database-cutover-report/v1` | v1 | [Shape](../server/src/iki_server/core/database_cutover.py) | [ADR 0353](adr/0353-database-cutover-seals-one-source-position.md) | [Test](../server/tests/test_database_cutover.py) |
| Cutover seal | `iki.database-cutover-seal/v1` | v1 | [Shape](../server/src/iki_server/core/database_cutover.py) | [ADR 0353](adr/0353-database-cutover-seals-one-source-position.md) | [Test](../server/tests/test_database_cutover.py) |
| Rollback point | `iki.rollback-point/v1` | v1 | [Shape](../server/src/iki_server/core/rollback.py) | [ADR 0344](adr/0344-deployment-migrations-start-from-a-verified-recovery-point.md) | [Test](../server/tests/test_rollback.py) |
| Release manifest | `schema_version` | 1 | [Shape](../scripts/ci/release_manifest.py) | [ADR 0424](adr/0424-an-installation-keeps-the-proof-of-each-release-it-runs.md) | [Example](../worker/crates/iki-release/tests/fixtures/iki-release-manifest.json) |
| Installation plan | `schema_version` | 1 | [Shape](../deploy/installer/install.py) | [ADR 0360](adr/0360-a-signed-installer-runs-iki-on-one-machine.md) | [Test](../scripts/ci/tests/test_installer_install.py) |
| Installer recovery point and evidence | `schema_version` | 1 | [Shape](../deploy/installer/backup.py) | [ADR 0360](adr/0360-a-signed-installer-runs-iki-on-one-machine.md) | [Test](../scripts/ci/tests/test_installer_backup.py) |

## Additional files and interfaces

<!-- prettier-ignore -->
| Format | Tag or discriminator | Version | Schema or shape | Document | Fixture |
| --- | --- | --- | --- | --- | --- |
| Run creates and staged lines | `creates.ndjson` | — | [Shape](../server/src/iki_server/runs/imports.py) | [ADR 0056](adr/0056-bulk-imports.md) | [Test](../server/tests/test_run_imports.py) |
| Run checkpoint | Uncompressed tar | — | [Shape](../server/src/iki_server/runs/queue.py) | [Spec](../spec/README.md) | [Test](../server/tests/test_run_checkpoints.py) |
| Run logs and artifacts | Text or original bytes | — | [Shape](../server/src/iki_server/runs/models.py) | [Spec](../spec/README.md) | [Test](../server/tests/test_worker_e2e.py) |
| Signed key bindings and dates | `signing_keys` | — | [Shape](../server/src/iki_server/signatures/signing_keys.py) | [ADR 0425](adr/0425-every-signing-key-is-kept-with-its-dates.md) | [Example](../spec/tests/data/archives/first/project.tar.gz) |
| Public bundle keys | `ed25519:` | — | [Shape](../spec/src/iki_spec/bundles/keys.py) | [ADR 0425](adr/0425-every-signing-key-is-kept-with-its-dates.md) | [Example](../spec/tests/data/archives/first/trust.json) |
| Saved query | `searches.ndjson` | — | [Shape](../server/src/iki_server/searches/schema.py) | [ADR 0378](adr/0378-a-whole-project-moves-in-its-bundle-with-its-history.md) | [Test](../server/tests/test_saved_searches.py) |
| Spreadsheet input and template | CSV or XLSX | — | [Shape](../server/src/iki_server/api/sheets.py) | [Spec](../spec/README.md) | [Test](../server/tests/test_spreadsheet_imports.py) |
| Lineage CSV | Header | — | [Shape](../server/src/iki_server/api/graph.py) | [Spec](../spec/README.md) | [Test](../server/tests/test_graph.py) |
| Cost records CSV | Header | — | [Shape](../server/src/iki_server/api/costs.py) | [Spec](../spec/README.md) | [Test](../server/tests/test_run_costs.py) |
| Structure file | MOL | — | [Shape](../server/src/iki_server/entities/exports.py) | [ADR 0171](adr/0171-a-types-records-export-as-files-iki-writes-from-its-fields.md) | [Test](../server/tests/test_entity_exports.py) |
| Print labels | ZPL, Data Matrix or Code 128 | — | [Shape](../web/app/src/labels.tsx) | [Spec](../spec/README.md) | [Example](../web/app/src/labels.test.tsx) |
| QA configuration | `schema_version` | 1 | [Shape](../server/src/iki_server/api/qa.py) | [Spec](../spec/README.md) | [Test](../server/tests/test_qa_configuration.py) |
| First-party lock | `iki/v1`, `PluginLock` | v1 | [Shape](../scripts/ci/first_party_lock.py) | [ADR 0357](adr/0357-stock-deployments-record-an-explicit-empty-plugin-lock.md) | [Example](../deploy/config-template/deployments/production/plugins.lock.yaml) |
| Release signature | Sigstore bundle | — | [Shape](../scripts/ci/release_manifest.py) | [ADR 0424](adr/0424-an-installation-keeps-the-proof-of-each-release-it-runs.md) | [Example](../worker/crates/iki-release/tests/fixtures/iki-release-manifest.json.sigstore.json) |
| Installer dependency pins | `schema_version` | 1 | [Shape](../scripts/ci/package_installer.py) | [ADR 0360](adr/0360-a-signed-installer-runs-iki-on-one-machine.md) | [Example](../deploy/installer/dependencies.json) |
| Installer preflight | `schema_version` | 1 | [Shape](../deploy/installer/preflight.py) | [ADR 0360](adr/0360-a-signed-installer-runs-iki-on-one-machine.md) | [Test](../scripts/ci/tests/test_installer_preflight.py) |
| Personal guest state | `schema_version` | 1 | [Shape](../worker/crates/iki-personal/src/personal.rs) | [ADR 0360](adr/0360-a-signed-installer-runs-iki-on-one-machine.md) | [Example](../worker/crates/iki-personal/src/personal.rs) |
| Installer settings | `schema_version` | 1 | [Shape](../server/src/iki_server/core/installer_settings.py) | [ADR 0360](adr/0360-a-signed-installer-runs-iki-on-one-machine.md) | [Test](../server/tests/test_installer_settings.py) |
| Installer upgrades | `schema_version` | 1 | [Shape](../server/src/iki_server/core/installer_upgrades.py) | [ADR 0360](adr/0360-a-signed-installer-runs-iki-on-one-machine.md) | [Test](../server/tests/test_installer_upgrades.py) |
| Cloud recovery files | Object versions and inventory | — | [Shape](../server/src/iki_server/core/recovery_files.py) | [disaster-recovery](disaster-recovery.md) | [Test](../server/tests/test_recovery_files.py) |
| Standby and authority records | Storage generation | — | [Shape](../server/src/iki_server/core/recovery_authority.py) | [recovery-standby](recovery-standby.md) | [Test](../server/tests/test_recovery_standby.py) |
| API description | `openapi` | 3.1.0 | [Schema](../web/packages/sdk/openapi.json) | [ADR 0421](adr/0421-programs-and-agents-share-the-api-contract.md) | [Test](../server/tests/test_openapi_compat.py) |
| Worker API description | `openapi` | 3.1.0 | [Schema](../worker/crates/iki-protocol/worker-openapi.json) | [ADR 0010](adr/0010-single-rust-worker.md) | [Test](../server/tests/test_worker_e2e.py) |
