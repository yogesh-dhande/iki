# iki-spec

The versioned specs for Iki plugins, and the Python package that reads and
checks them. Version `iki/v1` covers plugin manifests, including entity types,
actions, workflows, triggers and components, and defines the messages
workers use to read inputs and write results.

- **JSON Schemas** (draft 2020-12), in [`src/iki_spec/schemas/`](src/iki_spec/schemas/).
  Each `<name>/v1.json` is published at `https://ikisci.org/schemas/<name>/v1`.
  Use [`manifest/v1`](src/iki_spec/schemas/manifest/v1.json) for plugin
  manifests and [`compute/v1`](src/iki_spec/schemas/compute/v1.json) for
  deployment compute. Both choose a schema by `kind`. Examples marked
  `partial` are excerpts. [`run-spec/v1`](src/iki_spec/schemas/run-spec/v1.json)
  is what a run keeps of its action or workflow, as compiled: each attribute
  at its default is left out, and reads as the default the schema gives.
- **The validator** behind `iki plugin validate` (see [`cli/`](../cli/README.md)),
  which also checks what a schema can't: units, references across files and
  plugins, table and index rules, identities, settings, and what actions read,
  write and run in.
- **Units** ([`iki_spec.units`](src/iki_spec/units/__init__.py)): parsing,
  checking and converting [UCUM](https://ucum.org) codes, used by the
  validator now and by the server when it stores quantities.

## A plugin

A plugin is a git repository (or a directory in one):

```text
plugin.yaml          # kind: Plugin — exactly one, at the root
types/               # kind: EntityType, EntityTypeExtension and List
  protein.yaml       # any number of files, each with one or more documents (---)
  structure.yaml
actions/             # kind: Action
environments/        # kind: Environment
workflows/           # kind: Workflow
triggers/            # kind: Trigger
components/          # kind: Component, with each one's JavaScript module
procedures/          # kind: ReviewProcedure
starters/            # kind: Starter
groups/              # kind: FieldGroup
migrations/          # made by `iki plugin makemigrations`, committed and reviewed
```

The plugin-root `tests/` and `examples/` directories are for source-checkout tests
and worked examples. Keep action entry points, environment requirements, setup
scripts and data an installed action reads outside those directories. The server
archive and worker image carry the same runtime files. [Distribution details](../docs/adr/0219-plugin-archives-and-worker-images-use-the-same-runtime-files.md)

Every manifest starts with `apiVersion: iki/v1` and a `kind`. Iki reads each kind
only from its own directory. An `apiVersion: iki/…` document anywhere else in
the plugin is a `misplaced-manifest` error, so a misspelt directory can't leave
a manifest out without a word. The exceptions are action tests under `tests/`,
fixtures under `tests/data/`, worked examples under `examples/`, hidden
directories and `node_modules/`.
`iki plugin validate` ends by counting what it loaded of each kind, by directory.

```yaml
apiVersion: iki/v1
kind: Plugin
name: acme/proteins # namespace/name; types are acme/proteins.Name, tables acme__proteins_name
version: 3.0.0 # semantic version other plugins can require (deployments pin the git commit)
iki: ">=0.1,<0.3" # required: the Iki releases it works with; others refuse it
label: Proteins
license: Apache-2.0
homepage: https://github.com/acme/iki-proteins # https only: where to read about it
dependencies:
  iki/dna:
    types:
      DNASequence: ">=2,<4" # schema versions this plugin works with
  iki/qc:
    groups:
      TestResult: 2 # the field group version its tables have (exactly one)
settings:
  uniprot_mirror: { type: string, format: uri, default: "https://rest.uniprot.org" }
```

### Version keys

Each version answers a different compatibility question.
[ADR 0383](../docs/adr/0383-plugin-contracts-keep-their-meaning-across-releases.md)
describes how long Iki reads each contract.

<!-- plugin-version-table:start -->

| Scope                | Key              | What the version means                                                                                                                                                                                                                                               |
| -------------------- | ---------------- | -------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| All source manifests | `apiVersion`     | The spec version this manifest follows.                                                                                                                                                                                                                              |
| Plugin               | `iki`            | The Iki releases the plugin works with, as comparisons with release numbers separated by commas, such as `>=0.1,<0.3`. Required. A deployment on any other release refuses it, and a manifest key added after the earliest release it admits is an error (ADR 0293). |
| Plugin               | `version`        | The plugin's release, as a semantic version such as `1.4.0`. Other plugins can constrain this version. Deployments pin the git commit.                                                                                                                               |
| Starter              | `version`        | Its release, as a semantic version such as `1.0.0`: what a project's Admin previews and applies.                                                                                                                                                                     |
| Review procedure     | `version`        | Its version, a whole number from 1. Records pin it, so a published version's states, flows and slots never change: change them in a new version.                                                                                                                     |
| Entity type          | `schema_version` | Increase it whenever the fields change. Other plugins' dependencies and actions name the versions they work with. Inheritance: `own`. Not inherited: each type's own.                                                                                                |
| Field group          | `schema_version` | Increase it whenever its fields or rules change, and the schema version of each type including it. Another plugin that includes it pins the version its tables have.                                                                                                 |
| Vocabulary           | `schema_version` | Increase it whenever the fields change. Other plugins' dependencies and actions name the versions they work with.                                                                                                                                                    |

<!-- plugin-version-table:end -->

### Earlier source spellings

Iki still accepts the v1 spellings below and gives a notice when a plugin
declares one. Use one spelling for each setting. Both spellings compile to
the same declaration ([ADR 0389](../docs/adr/0389-plugin-names-distinguish-review-holds-and-amounts.md)).

| Declaration                     | Preferred spelling     | Earlier spelling    |
| ------------------------------- | ---------------------- | ------------------- |
| Plugin name people see          | `label`                | `title`             |
| Curated vocabulary              | `kind: Vocabulary`     | `kind: List`        |
| A field set by runs             | `set_by_runs: true`    | `computed: true`    |
| Fields from a group set by runs | `set_by_runs: [field]` | `computed: [field]` |
| Rule requiring review           | `review_required`      | `hold`              |
| State restricting amounts       | `blocks_amount`        | `holds_amount`      |
| Trigger or notification event   | `event`                | `on`                |

### Plugin dependency versions

If your plugin uses actions, lab roles, review procedures or components
from another plugin, declare the provider releases you have tested in
`plugin.yaml`. For example, a workflow using an action from `acme/tools`
can accept compatible 1.x updates starting at 1.2.

```yaml partial
dependencies:
  acme/tools:
    version: ">=1.2,<2"
    types: { Sample: ">=3" }
```

All comparisons apply together. Use `==`, `!=`, `>=`, `>`, `<=` or `<`.
Missing minor and patch numbers mean zero. Ranges exclude prereleases
and ignore build metadata. Omitting `version` accepts any provider release.
Type schema constraints and exact group versions still apply.

Pass each dependency with `--with` when validating. Deploy build checks the
versions at the commits in the lockfile. With `--baseline FILE` it also
checks for breaking changes, as preflight does, including for unchanged
callers. A range must not span a break. If 2.0 breaks the contract, cap
the old range at `<2` or test the consumer against 2.0 and require `>=2`.

If you publish a breaking change, raise the major version (minor for 0.x).
Run `iki plugin test --upgrade-from REF` to check
the [provider contracts](../docs/adr/0385-plugins-can-constrain-a-providers-release.md).

### Names

A plugin is named `namespace/name`, as Terraform's providers and GitHub's
actions are, so two labs' plugins can have the same short name and still be
installed together: `acme/assays` and `globex/assays` are different plugins
([ADR 0113](../docs/adr/0113-plugins-are-named-in-a-namespace.md)). Both
parts are 2 to 30 lower-case letters, digits and single underscores, starting
with a letter. The namespace is your lab's or company's.

- The namespace `iki` is reserved for the core and the plugins in Iki's
  [first-party name list](src/iki_spec/naming.py). Namespaces starting with
  `iki_` are also reserved (`reserved-namespace`). A lockfile takes an
  `iki/...` plugin only from Iki's repository.
- A plugin names its own types, actions and the rest without its namespace
  (`Protein`, or in full, `acme/proteins.Protein`). Anything of another
  plugin's is named in full: `iki/dna.DNASequence`, `iki/protein.translate`,
  and dependencies by their full names. A short name for another plugin's
  (`dna.DNASequence`) is refused, with what to write instead
  (`unqualified-reference`, `unqualified-dependency`).
- Where a name can't hold a `/`, the plugin goes by its label,
  `namespace__name` (`iki__protein`): its Django app and tables, its
  package `iki_plugin_iki__protein`, its code's directory in a worker's
  bundle, and its secrets' keys (`iki__dna.NCBI_API_KEY`).

The first-party catalog contains the plugins at `plugins/<name>` and the
built-in `iki/core`. CI checks that the directories and manifest names
match the first-party name list. A lab can copy a worked example, give it
a name in its own namespace and deploy a commit from its own repository.
See the [author examples](../examples/plugins/README.md).

### File formats

Declare a file format once under `formats` in `plugin.yaml`. A format's ID
is the plugin's full name, a dot, and the local format name. Local names
are snake_case, as every name under `plugin.yaml`'s keys is: lowercase letters and
digits, words joined by underscores, starting with a letter.
The [storage labels example](../examples/plugins/storage_labels/plugin.yaml) declares
`acme/storage_labels.tube_scan` for the tabular files a rack scanner writes.

```yaml partial
formats:
  tube_scan:
    label: Tube scanner export
    media_types: [application/x-tube-scan]
    extensions: [.tubescan]
    signatures: [{ hex: "545542455343414e09" }]
```

Keep the format ID stable across plugin versions. The first `media_types`
entry is canonical. If it changes, retain the previous spelling as an alias
after the canonical entry. Existing files keep their recorded media type.
The alias lets fields accept those files and format filters find them
alongside new uploads. Iki reserves `application/octet-stream` for
unspecified content. Extensions
include the leading dot and can have multiple parts, such as `.fastq.gz`.
A signature gives an exact sequence of bytes in hexadecimal and an optional
byte `offset` from the start (default zero). The example looks for the ASCII
header `TUBESCAN` followed by a tab. Each signature can be up to 256 bytes
long and must fit within the first 4,096 bytes. A ZIP header
alone, for example, occurs in many unrelated formats. If you declare any
signatures, cover every valid variant. Iki checks the longest matching byte
signature first, then the longest matching extension, case-insensitively.
It refuses ambiguous byte matches of equal length and a specific media type
that contradicts the bytes. If the filename or stated media type identifies
a format with signatures, at least one must occur in the file.

Use the format ID in the `media_types` of a file field, a file parameter, or
the items of a list of files. To use another plugin's format, list its owner
in `dependencies`. Every deployment already has `iki/core`. The field or
parameter sets its own size limit.

```yaml partial
fields:
  scan: { type: file, media_types: [acme/storage_labels.tube_scan], max_size: 20MiB }
```

Exact media types and wildcards such as `image/*` also work. Iki derives the
actions that accept a format from their file parameters and the file fields
of their input record types. A deployment refuses two plugins that claim the
same extension or media type.

A format can name a built-in metadata `reader` and a `viewer` that understands
its contents. A file whose format names a viewer is previewed on its page, and
from the records and runs that hold it, without being downloaded: `pdf`,
`image` (PNG, JPEG), `image-tiff` (TIFF and OME-TIFF, read in tiles),
`table-csv`, `table-tsv`, `table-xlsx`, `chromatogram-abif` (Sanger traces
with their calls and qualities), `spectrum-mzml` and `spectrum-jcamp-dx`.
`structure-pdb`, `structure-mmcif` and `alignment` show a record's file in a
tab instead: [configure the viewer](#viewers) under the type's
`display.viewers` so it knows which field to show. See the
[generated format reference](../docs/site/src/content/reference/file-formats.mdx) for the IDs,
aliases, readers, viewers and actions that ship with Iki.

### Lab roles

A plugin can declare lab roles: who may decide something in a lab, such as
reviewing an analyst's results or releasing a sample
([ADR 0116](../docs/adr/0116-lab-roles-are-declared-by-plugins-and-given-per-project.md)).
A project's Admins give them to its members, people or teams, beside their
project role. A lab role grants no access of its own: it's what a workflow
approval, a state field's state or a signature can require.

```yaml partial
roles:
  reviewer:
    label: Reviewer
    description: Checks another analyst's results, and approves them or sends them back.
  qa:
    label: QA
    description: Releases reviewed samples, and reopens released ones when they need correcting.
```

Names are lower-case letters, digits and single underscores; `viewer`,
`editor`, `runner` and `admin` are the project roles'. A role is known in
full as `namespace/plugin.name` (`iki/lab_roles.qa`). A plugin names its
own by the short name, and another plugin's in full, which needs that plugin
under `dependencies` (`undeclared-dependency`), so several plugins can share
one QA role. Naming a role nobody declares is `unknown-role`; two roles with
the same label are a warning, `duplicate-role-label`.

Iki's `iki/lab_roles` plugin declares the roles most labs share: Analyst,
Reviewer, QA, Engineer and Coordinator. A procedure's slots are bound to them
by default
([ADR 0304](../docs/adr/0304-lab-roles-are-shared-and-a-procedures-slots-are-bound-at-setup.md)).
A plugin that uses them and declares its own role of the same name says why
it's separate, with `distinct:`, or it's a warning, `generic-role`:

```yaml partial
roles:
  qa:
    label: Lot QA
    description: Decides a lot's disposition.
    distinct: A certificate's approver doesn't gain the right to release a lot.
```

## Entity types

```yaml
apiVersion: iki/v1
kind: EntityType
name: Protein
schema_version: 3 # increase it whenever the fields change
extends: iki/dna.Sequence # optional parent type (multi-table inheritance)
hrid: { prefix: PRT, digits: 6 } # PRT-000123, never reused
identity: [sequence] # what makes two entities the same: registered once
fields:
  sequence: { type: string, format: protein_sequence, required: true, immutable: true }
  molecular_weight:
    {
      type: quantity,
      unit: u,
      display_unit: ku,
      set_by_runs: true,
      indexed: true,
      registry: derived,
    }
  ec_number: { type: string, pattern: "^[0-9]+(\\.[0-9n-]+){3}$", registry: fact }
  uniprot_accession: { type: string, pattern: "^[A-Z0-9]{6,10}$" } # where it came from
  gene: { type: string, max_length: 100, indexed: true } # each project's own
  source: { type: ref, to: iki/core.Entity } # any entity
display:
  title_template: "[[ name or hrid ]]"
```

| Key                      | Meaning                                                                                                                                                                                |
| ------------------------ | -------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `name`                   | PascalCase. Elsewhere the type is `plugin.Name`; in the same plugin, `Name` is enough.                                                                                                 |
| `label`, `label_plural`  | What people see. Default: the name split into words, and that plus "s". A label ending in s, x, z, ch, sh or a consonant and "y" says its plural.                                      |
| `schema_version`         | A whole number from 1. Dependencies and actions name the versions they work with.                                                                                                      |
| `extends`                | A parent type. Entities of this type are also entities of the parent, with its fields.                                                                                                 |
| `abstract`               | Only subtypes have entities. Abstract types have no `hrid`; every concrete type must have one.                                                                                         |
| `hrid`                   | Human-readable IDs: a 2–8 character prefix (capitals and digits), zero-padded to `digits` (3–12). The prefix is a default a deployment can override ([HRID prefixes](#hrid-prefixes)). |
| `identity`               | Fields that make an entity the same as another. Each must be `immutable`, and one `required`. See below.                                                                               |
| `display.title_template` | Text with `[[ a or b or "text" ]]` parts, naming fields or `hrid`.                                                                                                                     |
| `display.viewers`        | Iki's own viewers, each a tab on its entities' pages, configured by naming fields. See Viewers.                                                                                        |
| `includes`               | Field groups whose fields its records have as its own: see Field groups.                                                                                                               |
| `refines`                | Narrows fields it inherits: see What a subtype inherits.                                                                                                                               |
| `roles`                  | The field playing each role Iki knows: `residues`, `formula`, and the row cells `atom_loss` and `polydisperse`. See Roles.                                                             |

### Expression engines

| Where it appears                                        | What it evaluates                                                              |
| ------------------------------------------------------- | ------------------------------------------------------------------------------ |
| `where` in events and component searches                | Structured conditions. Set `value` for a literal or `value_from` for context.  |
| `where_cel` on referrer sets and evidence               | A CEL predicate over the named record or member.                               |
| `message` in rules, guards and launch checks            | Text with CEL inside `{{ }}`.                                                  |
| `title_template`, `label_template`, and `body_template` | Display text with `[[ field or "text" ]]` parts.                               |
| Trigger `literal_params`                                | Literal action parameter values, including strings with a leading dollar.      |
| Workflow bindings                                       | Typed references such as `$inputs.sample` and `$steps.align.metrics.identity`. |

Existing v1 spellings continue to compile with their original meaning.
Validation gives a notice for an earlier spelling. Use one spelling per
setting. See [ADR 0388](../docs/adr/0388-plugin-keys-identify-their-expression-engine.md).

### Roles

Some things Iki knows about whatever type a record is: a sequence's residues,
a molecule's formula, what a lot or a tube is of. A type says which of its
fields plays each (ADR 0284), and alignments, composition, runs and agents
read it by that, whatever the field is called:

```yaml partial
name: Oligonucleotide
extends: iki/core.Sequence
roles: { residues: helm, formula: molecular_formula }
```

- `residues` is a string field with a sequence `format` (`dna_sequence`,
  `rna_sequence`, `protein_sequence` or `helm`), which gives their alphabet
  (`role-field`). Every concrete type extending `iki/core.Sequence` names one,
  its own or a parent's (`residues-unbound`, ADR 0285).
- `formula` is a string field with its molecular formula.
- `atom_loss` and `polydisperse` name a cell of a list of rows, as
  `<list>.<cell>` (ADR 0325): the atoms each copy of a part loses as it's
  joined, a string cell with the `atom_loss_formula` format, and a grade of
  no one chain length, such as a PEG's. A complex's composition reads them.
  A run input's `roles` gives them as `{field, cell}`.
- What a record is of is its amount's `material` (see Amounts).

A subtype has its ancestors' roles, and can't name another field for one
(`role-rebound`): whatever reads a DNA sequence's residues reads a plasmid's.
A type's roles are in its API description, and in each run input's `roles`.

### What a subtype inherits

A subtype declares only what it adds: `extends` gives it the rest, and each
key follows one inheritance policy (ADR 0282), which the manifest schema
states in its description of the key. The parts of `draws` and `service` are
inherited each on its own (ADR 0294), so each part has one:

| Policy       | A subtype…                                                                | Keys                                                                                                                                                        |
| ------------ | ------------------------------------------------------------------------- | ----------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `own`        | has its own, never its parent's                                           | `name`, `label`, `label_plural`, `description`, `schema_version`, `extends`, `abstract`, `hrid`, `annotations`                                              |
| `nearest`    | has its nearest ancestor's, unless it declares its own, which replaces it | `display.title`, `display.viewers`, `exports`, `storage`, `due`, `service.result`, `service.work_item`, `draws.target`, `draws.received`, `stock_catalogue` |
| `once`       | has the one its lineage declares, and can't declare another               | `identity`, `amount`, `review`                                                                                                                              |
| `accumulate` | has every ancestor's and its own, none named as an ancestor's is          | `fields`, `includes`, `rules`, `notifications`, `draws.guards`, `roles`, `sample`                                                                           |
| `narrow`     | has its parent's, and may only narrow it                                  | `refines`, `draws.purposes`, `holds`                                                                                                                        |
| `merge`      | has its nearest ancestor's, with what it adds                             | `service.request` (its service fields)                                                                                                                      |

`iki plugin build` writes each type's **effective declaration**, every field
its records have and every inherited block resolved by these policies, into
the plugin's `manifest.json` under `effective`, with `sources` naming the type
each part comes from (`fields.material`: `iki/requests.Deliverable`). Iki reads
only that, so what a reviewer reads there is what its records get.

**A subtype narrows a field it inherits** (ADR 0283): `refines` names the field
and gives any of `required: true`, `values` (some of an enum's), `min` or `max`
(within its parent's bounds), `default` (one it allows), `to` (fewer types, for
a reference) and `roles` (for a list of rows). Each of its records is one of its
parent's too, so it can't widen anything (`refines-wider`), nor narrow a field
it declares itself (`refines-own-field`) or that no ancestor has
(`refines-unknown-field`). A narrowing of a narrowing is held to the nearer one.
Forms, imports, runs and the API check the narrowed field, and the database
holds `required`, `values`, `min` and `max` with a trigger on the declaring
type's table, for the subtype's records only; records already there that don't
fit stop the deploy, named.

```yaml partial
extends: iki/protein.ProteinLot
refines:
  material: { required: true } # every GMP lot names what it was made from
  purity: { min: 95 }
  grade: { values: [gmp] }
```

### Field groups

A concern several types have that isn't an is-a, such as a test result or an
absorbance reading, is a **field group** (ADR 0313): `kind: FieldGroup` in
`groups/`, with a `name` (no type of the plugin has it), `label`,
`description`, `schema_version`, `fields`, `rules`, `annotations` and the
`includes` of other groups. A type, or a list's row, that includes it has its
fields as its own, columns of its own table before its own fields, under the
group's names, and its rules:

```yaml
# groups/test_result.yaml in iki/qc
apiVersion: iki/v1
kind: FieldGroup
name: TestResult
schema_version: 2
includes: [AcceptanceCriterion] # test, method, kind, unit and their limits
fields:
  value: { type: float, label: Observed value }
  reported: { type: string, label: Reportable value }
  result: { type: enum, label: Conforms, values: [conforms, does_not_conform] }
  outcome: { type: enum, values: [pass, oos] }
rules:
  typed_result:
    {
      check: 'record.kind == "conforms" ? record.value == null : record.result == null',
      message: …,
    }
  outcome_agrees: # an OOS exactly when the reportable value is outside the limits
    { fields: [outcome], check: …, message: … }
```

```yaml partial
# types/measurement.yaml in a plugin that depends on iki/qc
includes:
  - group: iki/qc.TestResult
    immutable: [test, method, kind, unit] # true for all of them
    set_by_runs: [reported, outcome] # set by this type's actions, so not required
    refines:
      test: { label: Attribute, indexed: true }
fields:
  pulled_on: { type: date, required: true }
```

- An include is the group's name, or `group` with what the type takes of its
  fields: `immutable`, `computed` (`true`, or some of them), and `refines`,
  which narrows one as a subtype narrows a field it inherits (`required`,
  `values`, `min`, `max`, `default`, `to`; `refines-wider`), and may give its
  `label`, `description` and `indexed: true`. A field the group doesn't have is
  refused (`include-unknown-field`).
- Names are the group's, so every type with a test result calls it `test`.
  A field or rule of the type, an ancestor or another included group with one
  of its names is refused (`include-collision`), as is a group including itself
  (`include-cycle`) or one nothing declares (`unknown-group`).
- A row includes a group with `items: { type: row, includes: [iki/qc.Test] }`.
  A row has no rules and only the fields a row can (`group-rules-in-row`,
  `group-not-a-row`), and its include can't make fields `immutable`,
  `computed` or `indexed` (`include-row-flag`).
- Each field says the group that declares it (`group`), the type every group
  its fields come from (`includes`, with the version), and the effective
  declaration accumulates them down a lineage. A type's page names the group
  beside each of its fields.
- A group's change changes every including type: raise its `schema_version`,
  and each including type's (`iki plugin upgrade-test` checks both). Another
  plugin pins the version its tables have, exactly, under `dependencies`
  (`groups: { TestResult: 2 }`); an include without one is refused
  (`group-unpinned`), and one of another version (`group-version`) names the
  version to release it for.

A group isn't a type: nothing refers to it, and it has no records. Keep
`extends` for an is-a, so that a reference to the parent finds the subtype's
records.

### Identities and registries

A type with an identity is registered (ADR 0115). Each identity is one
**registry entry**: its identity fields, the fields marked `registry`, and its
citable ID, such as `CPD-000123`. The entry belongs to no project. Each project
that has the entity has its own **record** of the entry, with the type's other
fields, which it keeps, revises and archives on its own; the record shares the
entry's ID. Creating an entity whose identity is registered already gives the
project a record of that entry, telling the creator only that it exists and its
ID: never who registered it, when, or which projects have it. A project has one
record of each entry. A type without an identity has no entries: its entities
are its project's.

The registry is the deployment's boundary of identity: every project is in
one, and an organization that keeps some programs apart (a CRO's clients, say)
has more than one. References to a type with an identity hold its entry, and
a project refers only to entries it has a record of.

A field marked `registry` is the entry's, the same for every project:

- `registry: derived` comes from the identity alone, such as a compound's
  molecular weight from its structure, usually `computed`. It's set once, by
  whoever registers the entity or the action that computes it, and then never
  changes: registering the identity again with another value keeps the entry's.
- `registry: fact` is curated, such as an INN or an enzyme's EC number: an enum,
  a number, a date, a reference to another entry, or a string or list of
  strings with a `pattern` (never free text). Whoever registers it may set it
  while it's empty; after that only the registry's registrars change it, with a
  reason, audited and told to every project with a record of it. A fact with
  `immutable: true` is fixed: given once, then changed by no one, not even a
  registrar, and it may be `required`. It's for what other entries are
  registered against, such as a HELM monomer's structure: a wrong one is
  superseded ([ADR 0143](../docs/adr/0143-a-registry-fact-can-be-fixed.md)).

Only the type that declares the identity, its subtypes (each with its own
entry table, which extends its parent's:
[ADR 0165](../docs/adr/0165-a-subtype-of-a-registered-type-has-registry-fields-of-its-own.md)),
or an extension of them, has registry fields, and they refer only to other
entries. Everything else (a
project's notes, a LIMS ID, the database accession it came from, as one
molecule is several databases' records:
[ADR 0154](../docs/adr/0154-an-accession-is-the-records-not-the-entrys.md))
is each project's own. An organism is an entry
of its own, `iki/core.Organism`, by its NCBI Taxonomy ID
([ADR 0140](../docs/adr/0140-an-organism-is-a-taxon-by-its-ncbi-taxonomy-id.md)).

Iki stores a hash of each entry's identity values, to find it again.
Subtypes share the identity of the type that declares it, and its entries. The hash is the
SHA-256, in lower-case hex, of UTF-8 JSON with sorted keys and no spaces:

```json partial
{ "type": "iki/dna.DNASequence", "v": 2, "values": { "bases": "ACGT" } }
```

Here written with spaces for reading; the hashed form is
`{"type":"iki/dna.DNASequence","v":2,"values":{"bases":"ACGT"}}`. `type` is the
type that declares the identity. Each value is encoded by its field's type:

| Type                     | Encoded as                                |
| ------------------------ | ----------------------------------------- |
| `string`, `text`, `enum` | The text, in Unicode NFC                  |
| `int`                    | A JSON integer                            |
| `bool`                   | `true` or `false`                         |
| `date`                   | `"YYYY-MM-DD"`                            |
| `datetime`               | UTC: `"YYYY-MM-DDTHH:MM:SS.ffffffZ"`      |
| `ref`                    | The entity's UUID, lower case             |
| `file`                   | The SHA-256 of the file's content, in hex |
| `list`                   | Its items, each encoded, sorted           |

An optional field without a value is `null`. A construct that's its backbone
and its insert, which an empty vector hasn't got:
`{"type":"acme/lab.Construct","v":2,"values":{"backbone":"…","insert":null}}`.
Every identity has at least one required field.

Identities read a value as what it is, not as it's written (ADR 0138):

- **Sequences.** A string with a sequence format is upper case: lower case
  marks masked regions, not other residues. A protein's terminal stops go, so
  `MKWV`, `mkwv` and `MKWV*` are one protein; a stop inside it stays, so
  `MK*WV` is another. DNA keeps T and RNA keeps U.
- **Topology and strands.** A sequence field's `topology` names an enum field
  beside it with a `circular` value, and `strands` (for DNA and RNA) one with
  `double` and `single` values; each must be part of the identity too. A
  circular sequence is its least rotation, so a plasmid from another origin is
  the same plasmid. A double-stranded one is the lesser of its two strands,
  each read 5′ to 3′ (the least rotation of each, if circular), so a duplex
  entered as its other strand is the same duplex. A single strand is only
  itself: its complement is another molecule.

  ```yaml
  identity: [bases, topology, strandedness]
  fields:
    bases: { type: string, format: dna_sequence, topology: topology, strands: strandedness, … }
  ```

- **Sets of parts.** A list of references, values or rows is a multiset: its
  items sorted, duplicates kept, so a complex is its parts whatever their
  order. A row is an object of the fields its list's `identity` names (all of
  them, by default), each one an identity can hold, but not a file.

An entry keeps its values as first registered. A record of it made from
values spelled otherwise (from another origin, on the other strand, in
another order) keeps them as given on its first revision (`submitted`), and
the features a sequence viewer shows along that sequence are placed along
the entry's, each of their parts too, written as INSDC's feature table
writes them there ([`iki_spec.features`](src/iki_spec/features.py)).

[`iki_spec.identity`](src/iki_spec/identity.py) implements it.

### States

A state field (`type: state`) holds where a record is in a process: one of
its states, which new records start in `initial`
([ADR 0125](../docs/adr/0125-a-state-is-a-field-each-state-says-who-sets-it.md)).
A type can have several, each set on its own: a lot's production status and
its QA disposition, an instrument's service and its calibration.

```yaml partial
fields:
  status:
    type: state
    initial: received
    states:
      received: { label: Received, set_by: [analyst] }
      in_testing: { label: In testing, set_by: [analyst, reviewer, qa], reason: optional }
      in_review: { label: In review, set_by: [analyst] }
      approved: { label: Approved, set_by: [reviewer], locks: true, on_edit: in_testing }
      released:
        { label: Released, set_by: [qa], locks: true, description: Its results can be used. }
  custody:
    type: state
    initial: in_lab
    states:
      in_lab: { label: In the lab, set_by: [analyst, qa] }
      quarantined: { label: Quarantined, set_by: [qa], locks: true, reason: required }
```

- A state field has 2 to 30 states, named as fields are, each with a
  `label` (its name in words, if left out) and a `description`. `initial`
  is one of them, and can't lock (`state-initial`).
- `set_by` names the lab roles whose holders may set the field to the
  state, from any other state, in the record's project (`unknown-role`).
  Every state but the initial one has some (`state-unreachable`). That's all
  core decides: which states may follow which, and keeping who sets one apart
  from who set another (four eyes), are a plugin's policy, in its
  [guards](#guards).
- `reason: required` or `optional` asks whoever sets it why.
- A state that `locks` keeps the record's other fields from changing, by
  any path, and keeps it from being archived, restored or moved to another
  registry entry, while the field is in it. A record is locked while any of
  its state fields is in a state that locks. State fields stay settable by
  their roles, which is how a record is unlocked.
- An unsigned locking state can name the state to return to on a correction. In the
  example, `on_edit: in_testing` means changing any record value while
  approved returns the record to testing. The editor sees the return before
  saving and supplies a reason. The editor must be allowed to edit the
  record and enter the destination, including its lab role and guards.
  The return and the value change succeed together. Earlier signatures
  remain with their revisions and the corrected values need fresh review.
  Corrections to a signed lock require an explicit signed return first.
  A destination must be a different, live, unlocked state with `set_by`
  and no required signatures (`state-on-edit`, `unknown-state`).
- `signatures` makes setting a state an electronic signature under 21 CFR
  Part 11 ([ADR 0126](../docs/adr/0126-an-electronic-signature-is-bound-to-the-revision-it-signs.md)):
  it's set by the last of them, once each is given on the same revision,
  by people signing in again at the identity provider
  ([ADR 0124](../docs/adr/0124-signing-signs-in-again-at-the-identity-provider.md)),
  never directly. Each has a `meaning` (`authorship`, `review`, `approval`,
  `verification`, `responsibility` or `witness`), and optionally a `label`,
  the `statement` its signer attests to, and a lab `role` of its own, else
  one of the state's `set_by` (`unknown-role`). Up to 5 per state. Neither
  the initial state nor a removed one is signed for (`state-signatures`).
  Core keeps each signature its signer's own act, bound to the exact
  revision; whether one person may give two, or in which order, is for
  guards.

  ```yaml
  released:
    label: Released
    set_by: [qa]
    locks: true
    signatures:
      - { meaning: review, role: reviewer }
      - { meaning: approval, label: QA release, statement: I release this lot for use. }
  ```

- A person selects a state through its state transition. A value edit can
  trigger the declared `on_edit` return. An action's results can't set a
  state (`updates-state`). It's a type's own: an extension
  (`state-field-in-extension`) or a list (`state-field-in-list`) can't have
  one, and it's never part of an identity. Subtypes have their parents'.
- A state can't be taken out of a manifest once records may be in it: it's
  kept, `removed: true`, with `moved_to:` the state its records move to,
  which can't be removed itself (`unknown-state`). A removed state doesn't
  lock, and isn't initial (`state-removed`).
- A state field is removed like any field, `removed: true`, and its
  records' states move to another of the type's own state fields, as its
  `moved_to` says (`unknown-field`, `state-removed`):

  ```yaml
  custody:
    type: state
    removed: true
    moved_to: { field: status, states: { in_lab: received, quarantined: in_review } }
  ```

  Without `moved_to`, its plugin's migration is refused while the type has
  any records. Each record a migration moves gets a revision of its own, by no
  one, via the system.

Fields named `iki_…`, `locked` and `locked_by` are reserved (`reserved-name`).

### People in records

A field can name people: `type: person` names one, and a list with
`items: { type: person }` several, each once
([ADR 0122](../docs/adr/0122-records-name-people-and-each-person-has-their-work.md)).
Only someone who could do the work can be named: an active person (not a
service account) who can read the record's project, holding the field's
lab `role` there if it has one. The API takes a person's ID or email
address and gives back their ID, with their name in the record's
`people`.

An `assignment` field assigns the record to whomever it names: it's on
their My work, and they're told. `assignment: true` counts in every
state; `assignment: { field: status, states: [...] }` only while that state
field ([States](#states)) is in one of those, so a reviewer has a sample
only while its status is In review. `due:` names a date or datetime field
My work sorts by. A state that locks a record locks whom it names too,
so name whoever has it next before it gets there.

```yaml partial
fields:
  due_on: { type: date, label: Due }
  analyst:
    { type: person, role: analyst, assignment: { field: status, states: [received, in_testing] } }
  reviewer: { type: person, role: reviewer, assignment: { field: status, states: [in_review] } }
  witnesses: { type: list, items: { type: person }, max_items: 5 }
due: due_on
```

- `role` names a lab role, the plugin's own or a dependency's
  (`unknown-role`).
- Only a field naming people can be an `assignment`
  (`assignment-not-people`). Its `field` is one of its type's state
  fields (`assignment-without-states`) and its `states` are that field's
  (`unknown-state`); a type without state fields uses `assignment: true`.
- `due` is a `date` or `datetime` field of the type's
  (`unknown-field`, `due-not-a-date`), and not a registry's
  (`due-in-registry`).
- People are each project's: a person field can't be a registry's
  (`person-in-registry`).
- Someone who leaves the project, loses the role or is deactivated stays
  named, as the history must say; the record needs reassigning, and the
  project's Admins are told.

### Rules

A type's `rules` are what its records keep at every save
([ADR 0127](../docs/adr/0127-plugins-rules-are-checked-at-every-save.md)):
in forms as values are typed, and on every path that writes, the API,
agents, runs' results, bulk imports and bundles. Each is one of three kinds.

```yaml partial
rules:
  purity_in_specification:
    label: Purity in specification
    check: record.purity >= 95.0
    message: Purity {{ record.purity }}% is below its specification, at least 95%.
    review_required: { reviewed_by: [qa] }
  reviewer_isnt_analyst:
    check: record.reviewer != record.analyst
    when: record.reviewer != null && record.analyst != null
    message: Someone other than its analyst reviews it.
    fields: [reviewer]
  instrument_in_service:
    check: record.instrument.status == "in_service"
    message: "{{ record.instrument }} isn't in service."
  one_per_position:
    unique: [box, position]
    while: { field: status, states: [stored] }
    message: Another tube is stored at {{ record.position }} in this box.
  one_entry_per_catalogue_number:
    unique: [supplier, catalogue_number]
    within: registry
    message: This supplier's catalogue number is another reagent's already.
  one_at_a_time:
    no_overlap: { from: starts_at, to: ends_at, per: [instrument] }
    while: { field: cancelled, states: [false] }
    message: The instrument is booked then.
```

- A `check` is a [CEL](https://cel.dev) expression, true of a record that
  keeps the rule. It reads `record` (its fields, with `id` and `hrid`, and
  one step into what each reference refers to: `record.instrument.status`),
  `now`, the current instant, and `today`, the owning project's calendar date.
  A project starts with the deployment's chosen IANA time zone. Project admins
  can change it for future decisions. Registry-only checks use the deployment
  zone. Referrer and signature evidence filters read the calendar of the record
  whose evidence is being collected. Dates are encoded as timestamps ending in
  `T00:00:00Z` so the calendar labels compare as dates, and
  quantities numbers in their field's unit. CEL is pure, typed and bounded: it
  can't loop, call out or change anything, and an expression that runs too
  long is stopped. `when` limits it to records it's true of.
- Expressions are type-checked against the type's fields when the plugin is
  validated, saying where and what to write instead (`invalid-expression`,
  as `x != null` for `has(x)`). Without iki-wasm, the validator can't check
  them (`expressions-unchecked`).
- A check that can't be worked out because a value it reads is empty
  passes, as a database's CHECK does: make the field `required` to require
  it. One that fails for any other reason refuses the save. A guard does the
  opposite ([Empty values](#empty-values-rules-pass-guards-refuse)).
- `message` is what whoever saves is told, as text (never HTML), with CEL
  between `{{` and `}}`. A record reads as its HRID, and a date as the day.
  `fields` are what it points at, in forms and in the API's errors
  (`#/values/<field>`); without it, the fields its check reads.
- A rule with `review_required` keeps a failing save pending independent
  review. Whoever saves says why the out-of-specification result may stand
  (`hold_reason`, or the API answers `hold_reason_required`), and the record
  is held until someone with one of its `reviewed_by` lab roles, other than
  whoever saved it, reviews it, with a reason of their own. A run's results
  and a bulk import hold with the run as their reason. A held record can't be
  set to a state that locks it. Only a `check` can require review
  (`rule-kind`). Search uses `review_required` to find open rule reviews
  (`held` in earlier clients). If a type declares a field of that name,
  search uses the field and `held` continues to find rule reviews.
- `unique` fields: no two of a project's records have the same values of all
  of them, of the record's own fields. With `within: registry`, no two
  entries in a registry, of the entries' fields (`registry: fact` or
  `derived`), as two identifiers that together name one compound; it needs
  a type with an identity, and every field its entries' (`rule-within-registry`),
  and `within: project` (the default) refuses an entry's field (`rule-field`).
  A single field that's a key, such as another system's ID, says
  `unique: true` on the field instead (see [Fields](#fields)): that's a
  one-field rule named for the field. `no_overlap`: no two records' ranges, `from` one field `to`
  another (dates, datetimes, ints, floats or quantities), overlap, `per` the
  values of other fields, `unless_same` the values of others: two pulls of one
  tube may overlap if they're from the same storage (ADR 0327). A record with
  one of those empty is alike no other. A range includes where it starts but not where it
  ends, so a booking can end as the next starts; a date range includes both.
  The database keeps these two, whatever writes, so two saves at once can't
  both win. `while: {field, states}` counts only records whose enum, state or
  bool `field` has one of its `states`: states, an enum's values, or `true` or
  `false` (`rule-while`). A record with the field empty doesn't count.
- An edit is checked only against the rules that read a field it changes,
  so a record saved before a rule was added can still change elsewhere.
  When a plugin is deployed with new or changed rules, its records are
  checked again: those that break one are listed on them, and org admins are
  told. Iki creates a pending review if the rule requires one. A bundle's records are checked
  as they're brought, as they were.
- A check reads a reference at the revision the record pinned with
  `reference_revisions`, which maps the reference to an `int` field holding
  that revision: `reference_revisions: { alignment: alignment_revision }`
  reads `record.alignment` as it was at `record.alignment_revision`, not as
  it is now (`rule-reference-revision`). A verification checked against the
  alignment it was recorded from stays checked against that alignment.
- `recheck_before_signing: true` checks a rule again whenever someone signs
  one of the record's states, even if the record was saved before the rule
  changed or what it refers to has moved on. A signature can't then be given
  on an answer that no longer holds (ADR 0235).
- A rule names fields of its type (`rule-field`, `unknown-field`), and a
  subtype's can't share a name with its parent's (`rule-shadows-parent`), nor
  a rule with a unique field's, whose rule has that name (`rule-name-taken`). An
  extension's rules read the type's fields with its own; they're named
  `plugin:name`. A type has at most 50.

### Guards

A state's `guards` say when it may be set, besides `set_by`
([ADR 0128](../docs/adr/0128-guards-say-when-a-state-may-be-set.md)): each
must be true, or the change is refused with its message. Which state may
follow which, four eyes, and what a record must have before it moves on are
guards.

```yaml partial
approved:
  set_by: [reviewer]
  locks: true
  guards:
    reviewed:
      check: state.from == "in_review"
      message: A sample is approved from In review.
    four_eyes:
      check: last.status.in_review == null || last.status.in_review.by != actor.person
      message: You submitted it for review, so someone else approves it.
    independent_measurement:
      check: edits.status.in_testing.all(e, !("purity" in e.fields) || e.by != actor.person)
      message: Someone else must review the purity you recorded.
    a_person:
      check: actor.agent == null
      message: Approve it yourself, in Iki, not through an app or agent.
```

- A guard reads what a rule does, with every state field in `record`, and:
  `actor` (`person`, the ID of whoever is acting, a service account's own for a
  service account, as `history`'s `by` names it;
  `agent`, the app or agent acting for them, with `name` and `client_id`, or
  null; `roles`, their lab roles in the record's project; and
  `service_account`), `state` (`field`, `from` and `to`), `history` (each
  state field's changes, oldest first, each with `from`, `to`, `by` (the
  person), `agent`, `at` and `reason`), `last` (each state field's latest
  change into each of its states, or null: `last.status.approved.by`),
  `holds` (the names of the rules holding the record) and, for a state set
  by signing for it, `signatures` (those given for the change so far, each
  with its `index`, `meaning`, `by` (the signer) and `at`), so a plugin says
  whether one person may give two:
  `signatures.all(s, s.by != actor.person)`.
- `edits.<state field>.<state>` lists the record's value edits since the
  latest entry into that state, oldest first. Each has `by` (the editing
  account's ID, empty for a system change) and `fields` (the names it
  changed). The initial entry includes values set at creation. Later edits
  count even after another person changes the value back. Re-entering the
  named state starts a fresh list. A state the record has never entered has
  an empty list. Changes to the record's shared registry entry have their
  own revision history. `by` identifies a service account when it made the
  edit. Signed approvals require a person. An unsigned approval that also
  requires a person can check `!actor.service_account` alongside the editor
  check.
- One that can't be worked out refuses the change, whatever's empty, as a
  rule doesn't ([Empty values](#empty-values-rules-pass-guards-refuse)).
  `when` limits it to changes it's true of.
- The record's page offers only the states its person may set, saying why
  not of the others, in the guard's words. A refused change is answered
  `guard_refused`, with the guard's name.
- A state has at most 20.

#### The records referring to it: `referred_by`

A type names sets of the records that refer to its records, and its guards
read them as `referrers.<name>`
([ADR 0320](../docs/adr/0320-a-lot-is-released-on-its-final-certificate-and-never-with-an-open-investigation.md)):

```yaml partial
referred_by:
  investigations:
    type: iki/qc.OOSInvestigation # its subtypes too
    field: lot # a ref, or a list of refs, that can name this type
    where_cel: record.resolution != "invalidated" # optional, over the referring record
  certificates:
    type: CertificateOfAnalysis
    field: lot
    revision: lot_revision # its int field keeping the revision it refers to
```

- A set is the records of its `type` whose `field` names the record, from
  every project, oldest first, those its `where_cel` is true of. Each has `id`,
  `hrid`, `type`, `revision`, `archived`, `final` (its review is in a final
  state; false for a type without a review), `values` (references as IDs) and
  `states`. A set with a `revision` adds `referred_revision`, and
  `changed_since`: this record's value fields changed since that revision.
- Archived records are members: archiving an open investigation doesn't
  unblock anything.
- A set is inherited by subtypes. The validator checks its type, that its
  field is a reference that can name this type, its `revision` field and its
  `where_cel`, and that a guard reads only sets its type has.
- A guard's message names only the members whoever reads it can open. Iki
  counts the others after it ("Iki also counted 1 record in a project you
  can't open."), never saying what they are. Write messages to read well with
  an empty list:
  `{{ list.exists(i, !i.final) ? ". Still open: " : "" }}{{ list.filter(i, !i.final) }}`.
- A set reads at most 1,000 members of one record. Its guards refuse beyond.

#### Standing guards

A guard with `standing: true` holds for as long as the record is in the
state, not only as it's set (ADR 0320). When a record in one of its sets is
created or revised, or the record's own values change, on any write path
(a bundle, a registry entry's change and a deploy included), it's checked again.
One that no longer holds flags the record: shown on its page, in the API's
`lapses` and through MCP, audited, and told to the people with a lab role
that sets the state. The flag clears when the guard holds again or the record
leaves the state. A standing guard reads a `referrers` set, and can't read
`actor`, `state` or `signatures`: no one is acting when it's checked again.

#### Empty values: rules pass, guards refuse

A rule and a guard can read the same expression, and treat an empty value it
reads in opposite ways, each on purpose
([ADR 0127](../docs/adr/0127-plugins-rules-are-checked-at-every-save.md),
[ADR 0128](../docs/adr/0128-guards-say-when-a-state-may-be-set.md)):

|                           | A rule's `check`                                               | A guard's `check`                                           |
| ------------------------- | -------------------------------------------------------------- | ----------------------------------------------------------- |
| A value it reads is empty | Passes: the record is saved, as a database's CHECK lets a NULL | Refuses: the state isn't set until the value is there       |
| Why                       | A draft is saved before every value is known                   | A state moves the record on, so what it needs must be known |
| To refuse an empty value  | Make the field `required`, or check `record.x != null && …`    | The default                                                 |
| To allow an empty value   | The default                                                    | Say so in its check: `record.x == null \|\| …`              |

So `record.purity >= 95.0` as a rule lets a lot be saved with no purity yet,
and as a guard on `released` refuses to release it until its purity is
there. The validator warns when a type has a rule and a guard with the same
check (`same-condition-rule-and-guard`), since one of them may not mean what
its author expects of an empty value.

#### Who signs, declared

A signed state can say who may sign it instead of writing the guard
([ADR 0301](../docs/adr/0301-a-review-procedure-is-declared-once-and-a-type-says-what-it-needs.md)).
`maker: {person: field}` says the signer is the person a field names.
`independent_of` says whom the signer must not be:

```yaml partial
released:
  set_by: [qa]
  locks: true
  signatures: [{ meaning: approval }]
  independent_of:
    - { creator: true, when: record.source == "made" }
    - { editors: { in: [quarantined, retest_due] } }
    - { people: [made_by] }
```

- `creator`: whoever created the record. `{editors: {in: [states]}}`:
  whoever edited it since it last entered those states; add `fields:` to
  count only those who changed some fields. `{signers: [states]}`: whoever
  last signed into those states. `{people: [fields]}`: whom a person field,
  a list of people, or one a reference away (`test.observed_by`) names.
- Each mapping may take a `when`: it applies only while that's true.
- Iki compiles them into the state's `maker` and `independent` guards, with
  a message saying whom, and checks them as any guard. A hand-written guard
  can't take either name.

#### What a signed state is given on

A signed state can name the records its signatures are given on, such as
the certificate of analysis a lot is released on
([ADR 0333](../docs/adr/0333-a-signed-state-names-the-records-it-is-set-on.md)):

```yaml partial
released:
  set_by: [qa]
  signatures: [{ meaning: approval, label: QA release }]
  evidence:
    certificate:
      label: Certificate of analysis
      description: The certificates of analysis issued for it in Iki, finally signed.
      referrers: issued_certificates
      where_cel: member.final && !member.archived
```

- `referrers` names one of the type's `referred_by` sets. `where_cel`, if given,
  is a CEL condition over each of its records as `member`, read as a guard
  reads it in `referrers` (its `final`, `archived`, `values`, `revision`).
  `label` and `description` say what they are on the signing page.
- The signing page lists the records found, each opening in a new tab. Each
  signature names each, at its revision, with the SHA-256 of its content then,
  and counts those its signer can't open. If they change while the person
  signs in again, the signing fails. Checking a signature checks each
  revision still holds what it named.
- It isn't a guard: whether the state may be set is its guards' to say.
  Evidence on a state without `signatures`, or naming a set the type doesn't
  declare, is refused.

### Computed values

A field worked out from the record's own values has `computed: {cel: …}`
([ADR 0297](../docs/adr/0297-a-value-worked-out-from-a-records-own-values-is-a-computed-field.md)):
a CEL expression, type-checked as rules are, that Iki works out at every save,
before the record's rules are checked, on every path that writes: forms, the
API, agents, runs' results, bulk imports and bundles. Its value is stored and
kept in the record's history like any other, and the revision names it among
the fields it changed. No one sets it: a value given for it is refused, and so
is an action that `updates` it (`updates-cel-computed`).

```yaml partial
fields:
  mn: { type: quantity, unit: g/mol, min: 0 }
  mw: { type: quantity, unit: g/mol, min: 0 }
  dispersity:
    type: float
    computed:
      cel: double(int(record.mw / record.mn * 1000.0 + 0.5)) / 1000.0
```

- It reads `record`, the record as it will be saved: its own fields, its
  parent types' and its extensions'. Not what a reference refers to, a
  reference itself, a registry field, a state field, `id`, `hrid`, `now` or
  `today` (`computed-reads`): those change without the record being saved, so
  its value would go stale. A value from another record is an action's. Each
  field in `GET /entity-types` gives its `cel` and the fields it reads
  (`cel_reads`).
- It works out to one value of its field's type (`invalid-expression`
  otherwise): a `string`, `text`, `int`, `float`, `quantity`, `bool`, `enum`,
  `date` or `datetime` (`computed-kind`). An enum's must be one of its values
  where it's written out. A quantity is a number in its field's `unit`, read
  and given; a date is read as midnight UTC, and a time given to a date field is
  the date it falls on in UTC. CEL has no rounding: three places are
  `double(int(x * 1000.0 + 0.5)) / 1000.0`, for a number that isn't negative.
- One that can't be worked out leaves the field empty, and the save goes on.
  When a value it reads is empty, that's as a rule's check passes then. For any
  other reason (a division by zero, text that isn't one of an enum's values),
  Iki logs it, where a rule's check would refuse; a guard refuses whatever's
  empty. A value its field's limits refuse (`min`, `max`, a length) refuses the
  save, naming the field.
- Computed values can read each other, and are worked out in the order their
  reads give: none can read itself, however indirectly (`computed-cycle`).
- One can't be `required` or have a `default` (`computed-required`,
  `computed-with-default`), be `immutable` (`computed-immutable`), be `unique`
  or one of a `unique` or `no_overlap` rule's fields (`computed-unique`: make
  what it's worked out from unique), or be a `registry` field or part of an
  identity (`computed-registry`).
- When a deploy adds an expression or changes one, or comes with a release
  that changes what evaluating an expression means, Iki works out each record
  of the type again, before checking its rules again: one whose value differs
  gets a revision by no one, via the system, naming the plugin version that
  worked it out. A locked record keeps the value it was locked with, until it's
  saved again once unlocked. A bundle's records are worked out again as
  they're brought. Each revision that sets a computed value names the
  evaluator build, the iki-wasm module and its semantics, that worked it out
  ([ADR 0419](../docs/adr/0419-a-computed-value-names-the-evaluator-that-worked-it-out.md)).

Use `set_by_runs: true` for a value Iki or an action run sets, such as one an
RDKit script works out. Use `computed.cel` for a value Iki derives from fields
at save time.

The [construct review example](../examples/plugins/construct_review/README.md)
adds a state field to an Assembly subtype. Its guards check the current product
comparison, who recorded the build and who edited it afterward. Its notifications
tell the creator and watchers when a comparison fails or a reviewer verifies the record.

### Review procedures

Research, Regulated QC and Record only are review procedures. One is
declared once, as `kind: ReviewProcedure` under `procedures/`, by Iki's core
or by any plugin, a lab's own included
([ADR 0301](../docs/adr/0301-a-review-procedure-is-declared-once-and-a-type-says-what-it-needs.md)).
A type says what it needs of a procedure, and a project chooses one that fits
([ADR 0302](../docs/adr/0302-a-project-chooses-each-types-review-procedure-and-the-server-pins-it.md)).

```yaml
apiVersion: iki/v1
kind: ReviewProcedure
name: gmp_result_review
version: 2
label: GMP result review (SOP-QA-012)
slots:
  analyst: { label: Analyst }
  reviewer: { label: Second-person reviewer }
  qa: { label: QA }
states:
  recorded: { label: In progress, set_by: [analyst, reviewer], reason: required }
  submitted:
    label: Submitted
    set_by: analyst
    locks: true
    signature: { meaning: authorship }
    maker: true
  first_review:
    label: First review
    set_by: reviewer
    locks: true
    signature: { meaning: review }
    independent_of: [creator, editors, signers: [submitted]]
  second_review:
    label: Second review
    set_by: reviewer
    locks: true
    signature: { meaning: review }
    independent_of: [creator, editors, signers: [submitted, first_review]]
  released:
    label: Approved
    set_by: qa
    locks: true
    signature: { meaning: approval }
    independent_of: [creator, editors, signers: [submitted, first_review, second_review]]
flows:
  gmp:
    label: GMP
    summary: Submitted, reviewed by two people and approved by QA.
    route: [recorded, submitted, first_review, second_review, released]
    moves: { recorded: [submitted, first_review, second_review] }
```

- It's referred to as `plugin.name@version`: `acme/qms.gmp_result_review@2`,
  or core's `iki/core.result_review@1`, whose flows are `record_only`,
  `accepted` (Accept without sign-off), `research` and `regulated_qc`.
  Records pin a version, so a published one never changes: change it in a
  new version.
- `slots` are the parts people play. A starter binds each to a lab role, by
  default the `iki/lab_roles` role of its name
  ([ADR 0304](../docs/adr/0304-lab-roles-are-shared-and-a-procedures-slots-are-bound-at-setup.md)).
  A state's `set_by` names the slots whose holders set it.
- A flow's `route` is its states in order. Records start in the first, where
  the work is recorded and edited, which can't lock. Each later state is set
  from the one before; `moves` adds others, such as a return for correction.
  The last is the flow's final state.
- A state has `label`, `description`, `set_by`, `locks`, `reason`, `on_edit`
  and at most one `signature` (or `signatures`, below). A signed state declares exactly one of
  `maker: true` (whoever created the record or edited it since it entered
  the flow's first state) and `independent_of` (`creator`, `editors`,
  `{editors: {fields: [...]}}` and `{signers: [states]}`). An authorship
  signature is the maker's. A procedure can't name a type's fields or read
  its records: the type adds those.
- A state can instead declare `signatures:`, two to five, each with
  `meaning`, `label`, an optional `statement` and `role`, one of its `set_by`
  slots. The earlier spelling `by` also reads in iki/v1. Declare one signer
  key per signature. The stage is signed in parallel, each by a different person,
  all on the same revision. The state's `independent_of` applies to each of
  its signers, and `{signers: [state]}` naming it excludes every one of them.
  It can't hold an authorship signature or declare `maker`
  ([ADR 0370](../docs/adr/0370-an-admin-composes-review-stages-as-a-new-procedure-version.md)):

  ```yaml
  reviewed:
    label: Independently reviewed
    set_by: [reviewer]
    locks: true
    signatures:
      - { meaning: review, label: Scientific review, role: reviewer }
      - { meaning: review, label: Statistical review, role: reviewer }
    independent_of: [creator, editors, signers: [submitted]]
  ```

- A regulated flow (`regulated_qc`, or any flow of a procedure annotated
  `signing_assurance: second_factor`) ends in an approval whose signer is
  independent of the creator, the editors and every earlier signer.
- Iki compiles each flow into the guards a state field has: `route`,
  `maker`, `independent` and, for parallel stages, `distinct`. The setup
  page and the flow diagram read the same declarations, so what they say is
  what the server enforces.
- A project's Admins, or an Org Admin for the deployment's default, can also
  compose a type's flow in the app. Saving installs a new procedure version
  owned by the app (`app/project_<id>.<type>@<n>`), validated as a file's
  is; a plugin's procedure is copied, never edited.

#### A reviewed type

```yaml partial
review:
  pinned: create
  needs:
    open: recorded
    final: [signed_off, released]
    states: [submitted]
    locks: signed
  independent_of: [people: [analysts]]
  guards:
    sealed:
      on: [submitted, signed_off]
      check: record.case.sealed == true
      message: Seal the release case before signing its certificate.
```

- Iki adds the state field the procedure drives (`review`, or `field:`),
  labelled `label:`, and two immutable fields the server stamps when a
  record is created: `review_procedure` and `review_flow`. The type doesn't
  declare them.
- `pinned` is `create` (the project's choice, or the deployment's default)
  or `{by: field}`: the procedure of the record a required, immutable
  reference names. `review: {opens: true}` is a type with no review of its
  own that pins one for the records that follow it. An abstract type's
  reference may name any record (`iki/core.Entity`), as `iki/qc`'s
  `OOSInvestigation`'s `found_in` does: each concrete subtype narrows it with
  `refines: { found_in: { to: [...] } }` to types with a review to follow, and
  is checked for it (`review-pinned-by`;
  [ADR 0319](../docs/adr/0319-stability-is-tested-against-its-shelf-life-specification.md)).
- The server stamps both when a record is created
  ([ADR 0302](../docs/adr/0302-a-project-chooses-each-types-review-procedure-and-the-server-pins-it.md)),
  from its project's choice for the type or its nearest ancestor with one,
  else the deployment's default an Org Admin set with a reason. With
  neither, the create is refused, 409 `procedure_not_chosen`, whether it
  comes from the API, a spreadsheet, an import or an action's run, which is
  refused whole. No writer sets them, and they never change: a project that
  changes its choice changes only what new records are pinned to.
  `GET /api/v1/review-choices/{type}` says what applies and which installed
  procedures fit. `GET /api/v1/entity-types/{type}/flow` draws each flow its
  records can follow, compiled as the server enforces it, and the type's page,
  each record's page and its starter draw from it
  ([ADR 0306](../docs/adr/0306-a-types-flow-is-drawn-from-its-procedures.md)).
- `needs`: `open`, the state its actions write in (`recorded` unless said);
  `final`, the states its readers take as complete; `states`, others it
  names; `locks`, `signed` or `final`; and `slots`, those its fields and
  guards name. Its notifications, assignments, guards and rules name only
  these states.
- `independent_of` adds people to every state that declares independence.
  `guards` add conditions `on` named states, `signed` or `final`.
  `statements` give what its signers attest to at a signed state it needs, in
  its own words, by state, such as a deliverable's `released`: “I release the
  independently reviewed deliverable to the requesting project.” The
  procedure's statement is used for the others.
- A request type that opens review (`opens: true`) is pinned as it's sent to a
  service, from the service project's choice for the type, not where it's made
  ([ADR 0305](../docs/adr/0305-a-type-is-a-kind-of-work-not-a-review-procedure.md)).
  A service that hasn't chosen can't receive it (409 `procedure_not_chosen`),
  and its deliverables follow the procedure it was sent under.
- `derived: true` re-issues a record already reviewed under the same flow,
  such as a certificate of analysis: its route is the flow's first and final
  states.
- A procedure fits when each flow chosen starts in `open`, ends in one of
  `final`, has `states`, locks as `locks` says, declares `slots` and has the
  states its guards are on. One that doesn't is refused, saying which need
  it misses.
- A type is reviewed once in its lineage. A subtype's `review: {inherited: true}`
  reuses the same state field and pin. It can narrow the final states, name
  more required states and slots, add guards and specify attestation wording.
  `needs: {signed_final: true}` requires a signature on every flow's last state.

### Starters

A starter is how a project's Admin chooses a type's review procedure, and
gives the lab roles it needs
([ADR 0303](../docs/adr/0303-a-plugin-declares-its-starters.md)). A plugin
declares it in `starters/`, for its own types or a dependency's:

```yaml
apiVersion: iki/v1
kind: Starter
name: search_review
version: 1.0.0
label: Proteomics search results
description: Choose how newly imported search results are reviewed, and who signs them.
governs: ProteomicsResult
procedure: iki/core.result_review@1
flows: [research, regulated_qc, record_only]
suggested: research
summaries:
  research: A reviewer who didn't import or edit the results signs them off.
slots:
  analyst: { minimum: editor }
  reviewer: { minimum: viewer }
  qa: { minimum: viewer }
```

- It's `plugin.name` elsewhere: `iki/proteomics.search_review`.
  Its semver `version` is what setup previews and applies.
- `governs` is a reviewed type that's pinned at create, or that opens work
  (`opens: true`). The procedure must fit it and every type that follows it
  (`procedure-misfit`).
- `flows` are those a project may choose, `suggested` is shown chosen at
  first, and never applied by itself.
- Each slot its flows use says the least project role someone playing it
  needs (`starter-slot-minimum`), and may name the lab role that plays it,
  `role: acme/qms.second_reviewer`, instead of the `iki/lab_roles` role of its
  name.
- What it doesn't say is read from the procedure: the roles each flow needs,
  who must be different people, and its states. Applying it is the project's
  choice for the type: new records are pinned to it, and records already made
  keep theirs
  ([ADR 0302](../docs/adr/0302-a-project-chooses-each-types-review-procedure-and-the-server-pins-it.md)).
- A project's Admin applies it in Project settings → Starters, and may bind a
  slot to another declared lab role there. An Org Admin may make it the
  deployment's default for its type, with a reason, in Admin → Review
  procedures: every project that hasn't chosen follows the default.

### Selecting events

A trigger ([Triggers](#triggers)) and a type's notification
([Notifications](#notifications)) say when they fire in the same keys, matched
by one matcher, so the same keys fire on exactly the same changes
([ADR 0312](../docs/adr/0312-triggers-and-notifications-select-events-the-same-way.md)):

```yaml partial
event: changed # or a list: [created, changed]
field: status # or a list; ref.field for a field of a record it refers to
from: [reviewed] # with one field: only out of these values
to: [released] # with one field: only into these
where: { field: due_on, op: gte, value_from: now }
```

- `event` selects: `created` (a record is made), `changed` (edited, or set
  to another state: a state change is a change of its field), or a list of
  them. A trigger also takes `registered` (once for each new registry entry
  of a type with an identity, by the record that registered it: ADR 0115),
  `received` (a request of a request type arriving at its service:
  `event-not-a-request`) and `schedule`; a notification `received` and
  `released` (a result of a request released back to the project that
  asked). `registered` needs a type with an identity (`event-no-identity`).
  Only `created`, `registered` and `changed` combine in a list.
- `field`, `to` and `from` narrow `changed`, and nothing else
  (`event-field`). Without `field`, any change fires it. With `field`, a
  change of one of its fields does: the type's own, or `ref.field`, a field
  of the record one of its references names (`instrument.service`), when
  that record changes. Each of a project's records referring to it fires,
  up to 1,000, newest first. A field must exist (`unknown-field`), and a
  reference must name one type (`event-field`). Registry fields don't fire
  anything (`event-in-registry`): an entry changes in its registry, not
  with a project's record.
- `to` and `from` are a value or a list, of one field's (`event-field`, for
  none or several), for state, enum and bool fields: its states, its values,
  or `true` and `false` (`event-values`, `unknown-state`). `to` fires only on
  a change into one of them, `from` only out of one, both on both.
- `where` keeps only the records a search's conditions find, as the event
  leaves them, on the type's own fields, as a component's `search` takes
  them ([Components that show many entities](#components-that-show-many-entities));
  `value_from: now` uses the moment it fires, for date and datetime fields
  (`event-where`, `unknown-operator`, `search-too-big`).

The two differ only in what fires for whom. A notification tells of each
record its keys select, in whichever project holds it, each person only while
they can read it. A trigger fires only in the project of the record that
changed, if its Admin turned it on there, and a `ref.field` fires it only for
that project's records referring to it: a change in one project never starts a
run in another. A change a triggered run or a calculation's run makes fires no
trigger.

### Notifications

A type says who is told when its records change, in Iki and by email
([ADR 0129](../docs/adr/0129-types-declare-their-notifications.md)): each
notification by name, when it's sent, and whom it tells. Iki decides the
rest: each person is told only while they can read the record, not of
their own change (an agent's, a run's or a trigger's change for them does
tell them), as they choose, folded with others of its kind into one
notification and one email, and each one sent is in the record's audit
log. Emails say what happened and link to it, without the record's values.

```yaml partial
notifications:
  in_review:
    label: Submitted for review
    description: QA hears when an analyst submits a sample's results.
    event: changed
    field: status
    to: in_review
    notify: { roles: [qa], watchers: true }
    message:
      title_template: "[[ hrid ]] is in review"
      body_template: "[[ protein ]], lot [[ lot or 'not given' ]]."
  rejected:
    label: Rejected
    event: changed
    field: status
    from: [approved, released]
    to: rejected
    notify: { fields: [analyst] }
    required: true
```

- `event`, `field`, `to`, `from` and `where` say when it's sent, as
  [Selecting events](#selecting-events) says: `event: created` or
  `event: changed`, or both. A `ref.field` tells of every record referring to
  the one that changed, up to 1,000, in every project. A request type
  ([Requests between projects](#requests-between-projects)) can also say
  `event: received`, as it's sent, which notifies only `roles`, held in the
  service's project (`notification-recipients`); or `event: released`, as
  each result of it is released back, which tells whom it names in the
  project that asked, of the request and the result, if they can read both
  ([ADR 0142](../docs/adr/0142-a-request-tells-its-service-and-the-project-that-asked.md)).
- `notify` names at least one of: `fields`, its person fields, not a
  registry's (`notification-recipients`); `roles`, lab roles whose holders in the
  record's project are told (`unknown-role`); `creator`; `watchers`, those
  who watch the record; and `actor`, the person who made the change, who
  isn't told otherwise.
- `message` has a `title_template` (200 characters) and `body_template` (1000) in the display
  title's template language: field names, `hrid`, strings and `or`
  (`notification-message`). States show their label, people their name,
  references their HRID only to someone who can read them. Without one it
  reads "SAM-000012: Submitted for review".
- `email: false` makes it in Iki only, unless someone chooses email too.
- `required: true` means nobody can turn it off in Iki, or mute it on a
  record; whether it's emailed stays their choice.
- A type's notifications are its parents' too, and can't reuse a parent's
  names (`notification-shadows-parent`).
- One that tells an assignment field's person when the record becomes
  theirs repeats Iki's own "It's ready for you"
  (`notification-repeats-ready`, a warning).

Each person chooses, per notification, in Iki and by email, in Iki only, or
off, everywhere or in one project; and can watch or mute a record.

An `EntityTypeExtension` uses the same `notifications` block
([ADR 0387](../docs/adr/0387-projects-enable-notifications-from-type-extensions.md)).
Write each notification's local name in the manifest. Iki qualifies it
with the extending plugin, so `needs_review` in `acme/qa` on
`iki/samples.ReviewedSample` has the kind
`iki/samples.ReviewedSample.acme/qa.needs_review`. It applies to the type
and its subtypes. Its fields and lab roles follow the usual scope rules.

Under Project Settings → Notification policy, project Admins can see who
declared each kind and who receives it. Extension notifications are off
until that project enables them. A `required` extension notification
applies to recipients once enabled. Disabling a kind stops future
notifications and skips pending email the worker attempts while it is off.

### Requests between projects

A type's records can be requests one project sends to another's service,
such as a core facility
([ADR 0132](../docs/adr/0132-a-request-is-owned-by-the-project-that-asks-and-served-by-another.md)).
The project asking owns each and writes its fields; `service_fields` are
the ones the service writes once it's sent, its state fields among them,
which its people set with the lab roles they hold in its project. `sends`
names the references whose records go to the service with it: the service
reads those, and nothing else of the asking project's. A service's Admins
choose which request types it takes, and from which projects in its
registry.

A type with `service.result` is a request's results: the service makes and owns
them, and each goes back to the asking project, for good, once its review is
final (its `review.needs.final` states). Until then that project can't see it.
Iki adds the result's `request`, a required, immutable reference to the request
type it names (ADR 0314).

```yaml partial
# types/analysis_request.yaml
service:
  request:
    service_fields: [status, priority, analyst, core_notes]
    sends: [samples]
    materials: [samples]
    completed: { field: status, states: [delivered] }
fields:
  title: { type: string, required: true, max_length: 200 }
  samples: { type: list, items: { type: ref, to: Sample }, max_items: 50 }
  priority: { type: enum, values: [routine, urgent], default: routine }
  analyst: { type: person, role: analyst, assignment: { field: status, states: [accepted] } }
  core_notes: { type: text }
  status:
    type: state
    initial: submitted
    states:
      submitted: { label: Submitted, set_by: [coordinator] }
      accepted: { label: Accepted, set_by: [coordinator] }
      delivered: { label: Delivered, set_by: [qa], locks: true }

# types/analysis_result.yaml
service:
  result: { request: AnalysisRequest, material: sample } # Iki adds `request`
review:
  needs: { final: [signed_off, released], locks: final } # it goes back once final
fields:
  sample: { type: ref, to: Sample, immutable: true }
  purity: { type: float, min: 0, max: 100 }
```

- A service field is one of the type's own fields (`unknown-field`,
  `duplicate-field`, `service-field-inherited`). It isn't a reference or a
  file (`service-field-refers`), which would reach into the service's
  project; nor `unique` (`service-field-unique`), which would tell one side
  what the other's records hold; nor `immutable` (`service-field-immutable`),
  nor required without a default (`service-field-required`), as a request
  is made without it.
- `sends` names references, or lists of them (`unknown-field`,
  `request-sends-not-a-reference`), and none of the service's
  (`request-sends-service-field`).
- `request.receives: {field, received_by}` names a list of references it sends,
  to a type with `storage`, that the service checks in with a receipt, and the
  lab roles in the service that do (ADR 0180): any of its Editors, if none.
- `request.materials` names the sent fields that identify the subjects of the work.
  A result's `material` names the immutable reference to its subject. Iki checks
  the subject when the result is recorded and again when it is released.
  State guards can read `covered_subjects`, the IDs of commissioned records covered
  by this result's material through any depth of recorded aliquots. For example,
  `covered_subjects.exists(id, id in record.request.tubes)` checks sequencing
  evidence against the tubes currently requested.
- `request.completed` names the service's state field and the states that close
  the request, as `{field, states}`. Completing it requires at least one returned result, all recorded results returned, and
  coverage of every commissioned subject by a returned result for that subject
  or its recorded aliquot. Repeated results for one subject count toward that subject.
- A request or a result is one project's record, so it has no `identity`
  (`request-with-identity`, `result-with-identity`), and a type isn't both
  (`result-is-a-request`). A subtype of a request type is one, with its
  service. It may declare `service.request` with `service_fields` alone, naming
  more of its own fields the service writes, such as a core's ranking of
  the project that asked (ADR 0232); anything else it says of `request` is
  its parent's to say (`request-redeclared`).
- `service` holds a type's part in a request, one of `request`, `result` and
  `work_item`: each is inherited by its subtypes as described here.

A lab's own result type can answer only its own request type: it refines its
request reference to that type, and its rules read the request type's fields
(ADR 0235). A request is answered by the result types whose request reference
refers to the type nearest it, so a refined result type is the only one for its
requests, and a request type no result type is refined to keeps its parent's.
A result of another type is refused when it's recorded.

A lab's own request type adds what its service keeps of each request:

```yaml partial
# types/sequencing_request.yaml
extends: iki/requests.Request
service:
  request:
    service_fields: [project_rank] # the service's, besides its parent's
fields:
  project_rank: { type: int, set_by_runs: true }
```

- A result's `request` names a request type, or a subtype of one
  (`result-request-not-a-request`); a type that declares its own `request`
  field is refused (`made-field-declared`), as with any field Iki adds. A
  reviewed result goes back when its review is final, so it doesn't say
  `released` (`result-released-by-review`). It releases the revision that
  completed review, and the requester receives the result with those
  reviewed values.
- A result without a review names the state field and states it goes back in,
  `released: { field, states }`, and is refused without them
  (`result-released-missing`). `released.field` is one of its state fields
  (`result-released-without-states`), and its states are that field's
  (`unknown-state`), not its initial one (`result-released-initial`). The
  states that release a result can neither declare nor be the destination of
  an `on_edit` return (`result-release-on-edit`). When the release field has a
  separate state signed for with meaning `review`, a signed release must lock
  the record (`result-release-lock`).

Declare `service: { work_item: { request: Request } }` for work the service keeps in its
own project. Iki adds its `request`, a required, immutable reference to a request sent
to that project (`work-item-request-not-a-request`). Other projects cannot link or
reference the work item.
A work item cannot also declare or inherit a request, result, or registry identity.

### Amounts

A type whose records are things in the lab (a sample, a lot, a tube) can
keep how much of each there is: its `amount`
([ADR 0139](../docs/adr/0139-a-records-amount-is-a-ledger-of-what-moved.md)).
Iki keeps it, never below zero, and changes it only by its own operations:
recorded when a record is made, then drawn (used up), transferred to
another record, split into aliquots, or adjusted to what it was found to be,
with a reason. Each change is a movement of the record's ledger, with who
made it, how, when and why; two people drawing at once take turns. It isn't
one of the record's values, so it isn't in its revisions, and a state that
locks the record doesn't stop it being drawn. A state that `blocks_amount`
does, and so does a hold that blocks it ([Holds](#holds)). What's moved into a record can't change what it is: a record a state
locks takes only material in that same state, and a record whose amount is
of one entity (`material`) takes only that entity's.

```yaml partial
amount:
  unit: uL # UCUM: a volume, a mass, an amount of substance, or a count such as {vial}
  label: Volume
  display_unit: mL # shown in mL; kept in uL
  concentration: concentration # draw 50 ug of a 2 mg/mL sample: 25 uL
  aliquots: { type: Aliquot, of: sample }
  material: protein # it's of one protein: only that protein's goes into it
fields:
  protein: { type: ref, to: Protein, required: true, immutable: true }
  concentration: { type: quantity, unit: mg/mL, min: 0 }
  status:
    type: state
    initial: received
    states:
      received: { label: Received, set_by: [analyst] }
      quarantined: { label: Quarantined, set_by: [qa], reason: required, blocks_amount: true }
```

- `unit` measures how much there is of something: a volume, a mass, an
  amount of substance or a count, never a temperature or a ratio
  (`amount-unit`). An amount is given in its unit or any that converts to
  it, and kept exactly, as a decimal; each movement keeps what was asked
  for as it was given, to 40 places either side of its point. `display_unit`
  measures the same thing (`amount-unit`).
- A count (`"1"`, `{vial}`) is always whole: its initial stock, draws,
  transfers, splits and adjustments are whole numbers once converted to it.
  The mole isn't a count, though UCUM makes it a plain number too.
- Each record can fix its own unit instead, when one type is kept by mass,
  by volume or as whole items, as a generic lot is
  ([ADR 0315](../docs/adr/0315-a-records-ledger-unit-can-be-its-own.md)):
  `unit: { field: unit }` names a required, immutable enum field of the
  type, each of whose values is a unit as above (`amount-unit-field`,
  `amount-unit`). A record's movements and balance are all in the unit it
  was made with. Such a type has no `display_unit`. Its `concentration`
  converts for each mass or volume among the values; a count is drawn in
  its own unit.

  ```yaml
  amount: { unit: { field: unit }, concentration: concentration, material: of }
  fields:
    unit: { type: enum, values: [mg, mL, "1"], required: true, immutable: true }
  ```

- `concentration` names a quantity field of the type whose unit, times a
  volume, is a mass or an amount of substance (mg/mL, mmol/L), or the
  other way about (`amount-concentration`). Then an amount in a volume
  is drawn as a mass at the record's concentration, and an amount in a
  mass as a volume.
- A split makes each aliquot a new record in the same project, holding its
  share, and takes exactly what they hold: nothing is made or lost, and
  it's all of them or none. An aliquot is of the type's own type by
  default, with its values but not its unique ones or its states. Or
  `aliquots` names another type with an amount in the same kind of unit,
  and `of` its reference to the type, which names the record each was
  split from (`amount-aliquots`). Each aliquot depends on what it was
  split from, and a record transferred into depends on what was moved into
  it. A draw with `used_in` links the receiving record to the stock it used.
  Lineage walks can follow or filter these edges as `aliquot`, `transfer`, or `used`.
- `material` identifies what the ledger measures (`amount-material`). Set it
  to an immutable reference field for material held by a container, such as
  a tube's `contents`, or for a lot of a registered molecule. Set `material: id`
  when the record itself identifies the material. In that case, declare
  `aliquots` with a destination whose ledger names a reference field as its
  material. Two physical strain isolates of the same registered strain then
  have different ledger materials. Splitting
  an isolate into glycerol stocks fills each stock's contents with that isolate's
  ID. A positive balance requires an identified material. An empty container can
  identify its contents when first filled. A transfer must match the destination's
  material. For registry material, a registry entry and a project's record
  of that entry match. Record a mixture of different materials as its own record.
- A transfer into a record that a state locks, such as a released lot,
  takes only material from a record in that same state, so nothing that
  wasn't released becomes part of what was.
- A record's draws are one block, `draws`, of `guards`, `purposes`, `target` and
  `received`, each inherited on its own as described here. A record that receives
  a draw needs no amount of its own.
- A destination can declare `draws: { target: {from: source, state: {field: status, states: [pending]}} }`.
  One draw can be recorded against the assigned source while the destination is in one
  of those states. The debit and the destination receipt commit together. A prepared
  draw can additionally pin the upstream material, planned quantity, readiness field and
  the lab roles that may draw it (`drawn_by`).
  The planned quantity (`amount`) is a quantity field in its own unit, or a float field
  with `unit` naming an enum or string field that holds its UCUM unit, so one type plans
  some draws by volume and others by mass (ADR 0243). The draw is any amount that
  converts to it, such as a volume at the container's concentration.
  A record with a draw target stands for its draw's material (ADR 0318): a service's
  deliverable naming it covers the tube or lot its draw debited, and that material's
  aliquot history, whatever plugin declares it. A record that only receives draws
  covers none of them.
- A destination type declares `draws: { received: true }`, and Iki adds
  `material_draws`, a computed JSON field (ADR 0314), once in its lineage
  (`draws-received-twice`) and never on a registered type
  (`draws-received-in-registry`). Each draw with this destination as `used_in` appends the movement ID,
  the drawn record ID and revision, the positive quantity in the ledger's
  unit, the person and the time. A tube's upstream lot ID and revision are
  included when the person can reference that lot in the receiving project.
  The debit and the receiving record revision commit together. The person
  must be able to edit the destination and draw from the material. A state
  lock on the destination prevents the draw. Signatures cover the receipts
  on the revision being signed. Subtypes inherit the ledger field.
- A record has one amount: a subtype has its parent's (`amount-twice`).
  A type with an identity has none (`amount-on-identity`): each project
  has one record of each entry, which isn't a thing in the lab.
- `blocks_amount: true` on a state stops any of the amount being drawn,
  transferred or split off while the record's in it, as a quarantine does.
  It can still be adjusted. Only a type with an amount has a state that
  holds it (`holds-without-amount`), or an abstract type whose subtypes each
  keep their own, in their own units, as every kind of lot shares one
  disposition (ADR 0162); a concrete subtype of it without an amount is
  refused.
- `POST /api/v1/entities` takes an `amount`; `/entities/{ref}/amount`
  draws, transfers and adjusts it and lists its ledger, and
  `/entities/{ref}/aliquots` splits it. Each change is in the audit log,
  and the webhook event `entity.amount_moved` says so.

A type says when material may be taken with `draws.guards`, and who may
draw it for each purpose with `draws.purposes` (ADR 0139):

```yaml partial
draws:
  purposes:
    qa_sampling: { drawn_by: [qa] } # QA sampling needs the QA lab role in the record's project
  guards:
    not_expired:
      check: record.expires_on == null || record.expires_on > today
      message: This lot has reached its expiry date. No material can be taken.
    sampling_only_in_quarantine:
      when: operation == "draw"
      check: record.disposition != "quarantined" || purpose == "qa_sampling"
      message: This lot is quarantined. Only a QA sampling draw is allowed.
```

- Each draw has a purpose: `routine`, the default, or `qa_sampling`. A
  routine draw is open to whoever may draw from the record, unless
  `draws.purposes` names roles for it (`drawn_by`). QA sampling is refused unless the type
  or an ancestor names the roles for it. One of the roles is needed, in the
  record's own project, as well as permission to draw. A subtype inherits
  each purpose's roles and may narrow them.
- A draw guard is like a state's guard: a `check`, a `message` and an
  optional `when`. It reads the `record`, `now`, the owning project’s calendar date `today`, the
  `operation` (`draw`, `transfer` or `split`) and the `purpose`. A transfer
  or split counts as routine use. The record's references are their IDs.
  A guard that's false, or can't be worked out, refuses the draw before
  anything moves. A subtype keeps its ancestors' guards.

A catalogue type opts into the project's stock view and reorder list with
`stock_catalogue` (ADR 0190). A lab declares its item, lot, order and
recipient fields on its own types.

```yaml partial
stock_catalogue:
  name: name
  unit: stock_unit
  threshold: low_stock_at
  notify: { roles: [stock_manager] } # a notification's `notify`: a stock alert takes `roles`
  lots: { type: StockLot, item: item, number: lot_number, expiry: expires_on }
  orders:
    type: ReorderLine
    item: item
    reference: order_reference
    ordered: ordered_packs
    received: received_packs
  actions:
    order: place_order
    receive: receive_delivery
    receive_unordered: receive_stock
```

Each action is optional. Use a local action name or a qualified name from
a declared dependency. The action's plugin must be able to reference the
catalogue item, lot and order types. The `order` and `receive_unordered`
shortcuts start a run with the selected item. The `receive` shortcut starts
one with the selected order.

The item's required, immutable enum gives its ledger unit. Its numeric
threshold has a nonnegative minimum. An item whose threshold is empty isn't
reordered by its level: it's never low, and nobody is notified. Each lot and order refers to
an active catalogue item owned by the same project with a required,
immutable reference. Every concrete lot type's amount uses that reference
as its `material` and is kept in the item's unit: a lot type kept in one
unit has one of the item's values, and one whose lots each keep their own
(ADR 0315) has some of them, with each lot made in its own item's unit.
An open order contributes
its ordered packs less the packs already received. A missing received
count means zero.

A project reader can page through `GET /api/v1/projects/{project_id}/stock/items`,
each item's `/stock/items/{item_id}/lots` and the project's `/stock/orders`.
Item and order rows include their catalogue's `actions` with qualified
action names. An undeclared shortcut is null, and `actions` is null for a
catalogue without shortcuts.
Physical stock is the current ledger balance of its lots. Stored stock
is in a container and checked in. Available stock must also pass routine
draw guards and hold, archive and expiry checks. A reader sees a container's
ID and position only when they can read it. The low-stock list
(`low_only=true`) includes items with available stock at or below their
threshold, including items without lots. An item's `threshold` is null
when it has none. The periodic stock check notifies
the declared project lab roles once per low-stock episode.

### Holds

A type whose records are kept from use while something is looked into, such as a
vial after a temperature excursion, a lot with a result out of its specification or an
instrument failing its system suitability, says so with `holds:`
([ADR 0321](../docs/adr/0321-a-hold-says-who-sets-it-who-lifts-it-and-what-it-stops.md)).
It names the lab roles that put a record on hold, who lifts each hold, and what a held
record can't take part in:

```yaml partial
holds:
  set_by: [iki/lab_roles.analyst, iki/lab_roles.coordinator, iki/lab_roles.qa]
  lifted_by: # by the role a hold was set as; a list lifts any hold
    iki/lab_roles.qa: [iki/lab_roles.qa]
    iki/lab_roles.analyst: [iki/lab_roles.coordinator, iki/lab_roles.qa]
    iki/lab_roles.coordinator: [iki/lab_roles.coordinator, iki/lab_roles.qa]
  blocks: [draw, transfer, split]
```

- Roles are lab roles ([Lab roles](#lab-roles)): a role without a plugin's name is the
  declaring plugin's own, as `qa` in `iki/lots` is Lot QA, `iki/lots.qa`. A plugin that
  names `iki/lab_roles` roles depends on it.
- Whoever puts a record on hold holds one of `set_by`'s roles in its project, says why,
  and, holding more than one, says which they hold it as. That role is kept as
  `held_as` and decides who lifts it: `lifted_by` maps each of `set_by`'s roles to the
  roles that lift a hold set as it (`holds-lifted-by-not-set-by` for another key,
  `holds-unlifted` for one left out), or is one list for every hold. Lifting a hold
  needs a reason too, and changes nothing else.
- `blocks` names what a held record can't take part in: `draw`, `transfer` and `split`
  for a type with an amount, its own or an ancestor's
  (`holds-blocks-without-an-amount`, checked on each concrete type), and `book` for a
  bookable type. Nothing is transferred into a held record either, and a record whose
  amount `follows` a held one, as a tube of a held lot does, is refused with it.
- A type is bookable when another type keeps its records' times apart with a
  `no_overlap` rule `per` a reference to it, as `iki/equipment.Booking` does per
  instrument (`holds-blocks-book-not-bookable` otherwise). Iki refuses a booking of a
  held record as it's made, and an edit that changes its record or its times.
- `holds:` makes five computed fields (ADR 0314), on the first type of its lineage
  that declares it: `on_hold` (yes or no, indexed), `hold_reason` (text), `held_as`
  (the qualified role), and `held_because` and `held_because_revision`, the record and
  revision a derived hold extends, each with `made_by: holds`. A type that declares one is refused
  (`made-field-declared`). They change only as a hold is set or lifted: an edit or an
  import that sets them is refused, and so is an action that updates them
  (`updates-hold`), so one search,
  `on_hold eq true`, finds every held record. A trigger or notification selects a hold
  as any change: `event: changed`, `field: on_hold`, `to: true`.
- A hold isn't a state: a held record keeps its states and can be edited, reviewed and
  set to them, so a released lot put on hold is still released, and can be rejected
  while it's held.
- A subtype has its parent's `holds:` and may only narrow it (`narrow`): set holds with
  fewer of its roles, let fewer roles lift each, and block more. It can't widen them
  (`holds-widened`).
- `POST /api/v1/entities/{ref}/hold` (`reason`, and `role` when the person holds several
  of `set_by`) and `/entities/{ref}/hold/lift` (`reason`) take `If-Match`, and each
  writes a revision of its own, `held` or `hold_lifted`, with the reason. A record on
  hold already answers 409 `already_on_hold`, one that isn't 409 `not_on_hold`, and a
  hold that needs its role named 422 `hold_role_required`. A record's `hold` says why
  it's held, who held it, as which role and when, and which roles lift it; `can.hold`
  says whether the reader may hold it, as which roles, or lift it. The audit log and the
  webhook events `entity.put_on_hold` and `entity.hold_lifted` say so. MCP has
  `hold_entity` and `lift_entity_hold`, in its `review` tool area; the Python SDK `entities.hold` and
  `entities.lift_hold`.
- A rule's `review_required` ([Rules](#rules)) creates a pending review, recorded in
  `holds` and the `entity.held` webhook. A state with `blocks_amount: true` prevents
  draws, transfers, and splits while the record is in that state.

### Lab lists

A vocabulary is a set of choices the lab curates, such as purification methods
or deviation categories (ADR 0270). Declare it with `kind: Vocabulary` in `types/`.
Its entities are the options, and a field that refers to it is an ordinary
reference. Forms show the reference as a dropdown of options. Use `type: list`
for an array-valued field.

```yaml
apiVersion: iki/v1
kind: Vocabulary
name: PurificationMethod
label: Purification method
schema_version: 1
options: # each registry starts with these, in this order
  - { code: protein_a, label: Protein A, description: Affinity capture on protein A. }
  - { code: imac, label: IMAC, category: chromatography }
fields:
  category: { type: ref, to: MethodCategory } # another list
  sop: { type: string, format: uri }
```

A record's field can refer to the vocabulary:

```yaml partial
method: { type: ref, to: PurificationMethod }
```

| Key                     | Meaning                                                                                                   |
| ----------------------- | --------------------------------------------------------------------------------------------------------- |
| `name`                  | PascalCase. A field refers to the list by it, as `to: PurificationMethod` or `to: iki/lots.PurityMethod`. |
| `label`, `label_plural` | What people call an option, and the list. Default: the name in words, and that plus "s", as for a type.   |
| `description`           | What the list is for, shown on its page.                                                                  |
| `schema_version`        | A whole number from 1, increased whenever the fields change, as a type's is.                              |
| `fields`                | Its options' facts besides their own four, such as a method's SOP. See below.                             |
| `options`               | The options each registry starts with, in order. Without it, the list starts empty.                       |

A list has those keys and no others. It has no `hrid`, `identity`,
`extends`, `abstract`, `display` or any of a record type's keys, because its
options are registry entries its curators keep, never records a project
works on. A key that isn't a list's is the schema's problem.

- Every option has four fields of its own: `code`, its identity in the list,
  which never changes (exports and the API give it); `label`, what people
  see and pick, once in the list, and the option's title wherever it's
  shown; `description`; and `position`, its place in the list's order. A
  list can't declare fields with those names (`list-field-reserved`).
- Its `fields` are its options' facts, which its curators give. A fact is a
  string, number, quantity, Boolean, enum, date or time, a reference, or a
  list of them; never a state, a person, free text, JSON or a file. It takes
  a field's `label`, `description`, `required`, `immutable` (a fixed fact,
  ADR 0143), `indexed`, `unique`, `link`, `removed` and `default`, and its
  kind's value options, but not `computed` or `registry`: each of a list's
  fields is a fact already. A fact keeps a registry fact's rules, such as a
  string needing a `pattern` or `format` (`registry-fact-free-text`). A
  reference among them names another list, never a record
  (`list-refers-to-entry`).
- Options are registry entries (ADR 0115): every project in a registry picks
  from the same options. The registry's registrars, and the curators Org
  Admins appoint for a list, add options, relabel them, change their facts,
  reorder, archive and restore them, and supersede a wrong code, each with
  a reason. Each change is a revision of the option and an audit event.
- A relabel keeps an option's meaning, so a signature over a record naming
  it, bound to its ID, still verifies. A record that stands signed or locked,
  and each of its revisions that did, marks an option relabelled since with
  the label its signer read (ADR 0322).
- An option's HRID, which its page's address uses, comes from one sequence
  every list's options share: `OPTION-000123`. Iki reserves the prefix
  (`reserved-hrid-prefix`), so a list spends none of the prefixes types
  share. Pages show an option by its label, and exports, the API and
  bundles name it by its code.
- A form offers the active options, in order. An archived or superseded
  option isn't offered for a new value. A record that names one already
  keeps it, and it stays in search, filters, exports and the API.
- Starting options give a `code` and a `label`, and may give a `description`
  and values for the list's other fields. A reference names the other
  list's starting option by its code (`list-option-unknown`). Codes and
  labels are each the list's once (`list-option-twice`, `list-label-twice`),
  and a required field needs a value (`list-option-incomplete`). Installing
  the plugin adds them to every registry, and to one made later. An upgrade
  adds those a registry hasn't got, by code, at the end of its list. It never
  changes, reorders or restores the options a registry has.
- Nothing extends a list (`extends-list`). An extension of a list adds facts
  only (`list-extension-record-field`). A reference to a list names that
  list alone (`list-among-types`).
- Only descriptive vocabulary is a list. A value that a state, guard, rule,
  signature or calculation reads stays an `enum`, because a curator's change
  to a list mustn't change what a plugin's logic does. A rule or guard that
  compares an option's `code` is warned of (`list-code-in-expression`): once
  a curator supersedes the code, records name the replacement and the
  comparison silently stops applying. A condition may read an option's other
  facts only when they're fixed (`immutable: true`, ADR 0143): one a curator
  can change, its label among them, is refused (`reads-curated-fact`), and so
  is a run that includes an option whose enums, numbers or Booleans aren't
  fixed (`include-curated-fact`). A message may show any of them.

### Extensions

A plugin adds fields to another plugin's type with an extension: `adds_to`
names the type, whose records get the fields (it isn't a subtype, which
`extends` makes). The fields live in the extending plugin's own table
(`acme__prediction__iki__protein_proteinstructure`, for `acme/prediction`'s fields
on `iki/protein.ProteinStructure`).

```yaml
apiVersion: iki/v1
kind: EntityTypeExtension
adds_to: iki/protein.ProteinStructure
field_namespace: plugin
fields:
  e15_acme_prediction_plddt_mean:
    { type: float, set_by_runs: true, indexed: true, min: 0, max: 100 }
```

Extension fields can't be `required` (existing entities, and the owning
plugin, wouldn't have them), can't reuse a name the type already has, and
`iki/core.Entity` can't be extended.

When a lab plugin adds fields, use its extension prefix
([ADR 0386](../docs/adr/0386-extension-fields-use-the-extending-plugins-prefix.md)).
Replace the slash in the plugin's full name with an underscore, then put
`e<length>_` in front and `_` after it. For `acme/prediction`, that gives
`e15_acme_prediction_`. Set `field_namespace: plugin` to require the prefix
on each active field in that extension. Iki-owned extensions may use their
existing short names. Iki-owned base fields leave extension namespaces free.

Existing v1 extensions without `field_namespace` can keep their unprefixed
fields. Validation reports an `extension-field-prefix` notice and keeps
the names in the API, stored data and history. You can prefix new fields
while keeping the older names and leaving the option unset. To adopt the
prefix for a field already in use, update references in manifests, rules,
actions, components and clients. Finish queued actions and workflows that
use the old field before switching names. Run `iki plugin makemigrations` with the
target plugin and its declared dependencies supplied by `--with`, and
confirm the rename interactively. Review that it renames the live and
history fields and records the rename with `RecordRename`. Include any
associated unit field or list table in the review. Rehearse the upgrade
against a copy of the deployment and verify current values and retained
revisions before rolling out the plugin and its consumers. An old field
marked `removed: true` may keep its name for history even after opting in.

An extension can also add [`referred_by`](#the-records-referring-to-it-referred_by)
sets and guards to the type's states, beside or instead of fields (ADR 0320).
They're checked after the type's own, in the same way, and say which plugin
added them (`added_by`). That's how a plugin says what its own records require
of another plugin's, without that plugin depending on it:

```yaml
apiVersion: iki/v1
kind: EntityTypeExtension
adds_to: iki/lots.Lot
referred_by:
  investigations: { type: iki/qc.OOSInvestigation, field: lot }
guards:
  disposition: # a state field of the type
    released: # one of its states
      no_open_investigation:
        standing: true
        check: referrers.investigations.all(i, i.final)
        message: Conclude its investigations before releasing it.
```

The field must be a state field of the type, the state one of its states,
and the name not one of that state's own guards. An extension with no fields
has no table.

## Fields

Every field has a `type`, and may have `label`, `description`, `required`,
`immutable` (set once, never changed), `computed` (set by actions' runs with
`true`, or worked out from the record's own values with `{cel: …}`: see
[Computed values](#computed-values)),
`indexed` (a database index for fast filtering and sorting; indexed strings
are also fast to search for text they contain), `default` and
`removed`.

A string or int field may be `unique`, a key: no two records in a project
have the same value (no two entries in a registry, for a field marked
`registry`), such as the ID a LIMS or ELN gives the record it keeps for an
entity (ADR 0082). It's a one-field [rule](#rules) named for the field, with
the label `Unique <label>`, so the database holds it as it holds any `unique`
rule, whatever writes, and a save that would share a value is told which
record has it (ADR 0082). Another project may have a record with the same
value, since projects are kept apart. A field can be made unique after
records have values: the deploy fills them in, and stops, naming them, if any
in a project share one. What makes it a key, beyond a rule: the API, SDK and
MCP look records up by its value, a run's create can `match_on` it, and it
may `link` out. Other kinds, and keys of several fields or that count only
some records (`while`), are `unique` rules: a bool, enum or state alone
would allow only as many records as it has values, a float or quantity is a
measurement rather than a name, and a datetime an instant whose text depends
on its precision.

A string or int field may `link` to where its value leads in another system, such
as the record in the LIMS. `{value}` is the value, and `{settings.name}` one
of the plugin's settings, so each deployment can point at its own LIMS. A
link starts with `https://` or a setting, and Iki shows only links that are
https once the settings are filled in. The API, SDK and MCP look entities
up by a unique field's value. The [LIMS connector example](../examples/plugins/lims_connector/README.md)
extends Protein with a field of this kind and uses it to match repeated imports.

```yaml partial
lims_id:
  type: string
  max_length: 64
  unique: true
  link: "{settings.lims_url}/samples/{value}"
```

A field is never deleted, because its history is kept. To stop using one,
mark it `removed: true`: its column is dropped, and its values stay in the
type's history. Identity fields can't be removed.

A `text` field is `searchable` unless it says `searchable: false`: a search
finds its words (`matches`), from a full-text index of its first 100,000
characters (ADR 0233). Turn it off for machine text whose words mean nothing
to a reader, such as a Molfile or an instrument's export: it gets no
full-text index, and a search finds text in it with `contains`.

An editable `bool` field can say `reason_on_clear: true`: changing it from
true to false, or unsetting it, then needs a reason in the edit, which the
record's revision keeps, as a container's "in use" flag does.

| Type       | Options                                                         | Notes                                                                                                         |
| ---------- | --------------------------------------------------------------- | ------------------------------------------------------------------------------------------------------------- |
| `string`   | `format`, `pattern`, `pattern_help`, `min_length`, `max_length` | One line. Never empty unless `min_length: 0`. Indexed: `max_length` ≤ 600.                                    |
| `text`     | `max_length`                                                    | Long text. Not indexable: searched by its words (full text) instead.                                          |
| `int`      | `min`, `max`                                                    | 64-bit.                                                                                                       |
| `float`    | `min`, `max`                                                    | Double precision.                                                                                             |
| `bool`     |                                                                 |                                                                                                               |
| `enum`     | `values` (required), `value_labels`, `format`                   | Letters, digits and `_ . + -`; UCUM units with `format: ucum`. `value_labels`: see below.                     |
| `date`     |                                                                 | Defaults are written `YYYY-MM-DD`.                                                                            |
| `datetime` |                                                                 | Always with a time zone. No default.                                                                          |
| `quantity` | `unit` (required), `display_unit`, `units`, `min`, `max`        | Stored in `unit`, a UCUM code. `min`/`max` are in that unit. `units`: see below.                              |
| `file`     | `media_types`, `max_size`                                       | Format IDs or media types, e.g. `[iki/core.fastq, image/*]`, and up to 5 TiB.                                 |
| `ref`      | `to` (required)                                                 | Another entity, of type `to` or its subtypes; `iki/core.Entity` for any. Or a list of types: any one of them. |
| `person`   | `role`, `assignment`                                            | Someone in the record's project. See [People in records](#people-in-records).                                 |
| `list`     | `items` (required), `min_items`, `max_items`                    | `items` is a type and its options, without the flags, or a row (below). No lists of lists.                    |
| `json`     | `schema`                                                        | Opt-in. `schema` is a JSON Schema the value must match; forms start from its `default`. Not indexable.        |
| `state`    | `initial`, `states` (both required)                             | One of its states, set on its own by their lab roles. See States.                                             |

An enum's values are names kept as they are written, and read as people say
them wherever Iki shows one: its forms, lists, filters, titles and the API's
field descriptions. A value reads as `value_labels` names it, a UCUM unit as
people write it (`uL` reads µL), a lower-case name with its underscores as
spaces and a capital first (`does_not_conform` reads Does not conform), and
anything else, such as `IC50`, as it is. Name the values that would read
wrong that way, such as abbreviations, symbols and proper names; a label for
a value the enum hasn't got is refused (`value-label-unknown`):

```yaml partial
outcome:
  type: enum
  values: [pass, oos]
  value_labels: { oos: Out of specification }
isotype:
  type: enum
  values: [igg1, igg4, igm]
  value_labels: { igg1: IgG1, igg4: IgG4, igm: IgM }
```

A quantity can list the `units` its values are entered in, each of the kind
its `unit` is, `unit` among them
([ADR 0316](../docs/adr/0316-a-quantity-keeps-the-unit-it-was-entered-in.md)):

```yaml partial
concentration: { type: quantity, unit: mol/L, units: [nmol/L, umol/L, mmol/L, mol/L] }
```

A value is given as `{"value": 2.5, "unit": "umol/L"}`, in one of them, or
as a bare number in `unit`. It's stored, searched, sorted and read by rules
and actions in `unit`, and Iki adds a field beside it, `concentration_unit`,
that keeps the unit it was entered in: it's shown in it, its history and a
signature keep it, and an export has it as a column. That field is set with
its quantity, never on its own, and a type can't declare one of its name. A
list's items, a computed quantity and one with `display_unit` have no
`units`.

When extending a list of rows, you can return each saved row as read,
including its canonical numbers and entered-unit cells. For a new or
changed row, give the unit with its quantity and omit the generated cell.

Where a number's units are of different kinds, such as a planned amount in
uL or mg, the number is a `float` and its unit an enum with
`format: ucum`, whose values are UCUM codes (`uL`, `ug/mL`, `{vial}`)
checked against UCUM's table. A ledger's unit field, a draw target's unit
and a stock unit are such enums. A string with `format: ucum` holds any UCUM
unit.

A reference's `to` may list several types, any one of which it may name,
each with its subtypes (ADR 0136), such as a complex's part:
`to: [iki/protein.Protein, Conjugate, iki/small_molecule.Compound]`. The
list can't name `iki/core.Entity` beside others, nor a type beside one of
its subtypes. The database holds every reference to its types, whatever
writes it.

### Notebook entries

`iki/core.NotebookEntry` holds a title, an optional same-project `part_of` entry
and its ordered `body` blocks. Project folders reference notebook entries and
other records through the folders API.
Use `GET /notebook-templates?project={uuid}` and
`GET /notebook-protocols?project={uuid}` to list a project's own and shared
templates and protocols. The same `project` query parameter identifies the
receiving project when reading a shared edition or version, the destination
of a notebook copy preview and the project for `GET /files/{file_id}/actions`.

Experiments use `entry_kind: experiment` on the same notebook entry type.
A project Template manager can create a reusable Experiment template with
`POST /notebook-templates` and `entry_kind: experiment`. Omitting its body
supplies prompts for purpose, method and observations. The project chooses
the Notebook template approval starter. The author publishes the edition in
Research, or an independent approver signs and publishes it in Regulated QC.
Starting from the current approved edition pins the approval revision and
sets the new entry's kind to experiment. A manager can draft a successor
with `POST /notebook-templates/{ref}/editions` and retire a publication through
the edition's `availability` state with a reason.
An entry can cite an outside ELN entry and revision or an outside protocol and
revision. Record blocks can hold samples and results, file blocks keep
attachments, and dated sections hold observations. The amount ledger keeps
material received by the entry.
Projects choose a procedure for notebook entries through the review choices
API, with optional choices for individual subtypes. Iki's core notebook
roles can play the steps in `iki/core.notebook_review@4`. The notebook review
starter offers author sign-off, Research and Regulated QC. Regulated QC asks
an experiment for the native or outside method, or a written method with a
reason why there is no established one, and every entry for recorded or
pinned evidence before submission. A note needs no method. Version 3 asked
notes for one too; entries pinned to it keep it, and a project that chose it
applies the starter again to follow version 4. The reviewer or QA can sign a return for correction at their
step. Research can proceed without a method or recorded evidence. A project
with an earlier Regulated QC notebook choice selects the current procedure
before creating new entries. Existing entries keep their pinned procedure.

Use the ordinary entity API to create and find entries by title.
`GET /projects/{project_id}/notebook/entries` lists a project's entries, most
recently edited first, with who started each, who made its last save and
whether autosaves wait for a checkpoint. Use `entry_kind=experiment` to list
experiments. Resume
with `GET /notebook-entries/{ref}/draft`. Send its ETag and edit number to
`PUT /notebook-entries/{ref}/draft` with the complete ordered body. Keep the
returned `block_id` for each retained block and omit it for a new block.
The body carries dated sections, prose, checklists, and captioned images and
files. Prose consists of plain text spans with formatting marks. Render their
text literally. Upload attachment bytes through the existing files API and
put the resulting file IDs in the blocks.

`POST /notebook-entries/{ref}/checkpoints` writes a numbered entity revision
when there are pending edits. Editors call it on demand, after idle, or
before reviewing the revision for submission or signing. The edit history
at `/notebook-entries/{ref}/edits` carries each save's actor and changed block
IDs. A parent's signature carries its children's checkpointed record revisions.
The ordinary signatures endpoint returns the evidence that was signed.

Start from a saved revision with `POST
/notebook-entries/{ref}/revisions/{number}/start-from`. The new entry gets
the section headings with fresh dates and the prose and checklists marked
`method`. Copied checklists are unchecked and each block gets a fresh ID.
The new entry records its source revision. See
[ADR 0335](../docs/adr/0335-a-notebook-entry-is-an-entity-and-its-requests-track-each-sample.md).

### Lists of rows

A list's items can be rows of typed fields (ADR 0137), such as a
complex's components, a mixture's ingredients or a sample's additions.
Each row's fields are fields as a type's are, with a `label`,
`description`, `required` and `default`, but no flags, lists or states.
A JSON cell can declare a `schema` for its value. A row's fields can't be named `entity`, `position`, `id` or `pk`.

```yaml partial
additions:
  type: list
  items:
    type: row
    fields:
      material: { type: ref, to: [Protein, acme/dna.DNASequence], required: true }
      amount: { type: quantity, unit: ug, min: 0 }
      kind: { type: enum, values: [buffer, protein, dna], required: true }
    by: kind
    roles:
      protein: { min: 1, to: { material: Protein } }
      dna: { max: 1, to: { material: acme/dna.DNASequence } }
```

`by` names the row's required enum or string field holding each row's role,
and `roles` says, per role, how many rows take it (`min`, `max`; `max: 0`
forbids it) and what each of the row's references may refer to in that
role, among the types the field names. An enum's values that `roles`
doesn't name take any count. A string's roles, if it has any, are every role
a row may have: a row with another is refused, saying which it may have
([ADR 0164](../docs/adr/0164-a-subtype-says-which-roles-its-rows-take.md)). A record that doesn't fit is
refused when it's saved, each problem pointing at its row and field
(`#/values/components/1/part`). Anything subtler than a role's count and
types is a rule's. `identity` names the row fields that tell two rows
apart when the list is part of its type's identity (see Identities).

`row_id` names a row's optional string field that holds its stable ID, as an
experiment's observations have:

```yaml partial
observations:
  type: list
  items:
    type: row
    row_id: observation_id
    fields:
      observed_at: { type: datetime, required: true }
      note: { type: text, required: true }
      observation_id: { type: string, max_length: 36 }
```

Iki gives a new row a UUID there, and keeps each row's ID through edits. An
edit keeps a row by sending its ID, and adds one by leaving it out. An edit
naming an ID the record's rows don't have, or one twice, is refused. A client
that sends the list without IDs keeps them if the rows are unchanged, or if
each matches one current row by its other fields. Rows it can't tell apart
need their IDs. The field can't be required or have a default, and holds at
least 36 characters (`row-id-field`).

A list of rows is stored in its own table, a row per row and a column per
row field, each with its foreign key and checks. Its value is a list of
objects, one per row, always with every field (`null` where it's empty);
it changes as a whole. Its history keeps the rows as JSON, a lock freezes
them, and its references are the graph's edges (`components.part`).
Search takes `has` with an object of row fields, which one row must all
match: `{field: components, op: has, value: {part: PRT-000001, role:
heavy}}`, or `components.part:PRT-000001 components.role:heavy` in the
web app's search box.

**A subtype refines an inherited list's roles** (ADR 0164): `refines` names
a list of rows an ancestor declares and gives the roles the subtype's rows
take, all they may have, each no wider than its parent's (a role its `by`
field takes, a count within its parent's, types among those its parent
refers to, given again: `refines-wider`), and none its parent's rows must
have left out (`refines-drops-role`). So one list, declared once, serves every
subtype: each saves, checks and shows its own roles, and search and the
graph read the one table.

```yaml partial
extends: iki/core.Complex
refines:
  components:
    roles:
      heavy: { label: Heavy chain, min: 1, max: 1, to: { part: iki/protein.Protein } }
      light: { label: Light chain, max: 1, to: { part: iki/protein.Protein } }
```

**A subtype adds cells to the rows it inherits** (ADR 0325). Beside `roles`, a
refinement of a list of rows takes `fields`, cells its rows add, declared as a
row's are but never a reference, a file or a person (`refines-cell-reference`)
nor a cell its parent's rows have (`refines-cell-redeclared`); `identity`, cells
its rows' identity reads besides its parent's (`refines-identity-repeated`,
`refines-identity-not-identity` for a list outside an identity); and `cells`,
an inherited cell narrowed as `refines` narrows a field (`refines-unknown-cell`,
`refines-wider`), where `default: null` leaves its rows without a default.

```yaml partial
extends: iki/core.Complex
roles: { atom_loss: components.loss_formula }
refines:
  components:
    roles:
      carrier: { min: 1, max: 1, to: { part: iki/protein.Protein } }
      attachment: { min: 1, to: { part: iki/small_molecule.Compound } }
    fields:
      site: { type: string, max_length: 200 }
      loss_formula: { type: string, format: atom_loss_formula, max_length: 200 }
    identity: [role, site, loss_formula]
    cells:
      copies: { default: null }
```

An added cell is in a table of the subtype's own, a row at each of its rows'
positions, so the part stays in the declaring type's table and one search finds
every complex a molecule is in; a record's rows are read, written, kept in
history, exported and shown to analysts whole. A row search matches added cells
in the same row. An identity reads the cells of its record's own type, under the
declaring type's name, so a subtype that adds identity cells registers entries
of its own.

A deploy refuses a build whose type's identity reads other fields or cells than
the deployed one's while the type has registry entries. A migration of its
plugin recomputes them with `iki.RecomputeIdentities("<type>")`, after the
migration's schema changes; two entries the new identity makes one stop it,
for a registrar to reconcile.

**A subtype refines an inherited reference** (ADR 0235): `refines` with `to` names
a reference an ancestor declares, or a list of references, and gives the types its
records' may refer to, each with its subtypes. Each is one of the types its parent's
refers to, or a subtype of one (`refines-wider`; `refines-not-a-reference`). Saving
checks a record's references by its own type, forms offer only those types, and its
rules and guards read what they have. The column, its search and its graph edges stay
the declaring type's.

```yaml partial
extends: iki/requests.Deliverable
refines:
  request: { to: AnalyticalRequest } # so a rule can read record.request.analyses
```

**Complexes** are `iki/core.Complex`'s
([ADR 0161](../docs/adr/0161-a-complex-is-its-parts-and-their-copies.md)),
abstract, which every complex type extends: an antibody, a protein complex,
or a lab's own. Its `components`
are rows of a `part` (any registry entry), its `copies` and its `role` (a
string), and its identity is its parts and their copies, whatever their
roles or order, so one molecule is one entry whichever type registered it.
Each part is given once, with its copies. Its `bonds`, a registry fact, are
rows of a bond (`disulfide`, `isopeptide`, `thioether` or `other`) between a
residue of one copy of a part and one of another (`part`, `copy`, `residue`,
`partner`, `partner_copy`, `partner_residue`, each from 1), checked against
the parts' sequences: a disulfide's two residues are cysteines, and no
residue is in two bonds. Its formula, average and monoisotopic masses and
chain count are derived from its parts and copies, each cysteine's thiol
free (the complex plugin computes them for every type).

String formats, checked by the database too: `dna_sequence`,
`rna_sequence`, `protein_sequence` (IUPAC codes, either case), `helm`,
`email`, `uri`, `hostname` (a DNS name in lower case, such as
`lims.example.org`) and `ucum` (a UCUM unit, such as `ug/mL`, checked against
UCUM's table). `helm` is HELM 2, the Pistoia Alliance's notation for
macromolecules (version 2.04 of its specification), such as
`RNA1{[dR](A)[sP].[dR](C)}$$$$V2.0`: the database checks its shape, Iki
reads the rest with iki-wasm, as browsers do, and says what's wrong and at
which character. An identity reads it in its canonical form ([ADR
0144](../docs/adr/0144-canonical-helm-is-an-identity.md)): monomer IDs in
brackets only when they're longer than one character, repeats of a fixed
count written out, the members of a list in order, without annotations, the
polymers in order and numbered from 1, and the connections in order, each
from its lesser end. HELM 1 is read too, as HELM 2. A `pattern` must work in both Python and PostgreSQL, so it can't use
lookarounds, named groups, backreferences, inline flags or possessive
quantifiers. Its `pattern_help` says what it asks for in words, finishing
"Use …" (`lower-case letters, digits and underscores, such as chain_a`), and
is said instead of the pattern when a value doesn't match, as HTML's `title`
is for an input's `pattern`: people entering a value read it, and few read a
regular expression.

Field names are lower case with single underscores. Names every entity
already has (`id`, `hrid`, `type`, `project`, `created_at`, `revision`,
`archived_at` and the like), names ending in `_ptr`, Python keywords,
Django model methods, and `models`, `datetime` and `checks`, which a
plugin's generated models use, are reserved.

## Tables

`iki plugin build` compiles a plugin into a Django app with these tables
(see [ADR 0033](../docs/adr/0033-plugin-codegen-and-migrations.md)). Every
name must fit PostgreSQL's 63 characters. Each starts with the plugin's
label, `namespace__name`, so a table says whose it is.

| Table                                             | Holds                                                     |
| ------------------------------------------------- | --------------------------------------------------------- |
| `iki__protein_protein`                            | `iki/protein.Protein`'s own fields, keyed by `entity_id`  |
| `iki__protein_protein__history`                   | Its values at each revision, removed fields included      |
| `iki__protein_proteinstructure__chains`           | A list of references or files: one row per item, in order |
| `acme__protein_bispecific__components`            | A list of rows: one row per row, a column per row field   |
| `acme__prediction__iki__protein_proteinstructure` | The fields `acme/prediction` adds to that type            |

Other lists are arrays. PostgreSQL checks every rule it can (formats,
patterns, enums, bounds, lengths, list sizes) with CHECK constraints, so bad
data is refused however it is written. History tables are append-only, for
every role.

At deploy time, `iki-server sync_plugins` creates each prefix's HRID
sequence, comments every table and column from the manifests, and builds a
read-only view per type in the `iki_views` schema, such as
`iki_views.iki__protein_protein`. Each view joins the type's fields, its parents'
and those other plugins add. Plugins installed together can't share an HRID
prefix, a table, or a field they add to the same type.

### HRID prefixes

A type's `hrid.prefix` is a default. All the types in a deployment share one
space of prefixes, so two plugins that don't know each other can choose the
same one. When they do, the deployment's lockfile settles it by giving one of
them another prefix (`hrids`, [below](#a-deployments-lockfile)). Neither
plugin has to change. The build's refusal names both types and gives the
override to add:

```text
error: iki/reagents.Buffer and acme/assays.Buffer both use the HRID prefix BUF.
Give one of them its own prefix in the deployment's `plugins.lock.yaml`:
`hrids: { acme/assays.Buffer: ABUF }`.
```

A type keeps one prefix for as long as it has records, because HRIDs are
printed on labels and tubes. The deploy refuses to give a type another prefix
while it has records under its old one, whether the change comes from the
lockfile or from a new version of its plugin. The refusal names the type, the
old prefix and one of its HRIDs.

Iki lists the prefixes it uses in
[`reserved_hrid_prefixes.json`](src/iki_spec/reserved_hrid_prefixes.json):

- `core`: the prefixes of core's types and of the records the server numbers
  itself (`RUN`, `BAT`, `WF`, `SETUP`). They are Iki's alone. A plugin that
  takes one gets `duplicate-hrid-prefix`, and a deployment can't give a core
  type another prefix.
- `plugins`: the prefixes Iki's own plugins use.
- `planned`: prefixes reserved for first-party types on the roadmap.

A lab's plugin that takes a prefix from `plugins` or `planned` gets the
warning `reserved-hrid-prefix`. Once a deployment installs both, one of them
needs an override, so it's better to choose another prefix before the type
has records. `make first-party` writes the file. A test fails while it is out
of date.

## Migrations

`iki plugin makemigrations` makes a plugin's migrations from its manifests,
with Iki's rules for history
([ADR 0033](../docs/adr/0033-plugin-codegen-and-migrations.md)). They're
committed with the manifests, reviewed in the plugin's pull request, and
never change once a deployment has applied them. So they're written in a
vocabulary Iki keeps working across its own releases and Django's
([ADR 0296](../docs/adr/0296-plugin-migrations-use-ikis-operations-and-depend-on-release-anchors.md)):

```python
from iki_server.plugins import operations as iki


class Migration(iki.Migration):
    dependencies = [
        ("acme__lab", "0001_initial"),
    ]

    operations = [
        iki.AddField(
            model_name="sample",
            name="notes",
            field=iki.TextField(null=True),
        ),
    ]
```

A plugin migration imports `iki_server.plugins.operations` and nothing
else of Iki's or Django's. It may import Python's standard library, for a
backfill's own code. The module's names are:

| What                 | Names                                                                                                                                                                                                                                                                                                                        |
| -------------------- | ---------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| The migration        | `iki.Migration`                                                                                                                                                                                                                                                                                                              |
| Tables and columns   | `iki.CreateModel`, `iki.DeleteModel`, `iki.RenameModel`, `iki.AlterModelTable`, `iki.AddField`, `iki.RemoveField`, `iki.AlterField`, `iki.RenameField`                                                                                                                                                                       |
| Indexes, constraints | `iki.AddIndex`, `iki.RemoveIndex`, `iki.RenameIndex`, `iki.AddConstraint`, `iki.RemoveConstraint`, `iki.GinIndex`, `iki.CheckConstraint`                                                                                                                                                                                     |
| History              | `iki.AppendOnly`, `iki.ConvertUnit`, `iki.RewriteHistoryUnit`, `iki.RecordRename`, `iki.RenameEntityType`, `iki.RecomputeIdentities`, `iki.SyncStates`, `iki.RetireStateField`, `iki.RenameStateField`                                                                                                                       |
| Stored values        | `iki.MigrateValues` and declared `iki.RunSQL`                                                                                                                                                                                                                                                                                |
| Fields               | `iki.TextField`, `iki.CharField`, `iki.BigIntegerField`, `iki.PositiveIntegerField`, `iki.FloatField`, `iki.BooleanField`, `iki.DateField`, `iki.DateTimeField`, `iki.UUIDField`, `iki.JSONField`, `iki.ForeignKey`, `iki.OneToOneField`, `iki.ArrayField`, `iki.CompositePrimaryKey`, `iki.QuantityField`, `iki.StateField` |
| Conditions           | `iki.Q`, `iki.Length`, `iki.Left`, `iki.GreaterThanOrEqual`, `iki.LessThanOrEqual`, `iki.SearchVector`, `iki.IsPlainList`, `iki.AllMatch`, `iki.NoneMatch`, `iki.AllLengthsBetween`, `iki.AllBetweenInt`, `iki.AllBetweenFloat`                                                                                              |
| Constants            | `iki.PROTECT`, `iki.CASCADE`, and the core models plugin tables refer to: `iki.ENTITY`, `iki.FILE`, `iki.USER`                                                                                                                                                                                                               |

Each takes Iki's arguments, which stay as they are when Django changes. Most
read like Django's. `iki.CreateModel` takes `table`, `indexes` and `constraints`,
and `iki.Q` takes `negated` and `connector`. Use `iki.MigrateValues` for ordinary
record backfills. It gives each changed record a revision and an audit event.
[`MigrateValues`](#backfilling-values)

### Keep schema and data changes in separate migrations

The recovery standby runs the schema migrations from the deployment build.
The source runs the data migrations, and PostgreSQL replicates their changes
to the standby. `iki plugin validate` and `iki plugin makemigrations` check each
migration, including dependencies you supply.

Put renames, type changes, constraint changes and drops in schema migrations.
Put backfills and other row changes in data migrations. A column default or
SQL `USING` expression that changes existing rows must have the same result on
the source and standby. To fill a column with the current time, generated UUIDs,
random values or session-dependent values, add a nullable column, fill its
values in a data migration, then add the final constraints in another schema
migration.

If a migration needs raw SQL, use `iki.RunSQL` with literal forward and reverse
statements and `hints={"iki_migration_kind": "schema"}` or
`hints={"iki_migration_kind": "data"}`. Use the effect that applies in both
directions. Django's `RunPython` is a data operation used by core migrations.
Plugin backfills use `iki.MigrateValues` through Iki's migration API.
[`migration_api.json`](src/iki_spec/migration_api.json),
[ADR 0377](../docs/adr/0377-recovery-administrators-own-the-database-standby.md).

### Release anchors

A plugin migration depends on Iki's own migrations only through a release
anchor: one migration per minor release in the app `iki_anchors`, which
comes after the last of each of Iki's migrations in that release. Iki never
removes, renames or squashes an anchor. `iki plugin makemigrations` writes
a dependency on the anchor of the oldest release the plugin's `iki:`
admits, so a migration made with a newer Iki still runs on the older
releases the plugin works with. It refuses a migration that needs a model
of Iki's the anchor's release hasn't got, naming the release that adds it.
Each anchor also says whether its release starts an LTS line, so the
upgrade preflight knows which releases upgrade directly from one line to
the next ([ADR 0394](../docs/adr/0394-an-lts-line-lasts-24-months-and-upgrades-to-the-next.md)).

The minor release's anchor gains `released_on` on publication. This ISO
date fixes the API contract and dates its deprecation notices.

| Release | LTS line | Anchor (`iki_anchors`) | After                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                            |
| ------- | -------- | ---------------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------ |
| 0.1     | no       | `0001_iki_0_1`         | iki__core `0019_remove_view_iki__core_view__viewers__item_values_and_more`, iki_accounts `0014_user_scim_token`, iki_amounts `0006_project_calendar`, iki_audit `0010_activity_batches`, iki_bundles `0020_background_work`, iki_core `0017_worker_paused_at`, iki_entities `0072_order_existing_entries`, iki_files `0018_collection_worker_names`, iki_graph `0004_used_edges`, iki_notifications `0005_alter_notification_kind_and_more`, iki_oauth `0007_token_family`, iki_org `0012_regulated_projects`, iki_plugins `0010_append_only`, iki_reviews `0004_review_imports`, iki_runs `0075_worker_federation_created_by`, iki_scim `0003_token_approval`, iki_searches `0002_searches_of_every_project`, iki_setup `0011_project_calendar`, iki_signatures `0010_keys_kept`, iki_spreadsheets `0007_background_work`, iki_storage `0007_receipt_and_movement_privacy`, iki_tasks `0002_long_tasks`, iki_webhooks `0006_pending_deliveries` |

A patch release adds nothing plugins depend on, so its migrations come
after its minor release's anchor.

### What's checked

`iki plugin validate`, `iki plugin build` and `iki deploy build` read each
file in `migrations/` without running it, and refuse:

- an import of anything but `iki_server.plugins.operations` and the
  standard library (`migration-import`), with the name of Iki's wrapper for
  each name it uses: "`django.db.models.CheckConstraint` is
  `iki.CheckConstraint`";
- a name the module doesn't offer (`migration-unknown-name`);
- a `Migration` that isn't `iki.Migration`, dependencies that aren't
  `(app, migration)` pairs of strings, a dependency on a migration
  `migrations/` hasn't got, and a first migration with no anchor
  (`migration-shape`);
- a dependency on one of Iki's migrations that isn't an anchor
  (`migration-core-dependency`), naming the anchor to use;
- an anchor this Iki hasn't got (`migration-newer-iki`): the migration was
  made with a newer Iki;
- an anchor or a name from a release after the oldest `iki:` admits
  (`migration-iki-range`): "It depends on Iki 0.2's anchor, and `iki:`
  (>=0.1) admits 0.1.0".

### Backfilling values

To fill in or change stored values, make an empty migration with
`iki plugin makemigrations --empty --name fill_notes` and give it an
`iki.MigrateValues`. Its function reads one record's row and returns the
columns to set (an empty mapping skips the row). Each changed record gets a
revision with the migration's reason, and an audit event:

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
            migration="0003_fill_notes",
            reason="Copy the sample label into the notes.",
        ),
    ]
```

A `backwards` function restores values when the migration is reversed;
without one, the migration is one-way. [`iki plugin test --upgrade-from`](../cli/README.md#iki-plugin-test)
checks what it did to existing records.

## Units

Quantities use [UCUM](https://ucum.org) codes, the units standard of lab
systems, HL7 and FHIR. They are case-sensitive: `mg` is a milligram, `Mg` a
megagram. Some codes people expect are spelled differently:

| You might write | UCUM                          |
| --------------- | ----------------------------- |
| `Da`, `kDa`     | `u`, `ku` (or `g/mol`)        |
| `°C`            | `Cel`                         |
| `µg`            | `ug`                          |
| `mM`, `nM`      | `mmol/L`, `nmol/L`            |
| `hr`            | `h`                           |
| `IU`, `ppm`     | `[IU]`, `[ppm]`               |
| `bp`            | `{bp}` (a counted annotation) |

The validator suggests these. Special units (`Cel`, `[degF]`, `[pH]`,
decibels) can't be multiplied, divided or raised to a power; use `K` for
temperature differences and rates.

Iki reads the official UCUM table (version 2.2), which ships unmodified in
[`src/iki_spec/units/`](src/iki_spec/units/) under the
[UCUM License](src/iki_spec/units/UCUM-LICENSE.md). The parser and
converter are Iki's own (Apache-2.0).

## Settings

```yaml partial
settings:
  ncbi_email: { type: string, format: email, required: true, description: "…" }
  batch_size: { type: int, min: 1, default: 100 }
```

Settings take `string`, `text`, `int`, `float`, `bool`, `enum` and `list`
(of those), with the same options as fields. A setting is either `required`
or has a `default`. Each deployment sets the values in its config
repository; check them with `iki plugin validate --settings FILE`. Settings
aren't secret, so names that look like secrets (`api_key`, `password`,
`token`) get a warning: declare secrets on the actions that use them.

## Actions

An action is something a plugin does to entities: compute their properties,
create new entities from them, or import entities from elsewhere. Each run
records what it read, what it wrote, and the code and machine it ran on.

```yaml
apiVersion: iki/v1
kind: Action
name: predict_structure_with_alphafold
inputs: # leave out for actions that import or fetch
  protein: { type: iki/protein.Protein, schema_version: ">=2" } # cardinality: one (default) or many
  # include: [encoded_by] # references whose entities the run reads too (ADR 0105)
  # reads: [sequence, name] # only these fields of its entities, and their roles' (ADR 0284)
  # ranking: { type: ServedProject, cardinality: many, from_project: true } # not chosen
params:
  model_preset: { type: enum, values: [monomer, multimer], default: monomer }
effects: # what a run may write; anything else is refused
  creates: [{ type: iki/protein.ProteinStructure, cardinality: many, derived_from: [protein] }]
  updates: {} # by input, as its output's are: { protein: { fields: [molecular_weight] } }
  # holds: { tubes: { from: source } } # holds an input's entities as the source is held (ADR 0321)
runs_on: { tier: vm, environment: alphafold-gpu, lifecycle: ephemeral, resources: { memory: 96Gi } }
command: [python, /app/run.py] # a list of arguments, no shell; ./path is a file in the plugin
deterministic: true # the same inputs give the same results, so runs can be reused
checkpointable: true # saves progress in $IKI_CHECKPOINT_DIR and resumes
batchable: 1 # more than 1 packs up to that many runs of a batch into one job (one input only)
artifacts: { keep: ["msas/**", ranking_debug.json], retention: 365d }
network: [] # hosts a run may reach; none by default
software: [{ name: AlphaFold, version: 2.3.2 }] # what its runs make entities with (ADR 0106)
metrics: # numbers its runs report under `metrics`, which workflow conditions read
  mean_plddt: { label: Mean pLDDT, description: "The model's confidence, from 0 to 100." }
secrets: [] # e.g. [LIMS_TOKEN, { name: NCBI_API_KEY, required: false, description: ... }]
requires_settings: [] # e.g. [ncbi_email]: unset, the action can't run (ADR 0169)
timeout: 8h # 1h by default, at most 7d
retries: { max: 2, on: [worker_lost, interrupted] }
```

An action that several tools could do names the one it uses:
`predict_structure_with_alphafold` and `predict_structure_with_immunebuilder`,
never a `predict_structure` whose model goes unnamed. Each tool has its own
inputs, params, environment, tier and licence terms, so each is its own action:
an admin can allow one and not another, and the action a structure's run used
says what made it. A choice among one tool's own models, as `model_preset` is,
is a param.

The tiers are `self_hosted` (machines a compute admin registered for a team,
such as an instrument's PC or a licensed workstation, matched to runs by their
labels), `backend` (Iki's isolated worker pods), `container` (the plugin's
image on Kubernetes) and `vm`. On the
container and vm tiers, `lifecycle` says what machine a run needs: `ephemeral`
(the default), a fresh one that runs nothing else, or `persistent`, one that
runs one job after another and is kept warm, for quick actions that run often.
A persistent machine starts each run clean, but other projects' runs have run
on it. The validator checks that:

- inputs, created types and updated fields exist, and the fields aren't
  removed or `immutable`; updates reach inherited fields and fields this
  plugin adds to the type
- each input under `effects.updates` declares the fields it may replace or
  recompute in `fields` and the lists it only adds to in `appends`. Give at
  least one of the two. For example, `plate: { fields: [preview], appends: [assignments] }`
  lets a run reset a preview and add assignments. Only `type: list` fields
  qualify (`appends-not-list`), and the same field cannot appear in both
  (`updates-overlap`). Return the full list, preserving each saved item
  unchanged and in order. Iki checks against the current list when it
  commits the output and refuses the whole output if an item is lost,
  changed or reordered. Use `require_unchanged: true` when the result
  depends on the revision read. Regulated replacements need a reason at
  launch for a saved value. An addition still needs one if the record was
  reopened or a pending signature would lapse (ADR 0392).
- every `derived_from` and `updates` names an input
- an input `derived_from` another names an input of one entity, not itself, that isn't
  made from another (`derived-from-input`), and `effects.holds` holds only an input
  made from its `from`, of a type with `holds:` (`holds-from-not-derived`,
  `holds-not-holdable`)
- an input's `schema_version` (`>=2`, `>=2,<4`, spaces allowed) admits its type's
  `schema_version`, as a dependency's `types:` constraint does (`input-schema-unsatisfied`)
- an input's `include` names references of its type, its own or a parent's,
  and its `reads` names fields of it (`reads-unknown-field`)
- a create's `match_on` is a unique field of the type, its own, a parent's,
  or one this plugin's extension adds, and its `on_match` has a `match_on`
- params follow the rules for settings, and also take `date`, `quantity`
  and `file` (one file, such as one to import, with `media_types` and
  `max_size`; never a default, and never a reference, which is an input)
- the environment is one of this plugin's and runs on the action's tier
- self-hosted actions declare no `secrets` or `network`, since Iki can't keep
  the deployment's secrets from, or limit, a machine its team looks after
- only the self-hosted, container and vm tiers ask for GPUs
- files the command names with `./` are in the plugin, and aren't symbolic links

An action can declare named `checks`, with a CEL `check`, an optional `when`,
a text `message` and the `param` that the error belongs to. The server checks
each launch before it queues a run or reuses results, including each member of
a batch. An optional input is an empty list when absent, and each item has
`id`, `hrid` and the input's readable `values` at its pinned revision. For
example, `inputs.measurement[0].values.state` reads the first selected
measurement's state. `params` has the validated values and defaults, with
null for absent params. A `message` may use CEL between double braces.

An input made from another's entity says so with `derived_from`: `{ input, edges,
depth }`, the input of one entity it was made from, the lineage edges that count
(`aliquot`, `transfer`, `used`, `run`, `reference` or `file`; all of them when left out)
and how many steps on, at most 10, the default. Iki checks each entity given there
when the run is launched, walking the project's lineage as the person launching it reads
it, and refuses one that wasn't made from it, naming it. Each such entity's
`derived_from` in the run's input is then the source's ID. An action that extends a
hold to what was made from a held record declares it, as Inventory's
`hold_withdrawn` does:

```yaml partial
inputs:
  source: { type: Container, label: Withdrawn container }
  tubes:
    type: Container
    cardinality: many
    derived_from: { input: source, edges: [aliquot, transfer] }
effects:
  holds:
    tubes: { from: source } # each lifted as the source's hold is
```

Its output's `holds` lists only the entities to hold. Each hold is the run's person's,
and its agent's where one asked for it, held as the one `set_by` role they hold in the
project or none, never as the source's; Iki writes its reason, "Held because TUB-000123
is on hold (QA: its reason)", with the launcher's reason after it; and it's lifted as the
source's hold is at the revision the run read, so a QA hold's are lifted by QA.

A run's input carries references as IDs. An input can `include` some of its
type's references, or lists of them, and the run reads the entities they name
too, under each input entity's `included`, by reference: a structure's
`chains`, or a list of rows' references, each row's in the rows' order, such
as a complex's `components.part` (ADR 0161). Like the inputs,
they're pinned when the run is launched, at the revisions they have then, and
the run keeps them. Whoever launches it must be able to read them, and they
must be in its project, which the launch can add them to as it does inputs.
They count in what makes two runs identical, so a change to one runs it again.
Only the input's own references are included, not theirs.

An input that `reads` some fields gets only those of each entity it's given
(ADR 0284), with the fields its roles name (its material, residues and
formula) and the references it includes: a search of 100,000 compounds by
their SMILES reads `[smiles]`, not every Molfile. Without `reads`, it gets
every field. References and files in fields it doesn't read aren't sent, and
its project needn't be able to read them.

An input `from_project` isn't chosen by whoever launches the run, a trigger
or a workflow's step: each run is given every record of its type its
project owns and hasn't archived, at their current revisions, oldest first,
such as a core's ranking of the projects it serves, kept as its records
(ADR 0232). It takes many (`from-project-one`); a launch naming any for it is
refused, as are more than it takes (its `max`, and never more than 1,000),
and with none there, an input that isn't optional can't start. A workflow's
step doesn't name it (`workflow-input-from-project`).

A run keeps as artifacts the files in its output directory (`$IKI_OUT_DIR`)
that one of the `artifacts.keep` patterns matches, whether the command
succeeded or not, for people to download from the run's page. Patterns match
a path relative to that directory one segment at a time: `*` and `?` within
a segment, `[...]` a set of characters, and a `**` segment any number of
segments. Each attempt keeps at most 1,000. They're deleted once
`retention` is over (the deployment's default if it's left out, 90 days
unless it says otherwise, and never less than its minimum). Batchable
actions can't keep artifacts.

A run gets the secrets its action declares under `secrets` as environment
variables, and no others. Each deployment keeps them in its own secret
manager, for this plugin alone (`iki__dna.NCBI_API_KEY` is the `iki/dna` plugin's), so a
secret is never another plugin's even under the same name. Their values are
never in `input.json`, and `***` stands for them in the log. A required secret
the deployment hasn't set keeps the action from running, and says so; give
optional ones (`required: false`) a `description` that tells administrators
what they're for and where to get one.

A run gets all its plugin's settings. A setting declares `required: true`,
`required: false`, or a `default`. Deployments can leave a setting unset
when it is declared `required: false` without a default. An action that needs it
names it under `requires_settings`. Until the deployment sets it, the action
isn't offered: people see why before they launch it, and a launch is refused,
instead of a worker taking the run only for it to fail. `iki deploy build`
and `iki plugin validate --settings` warn which actions a deployment's
settings leave unable to run (`setting-needed`).

A run reaches the network only if its action names the hosts under
`network` (`*.example.com` covers subdomains, not example.com itself), and
only over HTTPS on port 443, through the deployment's egress proxy. The
command finds the proxy, with its attempt's credentials, in `HTTPS_PROXY`,
which Python's `urllib`, `requests`, `httpx` and `curl` use as they are.
Hosts it doesn't name, plain HTTP and private addresses are refused, and the
run's page lists each host an attempt reached or was refused. On a deployment
without the proxy, such actions can't run.

When the host differs between deployments, as a LIMS's does, name a setting
instead: `network: ["{settings.lims_host}"]`, where `lims_host` is a string
setting with `format: hostname`. A deployment's build fills in the host it
sets, so the manifest the server reads, and what the run's page shows, names
the real host; a setting left unset reaches nothing.

### Outside APIs

A model or service behind a company's API, such as a hosted structure
predictor or a language model, is an **outside API**
([ADR 0130](../docs/adr/0130-outside-apis-are-approved-per-project-and-called-through-the-proxy.md)).
The plugin declares it under `apis`, and each action that calls it says what
of a run it sends:

```yaml partial
# plugin.yaml
apis:
  foldcloud:
    label: FoldCloud
    host: "{settings.fold_api_host}" # or a host name
    purpose: Predicts protein structures from their sequences.
    credential: { secret: FOLDCLOUD_API_KEY } # Authorization: Bearer <key>
    reports:
      model: /model # JSON pointers in the answer, or header:<name>
      version: header:x-model-version
      parameters: [/model, /num_recycles] # JSON pointers in the request
      usage: { gpu_seconds: /usage/gpu_seconds }
    jobs: # for APIs that take a job, then answer polls
      poll: /v1/predictions/{id}
      status: /status
      done: [succeeded]
      failed: [failed, canceled]
      cancel: /v1/predictions/{id}/cancel
      every: 30s
      timeout: 1d
      webhook: { signature: standard-webhooks, secret: FOLDCLOUD_WEBHOOK_SECRET }

# actions/predict_structure.yaml
apis:
  foldcloud:
    sends: { inputs: { protein: [sequence] }, params: [model, num_recycles] }
```

An Org Admin approves each API for each project, in Admin → Outside APIs,
and people agree to what's sent before launching; agents' runs wait for
their person to. The command calls the API at its address,
`IKI_API_FOLDCLOUD_URL`, through the egress proxy, **without a key**: the
proxy adds the organization's from the run secrets, and records each call
with the model, version and parameters the API reported and hashes of what
went each way. A deployment prices calls with an `ApiPrice` in its compute
config, and they count toward its costs and budgets.

An API with `jobs` lets a command submit, then park: its output is
`{"park": {"api": "foldcloud", "job": "<the API's job ID>", "state": {...}}}`.
The run waits, holding no worker, while Iki polls the job, or the API calls
back (`IKI_API_FOLDCLOUD_CALLBACK_URL`, signed). Once the job's done, the
command runs again with `resume` in its input: the job, its `state` and the
API's last answer. The [hosted-model author example](../examples/plugins/hosted_models/README.md)
exercises this contract against a fictional provider.

Runs whose machine went away (`worker_lost`, `interrupted`) are retried twice
by default. Actions that reach the network aren't retried unless they say so,
since a retry could repeat what they did elsewhere, such as placing an order.

## Environments

An environment is what a plugin's actions need, wherever they run. Each
deployment binds it to compute templates of its own.

```yaml
apiVersion: iki/v1
kind: Environment
name: alphafold-gpu # kebab-case
tiers: [vm, container]
resources: { cpu: 8, memory: 64Gi, gpu: { count: 1, min_memory: 40Gi }, scratch_disk: 200Gi }
image: ghcr.io/acme/alphafold@sha256:aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa # example digest
volumes:
  af-db:
    size: 3Ti
    access: read_only_many # or read_write_once
    performance: high_iops # standard, high_iops or high_throughput
    populated_by: setup
    mount: /data/af
setup: { script: setup/download_dbs.sh, timeout: 12h, requires_approval: true }
```

An environment on the self-hosted tier names the `labels` a machine needs
to run it, such as `labels: [chromeleon]` for the software its actions
drive. A self-hosted run goes only to a machine with every label it needs
(ADR 0112). Name what the machine must have, not where it is: each
deployment adds its own labels in its binding.

The backend tier builds a Python or conda environment from a lockfile in the
plugin; the self-hosted tier does too, or runs the image with Docker or Podman:

```yaml partial
python: { version: "3.12", requirements: requirements.txt }
# or
conda: { lockfile: conda.lock }
```

Everything an environment installs is pinned, so a run can be reproduced
exactly: images by digest, every Python package with `==` and its
`--hash=sha256:` (as `uv pip compile --generate-hashes` writes them), and
conda packages with their hashes, in an explicit lockfile (one platform) or
in conda-lock's own (`conda-lock lock`), which locks each of several
platforms, so workers on `linux-64` and `linux-aarch64` build the same
environment for their own ([ADR 0208](../docs/adr/0208-whole-plasmid-sequencing-is-checked-against-the-plasmids-own-sequence.md)).
micromamba takes a conda-lock file by its name, so it ends in `-lock.yml`
(`conda-lock-name`), and every package in it has its URL and SHA-256. Requirements can't
include other files or editable packages. Volumes mount on the container and
vm tiers only, at absolute paths that don't overlap.

Readers that every plugin would otherwise write for itself come in Iki's plugin
runtime, `iki_runtime` ([ADR 0288](../docs/adr/0288-plugins-share-readers-from-the-runtime-each-release-ships.md)):
`iki_runtime.text` opens a file decompressed by its first bytes (gzip and BGZF,
bzip2, xz), `iki_runtime.fastq` reads FASTQ, wrapped or not, and `iki_runtime.airr`
reads AIRR rearrangements and a row's locus, and `iki_runtime.helm` reads HELM with
iki-wasm, as Iki reads it, into its canonical reading. An environment Iki builds declares
it, and gets the copy its Iki release ships, which isn't listed in the requirements file:

```yaml partial
python: { version: "3.12", requirements: requirements.txt, iki_runtime: true }
# or, into the conda environment's Python
conda: { lockfile: conda/tools-lock.yml, iki_runtime: true }
# with its HELM reader, and wasmtime==51.0.0 pinned in the requirements
python: { version: "3.12", requirements: requirements.txt, iki_runtime: { helm: true } }
```

The wheel's SHA-256 is part of the environment's build, so an Iki upgrade that changes
it rebuilds the environment, and a worker installs no other bytes. A script that imports
`iki_runtime`, or imports a module beside it that does, in an environment that doesn't
declare it is refused (`runtime-not-installed`), and so is one that imports
`iki_runtime.helm` where it isn't `{ helm: true }`. With its HELM reader, iki-wasm's
module goes into the environment at `share/iki-runtime/iki_wasm.wasm`, compiled there
for its machine, and its SHA-256 is part of the build too; the requirements pin
wasmtime, which runs it (`helm-needs-wasmtime`). An image installs it from PyPI at its
Iki's version (`pip install iki-plugin-runtime==0.4.0`), and so does the Python that
`iki plugin test` runs a plugin's commands with; an image that reads HELM puts iki-wasm's
module of its Iki's release (attached to each GitHub release as `iki_wasm.wasm`, with its
SHA-256 and a Sigstore bundle, and carried by iki-spec) at that place under its Python's
prefix or names it in `$IKI_RUNTIME_WASM`.

An environment with a container or VM tier can set `customer_image_required: true` in
place of `image`. The deployment supplies the digest for those tiers in an
[`EnvironmentImageBinding`](#a-deployments-compute). The backend and self-hosted
tiers can still use their manifest's Python or conda environment.

## Workflows

A workflow runs several actions as one (ADR 0079). Each step names its
action: the plugin's own by name (`translate`), or a dependency's in full
(`iki/protein.translate`), as types are named. The dependency must be listed
under `dependencies`; `{}` is enough when the workflow uses none of its types
([ADR 0298](../docs/adr/0298-a-plugin-can-run-its-dependencies-actions.md)).
The [translation workflow example](../examples/plugins/protein_translation)
runs Protein's own `translate` and `compute_properties`, declaring no action
of its own. The [storage labels workflow](../examples/plugins/storage_labels/workflows/store_sample.yaml)
runs two local actions on the same sample.

A dependency's action runs as its own plugin declares it: in its environment
and on its tier, with its plugin's settings, secrets, hosts and outside APIs,
and changing only what it declares it changes. The run records that plugin's
version. The workflow decides only when the action runs, on which entities and
with which values of its params. The step's run is the person's who started the
workflow, in its project, as any step's is. The build checks the step against
the dependency's action as it checks a local one. A name in another plugin that
isn't a declared dependency is refused (`undeclared-dependency`), and so is one
without its namespace (`unqualified-reference`).

A step can take its inputs from the workflow (`$inputs.<name>`), from records
an earlier step created (`$steps.<id>.created.<Type>`), or from the inputs an
earlier step received (`$steps.<id>.inputs.<name>`). For a type supplied by a
dependency, use its qualified name in the created-output reference. A step
parameter can take a literal value or a workflow parameter (`$params.<name>`).
Write an initial `$` as `$$` in a literal string.

Workflow inputs declare the type, supported schema versions, cardinality,
maximum count, whether a selection is optional, and display text. The step's
action controls `derived_from`, `from_project`, `include` and `reads`. For v1
compatibility, those keys on a workflow input are still accepted and ignored
with a `workflow-input-ignored` notice.

```yaml
apiVersion: iki/v1
kind: Workflow
name: translate_and_characterize # acme/protein_translation.translate_and_characterize
label: Translate and characterize
inputs:
  sequence: { type: iki/dna.DNASequence, schema_version: ">=1" }
params:
  frame: { type: int, min: 1, max: 3, default: 1 } # as an action's params
steps:
  translate:
    action: iki/protein.translate # a dependency's action, in full
    inputs: { sequence: $inputs.sequence }
    params: { frame: $params.frame }
  properties:
    action: iki/protein.compute_properties
    inputs: { protein: $steps.translate.created.iki/protein.Protein }
    # needs: [other_step]  # wait for a step it doesn't take from
```

A step starts once the steps it takes from, and those it `needs`, have
succeeded; steps that don't wait for each other run side by side.

A step with `each: <input>` runs once for each entity its source gives that
input, as a batch (up to 1,000 runs), and succeeds once every run has. What
it then created, and what it was given for that input, are many: a later
step takes them all where its input takes many (fan-in), or runs once for
each of them in turn.

```yaml partial
steps:
  import:
    action: import_proteins # creates many proteins
    params: { file: $params.file }
  properties:
    action: compute_properties # takes one protein
    each: protein
    inputs: { protein: $steps.import.created.Protein }
```

A step with `when:` runs only if all its conditions hold, checked once the
steps it starts after have succeeded. Each compares a `value`, the workflow's
param (`$params.<name>`) or a number a step's run reported
(`$steps.<id>.metrics.<name>`, from a step that runs once), with one of `is`,
`is_not`, `in` (a list), `at_least`, `at_most`, `above` or `below`. The
operand is a value, or the workflow's param. A step whose conditions don't
hold is skipped, and so is every step after it; the workflow still succeeds. A
param left unset holds no condition. A metric its run didn't report fails the
step: whether it should have run isn't known.

```yaml partial
steps:
  align:
    action: align_pair # declares metrics: { identity_percent: ... }
    inputs: { query: $inputs.query, target: $inputs.target }
  characterize:
    action: compute_properties
    inputs: { protein: $inputs.target }
    when:
      - { value: $steps.align.metrics.identity_percent, at_least: $params.min_identity }
```

A step with `approval:` waits, once its turn comes and its conditions hold,
for a person to approve it: someone with `role` in the project, other than
whoever started the workflow, in the web app. The role is a project role
(`viewer`, `editor` by default, `runner` or `admin`), meaning that or above,
or a [lab role](#lab-roles) (`qa`, or another plugin's in full), meaning
someone who holds it; being an Admin doesn't. They're told, and see the `instructions`. Approving
starts the step as whoever started the workflow; declining it, with a reason,
fails the workflow, as does nobody deciding within 30 days.

```yaml partial
steps:
  characterize:
    action: compute_properties
    inputs: { protein: $inputs.target }
    needs: [align]
    approval: { role: admin, instructions: Check the alignment covers the kinase domain. }
```

The build checks each step against its action. Every wired input and param
names one the action declares. Give each required input its source unless
the action takes it from the project, and supply each required param without
a default. An entity source must supply the input's type or a subtype. An
input that takes one entity needs `each` to take from a source of many. The
build checks literal params against the action's declaration and checks the
declared types of wired workflow params. For example, a list of strings
cannot supply a required nonempty list of numbers. A condition reads a metric
its step's action declares, and compares it, or a param, with a value of its
type, or a param of the same type. The ordering comparisons take numbers.
No step may come before itself.

## Triggers

A trigger is automation: it runs an action by itself when a record of a type
(or a subtype) is made (`created`), registered as a new registry entry
(`registered`) or changed (`changed`), on that record (ADR 0080); when a
request arrives at a service (`received`); or on a schedule (`schedule`). It
says which in `event`, and narrows it with `field`, `to`, `from` and `where`, as
a type's notifications do ([Selecting events](#selecting-events)). Its other
keys follow its event: `type`, `input` and `related` for a record's events,
`type` and `input` for a request's arrival, `schedule` and `timezone` for a
schedule; a key for another event is refused, saying which it's for
([ADR 0311](../docs/adr/0311-a-trigger-is-automation-and-its-shape-follows-its-event.md)). Values worked out from a
record aren't a trigger's: they're a [calculation](#calculations)'s, which
runs by itself in every project (ADR 0310), and a trigger whose action keeps
a record is refused (`trigger-runs-calculation`). Installing the plugin
doesn't turn a trigger on: a project's Admins do, project by project, and its
runs are theirs. They're launched as the Admin who turned it on, recorded as
started by the trigger, and a run on the container or VM tier waits for that
Admin's approval first.

```yaml
apiVersion: iki/v1
kind: Trigger
name: number_new_chains
label: Number each new antibody chain
event: created
type: AntibodyChain
action: number_chains # the plugin's own; a dependency's in full, such as iki/antibody.number_chains
input: protein # which input takes the entity; left out when only one can
literal_params: { scheme: imgt }
```

The action is the plugin's own, by name, or a declared dependency's, in full
([ADR 0298](../docs/adr/0298-a-plugin-can-run-its-dependencies-actions.md)).
A lab plugin can run a first-party action on its own subtype without copying
it:

```yaml partial
# acme/nanobodies, which lists iki/antibody and iki/protein under `dependencies`
event: created
type: Nanobody # extends iki/protein.Protein
action: iki/antibody.number_chains
```

The run is the action's, as its plugin declares it: its environment, tier,
settings, secrets, hosts, outside APIs and effects. The trigger only decides
when it starts, on which entity, and with which fixed params. It's still
launched as the Admin who turned the trigger on, in the project, and checked
as their own run would be. The Triggers page and the confirmation to turn it
on say whose action it runs, and the run's page names the trigger and its
plugin beside the action.

A state change is a change of its field (ADR 0125): `to` and `from` narrow
it to some states. One trigger can fire on more than one event, and `field`
narrows only the change:

```yaml partial
event: changed
type: Sample
field: status
from: [reviewed]
to: released
---
event: [created, changed] # each new sample, and each change to its concentration
type: Sample
field: concentration
```

A `ref.field` fires it for each of the project's records referring to the
record that changed, with the record it runs on, and the run's page names
the record whose change fired it. A change a triggered run or a calculation's
run makes never fires a trigger, so a trigger can't fire itself, or another
that fires it back: chain actions in a workflow instead.

A `created` trigger can import a file into the record that holds it,
as an instrument's uploader makes one record for each export. Iki refuses a
record whose file field holds a file that is still being scanned or is held,
and gives a run's worker a file only once it's usable, so the import reads only
clean files. A triggered run that meets an older record's file still waiting for
its scan waits for it, and starts once the scan finds it clean
([ADR 0234](../docs/adr/0234-a-run-waits-for-its-files-scans.md)). The record's
`unique` field for the file's SHA-256 keeps a re-sent export from making a
second record. The
[instrument intake example](../examples/plugins/instrument_intake/README.md)
is one.

```yaml partial
event: changed
type: Protein
field: [sequence, organism]
```

A trigger can give the action's other inputs what's related to the entity
that fired it, across the graph of what depends on what
([ADR 0123](../docs/adr/0123-queries-walk-the-graph-of-what-depends-on-what.md)):
each named input gets every record of its type in the project that's
`downstream` of the entity (derived from it) or `upstream` (what it was
derived from), up to `depth` edges away (10 if left out, at most 30), through
`edges` of those kinds (`reference`, `run`, `file`; all if left out). The
walk is the Admin's who turned it on, reads only the project's records, and
leaves out archived ones. It's all of them or none: past the most an input
takes (its `max`, and never more than 1,000), or past search's time limit,
the firing fails and says why, and an input that isn't optional with
nothing related skips the run.

```yaml partial
event: changed
type: Donor
field: consent
to: withdrawn
action: hold_withdrawn
related:
  aliquots: { direction: downstream }
  results: { direction: downstream, depth: 5, edges: [reference, run] }
```

The [calibration tracing example](../examples/plugins/calibration_tracing/README.md)
uses three downstream reference searches to collect service history, instrument
uses and existing assessments when an instrument's calibration state changes.
The equipment types come from its dependency. Its trigger runs Equipment's own
`iki/equipment.trace_failed_calibrations`, so the example has no action,
environment or worker of its own.

Each such input takes many (`trigger-related-one`), and isn't the one the
entity goes to (`trigger-related-is-input`); a scheduled trigger has none.
An input `from_project` (see [Actions](#actions)) needs nothing from a
trigger, and takes neither the entity nor related ones
(`trigger-input-from-project`).

`received` runs it in a service's project as a request of its type (a
request type: `event-not-a-request`) is sent there, once
(ADR 0232). It's the service's: the project that asked has none of it. Its
action reads the request with both its sides (`request` in
[What a command reads](#what-a-command-reads)), and writes the service's
fields, as any run in the service's project does. Nobody in the service's
project sent it, so, as a schedule's, its runs are launched as a service
account the Admin who turns it on chooses, on their authority.

```yaml partial
event: received
type: SequencingRequest
action: rank_requests
input: requests
```

The build checks that the type exists (`trigger-type-missing`) and has the
fields, as [Selecting events](#selecting-events) says, that the action
takes an entity of the type in one input and needs no other, besides those
given related entities, that its params fit.

A trigger can run on a schedule instead, in cron's five fields (minute, hour,
day of the month, month, day of the week) and a timezone, UTC if left out
(ADR 0081). Its action must need no input; `params` give it what it takes.
It runs at most every 5 minutes, and never while its last run is still
going. An Admin turning it on picks the service account it runs as.

```yaml
apiVersion: iki/v1
kind: Trigger
name: fetch_hemoglobin_nightly
event: schedule
schedule: 0 3 * * * # 03:00 each day
timezone: Europe/Zurich
action: fetch_proteins
params: { accession: P69905 }
```

Each run's `input.json` has `run.trigger`, with `scheduled_for`, the time
it was for, and `since`, the time the last run that succeeded was for (null
the first time), so an import can fetch only what's new.

## Calculations

A value an action works out from a record, such as a lot's concentration from
its A280 and its protein's extinction coefficient, is a calculation: the
action says which record it keeps (`keeps`), and what of that record and of
its references it reads. Iki works out from that when it runs, as a
spreadsheet does a formula's
([ADR 0310](../docs/adr/0310-a-calculation-is-declared-on-the-action-that-keeps-it.md)).

```yaml partial
kind: Action
name: compute_protein_lot
deterministic: true
inputs:
  lot: { type: ProteinLot, include: [protein, concentration_method] }
effects:
  updates:
    lot: { fields: [a280_extinction, a280_basis, a280_concentration, concentration] }
keeps:
  lot:
    reads:
      - a280
      - path_length
      - dilution_factor
      - concentration_method
      - protein.molecular_weight
      - protein.extinction_coefficient_reduced
      - concentration_method.calculation
```

`keeps` names one input (`keeps-unknown-input`), the one its
`effects.updates` writes (`keeps-not-updated`), and the calculation writes
only that update's fields: it updates no other input (`keeps-updates-other`)
and creates nothing (`keeps-creates`). It's given only that record, so the
action has no other input it needs (`keeps-input-missing`), and runs with each
param's default (`keeps-param-missing`).

`reads` names the record's own fields, and fields of what its input includes
as `reference.field` (`keeps-read-not-included`). Every reference the input
includes is read (`keeps-reference-unread`): naming one alone, such as
`protein`, says it reads only which record it names. A read can't be a state
field (`keeps-read-state`), nor one of the fields it writes
(`keeps-read-written`). An input that [`reads`](#what-a-command-reads) only
some of its fields is sent each own field the calculation reads
(`keeps-read-not-sent`).

A calculation runs on any edit, so it runs on the `backend` tier
(`keeps-not-backend`), is `deterministic` (`keeps-not-deterministic`), and
reaches nothing outside Iki: no `apis`, `network` or `secrets`
(`keeps-reaches-out`). An edit never starts VM or container spend by itself.

It runs:

- as a record of the type, or of a subtype, is created. If everything it
  writes is a [registry fact](#identities-and-registries), it runs once for each identity,
  as its entry is registered, and the entry keeps the values for every project;
- when anything it reads changes: an edit of the record, or of a read field of
  what a reference names, re-pointing a reference, and a move to a superseded
  entry's or a lab list option's replacement.

It runs as the person whose change it follows, with their credential and
within its limits, and the run names the calculation and the revision that
prompted it. It's on in every project: installing the plugin is enough. A
project's Admin can turn one off there, on the project's Triggers page or with
`POST /projects/{id}/calculations/{name}/disable`, giving a reason the audit
trail keeps. Where it doesn't run, because it's off, because the person who
made the change can't run it in the record's project, or because the change
was made in another project, such as a registrar's change to a registry fact,
the record says it needs the calculation again, naming it, and anyone who may
run it can.

`recheck` makes it a check whose result mustn't outlive what it read, as an
assembly's comparison of its expected and sequenced construct:

```yaml partial
keeps:
  assembly:
    reads: [method, enzymes, backbone.bases, inserts.bases, product.bases]
    recheck: verification_note # a text field the update writes
```

An edit of what it reads also clears what it wrote, in the edit's
transaction, and notes "Needs re-verification" in the `recheck` field, so a
pending or older result can't authorize anything on the edited record. The
field is a text field the update writes, and what it clears is optional and
editable (`keeps-recheck`).

What a calculation writes wakes the calculations that read it, under the same
person, so a protein's weight worked out as it's registered works out its
lots. A circle of calculations that each work out what another reads, within
the plugin and its dependencies, is refused (`calculation-cycle`), naming
each field and the calculation that writes it. A circle only through
references fixed as a record is made settles, and is allowed. What a
calculation's run writes fires no [trigger](#triggers).

`iki plugin test` runs each [action test](#action-tests) of a calculation
again with each field it doesn't read emptied, the record's own and its
references'. A field whose emptying changes the result is reported
(`keeps-reads-undeclared`), so a read the author forgot fails a test rather
than leaving a stale value.

## Viewers

A type shows its entities in Iki's own viewers by naming the fields they
show, under `display.viewers`. Each is a tab on its entities' pages, and its
subtypes' too unless they declare their own. No plugin code runs: this is
the first of ADR 0084's tiers, configuring what Iki has.

```yaml partial
display:
  viewers:
    - { viewer: sequence, sequence: bases, features: features }
    - { viewer: structure, structure: model } # on a type with a structure file
```

On a protein type with a per-residue profile:

```yaml partial
display:
  viewers:
    - { viewer: sequence, sequence: residues, tracks: [{ field: hydropathy }] }
```

| Viewer      | Fields                                                                                                                                                                                                                                                                                |
| ----------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `sequence`  | `sequence`: a string with format `dna_sequence`, `rna_sequence` or `protein_sequence`. `features` (optional): a json field of regions, each with `type`, `start`, `end`, `name`, `strand`. `tracks` (optional): json fields of one number per residue, each with an optional `label`. |
| `structure` | `structure` names a file field accepting formats that use the `structure-pdb` or `structure-mmcif` viewer.                                                                                                                                                                            |
| `alignment` | `alignment` names a file field accepting formats that use the `alignment` viewer, including FASTA and plain text. Optional `rows` lists references to the sequences headed by their HRIDs. Optional `reference` names the row pinned at the top.                                      |
| `gel`       | `fragments` names a list of rows with a string `part` for the lane and an integer `length` in base pairs.                                                                                                                                                                             |

The sequence viewer also accepts `overlays`, a list of additional read-only
interval layers in display order. Each names a JSON `field` of regions like
`features`, an optional `label`, and an optional string or text field
`source` naming the regions' provenance.

The sequence viewer shows the residues in rows of 60, in groups of 10, as
they're stored (an RNA's U stays U), with its length in bp for DNA, nt for RNA
and residues for a protein, and each feature as a bar under the residues it
covers, coloured by its kind and pointing the way its strand runs, and lists
the features in a table. A
feature whose end comes before its start wraps the origin of a circular
sequence. Each track is drawn under the residues, a bar per residue above or
below a baseline, on a scale from its field's schema's `minimum` and
`maximum` if it gives them (ADR 0087). The structure viewer shows the file
in Mol\*, in a sandboxed frame with no network (ADR 0085). The alignment
viewer reads the file with iki-wasm in a Web Worker and draws what's in
view: the reference pinned, a consensus and how much each column agrees,
and the rows linked to the sequences they are, to pick and run an action
on (ADR 0088). `label` names the
tab. The validator checks that each field exists and is what its viewer
shows, and that each viewer is given once.

A viewer's tab lists the views it's in and saves what it shows as a
`iki/core.View`, on the revision it shows, with other entities beside it if
wanted (ADR 0086, ADR 0110).

## Exports

A type names the files Iki writes of its records under `exports`, as it names
its viewers' fields. Each record downloads as one of them from its page, at
its latest revision or any earlier one. Many records download as one file
from a table. The file is written from the record's values at that
revision, so it's the same file whoever asks and whenever. Each download is
in the audit log with the file's SHA-256 (ADR 0171, ADR 0229).

```yaml partial
exports:
  - { export: sequence, sequence: bases, features: features } # GenBank, FASTA
  - { export: protein, sequence: residues } # FASTA
  - { export: compound, structure: molfile } # SDF, Molfile
```

A `sequence` or `protein` export can also name a `description` field, which
goes in GenBank's DEFINITION and the FASTA header, and an `organism`, a
reference to `iki/core.Organism` written as GenBank's source feature or
NCBI's `[organism=…]` modifier. A `sequence` export can name its
`accession`, such as L09137.2.

A signed report exports with the signatures that issued it (ADR 0171), as a
printable HTML report and as JSON with each signature's proof:

```yaml partial
exports:
  - { export: signed_report, report: coa, review: review, issued: [issued, released] }
```

`report` is the JSON field holding the report, `review` the state field
whose signed transitions issue it, and `issued` the signed states at which an
issued revision may be exported. Each of those states locks the record and
has no `on_edit` destination. Before writing either file, Iki checks the
issuance and each signature, and refuses if the report differs from what
was signed.

### A plugin's own format

When no format Iki writes fits, a plugin writes its own (ADR 0230). It declares
the [format](#file-formats) and a `writer`, a Rust crate in the plugin that Iki
builds into a WebAssembly module. A type exports through the writer by mapping
each of the writer's roles to one of its fields. The
[liquid handling example](../examples/plugins/liquid_handling/README.md) writes
transfers as a Tecan worklist:

```yaml partial
# plugin.yaml
formats:
  tecan_gwl:
    label: Tecan worklist
    media_types: [text/x-tecan-gwl]
    extensions: [.gwl]
writers:
  tecan_worklist:
    label: Tecan worklist
    format: tecan_gwl
    module: writers/tecan-worklist
    many: file
    memory: 16MiB
    roles:
      source_plate: { type: ref, types: [Plate], required: true }
      source_well: { type: string, required: true }
      volume: { type: quantity, unit: uL, required: true }
      liquid_class: { type: string }
```

```yaml partial
# types/transfer.yaml
exports:
  - export: tecan_worklist
    fields:
      { source_plate: source, source_well: source_well, volume: volume, liquid_class: liquid_class }
```

A writer declares:

- `format`: the format it writes, its own or a dependency's. The format gives the
  file's media type and extension. It can't be HTML, SVG, XSLT, JavaScript or
  WebAssembly, or anything else a browser would run. A file that doesn't start with
  one of the format's `signatures`, if it declares any, isn't kept.
- `module`: the crate's directory under `writers/`. It holds `Cargo.toml`, with
  `crate-type = ["cdylib"]`, and `Cargo.lock`, and no symbolic links. Beside it,
  `<module>.wasm.sha256` holds the SHA-256 of the module the Linux x86-64 builder
  makes, and what it was built with: the crate's source, the `iki-writer` its
  lock pins, the writer builder and the build script. Run
  `iki plugin writers --update` to build it and write the file. Commit the
  digest with the Rust, and never the `.wasm`.
- `many`: `file` when many records make one file, as a worklist's lines do (the
  default); `zip` when each record is a file of its own, so many make a ZIP of
  them; `one` when only one record is ever exported.
- `memory`: the most the module's memory may grow to, from `1MiB` to `256MiB`
  (default `64MiB`).
- `roles`: what it reads of a record, each with a `type` (`string`, `text`,
  `int`, `float`, `bool`, `date`, `datetime`, `enum`, `quantity` or `ref`), and
  optionally `required` and a `description`. A `quantity` role names its `unit`:
  the field it reads must measure the same thing, and the writer gets its value
  converted to that unit. A `ref` role can name the `types` it refers to.

A type's `fields` maps every required role, and only the writer's roles, to a
field of a kind the role takes. A `text` role also reads a `string` field, and
a `float` role an `int` one. The validator checks the mapping against the
writer, and the writer against its crate.

The writer gets each record as canonical JSON with its ID, HRID, name, type,
revision and when it was made, and each role's value as the API gives it. A
reference is the referenced record, one step deep, as it was at that revision,
with its fields. A reference the person exporting can't read is left out, and
its role is listed in `withheld`. The writer answers each record with the bytes
it adds to the file and notes on what the file couldn't hold. Or it refuses
the record, saying why, and the export fails, naming it.

Write a writer with the `iki-writer` crate. It turns a `Writer` trait's `begin`,
`record` and `end` into the module's exports, and says which ABI the module
reads:

```rust
use iki_writer::{Part, Record, Refusal, Writer};

#[derive(Default)]
struct SampleSheet;

impl Writer for SampleSheet {
    fn record(&mut self, record: &Record) -> Result<Part, Refusal> {
        let Some(concentration) = record.quantity("concentration") else {
            return Err(Refusal::new(format!("{} has no concentration.", record.hrid)));
        };
        Ok(Part::bytes(format!("{},{}\r\n", record.hrid, concentration.value)))
    }
}

iki_writer::writer!(SampleSheet);
```

Depend on `iki-writer = "=0.1.0-dev.0"`, and pin it in `Cargo.lock` with its
checksum. Iki publishes `iki-writer` to crates.io with each release, at the
release's version, so the module is built against the SDK it pins, not the
one of the Iki that builds it: an Iki release doesn't change it. Until a
version is on crates.io, the build takes it from the Iki whose version it is,
the same crate with the same checksum; `build-writer.sh lock`, in the SDK,
pins it. The module must import nothing: no clock, no files, no randomness. A
writer is a function of its records, so the same records always make the same
file.

Iki runs a range of writer ABIs, each module's requests built for the ABI it
reads, so a module keeps getting the requests it was built for. A new request
field is a new ABI, which a module gets by being built against a newer
`iki-writer`. A module of an ABI the Iki doesn't run, older or newer, is
refused when the image is built, saying which.

A deployment's image build rebuilds each writer from its source on
`linux/amd64`, in the writer builder (a Rust image Iki pins apart from its own
toolchain, and moves only in a minor release), with no network or
credentials. Only fetching the crates uses the network, and Cargo checks each
against `Cargo.lock`. A site without crates.io sets `IKI_CARGO_MIRROR` to a
registry mirror, or the plugin vendors its crates (`build-writer.sh vendor`,
with the crate's `.cargo/config.toml` replacing crates.io). Either way the
module is the same. The build refuses a module whose digest isn't the tracked
one, saying which of its inputs differs from those the digest was written
with, and one that imports anything, reads an ABI the Iki doesn't run, has
more than one memory, or holds a function body over 1 MiB or a `br_table` over
65,536 targets.

The writer runs in the chart's export sandbox (`sandbox.enabled`), a
Deployment with no Secrets, no service-account token, no cloud identity and
no network but the connections web and task pods make to it. Each export is
a fresh process that loads only the module the image installed, under a fuel
budget, its memory cap, a 512 KiB stack and a deadline. The download's audit
event names the plugin, its commit, the module's digest and the ABI.

## Components

A component is a piece of UI the plugin adds to Iki's pages, for what Iki's
own components can't show, such as a plate map where people pick wells. It
is a Web Component, in one JavaScript module with everything it needs
bundled in, and Iki runs it in a sandboxed frame: no network, no access to
the person's session or Iki's pages (ADR 0084). Iki gives it the data it
shows, with the viewer's permissions, and does what it asks for itself.

```yaml
apiVersion: iki/v1
kind: Component
name: plate_map
label: Plate map
module: ./components/plate-map.js # one file, up to 10 MiB, built from web/src/plate-map.js
element: acme-plate-map # the custom element it defines
slots: [{ slot: entity.tab, type: Plate }] # a tab on each plate's page
events:
  select: { type: Well } # it lets people pick wells
  run: { actions: [commit_reader] } # and offers its plugin's reader import on the plate
```

`entity.tab` is a tab on the pages of entities of `type` and its subtypes,
called `label`, or the component's. The module defines the element with
`customElements.define`. Iki sets its `entity` property to the entity whose
page it's on, as the person may read it, and listens for `iki-select`
events, whose `detail.entities` lists the HRIDs of the entities picked, of
the type `events.select` declares. The page shows what was picked, among
what the person may read, and offers to run an action on them.

`events.run.actions` lists actions a tab may offer to run on its entity (ADR
0170): the plugin's own by name, or a declared dependency's in full, each with
an input that takes the tab's type. The element dispatches `iki-run` with
`detail.action`, the qualified name. It's offered only the ones the viewer may
run there, in `place.runs`. Iki opens its run page with the action and the
entity chosen, and the person starts it there. The validator refuses an action
that is neither (`component-unknown-action`), one with no input that takes the
tab's entity (`component-action-takes-no-entity`), and offers from a component
with no entity tab (`component-run-needs-a-tab`).

```yaml partial
events: { run: { actions: [compute_composition, iki/protein.compute_properties] } }
```

What a component is given and may send is
[`@ikisci/component`](../web/packages/component)'s frame protocol, published
with each release (ADR 0286). A component sends its events with that
package's helpers (`select`, `more`, `refine`, `open` and `run`), and Iki's
page reads them with the package's own validators. Its source is
`web/src/<name>.js`, and `iki-component-bundle`, from the same package,
builds it with everything it imports into `components/<name>.js`. Iki's
builds leave `web/` out of what they ship.

### Components that show many entities

A component can show many entities at once, such as a box map, a bookings
calendar or a pedigree, by declaring which it reads in `entities`: a type,
the fields it reads of each, and how many it may hold, at most 1000 (ADR
0117). It then fills more places than a tab, each with a search of its own
or one it's given:

```yaml partial
entities: { type: Booking, fields: [instrument, starts_at, ends_at], limit: 500 }
slots:
  - slot: entity.tab # an instrument's bookings, on its page
    type: Instrument
    search: { where: { field: instrument, op: eq, value_from: entity }, sort: starts_at }
  - slot: search.results # "Show as" in the grid of bookings: the grid's own search
    label: Calendar
  - slot: project.page # a section of the project's page
    search: { sort: starts_at }
  - slot: person.home # a section of each person's home: the time booked for them
    label: Your bookings
    search: { where: { field: booked_by, op: eq, value_from: me } }
```

| Slot             | What it's given                                                                       |
| ---------------- | ------------------------------------------------------------------------------------- |
| `entity.tab`     | the entity whose page it is; with a `search`, what that finds in the entity's project |
| `search.results` | what the grid's search finds, as the person set it; it declares no search             |
| `project.page`   | what its `search` finds in the project; the section shows once it finds something     |
| `person.home`    | what its `search` finds in every project the person reads; it names `value_from: me`  |

A tab for `iki/core.Entity` is on every record's page, wherever its search
finds something for that record, as a measurement's evidence is on whatever
was measured (ADR 0237). Its search names the record with `value_from: entity`
(`tab-on-every-record`), and a record it finds nothing for has no such tab.
The component's tab for a nearer type of the record's, if it has one, is
used instead:

```yaml partial
entities: { type: InstrumentUse, fields: [result, measurement_at], limit: 1000 }
slots:
  - slot: entity.tab # an instrument's uses
    type: Instrument
    search: { where: { field: instrument, op: eq, value_from: entity } }
  - slot: entity.tab # any record measured on one: a QC deliverable, an assay result
    type: iki/core.Entity
    search: { where: { field: result, op: eq, value_from: entity } }
```

A search is the API's, of `entities.type`: `where` conditions on its fields
and `hrid`, `created_by`, `created_at` and `updated_at`, at most 20, 4
levels deep, and a field to `sort` by, with `descending: true` for the
latest first. Use `value_from: entity` for a reference to the record on the tab.
Use `value_from: me` for `created_by`, `assigned` or a field naming people.
Use `value_from: now` for a date or datetime field. Iki's server runs the
search with the person's permissions, and the element
gets the results as its `entities` property: `items`, each with `id`,
`hrid`, `title`, `type`, `revision`, `project`, the fields declared in
`values` and the entities those fields name in `refs`, a page at a time.
Its `place` property says which slot it's in. It may send `iki-more` for
the next page, `iki-refine` to narrow what it shows, with conditions on
only the fields it reads, and `iki-open` with an HRID it was given, which
Iki opens. An `iki-open` event with `{entity: recordUuid, revision: number}`
opens that historical revision as JSON. The host requires an exact `record_id`
and positive `record_revision` pair in a row of the given entity, with a readable reference
to the record or its `entry_id`. A registry pin can also open the corresponding `entry_id` and `entry_revision`. The server checks access to each snapshot.
It can't widen what its place shows, and it writes nothing:
picking entities offers Iki's run page, as on a tab.

The validator checks that the module is a text file in the plugin, not a
symbolic link and at most 10 MiB, that the types named exist, and that no
two components define the same element. It checks each search's fields,
operators, sort and context, and that a slot is declared once. The build
copies each module with the digest it had then, and the server checks it
before serving it.

## The Iki it works with

`iki:` lists the Iki releases a plugin works with, as comparisons with
release numbers, such as `">=0.1,<0.3"`
([ADR 0095](../docs/adr/0095-a-plugin-says-which-iki-it-works-with-and-versions-its-changes.md)).
Every plugin says it: leaving it out is an error (`missing-iki`,
[ADR 0293](../docs/adr/0293-a-plugin-made-for-one-iki-release-keeps-working-on-the-next.md)).
On any other release, `iki plugin validate`, `build` and `deploy` refuse it
(`iki-version`), and so does the deployment's migrate Job, before it
migrates anything. A build of Iki counts as its release: `0.2.0.dev3` is
`0.2.0`. A plugin made for a later Iki is told so first, and a key this Iki
doesn't have is reported as one the plugin's release may have, not as a
typo. The plugin's migrations depend on the
[release anchor](#release-anchors) of the oldest release it admits, and the
validator refuses one that needs a later Iki.

### When each key came, and when it goes

[ADR 0383](../docs/adr/0383-plugin-contracts-keep-their-meaning-across-releases.md) records the support
window for source YAML, compiled and stored declarations, action run
documents, component events, migration operations and writer ABIs. These
contracts have separate version identifiers. Within `iki/v1`, forms
remain readable and stable declarations keep their meaning. Incompatible
source changes go in `iki/v2`. Iki keeps the preceding reader through
the end of the first LTS line that ships the successor. An LTS line is
supported for 24 months from its first release
([ADR 0394](../docs/adr/0394-an-lts-line-lasts-24-months-and-upgrades-to-the-next.md)),
so both readers are available for at least 24 months. The longer
windows for retained records and migrations are in the ADR.

The published schemas say how each key is versioned, and the validator
checks a plugin's keys against its `iki:`:

- **`x-iki-since`.** A key added after its kind's first release says the
  release it came in, such as `x-iki-since: "0.3"`. A plugin that uses it
  while `iki:` admits an earlier release is refused (`iki-range`).
  Raise `iki:` to start at the key's release.
- **`deprecated`.** A deprecated key has `deprecated: true`, the release
  that deprecated it (`x-iki-deprecated-since`) and what to write instead
  (`x-iki-use`). The validator's `deprecated-key` warning names the change
  and its replacement. Editors that read the schemas strike it through.
  The key remains readable in v1.
- **`x-iki-provisional`.** A provisional form is still gathering evidence
  for a stable contract. A minor release can introduce a revised shape
  with a codemod and release note while earlier v1 declarations remain
  readable. Lab plugins get a `provisional-key` notice outside the
  validator's `problems` list and warning count. The forms are a
  type's `stock_catalogue`, `service.work_item` and `draws.purposes`,
  workflow steps' `when`, `each` and `approval`, the plugin's Wasm
  `writers`, and the component slots `search.results`, `project.page`
  and `person.home`.

The first deprecation or provisional shape change ships the `iki plugin
upgrade` runner, its codemod, an upgrade test and release notes together
([ADR 0293](../docs/adr/0293-a-plugin-made-for-one-iki-release-keeps-working-on-the-next.md)).
The runner is planned and there are no deprecated v1 source forms yet.
A deprecated REST operation, parameter or field names its release and
replacement in OpenAPI. An operation sends `Deprecation` and `Sunset`
as the release dates become known ([ADR 0411](../docs/adr/0411-deprecated-interfaces-stay-through-an-lts-line.md)).

### Annotations and `x-` keys

Every kind of manifest takes `annotations:`, a lab's own metadata about it,
by name: lower-case letters, digits, `.`, `_` and `-`, with an optional
`domain/` before, to text of up to 2,000 characters.

```yaml partial
annotations:
  acme.com/owner: Protein sciences
  gxp_classification: GAMP 5 category 4
  validation_status: Validated 2026-10-01 (VAL-0142)
```

Iki keeps them in the build, shows a plugin's and an entity type's on
their pages, and returns them in the API, but never acts on them, so
changing one isn't a change to the type. Beside them, a top-level key
starting `x-`, such as `x-acme-reviewed: 2026-11-01`, is for your own
tools: the validator ignores it, and the build drops it.

## Dependencies

A plugin lists the plugins whose types it uses, with the schema versions it
works with. To check those references, pass the dependencies' directories
with `--with`. Without them, the validator says it can't check them rather
than guessing. Core types (`iki/core.Entity`, `iki/core.Sequence`, `iki/core.Collection`,
`iki/core.View`, `iki/core.Alignment`, `iki/core.App`) need no dependency.

## The core plugin

Every deployment has the core plugin, released with Iki. Its manifests are
in [`iki_spec/core`](src/iki_spec/core). Other plugins use its types without
declaring a dependency. It's `iki/core`:

- `iki/core.Entity`: any entity. It's the server's own model, so it isn't generated.
- `iki/core.Sequence`: anything with a sequence of residues (abstract). Plugins'
  sequence types extend it, so one search finds DNA and proteins alike.
- `iki/core.Collection`: a named set of entities. A static collection lists its
  `members`; a dynamic one has a `search`, run as whoever reads it
  ([ADR 0038](../docs/adr/0038-core-plugin-app-and-collections.md)).
- `iki/core.Alignment`: sequences aligned, as FASTA in `aligned`. Its `members`
  are the sequences in Iki it aligns, each the row headed by its HRID; other
  rows, such as reads, go by their own names. Its `reference`, if it has
  one, is the sequence the others were aligned to. Iki's alignment viewer
  draws it
  ([ADR 0088](../docs/adr/0088-alignments-are-entities-of-sequence-entities.md)).
- `iki/core.View`: a saved look at 1 to 20 entities in Iki's viewers, each
  pinned to the revision it showed: its `targets`, their `target_revisions`
  and `viewers` in the same order, and what the viewers keep of each in
  `state`. Its structures share one Mol\* scene, superposed if wanted. Only
  people who can read every entity it shows can read it
  ([ADR 0086](../docs/adr/0086-saved-views-are-entities-pinned-to-a-revision.md),
  [ADR 0110](../docs/adr/0110-a-view-shows-several-entities-each-at-its-revision.md)).
- `iki/core.App`: a page of Iki's own components. Its `spec` (`app/v1`) lists
  panels on a twelve-column grid, each an entities grid, a viewer or text,
  bound to the panels before it by CEL expressions between `{{` and `}}`
  ([ADR 0090](../docs/adr/0090-apps-are-compositions-of-ikis-components.md)).
  An app about an entity type (`entity.type`) is a tab on their pages in its
  projects, and reads the one it's on as `entity`. A panel can also be an
  installed plugin's component, by its name (`acme/lab.box_map`), given
  `entity` (one it's a tab of) or a search of the type it shows, as a grid's
  props say; one that lets people pick offers its `selection`. If the
  plugin is gone, its panel says so and the others still show
  ([ADR 0117](../docs/adr/0117-components-show-many-entities-in-more-places.md)).

The server ships the core plugin's app, generated like any plugin's. After
changing these manifests, run `make core` to regenerate it and make its
migrations.

## A deployment's lockfile

Each deployment's config repository pins the plugins it installs in
`plugins.lock.yaml` ([schema](src/iki_spec/schemas/plugin-lock/v1.json)):

```yaml
apiVersion: iki/v1
kind: PluginLock
plugins:
  - name: iki/dna # Iki's own plugins come from Iki's repository
    git: https://github.com/yogesh-dhande/iki.git
    path: plugins/dna # the plugin's directory in the repository, if not its root
    sha: 4f1c2b9e0d6a7c3b8e5f1a2d9c0b7e6f5a4d3c2b
    state: active
    settings: settings/dna.yaml # relative to the lockfile
  - name: acme/assays # a lab's, in its namespace, from its repository
    git: https://github.com/acme/iki-assays.git
    sha: 9b2e4c1d0a7f6e5d4c3b2a1f0e9d8c7b6a5f4e3d
    state: active
hrids: # HRID prefixes this deployment gives types, in place of their plugins'
  acme/assays.Buffer: ABUF
```

`hrids` maps a type, as `namespace/plugin.Type`, to the prefix its HRIDs
take in this deployment ([HRID prefixes](#hrid-prefixes),
ADR 0033). The build checks
every plugin with these prefixes and compiles them into the manifests the
server reads, so the HRIDs and sequences use them. An override must name a
concrete type of a plugin the lockfile builds (`hrid-override-unlisted`). It
can't name a core type (`hrid-override-core`), and it can't move a type that
already has records.

`sha` is a full commit, never a branch or tag, so the same lockfile always
installs the same plugins. `git ls-remote <repository> <tag>` prints a
tag's commit. In development, `local: ../path/to/plugin` takes a directory
instead. `iki deploy build` builds the image's plugins from the lockfile
(see [`cli/`](../cli/README.md) and ADR 0034).

A site that can't reach github.com still names Iki's repository here, and
fetches Iki's own plugins from its mirrors of it, which its deployment's
admin names (`plugins.mirrors` in its Helm values, and `iki deploy build
--mirror`). A plugin from a mirror must be at the commit pinned here, with
a tree Iki's repository has had, as
[`first_party_trees.json`](src/iki_spec/first_party_trees.json) lists them
([ADR 0114](../docs/adr/0114-ikis-own-plugins-can-come-from-a-mirror.md)).
`make first-party` adds a plugin's tree when it changes.

Production builds check the source of every active and detached entry.
A production pin to one of these directories in Iki's repository or a
configured mirror raises `test-only-source`, even at a Git commit.

- `examples/plugins/` and `plugin-template/`
- `spec/tests/`, `server/tests/` and `deploy/dev/fixtures/`
- `deploy/live/plugins/live_check/`

Deploy a lab's adaptation from its own repository under its own name.
To build the official sources in CI or a live check, pass `--test-only`.
A local directory also requires `--allow-local`. See
[ADR 0218](../docs/adr/0218-first-party-plugins-and-author-examples.md).

## A deployment's compute

Beside its lockfile, a deployment's directory can hold `compute.yaml`: the
machines it runs actions on (compute templates) and which environments run
on which (bindings). Compute admins own it; changes go through pull requests
like the lockfile's. Point editors at
[`compute/v1`](src/iki_spec/schemas/compute/v1.json).

```yaml
apiVersion: iki/v1
kind: ComputeTemplate
name: a100-spot
provisioner: aws_ec2 # backend_pool, k8s_job, k8s_deployment, aws_ec2 or gcp_gce
lifecycle: ephemeral # aws_ec2 and gcp_gce; k8s_job is ephemeral, k8s_deployment persistent
capacity:
  { cpu: 96, memory: 1152Gi, gpu: { count: 8, memory: 40Gi, model: A100 }, scratch_disk: 8Ti }
aws:
  instance_type: p4d.24xlarge
  # Docker, and for GPUs NVIDIA's drivers and container toolkit
  image: resolve:ssm:/aws/service/ecs/optimized-ami/amazon-linux-2023/gpu/recommended/image_id
  spot: true
  fallback: on_demand # or none: wait for spot capacity
  region: us-east-1
  subnets: [subnet-0a1b2c3d4e5f60718, subnet-0f1e2d3c4b5a69788] # private, one or more zones
  security_groups: [sg-0a1b2c3d4e5f60718] # no inbound; outbound to Iki, storage, registry
  instance_profile: iki-vm-worker # needs no permissions
  # root_disk: 9Ti (scratch_disk and 40Gi unless set), root_device: /dev/xvda,
  # kms_key: alias/iki-runs, tags: { cost-center: rd-42 }
volumes: { af-db: { strategy: clone_from_snapshot, fast_snapshot_restore: true } }
limits: { max_concurrent: 10 } # persistent ones also take min_warm and idle_shutdown (10m)
price: { per_hour: 32.77, currency: USD }
---
apiVersion: iki/v1
kind: EnvironmentBinding
environment: acme/prediction.alphafold-gpu # plugin.environment
templates:
  - { template: a100-spot } # priority 0 is tried first
  - { template: a100-on-demand, priority: 1 }
```

When several environments share templates and priorities, list their
qualified names in one binding using `environments`:

```yaml
apiVersion: iki/v1
kind: EnvironmentBinding
environments:
  - iki/dna.sequence-tools
  - iki/protein.protein-tools
templates: [{ template: backend-small }]
```

Use either `environment` or `environments` in a binding. Each environment
can appear once across the file. Iki expands the group and applies the
same checks to every member. A group's `labels`, when given, apply to
each member's self-hosted runs. See
[ADR 0390](../docs/adr/0390-deployments-can-group-equivalent-environment-bindings.md).

For each job, Iki picks among the bound templates on the action's tier that
it fits and whose lifecycle the action asks for: the lowest priority number
first, then the smallest. A persistent template keeps `min_warm` machines
running for each environment bound to it, and stops others once they've had
nothing to do for `idle_shutdown` (ten minutes unless it says). Kubernetes
templates take `kubernetes`, with `namespace`, `node_selector`,
`tolerations` and `runtime_class` (such as `gvisor`). `aws_ec2` templates
take `aws`: each instance boots `image`, which needs Docker (and for GPUs,
NVIDIA's drivers and container toolkit), in one of `subnets`, with
`security_groups` and `instance_profile`. With `spot`, Iki tries spot capacity
in each subnet's zone first, then on-demand with `fallback: on_demand`; spot
instances AWS takes back are retried, and checkpointable runs resume (ADR
0074).

`gcp_gce` templates take `gcp` instead, on Compute Engine (ADR 0107). Each
instance starts from the deployment's instance template (the `vm-tier`
module's), which gives it its subnet with no public address, its service
account and network tag; the template says what changes:

```yaml partial
provisioner: gcp_gce
gcp:
  machine_type: a2-highgpu-8g # or n1-standard-16 with gpu_type: nvidia-tesla-t4
  image: projects/cos-cloud/global/images/family/cos-stable # Docker; for GPUs, NVIDIA's too
  spot: true # taken back with two minutes' notice
  fallback: on_demand
  region: us-central1
  zones: [us-central1-a, us-central1-b] # tried in turn
  # root_disk: 9Ti, disk_type: pd-ssd, labels: { cost-center: rd-42 },
  # kms_key and instance_template: the deployment's unless set
```

Each is a Shielded VM, named for the deployment (`<owner>-run-<launch>`),
with its disk encrypted by the deployment's Cloud KMS key. With `spot`, Iki
tries Spot capacity in each zone, then standard with `fallback: on_demand`;
Spot VMs Compute Engine takes back are retried, and checkpointable runs
resume. `iki deploy build` checks that:

- every binding names an environment of an installed plugin, and templates
  in this file on that environment's tiers
- every bound template is at least the environment's minimum, and every
  action fits at least one template on its tier
- each environment volume has a strategy on every template it's bound to
  (`clone_from_snapshot`, `attach_exclusive`, `shared_filesystem` or
  `object_mount`), and volumes written by one run at a time are attached
  exclusively

Actions whose environments aren't bound on their tier can't run on that
deployment; the build warns about each. Self-hosted actions need no
template. A binding's `labels` are what this deployment's machines need for
the environment's self-hosted runs, besides the environment's own, such as
the lab whose instruments they drive. A binding may give only labels:

```yaml
apiVersion: iki/v1
kind: EnvironmentBinding
environment: acme/chromatography.chromeleon
labels: [lab-3]
```

A self-hosted run needs its environment's labels, its binding's, and any
its launcher adds, which only narrow which machines take it.

For an environment with `customer_image_required: true`, add a separate
`EnvironmentImageBinding` beside its compute template and label bindings.

```yaml
apiVersion: iki/v1
kind: EnvironmentImageBinding
environment: acme/tools.analysis-tools
plugin_version: ">=1.2,<2"
image: registry.example/team/tools@sha256:aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa
pull_secret: private-registry
```

`plugin_version` compares the installed plugin's release numbers using the same
syntax as a plugin's `iki` field. Prerelease and build suffixes compare as the
release they belong to. Keep at most one match for the installed release.
Deployments can carry image bindings for other releases. With no match for
the installed release, the deployment still builds and the environment's
container and VM actions are unavailable.

The image stays in the supplied registry. An optional `pull_secret` names an
existing Kubernetes image pull secret in the namespace where the run starts.
Set it only when the environment's image-running templates use Kubernetes.
Other provisioners use their own registry access.

A volume an environment's setup fills gets its data from a setup build
(ADR 0075): a Compute admin asks for one, the setup script fills a fresh
disk on a machine of its own, and Iki snapshots it as a new version. The
setup downloads from the hosts under its `network`, which may be
`{settings.<name>}` as an action's may. It can't call an outside API (ADR
0141): a build belongs to the deployment, so there's no project to approve
one for, nobody to consent to what's sent, and no project to bill. `apis`
under `setup` is refused, as is a setup host that's one of the plugin's APIs'
(`setup-calls-api`), and `iki deploy build` refuses a setup whose host, as
the deployment's settings give it, is any installed plugin's API's. A model's
weights are a download: list the host that serves the files. On
Kubernetes, with `clone_from_snapshot`, each run pod gets a read-only disk
made from the newest version's snapshot; the template's `storage_class` and
`snapshot_class` name the StorageClass and VolumeSnapshotClass to use (the
cluster's defaults unless set):

```yaml partial
volumes:
  af-db:
    strategy: clone_from_snapshot
    storage_class: ebs-gp3
    snapshot_class: ebs-snapshots
```

On `aws_ec2`, each instance gets a new EBS disk from the snapshot, mounted
read-only (ADR 0076). With `fast_snapshot_restore`, a version is ready only
once its snapshot starts disks at full speed in each of the template's
zones, at an hourly cost for each; `iops` and `throughput` (MiB/s) set its
disks' performance, gp3's baseline unless set:

```yaml partial
volumes:
  af-db:
    strategy: clone_from_snapshot
    fast_snapshot_restore: true
    iops: 16000
    throughput: 1000
```

On `gcp_gce`, the build's disk is made into an image in the template's
region, encrypted with the deployment's key, and each instance gets a new
persistent disk from it (of the template's `disk_type`), mounted read-only
and deleted with the instance: an image rather than a snapshot, as Compute
Engine makes at most six disks an hour from one snapshot in a zone. Compute
Engine has no fast snapshot restore, and Iki doesn't yet give volumes there
on a shared file system or in a bucket.

On Kubernetes, with `shared_filesystem`, each version is a directory of its
own on a file system many pods mount at once, such as FSx for Lustre, EFS or
NFS (ADR 0077). `claim` names its PersistentVolumeClaim, in the namespace
runs go in; Iki keeps versions under `path` in it (`iki` unless set), which
must exist, writable by runs' user (UID 10001). A setup build writes its
version's directory, nothing is copied, and each run pod mounts the newest
version's directory read-only:

```yaml partial
volumes:
  af-db:
    strategy: shared_filesystem
    claim: fsx-reference
    path: iki
```

On `aws_ec2`, machines mount the file system themselves: name an NFS export
(`nfs`, such as EFS's) or a Lustre file system (`lustre`, such as FSx for
Lustre's, whose client the machine image needs). A small on-demand machine
(`aws.cleanup_instance_type`, `t3.small` unless set) removes retired
versions:

```yaml partial
volumes:
  af-db:
    strategy: shared_filesystem
    lustre: fs-0123.fsx.us-east-1.amazonaws.com@tcp:/abcdefgh
```

On Kubernetes, with `object_mount`, each version is a directory (a prefix)
of its own in a bucket that the Mountpoint for Amazon S3 CSI driver mounts
(ADR 0078). `claim` and `path` are as for a shared file system. The bucket
must be mounted with `uid=10001`, `gid=10001` and `allow-delete`. A bucket
can't be written in place, so a setup build's script fills a disk
(`storage_class`, the cluster's default unless set). Iki then copies the
disk into the version's directory. Symbolic links can't be copied, and a
build that leaves one fails, saying which.

```yaml partial
volumes:
  af-db:
    strategy: object_mount
    claim: s3-reference
    path: iki
```

On `aws_ec2`, name the `bucket` instead, in the template's region. The
machine image needs Mountpoint for Amazon S3 (`mount-s3`), and the template's
role must be able to read the bucket and to write and delete under `path`. A
setup build's machine fills a disk, then copies it into the bucket before it
shuts down:

```yaml partial
volumes:
  af-db:
    strategy: object_mount
    bucket: acme-reference
    path: iki
```

Until a version is ready, the environment's runs wait, saying why; bound to
templates in several places, they go to the first where one is ready. Each
attempt records the version it read.

A template's `price` is what one of its machines costs an hour, up or idle
(ADR 0070). Iki records what each run's machine time cost at that price,
shows it on the run and in cost reports, and estimates what a run will cost
before it's launched. All of a deployment's prices are in one currency
(`mixed-currencies`), and the build warns about a container or VM template
without one (`unpriced-template`): its runs show machine time but no cost.
Backend and self-hosted tiers have no per-run cost.

An `ApiPrice` prices an outside API's calls (ADR 0130): per call, and per
unit of each usage the API reports, in the same currency.

```yaml
apiVersion: iki/v1
kind: ApiPrice
api: acme/hosted_models.foldcloud
per_call: 0.01
usage: { gpu_seconds: 0.0011 }
currency: USD
```

Each call's cost is recorded with its run and counts against budgets, and an
action that calls a priced API is costly on any tier: an agent's runs of it
wait for approval, and a spent budget that's enforced refuses it. The build
warns about an installed API without a price (`unpriced-api`).

## What a command reads

When a worker leases a job, it gets the run input and writes it to
`input.json` for the action's command
([`run-input/v1`](src/iki_spec/schemas/run-input/v1.json)):

```json
{
  "apiVersion": "iki/v1",
  "kind": "RunInput",
  "run": {
    "id": "00000000-0000-7000-8000-000000000001",
    "hrid": "RUN-000123",
    "attempt": 1,
    "action": "iki/protein.compute_properties",
    "plugin": { "name": "iki/protein", "version": "1.2.0", "sha": null },
    "project": "00000000-0000-7000-8000-000000000002"
  },
  "params": { "ph": 7.4 },
  "settings": { "ncbi_email": "lab@example.com" },
  "inputs": {
    "protein": [
      {
        "id": "00000000-0000-7000-8000-000000000003",
        "hrid": "PRT-000042",
        "type": "iki/protein.Protein",
        "types": ["iki/protein.Protein", "iki/core.Sequence", "iki/core.Entity"],
        "roles": { "residues": { "field": "sequence", "alphabet": "protein" } },
        "schema_version": 1,
        "revision": 3,
        "values": { "sequence": "MKV", "structure": "00000000-0000-7000-8000-000000000005" }
      }
    ]
  },
  "files": {
    "00000000-0000-7000-8000-000000000005": {
      "name": "abl.pdb",
      "media_type": "chemical/x-pdb",
      "size": 81234,
      "sha256": "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa",
      "path": "/work/inputs/abl.pdb"
    }
  },
  "command": ["python", "scripts/properties.py"],
  "environment": "iki/protein.protein-tools",
  "job": { "id": "00000000-0000-7000-8000-000000000004", "timeout": 60, "resources": { "cpu": 1 } }
}
```

The worker keeps the lease and its control credentials outside the command’s input.

Actions that compare a date to the calendar at launch declare
`project_calendar: true`. Their command gets `run.calendar.time_zone` and
`run.calendar.today` (a date string) in its input. Iki keeps that calendar in the
run and its audit event and uses the same calendar for retries and exact
reproduction. The calendar is part of deterministic reuse. An action test for
such an action supplies its calendar in `calendar`.

Each entity, an input's or one it includes, says what it is (ADR 0284).
`types` is its type, then each type that extends, nearest first, ending with
`iki/core.Entity`: an input takes its type's subtypes too, so a lab's
`acme/gmp.GmpProteinLot` arrives where an action takes `iki/protein.ProteinLot`.
Compare with `types`, never with `type`: `"iki/protein.ProteinLot" in
lot["types"]`. `roles` names the field playing each role its type has, its
own or a parent's: `material`, what its amount is of (`id` for the record
itself); `residues`, its sequence's field and `alphabet` (`dna`, `rna`,
`protein` or `helm`); and `formula`, its molecular formula's. Read them by
these, as a lab's own types name their fields their own way:
`lot["values"][lot["roles"]["material"]]`, not `lot["values"]["protein"]`.

A request between projects (ADR 0132) also has `request`: the project that
asked (`asking_project`) and the service it was sent to (`service`, null
until it's sent), each by `id`, `slug` and `name`, which each side's people
see of the other (ADR 0232). A slug never changes, so it's what a lab's own
records match a project by.

For a single run, `run.requested_by` identifies its authenticated requester. A job
that packs several runs omits this field, since each run has its own requester.
An input record identifies its project record by `id` and `revision`. For
registered records, `entry_id` identifies the registry entry held at that
record revision and `entry_revision` gives the registry revision pinned at
launch. Included records use the same fields. An action that seals evidence
should keep both pairs, since registry facts can change independently.

An input record's `type` is its own type, and `types` is that type and each
type it extends, nearest first, ending with `iki/core.Entity`. An input that
takes a type also offers the lab's subtypes of it, so a command that asks
what a record is, such as whether a complex's part is a protein, looks in
`types`: `"iki/protein.Protein" in part["types"]` holds for a lab's
`acme/enzymes.Enzyme` that extends it, where `part["type"] ==
"iki/protein.Protein"` doesn't.

Each input is a list, even when the input takes one entity. Values are the
ones at the revision the run was launched on, as the REST API shows them,
with references and files given as IDs. An input that includes references
gives each entity an `included` object too: for each reference, a list of
the entities it names, in the same form. A file param's value is the
file's ID too. `files` describes every file the inputs and what they include
hold and every file param names, by ID. The worker downloads each one before the command
starts, checks its size and SHA-256, and adds its `path`. `settings` holds
the plugin's settings as the deployment set them when the run was launched.
An action with no inputs (an import) gets `"inputs": {}`.

The command runs from its plugin's directory, and finds its files through
the environment ([ADR 0046](../docs/adr/0046-how-iki-worker-runs-a-command.md)):

| Variable                        | What it is                                   |
| ------------------------------- | -------------------------------------------- |
| `IKI_INPUT`                     | `input.json`                                 |
| `IKI_OUTPUT`                    | where to write `output.json`                 |
| `IKI_OUT_DIR`                   | a directory for files it makes               |
| `TMPDIR`, `HOME`                | the job's own, removed when it ends          |
| `IKI_RUN_ID`, `IKI_RUN_ATTEMPT` | the run, and which attempt this is           |
| `IKI_CPUS`                      | the action’s CPU allocation in whole threads |
| `IKI_SEED`                      | a seed for its random numbers (0 to 2³¹ − 1) |
| `IKI_CHECKPOINT_DIR`            | where a checkpointable action saves progress |
| `IKI_API_<NAME>_URL`            | each outside API the action calls            |
| `IKI_API_<NAME>_CALLBACK_URL`   | where that API calls back, for this run      |

For an action that calls outside APIs, `SSL_CERT_FILE`, `REQUESTS_CA_BUNDLE`
and `CURL_CA_BUNDLE` name a file of the system's roots and the attempt's own
CA, and `NODE_EXTRA_CA_CERTS` one of the CA alone, so the command trusts the
egress proxy for those hosts
([ADR 0130](../docs/adr/0130-outside-apis-are-approved-per-project-and-called-through-the-proxy.md)).

What it prints goes to the run's log. A line like
`::progress 0.4 Folding chain A` reports progress (a fraction, or `40%`).
It should exit 0 once it has written `output.json`; any other exit fails
the attempt. Before failing, it can say why with a line like
`::error Record 3 (pUC19) has no bases`: the last one is what the run's
page shows. On SIGTERM (a cancel, its timeout, or the machine stopping)
it has 10 seconds to stop.

A Python command does all of this with Iki's action helper, `iki_action.py`
([ADR 0287](../docs/adr/0287-scripts-read-and-write-runs-with-one-vendored-helper.md)):
one standard-library file, Python 3.8 or later, that a plugin keeps unchanged
beside its scripts, so it runs in any image, including ones a lab brings.
`iki plugin vendor .` writes the version the CLI has, and
`iki plugin validate` refuses a copy that isn't a version Iki published
(`action-helper-changed`) and warns of an earlier one
(`action-helper-outdated`).

```python
import iki_action as iki


def store(run: iki.Run) -> iki.Output:
    sample = run.input("sample")  # exactly one, or the run is refused
    if sample["values"].get("storage"):
        raise iki.Refused(f"{sample.hrid} is stored already.")  # its ::error line
    out = run.output()
    out.update("sample", sample, {"storage": run.params["location"]})
    out.create("Label", {"sample": sample.id})  # acme/example.Label
    return out


if __name__ == "__main__":
    iki.main(store)  # or iki.main({"store": store, ...}) by the first argument
```

`iki.main` reads `IKI_INPUT`, runs the function and writes what it returns
(an `Output`, or run output's fields as a dict) to `IKI_OUTPUT`. It refuses
output over the 2.5 MB the worker reads and numbers JSON can't hold, keeps
the first 100 messages with every error, and prints `iki.Refused`'s reason,
or that of an exception class given as `refuse=`, as the run's `::error`.
`out.create("Chain", …)` qualifies a type of the plugin's own; `iki.ref`
names an input by its registry entry if it has one, and `iki.entry(type,
**identity)` a registered entry by its identity (`$entry`, below); `iki.progress` prints
`::progress`; `run.out_dir` is `IKI_OUT_DIR`. Compare an entity's type with
`iki.is_a`, which reads its `types`, never by its name.

An input too large to hold at once, such as 100,000 compounds each with its
Molfile, is streamed: `iki.main(fn, streamed=("compounds",))` reads the rest of
the run with that input's list left empty, and `run.stream("compounds")` reads
its records one at a time, holding only the one in hand.

A digest a command states of a JSON value, such as a certificate's, is
`iki.digest(value)`: the SHA-256 of the value's canonical JSON in UTF-8, which
`iki.canonical(value)` writes. Canonical JSON is RFC 8785's, the same function
Iki's signatures are made over, so anyone with an RFC 8785 implementation
works the digest out again from the value alone: `99.0` is written `99`,
`1e-05` is `0.00001`, and object keys are sorted by their UTF-16 code units.
NaN and infinity have no canonical JSON and are refused. The vectors in
[`canonical-json-vectors.json`](src/iki_spec/action_helper/canonical-json-vectors.json)
give an input's JSON text, its canonical JSON and that digest; the helper,
the server and the plugins that state a digest are tested against them.

A `checkpointable` action saves its progress in `IKI_CHECKPOINT_DIR`
([ADR 0069](../docs/adr/0069-checkpointable-runs-resume.md)). While the command
runs, the worker saves the directory every 10 minutes (as the deployment sets
it) if anything in it changed, and once more if the attempt ends in a way the
run is retried for: interrupted, say, or the machine stopping. A later attempt
finds the newest checkpoint in the directory before it starts, and
Use `iki.cpus()` to size a command’s thread pool. It uses the smallest of the
worker’s allocation, CPU affinity and any visible cgroup quotas, with one
thread for a fractional CPU.

`IKI_RUN_ATTEMPT` says which attempt it is. So:

- on start, resume from what's in the directory, if anything is
- write each file under a temporary name, then rename it into place, so a
  save never holds half a file: a file that changes as it's saved is left for
  the next save
- on SIGTERM, save what you can within the 10 seconds, then exit

Only regular files and directories are saved, not links. A checkpoint is
deleted once a newer one is saved, and when the run ends. Batchable actions
can't be checkpointable.

The command writes `output.json`
([`run-output/v1`](src/iki_spec/schemas/run-output/v1.json)). It can only
change what its action declares:

```json
{
  "apiVersion": "iki/v1",
  "kind": "RunOutput",
  "updates": {
    "protein": [
      {
        "entity": "00000000-0000-7000-8000-000000000003",
        "values": { "molecular_weight": 45123.4 }
      }
    ]
  },
  "creates": [
    {
      "type": "iki/protein.ProteinStructure",
      "values": { "method": "predicted", "structure": { "$file": "predicted.pdb" } },
      "derived_from": ["00000000-0000-7000-8000-000000000003"]
    },
    {
      "type": "iki/dna.DNASequence",
      "values": { "name": "pUC19", "bases": "TCGCGCGTTT" },
      "origin": {
        "source": "NCBI Nucleotide",
        "id": "L09137",
        "version": "L09137.2",
        "url": "https://www.ncbi.nlm.nih.gov/nuccore/L09137.2",
        "retrieved_at": "2026-11-11T09:30:00Z",
        "sha256": "bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb"
      }
    }
  ],
  "metrics": { "plddt": 91.2 },
  "messages": [{ "level": "info", "text": "Used model 3 of 5." }]
}
```

`updates` are keyed by input name and may set only the declared fields of
entities given there. An update item may set `require_unchanged: true` to
require the record revision the run read. A later revision rejects the
entire output, including its creates. Use this when a reviewed preview
determines what the run will write. If a target’s lock has been lifted, the
operator gives the reason at launch. Iki puts it on the revision even when
the action omits `reason` from the update. An explicit `reason` must match
the operator’s launch text.

`holds` are keyed by input name, one the action's `effects.holds` names, and list the
entities given there to put on hold, each optionally with `require_unchanged`:
`{"holds": {"tubes": [{"entity": "…", "require_unchanged": true}]}}`. Iki writes each
hold's reason, "Held because TUB-000123 is on hold (QA: its reason)", with the operator's
launch reason after it, and names the source and its revision (`held_because`). Each is
the run's, by the person who launched it or turned its trigger on, and its agent where
one asked, held as the one `set_by` role that person holds or none, and lifted as the
source's hold is. It's held only while the source is still on hold at the revision the
run read; otherwise the output is rejected. One already on hold keeps its own hold. A run
never lifts a hold. With the action helper, set `out.extra["holds"]`.

`creates` may make only the declared types. A create names its type as the
action's manifest does: bare (`ProteinStructure`) for one of the action's own
plugin, or qualified (`iki/protein.ProteinStructure`) for another plugin's. An
action's `effects.updates` are keyed by input name too, as its output's
`updates` are. Leave out `derived_from` when the inputs the type is derived from hold one entity.
An imported entity says where it came from in `origin`: a database's record
(its `version`, an `https` `url`, when it was `retrieved_at`, and the
`sha256` of what was read), or a record in a file the run was given (`file`,
one of its file params). Iki keeps it with the entity, for whoever reads
it, and again each time an import finds the same entity.

How an entity was made is kept too (ADR 0106), and says who says so:

- **Iki's record.** An action lists the tools its runs make entities with, by
  name and version, in `software`:

  ```yaml
  software: [{ name: ImmuneBuilder, version: "1.2", url: https://github.com/oxpig/ImmuneBuilder }]
  ```

  Each entity its runs create is recorded as computed with them, and the
  run, with its environment build, proves it. An action that could make an
  entity with one tool or another names which in the create's `made_with`
  (`"made_with": ["Vina"]`), among its own `software` only.

- **Its source's word.** An origin's `made` is what an imported record says
  about how its source made the entity, read from the record, never guessed:
  mmCIF's `_exptl` and `_software`, ModelCIF's `_ma_` categories.

  ```json
  "origin": {
    "source": "AlphaFold DB",
    "id": "AF-P69905-F1",
    "version": "4",
    "made": {
      "kind": "computational",
      "software": [{ "name": "AlphaFold", "version": "2.3.2" }],
      "details": { "mean_plddt": 97.1 }
    }
  }
  ```

  `kind` is `experimental` or `computational`; `method` is the source's name
  for it, such as `X-RAY DIFFRACTION`. Iki shows it as the source's word,
  never as its own record.

An entity's page, `GET /entities/{ref}/making` and MCP's `get_entity` give
both, Iki's records first.

An import from a LIMS or ELN matches its records to entities with
`match_on`, one of the type's unique fields (ADR 0082). A create whose value
an entity of the run's project has already updates that entity instead: a
revision by the run, with its origin, setting the values the create gives.
One that changes nothing is found again, as the project's own record is when
its identity is registered again. Only the project's own entities match,
never one linked in from elsewhere; for a field marked `registry`, the
project's record of the registry entry that has the value. An external record
with a supplied `match_on` value may come only once in the run's output,
across both `creates` and `creates_file`. If two creates identify the same
record, the run reports both positions and writes nothing. Registrations
without an external match may still record several origins for one identity
([ADR 0154](../docs/adr/0154-an-accession-is-the-records-not-the-entrys.md)).

A record with no match yet, of a type with an identity, claims the
project's own record of that identity's registry entry, if it has no value
for the field yet: a protein registered before the LIMS knew it takes the record's
ID. If it's another record's already, the run fails, naming both, since one
entity can't be two records. The same rule applies when two external IDs in
one output resolve to a single registry entry.

```yaml partial
effects:
  creates: [{ type: lab.Sample, cardinality: many, match_on: lims_id }]
```

A record only its first maker writes says `on_match: keep`: a create that
matches leaves the entity as it is, and the run gives it as the create's
entity, for a later create's `$create` too. A result's impact case after a
failed calibration is one: a trace, an instrument use or Equipment QA may
open it first, and whichever does, the others find it, signed or not.

A file field takes a file the inputs already had, by ID, or one the
command made:

```json partial
{ "structure": { "$file": "relaxed.pdb", "media_type": "chemical/x-pdb" } }
```

`$file` is a path inside `IKI_OUT_DIR`. The default `name` is its last part.
The worker sends the action's `media_type` when given. Otherwise the server
recognizes the format by signature, then by extension, using the deployment's
registry. The worker uploads the file for this run and puts the new file's
ID in its place, so only files this run uploaded can be attached. Iki
writes all of it in one transaction, or none.
A message can name the input `entity` it's about. One at level `error`
fails that entity's run, which then writes nothing.

A new entity can refer to one made with it, such as a structure to its
chains ([ADR 0064](../docs/adr/0064-a-runs-new-entities-can-refer-to-one-another.md)).
Give the earlier create a `key`, unique in `creates`, and the later one's ref
field (or an item of a list of refs) `{"$create": "<key>"}`:

```json partial
[
  { "type": "iki/protein.Protein", "key": "A", "values": { "sequence": "MVLSPADKTN…" } },
  {
    "type": "iki/protein.ProteinStructure",
    "values": { "structure": { "$file": "1abc.cif" }, "chains": [{ "$create": "A" }] }
  }
]
```

It becomes the ID of the entity that create made, or the project's record it
found; a reference to a type with an identity holds its registry entry. A
create can refer only to those before it, and, in a job that runs several
runs at once, only to its own run's.

A ref field can refer to a registered entry the run knows only by what it is,
by its identity: `{"$entry": {"type": "<type>", "values": {…}}}`, whose values
are exactly the type's identity fields
([ADR 0324](../docs/adr/0324-a-run-refers-to-a-registered-entry-by-its-identity.md)).
The dna plugin's primers refer to the oligo plugin's monomers this way, which the
action helper writes as `iki.entry("iki/oligo.Monomer", polymer_type="RNA", symbol="dR")`:

```json partial
{ "$entry": { "type": "iki/oligo.Monomer", "values": { "polymer_type": "RNA", "symbol": "dR" } } }
```

Iki finds it in the project's registry, as registering it would, when it writes
the results: of that type or a subtype, and not superseded. One that isn't
registered fails the run, naming it, so it must be registered first. It's
allowed in `creates`, a creates file's lines and `updates`, and refers to an
entry only, never creates one.

A create of an entry registered already fills the entry's empty fields, and a
fact that differs is refused (ADR 0115). `fills` names fields that only fill:
where the entry has a value, it keeps it and the create goes ahead. The imports
give organisms this way, by their NCBI Taxonomy ID, so a file with a taxon's
old name still imports
([ADR 0140](../docs/adr/0140-an-organism-is-a-taxon-by-its-ncbi-taxonomy-id.md)):

```json partial
{
  "type": "iki/core.Organism",
  "key": "taxon:9606",
  "values": { "taxon_id": 9606, "scientific_name": "Homo sapiens" },
  "fills": ["scientific_name"]
}
```

### Receiving a delivery

A create can receive a delivery by declaring `receive_into`, a single required
input holding a storage container that accepts the new record's type. The
created type declares `amount` and `storage`. The command includes the
starting amount and the reason for receipt alongside the create's values.

```json partial
{
  "type": "lab/inventory.StockLot",
  "values": { "lot_number": "L-12" },
  "receipt": { "amount": { "value": "10", "unit": "mg" }, "reason": "Delivery D-42 line 1" }
}
```

The input supplies the destination. A receipt may give a `position` such as
`A1` within a grid and a `confirmation` for a required barcode scan. The
storage service checks the launcher's permission, the lot's identity and
the destination at commit. The starting amount, placement and any updates
to the order commit in one transaction. Each received lot must be fresh and
created inline. A unique delivery-line field can prevent duplicate receipts.

### Creates in a file

`creates` holds at most 10,000, and `output.json` at most 2.5 MB. A command
that makes more (an import of a million sequences, say) writes them to a file
in `IKI_OUT_DIR`, one create per line as an item of `creates` is (JSON
Lines), and names it in `creates_file`
([ADR 0056](../docs/adr/0056-bulk-imports.md)):

```json
{ "apiVersion": "iki/v1", "kind": "RunOutput", "creates_file": { "$file": "creates.ndjson" } }
```

`creates` can come with it, for the few the lines refer to, such as the
organisms a million sequences are from. Iki writes those first, and a line's
ref field gives one as `{"$create": "<key>"}`.

The worker uploads it with the run's other files. Iki then checks every line,
a chunk at a time, going on from where it was if it's interrupted, and writes
them all in one transaction, or none: nobody sees half an import. A line's
problems point at `#/creates_file/<line>`, counting from 1. Lines can't
attach files, refer to one another, give `fills`, or refer to a create in their
identity fields (give those in `creates`), and a job that runs several runs at
once can't give a creates file. Webhooks hear of an import once, as
`entity.imported`, not `entity.created` for each entity. A file holds at most
100 million lines. Each line can be up to 32 MiB before parsing, excluding
the newline. This assumes the task container's default 1 GiB memory limit.
A longer line stops the whole import, even at the end of the file. For large
data, attach a file to the run using an inline `creates` item.

### Batches and packing

Launching an action on several entities at once makes a batch
(`BAT-000123`) of runs, one for each
([ADR 0055](../docs/adr/0055-batches-and-packing.md)). An action that's
`batchable: N` runs up to N of a batch's runs in one job: its one input
lists all their entities, and `pack` says which is whose:

```json partial
"pack": [
  { "run": "…", "hrid": "RUN-000123", "entity": "…" },
  { "run": "…", "hrid": "RUN-000124", "entity": "…" }
]
```

Iki splits the output back into each run's own: updates by their `entity`,
new entities by their `derived_from` (which a packed job must give), and
messages by their `entity` (one without goes to every run). Metrics go to
every run. Each run's part is then checked and written on its own, so one
entity's bad result fails only its run. To fail one entity and go on with
the rest, report an `error` message about it.

### Seeds, reuse and Reproduce exactly

Every run gets a seed, as `IKI_SEED` and `run.seed` in `input.json`
([ADR 0057](../docs/adr/0057-reuse-reproduce-exactly-and-seeds.md)). A
command that uses random numbers should seed them from it: a run reproduced
exactly gets the same seed again. A packed job's command gets its first
run's.

An action that's `deterministic: true` promises that its results depend only
on its plugin's commit, its params, its plugin's settings and its inputs at
the revisions it reads. Its runs can then be reused: launching one identical
to a run that succeeded, which the launcher can read, ends at once with that
run's results (`reused_from`), and runs nothing. Launch with `reuse: false`
to run it anyway. Don't declare it for an action that fetches what may
change, or whose results depend on an unpinned clock or the machine.

`POST /runs/{ref}/reproduce` runs any run again exactly: the same commit,
params, settings, seed and input revisions. It writes nothing: its
`reproduction` says whether its results (creates, updates, the creates file
and metrics; files by their content) and environment build match the
original's, and where they differ.

### Typed Python actions

Use `iki_action` to read the run and build its output. To check input keys
and value types in an editor or with mypy, generate a module for the action:

```sh
iki plugin stubs assign_storage . --output scripts/assign_storage_types.pyi
```

The generated module uses the same checked input projection as launch
checks. Each input's `Input_<name>_Values` includes the declared type's
inherited fields that the worker receives, including fields implied by
roles and `include`. Code that depends on the extra fields of a specific
subtype can still check that subtype at runtime. Use `.get()` for record
values. A pinned revision may lack a value, and a direct registry entry can
omit fields that belong to a project's record. Row dictionaries carry all
their cells, with `None` for an empty cell.

`Params` distinguishes omitted optional params from required and defaulted
params. `Settings` includes deployment-required, defaulted, and
action-required settings. Other setting keys may be omitted. File and
reference values in input records are IDs as strings. Use `run.file()`
when reading a file by ID.

Keep the stub import under `TYPE_CHECKING`. The type checker understands
`TypedDict` and `NotRequired` from Python 3.11 and later. The action
still runs anywhere the vendored helper runs.

```python
from typing import TYPE_CHECKING, cast

import iki_action as iki

if TYPE_CHECKING:
    from assign_storage_types import Input_sample_Values, Params


def store(run: iki.Run) -> iki.Output:
    sample = run.input("sample")
    values = cast("Input_sample_Values", sample["values"])
    params = cast("Params", run.params)
    if values.get("storage"):
        raise iki.Refused(f"{sample.hrid} is stored already.")
    out = run.output()
    out.update("sample", sample, {"storage": params["location"]})
    return out


if __name__ == "__main__":
    iki.main(store)
```

## Action tests

A plugin's `tests/` directory holds fixtures for its actions
([`action-test/v1`](src/iki_spec/schemas/action-test/v1.json),
[ADR 0093](../docs/adr/0093-plugin-action-tests-run-fixtures-through-the-worker.md)).
`iki plugin test` runs each as a worker would and compares what it writes:

```yaml
apiVersion: iki/v1
kind: ActionTest
name: haemoglobin_alpha
action: compute_properties
inputs:
  protein:
    - values: { sequence: MVLSPADKTNVKAAWGKVGAHAGEYG… }
expect:
  output:
    updates:
      protein:
        - values: { length: 142, isoelectric_point: 8.72 }
  tolerance: 1.0e-6
```

- `params` and `settings` are given as a person and a deployment would
  give them; settings left out take their defaults.
- Each input is a list of entities, by their `values`, and optionally
  their `hrid` and `type` (a subtype of the input's). An input that takes
  one entity can take several for a batchable action: they're packed as
  the server packs runs.
- An entity of an input `derived_from` another takes `derived_from: true`
  when it was made from that input's entity, as Iki would have checked at
  launch; its input then says so (`not-derived` for an input that isn't).
  Leave it out to test what a run does with one Iki didn't say so of.
- For an input that includes references, an entity's `included` gives the
  entities each names, in the same form:
  `included: { chains: [{ values: { sequence: EVQ… } }] }`. Each gets
  an ID, which the reference holds; for a list of rows' references
  (`components.part`), each row's, in order.
- `upgrade: true` marks a fixture with complete records for
  `iki plugin test --upgrade-from`. Its inputs and included records are
  created in the earlier build. The probe prefers marked fixtures from
  the earlier commit. A plugin can supply current marked fixtures for
  commits whose worker fixtures describe partial input snapshots (ADR 0094).
- On a marked fixture, `after` gives the values a migrated sample must hold.
  For example, `after: { sample: [{ notes: S1 }] }` checks the first and only
  record of the `sample` input. Give one field map per record of each input
  named in `after`. Values are compared exactly.
- For a request, an entity's `request` gives its sides, as the server does:
  `request: { asking_project: { slug: oncology-discovery, name: Oncology discovery } }`.
  Its `service` is the test's project unless given (null for a request
  not sent yet).
- An input `from_project` is given as any other.
- `files` names files in the plugin. A value or param uses one as
  `{"$file": "name"}`.
- `expect.output` is compared by what it gives: every key in a mapping,
  every item of a list in order, numbers within `tolerance` (relative,
  1e-9 unless given). With `expect.error`, the run must fail, and its last
  `::error` line must contain that text.

The run input has fixed IDs and seed, so a deterministic action writes the
same every time. Every output is also checked against `run-output/v1`, and
against the fields and types its action declares it changes.

## Record tests

A `kind: RecordTest` document in `tests/` exercises the installed plugin
through Iki's server. `iki plugin test` builds the plugin with its resolved
dependencies and runs the scenarios in a scratch PostgreSQL database.
Each scenario gets its own project and is rolled back before the next one.
An action fixture checks the worker's proposal. A record scenario checks
the effects of a person creating, editing, changing state or signing.
[ADR 0391](../docs/adr/0391-plugin-record-tests-run-in-the-server.md)

```yaml
apiVersion: iki/v1
kind: RecordTest
name: submit_inspection
people:
  analyst: { project_role: editor, roles: [acme/inspections.analyst] }
  reviewer: { project_role: viewer, roles: [acme/inspections.reviewer] }
steps:
  - do: create
    as: analyst
    record: inspection
    type: acme/inspections.Inspection
    values: { reading: 1 }
  - do: edit
    as: analyst
    record: inspection
    values: { reading: 0 }
    expect:
      error: { code: invalid, rule: positive }
      revision: 1
      values: { reading: 1 }
  - do: state
    as: analyst
    record: inspection
    field: status
    state: submitted
    expect:
      revision: 2
      author: analyst
      values: { status: submitted }
      notifications: { acme/inspections.Inspection.submitted: [reviewer] }
```

- `name` is unique among the plugin's tests. When omitted, it comes from
  the filename and, in a multi-document file, the document number. Use
  `description` to explain the scenario.
- Give each of `people` an alias, a `project_role` (`admin`, `runner`, `editor`
  or `viewer`), and any fully qualified lab `roles`.
- For records that need a review choice, add `review` at the top level.
  Map the qualified record type to its `procedure` (for example,
  `acme/inspections.spot_check@1`), `flow` and `binding` of procedure slots to
  installed lab roles.
- Each of the ordered `steps` names the person acting in `as` and the
  `record` by alias. A `create` step introduces the alias, with its qualified
  `type` and `values`. An `edit` step gives the values to change.
  Use `{ $record: earlier_alias }` for a reference or `{ $person: reviewer }`
  for a person field. Both forms also work in expected values.
- A `state` or `sign` step takes the state `field` and the target `state`.
  Give a `reason` when the declaration requires it. Create and edit steps
  can give `hold_reason`. A sign step can give a zero-based `index` for a
  signature slot. Iki uses synthetic reauthentication with the real signing
  service. It verifies the record signature without contacting an identity
  provider.
- Omit `expect` for an operation that just needs to succeed. To expect a
  refusal, give `error.code` as `invalid`, `guard_refused`, `forbidden`,
  `signatures_required` or `refused`. Optionally name the `rule` for invalid
  values, the `guard` for a refused state change, or a substring of the
  `message`. Signed transitions can report `refused` with the guard's
  message.
- `expect.values` compares just the named fields. `revision` checks the
  current revision number and `author` checks who wrote it, including
  after an expected refusal. `signature` checks a sign step's recorded
  meaning (such as `approval`) and verifies the signature for its actor.
- `expect.notifications` maps a kind (`plugin.Type.notification_name`) to
  the exact set of people it told during that step. Use an empty list to
  assert nobody was told. Iki reads the server's notification audit for that
  step. Email delivery and background job execution are outside this test.

## Bundles

A bundle carries entities from one project of one deployment to another,
with every revision, the files they name, who made them and the runs that
did
([ADR 0096](../docs/adr/0096-bundles-carry-entities-between-deployments-with-their-history.md)).
Its selection may be the whole project
([ADR 0378](../docs/adr/0378-a-whole-project-moves-in-its-bundle-with-its-history.md)).
It's a `.tar.gz` of `bundle/v2`
([ADR 0397](../docs/adr/0397-a-bundles-parts-stay-bounded-however-large-its-project.md)),
with a bounded manifest and streamed members. The signed manifest gives
the NDJSON order for that archive. A project or selection has this layout
(see the [format index and examples](../docs/stored-formats.md)).

```text
bundle.json        # the format (bundle/v2), who, when, why, the plugins and schema versions, each NDJSON member's SHA-256
bundle.json.sig    # the source deployment's Ed25519 signature of bundle.json
types.ndjson       # each type its records and entries are of: every field by its path, its kind, label and unit (ADR 0415)
people.ndjson      # each person a record names, and what their identity provider vouched for (ADR 0382)
agents.ndjson      # agents that acted for them (ADR 0072)
files.ndjson       # the files revisions name, and their SHA-256
entries.ndjson     # the registry entries its records are of, with their values (ADR 0115)
entry-history.ndjson  # a line per revision of each entry whose history goes, with the tables it changed (ADR 0378)
entities.ndjson    # each entity
entity-history.ndjson # a line per revision of each entity, 1 first, with each table it changed and its values
outside.ndjson     # the records, files and runs it refers to that aren't in it
runs.ndjson        # the finished runs that made or changed them: inputs, attempts with their logs and outputs, lineage
signatures.ndjson  # their electronic signatures, as signed, and what was done to their history since (ADR 0148)
# optional history members listed below
contents.ndjson    # each member after it, in order, with its SHA-256 and size
blobs/sha256/<sha> # the bytes of Iki's own files, once each
```

`bundle.json` lists each NDJSON member in the order the archive holds them,
`contents.ndjson` last, and `contents.ndjson` lists every member after it, in
ascending order of path: so the one signature covers every byte. A record's
revisions are consecutive lines of its history member, numbered from 1, in the
order its records are listed. A reader refuses an archive whose members
disagree with its signed lists or whose format it cannot read.

An inspection pack uses the same envelope and signature. After
`bundle.json` and `bundle.json.sig`, it carries these members in order.

```text
types.ndjson
entities.ndjson
entity-history.ndjson
signatures.ndjson
people.ndjson
agents.ndjson
files.ndjson
inspection.ndjson  # the selected revisions and their PDF paths
contents.ndjson
blobs/sha256/<sha>
copies/<id>-<revision>-<number>.pdf
```

In a project or selection, optional members may follow the signatures (ADR 0378), before
`contents.ndjson`: each is one more `<name>.ndjson` of a kind of history,
listed in `bundle.json` with its SHA-256 and size and counted under its name. A bundle without one has nothing of that
kind. A bundle that carries notebook content carries its numbered edits.
One without them can be read and checked, but not imported.

```text
audit.ndjson       # the source's audit events about what goes, or all of a whole project's: kept as provenance, never in the importer's audit log
comments.ndjson    # each comment thread on its records: its pin and anchor, every message's versions, each naming its audit event, and mentions
amounts.ndjson     # each entity's amount and every movement of its ledger
storage.ndjson     # each container's grid, each entity's place and custodian, every storage event
requests.ndjson    # each request it sent or was sent, whole: links, lines with every state change and result, receipts with their observations
intakes.ndjson     # what it takes as a service and from whom, and each service that takes requests from it
reconciliations.ndjson # each count of its containers: what was recorded, scanned and decided, with every observation
procedures.ndjson  # the review procedure versions its records are pinned to, each with its definition, app-composed ones whole, with the project's choices
assignments.ndjson # who is to sign each review stage of its records, by whom they were named, by when, and where it stands
folders.ndjson     # the project's folders, or those holding what goes, each after its parent
folder-placements.ndjson # each entity placed in a folder, a line each, by folder and ordinal
edits.ndjson       # every saved edit and checkpoint of its notebook entries, in order
snapshots.ndjson   # the run snapshots its notebook entries pinned, each with its SHA-256
captures.ndjson    # the result tables its notebook entries submitted, each row with the record it made
steps.ndjson       # the bench work done from its entries' steps, or by drawing from its records for another project's
searches.ndjson    # a whole project's saved searches, each its owner's
dashboard.ndjson   # the app a whole project's page opens with, one of its records
calculations.ndjson # the calculations a whole project's Admin turned off, or on again
triggers.ndjson    # a whole project's triggers, on or off
trigger-firings.ndjson # every settled firing of a trigger, a line each, by trigger and ordinal
mappings.ndjson    # a whole project's saved spreadsheet mappings
spreadsheets.ndjson # a whole project's committed spreadsheet imports, each naming its workbook and run
collections.ndjson # a whole project's instrument collection rules: each with its editions, then what it collected, watched and flagged
```

[`bundle/v2`](src/iki_spec/schemas/bundle/v2.json) is `bundle.json`'s
schema, and its `$defs` are the NDJSON members' lines.

A bundle says what its values mean
([ADR 0415](../docs/adr/0415-a-bundle-describes-the-types-its-values-are-of.md)).
`types.ndjson` has a line for each type its records and registry entries
are of, from the exporting deployment's compiled declarations. It lists each
table a record's history names, with every field the table has had, removed
ones included. Each field is named by its path: `concentration`, then
`masses[]` for a list's items and `assignments[].concentration` for a list
of rows' cell. Each gives its kind and label, a quantity's UCUM unit, a
reference's targets, a file's media types, an enum's codes with their
labels, a state field's states with who sets each and what it needs and
locks, and a `json` field's JSON Schema. `procedures.ndjson` carries each
review procedure version's definition, a plugin's too, to be read: only its
plugin installs it. So a value reads with its label and unit from the bundle
alone:

```text
types.ndjson:          {"type":"acme/protein.Lot", "tables":[{"table":"acme/protein.Lot","fields":[…,
                         {"path":"inputs[].volume","kind":"quantity","label":"Volume","unit":"mL"}, …]}]}
entity-history.ndjson: {"record":"…", "tables":[{"table":"acme/protein.Lot",
                         "values":{"inputs":[{"volume":0.25, …}], …}}]}
reads:                 Inputs: Volume = 0.25 mL
```

A quantity's unit is named by the same path wherever a bundle names one:
each plugin's `units` in `bundle.json`, a signature's content
(`iki/signed-content/v3`), and the import's check that each unit is the same
where it's imported. An import needs each type at the same schema version
there. Where the target's is later, upgrade the deployment the bundle is from
to the release the target runs, then export it again.

`bundle.json` names the public key that signed it (`source.key`), and
`signing_keys` lists each key that signed its electronic signatures or
vouches for their `since`
([ADR 0425](../docs/adr/0425-every-signing-key-is-kept-with-its-dates.md)).
Each of the source's own keys has when it was made (`made_at`) and
retired (`retired_at`, null if it still signed when the bundle was
written). A key of another deployment it
trusts has no dates there: that deployment's own bundles give them. The
source keeps every key it signed with, of both kinds, with its dates, and
lists them at `GET /api/v1/signing-keys`, so a bundle signed before a
rotation is checked against the key that signed it.

A revision's `user` and an audit event's `actor` point to a person by ID.
The revision's `user_name` and `user_email`, the event's `actor_name` and
`actor_label`, and each one's `project_name` give the labels at the time
of the change. Absent or empty labels are unknown. In inspection packs,
`current` on a person's line marks the name and email as current.
`inspection.ndjson` ties each audit line to its person and agent by
`actor_id` and `agent_id`, with the channel in `via`. The pack includes
the agents its evidence names in `agents.ndjson`.

A person's line says how the source knew them
([ADR 0382](../docs/adr/0382-people-move-by-what-their-identity-provider-vouched-for.md)):
the provider that verified their address (`email_verified_by`), whether a
personal install's owner typed it (`email_typed`), and the IDs providers gave
them (`identities`). The importing deployment matches them by an ID the same
provider gave them, then by an address verified on both sides; anyone else by
the email mapping its admin reviews, or as a placeholder. A line from before
these fields counts as unverified.

Each fact of what goes is written as the target reads it
([ADR 0412](../docs/adr/0412-a-bundle-carries-each-fact-of-what-it-moves-as-the-target-reads-it.md)).
A revision's `changed_fields` and `state.field` are named as it was written,
and `renamed` gives each name a plugin's migration has changed since with its
name now ([ADR 0148](../docs/adr/0148-a-signature-reads-its-record-through-what-migrations-did-since.md)),
which an import stores. A record's first revision keeps the identity as given
where it's spelled other than its entry's (`submitted`), and a record that
moved names the entry it held before (`moved_from`).

A run names the image it ran in by digest (`environment_image`), never the
secret it was pulled with. Each input and inclusion of a record of a
registry entry names the entry revision it read (`entry`: the entry, the
revision's number and its ID), and each effect the entry revisions it made.
An import maps those IDs to the entry's history there; a run that read a
revision no history there holds lists it in `unpinned`, and isn't reproduced
exactly there. Each attempt gives the names of the secrets its worker was
given, the labels its worker had, the bytes of log it sent and the attempt
it resumed, if any. A run the source had imported itself carries `origin`:
the deployment it ran at by label, ID and HRID, each it came through since,
and what it read there that didn't come, so each move keeps where it ran
first.

Every column of every table a bundle carries is written in its line, or
listed in `iki_server/bundles/coverage.py` as rebuilt by an import or the
deployment's own, with why: a test checks each against this schema.

### Reconciling the audit log

Every audit event reaches the `iki.audit` log stream once it commits
([ADR 0025](../docs/adr/0025-append-only-audit-log-and-database-roles.md)),
and a lab keeps its own copy of the stream outside Iki. A copy can be
reconciled with a bundle or with the database, by event ID
([ADR 0423](../docs/adr/0423-a-copy-of-the-audit-log-reconciles-by-event-id.md)).

- **Each line carries the event's digest.** `event_sha256` is the SHA-256,
  in hex, of the event's RFC 8785 canonical JSON as `audit.ndjson` carries
  it: `id`, `occurred_at`, `action`, `actor`, `actor_label`, `actor_name`,
  `project_name`, `agent`, `via`, `target` (`type`, `id`, `label`), `data`
  and `request_id`. A line gives each of them: `audit_id`, `occurred_at`
  (the database's time), the message (`event`) as the action, `actor_id`,
  `actor`, `actor_name`, `project_name`, `agent_id`, `via`, `target_type`,
  `target_id`, `target`, `data` and `request_id`. An absent or null string
  is empty, and absent `data` is `{}`. The client's address and OAuth
  client are on the line too, outside the digest, as a bundle never carries
  them.
- **A bundle says which events it carries.** `bundle.json`'s `audit` gives
  its `scope`, when its one read of the database began (`through`, by the
  database's clock) and how many lines `audit.ndjson` has (`events`). With
  `scope` `project`, an event is in scope if its `project_id` is the
  bundle's project, or its `target_id` is a line's `id` in
  `entities.ndjson`, `entries.ndjson` or `runs.ndjson`. With `selection`,
  only the target counts, and `folders.ndjson` and `reconciliations.ndjson`
  count too.
- **The comparison goes by event ID.** Lines of `audit.ndjson` that name a
  `deployment` were recorded by another deployment, whose own copy
  reconciles them. Of the rest and the copy:
  - an event on both sides is **matched** when the copy's line digests to
    its own `event_sha256` and that is the event's digest. Otherwise it's
    **changed**, as is an event the copy has twice with different digests;
  - an event the bundle has and the copy doesn't is **not in the copy**;
  - an event in scope that the copy logged (its `timestamp`) before
    `through` and the bundle doesn't have is **missing**. One logged then
    or later may have committed after the read, so it's **later**, not a
    discrepancy.
- **The same comparison holds for the database.**
  `iki-server reconcile_audit COPY` compares every event that occurred from
  the copy's first event to its last, or from `--from` to `--to` inclusive,
  optionally one `--project`'s. `iki bundle reconcile BUNDLE COPY` compares
  a bundle, offline.

## YAML

Manifests are read as YAML 1.2: only `true` and `false` are booleans, so
`no`, `on` and `yes` stay text, and `010` is ten. Duplicate keys, aliases
(`*name`), merge keys (`<<`), tags (`!!python/…`) and files over 1 MiB are
refused, so what is reviewed is what Iki reads.

## Problem codes

Every problem has a stable `code`, shown in brackets and in `--format json`:

<!-- prettier-ignore -->
| Code | Where it applies |
| --- | --- |
| `yaml-syntax`, `yaml-duplicate-key`, `yaml-alias`, `yaml-merge-key`, `yaml-tag`, `yaml-key` | The YAML itself |
| `file-too-large`, `not-utf8`, `unreadable-file`, `symlink`, `not-a-mapping` | The file |
| `missing-plugin-manifest`, `duplicate-plugin-manifest`, `wrong-file`, `misplaced-manifest`, `not-a-directory` | Where manifests are |
| `missing-api-version`, `unsupported-api-version`, `missing-kind`, `unknown-kind` | A manifest's header |
| `missing-iki`, `iki-version`, `iki-range`; `deprecated-key` (warning), `provisional-key` (notice) | The Iki it works with |
| `schema` | Anything the JSON Schemas catch |
| `unqualified-name`, `reserved-namespace`, `unqualified-dependency`, `unqualified-reference`, `reserved-name`, `name-too-long`, `duplicate-table`, `column-conflict` | Names |
| `unknown-role`; `duplicate-role-label` (warning) | Lab roles |
| `starter-governs`, `unknown-procedure`, `unknown-flow` | Starters |
| `extends-list`, `list-field-reserved`, `list-refers-to-entry`, `list-among-types`, `list-extension-record-field`, `list-option-twice`, `list-label-twice`, `list-option-incomplete`, `list-option-unknown`, `list-option-value`, `reads-curated-fact`, `include-curated-fact`; `list-code-in-expression` (warning) | Lab lists |
| `row-role-not-enum`, `row-role-optional`, `unknown-row-role`, `unknown-row-field`, `row-role-not-reference`, `row-role-type-not-allowed`, `row-id-field` | Lists of rows |
| `state-initial`, `state-removed`, `unknown-state`, `state-unreachable`, `state-signatures`, `state-on-edit`, `state-field-in-extension`, `state-field-in-list` | States |
| `rule-kind`, `rule-field`, `rule-while`, `rule-within-registry`, `rule-shadows-parent`, `rule-name-taken`, `invalid-expression`, `expressions-unchecked`; `same-condition-rule-and-guard` (warning) | Rules and guards |
| `assignment-not-people`, `assignment-without-states`, `due-not-a-date`, `due-in-registry`, `person-in-registry` | People in records |
| `event-field`, `event-values`, `event-where`, `event-in-registry`, `event-not-a-request`, `event-no-identity` | Selecting events |
| `notification-recipients`, `notification-message`, `notification-shadows-parent`; `notification-repeats-ready` (warning) | Notifications |
| `service-field-inherited`, `service-field-refers`, `service-field-unique`, `service-field-immutable`, `service-field-required`, `request-sends-not-a-reference`, `request-sends-service-field`, `request-with-identity`, `request-redeclared`, `result-with-identity`, `result-is-a-request`, `result-request-not-a-request`, `work-item-request-not-a-request`, `result-released-by-review`, `result-released-missing`, `made-field-declared`, `draws-received-twice`, `draws-received-in-registry`, `result-released-without-states`, `result-released-initial`, `result-release-on-edit`, `result-release-lock` | Requests between projects |
| `amount-unit`, `amount-unit-field`, `amount-concentration`, `amount-aliquots`, `amount-twice`, `amount-on-identity`, `holds-without-amount` | Amounts |
| `holds-lifted-by-not-set-by`, `holds-unlifted`, `holds-blocks-without-an-amount`, `holds-blocks-book-not-bookable`, `holds-widened`, `derived-from-input`, `holds-not-holdable`, `holds-from-not-derived`, `updates-hold` | Holds |
| `role-field`, `role-rebound`, `residues-unbound`, `reads-unknown-field` | Roles and what a run reads |
| `refines-unknown-field`, `refines-own-field`, `refines-wider`, `refines-computed`, `refines-not-enum`, `refines-not-a-number`, `refines-not-whole`, `refines-default`, `refines-default-outside`, `refines-not-a-reference`, `refines-not-rows`, `refines-drops-role` | Narrowing an inherited field |
| `unknown-group`, `duplicate-group`, `group-name-taken`, `include-collision`, `include-cycle`, `include-unknown-field`, `include-row-flag`, `group-rules-in-row`, `group-not-a-row`, `group-unpinned`, `group-version` | Field groups |
| `duplicate-type`, `unknown-type`, `extends-cycle`, `field-shadows-parent` | Types |
| `missing-hrid`, `hrid-on-abstract`, `duplicate-hrid-prefix`; `reserved-hrid-prefix` (warning) | HRIDs |
| `unknown-field`, `identity-type`, `identity-not-fixed`, `identity-not-required`, `identity-removed`, `identity-inherited`, `identity-redeclared`, `identity-under-concrete`, `registry-without-identity`, `registry-on-identity`, `registry-fact-free-text`, `registry-refers-to-record` | Identities |
| `computed-with-default`, `computed-required`, `computed-immutable`, `computed-unique`, `computed-registry`, `computed-kind`, `computed-reads`, `computed-cycle`, `invalid-default`, `min-above-max`, `invalid-pattern` | Field options |
| `unsupported-index`, `index-needs-max-length`, `link-not-https`, `link-without-value`, `link-unknown-placeholder` | Indexes |
| `unknown-unit`, `display-unit-mismatch` | Units |
| `unknown-format`, `format-conflict` | File formats |
| `writer-memory`, `writer-format-dependency`, `writer-active-format`, `writer-format-extension`, `writer-module`, `writer-digest`, `writer-rejected`, `writer-dependency`, `unknown-writer`, `unknown-role`, `export-field`, `export-role-missing` | Writers and their exports |
| `file-too-large`, `invalid-json-schema`, `display-title` | Files, JSON fields and titles |
| `extends-builtin`, `extension-of-own-type`, `duplicate-extension`, `extension-field-conflict`, `extension-field-required` | Extensions |
| `extension-field-prefix` | An active extension field is outside its plugin's namespace. A notice for legacy lab extensions and an error when the extension opts in. Iki-owned extensions may use short names and must respect other plugins' prefixes. |
| `reserved-extension-field-name` | A field declared outside an extension uses an extension namespace. A notice for lab plugins and an error in Iki-owned manifests. |
| `undeclared-dependency`, `dependency-not-available`, `dependency-invalid`, `dependency-is-self`, `dependency-cycle`, `dependency-version`, `dependency-plugin-version`, `dependency-unpinned` (warning) | Dependencies |
| `setting-policy`, `required-with-default`, `setting-looks-secret` (warning), `unknown-setting`, `missing-setting`, `invalid-setting`, `settings-file`, `setting-needed` (warning) | Settings |
| `missing-lockfile`, `not-a-lockfile`, `lockfile-documents`, `duplicate-plugin`, `unqualified-name`, `reserved-namespace`, `first-party-source`, `test-only-source`, `core-is-builtin`, `missing-source`, `mixed-source`, `purged-source`, `missing-sha`, `path-outside`, `absolute-path`, `missing-settings-file`, `hrid-override-core`, `hrid-override-unlisted` | Lockfiles |
| `duplicate-action`, `duplicate-name`, `param-looks-secret` (warning), `max-needs-many`, `input-schema-unsatisfied`, `batch-needs-one-input`, `batch-keeps-artifacts`, `batch-checkpoints`, `timeout-too-long`, `duplicate-software`, `from-project-one` | Actions |
| `creates-abstract`, `match-on-unknown-field`, `match-on-not-unique`, `unknown-input`, `updates-cel-computed`, `updates-immutable`, `updates-state`, `action-does-nothing` | What actions write |
| `unknown-environment`, `tier-not-supported`, `lifecycle-wrong-tier`, `gpu-wrong-tier`, `self-hosted-secrets`, `self-hosted-network`, `reserved-secret`, `absolute-path-on-backend`, `missing-file` | Where actions run |
| `network-unknown-setting`, `network-setting-not-hostname`, `requires-unknown-setting`, `requires-setting-always-set` (warning), `deterministic-with-network`, `retries-deterministic-failure` (warnings) | Reuse and retries |
| `self-hosted-apis`, `api-in-network`, `api-credential-is-secret`, `api-credential-header`, `webhook-needs-header`, `webhook-header`, `webhook-secret-is-credential`, `api-status-twice`, `api-polls-too-often`, `api-job-timeout`, `unknown-api`, `batch-parks`, `deterministic-with-api`; `unused-api` (warning) | Outside APIs |
| `workflow-unknown-input`, `workflow-unknown-param` | The step names an input or param the action does not declare. |
| `workflow-input-missing`, `workflow-param-missing` | The step omits an entity source or a required param value. |
| `workflow-wrong-type` | The wired entity source or workflow param has an incompatible declaration. |
| `workflow-input-ignored` | A workflow input uses a key that only has an effect on action inputs. An advisory notice. |
| `workflow-unknown-action`, `workflow-unknown-reference`, `workflow-unknown-step`, `workflow-many-into-one`, `workflow-each-takes-many`, `workflow-unknown-metric`, `workflow-condition-type`, `workflow-condition-each`, `workflow-invalid-param`, `workflow-cycle`, `duplicate-workflow`, `workflow-input-from-project` | Other workflow problems. |
| `trigger-unknown-action`, `trigger-unknown-input`, `trigger-input-ambiguous`, `trigger-input-missing`, `trigger-wrong-type`, `trigger-unknown-param`, `trigger-invalid-param`, `trigger-param-missing`, `trigger-type-missing`, `trigger-related-one`, `trigger-related-is-input`, `trigger-schedule-missing`, `trigger-schedule-invalid`, `trigger-schedule-never`, `trigger-timezone-unknown`, `duplicate-trigger`, `trigger-input-from-project`, `trigger-runs-calculation` | Triggers |
| `keeps-unknown-input`, `keeps-not-updated`, `keeps-updates-other`, `keeps-input-missing`, `keeps-param-missing`, `keeps-not-backend`, `keeps-not-deterministic`, `keeps-creates`, `keeps-reaches-out`, `keeps-read-not-included`, `keeps-reference-unread`, `keeps-read-state`, `keeps-read-written`, `keeps-read-not-sent`, `keeps-recheck`, `calculation-cycle`; `keeps-reads-undeclared` (from `iki plugin test`) | Calculations |
| `duplicate-component`, `element-twice`, `component-too-big`, `missing-file`, `unreadable-file`, `symlink`, `slot-needs-entities`, `slot-twice`, `home-not-personal`, `tab-on-every-record`, `unknown-operator`, `unsortable-field`, `unknown-context`, `context-misplaced`, `search-too-big` | Components |
| `duplicate-environment`, `environment-needs-image`, `environment-needs-packages`, `unused-packages`, `unused-image` and `unused-environment` (warnings) | Environments |
| `requirements-unpinned`, `requirements-include`, `conda-not-explicit`, `conda-unpinned`, `conda-lock-name`, `runtime-not-installed`, `helm-needs-wasmtime` | Pinned packages |
| `volumes-wrong-tier`, `overlapping-mounts`, `volume-needs-setup`, `setup-calls-api`, `setup-fills-nothing` (warning) | Volumes and setup |
| `not-a-test`, `duplicate-test`, `unknown-action`, `unknown-param`, `missing-param`, `unknown-input`, `missing-input`, `input-count`, `wrong-type`, `unknown-field`, `unknown-file`, `missing-file`, `unknown-setting`, `not-a-request`, `not-derived` | Action tests |
| `duplicate-template`, `duplicate-binding`, `unknown-kind`, `wrong-provisioner`, `gpu-wrong-tier`, `limit-needs-persistent`, `fallback-without-spot`, `root-disk-too-small`, `volume-strategy-unsupported`, `fast-restore-wrong-strategy`, `volume-option-kubernetes-only`, `snapshot-class-wrong-strategy`, `mixed-currencies`; `unpriced-template` (warning) | Compute templates |
| `unknown-environment`, `unknown-template`, `template-wrong-tier`, `template-too-small`, `action-does-not-fit`, `volume-strategy-missing`, `volume-strategy-access`; `lifecycle-unbound`, `unbound-environment` and `unused-template` (warnings) | Bindings |
| `unknown-api`, `unknown-usage`; `unpriced-api` (warning) | Prices of outside APIs |
| `migration-syntax`, `migration-import`, `migration-unknown-name`, `migration-shape`, `migration-core-dependency`, `migration-newer-iki`, `migration-iki-range` | [Migrations](#whats-checked) |
