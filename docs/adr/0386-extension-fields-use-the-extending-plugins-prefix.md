# 0386. Extension fields use the extending plugin's prefix

- Status: Accepted
- Date: 2026-12-12
- Refines: [0033](0033-plugin-codegen-and-migrations.md) (extension fields),
  [0113](0113-plugins-are-named-in-a-namespace.md) (plugin identifiers), and
  [0383](0383-plugin-contracts-keep-their-meaning-across-releases.md) (v1 compatibility)

## Context

The API exposes a type's own fields and its extensions' fields under the same
record keys. Separate database tables let plugins manage their own migrations.
They cannot give two values the same key in one record. An extension's
unprefixed name can collide with an unrelated extension or a field its type's
owner adds later.

## Decision

Each lab plugin has a prefix for the active fields it adds to other plugins'
types. Start with its Django identifier, `namespace_name`. Prepend
`e<identifier length>_` and append `_`. For example, `acme/lab` uses
`e8_acme_lab_` and `acme/lab_tools` uses `e14_acme_lab_tools_`. The length
keeps these prefixes distinct even when one identifier begins with another.
The build already refuses plugins whose full Django identifiers are equal.
The field suffix describes the value. The full name follows the existing
field-name and generated-table limits.

An extension enables enforcement with `field_namespace: plugin`. Its active
fields must use its prefix. The option belongs to the source manifest and
leaves the compiled representation of the fields as it is today. Iki-owned
extensions can keep short names and cannot claim another plugin's prefix.
Iki-owned fields outside extensions leave the prefix format free for
extensions. Lab declarations of existing base fields in that format get a
notice.

An extension without the option remains readable in v1. The validator has no
publication or deployment history for arbitrary source, so it reports an
`extension-field-prefix` notice for an unprefixed lab field. That notice
also passes strict validation. Existing names retain their API keys and
storage. Retired fields can retain their original names in an opted-in
extension so their history remains readable. Collision checks still apply
to declarations that share an actual field key.

For a deployed plugin, adoption is an explicit upgrade to the plugin.
Update consumers of the old name together and use
`iki plugin makemigrations` to record an intentional field rename. Its
migration renames the live and history fields and records the rename under
the extension's history part, so old revisions keep their values. Review
storage dependent on the name, including any list table and entered-unit
field. Rehearse the rename and rollback with records before publishing the
plugin and its consumers. Deployments can keep their v1 names until they can
coordinate that upgrade.

## Consequences

New authoring examples use the enforced form. The v1 legacy spelling remains
part of the contract. A future mandatory spelling needs a versioned
transition under ADR 0383. The existing field and table length limits still
apply to names in the new form.
