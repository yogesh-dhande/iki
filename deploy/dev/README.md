# Local development cluster

Iki runs on Kubernetes everywhere, including your laptop. Locally that means a
[kind](https://kind.sigs.k8s.io/) cluster driven by [Tilt](https://tilt.dev/),
deployed with the same Helm chart as production (`deploy/helm/iki`).

## Requirements

- Docker, with about 10 GB of memory available to it
- `kind`, `kubectl`, `helm` (v4) and `tilt`. On macOS:
  `brew install kind kubernetes-cli helm tilt-dev/tap/tilt`
- `jq`, `curl` and [`uv`](https://docs.astral.sh/uv/) for the end-to-end checks

## Usage

```console
make dev-up          # start the product cluster and Tilt UI at http://localhost:10350
make dev-creds       # print the generated passwords and keys
make dev-sso         # set up sign-in through Keycloak (bob becomes the admin)
make dev-e2e         # seed and check the running product cluster
make dev-product-ci  # headless product cluster, science seed and restore check
make dev-ci          # headless fixture cluster, science and integration checks, then restore
make dev-down        # delete the cluster
```

Tilt rebuilds the server image and redeploys whenever code under `server/`
changes. It builds the image as a deployment does: the server image, then
the plugins in [`plugins.lock.yaml`](plugins.lock.yaml), built with
`iki deploy build --allow-local` and added by
[`deploy/plugins.Dockerfile`](../plugins.Dockerfile). To try a plugin you
are writing, add it there with `local:`. `iki deploy build` checks the
plugins' rules and guards with iki-wasm
([ADR 0127](../../docs/adr/0127-plugins-rules-are-checked-at-every-save.md)),
which [`build-wasm.sh`](build-wasm.sh) builds first, in Docker as the server
image does, so the builds need no Rust on your machine.

It builds the worker image the same way: Iki's worker image, then the same
plugins with their environments built in (`iki deploy build --workers`,
[`deploy/worker.Dockerfile`](../worker.Dockerfile)). Once the web pod is up,
[`worker-registration.sh`](worker-registration.sh) makes the workers'
registration token with `iki-server create_registration_token` and stores
it in the `iki-worker-registration` Secret. Delete that Secret to make a new
one. [`compute.yaml`](compute.yaml) binds the plugins' environments to the
worker pod, so their backend actions run there.

## Which cluster to run

For ordinary development, `make dev-up` builds the product plugins in
[`plugins.lock.yaml`](plugins.lock.yaml). Run `make dev-e2e` to populate
and verify the four worked cases for a dose-response plate, a verified
plasmid prep, a lot release certificate and a core facility request.
Both the product and fixture clusters read the same source datasets.

CI runs `make dev-product-ci` and `make dev-ci` on separate, fresh clusters.
When a step of either fails, [`collect-logs.sh`](collect-logs.sh) keeps every
pod's logs in full (a restarted container's previous run's too), the pods as
described and every namespace's events, in a directory under `build/dev/ci-logs/`
(or `DEV_CI_LOGS`), and prints its path last. CI keeps it as the job's
`dev-cluster-logs-*` artifact.
The latter adds the [fixture plugin pins](fixtures/plugins.lock.yaml),
[compute bindings](fixtures/compute.yaml) and [Helm values](fixtures/values.yaml).
The server and worker builds both pass `--test-only` for this overlay.
It includes the [execution fixture's](fixtures/plugins/worker_execution) container and storage checks, the LIMS import and
write-back, and the [hosted-model recipe](../../examples/plugins/hosted_models).
The [FoldCloud fixture](fixtures/fake-foldcloud.yaml) accepts a cancelled job
and delivers a signed callback for a completed one. The seed checks the resumed
run's structure, provenance and billed usage. Each run backs up the seeded
database and checks the restored records and files.

To work on those integrations interactively, run `IKI_DEV_FIXTURES=1 make dev-up`,
then `IKI_DEV_FIXTURES=1 make dev-e2e`. Use a fresh cluster when returning
to the product profile. `make dev-down` deletes the current dev cluster and
its data.

## What runs

| Component                        | Local URL                            | Notes                                                                                     |
| -------------------------------- | ------------------------------------ | ----------------------------------------------------------------------------------------- |
| Iki web (`iki-web`)              | <http://localhost:8000>              | Helm chart with `values-dev.yaml`                                                         |
| Task runner (`iki-tasks`)        | n/a                                  | `iki-server tasks`: sends email and other background work                                 |
| Migrations (`iki-migrate`)       | n/a                                  | Job; web pods turn ready only once it has finished                                        |
| Backend worker (`iki-worker`)    | n/a                                  | Runs backend actions; reaches the web Service over plain HTTP (dev only)                  |
| Postgres 18 (`iki-db`)           | n/a                                  | CloudNativePG, TLS verified with its own CA                                               |
| ClamAV (`iki-clamd`)             | cluster only                         | Scans files using the chart's pinned signatures and FreshClam updates                     |
| SeaweedFS (S3)                   | <http://localhost:8333>              | Bucket `iki`; signed requests only (ADR 0022)                                             |
| Keycloak                         | <http://keycloak.iki.localhost:8080> | Realm `iki` includes `alice`, `bob` and `carol`, OIDC client `iki-web` and a SAML client  |
| Mailpit (email)                  | <http://localhost:8025>              | Catches every email Iki and Keycloak send; nothing leaves the cluster                     |
| Webhook receiver                 | <http://localhost:8090/requests>     | Lists what Iki sent to `http://webhook-receiver.iki.svc:8080/…` webhooks                  |
| Grafana, Tempo, Loki, Prometheus | <http://localhost:3300>              | `grafana/otel-lgtm`; Iki sends OTLP traces and metrics. Dashboards → Iki → Iki (ADR 0098) |

The fixture cluster also exposes the requests received by
[the fake LIMS](http://localhost:8091/requests) and [FoldCloud](http://localhost:8092/requests).
The [LIMS connector example](../../examples/plugins/lims_connector/README.md)
imports from the [fake LIMS](fixtures/fake-lims.yaml) over HTTPS through the
egress proxy. Its [fixture settings](fixtures/settings/lims_connector.yaml)
name the host. The backend worker trusts the dev CA through
`backendWorkers.caSecret`. The connector's actions receive their
`LIMS_TOKEN` from `acme__lims_connector.LIMS_TOKEN` in `iki-run-secrets`.
The fake LIMS mounts that same key to authenticate each request.

The fixture cluster runs the export sandbox (`iki-sandbox`, ADR 0230) for the
[liquid handling example](../../examples/plugins/liquid_handling)'s Tecan worklist
writer. The seed downloads a transfer's worklist through it, and `make dev-e2e`
checks that the sandbox holds no token or credentials and reaches nothing: not
DNS, Postgres, the web pods, the Kubernetes API, a metadata service or the
internet. Only web pods and task runners reach it. The product cluster has no
plugin writers, so it doesn't run the sandbox.

The dna plugin's `ncbi_email` setting is set (`settings/dna.yaml`), so the
cluster can fetch from NCBI, through the egress proxy; a deployment that
leaves it unset doesn't offer the fetch (ADR 0169).

## Signing in

A fresh cluster isn't set up yet. Either run `make dev-sso`, which goes
through the real setup wizard and Keycloak's login page for you, or do it by
hand:

1. `kubectl --context kind-iki -n iki exec deploy/iki-web -c web -- iki-server setup_link`
2. Open the printed link and follow the wizard. The issuer is
   `http://keycloak.iki.localhost:8080/realms/iki`, the client ID `iki-web`,
   and the client secret is in `make dev-creds`.
3. Sign in as `alice`, `bob` or `carol` with the dev user password from `make dev-creds`.

Keycloak lives at `keycloak.iki.localhost` so that your browser and Iki's pods
use the same issuer URL. Browsers resolve every `*.localhost` name to your
own machine, where Tilt forwards port 8080; inside the cluster, `up.sh` adds a
CoreDNS rewrite that points the name at the Keycloak Service. Chrome and
Firefox resolve `*.localhost` on their own; if your browser doesn't (some
Safari versions), add `127.0.0.1 keycloak.iki.localhost` to `/etc/hosts`.

## Working on the web app

`make web-dev` serves the React app with instant reloads at
<http://localhost:5173>, passing pages, the API and sign-in to the cluster.
Sign in at <http://localhost:8000> first. See [web/app](../../web/app/README.md).

## A Slurm cluster in a container

[`slurm/`](slurm) is a whole Slurm cluster in one container: slurmctld, a
slurmd node, slurmdbd with MariaDB, munge, and Apptainer. `make check-slurm`
builds it and a static Linux iki-worker. It then runs
`server/tests/test_slurm_e2e.py`, in which the worker serves the cluster from
its login node against the real server on your machine
([ADR 0133](../../docs/adr/0133-a-slurm-cluster-runs-container-tier-jobs-its-templates-place.md)).
It doesn't need the kind cluster. The image is linux/amd64, because
Apptainer ships no Arm packages, so on an Arm Mac it runs emulated, and
more slowly. It runs privileged, for Apptainer's mounts. CI runs it on every
change to code.

## Security posture

The dev cluster is deliberately close to production:

- The `iki` namespace enforces Pod Security **restricted**. Every pod is
  non-root, drops all capabilities, and uses a RuntimeDefault seccomp profile.
- The chart's NetworkPolicies are enforced (kindnet), so Iki pods can reach
  only DNS, Postgres, the OTLP collector and (web pods only) Keycloak.
  Workers and run pods reach only the server, object storage and the
  egress proxy (ADR 0155). The export sandbox reaches nothing (ADR 0230).
- Every credential is random, generated per cluster by `up.sh`, and never
  written to the repo.
- Every image and the CloudNativePG chart are pinned by digest.

Only Keycloak runs with a writable root filesystem, because its dev mode
builds itself on start.
