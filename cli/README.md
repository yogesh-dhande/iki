# iki-cli

Install with `pip install iki-cli` on Python 3.12 or later. Each release
matches the server's OpenAPI `info.version` and pins its Python SDK,
spec and compiler to that version. Use it with that release and later
servers through the deprecation window of the operations you use. Each Iki
release publishes the CLI on PyPI. Until the first release is published,
run it [from a source checkout](#from-a-source-checkout).

`iki bundle verify` and `iki bundle reconcile` work offline on Python 3.12
and later. Run
`iki deploy build`, `iki plugin makemigrations` and
`iki plugin test --upgrade-from` on Python 3.14 or later, where the CLI
also installs the matching server engine.

The `iki` command-line tool for plugin authors and deployments: the
`iki plugin` commands `validate`, `build`, `makemigrations`, `preflight` and `test`,
`iki bundle verify` and `iki bundle reconcile`, `iki deploy build`, and `iki starter` for a project's review setup.

A deprecated command or option stays through the end of the first LTS
line that includes its deprecation. Command help names the replacement.
The CLI prints API deprecation warnings on standard error so scripts can
keep reading JSON from standard output.

The CLI uses the Python SDK for API calls. When a command creates or
launches work, the SDK keeps the same `Idempotency-Key` through automatic
retries. Running the command again starts a new submission.

## From a source checkout

Run the CLI, the Python SDK and `iki-worker` from a checkout of Iki's
repository until the first release is published, or to match a
[dev cluster](../deploy/dev/README.md) you run from the same checkout. You need
[uv](https://docs.astral.sh/uv/) 0.13.7 or later, [rustup](https://rustup.rs/)
and a C compiler (`build-essential` on Ubuntu). rustup installs the Rust
toolchain the checkout pins.

```sh
git clone https://github.com/yogesh-dhande/iki.git
cd iki
uv sync --locked
make test-wasm
(cd worker && cargo build --release --locked -p iki-worker)
export PATH="$PWD/.venv/bin:$PWD/worker/target/release:$PATH"
iki --version
iki-worker --version
```

`uv sync` installs the CLI, the SDK and the server engine on Python 3.14.
`make test-wasm` builds iki-wasm, which `iki plugin validate` needs to check
the rules of Iki's core plugin for any plugin. The `export` puts `iki`,
`iki-worker` and the checkout's `python` on `PATH` in this shell. Run it
again from the checkout in a new shell. Then work on your plugin in its own
directory, outside the checkout.

## Signing in

```sh
iki login https://iki.example.org
iki whoami
iki logout
```

Enter the code in your browser and choose what to allow. Use
`--no-browser` to open the page yourself. The default scopes are
`read`, `write` and `run`. Repeat `--scope` to choose a different set.
The CLI and Python SDK keep your sign-in in the system keyring where
available, otherwise in a file only you can read. Use `iki whoami --json`
to read the account details in a script. `iki logout` revokes and forgets
the saved sign-in.

For a service account, set `IKI_ISSUER` to the deployment origin and
supply `IKI_CLIENT_ID` and `IKI_CLIENT_SECRET` through the environment.
The SDK renews access in memory. For a fixed token use `IKI_URL` and
`IKI_TOKEN`. Clear these variables before signing in as a person.
[Automate Iki with a service account](../docs/guides/automate-iki.md)
sets up a service account and its scopes step by step.

## `iki starter`

Use `iki starter list --project "$SERVICE"` to see the installed starters and the
service project's current selection. The plate assay plugin's dose-response
starter chooses how the project's fits are reviewed, under core's result review,
and grants the shared lab roles that play its parts. Supply the service project
UUID and a membership UUID from that project for each role. Repeat `--role` to
assign a role to more than one member.

```sh
iki starter preview iki/plate_assays.dose_response --version 1.1.0 --flow regulated_qc \
  --project "$SERVICE" \
  --role "iki/lab_roles.analyst=$ANALYST" \
  --role "iki/lab_roles.reviewer=$REVIEWER" \
  --role "iki/lab_roles.qa=$QA"
```

When the preview lists changes, review the proposed grants. Run
`iki starter apply` with the same arguments and `--plan` set to the printed plan
ID. If the plan changes, the CLI prints the current plan for review. If preview
reports `Already applied`, setup is complete. A service that takes requests also
applies `iki/requests.delivery_review`, which chooses how what it delivers is
reviewed: it can't receive a request until it has.

Projects choose how notebook entries, including experiments, are signed. Their
review choices bind the author, reviewer and QA slots to the core notebook roles.

```sh
iki starter preview iki/core.notebook_review --version 1.1.0 \
  --flow author_signed --project "$PROJECT" \
  --role "iki/core.notebook_author=$AUTHOR"
```

A starter (`kind: Starter`) is named by its qualified name, and its flows are
its procedure's. It binds each part of the procedure to a lab role, the shared
`iki/lab_roles` one unless it says otherwise; `--slot` has another declared
role play a part:

```sh
iki starter preview acme/hplc.purity_review --version 1.0.0 --flow regulated_qc \
  --project "$PROJECT" \
  --slot "reviewer=acme/hplc.method_reviewer" \
  --role "iki/lab_roles.analyst=$ANALYST" \
  --role "acme/hplc.method_reviewer=$REVIEWER" \
  --role "iki/lab_roles.qa=$QA"
```

An Org Admin makes one the deployment's default for its type, for every
project that hasn't chosen, with a reason kept in the audit log:

```sh
iki starter default acme/hplc.purity_review --version 1.0.0 --flow regulated_qc \
  --reason "SOP-QA-014 v3 covers release purity."
iki starter clear-default acme/hplc.purity_review --reason "Replaced by SOP-QA-020."
```

To run the worked Tox21 experiment, follow the
[assay tutorial](../docs/guides/first-dose-response-assay.md).
The starter commands use the same credentials as `iki whoami`.
Use `--url` to select a deployment and `--json` to print the full response.

## `iki plugin validate`

Checks every manifest in a plugin against the `iki/v1` spec (see
[`spec/`](../spec/README.md)): the JSON Schemas, UCUM units, references
between types and plugins, the rules for tables, indexes, identities and
settings, and what its actions read, write and run in.

In Iki's source checkout, after changing the protein's `molecular_weight`
unit from `u` to `Da`, validation with the development cluster's lockfile,
which supplies the plugins protein depends on, finds the mistake:

```console
$ iki plugin validate plugins/protein --lock deploy/dev/plugins.lock.yaml --allow-local
Resolved iki/dna from …/plugins/dna.
Resolved iki/lots from …/plugins/lots.
Resolved iki/oligo from …/plugins/oligo.
Resolved iki/inventory from …/plugins/inventory.
Resolved iki/lab_roles from …/plugins/lab_roles.
plugins/protein/types/protein.yaml:31:11: error: `Da` isn't a UCUM unit. [unknown-unit]
 31 |     unit: Da
    |           ^
  hint: `u` is the unified atomic mass unit (the dalton); `g/mol` is molar mass.
…
1 error in plugins/protein.
```

| Option             | What it does                                                                                   |
| ------------------ | ---------------------------------------------------------------------------------------------- |
| `DIRECTORY`        | The plugin's directory, holding `plugin.yaml`. Defaults to the current one.                    |
| `--with DIRECTORY` | A plugin this one depends on, so references to it can be checked. Repeatable.                  |
| `--lock FILE`      | Fetch the dependencies pinned in a [deployment lockfile](#use-deployment-pins-when-authoring). |
| `--settings FILE`  | Also check a deployment's values for the plugin's settings (a YAML mapping).                   |
| `--format text`    | For people: file, line and column, the source line, and a hint (the default).                  |
| `--format json`    | For tools: every problem with its stable `code`, location and path.                            |
| `--format github`  | GitHub Actions annotations, so problems show on the pull request's diff.                       |
| `--strict`         | Fail on warnings too.                                                                          |

It exits with 0 when the plugin is valid, 1 when there are problems (or
warnings, with `--strict`), and 2 for a usage mistake. Colors follow
`NO_COLOR` and `FORCE_COLOR`. A `provisional-key` notice flags a usable
form that may evolve. It leaves the warning count and `--strict` status
alone. JSON output lists these diagnostics in `notices`.

## `iki plugin makemigrations`

After changing a plugin's manifests, make the migration that changes the
database to match, and commit it with the change. It needs no database.
After renaming the protein's `gene` field to `gene_symbol`:

```console
$ iki plugin makemigrations plugins/protein --lock deploy/dev/plugins.lock.yaml --allow-local
…
Was protein.gene renamed to protein.gene_symbol (a CharField)? [y/N] y
Migrations for 'iki__protein':
  plugins/protein/migrations/0002_part01_schema_remove_protein_gene_trgm_8bd0b30d217af9b5cd3e_and_more.py
    - Remove constraint iki__protein_protein__gene__not_empty from model protein
    - Remove constraint iki__protein_protein__gene__one_line from model protein
    - Remove index gene_trgm_8bd0b30d217af9b5cd3e from protein
    ~ Rename field gene on protein to gene_symbol
    ~ Rename field gene on protein_history to gene_symbol
  plugins/protein/migrations/0002_part02_data_remove_protein_gene_trgm_8bd0b30d217af9b5cd3e_and_more.py
    ? Record that protein_history.gene is now gene_symbol
  plugins/protein/migrations/0002_remove_protein_gene_trgm_8bd0b30d217af9b5cd3e_and_more.py
    + Create index gene_symbo_trgm_d424d9df453ccb on field(s) gene_symbol of model protein
    + Create constraint iki__protein_protein__gene_symbol__not_empty on model protein
    + Create constraint iki__protein_protein__gene_symbol__one_line on model protein
```

It runs Django's makemigrations, with its questions about renames, and adds
Iki's rules for history (see [ADR 0033](../docs/adr/0033-plugin-codegen-and-migrations.md)):

- To remove a field, mark it `removed: true`. Its column goes and its
  history stays. A field that simply disappears is refused.
- Types and extensions can't be deleted.
- A field's type can only change when its history can follow: text stays
  text, and whole numbers may become floats.
- A quantity's unit can change, and the migration converts the stored
  values, current and historical.
- Renaming a type renames its entities' type too.

It writes the migration in `iki_server.plugins.operations` alone, which Iki
keeps working across its releases and Django's, and has it depend on the
release anchor of the oldest Iki the plugin's `iki:` admits rather than on
Iki's own migrations (see [ADR 0296](../docs/adr/0296-plugin-migrations-use-ikis-operations-and-depend-on-release-anchors.md)
and the [manifest spec](../spec/README.md#migrations)). `validate`, `build`
and `iki deploy build` refuse a migration that imports anything else, or
that needs a newer Iki than `iki:` admits.

| Option             | What it does                                                                                                   |
| ------------------ | -------------------------------------------------------------------------------------------------------------- |
| `DIRECTORY`        | The plugin's directory. Defaults to the current one.                                                           |
| `--with DIRECTORY` | A plugin this one depends on, directly or not, with its migrations. Repeatable.                                |
| `--lock FILE`      | Fetch the dependencies and their migrations from a [deployment lockfile](#use-deployment-pins-when-authoring). |
| `--name NAME`      | A name for the migration.                                                                                      |
| `--check`          | Write nothing; fail if the manifests have changes no migration has (for CI).                                   |
| `--dry-run`        | Show what the migration would do; write nothing.                                                               |
| `--no-input`       | Ask nothing: renames aren't detected, and questions Django needs answered fail.                                |
| `--merge`          | Merge migrations that branched, such as after two pull requests.                                               |
| `--empty`          | Write an empty migration, to fill in by hand (for data changes).                                               |

## `iki plugin preflight`

Check a built plugin's manifest against the records in a deployment before
promoting it there. Run as an Org Admin who can read every project, including archived projects.

```sh
iki plugin preflight build/plugins/iki_plugin_iki__dna/manifest.json --url https://iki.example.org --json
```

Sign in with
`iki login https://iki.example.org --scope read --scope admin` or set `IKI_URL`
and `IKI_TOKEN` with an all-project token with the `read` and `admin` scopes. The CLI
groups findings by type, with an affected count and up to five example
HRIDs for each. SQL checks give exact counts. For checks that require
a sample, the report names the check and gives the number of records
examined. A partial sample gives a lower bound for that finding. The
CLI exits with 0 for a clear report, 1 when the deploy requires
acknowledgement, and 2 for input, connection or access errors. The API
accepts the same manifest as the JSON body of
`POST /api/v1/plugins/{namespace}/{name}/preflight`.
See the [promotion procedure](../deploy/config-template/README.md#how-a-change-reaches-a-deployment).

## `iki plugin build`

Compiles plugins into Django apps for the server: a package
`iki_plugin_<namespace>__<name>` per plugin (its label, as `iki/protein` is
`iki__protein`), with its models and migrations, and
`iki_installed_plugins`, which the server installs. Give every plugin a
deployment installs; their dependencies must be among them.

```console
$ iki plugin build plugins/lab_roles plugins/inventory plugins/lots plugins/oligo plugins/dna --output build/plugins
Built build/plugins/iki_plugin_iki__lab_roles
Built build/plugins/iki_plugin_iki__inventory
Built build/plugins/iki_plugin_iki__lots
Built build/plugins/iki_plugin_iki__oligo
Built build/plugins/iki_plugin_iki__dna
```

## `iki plugin stubs`

Generate action-specific Python type hints for the projected input record
values, parameters, and plugin settings.

```sh
iki plugin stubs assign_storage . --output scripts/assign_storage_types.pyi
```

The second argument is the plugin directory, which defaults to the current
directory. Omit `--output` to write the module to standard output. Use
`--with DIRECTORY` or `--lock FILE` for dependencies as with
`iki plugin validate`. Regenerate the stub after changing the action or
the declarations it uses. See [typed Python actions](../spec/README.md#typed-python-actions)
for how to use the module with `iki_action`.

## `iki plugin test`

Runs a plugin's action and record tests from its `tests/` directory. Each
`kind: ActionTest` fixture tests an action's proposed writes. See
[ADR 0093](../docs/adr/0093-plugin-action-tests-run-fixtures-through-the-worker.md)
and the [action test spec](../spec/README.md#action-tests). For each, Iki makes the
run input the server would, runs the action with `iki-worker run --local`,
and checks what it writes: against `run-output/v1`, against what the action
declares it changes, and against the test's `expect`.

A [`RecordTest`](../spec/README.md#record-tests) checks the records actually
saved, the rules or guards that refuse a change, review permissions and
signatures, and whom a declared notification tells. Give the server tools
Python 3.14 or newer and a PostgreSQL user with `CREATEDB`. Iki builds and
migrates a scratch database, runs the selected scenarios, then drops it.
Record tests work without a worker.

```sh
iki plugin test . --lock path/to/plugins.lock.yaml --database "$TEST_DATABASE_URL"
```

For a [calculation](../spec/README.md#calculations), an action that `keeps` a
record, it then runs each test again with each field the calculation doesn't
declare it reads emptied, one at a time: the record's own, and those of what
its references name. If emptying one changes the result, the test fails with
`keeps-reads-undeclared`, naming the field, since a change to it wouldn't work
the record out again
([ADR 0310](../docs/adr/0310-a-calculation-is-declared-on-the-action-that-keeps-it.md)).

```console
$ iki plugin test plugins/protein
Running 2 test(s) of iki/protein 0.8.0:
  ok      haemoglobin_alpha  (0.3s)
  FAILED  cystines  (0.2s)
          tests/compute_properties.yaml
          updates.protein[0].values.extinction_coefficient_oxidized: expected 7115, got 6990
1 passed, 1 failed in 0.5s.
```

Use `--lock` to test with a deployment's dependency pins. In the Iki source
checkout, the command can also find a first-party plugin's declared
dependencies under `plugins/`. Use `--with` to give it a local dependency or
fixture plugin explicitly.

The commands run on this machine, so install what their environments need
first. It exits 1 if any test fails, or if a fixture doesn't match the
plugin, in which case nothing runs.

| Option               | What it's for                                                                   |
| -------------------- | ------------------------------------------------------------------------------- |
| `--with DIR`         | A plugin this one depends on, directly or not. Repeat for each.                 |
| `--lock FILE`        | Resolve the current build's dependencies from a deployment lockfile.            |
| `-k TEXT`            | Run only the tests whose name contains this.                                    |
| `--worker PATH`      | The `iki-worker` binary. `$IKI_WORKER`, or `iki-worker` on the PATH.            |
| `--upgrade-from REF` | Also test the upgrade from the plugin at this git commit (below).               |
| `--from-lock FILE`   | Resolve the earlier build's dependencies from a baseline lockfile.              |
| `--database URL`     | PostgreSQL for record tests and upgrades. Defaults to `$IKI_TEST_DATABASE_URL`. |
| `--no-rollback`      | Don't roll the upgrade back: for one meant to be one-way.                       |

With `--upgrade-from`, it also tests the plugin's upgrade from an earlier
commit, such as a pull request's base
([ADR 0094](../docs/adr/0094-a-plugins-upgrade-is-tested-from-an-earlier-commit.md)).
On a scratch database it makes on the `--database` server, it deploys the
plugin as it was then and creates that commit's action-test entities as
samples. It then deploys the plugin as it is now, and checks every sample
is still there with its history. Last, it deploys the earlier commit again,
as a rollback, and checks the samples' values came back. The database is
dropped at the end.

The samples are the action tests marked `upgrade: true` at the earlier commit,
else the current ones marked so, else every action test's inputs at the
earlier commit. A marked test's inputs are complete records, which an
unmarked test's needn't be. Before the slow steps, it lists the samples by
type, and names each changed type that no sample is of.

The earlier build reads the base commit's dependencies from the same Git
repository. For dependencies in other repositories, give it the deployed
lockfile with `--from-lock`. The candidate uses `--lock`, the checkout's
first-party discovery, or the explicit `--with` directories. The rehearsal
prints the source and commit used for each locked dependency. It checks
fixtures from the base against the earlier build's own types.

For a backfill, make an empty migration (`iki plugin makemigrations --empty`)
and define a function in it that reads one row and returns a mapping of field
names to new column values. An empty mapping skips the row. Foreign-key
columns take IDs. Keep state transitions in the generated state operations.

```python
from iki_server.plugins import operations as iki


def fill_notes(row):
    return {"notes": row.name} if row.notes is None else {}


class Migration(iki.Migration):
    dependencies = [
        ("acme__lab", "0002_notes"),
    ]

    operations = [
        iki.MigrateValues(
            "Sample",
            fill_notes,
            version="1.1.0",
            migration="0003_fill",
            reason="Copy the sample label into the notes.",
        ),
    ]
```

Save this example as `0003_fill.py`. Its changes appear in provenance with
their system revision and reason. A `backwards` callback can supply values to
restore. This example is one-way. In a marked upgrade fixture with one
`sample` input whose name was S1, write `after: { sample: [{ notes: S1 }] }`.
A newly added field taking its manifest default needs no expectation.

Before it migrates anything, it compares the record contracts and field
groups of every plugin in both builds, using the same checks as
`iki deploy build --baseline`
([ADR 0095](../docs/adr/0095-a-plugin-says-which-iki-it-works-with-and-versions-its-changes.md)).
If what a type's entities may hold changed, such as a field added or a
rule tightened, its `schema_version` must be higher: plugins that depend on
it pin schema versions. A new label, description, display unit, link or
index doesn't count. If the migrations changed and the plugin's `version`
didn't, it says so, and passes.

```console
$ iki plugin test plugins/protein --upgrade-from origin/main \
    --lock candidate/plugins.lock.yaml --from-lock baseline/plugins.lock.yaml \
    --database postgres://postgres@localhost:5432/postgres
…
Upgrading iki/protein from 3f2a1c9b7e0d (0.7.0) to 0.8.0 on the scratch database iki_upgrade_5c1e9a07, with 2 sample(s):
          Samples by type: iki/protein.Protein 2.
  ok      each type whose record contract changed has a higher schema_version
  ok      migrated to the earlier commit and made the samples  (9.9s)
  ok      upgraded: the samples and their history are intact  (1.1s)
  ok      rolled back: the samples have their values  (0.8s)
```

### Use deployment pins when authoring

```sh
iki plugin test . --lock path/to/plugins.lock.yaml
```

`validate`, `makemigrations`, `stubs`, and `test` take the deployment's `PluginLock`
with `--lock`. The directory argument supplies the plugin you are editing.
The command follows all of its declared dependencies and, for `test`,
the plugins named by fixture types, review procedures and lab roles. The
deployment fetcher uses the
same verified commit, cache and mirror rules as `iki deploy build`. Give
credentials to Git's credential helper for private repositories. Use
`--cache DIRECTORY` and repeat `--mirror URL` as for a deployment build.
`--allow-local` permits development lockfiles, and `--test-only` permits
Iki's own teaching and test sources. A `--with` directory can supply a
plugin absent from the lockfile. Keep one source per dependency.

These commands use the lock to find dependency sources and HRID overrides.
For deployment settings and compute validation, use `iki deploy build`.

## `iki bundle verify`

Checks a bundle exported from Iki
([ADR 0096](../docs/adr/0096-bundles-carry-entities-between-deployments-with-their-history.md))
and the electronic signatures it carries
([ADR 0126](../docs/adr/0126-an-electronic-signature-is-bound-to-the-revision-it-signs.md)),
without Iki: for an auditor, a partner, or an archive years later. It checks
the bundle's own signature and every member against its manifest, then each
signature: its key signed it, it names its record, revision and change, the
content it signed hashes to what it names, and the bundle's history of the
record is still that content, every value of it, read through what was done
to it since (plugins' migrations, imports naming people and registry entries
as they are where they landed). A key you trust must vouch for that too: the
signing key of the deployment that exported the bundle
([ADR 0148](../docs/adr/0148-a-signature-reads-its-record-through-what-migrations-did-since.md)).

```console
$ iki bundle verify lot-a.tar.gz --trust prod=ed25519:riAtz4…
The bundle checks out, signed by prod's key.
ok   LOT-000001: Authored by Ada Lovelace on 2026-11-18 at 14:03:22 UTC. Meaning: Authorship. (carried)
ok   LOT-000001: Approved by Grace Hopper on 2026-11-18 at 15:10:04 UTC. Meaning: QA approval. (carried)
2 signatures, all valid.
```

| Option                   | What it does                                                                                                             |
| ------------------------ | ------------------------------------------------------------------------------------------------------------------------ |
| `BUNDLE`                 | The bundle: a `.tar.gz` exported from Iki.                                                                               |
| `--trust DEPLOYMENT=KEY` | Trust KEY as DEPLOYMENT's bundle key; the signing keys the bundle lists are then trusted too.                            |
| `--key KEY`              | Trust KEY for signatures, and for what was done since, whatever the bundle lists: from `GET /api/v1/signing-keys` there. |
| `--json`                 | Print the result as JSON, with every check.                                                                              |

It exits with 0 when the bundle and every signature check out, 1 when
anything doesn't (an untrusted key included), and 2 for a usage mistake.

## `iki bundle reconcile`

Compares the audit events a bundle carries with your own copy of its source
deployment's `iki.audit` log stream, by event ID
([ADR 0423](../docs/adr/0423-a-copy-of-the-audit-log-reconciles-by-event-id.md)),
without Iki. The copy is what your SIEM or log archive kept, one JSON object
a line. Each event on both sides must digest to the same SHA-256
(`event_sha256`). Each event the copy logged before the bundle read the
database, within the bundle's audit scope, must be in the bundle.

```console
$ iki bundle reconcile kinases.tar.gz audit-2026-12.ndjson --trust prod=ed25519:riAtz4…
The bundle checks out, signed by prod's key.
It carries the audit events of its project committed by 2026-12-27T17:02:11.204518+00:00.
1284 events match the bundle; 3 logged after it was read.
The copy and it reconcile.
```

| Option                   | What it does                                         |
| ------------------------ | ---------------------------------------------------- |
| `BUNDLE`                 | The bundle: a `.tar.gz` exported from Iki.           |
| `COPY`                   | Your copy of the log stream, one JSON object a line. |
| `--trust DEPLOYMENT=KEY` | Trust KEY as DEPLOYMENT's bundle key.                |
| `--json`                 | Print the result as JSON, with every discrepancy.    |

It exits with 0 when the bundle is signed by a key you trust and the copy
and it reconcile, 1 when they don't, and 2 for a usage mistake. A line that
names a discrepancy starts with `FAIL`. `iki-server reconcile_audit COPY`
compares a copy with the deployment's database in the same way.

## `iki deploy build`

In a deployment's config repository, build the plugins its
`plugins.lock.yaml` pins (see [`spec/`](../spec/README.md#a-deployments-lockfile)),
for its server image:

```console
$ iki deploy build deployments/prod --output build/plugins
Fetched iki/dna at 4f1c2b9e0d6a from https://github.com/yogesh-dhande/iki.git
Fetched acme/assays at 9b2e4c1d0a7f from https://github.com/acme/iki-assays.git
Built build/plugins: iki/dna 0.4.2, acme/assays 1.2.0.
$ docker build -f plugins.Dockerfile \
    --build-arg IKI_SERVER_IMAGE=ghcr.io/yogesh-dhande/iki-server:0.1.0@sha256:… build
```

It fetches each plugin at its commit and checks them together, along with
the deployment's settings for each and that their migrations are complete.
If the deployment has a `compute.yaml`, it checks its templates and bindings
against the plugins' environments and actions
([spec](../spec/README.md#a-deployments-compute)), and writes them as
`compute.json` for the server. It writes the same bytes for the same lockfile. Git may only use https and
ssh, and never prompts; credentials come from git's helpers, as CI sets
them up. See [ADR 0034](../docs/adr/0034-deployment-lockfile-and-plugin-builds.md).
Use the server image of the same Iki version: the server refuses plugins
another version built.

| Option                         | What it does                                                                   |
| ------------------------------ | ------------------------------------------------------------------------------ |
| `DEPLOYMENT`                   | The deployment's directory, holding `plugins.lock.yaml` (or the lockfile).     |
| `--output DIRECTORY`           | Where to write the plugins. Replaces an earlier build there, and nothing else. |
| `--baseline FILE`              | Check the candidate against a snapshot of the deployment's plugin baseline.    |
| `--workers DIRECTORY`          | Also write what the deployment's workers need (below).                         |
| `--images FILE`                | Also list the images its container-tier runs use, for its build to approve.    |
| `--environments-dir DIRECTORY` | Where the worker image builds environments (default `/opt/iki/envs`).          |
| `--allow-local`                | Accept `local:` plugins, for development. Servers refuse them unless told to.  |
| `--test-only`                  | Accept Iki's example, template and fixture sources for CI and live tests.      |
| `--mirror URL`                 | Fetch Iki's own plugins from this mirror of Iki's repository. Repeatable.      |
| `--cache DIRECTORY`            | Where to keep fetched repositories (default `~/.cache/iki/git`).               |

For an upgrade, export the baseline from the deployment's database using
`iki-server export_plugin_baseline > deployed-plugins.json`. Pass
`--baseline deployed-plugins.json` to the offline build, including in CI.
The file says how it's written with `format_version: 1`, and the build reads
only a format it knows. The build then requires a higher `schema_version` for changed record
contracts and field groups, even if the plugin's author didn't run
`iki plugin test --upgrade-from`. It also checks providers against their
[consumers’ release ranges](../spec/README.md#plugin-dependency-versions).
A range that spans a breaking change stops the build before it writes the
output. On a first installation there is no deployed baseline to supply.

By default, the build checks every active and detached pin against the teaching
and fixture directories in Iki's repository and its configured mirrors. To deploy
a recipe, copy it to your repository, give it your lab's plugin identity and pin
the reviewed commit. CI and live tests can use official fixtures with
`--test-only`. For a fixture from a local checkout, pass both `--test-only` and
`--allow-local`.

`--images` includes the applicable deployment-supplied digest for each
container template whose environment requests an image. The list is for
admission approval. The deployment pulls each supplied image from its
registry when it launches a run.

With `--mirror`, Iki's own plugins (`iki/...`) come from the mirrors given,
in order, and never from Iki's repository: the deployment's
`plugins.mirrors`, for a site that can't reach github.com. Each must be at
the commit the lockfile pins, with a tree Iki's repository has had, as this
`iki-cli` knows them, so a mirror can't serve a commit of its own. The build
records where each plugin came from, and the server refuses plugins from a
mirror its deployment doesn't name
([ADR 0114](../docs/adr/0114-ikis-own-plugins-can-come-from-a-mirror.md)).

With `--workers build/worker`, it also writes what the deployment's
backend workers need, from the same commits as the server, so the two
agree on what each run's code is
([ADR 0047](../docs/adr/0047-workers-run-only-the-code-a-run-was-launched-with.md)):

- `plugins/<label>/`: each plugin's code at its commit, by its label
  (`iki__protein`);
- `plugins/plugins.json`: what the worker tells the server it has;
- `build-environments.sh`: builds each Python or conda environment the
  plugins declare for the backend or self-hosted tier, installing only the
  packages its requirements file or lockfile pins, by hash.

The worker image's Dockerfile copies `plugins/` to `/opt/iki/plugins` and
runs the script. The staged plugin files are the same files a self-hosted worker
downloads in the server's plugin archive. Both include environment setup, runtime
data and redistribution notices. Keep action fixtures in `tests/` and teaching
files in `examples/` at the plugin root. Run them from the source checkout.
[Runtime distribution](../docs/adr/0219-plugin-archives-and-worker-images-use-the-same-runtime-files.md)

```console
$ iki --version
iki 0.1.0.dev0
```
