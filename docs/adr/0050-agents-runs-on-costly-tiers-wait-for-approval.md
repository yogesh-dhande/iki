# 0050. A person authorises costly runs across launch channels

- Status: Accepted
- Date: 2026-11-11
- Amended by [0079](0079-workflows-are-dags-of-ordinary-runs.md)'s 2026-12-11 amendment: approving runs whose plugin moved to another commit since they were asked for ends them with `action_changed`, as a workflow step's approval does

## Context

Labs need a record of who authorised costly work, how much an agent may
spend automatically, and when a person must decide again.

## Decision

- **A person authorises costly runs.** An active person launching from
  their own signed-in web session decides at launch. For every other
  container or VM run, or a call to a priced outside API on any tier,
  Iki checks the credential's live pre-authorisation. Other transfers
  to outside APIs require a person's agreement (ADR 0130). Work on the
  remaining tiers without transfers queues immediately.
- **One rule for all launchers.** REST, MCP, the SDK, the CLI, triggers,
  calculations, workflow steps and reproductions all use this decision.
  Each step checks its original credential again when it starts.
  A reproduction checks the original run's grant and uses the
  credential asking for the new run for its own budget.
- **One monthly budget per credential.** A signed-in person may set,
  change or revoke a pre-authorisation for a token, an OAuth grant
  (including a delegation) or a trigger enablement in the web app.
  A token-specific choice takes precedence over the grant, including
  when its budget is spent. The amount covers all projects together,
  in the deployment's currency. The person must be able to launch
  the kinds they select. Each launch checks both the person's and the
  credential's current authority in its project. All applicable kinds
  must be covered. The expiry is optional and bounded by the credential.
  Revocation, expiry and ending the credential stop automatic launches.
  Turning on a trigger again creates a new enablement.
- **Reserve the estimate in the launch transaction.** Iki locks the
  pre-authorisation until the runs and their reservations commit. The
  estimate covers all the batch's new runs. Reused results cost nothing.
  Iki uses recent typical cost or the template price for the timeout
  (ADR 0070), with call prices for outside APIs. It compares that estimate
  with the balance for the UTC calendar month (ADR 0071). Each unfinished
  run reserves the part of its estimate above its recorded and ongoing
  costs. Finishing releases that reservation. Actual cost can exceed an
  estimate. A missing estimate or insufficient balance sends the request
  to the person with an explanation. Project, team and organisation
  budgets still apply.
- **Attribution.** Each covered run names its pre-authorisation. The
  audit log names the person who set, changed or revoked it and the
  terms they chose.
- **One request per launch.** A launch that needs a decision shares one `RunApproval`. A
  batch is approved or declined together, so the person makes one decision.
  The request records who it acts for and the OAuth app that asked.
- **Waiting for a decision.** The runs are `awaiting_approval`, and their jobs are
  pinned to the plugin code they were launched with (ADR 0047), in a state
  no worker leases. Waiting runs don't count against waiting-runs quotas.
- **Only the person decides, only in the web app.** The person the app acted
  for approves or declines on the run's page. They're told by a notification
  that links to it. For a service account using its own token, a request
  outside its budget goes to the person who set it. A trigger asks the
  Admin who turned it on. Only a person in a web session can decide
  (`web_only`).
- **Approving checks again.** The person must still be allowed to run the
  tier in the project, the project must not be archived, and the
  waiting-runs quotas must have room. Then the jobs join the queue as if just
  launched.
- **Declining ends the runs** unstarted, with an optional note the agent can
  read. Cancelling every run a request holds settles it too.
- **Requests expire after 7 days.** The `maintain` job expires requests
  nobody decided, ending their runs. A request that's due is treated as
  expired at once, even before the job runs.
- Each step is audited: `run.approval_requested`, `run.approved`,
  `run.declined` and `run.approval_expired`.
- The MCP tools `run_action` and `run_batch` tell the agent, outside the
  data fence, that its runs wait, and give the page where the person
  decides.

## Consequences

- Positive: costly work started by an agent always has a person's decision
  on the record, made where an agent can't act.
- Positive: approving later still runs exactly the code that was asked for.
- Negative: pending reservations can delay another launch until an
  earlier run finishes and its actual cost is known.
- Negative: approving a request takes a visit to the web app.

## Alternatives considered

- **Approving with a scope:** a scope an agent could be granted would let it
  approve its own runs.
- **A budget per person** would let one integration consume what the
  person meant to reserve for another.
- **One request per run:** a batch of a hundred would need a hundred
  decisions.
