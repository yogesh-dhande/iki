# Common tasks across the monorepo. `make check` runs the local gate.
.DEFAULT_GOAL := help
SHELL := /bin/bash
.SHELLFLAGS := -eu -o pipefail -c

PNPM ?= pnpm

ifneq ($(filter check check-python,$(MAKECMDGOALS)),)
ifeq ($(IKI_SKIP_BROWSER_TESTS),1)
$(error IKI_SKIP_BROWSER_TESTS=1 is refused by the full gate. For a partial local run use IKI_SKIP_BROWSER_TESTS=1 uv run pytest)
endif
endif

.PHONY: help
help: ## Show this help
	@awk 'BEGIN {FS = ":.*##"} /^[a-zA-Z_-]+:.*##/ {printf "  \033[36m%-16s\033[0m %s\n", $$1, $$2}' $(MAKEFILE_LIST)

.PHONY: setup
setup: test-browsers ## Install all toolchains' dependencies from the lockfiles
	uv sync --locked
	$(PNPM) install --frozen-lockfile
	cd worker && cargo fetch --locked

.PHONY: test-browsers
test-browsers: ## Install the browser revisions required by the locked Playwright
	uv run --locked playwright install chromium firefox webkit

.PHONY: hooks
hooks: ## Install the pre-commit hook for this clone and its worktrees
	scripts/git-hooks/install

.PHONY: check
# check-web builds the web app, which the browser tests in check-python load.
check: check-workflows check-chart check-infra check-deps check-web check-python check-rust ## Run every CI check locally (except dev-ci)

.PHONY: check-workflows
check-workflows: ## Lint GitHub workflows and verify which jobs run
	uvx --from actionlint-py==1.7.12.25 actionlint
	shopt -s nullglob; workflows=({plugin-template,deploy/config-template,examples/plugins/*}/.github/workflows/*.{yml,yaml}); \
	  uvx --from actionlint-py==1.7.12.25 actionlint "$${workflows[@]}"
	shopt -s nullglob; workflows=(.github/ plugin-template/.github/ deploy/config-template/.github/ examples/plugins/*/.github/); \
	  uvx zizmor==1.32.0 --persona=auditor $(if $(GITHUB_ACTIONS),--format=github) "$${workflows[@]}"
	pytest_version=$$(sed -n '/^name = "pytest"$$/{n;p;}' uv.lock | cut -d'"' -f2); \
	  pyyaml_version=$$(sed -n '/^name = "pyyaml"$$/{n;p;}' uv.lock | cut -d'"' -f2); \
	  uv run --no-project --with "pytest==$$pytest_version" --with "pyyaml==$$pyyaml_version" \
	    pytest -q -c /dev/null -p no:cacheprovider scripts/ci/tests/test_ci_jobs.py \
	      scripts/ci/tests/test_licence_exceptions.py

.PHONY: check-deps
check-deps: ## Vulnerabilities and licenses in every lockfile (osv-scanner, cargo-deny)
	scripts/supply-chain/check-deps.sh

.PHONY: check-image
check-image: ## Build the server image and scan it (grype)
	docker build -f server/Dockerfile -t iki-server:scan .
	grype iki-server:scan --config .grype.yaml

#: For promtool, to test the alerts: the version otel-lgtm (deploy/dev) runs.
PROMETHEUS_IMAGE := prom/prometheus:v3.16.0@sha256:e04987641b57704f408e31f6373ba4138ecf27cb4a165d24aabb6c38fddd0f06

.PHONY: check-chart
check-chart: ## Helm lint (strict) with the minimum required values
	helm lint --strict deploy/helm/iki \
	  --set environment=ci --set publicUrl=https://iki.example.com \
	  --set 'allowedHosts={iki.example.com}' --set secretKey.existingSecret=s \
	  --set encryptionKeys.existingSecret=e --set database.existingSecret=d \
	  --set forwardedAllowIps=10.0.0.0/16 \
	  --set database.migrator.existingSecret=m
	helm lint --strict deploy/helm/iki -f deploy/dev/values-dev.yaml
	helm lint --strict deploy/helm/iki -f deploy/dev/values-dev.yaml -f deploy/dev/fixtures/values.yaml
	@# Iki's alerts (ADR 0098): valid, and each fires when and how its tests say.
	docker run --rm --network none --user "$$(id -u):$$(id -g)" \
	  -v "$(CURDIR)/deploy/helm/iki/files:/rules:ro" -w /rules --entrypoint promtool \
	  $(PROMETHEUS_IMAGE) test rules alerts.test.yaml

#: The AWS (ADR 0097) and Google Cloud (ADR 0107) modules, each checked on its own as the
#: root a team copies it into, and the bootstrap and production roots that put them together.
INFRA_CLOUDS := deploy/aws deploy/gcp
INFRA_MODULES := $(foreach cloud,$(INFRA_CLOUDS),$(wildcard $(cloud)/modules/*) $(cloud)/bootstrap $(cloud)/production $(cloud)/recovery-copies $(cloud)/recovery-standby)
CHECKOV_VERSION := 3.4.5

.PHONY: check-infra
check-infra: ## OpenTofu: fmt, validate and tests (mocked providers) for the AWS and Google Cloud modules and roots; Checkov's checks
	tofu fmt -recursive -check -diff $(INFRA_CLOUDS)
	@# Secrets' values never enter OpenTofu's state: no module writes one (ADR 0097, 0107).
	@# On Google Cloud, an HMAC key's or service account key's secret, or a database user's
	@# password, would be in the state too.
	@! grep -rnE 'resource "(aws_secretsmanager_secret_version|google_secret_manager_secret_version|google_storage_hmac_key|google_service_account_key)"|resource "random_(password|bytes|string)"|^\s*(root_)?password\s*=' \
	  --include='*.tf' $(INFRA_CLOUDS) \
	  || (echo "A module writes a secret's value, which would put it in OpenTofu's state." && false)
	@# A write-only password is never stored, but only an ephemeral value keeps it out of
	@# state everywhere else: anything else written to one is refused too (ADR 0371).
	@! grep -rnE '^\s*(root_)?password_wo\s*=' --include='*.tf' $(INFRA_CLOUDS) | grep -v '= *[^#]*ephemeral\.' \
	  || (echo "A write-only password must come from an ephemeral value, never one kept in state." && false)
	@set -e; for module in $(INFRA_MODULES); do \
	  echo "== $$module"; \
	  tofu -chdir=$$module init -input=false -backend=false -lockfile=readonly -no-color >/dev/null; \
	  tofu -chdir=$$module validate -no-color; \
	  tofu -chdir=$$module test -no-color; \
	done
	@# One run per cloud: given several --directory flags, Checkov 3.4.5 scans the first
	@# one once per flag and never the rest.
	@set -e; for cloud in $(INFRA_CLOUDS); do \
	  echo "== checkov $$cloud"; \
	  uvx checkov==$(CHECKOV_VERSION) --directory $$cloud --framework terraform --quiet --compact --skip-path tests; \
	done

#: Tests run in parallel: workers take a file's tests in runs, and idle ones take over the rest.
PYTEST_PARALLEL ?= -n auto --dist worksteal

.PHONY: test-wasm
test-wasm: ## Build the shared WASM and the plugin modules declared in this checkout
	scripts/build-wasm.sh
	uv run --locked python scripts/ci/check_test_prerequisites.py wasm

.PHONY: test-pr
test-pr: ## Run the server tests selected for a PR against origin/main
	scripts/ci/test-pr.sh $(PYTEST_PARALLEL)

.PHONY: test-contracts
test-contracts: ## Run the light CI contract tests (run make test-wasm first)
	IKI_GATE=1 uv run --locked pytest $(PYTEST_PARALLEL) --durations=10 \
	  server/tests/test_api_access.py server/tests/test_api_reference.py \
	  server/tests/test_api_glossary.py::test_mcp_callers_use_declared_arguments \
	  server/tests/test_token_reach.py \
	  deploy/dev/tests/test_journey_fields.py \
	  deploy/live/test_live_runs.py \
	  server/tests/test_org_access.py::test_every_org_audit_and_settings_url_is_in_the_matrix \
	  server/tests/test_principals.py \
	  server/tests/test_permissions.py::test_every_principal_is_in_the_matrix \
	  server/tests/test_permissions.py::test_every_action_has_a_scope \
	  server/tests/test_worker_idor.py::test_every_job_route_is_fuzzed \
	  server/tests/test_api.py::test_every_change_to_something_with_a_revision_names_it_and_says_so \
	  server/tests/test_api.py::test_each_precondition_declares_its_refusals_and_each_revision_its_etag \
	  server/tests/test_api.py::test_every_collection_is_a_page \
	  server/tests/test_api.py::test_role_names_cover_every_project_role \
	  server/tests/test_api_preflight.py \
	  server/tests/test_calculations.py::test_calculated_protein_properties_are_read_from_each_saved_revision \
	  server/tests/test_preflight_candidate.py \
	  server/tests/test_problems.py \
	  server/tests/test_openapi_compat.py server/tests/test_deprecation.py \
	  server/tests/test_web_app.py::test_the_published_openapi_document_is_current \
	  server/tests/test_web_app.py::test_the_worker_protocol_document_is_current \
	  server/tests/test_web_app.py::test_every_page_the_app_routes_loads_it \
	  server/tests/test_web_app.py::test_the_sidebars_items_are_pages_and_the_app_routes_those_it_says \
	  server/tests/test_admin_area.py::test_every_page_of_the_area_is_under_admin \
	  server/tests/test_core.py::test_every_encrypted_field_is_one_rotation_re_encrypts \
	  server/tests/test_core.py::test_models_and_migrations_are_in_sync \
	  server/tests/test_core_plugin.py \
	  server/tests/test_first_party_plugins.py::test_first_party_fixtures_include_declared_dependencies_in_build_order \
	  server/tests/test_first_party_plugins.py::test_it_is_valid_and_its_migrations_are_current \
	  server/tests/test_migration_anchors.py::test_the_anchor_of_the_release_in_development_follows_all_of_ikis_migrations \
	  server/tests/test_migration_anchors.py::test_every_anchor_is_a_migration_after_the_one_before \
	  server/tests/test_migration_anchors.py::test_the_operations_module_is_the_published_list \
	  server/tests/test_migration_anchors.py::test_every_first_party_plugin_migration_reads_back_to_itself

.PHONY: test-release-packages
test-release-packages: ## Pack the SDKs, CLI and engine and test fresh installs without publishing
	work=$$(mktemp -d); trap 'rm -rf "$$work"' EXIT; \
	  scripts/ci/pack-python.sh "$$work/wheels"; \
	  $(PNPM) --filter @ikisci/sdk build; \
	  (cd web/packages/sdk && $(PNPM) pack --pack-destination "$$work"); \
	  scripts/ci/check-sdk-pack.sh "$$work"/ikisci-sdk-*.tgz

.PHONY: test-lab-py312
test-lab-py312: ## Import and test the lab packages on Python 3.12 (run make test-wasm first)
	scripts/check-imports-py312 --all
	PYTHONPATH=scripts/ci .venv-py312/bin/python -m pytest -c scripts/ci/pytest-lab.ini --rootdir . \
	  -m 'not server_tools' cli/tests codegen/tests sdk/python/tests spec/tests \
	  scripts/ci/tests/test_check_imports.py

.PHONY: check-python
check-python: test-browsers test-wasm ## Ruff, mypy (strict), lab package imports on Python 3.12 and pytest
	uv run --locked python scripts/ci/check_test_prerequisites.py web
	scripts/check-imports-py312 --all
	uv run ruff check
	uv run ruff format --check
	uv run mypy
	@# A surrounding VM gate can collect traces for the whole command in its own directory.
	IKI_GATE=1 $(if $(IKI_BROWSER_ARTIFACTS),,scripts/ci/with-browser-traces.sh) uv run pytest $(PYTEST_PARALLEL)
	IKI_WORKER="$${IKI_WORKER:-$${IKI_WORKER_BIN:-$(CURDIR)/worker/target/debug/iki-worker}}" \
	  uv run --locked python scripts/ci/check_plugin_examples.py

.PHONY: core
core: ## Regenerate the core plugin's app and migrations and the file format reference
	uv run python scripts/build_core.py
	cd server && uv run --project .. python -m iki_server.plugins.makemigrations iki__core
	uv run python scripts/build_format_reference.py

.PHONY: client
client: ## Regenerate the API clients (TypeScript, and the Python SDK's types) from the OpenAPI document
	scripts/openapi.sh > web/packages/sdk/openapi.json
	uv run python server/tests/openapi_compat.py
	$(PNPM) --filter @ikisci/sdk generate
	uv run python -m iki_codegen.sdk web/packages/sdk/openapi.json > sdk/python/src/iki/schema.py
	uv run python -m iki_codegen.sdk web/packages/sdk/openapi.json --posts py > sdk/python/src/iki/_posts.py
	uv run python -m iki_codegen.sdk web/packages/sdk/openapi.json --posts ts > web/packages/sdk/src/posts.ts

.PHONY: first-party
first-party: ## List each first-party plugin's current tree (ADR 0114) and the HRID prefixes Iki keeps (ADR 0033)
	uv run python scripts/first_party_trees.py

.PHONY: protocol
protocol: ## Regenerate the worker's protocol types from the server's schemas and API
	scripts/openapi.sh --worker > worker/crates/iki-protocol/worker-openapi.json
	uv run python -m iki_codegen.protocol worker/crates/iki-protocol/worker-openapi.json \
	  > worker/crates/iki-protocol/src/generated.rs

.PHONY: check-web
# The parsers first, as CI builds them: the expression tests and the app's own load them.
check-web: ## The parsers (iki-wasm), ESLint, Prettier, tsc, Vitest, the generated client, and the build
	$(PNPM) --filter @ikisci/app build:wasm
	$(PNPM) lint
	$(PNPM) format:check
	$(PNPM) typecheck
	$(PNPM) test
	scripts/check-client.sh
	$(PNPM) build

.PHONY: web
web: ## Build the server's web app and the standalone package stories
	$(PNPM) --filter @ikisci/app --filter @ikisci/component --filter @ikisci/science --filter @ikisci/ui build

.PHONY: web-dev
web-dev: ## Serve the web app with instant reloads at http://localhost:5173 (needs the dev cluster)
	$(PNPM) --filter @ikisci/app dev

.PHONY: check-performance
check-performance: ## Check endpoint SQL budgets on the shared large dataset (run test-wasm first)
	IKI_GATE=1 IKI_TEST_PLUGINS=0 uv run --locked pytest -n0 --performance server/tests/test_performance_seed.py

.PHONY: check-science-timing
check-science-timing: ## Check the nightly science budgets (run make test-wasm first)
	uv run --locked python scripts/ci/check_science_performance.py

.PHONY: check-ui-performance
check-ui-performance: ## Check the web app's main thread and list bounds on the large seed (run make test-wasm and make web first)
	IKI_GATE=1 IKI_TEST_PLUGINS=0 uv run --locked pytest -n0 -s server/tests/test_browser_performance.py

.PHONY: check-ui-timing
check-ui-timing: ## Check the web app's nightly timing budgets on the large seed (run make test-wasm and make web first)
	IKI_GATE=1 IKI_TEST_PLUGINS=0 uv run --locked pytest -n0 -s --performance server/tests/test_browser_performance.py -k "timing_budgets or slow_link"

.PHONY: check-scale
check-scale: check-scale-publish-search check-scale-import check-scale-grid check-scale-queue check-scale-files check-scale-notebook-search check-scale-realtime check-scale-bundles check-scale-first-pages ## Load tests for imports, grid, queue, files, notebook search, live updates, bundles and first pages

.PHONY: check-scale-web
check-scale-web: test-wasm web ## Measure browser sessions per web pod with a busy task runner on a Linux test node
	IKI_GATE=1 IKI_TEST_PLUGINS=0 uv run --locked pytest -n0 -s --scale server/tests/test_scale_web.py

.PHONY: check-scale-import
check-scale-import: test-wasm ## Load test: import 10M entities, interrupted halfway (IKI_SCALE_RECORDS sets how many)
	uv run pytest server/tests/test_scale_import.py --scale -s

.PHONY: check-scale-publish-search
check-scale-publish-search: test-wasm ## Search during a first, uncommitted 10M-record import
	uv run pytest server/tests/test_scale_publish_search.py --scale -s -n 0

.PHONY: check-scale-grid
check-scale-grid: test-wasm ## Load test: the grid at 100M rows (IKI_SCALE_GRID_ROWS sets how many)
	uv run pytest server/tests/test_scale_grid.py --scale -s

.PHONY: check-scale-queue
check-scale-queue: test-wasm ## Load test: 32 workers leasing from 100k queued jobs behind 1M finished, then packs of 100 runs within projects' quotas (IKI_SCALE_QUEUE_* set the sizes)
	uv run pytest server/tests/test_scale_queue.py --scale -s

.PHONY: check-scale-files
check-scale-files: test-wasm ## Load test: a project's Files at 1M files (IKI_SCALE_FILES sets how many)
	uv run pytest server/tests/test_scale_files.py --scale -s

.PHONY: check-scale-notebook-search
check-scale-notebook-search: test-wasm ## Load test: backfill and search 100k notebook entries, with 1M sections and 1.2M captured scalar values (IKI_SCALE_NOTEBOOK_ENTRIES sets how many)
	uv run pytest server/tests/test_scale_notebook_search.py --scale -s

.PHONY: check-scale-realtime
check-scale-realtime: test-wasm ## Load test: live updates for 5,000 signed-in users and one web process stopping
	uv run --locked pytest server/tests/test_scale_realtime.py --scale -s

.PHONY: check-scale-bundles
check-scale-bundles: test-wasm ## Load test: export, verify and plan the import of a project with 1M revisions in bounded memory (IKI_SCALE_BUNDLE_RECORDS and IKI_SCALE_BUNDLE_REVISIONS set its size)
	uv run --locked pytest server/tests/test_scale_bundles.py --scale -s -n 0

.PHONY: check-scale-first-pages
check-scale-first-pages: test-wasm ## Load test: first pages in a deployment with a 100k-record project, a quiet one beside it, and a protein 100k tubes hold (IKI_SCALE_FIRST_PAGE_ROWS sets the size)
	IKI_GATE=1 IKI_TEST_PLUGINS=0 uv run --locked pytest server/tests/test_scale_first_pages.py --scale -s -n 0

.PHONY: check-pdfa
check-pdfa: test-wasm ## Validate one-page and multi-page inspection copies as PDF/A-2b with veraPDF (scripts/ci/install-tools.sh verapdf installs it)
	uv run --locked pytest server/tests/test_inspection_pdfa.py --verapdf -v

.PHONY: check-slurm
check-slurm: ## iki-worker on a Slurm cluster in a container (deploy/dev/slurm) against the real server: builds both (and iki-wasm, for plugins' rules), then runs server/tests/test_slurm_e2e.py
	scripts/build-wasm.sh && built=$$(deploy/dev/slurm/build.sh) && env $$built uv run pytest server/tests/test_slurm_e2e.py --slurm -p no:xdist -v

# --- The live cloud tests (deploy/live) -------------------------------------------
# Each deploys Iki to a real cloud, checks it and tears it all down, billing that cloud: run
# them when make live-due says a cloud is due, and before tagging a release (release.yml
# refuses a tag without them). A passing run of a clean tree appends to deploy/live-runs.json:
# commit it.

.PHONY: live-idp-setup
live-idp-setup: ## Set up real sign-in fixtures with PROVIDER=okta|entra. Use REMOVE=1 to delete them.
	PYTHONPATH=deploy/live uv run --locked python -u -m idp setup --provider "$(PROVIDER)" $(if $(filter 1,$(REMOVE)),--remove)

.PHONY: live-idp
live-idp: ## Check real browser sign-in with PROVIDER=okta|entra. SCIM=1 uses a temporary dev tunnel.
	PYTHONPATH=deploy/live uv run --locked python -u -m idp check --provider "$(PROVIDER)" $(if $(filter 1,$(SCIM)),--scim)

.PHONY: live-due
live-due: ## Show live standby stages due for covered paths or shipped dependency changes (STRICT=1 fails if any are due)
	uv run --script deploy/live/live_runs.py due $(if $(STRICT),--strict)

.PHONY: check-gcp-live
check-gcp-live: ## Deploy Iki to the Google Cloud project IKI_GCP_PROJECT for real, check it, tear it all down. Bills that project: a few US dollars a run. Never on CI.
	@test -n "$(IKI_GCP_PROJECT)" || (echo "Set IKI_GCP_PROJECT: the project to deploy in, and bill." && false)
	uv run pytest deploy/gcp/tests/test_gcp_live.py --gcp-live -p no:xdist -v -s

.PHONY: check-gcp-recovery-locks
check-gcp-recovery-locks: ## Verify retained vault and file locks for the historical 62ah run IKI_GCP_NAME: the source's identity and the recovery administrators each try to delete or shorten its copies, and must be refused. Bills nothing. Never on CI.
	@test -n "$(IKI_GCP_NAME)" -a -n "$(IKI_GCP_PROJECT)" -a -n "$(IKI_GCP_RECOVERY_PROJECT)" || (echo "Set IKI_GCP_NAME (the run), IKI_GCP_PROJECT and IKI_GCP_RECOVERY_PROJECT, and both token commands." && false)
	uv run pytest deploy/gcp/tests/test_gcp_recovery_locks_live.py --gcp-live -p no:xdist -v -s

.PHONY: gcp-live-cost
gcp-live-cost: ## What the last check-gcp-live run cost: lifetimes from the audit logs, list prices from the Billing Catalog (ESTIMATE=1: before a run; RECOVERY=1: the recovery run)
	@test -n "$(ESTIMATE)" || test -n "$(IKI_GCP_PROJECT)" || (echo "Set IKI_GCP_PROJECT: the project the run deployed in." && false)
	PYTHONPATH=deploy/live uv run python deploy/gcp/tests/gcp_cost.py $(if $(ESTIMATE),--estimate) $(if $(RECOVERY),--recovery)

.PHONY: check-aws-live
check-aws-live: ## Deploy Iki to AWS as IKI_AWS_ROLE_ARN for real, check it, tear it all down. Bills that account: a few US dollars a run. Never on CI.
	@test -n "$(IKI_AWS_ROLE_ARN)" || (echo "Set IKI_AWS_ROLE_ARN: the role to deploy as, whose account is billed." && false)
	@test -n "$(IKI_AWS_TOKEN_COMMAND)" || (echo "Set IKI_AWS_TOKEN_COMMAND: it prints a web identity token the role trusts." && false)
	uv run pytest deploy/aws/tests/test_aws_live.py --aws-live -p no:xdist -v -s

.PHONY: aws-live-cost
aws-live-cost: ## What the last check-aws-live run cost: lifetimes from CloudTrail, list prices from the AWS Price List (ESTIMATE=1: before a run)
	@test -n "$(IKI_AWS_ROLE_ARN)" || (echo "Set IKI_AWS_ROLE_ARN: the role the run deployed as." && false)
	PYTHONPATH=deploy/live:deploy/aws/tests uv run python deploy/aws/tests/aws_cost.py $(if $(ESTIMATE),--estimate)

.PHONY: check-rust
check-rust: ## rustfmt, clippy (warnings denied) and cargo test
	cd worker && cargo fmt --all --check
	cd worker && cargo clippy --locked --all-targets -- -D warnings
	cd worker && cargo test --locked --all-targets
	scripts/build-dna-annotation-wasm.sh --check
	# Built from the crates above, and the same bytes as the tracked digest names.
	scripts/build-plasmid-tools-wasm.sh --check
	scripts/build-oligo-checks-wasm.sh --check

.PHONY: fmt
fmt: ## Format all code
	uv run ruff check --fix
	uv run ruff format
	$(PNPM) format
	cd worker && cargo fmt --all

# --- Local Kubernetes (kind + Tilt) ---------------------------------------------

.PHONY: dev-up
dev-up: ## Create the kind cluster and start Tilt (interactive)
	deploy/dev/up.sh
	tilt up

#: How long `make dev-ci` waits for the cluster to come up. The images build from scratch on a
#: cold cache, and on a machine running several gates at once they build alongside each other, so
#: a timeout tuned to an idle machine fails a run that was only sharing the disk and the cores.
DEV_CI_TIMEOUT ?= 40m

.PHONY: dev-ci dev-product-ci
export IKI_DEV_FIXTURES ?= 0
dev-ci: override IKI_DEV_FIXTURES := 1
dev-ci: ## Run the dev end-to-end and restore checks with the CI fixture plugins
dev-product-ci: override IKI_DEV_FIXTURES := 0
dev-product-ci: ## Run the same end-to-end and restore checks with only product plugins
#: Where a failed run keeps the cluster's logs and events (deploy/dev/collect-logs.sh): its own
#: directory under build/dev/ci-logs unless given, printed at the end of the run's output.
DEV_CI_LOGS ?=
dev-ci dev-product-ci: export IKI_DEV_SLURM := 0
dev-ci dev-product-ci:
	deploy/dev/up.sh && tilt ci --timeout $(DEV_CI_TIMEOUT) && deploy/dev/e2e.sh && \
	  deploy/dev/restore-test.sh && deploy/dev/fence-upgrade-test.sh && \
	  { test "$${IKI_DEV_ACTIVATION:-0}" != 1 || uv run -m deploy.dev.activation; } || { rc=$$?; \
	  deploy/dev/collect-logs.sh "$(or $(DEV_CI_LOGS),build/dev/ci-logs/$@-$$(date -u +%Y%m%dT%H%M%SZ))"; exit $$rc; }

#: The release exercise (roadmap row 62ah, ADR 0344) takes about six minutes, more than the three
#: dev-ci can spare, so the nightly runs it on a cluster of its own, and it runs before merging
#: changes to recovery (deploy/dev/README.md).
.PHONY: dev-recovery-ci dev-release-exercise
dev-recovery-ci: override IKI_DEV_FIXTURES := 1
dev-recovery-ci: export IKI_DEV_SLURM := 0
dev-recovery-ci: ## Bring up dev-ci's cluster, run its end-to-end checks, then the release exercise
	deploy/dev/up.sh && tilt ci --timeout $(DEV_CI_TIMEOUT) && deploy/dev/e2e.sh && \
	  deploy/dev/release-exercise.sh || { rc=$$?; \
	  deploy/dev/collect-logs.sh "$(or $(DEV_CI_LOGS),build/dev/ci-logs/$@-$$(date -u +%Y%m%dT%H%M%SZ))"; exit $$rc; }

dev-release-exercise: ## Upgrade a fixture plugin on a running dev-ci cluster, find its defect and roll back
	deploy/dev/release-exercise.sh

.PHONY: dev-nightly
dev-nightly: export IKI_DEV_SLURM := 0
dev-nightly: ## Bring up the dev cluster, seed it with public data and run the lab journeys, as the nightly does
	deploy/dev/up.sh && tilt ci --timeout $(DEV_CI_TIMEOUT) && deploy/dev/e2e.sh && \
	  deploy/dev/journeys.sh || { rc=$$?; \
	  deploy/dev/collect-logs.sh "$(or $(DEV_CI_LOGS),build/dev/ci-logs/$@-$$(date -u +%Y%m%dT%H%M%SZ))"; exit $$rc; }

.PHONY: dev-journeys
dev-journeys: ## Run the lab journeys in Chromium against a running dev cluster (deploy/dev/journeys.sh)
	deploy/dev/journeys.sh

.PHONY: dev-sso
dev-sso: ## Set up sign-in on the dev cluster through the wizard (bob becomes admin)
	uv run python -m deploy.dev.sso

.PHONY: dev-e2e
dev-e2e: ## Run the end-to-end checks against a running dev cluster
	deploy/dev/e2e.sh

.PHONY: dev-restore-test
dev-restore-test: ## Back the dev database up, restore it into a new one, and check it (ADR 0099)
	deploy/dev/restore-test.sh

.PHONY: dev-creds
dev-creds: ## Print the generated dev credentials
	@deploy/dev/creds.sh

.PHONY: dev-slurm dev-slurm-down
dev-slurm: ## Connect a Slurm cluster in a container to the running dev cluster, as a lab admin would (deploy/dev/slurm)
	deploy/dev/slurm/up.sh

dev-slurm-down: ## Disconnect and stop it, and rebuild the dev images without its template
	deploy/dev/slurm/down.sh

.PHONY: dev-down
dev-down: ## Delete the kind cluster and everything in it
	-deploy/dev/slurm/down.sh --no-redeploy
	-tilt down
	kind delete cluster --name iki
