# 0340. A review stage can be assigned to an eligible person

- Status: Accepted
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
