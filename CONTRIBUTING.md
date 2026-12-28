# Contributing to Iki

> **We aren't accepting pull requests from outside contributors yet.** Iki is
> in early development and its architecture is still settling. Only people
> with write access to the repo can open one.
>
> You can still help: [open an issue](../../issues/new)
> to report a bug or suggest a change. To report a vulnerability, follow
> [SECURITY.md](SECURITY.md) instead, and don't post it publicly.

The rest of this guide is for maintainers. It covers how changes are made
and what a change must include before it merges.

## Ground rules

- **Best UX and security from the start.** We don't ship a weaker version with a
  plan to harden it later. If a change touches auth, isolation, input handling or
  data integrity, it lands at the final bar or not at all.
- **Every change is a vertical slice.** A pull request delivers one working
  capability end to end: code, tests, docs and, for UI, its loading, empty and
  error states. `main` stays deployable after every merge. Unfinished user-facing
  features stay behind a flag until they are complete.
- **Decisions are written down.** A change that makes or reverses an
  architectural decision adds or supersedes an ADR in [`docs/adr/`](docs/adr/).

## Workflow

1. Open an issue or discussion for anything larger than a small fix, so the
   approach can be agreed before you write it.
2. Branch from `main` and run `make hooks` once per clone. Maintainers and
   coding agents are expected to commit with the hook enabled. Linked
   worktrees share the installation, and each runs its own version of the
   checks. Git LFS keeps its checkout, commit, merge and push hooks.
3. Open a pull request using the template. Describe what changed, why, and how
   you verified it.
4. Before merging, require a green **CI passed** check and a passing local
   gate on the exact PR head commit. The local gate runs lint and type checks,
   the full Python suite with browsers, web tests, and `make dev-ci`. Rerun
   it if the head changes. Fix or revert a post-merge failure before merging
   more changes.

Commit messages are free-form. Explain what changed, why, and how it was
verified. No sign-off or CLA is required. Contributions are made under the
project's Apache-2.0 license (see section 5 of [LICENSE](LICENSE)). See
[ADR 0021](docs/adr/0021-license-and-contribution-model.md) for the
contribution model.

## Toolchains

| Area       | Tools                                                                        |
| ---------- | ---------------------------------------------------------------------------- |
| Python     | uv workspace, Ruff (lint and format), mypy `--strict`, pytest                |
| TypeScript | pnpm workspace, TypeScript (strict), ESLint (type-checked), Prettier, Vitest |
| Rust       | cargo workspace, rustfmt, Clippy (warnings are errors), cargo test           |
| CI         | GitHub Actions, actionlint, zizmor                                           |

The server requires Python 3.14 or later, and its image runs 3.14. The CLI,
Python SDK, spec and codegen support 3.12 and later. CLI commands that use the
server tools require 3.14. The plugin runtime supports 3.8 and later.

The hook checks a snapshot of the Git index, including partially staged
files. A staged Python change runs Ruff lint and format on the changed
files, incremental mypy on the same targets as CI, and Python 3.12 imports
for changed lab package modules. The tools use the worktree's installed
dependencies, so keep dependency manifests and lockfiles staged together
when changing them. The first import check uses uv to provision
`.venv-py312/` from the lockfile. Later commits reuse it. To reproduce an
import failure, run
`scripts/check-imports-py312 -- cli/src/iki_cli/preflight.py` with the
reported file. `make check-python` imports every lab package module on 3.12
before running the other Python checks, including on machines that usually
run a newer interpreter.

Staged web files run Prettier. Project-wide TypeScript and typed ESLint run
in `make check-web`. Fix the reported files, stage the corrections, and
retry the commit.

## When checks run

- **Pull requests.** The change detector selects the checks for each push.
  Code changes run workflow lint, Python lint and types, the Python 3.12 lab
  packages, web and Rust checks, macOS worker key storage, the Windows
  collector, infrastructure checks, and the dependency and supply-chain
  checks. CI builds the server Wasm and the server, worker, and plugin images.
  Server build inputs also trigger the native arm64 server image check. For
  documentation-only changes, CI runs Prettier and `docs/tests`, plus the
  server build checks when the change touches their inputs.
  Every PR with code changes also runs `make test-contracts` to catch missing
  API and permission coverage, stale OpenAPI documents or migrations, and
  image inputs missing from the live-test change detector before merge.
- **Main after merge.** CI runs the applicable light checks. Code changes
  also run the Python shards, shard timings and summary, and both
  `make dev-ci` and `make dev-product-ci` on the pushed commit. A newer
  code push supersedes unfinished post-merge suites. The post-merge suite
  reports its own conclusion.
- **Nightly.** The schedule runs the Slurm end-to-end test, the migration and
  Firefox/WebKit dark-theme shards, the PostgreSQL 17 server suite, and lab
  journeys. The report tracks failures from each suite.

GitHub applies the same light CI workflow to fork PRs that are approved to
run. The external PR policy still closes PRs from outside contributors. If
a maintainer picks up the change, they run the local gate on the exact head
of the maintainer PR before merging.

## Running Python tests

Post-merge CI runs the Python tests in shards side by side
(`scripts/ci/pytest_shards.py`). Each kind of test has shards of its own with
the setup it needs. Tests that use Playwright or browser fixtures, directly
or through another fixture, run in browser shards. Tests can also request
the browser shard with the `built_web_app` or `browser` marker. Worker shards run tests marked
`worker_e2e` with iki-worker. Plain shards run the remaining tests.
Every shard builds the shared WASM for rules and the standalone modules included in its checkout.
The server shards run on 3.14. Chromium runs in both themes, while
Firefox and WebKit run in light mode. Changes to migration inputs run the
migration suites. `make test-pr` applies the same server shard selection locally
against `origin/main`. Nightly runs the migration suites and the Firefox and
WebKit dark cases. The **Python tests (summary)** job checks that each selected
test ran in exactly one shard and combines their coverage. To run a plain shard
using the selection for changes independent of migrations, use
`uv run pytest -p pytest_ci_scope --ci-suite=pr -p pytest_shards --shard plain:2/5`.
`make test-lab-py312` tests the lab packages in a locked 3.12 environment after
`make test-wasm`.

The planner balances shards by how long each test file took. CI gives it the
durations the newest main run recorded for the same migration selection. The
summary job keeps them, averaged with the ones that run was planned with. `scripts/ci/test-durations.json` is a
copy, used when main has none; refresh it from a main run's `test-durations`
artifact now and then. A file stays in one shard unless it would take more
than half a shard's share. Then it is cut into as few pieces as needed, balanced
by its tests' recorded times. Shards are filled to finish at about the same
time, and a shard can't finish before its longest test. For a new file the planner estimates the cost from
nearby test files, broadening the comparison to a parent directory when there
are few examples. When a measured file grows, the planner budgets for its additional
cases using the original measured count. In a parallel plain shard, each worker starts its slowest
measured single-test file early. Other tests can run while that one finishes.
A worker's session-scoped fixtures, such as its test database, count as that
worker's setup, not as part of the test that first needed them. The summary
job's table shows each shard's planned and actual time. It warns when a shard
took more than 20% longer than the mean for its kind.

Before running Python browser tests, run `pnpm install --frozen-lockfile`
and `make web test-wasm test-browsers`. Both `make check` and `make check-python`
install the project's locked Chromium, Firefox, and WebKit and run the browser
tests. `make web` builds the app, viewers and story packages. The gate checks
both Vite manifests and their assets, the declared package exports and story
dependencies, and axe-core.
On Linux, `uv run --locked playwright install-deps chromium firefox webkit`
installs the browsers' system libraries.

`make test-wasm` builds the shared module for the browser and Python, then
runs the checkout's standalone module builders (`scripts/build-<name>-wasm.sh`).
Each standalone crate and builder needs a matching lock under `plugins/*/data/`.
A module pin is named `<name>.wasm.sha256`.
A bare digest pins the exact release module delivered by the Python package.
The package carries each module's Rust notice as `<name>.wasm.notices.html`.
A checksum record naming the module identifies
the copies in the plugin and Python package. The gate verifies those copies
match and checks their release digest on Linux x86-64. Developers on other
hosts can use the matching copies produced by their local build.

Start Docker for the test suite's pinned PostgreSQL and SeaweedFS containers.
On a Mac, the tests need Docker Desktop 4.34 or later with host networking turned on in its settings.
If you provide test services, set `IKI_TEST_DATABASE_URL` and/or
`IKI_TEST_S3_URL`. The S3 service must accept the credentials in
`server/tests/conftest.py`.

For a partial local pytest run without browsers, use
`IKI_SKIP_BROWSER_TESTS=1 uv run pytest`. Its summary counts the selected
browser-shard tests skipped by this opt-out. Use pytest
with `-rs` to list skip reasons. Direct pytest otherwise fails when
a required browser is missing and reports the install command. CI,
`make check`, and `make check-python` reject the opt-out even when all browsers
are installed. The test VM sets `IKI_VM_RUN`, so running pytest directly there
enforces the same rules. A gate failure lists each unexpected pytest skip. When a
new capability or opt-in suite warrants a skip, record its exact reason and
the tests it applies to in `scripts/ci/pytest_gate_skips.py`.

When a shared Playwright browser test fails, post-merge and nightly Python
jobs keep its context traces for three days. Find them in
`browser-failures-<run_id>-<run_attempt>-<suffix>`, where the suffix is
`<python>-<shard>` for post-merge, `nightly-<shard>` for nightly Firefox and
WebKit, or `postgres-17-<shard>` for nightly PostgreSQL 17.
A local `make check-python` or `make check` that reaches pytest prints its run
and attempt IDs. A failure leaves `build/browser-failures/<run>/traces.tar.gz`.
Each trace identifies the execution attempt, worker, test, and test attempt in
its path. Extract the archive and open a trace with
`uv run playwright show-trace path/to/trace.zip`. The traces come from
disposable test contexts and can contain test cookies, visible data, and
request and response bodies. Keep them with the test run.
WebKit can close a short-lived context before its first screencast frame.
Its trace still shows recorded actions, DOM snapshots and network requests.

For the test VM, submit the full check from the worktree root with the command
below. A bare `vm-run.sh` returns console output and leaves the full check’s
trace archive on the VM. This host-side wrapper allocates a fresh run ID,
requests the archive and attempt marker by exact path using `VM_RUN_FETCH`,
and sets `IKI_GATE=1` on the VM, including for focused pytest commands. Use it again for each rerun.

```sh
scripts/ci/with-browser-traces.sh --vm ~/.local/share/iki-test-vm/bin/vm-run.sh \
  bash -c 'pnpm install --frozen-lockfile && make -k check'
```

Every VM replay within a submission has its own attempt directory. The returned
archive includes all failed browser attempts from that run, even when the last
attempt passed. Its `collected-attempt.txt` identifies the last collected
attempt, exit code, and whether it produced traces. The client compares it
with the VM's `started-attempt.txt` and reports an interrupted collection or a
missing transfer. It discards a receipt that contained no failures. Earlier
archives stay under their original run IDs.
For a focused `uv run pytest`, set `IKI_BROWSER_ARTIFACTS` to a fresh directory
to keep the individual trace files there, or use the wrapper to get an archive.

## Contributing a plugin example

Put a worked procedure that a lab will customize under `examples/plugins/`.
Document its use case, what to change for a lab, and how to copy, test and
deploy the renamed plugin. Give it tests that exercise the procedure and
list it in the [author examples index](examples/plugins/README.md). CI checks
these examples with their declared dependencies separately from the
first-party plugins. A test of a platform feature belongs with that
feature's tests.

## Dependencies

- Lockfiles (`uv.lock`, `pnpm-lock.yaml`, `worker/Cargo.lock`) are committed and
  CI installs from them exactly.
- Nothing released less than 3 days ago is locked. pnpm and uv won't resolve
  such versions; for cargo, pin an older one with
  `cargo update -p NAME --precise VERSION`. `make check-deps` checks every
  lockfile.
- pnpm never runs dependency install scripts unless they are explicitly allowed
  in `pnpm-workspace.yaml`.
- GitHub Actions are pinned by full commit SHA, with the version in a comment.
  Dependabot proposes updates after a 7-day cooldown.
- Before adding a dependency, check its license is compatible with Apache-2.0
  and that it is actively maintained.

## Before tagging a release

Update the release versions in the Python projects and their exact Iki
dependency pins together. Run `uv lock` and `make client` to record the
release contract. Use `make test-release-packages` to pack the SDKs, CLI
and engine locally. It needs Docker and the tools from `make setup`. It
checks the archived files and runs fresh installs without uploading them.

The `npm`, `pypi` and `crates-io` environments each require a single
deployment rule allowing tags matching `v*`. Register each project for
trusted publishing from this repository's `release.yml` and its own
registry's environment (ADR 0422). A manual run exercises the build
without publishing, even when run at a tag.

Refresh the [EKS support calendar](deploy/aws/modules/cluster/eks-standard-support.json)
from the [AWS release calendar](https://docs.aws.amazon.com/eks/latest/userguide/kubernetes-versions.html#kubernetes-release-calendar).
Check that the AWS examples and tests still use versions in standard support.

Run Nightly on `main` at the release commit. From that commit, run
`scripts/ci/require-nightly.sh yogesh-dhande/iki` to verify its result before
creating the tag. The release and image publishing workflows verify the
same result and the recorded live cloud tests before building tagged artifacts.
