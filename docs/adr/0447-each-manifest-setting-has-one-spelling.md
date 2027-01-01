# 0447. Each manifest setting has one spelling

- Status: Accepted
- Date: 2026-12-31
- Amends: [0388](0388-plugin-keys-identify-their-expression-engine.md) and
  [0389](0389-plugin-names-distinguish-review-holds-and-amounts.md)

## Context

The editor, examples and compiler teach the same manifest language.
Before M1 we can update every plugin together. No external plugin needs
a compatibility period.

## Decision

Each setting has one spelling in the source schema. This supersedes the
acceptance of alternative spellings in ADRs 0388 and 0389. A parallel
signature also names its signer with `role`. Validation points to the
authored key and shows how to rewrite it.

The key identifies the meaning in its own context. For example,
`set_by_runs` identifies values written by runs and `computed.cel` gives
an expression evaluated at save time. A trigger takes an `event` and
`literal_params`. Workflow steps keep their parameter bindings.

## Consequences

The compiler translates source keys, display delimiters and literal
dollars to the same stored declarations. Existing migrations, procedure
pins and compiled readers keep their meaning. The
[manifest reference](../../spec/README.md#manifest-settings) lists the
keys authors use.
