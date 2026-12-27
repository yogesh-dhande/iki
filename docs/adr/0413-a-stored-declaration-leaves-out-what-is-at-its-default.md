# 0413. A stored declaration leaves out what is at its default

- Status: Accepted
- Date: 2026-12-26
- Refines: [0383](0383-plugin-contracts-keep-their-meaning-across-releases.md)
  (stored declarations: how they're written, the format-1 layout of run
  specs, and the fixtures that hold it)
- Builds on [0301](0301-a-review-procedure-is-declared-once-and-a-type-says-what-it-needs.md),
  [0302](0302-a-project-chooses-each-types-review-procedure-and-the-server-pins-it.md) and
  [0397](0397-a-bundles-parts-stay-bounded-however-large-its-project.md)

## Context

Iki keeps its declarations as JSON dumps of `iki_spec`'s dataclasses: the
compiled `manifest.json`, the deployment's plugin baseline, each action run's
action, each workflow run's workflow, and each installed review procedure
version, whose digest identifies it. Releases add attributes to those
dataclasses all the time, nearly always with a default that keeps earlier
declarations meaning what they meant.

A dump that writes every attribute changes whenever one is added. An
installed procedure version is kept with its digest and never changes
(ADR 0302), so a deploy compares what each plugin declares with what's
installed: if the same procedure reads differently only because a release
added an attribute, the deploy would refuse every installed procedure. The
writer had grown a list of attributes it left out when empty, one by one, to
avoid that. A run's spec has to stay readable for as long as the run is
kept, and a reader without Iki needs its layout written down, not implied by
Python attribute names at some commit.

## Decision

**One rule for every dump.** Each dump of an `iki_spec` dataclass leaves out
every attribute equal to its default, compared as JSON, so `true` is never
`1`. Reading fills each one left out back in at its default, at every depth
the dataclass's type hints reach, before anything reads the dump. Adding an
attribute with a default then writes every existing declaration as it was
written before, byte for byte: no manifest, baseline, run spec or procedure
digest changes. The rule covers the compiled manifest and its effective
declarations, the plugin baseline, procedure definitions, and the specs
runs keep, which `action_to_dict` and `workflow_to_dict` write.

**A default is part of the format.** A dump that leaves out an attribute
means its default, so changing a default changes what every such dump says.
As ADR 0383 already requires for behavior, a changed default is a new
format version, not an edit to format 1.

**An installed version is the same version however it was written.** When a
procedure version's digest differs from the installed one, the deploy
reads the installed definition and writes it again as this release does. If
that is what the plugin declares, it's the same version, and the installed
row keeps the definition and digest it was installed with. Only a different
procedure needs a new version. The first deploy of this rule installs over
definitions written in full, and accepts them on this ground.

**The format-1 run spec is published.** `run-spec/v1` is a JSON Schema of
what `ActionRun.spec` and `WorkflowRun.spec` hold: each attribute's name,
type, whether it's required and the default it reads as when it's left
out. `bundle/v2`'s run line takes its `spec` from `run-spec/v1`, beside the
line's `format_version`. A test holds the schema to the model: each
definition lists its dataclass's attributes in order, with the same
required ones and the same defaults.

**The baseline export says its format.** `export_plugin_baseline` writes
`format_version: 1` beside the revision and manifests, as the database
keeps it beside the payload, and `iki deploy build --baseline` reads only
format 1.

**Frozen specs hold every shape a run spec can.** Beside the format-1
snapshots, populated run specs are taken from real actions and workflows:
first-party ones where a product plugin declares the block, the example and
test plugins where none does. Their tests check decoded values, not only
that decoding succeeds. A meta-test walks the type hints of `Action` and
`Workflow` and fails when a dataclass they reach is in no frozen spec,
unless it's on an explicit list of shapes the schemas forbid, each with its
reason: a param is never a state field or a table, and a workflow input
keeps no `derived_from`. A new block then needs a frozen spec before it
ships.

## Consequences

- Dumps are smaller: the core plugin's compiled manifest is less than half
  its earlier size.
- Every stored dump written before this rule reads as it did, since reading
  takes either layout. The first build and deploy with this rule write the
  manifest, the baseline and new procedure definitions in the shorter form
  once; installed procedure versions keep theirs.
- Readers that take a run's spec as raw JSON read a key with a default
  with its default in hand, such as `spec.get("inputs", {})`.
- Each default stays as it is within format 1. The schema test holds a run
  spec's defaults to the model's, so a changed one fails it.
