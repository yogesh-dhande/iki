# 0333. A signed state names the records it's set on

- Status: Accepted
- Date: 2026-11-30
- Refines: [0126](0126-an-electronic-signature-is-bound-to-the-revision-it-signs.md) (a
  signature also names the records it's given on, each at its revision),
  [0162](0162-a-lot-is-a-projects-record-of-an-entrys-material.md) (a lot is released on
  a certificate issued for it in Iki, or a file attached),
  [0192](0192-lot-release-testing-pins-a-specification-and-issues-a-signed-certificate.md)
  (the issued certificate is what the lot is released on),
  [0320](0320-a-lot-is-released-on-its-final-certificate-and-never-with-an-open-investigation.md)
  (`iki/lots` reads the certificates issued for a lot)

## Context

QA releases a lot by signing for its `released` disposition (ADR 0162). Its
`has_a_certificate` guard asked for a file in the lot's `certificates`. A lot tested for
release in Iki gets a signed certificate of analysis record (ADR 0192), and ADR 0320's
guards check it's final and states the lot as it is. But the lot still needed a file
attached before it could be released. QA had to print the certificate Iki issued and
upload that copy to the lot. The copy proved nothing the record didn't, and it could
differ from it.

QA's signature also didn't say what it was given on. It bound the lot's revision (ADR
0126), which holds an attached file's ID, but not the certificate record. An inspector
reading the signature couldn't tell which certificate, at which revision, QA released the
lot on. Under 21 CFR 211.192 the quality control unit reviews and approves a batch's
production and control records before it's released, so the release decision should say
which records it approved, and let QA open each from where they sign.

`iki/lots` doesn't depend on `iki/qc_release`, and shouldn't (ADR 0320).

## Decision

### A signed state's evidence

A signed state can name the records each of its signatures is given on:

```yaml
released:
  signatures: [...]
  evidence:
    certificate:
      label: Certificate of analysis
      description: The certificates of analysis issued for it in Iki, finally signed.
      referrers: issued_certificates # one of the type's referred_by sets (ADR 0320)
      where: member.final && !member.archived # optional: CEL over each member
```

Each one is a set of the records referring to the record (ADR 0320), narrowed by `where`,
which reads a member as a guard reads it in `referrers`. The validator refuses evidence on
a state without signatures (`evidence-unsigned`), a set the type doesn't declare
(`evidence-referrers-undeclared`), and a `where` that doesn't type-check against the set's
members.

**Evidence isn't a guard.** It doesn't decide whether the state may be set; the state's
guards do. It says what the signature is given on.

### The signing page names each record and opens it

`SignCan.evidence` lists each of a change's evidence, with the records found that the
person signing can open, oldest first. Each gives its HRID, title, type, current revision
and whether its review is final (null for a type without one). Records in projects they
can't open are counted, as a guard's message counts them (ADR 0320).

The record page lists them under the state's signatures. The signing dialog lists them in
what it says is signed: "You sign revision 4 of GLOT-000012 as it is now, for setting its
disposition to Released, on these records as they are now:". Each opens in a new tab, so
QA can read the certificate and come back to sign.

### The signature names each, at its revision, with its content's SHA-256

The signature's document gets `evidence`: by name, its label, each record's ID, type,
HRID, revision, registry entry revision, and the SHA-256 of its canonical content at that
revision, with the same `canonical_content` a signature's own record uses, and the count
of those its signer couldn't open. The signature binds them as it binds everything else.

The records found when signing must be the ones found when the signing started. They go
into the signing's terms digest, beside the change and the signature's terms. If one is
revised, or a new one is issued, while the person signs in again, the signing fails:
"What it's signed for, or the records it's signed on, changed while you were signing in.
Review them and sign again."

`SignatureOut.evidence` shows, for each signature, the records it names that the reader
can open, each at its revision, and counts the rest. The exact document (`document`) is
shown only to a reader who can open every record it names, as it is now only to one who
can open the registry entry it names.

Verifying a signature adds an `evidence` check. Each record must still hold, at the
revision named, content with the SHA-256 named. If a plugin's migration has changed how
the record is kept since, the check says so: it doesn't read through those changes.

### A lot is released on the certificate issued for it

`iki/lots` gets an abstract type, `IssuedCertificate`: a certificate of analysis issued
in Iki for a lot. It has two computed, immutable fields: `lot`, and `lot_revision`, the
lot's revision it states. `Lot` gets a set of them, `issued_certificates`, by
`lot_revision`. `iki/qc_release`'s `CertificateOfAnalysis` extends it, and so inherits the
two fields it had.

The `has_a_certificate` guard on `released` passes when the lot has a file attached, such
as its supplier's certificate, or a final, unarchived issued certificate. Its message
names any still in review: "Issue its certificate of analysis in Iki and sign it, or
attach its supplier's, before releasing it. Still in review: COA-000002." The `released`
state's evidence is its final, unarchived issued certificates. So QA's signature names
the certificate of analysis it released the lot on, at its signed revision.

A lot bought and released on its supplier's certificate is released as before. The file
is one of the lot's values, which the signature binds through the lot's revision.

`iki/lots`' own guards are checked before those `iki/qc_release` adds (ADR 0320). A lot
under release testing with no certificate yet is told to issue one first. Once one is
issued, `iki/qc_release`'s guards say what else its release cycles need.

## Consequences

- A lot tested in Iki is released on its issued certificate, with no printed copy. QA's
  signature says which certificate, at which revision, it was given on.
- Any signed state can name what it's set on. Examples are a study report approved on its
  final analyses, or a batch record on its deviations. Each plugin names the set, and
  core does the rest.
- A signing can fail when a record it's given on changes during sign-in, as it does when
  the record itself changes.
- An evidence record's revision is fixed once it's final, because a final certificate
  locks. So a release's evidence check fails only if kept history was changed outside
  Iki, or a migration hasn't been read through.
- `iki/lots` and `iki/qc_release` go to 0.18.0. `CertificateOfAnalysis` keeps its `lot`
  and `lot_revision` in `iki/lots`' table for issued certificates, and its schema version
  goes to 4. Their migrations are regenerated (no deployments yet).
