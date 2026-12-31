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
make dev-recovery-ci # headless fixture cluster, its checks, then the release exercise
make dev-release-exercise  # upgrade a fixture plugin, find its defect, roll back (fixture cluster)
make dev-journeys    # the nightly lab journeys in Chromium, against the running cluster
make dev-nightly     # headless product cluster, science seed, then the lab journeys
make dev-slurm       # connect a Slurm cluster in a container, as a lab admin would
make dev-slurm-down  # disconnect and stop it
make dev-down        # delete the cluster
```

Tilt rebuilds the server image and redeploys whenever code under `server/`
changes. It builds the image as a deployment does: the server image, then
the plugins in [`plugins.lock.yaml`](plugins.lock.yaml), built with
`iki deploy build --allow-local` and added by
[`deploy/plugins.Dockerfile`](../plugins.Dockerfile). To try a plugin you
are writing, add it there with `local:`. Paths are relative to the lockfile.
For a plugin named `sample-intake` beside the Iki checkout, use
`local: ../../../sample-intake`. Tilt watches the directory and rebuilds both
images when you edit the plugin. `iki deploy build` checks the
plugins' rules and guards with iki-wasm
([ADR 0127](../../docs/adr/0127-plugins-rules-are-checked-at-every-save.md)),
which [`build-wasm.sh`](build-wasm.sh) builds first, in Docker as the server
image does, so the builds need no Rust on your machine.

It builds the worker image the same way: Iki's worker image, then the same
plugins with their environments built in (`iki deploy build --workers`,
[`deploy/worker.Dockerfile`](../worker.Dockerfile)). Once the web pod is up,
[`worker-registration.sh`](worker-registration.sh) makes the workers'
registration token with `iki-server create_registration_token --operator "$USER" --auto-approve`
and stores it in the `iki-worker-registration` Secret. Delete that Secret
and rerun the script to replace an older token without auto-approval. [`compute.yaml`](compute.yaml) binds the plugins' environments to the
worker pod, so their backend actions run there.

The cluster never pulls an image built on your machine. `kind load` puts it on
the node, and it can return a moment before the kubelet sees the image.
[`local-images.yaml`](manifests/local-images.yaml) sets
`imagePullPolicy: Never` on every container whose image name starts with
`iki-`, so an early pod waits as `ErrImageNeverPull` and starts once the image
arrives. Without it, the pod asks docker.io, and `tilt ci` ends on the failed
pull. Setting the policy in a manifest has no effect, because Tilt replaces
it with `IfNotPresent`. Give any new local image a name that starts with
`iki-`.

## Try a plugin you're writing

Add the plugin to [`plugins.lock.yaml`](plugins.lock.yaml) with a `local:`
path from this directory. For the plugin template copied beside the Iki
checkout as `sample-intake`:

```yaml
- { name: yourlab/sample_intake, local: ../../../sample-intake, state: active }
```

The template's action runs on the container tier, so bind its environment to
one of the cluster's container templates in [`compute.yaml`](compute.yaml).
`container-structures` has 0.25 CPU and 1 GiB of memory, which covers the
template's `tools` environment:

```yaml
apiVersion: iki/v1
kind: EnvironmentBinding
environment: yourlab/sample_intake.tools
templates: [{ template: container-structures }]
```

Add one binding for each environment your plugin declares. A records-only
plugin has none, so it needs no binding. Without a binding, the build warns
that the environment is unbound, and Iki refuses its actions at launch. Then
start the cluster with `make dev-up`. A container run you start from Python
or the CLI waits for your approval: open it in Iki and approve it there.

## Which cluster to run

For ordinary development, `make dev-up` builds the product plugins in
[`plugins.lock.yaml`](plugins.lock.yaml). Run `make dev-e2e` to populate
and verify the four worked cases for a dose-response plate, a verified
plasmid prep, a lot release certificate and a core facility request.
Both the product and fixture clusters read the same source datasets.

## Lab journeys

[`journeys/`](journeys) holds whole pieces of lab work, each done the way a scientist,
QA or an admin does it, in Chromium through Keycloak and Iki's pages: registering a
plasmid from GenBank, releasing a dose-response result under Regulated QC, a request to
a core facility, and so on. Each says what its people do as it goes, waits for what they
would see, and works in a project of its own, so it can run again on the same cluster.
The nightly workflow runs them on a fresh product cluster after the seed
(`make dev-nightly`). Against yours, after `make dev-up`:

```console
make dev-journeys                   # every journey (sets sign-in up first if need be)
deploy/dev/journeys.sh -k plasmid   # pytest's arguments pick some
```

A failed journey prints what each person had on screen, and leaves their screenshots and
Playwright traces under `build/dev/journeys` (`uv run playwright show-trace <zip>`).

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
run's structure, provenance and billed usage. The compounds check uses
[recorded PubChem replies](fixtures/pubchem) and exercises both a missing
compound and a service outage through the egress proxy. Each run backs up the seeded
database and checks the restored records and files. It then runs the chart's
migration Job from the verified recovery point, as an upgrade does. The checks
run management commands in a pod of their own ([`ops-pod.sh`](ops-pod.sh)),
never beside the web server, whose memory limit they would share.

To work on those integrations interactively, run `IKI_DEV_FIXTURES=1 make dev-up`,
then `IKI_DEV_FIXTURES=1 make dev-e2e`. Use a fresh cluster when returning
to the product profile. `make dev-down` deletes the current dev cluster and
its data.

## The release exercise

[`release-exercise.sh`](release-exercise.sh) proves a rollback the way an operator would
do one ([ADR 0344](../../docs/adr/0344-deployment-migrations-start-from-a-verified-recovery-point.md),
the runbook's [roll back to the recorded point](../../docs/disaster-recovery.md#roll-back-to-the-recorded-point)).
A scientist enters compound stocks under the test fixture
[`fixtures/compound_stocks`](fixtures/plugins/compound_stocks) 1.0.0. A recovery point is
verified on an isolated restore, and the upgrade to
[1.1.0](fixtures/upgrades/compound_stocks), a new server image with a data migration, runs
from it as the chart's migration Job, with no override. A check then finds 1.1.0's
deliberate defect: its molar concentrations are a thousand times too low. The rollback
reads the point from the archived audit stream (`rollback_point`), fences the deployment,
restores the backup into a new database, puts the manifest's file versions back
(`restore_file_versions`), and checks the restore with 1.0.0's image (`verify_rollback`,
`check_restore --external --hashes --volumes`) before serving it. Meanwhile the same backup
restores onto 1.1.0: as the deployment's database, upgraded by 1.1.0's migration Job from the
verified point, then read back with 1.1.0's image, its stocks, certificates' bytes, volume
versions and audit history as 1.0.0 recorded them. It passes only if 1.0.0 is active, the
stocks, certificates and audit history are as they were at the point, and the archived
stream still holds the failed upgrade's events. Neither version of the fixture is a shipped
plugin.

It takes about six minutes, more than `make dev-ci` can spare, so the nightly runs
`make dev-recovery-ci` on a cluster of its own. Run it before merging a change to
recovery: `core/recovery.py`, `core/rollback.py`, `core/restore.py`, their commands, the
migration Job or these scripts. On a running fixture cluster (`IKI_DEV_FIXTURES=1 make
dev-up`), `make dev-release-exercise` runs just the exercise. It leaves the cluster
serving 1.0.0 on the restored database.

## Real identity providers

The [live identity-provider checks](../live/idp/README.md) use a dedicated
Okta or Entra test account and a browser against this dev cluster. The opt-in
SCIM check uses a temporary tunnel to the token-protected dev SCIM endpoint.

## What runs

| Component                        | Local URL                                             | Notes                                                                                     |
| -------------------------------- | ----------------------------------------------------- | ----------------------------------------------------------------------------------------- |
| Iki web (`iki-web`)              | <http://localhost:8000>                               | Helm chart with `values-dev.yaml`                                                         |
| Task runner (`iki-tasks`)        | n/a                                                   | `iki-server tasks`: sends email and other background work                                 |
| Migrations (`iki-migrate`)       | n/a                                                   | Job; web pods turn ready only once it has finished                                        |
| Backend worker (`iki-worker`)    | n/a                                                   | Runs backend actions; reaches the web Service over plain HTTP (dev only)                  |
| Postgres 18 (`iki-db`)           | n/a                                                   | CloudNativePG, TLS verified with its own CA                                               |
| ClamAV (`iki-clamd`)             | cluster only                                          | Scans files using the chart's pinned signatures and FreshClam updates                     |
| SeaweedFS (S3)                   | <http://localhost:8333>                               | Bucket `iki`; signed requests only (ADR 0022)                                             |
| Keycloak                         | <http://keycloak.iki.localhost:8080>                  | Realm `iki` includes `alice`, `bob` and `carol`, OIDC client `iki-web` and a SAML client  |
| Shibboleth (SAML)                | <http://shibboleth.iki.localhost:8081/idp/shibboleth> | Campus IdP with three synthetic accounts and different attribute releases                 |
| Mailpit (email)                  | <http://localhost:8025>                               | Catches every email Iki and Keycloak send; nothing leaves the cluster                     |
| Webhook receiver                 | <http://localhost:8090/requests>                      | Lists what Iki sent to `http://webhook-receiver.iki.svc:8080/…` webhooks                  |
| Grafana, Tempo, Loki, Prometheus | <http://localhost:3300>                               | `grafana/otel-lgtm`; Iki sends OTLP traces and metrics. Dashboards → Iki → Iki (ADR 0098) |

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

1. `kubectl --context kind-iki -n iki exec deploy/iki-web -c web -- iki-server setup_link --operator "$USER"`
2. Open the printed link and follow the wizard. The issuer is
   `http://keycloak.iki.localhost:8080/realms/iki`, the client ID `iki-web`,
   and the client secret is in `make dev-creds`.
3. Sign in as `alice`, `bob` or `carol` with the dev user password from `make dev-creds`.

Keycloak lives at `keycloak.iki.localhost` so that your browser and Iki's pods
use the same issuer URL. Browsers resolve every `*.localhost` name to your
own machine, where Tilt forwards port 8080; inside the cluster, `up.sh` adds a
CoreDNS rewrite that points the name at the Keycloak Service.
Chrome and Firefox resolve `*.localhost` on their own. For browsers that
need host mappings, add both `keycloak.iki.localhost` and
`shibboleth.iki.localhost` as `127.0.0.1` in `/etc/hosts`.

The Shibboleth IdP uses the same arrangement on port 8081. To try it, use
`make dev-creds`, open the recovery wizard, choose **SAML 2.0**, and enter
the Shibboleth metadata URL above. `ada` releases a subject ID, display
name and mail, `bea` releases a pairwise ID, given and family names and
mail, and `tess` releases a pairwise ID without mail. `make dev-ci`
checks the three releases and signing with a fresh Shibboleth login, then
switches the cluster back to Keycloak.

The dev realm asks for a password and an authenticator code when signing.
After `make dev-up`, run `make dev-sso` to save this signing policy in Iki.
`make dev-creds` shows each account's TOTP seed. Add the seed to an
authenticator using SHA-1, six digits and a 30-second period.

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

### Connected to the dev cluster

`make dev-slurm` connects the same cluster, `hpc1`, to the running dev cluster
(`make dev-up`, or what `make dev-ci` left), the way a lab connects its own, and
leaves it running for trying it and for QC. Run it again at any time; it does
only what isn't done. [`slurm/up.sh`](slurm/up.sh):

1. **The deployment adds the cluster.** Templates live in compute.yaml, which
   the web app shows and doesn't edit (ADR 0133). The dev images are built again
   with [`slurm/compute.yaml`](slurm/compute.yaml) composed in by
   [`config.py`](config.py): a Slurm template, `hpc1-batch` (partition `batch`,
   default account `rd-shared`), and the protein plugin's MAFFT environment bound
   to it in place of its pod template. `make dev-slurm` writes 1 to
   `build/dev/slurm/enabled`, which the Tiltfile reads, so a running Tilt
   rebuilds; otherwise it runs `tilt ci`.
2. **The cluster starts**, in the container `iki-dev-slurm`, which is its own
   login node. It reaches Iki as a lab's machines do, from outside the
   Kubernetes cluster, at the addresses the deployment gives workers
   (`iki-web.iki.svc:8000`, and `seaweedfs.iki.svc:8333` in signed URLs).
   Those names resolve to your machine (`--add-host …:host-gateway`), whose
   port-forwards are the dev cluster's front door: Tilt's, or the script's own
   while Tilt isn't running. Nothing changes in the cluster's NetworkPolicies.
   The template names no egress proxy, which serves only pods in the kind
   cluster, so actions that reach the internet don't run on `hpc1`.
3. **The operator connects it**: `iki-server create_registration_token`
   makes a Container registration token for `hpc1`, expiring in a day. On the
   login node, as its `iki` service account, `iki-worker register` takes the
   token, and bob, signed in through Keycloak, revokes it under Compute →
   Workers once it has done its job. `iki-worker start`, with
   `IKI_SLURM_WORK_DIR=/scratch/iki`, then serves the cluster. The login node
   gets the plugins' code from the dev worker image, since plugins built from
   local directories aren't bundled for workers to fetch (ADR 0059).

The org must be set up first (`make dev-sso` or `make dev-e2e`). Then
`iki/protein.align_multiple` ("Align proteins with MAFFT") goes to the cluster:
it waits in Slurm's queue, runs under Apptainer in its image, and its run's
page shows its Slurm job. Admin → Compute → Slurm shows the cluster, its
template and its worker; Compute admins can give projects their own Slurm
account there (the cluster also has `rd-protein`).

```console
uv run python -m deploy.dev.slurm.connect check   # a run on hpc1, end to end, timed
docker exec iki-dev-slurm tail -f /home/iki/iki-worker.log
docker exec iki-dev-slurm squeue
make dev-slurm-down                                # deregister, stop, rebuild without it
```

While the cluster is connected, `make dev-e2e` expects MAFFT's runs on it, and
runs `connect check` as well. It reads `build/dev/slurm/enabled` unless
`IKI_DEV_SLURM` is set. `make dev-ci` and `make dev-product-ci` always build
without the cluster.

On an Arm Mac the cluster runs under Rosetta, where Apptainer mounts images
in the kernel (`slurm/start.sh`): programs on FUSE mounts don't start there.
Small jobs are quick even so. Three globins aligned with MAFFT take about
20 seconds from launch to result, 2 of them on the node. Pulling MAFFT's
85 MB image first adds a few seconds. Rebuilding the dev images is what
takes time: the first `make dev-slurm` on a cluster took about 9 minutes on
an M-series Mac with 48 GB, building the cluster's image and worker too.
Later runs take seconds.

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

Keycloak runs with a writable root filesystem, because its dev mode
builds itself on start.

### Preflight two published builds

Use the disposable kind check with two development images pinned to their
published digests. Both builds need the deployment preflight and recovery
commands. The script verifies build provenance and uses the
[operator stock lock](../../docs/upgrade-preflight.md#deploy-with-only-the-built-in-plugins)
to install and reconcile stock databases. It checks the hop twice with a
read-only database role, verifies a restored copy and applies the exact hop.
It also exercises refusals for an unverified recovery point and changes to the
build, plugin lock or database.

```sh
deploy/dev/upgrade-preflight-test.sh "$SOURCE_IMAGE" "$CANDIDATE_IMAGE"
```

The restore drill also runs the [database cutover](../../docs/database-cutover.md) in both directions between a database on the dev PostgreSQL instance and a disposable dedicated instance. PostgreSQL 18's `pg_dump` and `pg_restore` copy the seeded data and versioned objects. The drill verifies the unmodified copy before preview and confirmation, refuses a changed partial-index predicate and a changed row, and exercises write drain, retry, readiness and rollback. It also checks that a neighboring database stays unchanged.

The dev cluster defaults to PostgreSQL 18. To run the restore and cutover
drills on PostgreSQL 17, use a fresh dev cluster and run
`IKI_DEV_POSTGRES_MAJOR=17 make dev-ci`. The drills check the connected
major before copying data. When running them directly, pass the target
major to `restore-test.sh`, or after the dump argument to
`database-cutover-test.sh`. See [PostgreSQL versions](../../docs/postgresql-versions.md).

## Personal setup

Use the [personal bootstrap instructions](../../docs/operator-bootstrap.md#personal-passkey-setup)
on an empty development deployment with a localhost public URL.
`IKI_DEV_ACTIVATION=1 make dev-ci` also exercises first passkey enrollment
through the activation proxy, starting with zero web pods and going idle
again between challenge issuance and verification.

## Idle activation

See [Wake idle web and managed workers](../../docs/idle-activation.md) for the Helm, routing and autoscaler settings.

Run `IKI_DEV_ACTIVATION=1 make dev-ci` in a disposable kind cluster to check
two independent deployments with KEDA, including cold-start timeout and
normal sign-in, read-only writes, and a scheduled backend job that finishes
during worker drain.

## Load the performance dataset

On a disposable development deployment running the same checkout, make sure the
first-party Inventory, Plate Assays, Protein, and Requests plugins are installed.
Sign in, then run the following with your email address.

```sh
kubectl -n iki exec deploy/iki-web -c web -- iki-server load_performance_seed --for you@example.org
```

The JSON output names the five project IDs. Open **Screen assay validation** for
1,000 assay tubes, 1,000 runs, a 384-well plate, a 1,000-line request, and a notebook
with 200 blocks. **Assay development archive** has 12,000 tubes, 12,000 short notebook
entries, 12,000 runs, and a notebook with 121 revisions. **Pilot assay validation**
has 10 tubes, runs, and lines on its validation request. **Performance assay service**
is the receiving project for the submitted requests. **Purification notebook** has 240
notebook entries written as a lab writes them: quick notes, bench logs and long
write-ups that mention its 60 tubes, show them as record blocks and in working tables,
and attach instrument files, each saved many times between checkpoints.

Reloading grants the named person access to the existing projects. Use a fresh
development database when the checks need the original dataset. On a test VM,
`make test-wasm` followed by `make check-performance` exercises the same loader
against a fresh database.

The web app is checked against the same dataset (ADR 0381). After `make
test-wasm` and `make web`, `make check-ui-performance` runs what each pull
request checks: no task holds Chromium's main thread for more than 200 ms during
an interaction, long lists render a bounded number of rows, and the same flows
work in Firefox and WebKit. `make check-ui-timing` runs the nightly budgets: each
interaction paints within 200 ms, and each page is usable within 1 s, as the
median of three Chromium runs. Each check prints what it measured.
