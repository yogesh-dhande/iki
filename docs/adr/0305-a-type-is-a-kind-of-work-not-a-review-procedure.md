# 0305. A type is a kind of work, not a review procedure

- Status: Accepted (amended 2026-12-06: sending a request pins it in a revision of its own)
- Date: 2026-11-27
- Reverses in part: [0195](0195-core-facility-requests-return-signed-deliverables.md)
  and [0235](0235-a-services-own-request-types-carry-its-fields.md) (a request and
  deliverable type per flow), [0198](0198-a-project-applies-a-versioned-assay-starter.md)
  and [0223](0223-applying-an-assay-starter-configures-the-project.md) (a result type per
  flow), [0236](0236-a-lab-chooses-each-samples-testing-procedure.md) (a sample type per
  procedure), [0240](0240-a-project-chooses-its-release-stability-and-verification-review.md)
  (a certificate type per flow)
- Refines: [0211](0211-lots-inventory-samples-and-requests.md),
  [0261](0261-a-bank-check-follows-the-procedure-its-project-grants.md)

## Context

Several plugins made a type for each review procedure: Plain, Research and QC requests
and deliverables; research and QC assay results, each with a requested variant;
research and QC certificates and OOS investigations; plain and reviewed samples. The
procedure was then chosen by whoever picked the type. A core facility that served both
discovery and QC customers needed two request types and two deliverable types per
service, and an example service could only be one or the other. With procedures
declared once and pinned by the server
([ADRs 0301](0301-a-review-procedure-is-declared-once-and-a-type-says-what-it-needs.md)
and [0302](0302-a-project-chooses-each-types-review-procedure-and-the-server-pins-it.md)),
a type per procedure only repeats what the pin says, and lets the wrong one be chosen.

## Decision

**A subtype is for content: what the work asks for, records or produces. A procedure
is never a reason for one.** The flow types are replaced by one type each, reviewed
under the procedure pinned on it:

| Was                                                                 | Is                                                        |
| ------------------------------------------------------------------- | --------------------------------------------------------- |
| `PlainRequest`, `ResearchRequest`, `QCRequest`                      | `Request`, which opens the work for its deliverables      |
| `PlainDeliverable`, `ResearchDeliverable`, `QCDeliverable`          | `Deliverable`, pinned by its request                      |
| `ResearchAssayResult`, `QCAssayResult` and their requested variants | `AssayResult`, and `RequestedAssayResult` for a request's |
| `ResearchCertificate`, `QCCertificate`                              | `ReleaseCertificate`, pinned by its case                  |
| `ResearchOOSInvestigation`, `QCOOSInvestigation`                    | `OOSInvestigation`, pinned by its case                    |
| `PlainSample`, `ReviewedSample`                                     | `Sample`                                                  |

A request is pinned when it's sent to its service, from the service project's choice
for its type, since the service owns how its work is reviewed (ADR 0132). Its
deliverables follow it. A service's own request and deliverable types (ADR 0235) stay:
they carry what the service asks and returns, and either procedure can review them.
A service that hasn't chosen can't receive a request: sending it is refused, 409
`procedure_not_chosen`. Those asking are told before they send: the services a project
may send to say whether each is `available`, and why not, so the chooser shows such a
service as not ready rather than offering it; and the service's intake lists the types
it takes but can't take yet, beside where its Admins choose. A requested assay result is the service's own work, so it's
pinned at create by the service project's choice for assay results, as its other fits
are, not by the request.

A release case and a stability study open their work in the same way: each is pinned
to its project's choice as it's created, and a case's investigations and certificate
record, and a study's measurements, follow it. A certificate of analysis follows the
certificate record it's issued from.

A type merged into one keeps its own words for what is signed: `review.statements`
gives a signed state's attestation, such as a deliverable's release "I release the
independently reviewed deliverable to the requesting project." Others are the
procedure's.

A sample keeps its custody and testing in `status` and its review in `review`, each its
own field (ADR 0125). The unsigned completion of a plain sample, a plain deliverable and
a record-only bank check is one flow of core's result review, **Accept without
sign-off**: an unsigned state, `accepted`, that locks.

A bank check is pinned like any record. Its project's grants say who may act, not which
procedure the check follows. Its bank roles stay its own (ADR 0304).

## Amendment of 2026-12-06 — sending a request pins it in a revision of its own

Sending a request wrote its pin straight into its row, with no revision and no history
row. Its trail didn't say who pinned it, when, or to what, and a deploy's check that
migrated records agree with their history refused every plugin data migration on a
deployment that had sent one. The pin is now written through the write pipeline
(ADR 0280) as a revision of its own kind, `sent`: by the person who sent it, through
how they sent it and any agent acting for them, for the reason "Sent to" the service,
followed by theirs, with a history row holding the pin. It changes `review_procedure` and
`review_flow` and nothing else. A request pinned already keeps its pin and gets no
revision. A state that locks the request doesn't stop the pin, as it doesn't stop a
hold (ADR 0321).

The request's `revision` names that `sent` revision: what the service was sent, as
`request.submitted` and `request.received` say, with the pin. They tell the send, so it
isn't told again as `entity.updated`. The send's answer carries the new ETag, so the
sender carries on without a conflict. A change made from the revision before the send
is refused as `stale`, naming who sent it and to which service, and the edit form says
so.

## Consequences

- One request type serves a core facility's discovery and QC customers. Its service
  project chooses the procedure, and the deliverable can't be signed under another.
- An analyst can't create a plain sample for a QC request: there is one Sample, pinned
  to the procedure its project chose.
- HRID prefixes of the removed types are freed; the remaining types keep theirs.
  Before M1 the affected plugins' migrations are regenerated.
- Whether a result answers a request is still a subtype here. Making it a capability is
  separate work.
