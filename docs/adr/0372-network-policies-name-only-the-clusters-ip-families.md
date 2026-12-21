# 0372. Network policies name only the cluster's IP families

- Status: Accepted
- Date: 2026-12-06
- Refines: [0155](0155-workers-and-runs-reach-only-the-server-storage-and-the-proxy.md) and [0097](0097-reference-aws-infrastructure-in-opentofu.md)

The network policy includes the recovery-owned standby endpoint when that database serves. See [ADR 0377](0377-recovery-administrators-own-the-database-standby.md).

## Context

The chart's egress rules that reach public addresses name both families: `0.0.0.0/0`
without the private, link-local and loopback ranges, and `::/0` without `fc00::/7`,
`fe80::/10` and `::1/128`. The identity provider's, email's, webhooks' and the egress
proxy's rules all have this shape. On a cluster of one family, the other family's
blocks match nothing, and most network policy implementations ignore them.

AWS's VPC CNI network policy agent (v1.4.0 on EKS 1.37) doesn't. On an IPv4 cluster it
writes the exceptions of the `::/0` block into its IPv4 map. A key with a /128 prefix
doesn't fit, so the write fails with `invalid argument`, and every map write for a pod
that policy selects fails with it.

The failure is easy to miss:

- The first pods of a ReplicaSet start before the agent knows which policies select
  them, so a fresh install comes up and passes its checks.
- From then on, each pod the agent already knows the policies for is refused a network
  as it is made: `failed to setup network policy`. In the live AWS test, the first web
  rollout after stand-up (turning on the read replica, ADR 0368) never finished.
  Its second new pod stayed in ContainerCreating until the rollout's deadline.
- The agent's maps for the running pods failed to update too. Every earlier AWS live
  run most likely ran with Iki's network policies unenforced, and nothing noticed: no
  check tried a connection the policies deny. Iki isn't deployed anywhere yet, so no
  customer's deployment was exposed.

The live run proved the cause. Two probe pods were made on the same node, each with a
policy allowing DNS, one VPC address and HTTPS to public addresses. Under the policy
with only the IPv4 block, the agent wrote its maps. Under the one that added the `::/0`
block, every write failed with the same error.

## Decision

The chart takes `networkPolicy.ipFamilies`, the cluster's IP families: `[IPv4, IPv6]` by
default. Every egress peer list goes through one helper, `iki.peers`. It keeps only the
address blocks of those families, and other peers as given. The helper covers the
chart's egress rules, workers' rules, the provisioner's and the operator bootstrap's.
Ingress peers are left as given: none of the chart's defaults name an IPv6 block there.

A rule whose blocks are all of the other family fails to render. Leaving it in with no
peers would allow every destination. Only the listed names are accepted (IPv4, IPv6).

`deploy/aws/production` sets `ipFamilies` to `[IPv4]`, as its EKS clusters are. It also
no longer lists the Pod Identity agent's IPv6 address.

Google Cloud's root keeps the default. Its live test hasn't yet made a new pod after
stand-up, so nothing has shown whether GKE's dataplane has the same fault.

Both clouds' live suites now prove the policies hold, through one shared check
(`check_network_policies_hold`). It rolls the web pods out afresh after stand-up, then
works from the newest one:

- The cluster's DNS, which the policies allow, must answer.
- A listener in a namespace no policy selects, on a port no rule allows, must not answer.
  A pod beside the listener must reach it, to show the listener is up.
- No pod anywhere may have been refused a network over its policies.

The check deletes its namespace when it's done. A denied connection that opens, or a
network-policy setup failure, fails the run.

## Consequences

- AWS deployments can roll out new pods, and the agent can write their network
  policies' maps in full. The next live run checks both.
- An operator who runs the chart on an IPv4 or IPv6 cluster whose agent has the same
  fault sets `ipFamilies` to match. Their own rules then keep only blocks of that
  family.
- The chart's tests check that an IPv4 cluster gets no IPv6 block anywhere and loses
  none of its IPv4 blocks. They also check that AWS's production values name no IPv6
  block.
- Unenforced policies now fail a live run instead of passing unnoticed. The AWS
  suite's tier-on rollout exercises new pods too. When an install or upgrade with
  `--wait` fails, the live harness reports which pods never turned ready and why.
- Google Cloud's next live run, the recovery run, is the first to run the probe there.
  Until it passes, it's an open check.
