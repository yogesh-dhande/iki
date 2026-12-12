# Working on Iki

These rules apply to everyone who changes Iki, people and coding agents
alike. Read [CONTRIBUTING.md](CONTRIBUTING.md) first: its ground rules,
workflow and checks apply here too. This file adds design and testing rules
the project has settled on, so every agent follows them without being told
again.

## Design

- **One path when possible.** Build one efficient, well-tested mechanism
  that covers every size and case, rather than tiers, modes or fallbacks for
  the same job. Avoid extra paths that must be built, documented, tested live and
  kept working separately whenever possible. Offer a second path
  only when no single design can work, and say why in the ADR. When you find
  two paths for the same job, propose collapsing them.
- **The same architecture on every cloud.** Design a capability once, then
  map it onto each cloud's services. The implementation may differ where the
  clouds offer different things. The architecture doesn't. Where a cloud
  can't provide a piece, name that cloud's equivalent rather than forking the
  design. An ADR for a cross-cloud capability covers every cloud side by
  side.

## Live cloud tests

Live tests run against real cloud accounts. They cost money and take hours,
so each run must find every failure it can, not just the first.
`make live-due` shows which live tests a change makes due. Live tests never
run in CI.

1. **Rehearse the whole run locally first.** Run the live driver itself end
   to end, against a kind cluster and fakes of the cloud CLIs and APIs, before
   any live attempt. Use the real error messages saved from earlier runs as
   fixtures, short token lifetimes, and real waits for rollouts rather than
   sleeps. A live attempt starts only once the rehearsal passes.
2. **Probe cloud assumptions cheaply.** Check each assumption about how a
   cloud behaves with a small probe that takes minutes and costs cents, before
   the full run. Examples: what a restored database is given, which IAM checks
   a restore makes, what a new project lacks. Run probes and first installs
   in a new, empty project or account where possible, because existing state
   hides first-install bugs.
3. **Make stages independent.** Each stage starts from a known state of its
   own, so one failure doesn't turn every later stage into a knock-on. Report
   every stage's result. Mark a knock-on failure as one, and classify every
   other failure as a product bug or a test-harness bug.
4. **Fix and resume rather than rebuild.** When a late stage fails, keep the
   environment for a bounded time within the approved budget, fix the cause
   locally, and rerun only that stage. Rebuild only when the fix changes the
   infrastructure itself. Teardown runs at the end of every run, and is then
   verified through each service's own API.
5. **Leave a local test behind.** Every bug a live run finds gets the
   cheapest local test that would have caught it, such as a unit test, a
   Terraform test or a kind test, so it never needs a live run to find again.
   Test runbook procedures as the sequence the runbook gives, with the pinned
   tool versions.
6. **Count every cost.** A run's cost report includes every resource the
   run created, including ones made by restores or clones that no apply
   adopted. A ledger must never under-report.
7. **Run GCP first.** When a change needs live runs on both clouds, run
   GCP first, fix what it finds locally, then run AWS. GCP has the larger
   test budget, so faults the clouds share cost less to find there.
