# Iki plugin template

Use this template when your lab needs its first project record and an action that
updates it. The `Sample` type stores a name and a storage location. The
`assign_storage` action fills an empty storage field with the location you
choose. The default is `-80 °C freezer`. The action uses Python's standard
library and has no plugin dependencies.

## Where your plugin runs

Your plugin runs on a deployment built from its own plugin lock: a Helm
deployment, or one on [AWS](https://github.com/yogesh-dhande/iki/tree/main/deploy/aws)
or [Google Cloud](https://github.com/yogesh-dhande/iki/tree/main/deploy/gcp),
each with a [deployment config repository](https://github.com/yogesh-dhande/iki/blob/main/deploy/config-template/README.md).
To try it while you write it, add it to the
[local dev cluster](https://github.com/yogesh-dhande/iki/blob/main/deploy/dev/README.md)
with `local:`. An installation made with the
[one-machine installer](https://github.com/yogesh-dhande/iki/blob/main/docs/installer.md)
runs exactly Iki's own plugins, from the release's signed image. It doesn't
load a lab's plugin
([ADR 0400](https://github.com/yogesh-dhande/iki/blob/main/docs/adr/0400-a-one-machine-installation-runs-every-first-party-plugin.md)).

## Start with records only

Your first plugin can be just the typed record your lab keeps. That takes two
YAML files, `plugin.yaml` and `types/sample.yaml`, plus the generated
migration. After copying the template (next section), remove what runs the
action. Keep `.github/`, since its checks still apply.

```sh
rm -r actions environments scripts tests
iki plugin validate .
```

Validation lists what it loaded from each directory, so check those counts
against what you wrote. Iki reads each kind of manifest only from its own
directory. A manifest anywhere else, such as under a misspelt `tpyes/`, is a
`misplaced-manifest` error, not a file left out without a word. Then generate
the migration and deploy it as below. A records-only plugin has no
environments, so it needs no environment binding when you deploy it, and its
first record is the sample you create. To add an action, a workflow or a
component later, add its directory, then validate and test with the same
commands.

## Copy and test the plugin

From the Iki source checkout, copy the whole directory into a new repository.
This includes the GitHub Actions workflow and the agent skills.

```sh
cp -R plugin-template ../sample-intake
cd ../sample-intake
git init -b main
```

In `plugin.yaml`, replace `acme/example` with a permanent name under your lab's
namespace, such as `yourlab/sample_intake`. Update its title, description and
license. Choose the name before the first deployment because it determines the
database table names. Edit `types/sample.yaml` for the fields you collect.
If you change the storage field or the action's location parameter, update
`actions/assign_storage.yaml`, `scripts/storage.py` and `tests/storage.yaml`
together.

`scripts/storage.py` reads its run and writes what it changes with
`scripts/iki_action.py`, Iki's action helper: `run.input("sample")`,
`run.params`, `out.update(…)`, and `iki.Refused` for a reason the run's page
shows. Keep the helper unchanged. `iki plugin vendor .` writes the version your
Iki CLI has, and `iki plugin validate .` refuses a copy that was edited. Compare
types with `iki.is_a(entity, "iki/protein.Protein")`, which a lab's own subtypes
pass, never with `entity["type"] ==`.

The sample action declares `reads: [storage]` because its command needs
the current location. Iki supplies the record ID separately, so the command
can still identify the sample it updates. When you change the command,
review the fields in `reads` with its test.

Use a field list when an input carries files or references. Include a file
field in `reads` if the command needs that file. Use `include` if the
command needs the record a reference points to. Iki supplies the fields used
by runtime roles and the references named in `include` alongside the
explicitly listed fields. An input without `reads` receives its whole
record, including file values. The
[storage labels actions](https://github.com/yogesh-dhande/iki/tree/main/examples/plugins/storage_labels/actions)
read only `storage` from samples that can also reference other records.

To read a compressed file, FASTQ, AIRR rearrangements or HELM, use Iki's plugin
runtime (`from iki_runtime import fastq, text`) rather than a reader of your own. An
environment Iki builds installs it when it declares `iki_runtime: true`; an image
you bring, and the Python you test with, install `iki-plugin-runtime` from PyPI at
your Iki's version. `iki_runtime.helm` reads HELM as Iki does, with iki-wasm: declare
`iki_runtime: { helm: true }` and pin `wasmtime==51.0.0` in the requirements.

Use the Iki CLI and worker release that matches your deployment. Set
`IKI_VERSION` in `.github/workflows/ci.yml` to the same version. Put the worker
binary for your machine on `PATH`. The local worker runs the action with Python 3
as `python`. If that command is missing, run `uv venv --python 3.13 ../iki-test-env`
and activate it with `. ../iki-test-env/bin/activate` before testing. [Worker releases](https://github.com/yogesh-dhande/iki/releases)

Each Iki release publishes the CLI on PyPI and the worker as a release
asset. Until the first release is published, run both
[from a source checkout](https://github.com/yogesh-dhande/iki/blob/main/cli/README.md#from-a-source-checkout)
and leave out the `export` and `uv tool install` lines below.

```sh
export IKI_VERSION=0.1.0  # use your deployment's release
uv tool install --python 3.14 "iki-cli==$IKI_VERSION"
iki plugin validate .
rm migrations/0001_initial.py
iki plugin makemigrations .
iki plugin makemigrations . --check --no-input
iki plugin test .
```

Remove the copied initial migration only in a new, undeployed plugin.
Review the generated migration and commit it with the manifests, action, tests
and CI workflow. CI runs the same checks with an attested release worker. On a
pull request it also migrates records from the base commit's action tests and
checks that their values and history survive upgrade and rollback.

## Deploy it

A lab's plugin goes on a deployment with a plugin lock of its own, as
[Where your plugin runs](#where-your-plugin-runs) describes. Push your plugin
repository. In the deployment's `plugins.lock.yaml`, add an
entry like this, replacing the repository URL and `sha` with your URL and the
full commit ID from `git rev-parse HEAD`.

```yaml
plugins:
  - name: yourlab/sample_intake
    git: https://github.com/yourlab/sample-intake.git
    sha: "<full commit ID>"
    state: active
```

Production builds refuse a pin to the template directory in Iki's repository
or a configured mirror. For other recipes to copy into your own repository,
see the [author examples](https://github.com/yogesh-dhande/iki/tree/main/examples/plugins).

A plugin with actions needs an environment binding in the deployment's
`compute.yaml`. Use the name of a container-tier job template your deployment
provides and the plugin name you chose above. The template must meet the
requirements in `environments/tools.yaml`. A records-only plugin has no
environments, so leave the binding out: the build refuses a binding for an
environment the plugin doesn't have. To try the plugin on Iki's development
cluster, follow [its steps for a plugin you're writing](https://github.com/yogesh-dhande/iki/blob/main/deploy/dev/README.md#try-a-plugin-youre-writing).

```yaml
apiVersion: iki/v1
kind: EnvironmentBinding
environment: yourlab/sample_intake.tools
templates: [{ template: container-small }]
```

The deployment build checks the locked plugins together and packages them in
the image. Roll out the new configuration to apply the migration and create
the Sample table.

## Make the first record

Create an empty lab project in Iki and copy its project ID. Open a Python shell
with `uv run --with "ikisci==$IKI_VERSION" python`, or with `python` when
you work from a source checkout, which has the SDK. Use your deployment URL and
the plugin name from your lockfile. Sign in to that project with permission to
read, write and run actions. A records-only plugin stops once the sample is
created.

```python
import iki

iki.login("https://iki.example.org")
project_id = input("Project ID: ").strip()
plugin = "yourlab/sample_intake"

sample = iki.entities.create(
    f"{plugin}.Sample",
    {"name": "Rack control"},
    project=project_id,
    reason="Received at sample intake",
)
sample_id = sample["id"]
run = iki.run(
    f"{plugin}.assign_storage",
    project=project_id,
    inputs={"sample": sample_id},
    params={"location": "Freezer 2, rack A"},
    reason="Placed the sample in rack A",
)
if run["status"] == "awaiting_approval":
    print("Open this run in Iki to approve or decline it:", run["hrid"])
iki.wait(run)
saved = iki.entities.get(sample_id, project=project_id)
assert saved["values"]["storage"] == "Freezer 2, rack A"
print(saved["hrid"], saved["values"]["storage"])
```

The action runs on the container tier, so a run you start from Python waits
for your approval. Open the run in Iki's web app from the HRID it prints, and
approve or decline it there. `iki.wait` returns once the run has finished. To
let your scripts start such runs without waiting, set a monthly
pre-authorisation for this sign-in in the web app. Each run it covers names it.
[Approving runs](https://github.com/yogesh-dhande/iki/blob/main/sdk/python/README.md#running-actions)

Omit `params` to use the default location. For a lab that prints storage labels,
the worked lesson includes the extension, setting, workflow and trigger to copy
and adapt. [Storage labels](https://github.com/yogesh-dhande/iki/tree/main/examples/plugins/storage_labels)

## Use another plugin

If a workflow uses an action from another plugin, list the releases you
support in `plugin.yaml`. The same range covers the provider's lab roles,
review procedures and components.

```yaml
dependencies:
  acme/tools: { version: ">=1.2,<2" }
```

Check out the commit pinned by your deployment and run
`iki plugin validate . --with ../tools`. Pass that directory to your tests
and CI too. This example accepts stable 1.x releases from 1.2.0 onward.
A range must not span a breaking change. If 2.0 breaks the contract, keep
the upper bound `<2` until you have tested the new contract, then require
`>=2`. Omit `version` to accept any release. Keep separate `types` constraints and
exact `groups` pins for the types and field groups you use.
[Dependency versions](https://github.com/yogesh-dhande/iki/blob/main/spec/README.md#plugin-dependency-versions)

## Change an installed plugin

Keep the committed migrations. Increase a type's `schema_version` when its
fields change, raise the plugin's `version`, generate the next migration with
`iki plugin makemigrations .`, and add action tests for changed behavior. If
you break a public contract, such as adding a required action input, keep the
old action alongside a new one or raise the plugin's major version (minor for
0.x). Publish a changed review procedure under a new procedure version.

Then run `iki plugin test . --upgrade-from REF` with the deployed commit as
`REF`. It needs a PostgreSQL server where it can create a scratch database,
such as a disposable local one: give its URL with `--database` or in
`$IKI_TEST_DATABASE_URL`. It deploys the plugin as it was at `REF`, saves
sample records, upgrades them to your change and rolls them back. That takes
about two minutes, so run it when a change is ready rather than at every edit.

The samples come from the action tests at `REF`. An action test may give only
the fields its action reads, which isn't enough to save a record. Mark each
action test whose inputs are complete records, with the references they need,
`upgrade: true`. The marked tests at `REF` are then the samples, or your
current marked tests if `REF` has none. Before the slow step, the output
lists the samples by type and names each changed type that no sample is of.

For a backfill on existing records, use `iki.MigrateValues` in a migration
made with `iki plugin makemigrations . --empty`, and give the expected fields
in `after` on an `upgrade: true` fixture. Each record then carries the
migration's reason. Migrations import only `iki_server.plugins.operations`, so
they keep working on later Iki releases. [Backfill example](https://github.com/yogesh-dhande/iki/blob/main/spec/README.md#backfilling-values)

The copied agent skills cover
[writing](.agents/skills/iki-write-plugin/SKILL.md),
[testing](.agents/skills/iki-test-plugin/SKILL.md) and
[upgrading](.agents/skills/iki-upgrade-plugin/SKILL.md) a plugin.
