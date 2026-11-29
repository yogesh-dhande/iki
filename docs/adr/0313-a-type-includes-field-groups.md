# 0313. A type includes field groups

- Status: Accepted
- Refined by [0319](0319-stability-is-tested-against-its-shelf-life-specification.md): a test result's outcome agrees with its limits
- Date: 2026-11-28
- Extends: [0007](0007-typed-table-per-type-entity-storage.md) (a group's fields are columns of
  the including type's table), [0032](0032-plugin-manifest-spec-v1.md) (a new manifest kind),
  [0282](0282-a-types-records-have-its-effective-declaration.md) (`includes` has a policy, and
  each field says which group it came from)

## Context

A type had one way to reuse fields: `extends`, which says its records are its parent's too.
Concerns that aren't an is-a were declared again in each type that had them:

- The same test result was declared five times under different names. A specification's
  criteria named the tested property `attribute`, a stability protocol's tests and its
  measurements named it `test`, and a release test copied a criterion's `attribute`. Each kept
  `method`, `kind` (numeric or conforms) and a unit, and the results kept a value and whether
  it conformed. "Purity (SEC)" in a specification couldn't be joined to "SEC purity" in a
  stability protocol: the fields had different names, and both were free text.
- The absorbance concentration group (absorbance, path length, dilution, extinction
  coefficient, method) appears in three lot types.

Making these subtypes would be wrong. A measurement isn't a kind of release test; and one
parent per type means a type with two such concerns needs a product of subtypes. Multiple
inheritance would break ADR 0007's one table per type.

The precedent is the one Iki compiles to. A Django abstract model's fields are copied into
each concrete model's own table, and its subclasses get no table of their own. Iki already
does this for lab lists: a `kind: List`'s `code`, `label`, `description` and `position` are
added to its fields before the type is built (ADR 0295), and codegen, history, search and
forms see ordinary fields. Benchling's schema field definitions and LabWare's analysis
components are the lab-system precedents: one test definition, used by every result
template that records it.

## Decision

**A plugin declares field groups**, `kind: FieldGroup`, in `groups/`:

```yaml
apiVersion: iki/v1
kind: FieldGroup
name: TestResult
label: Test result
schema_version: 1
description: A result of one test, and its evaluation against the criterion it was tested to.
includes: [AcceptanceCriterion]
fields:
  value: { type: float, label: Observed value }
  result: { type: enum, label: Conforms, values: [conforms, does_not_conform] }
  outcome: { type: enum, values: [pass, oos], computed: true }
rules:
  typed_result:
    check: 'record.kind == "conforms" ? record.value == null : record.result == null'
    message: A numeric test has a value; a conforming one says whether it conforms.
```

It has a name in its plugin's namespace, shared with the plugin's types (no group and type
share one), a `schema_version`, a label and description, `fields`, `rules`, `annotations`
and `includes` of other groups. A group isn't a type: it has no records, table, HRID or
identity, and nothing refers to it.

**A type includes groups** with `includes:`, and so does a list's row:

```yaml
kind: EntityType
name: Measurement
includes:
  - group: iki/qc.TestResult
    immutable: [test, method, kind, unit, lower, upper, rounding, acceptance]
    computed: [reported, outcome]
    refines:
      test: { required: true }
fields:
  study: { type: ref, to: Study, required: true, immutable: true }

# A list of rows can include one too:
criteria:
  type: list
  items: { type: row, includes: [iki/qc.AcceptanceCriterion], fields: { … } }
```

- **The group's fields are the type's own**, columns of its table, in the group's order,
  before the type's own fields. A group's fields come before those of a group that includes
  it. A type's subtypes have them as they have any of its fields.
- **Names are the group's.** Including a group doesn't rename its fields, so every type with
  a test result calls it `test`, and a search, an export or a join reads one name. A field
  of the type's own, an ancestor's, or another included group's with one of the group's
  names is refused (`include-collision`).
- **An include narrows its fields**, as `refines` narrows a parent's (ADR 0283): `required`,
  fewer `values`, a tighter `min` or `max`, a `default`, fewer reference types `to`. It may
  also make the group's fields `immutable`, or `computed` (set by the type's actions, which
  makes them not required: no person fills them in): `true` for all of them, or a list of
  some. `refines.<field>` may also give one the label and description the type shows. A
  refinement of a field the group doesn't have is refused. A default belongs to where a value
  is first given, so `iki/qc`'s groups have none: a specification's criteria default to a
  numeric test compared rounded, and a result copies what its criterion says.
- **Rules accumulate.** A group's rules are the including type's, checked against the type's
  fields, and named as the type's own rules are: one with another rule's name is refused. A
  row has no rules, so a row can't include a group with rules (`group-rules-in-row`).
- **It's expanded when the plugin is read**, and the built plugin holds the result. Each
  field records the group that declares it (`group`), and the type records every group its
  fields come from, directly or through another, with the version it was built with. The
  effective declaration (ADR 0282) lists them as `includes`, under the policy `accumulate`:
  a subtype's records have every group its ancestors include, and its own. The server,
  codegen, history, search, forms and runs read ordinary fields; the API and the type's page
  say which group a field came from.

**A group is versioned like a type**, and a change to it changes every including type's
table:

- Within its own plugin, a change to a group bumps its `schema_version`, and each including
  type's fields change, so each type's `schema_version` goes up too and the plugin's
  migrations alter their tables. `iki plugin upgrade-test` checks both.
- A group of another plugin is pinned, exactly, under the dependency:
  `dependencies: { iki/qc: { groups: { TestResult: 1 } } }`. The including plugin's
  migrations made its tables for that version, so a range would admit a version whose
  columns its tables don't have. A pin that doesn't match the installed group is refused at
  build, with the version to release the including plugin for (`group-version`), rather than
  by `makemigrations --check` with a missing column.

**Groups don't replace `extends`.** A subtype is still how a type says its records are its
parent's, so that a reference, a search or a run input that names the parent finds them
(Lot, Sequence, Complex, Collection). A group is a shape several types have.

**`iki/qc` holds the shape of a test**, a small plugin that depends on nothing but core,
with three groups:

- `Test`: `test`, what's tested, such as "Purity (SEC)"; `method`, how, with its revision;
  `kind`, numeric or conforms; and `unit`, a numeric result's reporting unit.
- `AcceptanceCriterion`: a `Test` and its limits: `lower` and `upper` as the specification
  states them, `rounding`, and `acceptance` for a conforming test's requirement.
- `TestResult`: an `AcceptanceCriterion` and its result: `value`, `reported`, `result`,
  `observation` and `outcome`.

A specification version's criteria rows include `AcceptanceCriterion`, and a release test
includes `TestResult`, so a criterion's `attribute` is its `test` now. A stability
protocol's tests include `Test`, and its measurements include `TestResult`. `test` and
`method` stay text here: a plate assay's evidence is matched to a criterion by them (its
endpoint and its fit method), and making them a lab's curated vocabulary changes that
matching, with the specification a stability study is tested to.

## Consequences

- Each concern is declared once, with one set of names. A fix to a group reaches every type
  that includes it through the plugin's migrations, and the build says which plugins need a
  release for a dependency's new version.
- A test is called `test` in every type that records one, so a search, an export or a join
  reads one name. Pre-M1, databases are regenerated, so no `attribute` column needs
  migrating.
- Measurements have a criterion's limits and an outcome, which a stability study fills in
  when it is tested to a shelf-life specification.
- A sample's measurements stay rows of their own (an observation as reported, its method in
  words): they aren't tests to a method's criteria.

## Alternatives considered

- **Renames per include.** A group's rules and the type's other declarations would read the
  renamed fields, and the point of one shape, one name to join, search and export by, would be
  lost. A type that needs another name for one of its fields declares the field itself.
- **Subtypes for each combination**, as before. The products multiply, and a measurement
  isn't a release test.
- **Multiple inheritance.** It breaks one table per type (ADR 0007), and a reference to one
  parent would find records of an unrelated one.
- **A range for a dependency's group.** It admits a version the including plugin's tables
  weren't migrated for.
- **A test's own type, which results refer to.** A specification's criterion is its test,
  with limits, so a result copies the criterion it was tested to; a separate test record
  would be one more thing to keep in step with the specification.
