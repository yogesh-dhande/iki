# 0388. Plugin keys identify their expression engine

- Status: Accepted
- Superseded in part by [0447](0447-each-manifest-setting-has-one-spelling.md) for accepted source spellings
- Date: 2026-12-12
- Refines: [ADR 0294](0294-a-manifest-says-each-thing-one-way.md) and
  [ADR 0383](0383-plugin-contracts-keep-their-meaning-across-releases.md)

## Context

A notification can use `{{ now }}` in a search and `{{ instrument }}` in
its title. A rule's message uses the same delimiters for CEL, and a
referrer set uses `where` for a CEL predicate. These expressions need
different contexts and checks.

## Decision

Keep structured `where` for component searches and event matching. A
comparison takes a literal `value` or `value_from: now` for a clock
value. Component searches can also take `value_from: me` or
`value_from: entity` where the viewer or tab's record is available.
Use `where_cel` for a CEL predicate on a referrer or an evidence member.

Display titles, printed labels, and notification text use
`title_template`, `label_template`, or `body_template` with
`[[ field or "text" ]]` for display interpolation. The display
formatter keeps its existing value labels, units, and fallbacks.
In new declarations `{{ }}` interpolates CEL in rule, guard, and
launch-check messages.

A trigger's `literal_params` are values. An initial dollar needs no
escape there. Workflow bindings keep their existing reference and
escape syntax.

The compiler accepts each existing v1 spelling and issues an advisory
notice with its preferred spelling. A declaration supplies only one
spelling for a setting. The compiler emits the same stored declarations
for equivalent source forms, including the value of a legacy escaped
dollar. Manifests built with either spelling use the same evaluators.

## Consequences

Authors can tell what evaluates an expression from its key and
delimiters. Saved declarations and the places where their expressions
run keep their interpretation across upgrades.
