# 0340. A review stage can be assigned to an eligible person

- Status: Accepted (amended 2026-12-06: a reviewer is anyone who'll read the record at their
  stage, and review notifications name the record and its due time)
- Date: 2026-12-02
- Refines: [0126](0126-an-electronic-signature-is-bound-to-the-revision-it-signs.md),
  [0301](0301-a-review-procedure-is-declared-once-and-a-type-says-what-it-needs.md),
  [0302](0302-a-project-chooses-each-types-review-procedure-and-the-server-pins-it.md)

## Context

A procedure says whose lab role can sign a stage and which people must be independent.
In a project with several eligible reviewers, the author needs to be able to ask one
of them for a decision, give them a deadline, and find cover when they are unavailable.

## Decision

The record's creator or latest author to have signed for submission may name a person
and deadline for a signed review stage of the pinned route. Completing an authorship
stage remains the author's own act. A project Admin can substitute an existing
assignee. A change to the person or deadline takes a reason and the version of the
assignment the caller read.

Eligibility uses the stage's compiled signer roles and maker and independence guards.
The assignee must be an active person who can read the record. The signing service
checks the assignment and the procedure when signing starts and finishes. A signed
return for correction belongs to the assignee of the next decision, under the return's
own signer rules. Existing stages without an assignment continue to follow the
procedure's signer rules.

An assignment can be made in advance and enters the reviewer's inbox when its stage
is next. If an edit or project role change makes the assignee ineligible, the
assignment is flagged for a substitute and drops out of the reviewer's inbox. The
author is notified, and restored eligibility still requires a substitute. Substituting
names a new person under the same rules.

A signed return for correction tells the author, preserves completed signatures and
withdraws the affected work from the reviewers' inboxes. A new submission opens the
next decision with the existing assignee and due date, if eligible. The author can
change either before resubmission. Fresh signatures carry the new decisions.

## Consequences

- Assignments and their audit events record who was asked, who changed the routing and
  why, and which revision completed or returned each assigned stage.
- Assignment changes leave record content, revision numbers, procedure pins and
  existing signatures intact.
- A reviewer who loses the assignment while signing in must restart the signing
  after a new valid assignment.
- The review inbox reports current actionable work and notifications report the events
  that led to it. See the [API guide](../guides/review-assignments.md).

## Amendment of 2026-12-06 — eligible when the stage comes, and before the first sign-in

An assignee must be able to read the record when its stage comes, not only when they're
named. A record's readers don't change with its review state, except a notebook template
edition's: its approver role reads an edition only once it's submitted (ADR 0335), so an
approver is named while the edition is still a draft, by their role and lab role in its
project, and the edition reaches their inbox when it's submitted. Naming them doesn't
let them read the draft.

A person who holds the stage's role but hasn't signed in yet is offered by email and
marked as not having signed in, since Iki learns their name at their first sign-in. Once
they have signed in, a person Iki still has no name for isn't offered: a signature shows
the signer's name, so they can't sign until their identity provider sends it.

A review's notifications name the record by its ID and title, and give the due time as
the reader's clock shows it, labelled with the zone: the zone of the browser they last
signed in with, or UTC.
