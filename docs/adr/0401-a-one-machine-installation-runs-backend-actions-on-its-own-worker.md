# 0401. A one-machine installation runs backend actions on its own worker

- Status: Accepted
- Date: 2026-12-25
- Amends: [0400](0400-a-one-machine-installation-runs-every-first-party-plugin.md)
  (a backend run on one machine runs there) and
  [0360](0360-a-signed-installer-runs-iki-on-one-machine.md) (the memory
  the installer asks of a machine)
- Builds on [0043](0043-workers-lease-jobs.md),
  [0061](0061-container-tier-runs-get-pods-of-their-own.md) and
  [0155](0155-workers-and-runs-reach-only-the-server-storage-and-the-proxy.md)

## Context

A one-machine installation runs every first-party plugin
([ADR 0400](0400-a-one-machine-installation-runs-every-first-party-plugin.md)).
Most of those plugins' actions run on the backend tier: a DNA sequence's
composition, a plasmid's map, an oligo's properties. A backend action runs
on a worker that leases its job from the server
([ADR 0043](0043-workers-lease-jobs.md)), in an environment
built into the worker's image, on a machine a compute file binds it to. A
lab on one machine needs those actions as much as a lab on a cluster.

Five first-party environments run as container images of their own: the
protein plugin's structure and alignment tools, the DNA plugin's alignment
tools, and the antibody plugins' numbering and structure tools. They run on
the container tier, which gives each run a pod of its own
([ADR 0061](0061-container-tier-runs-get-pods-of-their-own.md)).

## Decision

**Each release builds a first-party worker image.** `iki-worker-first-party`
is the stock worker image with every first-party plugin and its built
environments, from the same lock as the first-party server image, through
`iki deploy build --workers` and `deploy/worker.Dockerfile`, as a lab's
deployment builds its worker. `scripts/ci/first-party-image.sh server|worker`
builds either. The image is scanned, signed and attested as the others are,
for amd64 and arm64. The signed manifest's `first_party` block names its
digest as `worker_image_digest`, beside the server image's; the release
verifies both before signing the manifest; the installer package's
`release.json` names it as `worker_image`; and an upgrade refuses a package
whose worker image isn't the one its manifest names.

**The compute file binds every backend environment to one template.**
`deploy/first-party/compute.yaml` has one `backend_pool` template, `backend`,
with 1 CPU, 2 GiB of memory and 10 GiB of scratch space, and binds every
first-party environment that runs on the backend tier to it. The release
writes it beside the plugin lock from the same commit, so both first-party
images carry it. The largest job a first-party backend action asks for is
the protein plugin's structure imports, at 2 GiB. The five container-tier
environments stay unbound. A test checks that the file binds every backend
environment and no container one, and that its template is the installer's
worker and fits every backend job.

**The installer makes the worker's token once Iki's database is ready.**
After its readiness check, the installer's `worker` step runs
`iki-server create_registration_token --tier backend --auto-approve` with
the label "This machine's backend worker", stores the token in the
`iki-worker-registration` Secret, and upgrades Iki's release with the
worker, with nothing to migrate. It waits until the worker has registered.
The chart values include the worker exactly when that Secret exists, so a
resumed install, a change of settings and an upgrade all give the same
values. An upgrade keeps the token and moves the worker to the new
release's image. The token shows under Compute → Workers, where a Compute admin can
revoke it, as any other.

**One worker pod runs one job at a time.** `backendWorkers.replicas` is 1,
with a request of 1 CPU and 2 GiB, a 2 GiB limit and 10 GiB of scratch
space: the template's capacity, which the worker reports to the server.

**The worker reaches Iki as a browser does.** On a machine on a network, its
server URL is Iki's own address. CoreDNS answers that name inside the
cluster with Traefik's Service, as it does for the bundled store's name, and
the worker's network policy lets it reach Traefik on the port its pods take
HTTPS on. Its token and results travel over TLS, checked against the same
certificate browsers see. When Iki's certificate or an external store's
comes from the institution's CA, the worker trusts a bundle in the
`iki-worker-ca` Secret: those CAs, with Ubuntu's public CAs when the other
service has a public certificate. A change of settings that replaces a CA
makes the bundle again under a new name, which restarts the worker with it.
On a machine alone (`--loopback`), nothing travels over a network: the
worker reaches Iki's web pods inside the cluster over HTTP, which the
network policy allows from the worker's pod alone, and signed URLs for the
worker name the store inside the cluster.

**The installer asks for the worker's memory.** The memory Iki keeps beside
its database gains the worker's 2 GiB: 8.5 GiB, so the smallest machine has
10.5 GiB, and preflight needs 10 GiB available. Preflight's refusal says
so: "This machine has 9.7 GiB of memory, and Iki needs 10.5 GiB: 8.5 GiB
for Ubuntu, k3s, Iki's own pods, its restore test and the worker that runs
actions, and 2 GiB for its PostgreSQL. Add memory, or use a larger
machine."

**A laptop's guest gets the server's minimum, and fits a 16 GB laptop.**
iki-personal's guest, a Lima VM on a Mac and WSL on Windows, is the
one-machine installation, so the same preflight sizes it. Its kernel keeps
about a third of a GiB of what it's given (328 MiB of a 12 GiB drill guest),
so the guest gets 11 GiB: the server's 10.5 GiB in whole GiB. macOS or
Windows keeps 4 GiB beside it, so a laptop needs 15 GiB, and a 16 GB laptop,
which reports 15.5 GiB or more, runs Iki. On Windows, WSL's default is half
the computer's memory, so preflight asks for `memory=11GB` in `.wslconfig`.
The worker keeps its 2 GiB on a laptop too: one template and one image serve
every one-machine installation, and the drills' peak use of a 12 GiB guest,
through both upgrades, was 4.3 GiB.

**A container-tier action says it needs a container tier.** On a deployment
whose compute file has no container-tier template, a container-tier action
is unavailable, before any other compute reason, with:

> It runs in a container image of its own, on the container tier, which
> this deployment doesn't have. Run it on a deployment with a container
> tier.

A launch is refused with that reason, rather than queued to wait.

## Consequences

- Positive: on one machine, every first-party action that needs no
  container image runs, in the same environments and with the same results
  as on a cluster.
- Positive: the worker's image, token and trust are made by the same release
  and installer that made the server, so an upgrade moves both together.
- Negative: each release builds, scans and signs one more image on two
  architectures, of about 2.8 GB each, and an install pulls it.
- Negative: the smallest machine Iki installs on has 2 GiB more memory.
- Neutral: an action that reaches hosts on the internet needs the egress
  proxy ([ADR 0053](0053-runs-reach-the-internet-through-an-egress-proxy.md)),
  which a one-machine installation doesn't run; such an action says so.

## Alternatives considered

- **The worker reaches the web pods directly on every machine.** Rejected:
  on a machine on a network, Iki serves only HTTPS, and the worker's token
  would travel without TLS. Going through Traefik checks the same
  certificate browsers see, as Iki's pods already do for the bundled store.
- **The chart makes the token.** Rejected: the token lives in Iki's
  database, which the chart's migration only creates. The installer's step
  runs once the database is ready.
- **A container tier on the one machine.** Rejected: it adds a provisioner,
  run namespaces with their own policies and an image admission controller
  to every installation, for five environments that tools beside the
  installation's own already serve better on a cluster.
