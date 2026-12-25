# Assign a reviewer

A record's pinned review procedure determines the stages, signer roles and
independence rules. Use the record ID, or give a project when a human-readable ID can
refer to several projects' records. [ADR 0340](../adr/0340-a-review-stage-can-be-assigned-to-an-eligible-person.md)

1. Read `GET /entities/{ref}/review-assignments`. It returns the record revision,
   its review field and the signed review stages in route order. If a stage has
   `can_assign: true`, the caller can name or substitute a reviewer. Its
   `assignment` is null until someone is named. Each stage also lists the lab
   roles that can sign it, its rule in words (`rule`) and its `history`: who
   named whom, moved it, flagged it or decided it, when and why. The record's
   `GET /entities/{ref}/page` includes the same answer as `review_assignments`.
   A stage signed in parallel with others is a stage of its own, keyed by its state
   and its signature's place: `reviewed`, then `reviewed.1`. The same person can't
   be named for two of them. [ADR 0370](../adr/0370-an-admin-composes-review-stages-as-a-new-procedure-version.md)
2. Open the picker using `GET /entities/{ref}/review-assignments/{stage}/eligible`.
   The paginated list supports the `q` search parameter and contains IDs, names
   and email addresses. The server filters out people who fail the stage's
   signer rules. Eligibility can change between opening the picker and saving.
3. Send `PUT /entities/{ref}/review-assignments/{stage}` with the record revision
   in `If-Match` and `assignee` (user ID), `due_at` (timestamp with offset),
   `version` (null for the first nomination), and `reason` in the body.
   A change to the person or deadline requires a reason. Refresh the stage on
   `review_assignment_changed` or a stale record revision. On
   `reviewer_ineligible`, refresh the picker and ask for another reviewer.
4. Read `GET /me/review-assignments` for the review inbox. That list is paginated
   in due-date order and supports a project filter. Open an item by its `entity`
   ID and use the record's existing signing controls for the decision.
5. A project Admin reads `GET /review-assignments?status=needs_reassignment` for
   the reviews in their projects that need someone else. It's paginated in
   due-date order and supports a project filter.

An assignment may be `planned`, `pending`, `needs_reassignment` or
`completed`. A flagged assignment includes `invalid_reason`. Highlight it on
the record and show the substitute picker and reason field where `can_assign`
is true. A completed assignment links to its `completed_revision`. When a
record is returned for correction, show the signed reason in history and
prefill the author’s next submission with the kept assignments and due dates.

Python clients use `client.review_assignments.get()`, `.eligible()`,
`.assign()`, `.inbox()` and `.managed()`. The MCP equivalents are
`get_review_assignments`, `list_eligible_reviewers`, `assign_reviewer`,
`list_my_review_assignments` and `list_managed_review_assignments`, in the
`review` area: connect the client to `/mcp?areas=review`
([tool areas](../../server/README.md#tool-areas)).

In the app, a reviewed record's page has a Reviewers card, signing its
submission names each stage's reviewer first, and My work has Reviews and, for
a project's Admins, Need someone else.
The decision itself uses the signed review flow in Iki.
