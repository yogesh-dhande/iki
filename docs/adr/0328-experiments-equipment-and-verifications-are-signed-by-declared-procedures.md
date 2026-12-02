# 0328. Experiments, equipment and verifications are signed by declared procedures

- Status: Accepted
- Amended by [0335](0335-a-notebook-entry-is-an-entity-and-its-requests-track-each-sample.md): notebooks now hold experiment records and their review pins
- Date: 2026-11-29
- Refines: [0240](0240-a-project-chooses-its-release-stability-and-verification-review.md),
  [0247](0247-a-project-chooses-how-its-experiments-are-signed.md),
  [0301](0301-a-review-procedure-is-declared-once-and-a-type-says-what-it-needs.md),
  [0302](0302-a-project-chooses-each-types-review-procedure-and-the-server-pins-it.md),
  [0303](0303-a-plugin-declares-its-starters.md)

## Context

ADRs 0301 to 0303 give every reviewed type one way to be signed: a procedure the type
says it needs, chosen per project through a plugin's starter, and pinned by the server
when a record is created. Experiments, plasmid prep verifications, equipment service
appointments and calibration impact cases still kept their own review states and a
`review_flow` value that a plugin setting or an action chose, and two of them were
server recipes. Each record has to be signed as its project chose when it was made, by
the people that choice names, however its evidence is captured later.

## Decision

**Each of these types needs a procedure, and a starter chooses it.** None has its own
`review` states, a `review_flow` setting or an action that writes the flow. Iki stamps
`review_procedure` and `review_flow` at create from the project's choice, else the
deployment's default, else refuses the create (ADR 0302).

| Type                 | Procedure                             | Starter                             | Flows                                   |
| -------------------- | ------------------------------------- | ----------------------------------- | --------------------------------------- |
| Experiment           | `iki/experiments.experiment_review@1` | `iki/experiments.experiment_review` | author sign-off, research, regulated QC |
| Plasmid verification | `iki/core.result_review@1`            | `iki/plasmid.prep_verification`     | research, regulated QC                  |
| Equipment service    | `iki/equipment.service_review@1`      | `iki/equipment.service_review`      | research, regulated QC                  |
| Calibration impact   | `iki/equipment.impact_review@1`       | `iki/equipment.impact_review`       | research, regulated QC                  |

- **Experiments** have their own procedure, because neither author sign-off nor a
  witness is a result review. The author signs or submits only a record they made or
  edited (`maker`), and a witness, reviewer or QA is someone else. The type keeps its
  guards: a captured run closes a signed record, and a witness or submission names the
  notebook entry and protocol revisions.
- **Plasmid verification** uses core's result review. Its research sign-off is the
  assigned reviewer's, who didn't record or edit it, signed as a review. In Regulated QC
  a Verification reviewer returns a submitted or reviewed verification for correction;
  a signed-off or released one stays as signed. The evidence it pins stays immutable.
- **A service appointment** opens scheduled and can be cancelled while it's
  unperformed. Only the engineer its `performed_by` names, who recorded it, signs it off
  or submits it.
- **An impact case** is pinned to its own choice when it's opened, not copied from the
  failed calibration: the two open in different states. Equipment QA signs off its
  research disposition, and isn't whoever opened or assessed the case.

Each starter binds its slots to the roles these plugins already declare, so a project
keeps who it has given them to. The plugin manifest has no `starters:` key and the server
has no recipes (ADR 0303).

## Consequences

- An experiment, verification, service or impact case keeps the procedure it was made
  under. Capturing evidence, rerunning an action or a later choice doesn't change it.
- A project, or the deployment's default, has to choose before these records can be made.
  The dev seed chooses as an Admin would.
- Research verifications and impact dispositions now need a second person. A lab that
  wants one person to sign their own declares a procedure that says so.
- Before M1 the plugins' migrations are regenerated, and nothing keeps the old recipe IDs
  or settings.
