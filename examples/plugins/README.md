# Plugin examples for lab authors

Use a worked plugin as the starting point for a procedure your lab owns. To
start a new plugin, the [plugin template](../../plugin-template/README.md)
includes one record type, one action, its smoke tests and a GitHub Actions build.
Iki's installable first-party plugins live in [`plugins/`](../../plugins).

A lab's plugin runs on a deployment built from its own plugin lock, through
Helm or on a cloud, and you can try it on the [dev cluster](../../deploy/dev/README.md).
A one-machine installation runs exactly Iki's own plugins
([Where your plugin runs](../../plugin-template/README.md#where-your-plugin-runs)).

- [Analytical testing](analytical_testing/README.md) gives an analytical core its own
  request for a panel of measurements, and a signed result for each one.
- [Automatic calibration impact tracing](calibration_tracing/README.md) runs
  Equipment's own trace, opening impact cases for affected measurements, when an
  engineer marks an instrument's calibration as failed.
- [Hosted model adapter](hosted_models/README.md) submits a job to a fictional
  provider and imports its result when the job finishes. Use it to adapt an
  asynchronous service your lab has approved.
- [Independent construct review](construct_review/README.md) adds a reviewed Assembly
  for labs that require someone other than the builder or a later editor to verify a
  matching comparison and lock the record.
- [Liquid handling](liquid_handling/README.md) records plates and the transfers
  between them, and exports transfers as a Tecan worklist for Freedom EVOware or
  FluentControl. Its writer is a plugin's own export format, in Rust (ADR 0230).
- [LIMS connector](lims_connector/README.md) imports changed proteins from a
  LIMS and sends name changes back under the project’s chosen policy.
- [Oligonucleotide design](oligo_design/README.md) registers a strand from its
  known bases and a lab’s standard pattern of modifications.
- [Protein production](protein_production/README.md) gives a production core its own
  request for a protein and a mass, and the lot it returns.
- [Protein translation](protein_translation/README.md) chains Protein's own
  translation and property calculation for labs that characterize each
  translated protein.
- [qPCR instrument intake](instrument_intake/README.md) sends each QuantStudio
  run from the instrument PC to a facility's project, and reads its wells and
  standard curves once the file is scanned clean.
- [Request priority](request_priority/README.md) ranks a core facility's queue
  by its own agreed ranking of the projects it serves, as each request arrives.
- [Sample storage labels](storage_labels/README.md) expands a lab’s location
  codes and displays them on sample labels. It includes an approved reference
  dataset, a DNA extension, a two-step workflow and a creation trigger.
- [Sequencing service](sequencing_service/README.md) gives a sequencing core its own
  request for a method and tubes, and each tube's reads or public run accession.

## Copy and name a plugin

Choose a directory containing `plugin.yaml`. Its README describes the lab
situation, the settings and actions to adapt, and the dependencies to check
out. The steps here use the dependency-free template. Copy it into a new
repository as [Copy and test the plugin](../../plugin-template/README.md#copy-and-test-the-plugin)
does, `cp -R plugin-template ../lab-storage` from the root of Iki's checkout.
For an example, give its directory in place of `plugin-template`. The copy
keeps the tests, scripts and hidden CI files. A new plugin identity starts
with fresh migrations, so remove the copied `migrations/0001_initial.py`
before you make its migration.

In `plugin.yaml`, change `acme/example` to your plugin's identity, such as
`acme/lab_storage`, and give it the title your users should see. The identity
determines table names. Update qualified references in the copied manifests,
scripts and tests before the first migration. Keep other plugins' names on
their types and actions. A workflow step or trigger runs the plugin's own
action by name, or a dependency's in full, such as
`iki/protein.compute_properties`.

## Test and build the copy

Use the same Iki CLI and worker version as the deployment. Install any tools
the example's actions use. The storage template invokes Python 3 as `python`,
so activate a Python environment that provides that command. Put `iki-worker`
on your PATH or set `IKI_WORKER` to its executable. Check out the dependencies at the commits
your deployment pins. Repeat `--with` for each direct and transitive dependency
when validating, making migrations and testing. Give `build` those directories
as positional arguments.

```sh
iki plugin validate .
iki plugin makemigrations .
iki plugin makemigrations . --check --no-input
iki plugin test .
iki plugin build . --output ../build-lab-storage
```

Review the generated migration for your plugin's new name. Commit it with
the manifests and tests. In the [template's CI workflow](../../plugin-template/.github/workflows/ci.yml),
set `IKI_VERSION` to your deployment’s version. If you add dependencies, pin their commits and add their directories to the CLI calls.

## Deploy the reviewed copy

In the deployment's `plugins.lock.yaml`, add the lab's plugin name,
its repository URL and the full commit SHA. Include `path` if the plugin
is in a subdirectory. Pin each dependency in the same lockfile and provide
the environment bindings and settings the recipe uses. Build from the
deployment config repository.

```sh
iki deploy build deployments/staging --output build/plugins --workers build/worker
```

Promote the tested commit using the [deployment guide](../../deploy/config-template/README.md).
Production builds refuse pins into the official teaching directories, including
pins to Iki mirrors. A test deployment that builds those sources in place uses
`--test-only`, with `--allow-local` as well for a local lockfile entry.

## Contribute an example

Put the plugin in its own directory under `examples/plugins/`, give it a
nonreserved name, and add a link and its use case to this index. Include a
README and tests a lab can keep after copying it. Record the source and
license of any sample data the recipe uses. From the root of the Iki checkout,
run the example checks used in CI.

```sh
uv run --locked python scripts/ci/check_plugin_examples.py
```
