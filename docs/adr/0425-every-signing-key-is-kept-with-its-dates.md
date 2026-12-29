# 0425. Every signing key is kept, with its dates

- Status: Accepted
- Date: 2026-12-27
- Amends: [0096](0096-bundles-carry-entities-between-deployments-with-their-history.md)
  (the bundle key's record) and
  [0126](0126-an-electronic-signature-is-bound-to-the-revision-it-signs.md) (what a
  bundle says of each signing key)

## Context

A deployment signs with two kinds of Ed25519 key. Its signing keys sign
electronic signatures and what migrations do to kept history (ADR 0126, ADR
0148). The database keeps them, each with when it was made and retired, and
`iki-server signing_key --rotate` retires one for a new one. Its bundle key
(`IKI_BUNDLE_SIGNING_KEY`, ADR 0096) signs bundles, inspection packs and
moves. It's a secret that an operator replaces to rotate it.

A record kept for 25 years is read long after the deployment that signed it
has rotated its keys, been upgraded, or been retired. Whoever checks it then
needs the public key that signed it and when that key signed. They need it
from somewhere other than the artifact itself, which can only vouch for its
own consistency.

## Decision

**A bundle lists each signing key with its dates.** Each of the source
deployment's own keys in `bundle.json`'s `signing_keys` has `made_at` and
`retired_at`, which is null while the key signs. Another deployment's key
that the source trusts has neither, because that deployment's own bundles
give them. Inspection packs list keys the same way.

**The deployment keeps a dated record of every bundle key.** Whatever signs
with the bundle key takes it from one place, which records the key's public
half the first time it signs (`iki_bundle_key`). The same step retires the
key before it, at the same moment. Each change is in the audit log as
`bundle.key_rotated`, with the new key and the ones it retired. A key used
again after another gets a new row, so each row is one period of signing.
`bundle.exported` and `move.ready` record the key that signed the bundle or
move, and `inspection.exported` already records the pack's. Making a
signing key is in the audit log as `signature.key_made`, and retiring one
as `signature.key_rotated`. So the independent copy of the audit stream
(ADR 0025) holds each key's dates as well as the database.

For bundles, inspection packs and moves, the manifest's `created_at` is
the database time when the writer chose the key under the rotation lock.
A long export can finish later. An inspection's evidence stays frozen at
the time of its request, recorded in its PDFs and audit events.

**Both kinds are published.** `GET /api/v1/signing-keys` lists the signing
keys (`keys`) and the bundle keys (`bundle_keys`), each with its dates.
`iki-server signing_key` and `iki-server bundle_key --history` print them.
An operator archives that list outside the deployment after each rotation.

**Retired public keys are kept forever, and private material while anything
depends on it.** A trigger refuses to delete a signing key, another
deployment's key or a bundle key, for every role, the tables' owner
included. It also refuses to truncate those tables. An update may set a
key's retirement once, and may encrypt its sealed or private half again
under new `IKI_ENCRYPTION_KEYS`. Nothing else of a key changes. For private
material:

- **A signing key's private half** stays in the database, encrypted. It's
  how the deployment trusts its own retired keys, so it's kept with them.
- **An `IKI_ENCRYPTION_KEYS` key** is kept, and escrowed, while a value or
  backup encrypted with it exists (ADR 0349).
- **A retired bundle key's private half** has no further use: bundles are
  checked with public keys. Once every replica signs with the new key, it is
  destroyed.

## Consequences

- A verifier holding an archived key list can check a bundle signed before a
  rotation, and can see which keys a deployment used and when.
- A bundle key's dates are when this deployment first signed with it and
  first signed with the next one. A key put in the secret but never used
  isn't listed, because it signed nothing.
- While a rolling update runs pods with the old and new bundle keys side by
  side, each switch between them is recorded. The record says which key
  signed when.
- Removing a key now takes a migration that drops the trigger, which is
  reviewed and recorded like any other change.

## Alternatives considered

- **One key for signatures and bundles.** They're separate roles: a bundle
  key's trust is configured between deployments, while signing keys are
  vouched for by the bundles that carry them. Merging them would make a
  bundle-key rotation a signature-key rotation too.
- **Each new key signed by the one before.** A chain proves succession, not
  when anything was signed, and a compromised key could extend it. The dated
  record outside the database is what a verifier relies on.
- **Trusted timestamps on each signature.** An outside time authority would
  bound when a signature existed. A custodian who needs that bound keeps
  dated evidence of receiving the record. Iki records when it signed, and
  the independent audit stream holds that record.
