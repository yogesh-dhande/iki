# 0339. Features are edited where they are drawn

- Status: Accepted
- Date: 2026-12-01
- Refines: [0174](0174-the-sequence-viewer-selects-finds-and-translates.md),
  [0176](0176-the-app-is-laid-out-around-a-sidebar-and-what-you-can-read.md)

## Context

A sequence's annotated features (a DNA sequence's or a plasmid's `features`) were
drawn in the sequence viewer, on the record's map and in its Features table, but could
only be changed in the edit form, as the field's JSON. Annotating a site meant reading
its bases' numbers off the viewer and typing an object by hand. An error, such as an end
past the sequence or a feature across a linear sequence's origin, showed only once it
was saved, if at all.

## Decision

A features field a sequence viewer names (ADR 0085) is edited as a list, from wherever
its features are drawn:

- **In the sequence viewer**, bases selected and then **Add feature** opens a dialog with
  the range filled in. Pressing a feature, or **Show** in its table, says it in words with
  **Edit** and **Remove**. The features table has the same, so the keyboard reaches all
  of it.
- **On the record's page**, the Features table under the map has **Add feature** and
  each row's **Edit** and **Remove**. Pressing a feature on the map marks its row and
  moves focus to it. A record with none, which its reader may annotate, has the table
  too, saying so.
- **In the edit form**, the field is the same table, with the JSON behind an **Edit as
  JSON** disclosure. A change there is saved with the record's other changes.

The dialog asks for its type (a GenBank feature key, offered from a list, or any other
up to the schema's length), an optional name, start and end (1-based and inclusive; an
end before the start runs across the origin, so only on a circular sequence) and
strand (forward, reverse or none). They are checked against the sequence's length and
topology and the field's schema before anything is sent. A feature in parts, a join of
exons say, keeps its parts and strands: the dialog says where it lies and that it can't
be moved here. Every key the dialog doesn't edit, such as qualifiers, is kept.

Each change outside the form is one `PATCH` of the whole list, with the record's
revision in `If-Match` and a reason where the record asks for one, so it is a revision
like any other: attributed, with its reason, in the audit trail. If someone else saved
first, nothing is saved: the dialog says so and the page shows their change. Saving
again applies the same change to the feature in their list, wherever it now is; if they
changed or removed that feature, it can't be saved, and the dialog says why.

It's offered only where the reader may change the field: not a computed, immutable,
detached or registry field, not an archived or locked record, and only with the record's
`can.edit`. Annotation a run computes, such as library matches (ADR 0206), isn't edited
by hand. A map drawing another record's features (a plasmid's DNA sequence's, ADR 0163)
links to editing them on that record.

## Consequences

- A site is annotated where it's read, by pointer or keyboard, and a bad range is caught
  as it's typed.
- The table is generic: any type whose viewer names a features field of objects with a
  type and a start and end gets it, without plugin code.
- The server checks the field's schema and the range on every save that changes the
  features, their sequence or its topology. This applies to API and MCP saves, action
  results and imports. Start and end are 1-based and inclusive for each feature and
  each part. An end before the start wraps the origin and requires a circular sequence.
  Between-base sites name adjacent positions, including the last and first on a circle.
  The field's schema controls type and strand. DNA sequence features allow custom type
  keys and accept mixed strands for imported joins.
- Shortening a sequence is refused if it leaves a feature or part outside the new bounds.
  Correct or remove those annotations in the same edit. The refusal identifies the
  feature and leaves the record and its revision history intact. An unrelated edit can
  still be saved on an older record with an annotation that fails these checks.
- A change sends the whole list, so a sequence with thousands of features sends them all
  for each change. The schema's `maxItems` bounds it.

## Alternatives considered

- **A popover on the map.** The map is a thumbnail; the table under it is already the
  list, and its row is what a keyboard reaches.
- **Editing a feature in parts here.** A join's parts and their strands need a parts
  editor of their own; until then such a feature's name and type are edited here and
  its place in the JSON.
