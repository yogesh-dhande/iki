# Assign a reviewer

A record's pinned review procedure determines the stages, signer roles and
independence rules. [ADR 0340](../adr/0340-a-review-stage-can-be-assigned-to-an-eligible-person.md)

## In the app

1. On a reviewed record's page, the **Reviewers** card lists each stage of its
   review: who's named, when it's due, and who can sign it.
2. Choose **Name reviewer** beside a stage. Type a name or email address
   under **Reviewer**. Iki offers only the people who can sign that stage.
   Set a **Due date** if you need one, and choose **Name reviewer**. Where the
   review starts with the author's submission, the sign dialog for the
   submission asks for each stage's reviewer instead.
3. The reviewer is told in their Inbox. They find the record under
   **My work**, on **Reviews**, in due-date order. Opening it takes them to
   the record's **Signatures** card, where they sign.
4. To name someone else, choose **Change** beside the stage, and give a
   reason. **History** beside a stage lists who named whom, moved it, flagged
   it or decided it, when and why.
5. When a named reviewer can no longer sign, say they've left the project,
   the stage shows **Needs someone else**. Its author or a project Admin
   chooses **Name someone else**. A project's Admins see each review that
   needs someone else under **My work**, on **Need someone else**.

[Record an experiment](record-an-experiment.md) walks through naming a
witness for a notebook entry.

## Automate it

Use the record ID, or give a project when a human-readable ID can refer to
several projects' records.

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
`.assign()`, `.my()` and `.managed()`. The MCP equivalents are
`get_review_assignments`, `list_eligible_reviewers`, `assign_reviewer`,
`list_my_review_assignments` and `list_managed_review_assignments`, in the
`review` area: connect the client to `/mcp?areas=review`
([tool areas](../../server/README.md#tool-areas)).
