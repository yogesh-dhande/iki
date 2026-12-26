# 0400. A one-machine installation runs every first-party plugin

- Status: Accepted
- Date: 2026-12-25
- Amends: [0357](0357-stock-deployments-record-an-explicit-empty-plugin-lock.md)
  (the installer runs a first-party image, not a stock one),
  [0360](0360-a-signed-installer-runs-iki-on-one-machine.md) (the server
  image the installer runs) and
  [0399](0399-a-queued-run-says-when-no-worker-is-big-enough.md) (a backend
  run with no backend worker at all says why)
- Builds on [0034](0034-deployment-lockfile-and-plugin-builds.md) and
  [0350](0350-deployment-preflight-checks-one-upgrade-hop.md)

## Context

The installer puts Iki on one server or laptop
([ADR 0360](0360-a-signed-installer-runs-iki-on-one-machine.md)). A lab
that starts there records plasmids, oligos, samples, assays and inventory
from its first day, and later moves its work to a larger deployment with
bundles. Iki's first-party plugins, in `plugins/`, hold those record types
and workflows. A cloud or Helm deployment gets them through its config
repository's plugin lock and `iki deploy build`
([ADR 0034](0034-deployment-lockfile-and-plugin-builds.md)).

## Decision

**Every one-machine installation runs every first-party plugin.** Each
release builds a second server image, `iki-server-first-party`, and the
installer runs it in place of the stock `iki-server`.

**The image is built the way a lab's deployment builds one.** The release
writes a plugin lock that pins every plugin in `plugins/` to the release
commit, from Iki's repository, all active, sorted by name. It runs
`iki deploy build` on that lock and builds `deploy/plugins.Dockerfile` on
the stock server image of the same release, for amd64 and arm64.
`scripts/ci/first-party-image.sh` holds the steps, and the release, its
dry run and the installer drills all run it. The image is scanned, signed
and attested as the stock images are, and published by digest.

**The release manifest pins it.** The signed manifest gains a
`first_party` block: the image's index digest, the lock's SHA-256 and the
plugins' names. The migration anchor still names the stock server image,
whose migrations the first-party image carries unchanged. Before signing
the manifest, the release verifies the first-party image's signature and
provenance, as it does the stock image's.

**The installer and upgrade use it.** The installer package's
`release.json` names the first-party image, its lock's digest and its
plugins, and packaging refuses a manifest without them. The install plan
says the image carries every first-party plugin, and how many. An upgrade
checks that the candidate package's image and lock digest match its
signed manifest, and gives the candidate's lock digest to the deployment
preflight ([ADR 0350](0350-deployment-preflight-checks-one-upgrade-hop.md)).
The image carries its own lock, so the installer mounts no stock lock
ConfigMap; the stock lock of
[ADR 0357](0357-stock-deployments-record-an-explicit-empty-plugin-lock.md)
is for Helm deployments that run the stock image.

**There is no per-installation choice of plugins.** A plugin lock entry is
active or purged, and purging drops its tables, so choosing plugins at
install time would make a later move or upgrade depend on that choice.
The plugins add about 50 MB to the server image.

**A backend action waits, and says why.** Most first-party actions run on
the backend tier. A one-machine installation registers no backend worker
yet, so a backend run waits with the reason:

> No backend worker is registered with this deployment, so nothing can run
> it yet. A Compute admin can register backend workers under Compute →
> Workers.

It is the same `waiting` reason that says no worker is big enough
([ADR 0399](0399-a-queued-run-says-when-no-worker-is-big-enough.md)), and
comes in its place: before a quota's, since a quota frees up and a missing
worker doesn't. A managed pool that has scaled to nothing still counts as
a worker, by its size. Self-hosted runs keep `needs_worker`.

### Next: a backend worker on one machine

The second step runs the backend actions on the same machine, so every
first-party action that needs no container works there:

- **The worker image.** The release also builds `iki-server-first-party`'s
  worker, from `deploy/worker.Dockerfile` with the same lock: about 2.8 GB
  per architecture, with every plugin's built environments. It is scanned,
  signed, attested and pinned in the manifest's `first_party` block beside
  the server image.
- **The token.** The installer makes a backend-tier registration token
  through `iki-server`, as an approved one, stores it in a Secret, and
  gives it to the chart's `backendWorkers.registrationToken`. A rotation
  and a restore make a new one, and an upgrade keeps it.
- **One worker pod.** `backendWorkers.replicas: 1`, its server URL inside
  the cluster, sized to the machine: one job at a time.
- **Memory.** The install preflight adds the worker's memory to what it
  asks of the machine, which may raise the 8 GiB minimum.
- **Container-tier actions.** The five first-party environments that run
  as container images (protein structure and alignment, DNA alignment,
  antibody numbering and antibody structure) need the container tier. On
  one machine, a run of one says it needs a deployment with a container
  tier, rather than waiting.

## Consequences

- Positive: a lab on one machine records its real work in the same types a
  larger deployment has, so a move to that deployment is a bundle of the
  same records.
- Positive: one way to build a deployment's image, with plugins, for the
  release and for every lab.
- Positive: the upgrade preflight checks the plugins' migrations against
  the installation's database, as on any deployment.
- Neutral: the installer's sample stays the Tox21 screen in core types
  ([ADR 0360](0360-a-signed-installer-runs-iki-on-one-machine.md)), so every
  deployment can load it.
- Negative: each release builds, scans and signs one more image on two
  architectures.
- Negative: until the second step, backend actions on one machine wait.

## Alternatives considered

- **Core types only on one machine.** Rejected: a lab's first records would
  have to be retyped before a move, and the installation would be the one
  deployment unlike every other.
- **Choosing plugins at install time.** Rejected for the reasons above.
- **Installing plugins on a running installation from its own lock.**
  Rejected: it needs a build on the lab's machine, with its toolchains and
  network, for what the release can build once and sign.
