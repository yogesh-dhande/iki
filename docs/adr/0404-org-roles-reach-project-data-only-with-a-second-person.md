# 0404. Org roles reach project data only through the operator or a second person

- Status: Accepted
- Amended by [0421](0421-programs-and-agents-share-the-api-contract.md)
- Date: 2026-12-25
- Amends: [0024](0024-project-access-and-org-admin-boundaries.md) (how its
  promise holds for workers and provisioning),
  [0026](0026-saml-and-scim-provisioning.md) (a SCIM token works once a second
  Org Admin approves it; who someone is at the provider changes only through
  the token that provisioned them until they sign in),
  [0043](0043-workers-lease-jobs.md) and
  [0048](0048-backend-workers-run-in-baked-isolated-pods.md) (the operator
  makes the backend, container and VM tiers' registration tokens),
  [0112](0112-self-hosted-workers-belong-to-teams.md) (a second Compute admin
  approves each self-hosted machine),
  [0133](0133-a-slurm-cluster-runs-container-tier-jobs-its-templates-place.md)
  (the operator makes a Slurm login node's token) and
  [0348](0348-workers-prove-possession-of-a-machine-key.md) (only the
  operator's tokens approve workers unattended)
- Builds on [0075](0075-environment-setup-builds-and-managed-volumes.md)'s
  two-person approval

## Context

ADR 0024 says Compute Admins and Auditors get no project access from their
org roles, and Org Admins read a project's data only through a visible
membership. Two kinds of credential reach across projects without a
membership:

- **Worker registration tokens.** A worker that leases a job gets its
  inputs' values and the run's secrets, and reports its results. A worker on
  the backend, container or VM tier takes any project's runs on its tier; a
  self-hosted one takes its teams' runs.
- **SCIM tokens.** A SCIM token says who everyone is at the identity
  provider: a person's `externalId`, `userName` and email, which their first
  sign-in links their account by.

Both are needed: labs register their own machines, and identity teams
connect provisioning without cluster access. ADR 0024's promise holds if
no one person in an org role can make such a credential work by themselves.
This decision says who does.

## Decision

**Only the operator makes the tokens whose workers take every project's
runs.** Backend, container and VM pools, and a Slurm cluster's login node,
register with a token the operator makes inside the deployment with
`iki-server create_registration_token` (`--tier`, `--slurm-cluster`,
`--auto-approve`, `--expires-in-days`). Running it is the proof of
authority, as for `setup_link`. `POST /api/v1/compute/registration-tokens`
makes only self-hosted tokens. It answers 422 for a request that supplies
`tier`, `auto_approve` or `slurm_cluster`. Compute → Workers makes only
self-hosted tokens, and says the operator makes the rest. Operator tokens
still list there, made by "an operator", and Compute admins can revoke them.

**A second Compute admin approves each self-hosted machine.** That includes
instrument collectors (`collection_only`). Whoever made a worker's
registration token, or the workload identity trust it registered through,
can't approve it, release it from quarantine, or widen the projects whose
runs it takes; another Compute admin does. This is ADR 0075's rule for setup
builds: whoever asked can't approve, as a pull request's author can't. The
worker's `made_by` lists those people, and the page offers Approve and
Release only to others. Two Compute admins can still act together; each
approval is in the audit log with its reason.

**Only the operator's credentials approve workers unattended.** A token
the operator made with `--auto-approve` approves its workers as they
register. A workload identity trust (ADR 0348) is added by an Org Admin, so
the workers that register through it wait for approval like any other, even
on an auto-approving token, and the trust's maker doesn't approve them.

**A SCIM token works once a second Org Admin approves it.** An Org Admin
makes it under Admin → Sign-in and provisioning, and it is shown once, as
before. It authenticates nothing until another Org Admin approves it on the
same page; whoever made it can't. One token waits at a time, and its maker
or anyone else can revoke it while it waits. During a rotation the overlap
starts at the approval, when the new token starts working. We chose this
over operator-only SCIM tokens because the identity team that connects
provisioning seldom has cluster access, and because it is the same
two-person approval workers and setup builds have, so there is one rule to
learn.

**Until someone signs in, who they are at the provider changes only
through the token that provisioned them.** Iki records which token
provisioned each person. A change to the `externalId`, `userName` or email of
someone who has never signed in is refused with 403 from any other token,
and so is provisioning a never-signed-in account again from another token
after it was deprovisioned. Once they have signed in, their sign-in is
linked, and any live token keeps their profile current. This holds beside
[ADR 0407](0407-an-account-answers-only-to-the-identities-iki-linked.md):
SCIM takes over an account someone already signs in to only when the
provider vouches for it, and an account SCIM provisioned answers only to the
token that provisioned it until that first sign-in.

**The same on every deployment.** A one-machine installation, the dev
cluster, and the GCP and AWS deployments all make their pools' tokens the
same way: the operator runs `create_registration_token` inside the
deployment and stores what it prints in the pool's Secret. Nothing here
depends on a cloud's services.

## Consequences

- ADR 0024's promise holds for workers and provisioning: no Compute admin or
  Org Admin reads or writes a project's runs, or becomes someone else at
  sign-in, by themselves.
- A deployment with one Compute admin can't approve that admin's self-hosted
  machines until it appoints a second, and one with one Org Admin can't turn
  on SCIM until it has two. Regulated labs expect that separation; a small
  lab appoints a colleague, as it does for setup builds that ask for
  approval.
- Connecting a Slurm cluster or a backend pool needs the operator. Both are
  done once per pool, by whoever installs the deployment.
- After a rotation, the provider can't change the `externalId`, `userName` or
  email of someone the previous token provisioned who still hasn't signed
  in. Their first sign-in still finds them by what was provisioned, and from
  then on the new token keeps them current.
- A pool that registers through a workload identity trust has each machine
  approved by a Compute admin.

## Alternatives considered

- **Trust Compute admins with all run data**, and say so in ADR 0024 and on
  the role grant. Simpler, but every Compute admin account would become a key
  to every project's inputs, secrets and results, which ADR 0024 set out to
  avoid.
- **Project Admins approve the self-hosted machines that take their
  projects' runs.** Closest to need-to-know, but a machine for a team with
  many projects would wait on many people. A second Compute admin is the
  separation the other compute approvals use.
- **Only the operator makes SCIM tokens.** One fewer approval to build, but
  identity teams and hosted deployments would need cluster access for a task
  they do from the provider's console.
