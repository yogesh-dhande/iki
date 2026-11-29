# 0324. A run refers to a registered entry by its identity

- Status: Accepted
- Date: 2026-11-28
- Refines: [0064](0064-a-runs-new-entities-can-refer-to-one-another.md),
  [0115](0115-registries-keep-identities-projects-keep-records.md),
  [0145](0145-a-registry-of-helm-monomers.md)

## Context

A run's output refers to an entity by its ID, or to one it creates by its key
(`{"$create": key}`, ADR 0064). A run has no token to read Iki's API (ADR 0105), so it
can't look anything up as it computes. Often a command knows exactly which registered
thing it means, by what makes it that thing: a primer's script knows its strand is made
of deoxyribose, phosphate and the four bases, the HELM monomers `RNA dR`, `RNA P`,
`RNA A` and so on. It doesn't know their IDs in this deployment's registry.

Until now such a command had two ways round it. It could take the entries as inputs,
which whoever launched it had to choose, or it could create them again with every fact
of theirs, to be found where the registry had them. The oligo plugin does the second for
its own library, computing each monomer's structure key with RDKit. Another plugin can't:
it doesn't have the library or the chemistry, and a copy of them is a second place for a
monomer's facts to drift.

Systems that load records refer to existing ones by their natural key: Django's
fixtures by `natural_key()`, SQL by `INSERT … SELECT` on a unique key, Benchling's
imports by registry ID or name.

## Decision

**A ref field in a run's output, or an item of a list of refs, may be
`{"$entry": {"type": "<type>", "values": {…}}}`**: the registry entry of that type with
that identity.

- `values` gives exactly the type's identity fields, as a registration would.
- The server finds the entry as a registration does, in the run's project's registry, by
  its identity in canonical form. It's of that type or one of its subtypes. A superseded
  entry is refused as registering it again is, naming the entry that replaced it
  (ADR 0165).
- It becomes the entry's ID when the results are written, in the same transaction as
  ever (ADR 0044), and is then checked as any reference is: the type the field refers
  to, and whether whoever launched the run may read it.
- An entry that isn't registered fails the output, saying where and naming the identity:
  "It refers to the iki/oligo.Monomer with polymer type RNA and symbol dR, which isn't
  registered: register it first."
- It's allowed in `creates`, a creates file's lines and `updates`. It refers to an entry
  only, never creates one, so an action declares nothing more for it.

**The build and `iki plugin test` check it.** Its type is the plugin's own or one of a
dependency's (ADR 0298), and has an identity, and its values are its identity fields,
none missing and no others. The action helper writes it: `iki.entry(type, **values)`.

## Consequences

- A plugin registers a record made of another plugin's registered parts without copying
  their facts: the dna plugin's primers refer to the oligo plugin's monomers.
- What an output refers to is still checked by the server against what the person who
  launched the run may read. A run learns no more than registering the identity would
  have told them.
- An entry the registry hasn't got must be registered first, by whatever registers it.
  The run's failure says which.
- `{"$entry": …}` means something only in ref fields. Elsewhere, such as in a JSON
  field, it's kept as written, as `{"$create": …}` is.

## Alternatives considered

- **Inputs the launcher chooses.** Correct, but nobody should have to pick deoxyribose
  from a list to register a primer.
- **Create the entry again with all its facts.** It needs every fact of the entry, and so
  the code that works them out, in every plugin that refers to it.
- **Let the server fill a HELM field's monomers by itself.** It would make the server
  read one plugin's notation for one plugin's type. A reference by identity is the same
  for every registered type.
