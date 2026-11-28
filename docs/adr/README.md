# Architecture Decision Records

An Architecture Decision Record (ADR) is a short document that captures one
significant design decision: the context that forced it, what we decided,
and what follows from it. ADRs explain _why_ Iki is built the way it is.
See [ADR 0001](0001-record-architecture-decisions.md) for why we keep them.

## Adding an ADR

1. Copy [`0000-template.md`](0000-template.md) to
   `NNNN-kebab-case-title.md`, where `NNNN` is the next unused number,
   zero-padded to four digits. Numbers are never reused.
2. Fill in the title (`# NNNN. Title`), status, date, and the Context,
   Decision and Consequences sections. Add Alternatives considered when you
   rejected a real option. Keep it short and plain.
3. Add a row to the index below.
4. Submit it for review with the change it governs, or on its own.

## Status values

- **Proposed**: under discussion, not yet in force.
- **Accepted**: in force.
- **Superseded by NNNN**: replaced by a later ADR. Keep the old file and
  link to the new one.

Accepted ADRs are not rewritten. To change a decision, write a new ADR that
supersedes the old one, and update the old one's status.

## Index

| ------------------------------------------------------------------------------------------------- | --------------------------------------------------------------------------------------------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------ |
| [0001](0001-record-architecture-decisions.md) | Record architecture decisions | Accepted |
| [0002](0002-single-tenant-deployments.md) | Single-tenant deployments: one organization, teams, projects | Accepted |
| [0003](0003-roles-and-permissions.md) | Fixed org and project roles with one permission service | Accepted |
| [0004](0004-backend-stack-django.md) | Backend stack: Django 6 with ninja, allauth, SCIM and OAuth toolkit | Accepted |
| [0005](0005-postgres-only-data-infrastructure.md) | Postgres as the only stateful service, plus S3 object storage | Accepted |
| [0006](0006-deploy-time-plugins-as-django-apps.md) | Deploy-time plugins compiled to Django apps | Accepted |
| [0007](0007-typed-table-per-type-entity-storage.md) | Typed table-per-type entity storage with history and provenance | Accepted (edit rules amended by [0297](0297-a-value-worked-out-from-a-records-own-values-is-a-computed-field.md)) |
| [0008](0008-archive-first-deletion-with-purge-and-tombstones.md) | Archive first; deletion is rare, explicit and leaves tombstones | Accepted |
| [0009](0009-compute-tiers-and-templates.md) | Four compute tiers, one job per worker, sized compute templates | Accepted (a Slurm cluster's worker holds many jobs, amended by [0133](0133-a-slurm-cluster-runs-container-tier-jobs-its-templates-place.md)) |
| [0010](0010-single-rust-worker.md) | One Rust worker binary for all tiers | Accepted |
| [0011](0011-workflows-and-triggers-in-core.md) | Workflows and triggers in core, on Iki's own DAG engine | Accepted |
| [0012](0012-ui-architecture.md) | UI: React host, deploy-time Web Components, apps as trusted compositions | Accepted |
| [0013](0013-agents-via-mcp-oauth-approvals.md) | Agents through MCP with OAuth 2.1 and human approvals | Accepted |
| [0014](0014-kubernetes-only-deployment.md) | Kubernetes-only deployment with Helm and reference OpenTofu modules | Accepted |
| [0015](0015-gitops-config-and-export-import-bundles.md) | GitOps configuration per deployment; data moves only in bundles | Accepted |
| [0016](0016-versioned-specs-compatibility-and-lts.md) | Versioned specs, codemods, deprecation policy and LTS lines | Accepted (amended by 0293) |
| [0017](0017-supply-chain-security.md) | Signed, attested artifacts verified at deploy time | Accepted |
| [0018](0018-collaboration-and-assistant-outside-core.md) | Collaboration and the in-app assistant stay out of core | Accepted |
| [0019](0019-monorepo-and-toolchains.md) | Monorepo with uv, pnpm and cargo workspaces and hardened CI | Accepted |
| [0020](0020-python-package-naming.md) | Python package names: `iki` belongs to the SDK | Accepted |
| [0021](0021-license-and-contribution-model.md) | Apache-2.0 license, maintainer-only contributions for now, one reviewed change per commit | Accepted |
| [0022](0022-seaweedfs-for-development-object-storage.md) | SeaweedFS replaces MinIO as the development S3 stand-in | Accepted |
| [0023](0023-sso-only-sign-in-and-setup-link-wizard.md) | Single sign-on only, set up through a one-time link | Accepted |
| [0024](0024-project-access-and-org-admin-boundaries.md) | Project access comes only from membership | Accepted |
| [0025](0025-append-only-audit-log-and-database-roles.md) | An append-only audit log, and an app role that can't change the schema | Accepted |
| [0026](0026-saml-and-scim-provisioning.md) | SAML sign-in, and SCIM provisioning that decides who has access | Accepted (links by stable ID or verified email, amended by [0151](0151-a-first-sign-in-links-by-what-the-provider-vouches-for.md)) |
| [0027](0027-rest-api-conventions-and-service-accounts.md) | REST API conventions, and service accounts | Accepted (preconditions amended by [0289](0289-a-change-names-the-revision-it-replaces-in-if-match.md); collections and filters amended by [0291](0291-every-collection-is-a-page-and-filters-share-one-glossary.md); problem codes amended by [0290](0290-every-problem-code-is-declared-and-described-by-its-code.md)) |
| [0028](0028-oauth-authorization-server.md) | Iki is its own OAuth 2.1 server; Org Admins approve apps; people choose scopes and projects | Accepted (project choice extended to the organization by [0152](0152-a-token-given-some-projects-acts-only-in-them.md)) |
| [0029](0029-react-web-app.md) | The web app: React pages served by Iki, beside server-rendered ones | Accepted |
| [0030](0030-tasks-live-updates-and-notifications.md) | Background tasks on Postgres, live updates over SSE, and notifications | Accepted (email choices amended by [0129](0129-types-declare-their-notifications.md)) |
| [0031](0031-signed-webhooks.md) | Signed webhooks, sent by the task runner and governed by Org Admins | Accepted |
| [0032](0032-plugin-manifest-spec-v1.md) | The iki/v1 plugin manifest spec, its validator, and UCUM units | Accepted |
| [0033](0033-plugin-codegen-and-migrations.md) | Plugins compiled to Django apps, and migrations that keep history | Accepted (a type's HRID prefix overridable per deployment, amended 2026-11-27; refined by 0293; refined by 0296) |
| [0034](0034-deployment-lockfile-and-plugin-builds.md) | Each deployment pins its plugins in a lockfile, and builds its own image | Accepted |
| [0035](0035-entity-revisions-provenance-and-edit-rules.md) | Every change is an append-only revision; edits name their revision; duplicates are reused | Accepted (duplicates and linking amended by [0115](0115-registries-keep-identities-projects-keep-records.md); computed fields amended by [0297](0297-a-value-worked-out-from-a-records-own-values-is-a-computed-field.md); preconditions amended by [0289](0289-a-change-names-the-revision-it-replaces-in-if-match.md)) |
| [0036](0036-files-content-addressed-uploads.md) | Files upload straight to object storage, are checked against their SHA-256, and are stored once | Accepted |
| [0037](0037-entity-search.md) | Entity search: typed JSON conditions, compiled to indexed SQL | Accepted |
| [0038](0038-core-plugin-app-and-collections.md) | The core plugin ships as an app in the server, starting with collections | Accepted |
| [0039](0039-first-party-plugins-and-the-plugin-template.md) | First-party plugins live in this repository; labs start theirs from a template | Accepted |
| [0040](0040-action-and-environment-manifests.md) | Actions and environments are manifests; what they install is pinned | Accepted |
| [0041](0041-compute-templates-and-bindings.md) | Each deployment's compute is reviewed config, checked against its plugins | Accepted |
| [0042](0042-action-runs-and-jobs.md) | A run records what was asked; jobs are its attempts | Accepted |
| [0043](0043-workers-lease-jobs.md) | Workers pull jobs over HTTPS, with fenced leases | Accepted |
| [0044](0044-run-results-are-written-all-or-nothing.md) | A run's results are checked, then written all or nothing | Accepted |
| [0045](0045-run-quotas.md) | Compute admins set run quotas per organization, team or project | Accepted |
| [0046](0046-how-iki-worker-runs-a-command.md) | How iki-worker runs a command | Accepted (a Slurm cluster's worker holds many jobs, amended by [0133](0133-a-slurm-cluster-runs-container-tier-jobs-its-templates-place.md)) |
| [0047](0047-workers-run-only-the-code-a-run-was-launched-with.md) | Workers run only the plugin code a run was launched with | Accepted |
| [0048](0048-backend-workers-run-in-baked-isolated-pods.md) | Backend workers run in baked, isolated pods | Accepted |
| [0049](0049-mcp-tools-call-the-rest-api.md) | MCP tools call Iki's REST API in-process, as the agent | Accepted |
| [0050](0050-agents-runs-on-costly-tiers-wait-for-approval.md) | An agent's runs on costly tiers wait for the person's approval | Accepted |
| [0051](0051-the-python-sdk.md) | The Python SDK signs in as the person and keeps the API's shapes | Accepted |
| [0052](0052-imports-file-params-and-origins.md) | Imports take files as params, and say where what they make came from | Accepted |
| [0053](0053-runs-reach-the-internet-through-an-egress-proxy.md) | Runs reach the internet through an egress proxy, and only the hosts their action declares | Accepted |
| [0054](0054-run-secrets.md) | Runs get the secrets their action declares, from the deployment's secret manager, one job at a time | Accepted |
| [0055](0055-batches-and-packing.md) | Runs launched together share a batch, and a batchable action packs them into jobs | Accepted |
| [0056](0056-bulk-imports.md) | A run's creates can come from a file, checked in resumable chunks and written all at once | Accepted (duplicates amended by [0115](0115-registries-keep-identities-projects-keep-records.md)) |
| [0057](0057-reuse-reproduce-exactly-and-seeds.md) | Identical deterministic runs reuse results; any run can be reproduced exactly | Accepted |
| [0058](0058-workers-on-peoples-computers-sign-in-as-them.md) | A worker on someone's own computer signs in as them | Superseded by 0112 |
| [0059](0059-workers-fetch-plugin-code-and-build-environments.md) | Workers on people's computers fetch plugin code and build its environments | Accepted |
| [0060](0060-workers-update-themselves-to-signed-releases.md) | Workers on people's computers update themselves to signed releases | Accepted |
| [0061](0061-container-tier-runs-get-pods-of-their-own.md) | Container-tier runs get pods of their own, started by a provisioner | Accepted |
| [0062](0062-warm-pods-run-one-job-after-another-and-start-each-clean.md) | Warm pods run one job after another, and start each clean | Accepted |
| [0063](0063-the-cluster-admits-only-images-iki-signed-or-the-deployment-approved.md) | The cluster admits only images Iki signed or the deployment approved | Accepted |
| [0064](0064-a-runs-new-entities-can-refer-to-one-another.md) | A run's new entities can refer to one another | Accepted |
| [0065](0065-first-party-plugins-images-are-built-and-signed-like-ikis.md) | First-party plugins' images are built and signed like Iki's | Accepted |
| [0066](0066-a-run-reads-only-whats-in-its-project.md) | A run reads only what's in its project | Accepted |
| [0067](0067-a-project-can-keep-its-entities-to-itself.md) | A project can keep its entities to itself | Accepted (duplicates amended by [0115](0115-registries-keep-identities-projects-keep-records.md)) |
| [0068](0068-runs-keep-artifacts-for-a-while.md) | Runs keep artifacts for a while | Accepted |
| [0069](0069-checkpointable-runs-resume.md) | Checkpointable runs resume | Accepted |
| [0070](0070-runs-show-what-they-cost.md) | Runs show what they cost | Accepted |
| [0071](0071-budgets-warn-and-can-stop-spending.md) | Budgets warn, and can stop spending | Accepted |
| [0072](0072-agents-changes-name-the-person-and-the-agent.md) | An agent's changes name the person and the agent | Accepted |
| [0073](0073-unattended-agents-act-for-a-person-by-delegation.md) | Unattended agents act for a person by delegation | Accepted |
| [0074](0074-vm-tier-runs-get-cloud-machines-of-their-own.md) | VM-tier runs get cloud machines of their own | Accepted |
| [0075](0075-environment-setup-builds-and-managed-volumes.md) | Environment setup builds fill managed volumes, and runs read snapshots of them | Accepted |
| [0076](0076-vm-tier-volumes-come-from-ebs-snapshots.md) | VM-tier machines get environment volumes from EBS snapshots | Accepted |
| [0077](0077-shared-filesystem-volumes-are-a-directory-per-version.md) | Shared file system volumes are a directory per version | Accepted |
| [0078](0078-bucket-volumes-are-copied-from-a-disk-into-a-prefix-per-version.md) | Bucket volumes are copied from a disk into a prefix per version | Accepted |
| [0079](0079-workflows-are-dags-of-ordinary-runs.md) | Workflows are DAGs of ordinary runs | Accepted |
| [0080](0080-triggers-run-actions-when-entities-change.md) | Triggers run actions when entities change | Accepted (refined by [0297](0297-a-value-worked-out-from-a-records-own-values-is-a-computed-field.md); superseded in part by [0310](0310-a-calculation-is-declared-on-the-action-that-keeps-it.md)) |
| [0081](0081-scheduled-triggers-run-as-a-service-account.md) | Scheduled triggers run as a service account | Accepted |
| [0082](0082-unique-fields-link-records-in-other-systems.md) | Unique fields link records in other systems | Accepted (unique fields as one-field rules, ints and `within: registry`: amended 2026-11-27) |
| [0083](0083-a-setting-can-name-a-host-an-action-reaches.md) | A setting can name a host an action reaches | Accepted |
| [0084](0084-plugin-components-run-in-sandboxed-frames.md) | Plugin components run in sandboxed frames | Accepted (extended by [0286](0286-the-component-package-is-the-frame-protocols-one-source.md)) |
| [0085](0085-types-configure-ikis-own-viewers.md) | Types configure Iki's own viewers | Accepted |
| [0086](0086-saved-views-are-entities-pinned-to-a-revision.md) | Saved views are entities pinned to a revision | Accepted |
| [0087](0087-tracks-run-along-the-sequence-viewer.md) | Tracks run along the sequence viewer | Accepted |
| [0088](0088-alignments-are-entities-of-sequence-entities.md) | Alignments are entities of sequence entities | Accepted |
| [0089](0089-a-param-can-take-several-files.md) | A param can take several files | Accepted |
| [0090](0090-apps-are-compositions-of-ikis-components.md) | Apps are compositions of Iki's components | Accepted |
| [0091](0091-a-detached-plugins-data-is-kept-and-frozen.md) | A detached plugin's data is kept and frozen | Accepted |
| [0092](0092-purging-a-detached-plugin-under-legal-holds.md) | Purging a detached plugin, under legal holds | Accepted |
| [0093](0093-plugin-action-tests-run-fixtures-through-the-worker.md) | Plugin action tests run fixtures through the worker | Accepted |
| [0094](0094-a-plugins-upgrade-is-tested-from-an-earlier-commit.md) | A plugin's upgrade is tested from an earlier commit | Accepted (history refined by [0158](0158-an-upgrade-test-compares-each-revisions-values.md)) |
| [0095](0095-a-plugin-says-which-iki-it-works-with-and-versions-its-changes.md) | A plugin says which Iki it works with, and versions its changes | Accepted (`iki:` optional superseded by 0293; refined by 0296) |
| [0096](0096-bundles-carry-entities-between-deployments-with-their-history.md) | Bundles carry entities between deployments, with their history | Accepted (identities amended by [0115](0115-registries-keep-identities-projects-keep-records.md)) |
| [0097](0097-reference-aws-infrastructure-in-opentofu.md) | Reference AWS infrastructure in OpenTofu | Accepted |
| [0098](0098-metrics-dashboards-and-alerts.md) | Iki's metrics, dashboards and alerts | Accepted |
| [0099](0099-restores-are-checked-and-tested-automatically.md) | Restores are checked, and tested automatically | Accepted |
| [0100](0100-recovering-from-a-lost-region-from-the-same-code.md) | Recovering from a lost region, from the same code | Accepted |
| [0101](0101-authorization-is-fuzzed-with-another-projects-objects.md) | Authorization is fuzzed with another project's objects | Accepted |
| [0102](0102-frames-take-away-what-no-policy-covers.md) | Frames take away what no policy covers, and exfiltration is tested in three browsers | Accepted |
| [0103](0103-the-grid-answers-a-page-in-the-same-time-at-any-size.md) | The grid answers a page in the same time at any size | Accepted |
| [0104](0104-an-identity-can-name-an-optional-field.md) | An identity can name an optional field, beside a required one | Accepted |
| [0105](0105-an-input-can-include-what-its-references-name.md) | An input can include what its references name | Accepted |
| [0106](0106-how-an-entity-was-made-recorded-by-iki-or-stated-by-its-source.md) | How an entity was made: recorded by Iki, or stated by its source | Accepted |
| [0107](0107-reference-gcp-infrastructure-in-opentofu.md) | Reference Google Cloud infrastructure in OpenTofu | Accepted |
| [0108](0108-a-lease-weighs-each-projects-next-jobs.md) | A lease weighs each project's next jobs, not the whole queue | Accepted |
| [0109](0109-google-cloud-natively.md) | Google Cloud natively: Cloud Storage's own APIs, and the VM tier on Compute Engine | Accepted |
| [0110](0110-a-view-shows-several-entities-each-at-its-revision.md) | A view shows several entities, each at its revision | Accepted |
| [0111](0111-saas-is-a-fleet-of-single-organization-deployments.md) | SaaS is a fleet of single-organization deployments, run by a control plane | Accepted |
| [0112](0112-self-hosted-workers-belong-to-teams.md) | Self-hosted workers belong to teams, and an admin registers each one | Accepted |
| [0113](0113-plugins-are-named-in-a-namespace.md) | Plugins are named in a namespace, and `iki` is Iki's own | Accepted (mirror endpoints specified in [0114](0114-ikis-own-plugins-can-come-from-a-mirror.md)) |
| [0114](0114-ikis-own-plugins-can-come-from-a-mirror.md) | Iki's own plugins can come from a mirror, which can't serve commits of its own | Accepted (pre-M1 retirement clarified by [0211](0211-lots-inventory-samples-and-requests.md)) |
| [0115](0115-registries-keep-identities-projects-keep-records.md) | Registries keep identities, and each project keeps its own record | Accepted (registry roles amended by [0292](0292-a-registry-role-is-one-grant-scoped-to-the-registry-or-a-list.md)) |
| [0116](0116-lab-roles-are-declared-by-plugins-and-given-per-project.md) | Lab roles are declared by plugins and given per project | Accepted (slots bound at setup: [0304](0304-lab-roles-are-shared-and-a-procedures-slots-are-bound-at-setup.md)) |
| [0117](0117-components-show-many-entities-in-more-places.md) | Components show many entities, in more places than an entity's tab | Accepted (extended by [0286](0286-the-component-package-is-the-frame-protocols-one-source.md)) |
| [0118](0118-a-record-moves-through-its-types-states.md) | A record moves through its type's states, and only a transition moves it | Superseded by [0125](0125-a-state-is-a-field-each-state-says-who-sets-it.md) |
| [0119](0119-a-transition-can-keep-its-maker-apart-from-earlier-ones.md) | A transition can keep its maker apart from earlier ones | Superseded by [0125](0125-a-state-is-a-field-each-state-says-who-sets-it.md) |
| [0120](0120-a-state-can-lock-a-record-and-the-database-holds-the-lock.md) | A state can lock a record, and the database holds the lock | Accepted (state fields and their locks amended by [0125](0125-a-state-is-a-field-each-state-says-who-sets-it.md)) |
| [0121](0121-a-plugin-cant-strand-records-in-a-state-it-removes.md) | A plugin can't strand records in a state it removes | Accepted (per state field, amended by [0125](0125-a-state-is-a-field-each-state-says-who-sets-it.md)) |
| [0122](0122-records-name-people-and-each-person-has-their-work.md) | Records name people, and each person has their work | Accepted (assignment states name a state field, amended by [0125](0125-a-state-is-a-field-each-state-says-who-sets-it.md)) |
| [0123](0123-queries-walk-the-graph-of-what-depends-on-what.md) | Queries walk the graph of what depends on what | Accepted |
| [0124](0124-signing-signs-in-again-at-the-identity-provider.md) | Signing signs in again at the identity provider | Accepted |
| [0125](0125-a-state-is-a-field-each-state-says-who-sets-it.md) | A state is a field, and each state says who may set it | Accepted (the standard review pattern declared once: [0301](0301-a-review-procedure-is-declared-once-and-a-type-says-what-it-needs.md)) |
| [0126](0126-an-electronic-signature-is-bound-to-the-revision-it-signs.md) | An electronic signature is bound to the revision it signs | Accepted |
| [0127](0127-plugins-rules-are-checked-at-every-save.md) | Plugins' rules are checked at every save, and a rule can hold a record for review | Accepted (amended by [0297](0297-a-value-worked-out-from-a-records-own-values-is-a-computed-field.md); `within: registry` and unique fields as rules: amended by [0082](0082-unique-fields-link-records-in-other-systems.md); empty values beside guards: 2026-11-27) |
| [0128](0128-guards-say-when-a-state-may-be-set.md) | Guards say when a state may be set: allowed moves, four eyes and more | Accepted (declared independence: [0301](0301-a-review-procedure-is-declared-once-and-a-type-says-what-it-needs.md); empty values beside rules: 2026-11-27) |
| [0129](0129-types-declare-their-notifications.md) | Types declare their notifications | Accepted (folding refined by [0159](0159-a-notification-names-the-record-whose-change-it-tells-of.md)) |
| [0130](0130-outside-apis-are-approved-per-project-and-called-through-the-proxy.md) | Outside APIs are approved per project, called through the egress proxy, and recorded call by call | Accepted |
| [0131](0131-a-derived-value-follows-from-the-identity-alone.md) | A derived value follows from the identity alone | Accepted |
| [0132](0132-a-request-is-owned-by-the-project-that-asks-and-served-by-another.md) | A request is owned by the project that asks, and served by another | Accepted (a subtype adds service fields: [0232](0232-a-service-orders-its-own-work-from-primitives.md)) |
| [0133](0133-a-slurm-cluster-runs-container-tier-jobs-its-templates-place.md) | A Slurm cluster runs the container-tier jobs its templates place | Accepted |
| [0134](0134-a-deploys-migrations-and-their-guards-are-one-transaction.md) | A deploy's migrations and their guards are one transaction | Accepted |
| [0135](0135-searches-find-what-rules-caught.md) | Searches find what rules caught, as fields every entity has | Accepted |
| [0136](0136-a-reference-can-name-one-of-several-types.md) | A reference can name one of several types | Accepted |
| [0137](0137-a-list-can-hold-rows-of-typed-fields.md) | A list can hold rows of typed fields | Accepted |
| [0138](0138-an-identity-reads-sequences-and-sets-of-parts-as-what-they-are.md) | An identity reads sequences and sets of parts as what they are | Accepted |
| [0139](0139-a-records-amount-is-a-ledger-of-what-moved.md) | A record's amount is a ledger of what moved | Accepted (pooling and exact movements refined by [0157](0157-a-pool-has-the-concentration-of-what-was-pooled.md); preconditions amended by [0289](0289-a-change-names-the-revision-it-replaces-in-if-match.md)) |
| [0140](0140-an-organism-is-a-taxon-by-its-ncbi-taxonomy-id.md) | An organism is a taxon, by its NCBI Taxonomy ID | Accepted |
| [0141](0141-setup-builds-dont-call-outside-apis.md) | Setup builds don't call outside APIs | Accepted |
| [0142](0142-a-request-tells-its-service-and-the-project-that-asked.md) | A request tells its service, and the project that asked | Accepted |
| [0143](0143-a-registry-fact-can-be-fixed.md) | A registry fact can be fixed | Accepted |
| [0144](0144-canonical-helm-is-an-identity.md) | Canonical HELM is an identity | Accepted |
| [0145](0145-a-registry-of-helm-monomers.md) | A registry of HELM monomers | Accepted |
| [0146](0146-extinction-by-nearest-neighbours-only-where-it-holds.md) | Extinction by nearest neighbours, only where it holds | Accepted |
| [0147](0147-oligonucleotides-are-found-by-their-bases.md) | Oligonucleotides are found by their bases | Accepted |
| [0148](0148-a-signature-reads-its-record-through-what-migrations-did-since.md) | A signature reads its record through what migrations did since | Accepted |
| [0149](0149-a-result-leaves-its-service-only-by-release.md) | A result leaves its service only by release, and a request's files stay with it | Accepted |
| [0151](0151-a-first-sign-in-links-by-what-the-provider-vouches-for.md) | A first sign-in links by what the identity provider vouches for | Accepted |
| [0152](0152-a-token-given-some-projects-acts-only-in-them.md) | A token given some projects acts only in them, and its app's access ends everywhere at once | Accepted |
| [0153](0153-only-what-a-person-does-keeps-their-session-open.md) | Only what a person does keeps their session open | Accepted |
| [0154](0154-an-accession-is-the-records-not-the-entrys.md) | An accession is the record's, not the entry's | Accepted |
| [0155](0155-workers-and-runs-reach-only-the-server-storage-and-the-proxy.md) | Workers and runs reach only the server, object storage and the egress proxy | Accepted |
| [0156](0156-a-slurm-jobs-log-is-masked-where-its-written.md) | A Slurm job's log is masked where it's written, and resumed where the server's copy ends | Accepted |
| [0157](0157-a-pool-has-the-concentration-of-what-was-pooled.md) | A pool has the concentration of what was pooled | Accepted |
| [0158](0158-an-upgrade-test-compares-each-revisions-values.md) | An upgrade test compares each revision's values | Accepted |
| [0159](0159-a-notification-names-the-record-whose-change-it-tells-of.md) | A notification names the record whose change it tells of | Accepted |
| [0160](0160-vm-tier-machines-trust-the-deployments-ca-and-keep-to-what-compute-engine-allows.md) | VM-tier machines trust the deployment's CA, and keep to what Compute Engine allows | Accepted |
| [0161](0161-a-complex-is-its-parts-and-their-copies.md) | A complex is its parts and their copies | Accepted |
| [0162](0162-a-lot-is-a-projects-record-of-an-entrys-material.md) | A lot is a project's record of an entry's material | Accepted (research availability and retest, lots that need QA's release: [0242](0242-a-lot-is-made-available-without-qa-release-where-the-lab-has-none.md); research availability and retest: [0242](0242-a-lot-is-made-available-without-qa-release-where-the-lab-has-none.md); supplier: 2026-11-27) |
| [0163](0163-a-plasmid-is-a-record-about-a-sequence-not-a-kind-of-sequence.md) | A plasmid is a record about a sequence, not a kind of sequence | Accepted |
| [0164](0164-a-subtype-says-which-roles-its-rows-take.md) | A subtype says which roles its rows take | Accepted |
| [0165](0165-a-subtype-of-a-registered-type-has-registry-fields-of-its-own.md) | A subtype of a registered type has registry fields of its own | Accepted |
| [0166](0166-a-salts-ratio-is-stated-or-follows-from-charge-balance.md) | A salt's ratio is stated or follows from charge balance | Accepted |
| [0167](0167-a-clusters-worker-watches-its-jobs-in-one-request.md) | A cluster's worker watches its jobs in one request, and works with an older server | Accepted |
| [0168](0168-a-plasmids-topology-is-its-entrys-and-a-linear-molecules-ends-are-ends.md) | A plasmid's topology is its entry's, and a linear molecule's ends are ends | Accepted |
| [0169](0169-an-action-names-the-settings-it-cant-run-without.md) | An action names the settings it can't run without | Accepted |
| [0170](0170-a-component-can-offer-its-plugins-actions-on-its-entity.md) | A component can offer its plugin's actions on its entity | Accepted (extended by [0286](0286-the-component-package-is-the-frame-protocols-one-source.md)) |
| [0171](0171-a-types-records-export-as-files-iki-writes-from-its-fields.md) | A type's records export as files Iki writes from its fields | Accepted |
| [0172](0172-what-the-bases-say-orfs-primer-sites-and-the-product-of-a-pcr.md) | What the bases say: ORFs, primer binding sites, and the product of a PCR | Accepted |
| [0173](0173-dna-is-aligned-as-proteins-are-and-a-consensus-is-a-sequence.md) | DNA is aligned as proteins are, on either strand, and an alignment's consensus is a sequence | Accepted |
| [0174](0174-the-sequence-viewer-selects-finds-and-translates.md) | The sequence viewer selects, finds and translates | Accepted |
| [0175](0175-a-searchs-results-download-as-csv-and-a-sequence-is-found-by-a-motif.md) | A search's results download as CSV, and a sequence is found by a motif | Accepted |
| [0176](0176-the-app-is-laid-out-around-a-sidebar-and-what-you-can-read.md) | The app is laid out around a sidebar, and what you can read | Accepted |
| [0177](0177-a-projects-files-are-found-by-name-and-say-what-uses-them.md) | A project's files are found by their name, and say what uses them | Accepted |
| [0178](0178-spreadsheets-are-imported-by-mapping-previewing-then-one-run.md) | Spreadsheets are imported by mapping, previewing, then one run | Accepted (preconditions amended by [0289](0289-a-change-names-the-revision-it-replaces-in-if-match.md)) |
| [0179](0179-a-corrected-result-goes-back-for-review.md) | A corrected result goes back for review | Accepted (sample procedures by [0236](0236-a-lab-chooses-each-samples-testing-procedure.md)) |
| [0180](0180-where-material-is-and-how-its-received-moved-and-counted.md) | Where material is, and how it's received, moved and counted | Accepted (layouts and containers: [0260](0260-a-labs-storage-layout-and-containers-are-its-own.md); preconditions amended by [0289](0289-a-change-names-the-revision-it-replaces-in-if-match.md); history routes renamed by [0291](0291-every-collection-is-a-page-and-filters-share-one-glossary.md)) |
| [0181](0181-check-a-proposed-plugin-against-existing-records.md) | Check a proposed plugin against existing records before promotion | Accepted |
| [0182](0182-a-conjugate-is-its-carrier-and-attachments.md) | A conjugate is its carrier and attachments | Accepted |
| [0183](0183-a-polymer-design-and-its-molar-mass-distribution.md) | A polymer design and its molar-mass distribution | Accepted |
| [0184](0184-a-plasmid-prep-links-to-reviewed-verification-evidence.md) | A plasmid prep links to reviewed verification evidence | Accepted |
| [0185](0185-strain-identity-and-physical-stocks.md) | A transformed strain is its base and its set of plasmids | Accepted (stock custody updated by [0221](0221-strain-isolates-and-their-glycerol-stocks.md)) |
| [0186](0186-cell-banks-and-the-checks-that-applied-to-a-culture.md) | Cell banks and the checks that applied to a culture | Accepted (check procedures: [0261](0261-a-bank-check-follows-the-procedure-its-project-grants.md)) |
| [0187](0187-mouse-strains-and-banked-germplasm.md) | Register mouse strains by MGI accession and trace their banked germplasm | Accepted (local strains and carriers: [0262](0262-a-mouse-strain-can-be-the-labs-own-and-a-carrier-says-what-it-is.md)) |
| [0188](0188-a-plate-read-keeps-the-wells-behind-a-fitted-endpoint.md) | A plate read keeps the wells behind a fitted endpoint | Accepted |
| [0189](0189-an-experiment-pins-the-evidence-its-witness-signs.md) | An experiment pins the evidence its witness signs | Accepted |
| [0190](0190-receive-packs-into-storage-and-count-what-remains.md) | Receive packs into storage and count what remains | Accepted |
| [0191](0191-web-components-are-published-by-entry-point.md) | Web components are published by entry point | Accepted |
| [0192](0192-lot-release-testing-pins-a-specification-and-issues-a-signed-certificate.md) | Lot release testing pins a specification and issues a signed certificate | Accepted (successor effective dates: [0241](0241-a-specifications-successor-takes-effect-after-every-pinned-testing-date.md); conforming results: [0244](0244-a-release-test-is-a-number-or-conforms-to-a-requirement.md)) |
| [0193](0193-a-stability-pull-keeps-its-protocol-revision-and-ledger-draw.md) | A stability pull keeps its protocol revision and ledger draw | Accepted (sparse designs, units and replicates: [0243](0243-a-stability-protocol-plans-its-own-pulls.md)) |
| [0194](0194-equipment-use-pins-calibration-and-failures-open-impact-cases.md) | Equipment use pins calibration, and failures open impact cases | Updated by ADR 0222 |
| [0195](0195-core-facility-requests-return-signed-deliverables.md) | Core facility requests return signed deliverables | Updated by ADR 0235 (one request type, procedure pinned: [0305](0305-a-type-is-a-kind-of-work-not-a-review-procedure.md)) |
| [0196](0196-a-sequencing-read-set-keeps-the-files-and-sample-it-came-from.md) | A sequencing read set keeps the files and sample it came from | Accepted (refined by [0255](0255-a-quality-summary-can-be-recorded-without-sign-off.md)) |
| [0197](0197-a-sequencing-result-keeps-the-report-and-the-selected-sample.md) | A sequencing result keeps the report and the selected sample | Proposed (refined by [0256](0256-each-sequencing-report-format-has-its-own-import.md)) |
| [0198](0198-a-project-applies-a-versioned-assay-starter.md) | A project applies a versioned assay starter | Accepted (release, stability and verification review: [0240](0240-a-project-chooses-its-release-stability-and-verification-review.md); starters in manifests: [0303](0303-a-plugin-declares-its-starters.md); no result type per flow: [0305](0305-a-type-is-a-kind-of-work-not-a-review-procedure.md)) |
| [0199](0199-a-types-flow-is-drawn-where-its-records-are.md) | A type's flow is drawn where its records are | Accepted (drawn from procedures: [0306](0306-a-types-flow-is-drawn-from-its-procedures.md)) |
| [0200](0200-one-implementation-places-primers-and-cuts-dna.md) | One implementation places primers and cuts DNA, and the enzyme table stays where its licence is | Accepted |
| [0201](0201-a-primers-checks-use-each-fields-own-parameter-set.md) | A primer's checks use each field's own parameter set | Accepted |
| [0202](0202-virtual-gels-draw-recorded-fragments.md) | Virtual gels draw recorded fragments | Proposed |
| [0203](0203-a-codon-optimization-is-a-design-and-its-product-is-a-registered-sequence.md) | A codon optimization is a design, and its product is a registered sequence | Accepted |
| [0204](0204-a-mutagenesis-states-its-changes-in-hgvs-and-registers-the-mutant-and-its-primers.md) | A mutagenesis states its changes in HGVS, and registers the mutant and its primers | Accepted |
| [0205](0205-a-guide-design-says-where-a-nuclease-can-cut-and-how-particular-each-place-is.md) | A guide design says where a nuclease can cut, and how particular each place is | Accepted |
| [0206](0206-dna-sequence-annotation-records-library-matches-and-provenance.md) | DNA sequence annotation records library matches and provenance | Proposed |
| [0207](0207-commit-the-plan-that-was-reviewed.md) | Commit the plan that was reviewed | Accepted |
| [0208](0208-whole-plasmid-sequencing-is-checked-against-the-plasmids-own-sequence.md) | Whole-plasmid sequencing is checked against the plasmid's own sequence | Accepted (refined by [0259](0259-a-whole-plasmid-result-names-the-caller-of-its-consensus.md)) |
| [0209](0209-deployments-supply-licensed-oci-images.md) | Deployments supply licensed OCI images | Accepted |
| [0210](0210-delegated-actions-require-a-shared-lab-role.md) | Delegated actions require a shared lab role | Accepted |
| [0211](0211-lots-inventory-samples-and-requests.md) | Lots, inventory, samples and requests have separate owners | Accepted (layouts and containers: [0260](0260-a-labs-storage-layout-and-containers-are-its-own.md); sample procedures by [0236](0236-a-lab-chooses-each-samples-testing-procedure.md); shared roles through slots: [0304](0304-lab-roles-are-shared-and-a-procedures-slots-are-bound-at-setup.md)) |
| [0212](0212-migrations-attribute-and-check-record-values.md) | Migrations attribute and check record values | Accepted |
| [0213](0213-plugins-declare-their-file-formats.md) | Plugins declare their file formats | Proposed |
| [0214](0214-recognize-uploaded-formats-before-recording-them.md) | Recognize uploaded formats before recording them | Proposed |
| [0215](0215-file-tools-use-the-files-list-and-its-download-links.md) | File tools use the Files list and its download links | Accepted |
| [0216](0216-files-wait-for-a-scan.md) | Files wait for a scan before use | Accepted |
| [0217](0217-quarantine-release-keeps-the-finding.md) | Releasing a quarantined file keeps its finding | Accepted |
| [0218](0218-first-party-plugins-and-author-examples.md) | First-party plugins and author examples have separate source trees | Accepted |
| [0219](0219-plugin-archives-and-worker-images-use-the-same-runtime-files.md) | Plugin archives and worker images use the same runtime files | Accepted |
| [0220](0220-dev-seeds-run-on-product-plugins.md) | Dev seeds run on product plugins | Proposed |
| [0221](0221-strain-isolates-and-their-glycerol-stocks.md) | Strain isolates and their glycerol stocks | Accepted |
| [0222](0222-facilities-choose-automatic-calibration-tracing.md) | Facilities choose automatic calibration tracing | Accepted |
| [0223](0223-applying-an-assay-starter-configures-the-project.md) | Applying an assay starter configures the project | Proposed (release, stability and verification review: [0240](0240-a-project-chooses-its-release-stability-and-verification-review.md); starters in manifests: [0303](0303-a-plugin-declares-its-starters.md)) |
| [0224](0224-a-file-keeps-what-its-format-says-of-its-instrument.md) | A file keeps what its format says of its instrument | Proposed |
| [0226](0226-files-are-previewed-by-their-formats-viewers.md) | Files are previewed by their formats' viewers | Proposed |
| [0227](0227-large-files-are-previewed-in-ranges.md) | Large files are previewed in ranges | Proposed |
| [0228](0228-records-are-edited-many-at-once-as-a-sheet.md) | Records are edited many at once, as a sheet | Accepted |
| [0229](0229-many-records-export-as-one-file-each-pinned-at-its-revision.md) | Many records export as one file, each pinned at its revision | Accepted |
| [0230](0230-plugins-write-export-formats-in-a-wasm-sandbox.md) | Plugins write export formats in a Wasm sandbox that holds only the requester's data | Accepted (amended by 0293) |
| [0232](0232-a-service-orders-its-own-work-from-primitives.md) | A service orders its own work from primitives | Accepted |
| [0233](0233-a-text-fields-word-index-never-fails-its-save.md) | A text field's word index never fails its save | Accepted |
| [0234](0234-a-run-waits-for-its-files-scans.md) | A run waits for its files' scans | Accepted |
| [0235](0235-a-services-own-request-types-carry-its-fields.md) | A service's own request types carry its fields | Accepted (no type per flow: [0305](0305-a-type-is-a-kind-of-work-not-a-review-procedure.md)) |
| [0236](0236-a-lab-chooses-each-samples-testing-procedure.md) | A lab chooses each sample's testing procedure | Superseded by [0302](0302-a-project-chooses-each-types-review-procedure-and-the-server-pins-it.md), [0305](0305-a-type-is-a-kind-of-work-not-a-review-procedure.md) |
| [0237](0237-a-tab-can-be-on-every-record-its-search-finds-something-for.md) | A tab can be on every record its search finds something for | Accepted |
| [0238](0238-a-facilitys-own-program-decides-what-service-is-due.md) | A facility's own program decides what service is due | Accepted |
| [0239](0239-qa-opens-an-impact-case-for-a-result-no-use-was-recorded-for.md) | QA opens an impact case for a result no use was recorded for | Accepted |
| [0240](0240-a-project-chooses-its-release-stability-and-verification-review.md) | A project chooses its release, stability and verification review | Accepted (each project's omics results review: [0266](0266-a-project-chooses-its-omics-results-review.md); procedures and server pin: [0301](0301-a-review-procedure-is-declared-once-and-a-type-says-what-it-needs.md), [0302](0302-a-project-chooses-each-types-review-procedure-and-the-server-pins-it.md)) |
| [0241](0241-a-specifications-successor-takes-effect-after-every-pinned-testing-date.md) | A specification's successor takes effect after every pinned testing date | Accepted |
| [0242](0242-a-lot-is-made-available-without-qa-release-where-the-lab-has-none.md) | A lot is made available without a QA release where the lab has none | Accepted (amended: lots that need QA's release) |
| [0243](0243-a-stability-protocol-plans-its-own-pulls.md) | A stability protocol plans its own pulls | Accepted |
| [0244](0244-a-release-test-is-a-number-or-conforms-to-a-requirement.md) | A release test is a number or conforms to a requirement | Accepted |
| [0245](0245-stock-is-received-with-or-without-an-order.md) | Stock is received with or without an order | Accepted |
| [0246](0246-a-plate-reader-file-is-read-in-a-named-format-one-read-per-export.md) | A plate reader file is read in a named format, one read per export | Accepted |
| [0247](0247-a-project-chooses-how-its-experiments-are-signed.md) | A project chooses how its experiments are signed | Accepted (pinned at create: [0302](0302-a-project-chooses-each-types-review-procedure-and-the-server-pins-it.md)) |
| [0248](0248-a-dose-response-fit-is-a-named-versioned-method.md) | A dose-response fit is a named, versioned method | Accepted |
| [0255](0255-a-quality-summary-can-be-recorded-without-sign-off.md) | A quality summary can be recorded without sign-off | Accepted (each project's omics results review: [0266](0266-a-project-chooses-its-omics-results-review.md)) |
| [0256](0256-each-sequencing-report-format-has-its-own-import.md) | Each sequencing report format has its own import | Accepted (each project's omics results review: [0266](0266-a-project-chooses-its-omics-results-review.md)) |
| [0257](0257-an-antibodys-methods-are-separate-choices.md) | An antibody's methods are separate choices | Accepted |
| [0258](0258-mass-spectrometry-results-name-their-report-format.md) | Mass spectrometry results name their report format | Accepted (each project's omics results review: [0266](0266-a-project-chooses-its-omics-results-review.md)) |
| [0259](0259-a-whole-plasmid-result-names-the-caller-of-its-consensus.md) | A whole-plasmid result names the caller of its consensus | Accepted |
| [0260](0260-a-labs-storage-layout-and-containers-are-its-own.md) | A lab's storage layout and containers are its own | Accepted |
| [0261](0261-a-bank-check-follows-the-procedure-its-project-grants.md) | A bank check follows the procedure its project grants | Accepted (pinned procedure: [0302](0302-a-project-chooses-each-types-review-procedure-and-the-server-pins-it.md)) |
| [0262](0262-a-mouse-strain-can-be-the-labs-own-and-a-carrier-says-what-it-is.md) | A mouse strain can be the lab's own, and a carrier says what it is | Accepted |
| [0263](0263-a-cell-lines-history-can-begin-outside-iki.md) | A cell line's history can begin outside Iki | Accepted |
| [0264](0264-what-a-hold-covers-is-the-labs-procedure.md) | What a hold covers is the lab's procedure | Accepted |
| [0265](0265-an-antibodys-isotype-is-named-by-its-constant-regions-species.md) | An antibody's isotype is named by its constant region's species | Accepted |
| [0266](0266-a-project-chooses-its-omics-results-review.md) | A project chooses its omics results' review | Accepted (core result review: [0301](0301-a-review-procedure-is-declared-once-and-a-type-says-what-it-needs.md)) |
| [0267](0267-a-complexs-bonds-say-where-they-come-from.md) | A complex's bonds say where they come from | Accepted |
| [0270](0270-a-lab-curates-its-own-lists.md) | A lab curates its own lists | Accepted (a list is `kind: List`, amended by [0295](0295-a-lab-list-is-a-manifest-kind-of-its-own.md); registry roles amended by [0292](0292-a-registry-role-is-one-grant-scoped-to-the-registry-or-a-list.md); one purity method list: 2026-11-27) |
| [0271](0271-an-igm-or-iga-polymer-is-an-antibody-of-its-subunits-and-j-chain.md) | An IgM or IgA polymer is an antibody of its subunits and J chain | Accepted |
| [0272](0272-one-table-of-atomic-weights-weighs-every-molecule.md) | One table of atomic weights weighs every molecule | Accepted |
| [0280](0280-every-change-is-checked-and-written-by-one-pipeline.md) | Every change is checked and written by one pipeline | Accepted (refined by [0281](0281-an-entrys-change-reaches-its-holders-through-the-pipeline.md)) |
| [0281](0281-an-entrys-change-reaches-its-holders-through-the-pipeline.md) | An entry's change reaches the records holding it through the pipeline | Accepted |
| [0282](0282-a-types-records-have-its-effective-declaration.md) | A type's records have its effective declaration | Accepted |
| [0283](0283-a-subtype-narrows-what-it-inherits.md) | A subtype narrows what it inherits | Accepted |
| [0284](0284-run-inputs-say-what-each-record-is.md) | Run inputs say what each record is | Accepted |
| [0285](0285-a-sequence-names-its-residues.md) | A sequence names its residues | Accepted |
| [0286](0286-the-component-package-is-the-frame-protocols-one-source.md) | The component package is the frame protocol's one source | Accepted |
| [0287](0287-scripts-read-and-write-runs-with-one-vendored-helper.md) | Scripts read and write runs with one vendored helper | Accepted (extended by [0288](0288-plugins-share-readers-from-the-runtime-each-release-ships.md)) |
| [0288](0288-plugins-share-readers-from-the-runtime-each-release-ships.md) | Plugins share readers from the runtime each release ships | Accepted |
| [0289](0289-a-change-names-the-revision-it-replaces-in-if-match.md) | A change names the revision it replaces, in If-Match | Accepted |
| [0290](0290-every-problem-code-is-declared-and-described-by-its-code.md) | Every problem code is declared, and described by its code | Accepted |
| [0291](0291-every-collection-is-a-page-and-filters-share-one-glossary.md) | Every collection is a page, and filters share one glossary | Accepted |
| [0292](0292-a-registry-role-is-one-grant-scoped-to-the-registry-or-a-list.md) | A registry role is one grant, scoped to the registry or to a list | Accepted |
| [0293](0293-a-plugin-made-for-one-iki-release-keeps-working-on-the-next.md) | A plugin made for one Iki release keeps working on the next | Accepted |
| [0294](0294-a-manifest-says-each-thing-one-way.md) | A manifest says each thing one way | Accepted |
| [0295](0295-a-lab-list-is-a-manifest-kind-of-its-own.md) | A lab list is a manifest kind of its own | Accepted |
| [0296](0296-plugin-migrations-use-ikis-operations-and-depend-on-release-anchors.md) | Plugin migrations use Iki's operations and depend on release anchors | Accepted |
| [0297](0297-a-value-worked-out-from-a-records-own-values-is-a-computed-field.md) | A value worked out from a record's own values is a computed field | Accepted |
| [0298](0298-a-plugin-can-run-its-dependencies-actions.md) | A plugin can run its dependencies' actions | Accepted |
| [0300](0300-a-change-is-made-from-the-revision-read.md) | A change is made from the revision the person read | Accepted |
| [0301](0301-a-review-procedure-is-declared-once-and-a-type-says-what-it-needs.md) | A review procedure is declared once, and a type says what it needs of one | Accepted |
| [0302](0302-a-project-chooses-each-types-review-procedure-and-the-server-pins-it.md) | A project chooses each type's review procedure, and the server pins it | Accepted |
| [0303](0303-a-plugin-declares-its-starters.md) | A plugin declares its starters | Accepted |
| [0304](0304-lab-roles-are-shared-and-a-procedures-slots-are-bound-at-setup.md) | Lab roles are shared, and a procedure's slots are bound at setup | Accepted |
| [0305](0305-a-type-is-a-kind-of-work-not-a-review-procedure.md) | A type is a kind of work, not a review procedure | Accepted |
| [0306](0306-a-types-flow-is-drawn-from-its-procedures.md) | A type's flow is drawn from its procedures | Accepted |
| [0310](0310-a-calculation-is-declared-on-the-action-that-keeps-it.md) | A calculation is declared on the action that keeps it | Accepted |
| Number | Title | Status |
