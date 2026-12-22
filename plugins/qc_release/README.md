# QC release testing

Open a release case on a physical lot, evaluate its results against the specification in
force, and issue a certificate of analysis with Iki electronic signatures. The case keeps
the specification and lot revisions, every original result, every repeat, and every signed
investigation. Lot QA releases the lot on the issued certificate of analysis itself, which
its signature names at its signed revision. The lot's Certificates of analysis field keeps
supporting documents, such as a supplier's certificate.

Each test adds a row to the case's list of attempts, with its sequence number, test,
outcome and purpose. The certificate checks every row against its result. Recording
another attempt, adding a lot number reconciliation and preparing the certificate for the
first time are ordinary data entry under Regulated QC. Each reconciliation still records
why the lot number changed. Preparing the certificate seals the case.

## Set up a project

Install `iki/qc_release` and its dependencies. A release case's investigations and
certificate are reviewed under core's result review (`iki/core.result_review@1`). A
project's Admin applies the **Lot release testing** starter
(`iki/qc_release.lot_release_testing`) in **Project settings → Starters** to choose
Research (suggested) or Regulated QC, and grants the shared lab roles (Analyst, Reviewer,
Sample and result QA) to its members. Analysts need Editor access; reviewers and QA need at
least Viewer access. QA approves the specifications in either flow.

| Flow         | Who signs an investigation or certificate                                                                                                                                               |
| ------------ | --------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| Research     | A reviewer who didn't create or edit it, test the lot, or investigate the result signs it off.                                                                                          |
| Regulated QC | The analyst who made it signs its submission, an independent reviewer signs its review, and someone in QA who did neither releases it. Neither may have tested the lot or investigated. |

An Org Admin can instead set the deployment's default in Admin → Review procedures, with
a reason, for every project that hasn't chosen. Until one of them chooses, a case can't be
opened: the run is refused with 409 `procedure_not_chosen`. Each release case is pinned to
the choice as it's opened, and its investigations, certificate record and certificate of
analysis follow the case when the project's choice changes
([ADR 0305](../../docs/adr/0305-a-type-is-a-kind-of-work-not-a-review-procedure.md)).
The QA role doesn't give Lot QA's authority to release or reject the lot itself.

Set `certificate_issuer` to the manufacturer's name, address and telephone, as each
certificate states them (ICH Q7 §11.43). A regulated certificate can't be prepared without
it.

Register the material, with its name, and a physical lot with its lot number.
Specifications are `iki/qc`'s, shared with stability studies' shelf-life specifications
([iki/qc](../qc/README.md)). Create a **Specification schedule** for the material in each **context** the lab specifies it for.
The default is `Release`; others might be `Shelf life`, a market or a product grade (ICH
Q6A §2.2). Each context has its own versions and effective dates, and a project has one
schedule per material and context. A lot is tested for release only against a schedule
whose **Acceptance criteria for** is `release` (the default) or `release_and_shelf_life`:
opening a case against one serving for shelf life only is refused (ICH Q6A §2.2). Where the material is released as a grade, such as
USP or Reagent grade, give the schedule its **Grade**. The certificate states the
material's name and grade (ICH Q7 §11.41). Create a **Specification version** in that
schedule with an effective date, a controlled source, and one criterion per test. Every
criterion names its test, its method and its kind of result (ADR 0244), the fields of
`iki/qc`'s `AcceptanceCriterion` (ADR 0313), which a release test's result keeps too:

- A **numeric** criterion has a reporting unit and an inclusive lower limit, upper limit or
  both, such as an assay of 99.0–100.5%. Enter each limit as the specification states it,
  to its last significant place: `99.0`, not `99`. A result is rounded to the limits'
  last place before it's compared, looking only at the next digit, 5 or more rounding up
  (USP General Notices 7.20). So 98.96% meets 99.0–100.5% as 99.0%, and 98.94% is 98.9%,
  out of specification. A range's two limits are stated to the same place. A criterion
  whose specification compares results unrounded says so in **Compared as**.
- A **conforms** criterion states its requirement, such as `Meets the requirements` for an
  identification test or `White crystalline powder` for appearance. It has no limits or
  unit. ICH Q6A lists such tests beside quantitative ones.

List two identification tests as two tests, as monographs do (`Identification A`,
`Identification B`).

QA signs **Approved for publication** on the version. Run **Publish an
approved specification version** on the schedule and that signed version. The first version
can establish a historical baseline. Publication appends versions and retains all earlier
ones. A successor starts after its predecessor and after the latest date any release case
or stability study has pinned from the schedule, so publishing never changes which version
a case was tested under. `iki/qc`'s `successor_effective_dates` setting says how soon:

| Policy             | A successor may start                                                                                                                                       |
| ------------------ | ----------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `future` (default) | After today in the project calendar pinned at launch.                                                                                                       |
| `same_day`         | Today, for a version effective on approval, unless a case already tested under its predecessor today.                                                       |
| `backdated`        | On an earlier date, as when importing a history of approved versions. Its publication says why, in **Why it took effect in the past**, which the run keeps. |

[Effective dates decision](../../docs/adr/0241-a-specifications-successor-takes-effect-after-every-pinned-testing-date.md)

## Test, investigate and issue

1. On the lot's **QC release** tab, open release testing with the material's schedule and
   the testing date. The schedule must be for the material the lot's type declares, so
   any lot type works; a strain isolate is its own material. The action selects the most
   recent approved, published version effective on that date. The case retains its lot number and the schedule and version
   revisions the run read.
2. Record each criterion's value with its declared method and unit, unrounded. The test
   keeps it as measured, and keeps the reportable value its limits were compared with
   beside it (21 CFR 211.194(a)). For a conforming
   criterion, say whether it conforms instead, and describe what was seen. Iki records a
   result that does not conform as out of specification, like a number outside its limits,
   and opens its investigation. For a manual observation, attach the source laboratory
   report if available. The plate-assay path uses a signed,
   reportable, in-range IC50 or EC50 result for the same physical lot and pins its revision.
   Record the same analytical procedure ID and revision on the plate and the
   specification criterion. Set the criterion method to the fit method the
   specification accepts, by its name and version: `4PL-OLS/1` for plate_assays' own
   fit, or a lab's locally qualified method under its own name, such as
   `acme/5PL-WLS/1`. A result fitted by another method, or another version of it, isn't
   evidence for the criterion, so a lab's method counts only where the specification
   names it. Signed endpoints qualify as evidence when the procedure, its revision and
   the fit method all agree.
   Regulated release requires a QA-released plate-assay result.
3. Open the **Release OOS investigation** created with an out-of-specification
   observation, `iki/qc`'s investigation found in the case, of the original test, with
   whoever recorded the result as its observer. Set its
   **Investigator**, which assigns it to that person. The investigator must hold the
   Analyst role. Neither the investigator nor whoever observed the result can sign it off,
   review or release it, nor can its submitter.
   - **Testing during the investigation.** Write the investigation's **Testing plan** under
     the lab's approved procedure, for example a retest of the same preparation. Then record
     each test it plans with **Investigational** as the purpose and the open investigation
     selected. An investigational result is kept in the case's sequence and pinned to the
     plan's revision. It opens no second investigation and replaces nothing. Once the
     investigation is submitted or signed, it takes no more tests.
   - **The conclusion** is one of three:
     - **Confirmed:** the original result stands.
     - **Invalidated:** needs the assignable cause, supporting evidence and the signed
       disposition. Only a signed invalidation lets a **Reportable** repeat replace the
       original. Select that original attempt and investigation explicitly when recording
       the repeat.
     - **Inconclusive:** no assignable cause was found, either way. The original result
       stands in the lot's disposition, as for Confirmed (FDA OOS guidance, §V).
       Confirmed, inconclusive and unsigned investigations prevent a passing certificate. QA
       can place the lot on hold or reject it using the lot's disposition. The original
       measurement remains visible.
4. Prepare the certificate with every attempt, investigational ones included, and each
   signed investigation. Iki checks the selections against the case's attempt sequence
   and confirms every criterion has a passing result. It then seals the case and writes
   a certificate record with two parts:
   - **Certificate:** what the certificate states (ICH Q7 §11.41-11.43). That's the
     issuer, the material's name and grade, read when the certificate is prepared, the lot
     number with its made, retest and expiry dates, the specification, and each
     criterion's method, limits or requirement, and final reportable result. Its issuing
     signature dates it. A Research certificate is titled as one and says it was issued
     on one reviewer's sign-off, not released by a quality unit.
   - **Evidence:** everything behind the certificate. That's every attempt with its
     analyst, its value as measured and its evidence, the full pinned criteria and each
     signed investigation.
     It stays internal to the lab.

   The certificate states the lot's number as it is, with the lot revision it was read
   at, and that number must be the one the case tested the lot as. If the lot's number
   was corrected after its testing opened, preparing is refused until someone runs
   **Reconcile a corrected lot number** on the case, saying why the corrected number is
   the lot tested, such as the deviation that corrected it. The case keeps each
   reconciliation, with who made it, why, and the lot revision the number came from, and
   the evidence lists them beside the number testing opened with
   ([ADR 0327](../../docs/adr/0327-release-and-stability-evidence-agrees-with-what-was-tested.md)).

5. Sign the certificate record through its case's flow. It's internal: it keeps the
   evidence for audit and has no export.
6. Run **Issue the certificate of analysis** on the signed record. The certificate of
   analysis holds only what the certificate states. It doesn't name the tests,
   investigations or people behind it. A research certificate's reviewer issues it, and
   QA issues a regulated one. That signature is its own.
   Use **Export** on the issued certificate to download it as signed HTML or
   machine-readable JSON, which is what the lab sends. A recipient can check the
   signature against the file they hold, and any edit fails that check. The certificate
   record names the certificate by its SHA-256 inside Iki only.
7. Lot QA releases the lot on the issued certificate, with no printed copy attached
   ([ADR 0333](../../docs/adr/0333-a-signed-state-names-the-records-it-is-set-on.md)).
   Signing for its **Released** disposition lists the final certificates issued for it,
   each opening in a new tab. QA's signature names each, at its signed revision, with the
   SHA-256 of what that revision states, and **Check record and signatures** checks it still holds it.

## When QA may release the lot

This plugin adds guards to the lot's **Released** disposition (ADR 0320). The lots plugin
doesn't depend on it. Lot QA can't release a lot under release testing:

- while an out-of-specification investigation of it is open, a stability study's
  included, until it's concluded and its decision signed. A lot isn't made **Available**
  then either;
- until each current release cycle has a certificate of analysis;
- until those certificates are final: signed off under Research, released by QA under
  Regulated QC;
- on a certificate issued before the lot's number, or its made, retest or expiry date,
  changed. Test it again in a new cycle, and release it on that certificate.

The refusal names the cases, certificates or investigations to finish. Records in
projects Lot QA can't open are counted, never named: ask the project that has them.

What the lot was released on stands while it's released. If an investigation of it is
opened, a corrected certificate of analysis is issued for it, or its number or dates
change, the lot is flagged on its page, in the API and in MCP, and Lot QA is told. The
flag says what to do, and clears once the condition holds again or Lot QA changes the
lot's disposition. Opening a new cycle on a released lot doesn't flag it: its release
stands until the cycle concludes. A lot bought and released on its supplier's certificate
has no release case, and none of this applies to it.

## Test a lot again

Each case is one **cycle** of a lot's testing against one specification context. To test
the lot again, run **Open lot release testing** with the lot's latest case for that
schedule as **Previous** and the reason, for example its retest date or a rework under a
deviation. Iki then:

- opens the next cycle;
- marks the previous case as followed, so it takes no more tests;
- keeps the previous case's attempts, investigations and any certificate unchanged.

If the previous case has no certificate, include the signed investigation of each of its
out-of-specification results. A lot isn't tested again around an open investigation. Two
retests can't both follow the same cycle. A lot's first cycle against another
schedule serving for release, such as a market's, is independent of its cycles against
the first. The lot's disposition, including
re-release after a retest, stays with Lot QA in `iki/lots`.

## Public teaching example

The [specification fixture](../qc/tests/data/sodium-chloride-specification.json) uses two criteria
from the historical USP Sodium Chloride Stage 6 Harmonization, official December 1, 2015.
The assay limits are 99.0–100.5% NaCl on the dried basis using the monograph's potentiometric
titration. Loss on drying has an upper limit of 0.5% by USP &lt;731&gt;. The material is
PubChem CID 5234. The fixture is a teaching excerpt. Every local lot, observation, report
and investigation in the walkthrough is synthetic.
[USP monograph](https://dev.uspnf.com/sites/default/files/usp_pdf/EN/USPNF/sodium-chloride.pdf),
[PubChem CID 5234](https://pubchem.ncbi.nlm.nih.gov/compound/5234)

The example retains a failed 98.7% assay, requires a signed investigation documenting the
assignable cause, then records a 99.9% repeat and a 0.2% loss-on-drying result. The certificate
keeps both assay attempts and references the investigation.
[FDA guidance on investigating OOS results, sections IV–V](https://www.fda.gov/media/158416/download)

A lab administrator should establish the actual controlled methods, limits and
authorized signers before using this procedure for commercial disposition.
