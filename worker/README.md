# iki-worker

The agent that runs Iki actions: it registers with the server, leases jobs
over HTTPS, runs each one's command, streams what it prints, and reports
how it ended. One binary for every compute tier
([ADR 0010](../docs/adr/0010-single-rust-worker.md)). It only makes outbound
HTTPS calls, so it works behind NAT and corporate proxies
([ADR 0043](../docs/adr/0043-workers-lease-jobs.md)).

- `crates/iki-worker`: the binary.
- `crates/iki-protocol`: the wire types, generated from the server's
  schemas and API (`make protocol`).

## On a team's machine (the self-hosted tier)

Self-hosted actions run on machines a team looks after: the PC beside an
instrument, a workstation with licensed desktop software, a GPU box in the
lab ([ADR 0112](../docs/adr/0112-self-hosted-workers-belong-to-teams.md)).
A Compute admin registers each one, as for GitHub's self-hosted runners.
Under **Compute → Workers** they make a self-hosted registration token for
the teams whose runs it takes (perhaps only some of their projects), with
its labels, such as `chromeleon` or `lab-3`. Another Compute admin approves
each machine that registers with it. On the machine:

```sh
iki-worker register --url https://iki.example.com --token-file /etc/iki/worker-registration
iki-worker start
```

`register` creates a machine key and keeps its registration in
`~/.config/iki/worker.json` (or `IKI_WORKER_STATE`), readable only by the
service account. A Compute admin approves its fingerprint before it takes
work. Use `--name` to give it a display name. `IKI_URL` and
`IKI_REGISTRATION_TOKEN` also work in place of `--url` and `--token-file`.

It runs only self-hosted runs in the projects it covers: every project of
its teams, or only those listed for a team. Admins see each machine's
labels, teams, projects, version and what it's running under Compute →
Workers. They change its labels and teams there, and revoke it. Narrowing
its teams or projects stops what it was running outside them, which queues
again for a machine that covers it. `iki-worker deregister` takes it off
and deletes its local registration.

The compute worker builds for Linux and macOS. Instrument collection also runs on Windows.

`iki-worker login` and `logout` are gone: they signed a worker in as its
person, which self-hosted registration replaced.

It fetches each plugin's code from the server, at the commit the deployment
installs, and checks its SHA-256 before unpacking it
([ADR 0059](../docs/adr/0059-workers-fetch-plugin-code-and-build-environments.md)).
It then builds the plugin's environments with
[uv](https://docs.astral.sh/uv/) (or micromamba, for conda ones) from the
pinned, hashed files in the plugin, so install whichever your plugins need.
Everything goes in `~/.cache/iki/worker` (`IKI_WORKER_CACHE`), by commit and
digest, so the next start reuses it. When the deployment upgrades a
plugin, an idle worker notices within ten minutes and fetches the new
code.

It also keeps itself up to date
([ADR 0060](../docs/adr/0060-workers-update-themselves-to-signed-releases.md)).
When the server wants a newer release, the idle worker downloads it, checks
its Sigstore signature against Iki's release workflow (offline), and starts
the new version in its place. Set `IKI_WORKER_AUTO_UPDATE=0` if IT manages
the install. To check a download by hand:

```sh
iki-worker verify iki-worker-0.5.0-aarch64-apple-darwin.tar.gz \
  iki-worker-0.5.0-aarch64-apple-darwin.tar.gz.sigstore.json --version 0.5.0
```

The worker and the server speak a version of the worker protocol
([ADR 0441](../docs/adr/0441-every-worker-renews-and-watches-its-jobs-in-one-request-each.md)):
`iki-worker --version` prints it, as `iki-worker 0.5.0 (protocol v2)`. A
worker that meets a server of another version stops when it registers or
signs in, before it takes a job, and says what to do: update iki-worker to
the server's release, or upgrade the server, or run the iki-worker release
the server comes with. A server older than the worker's version, which has
none of its routes, is reported the same way.

## On a Slurm cluster's login node

A Slurm cluster runs container-tier actions that the deployment's Slurm
templates place on it
([ADR 0133](../docs/adr/0133-a-slurm-cluster-runs-container-tier-jobs-its-templates-place.md)).
The worker runs on the cluster's login node, registered with a
container-tier token for the cluster. With `IKI_SLURM_WORK_DIR` set to a
directory the compute nodes share, `iki-worker start` leases the cluster's
jobs, many at once. It stages each job there and submits it with `sbatch`.
On the job's node, `iki-worker slurm-step` runs the job's command in its
image under Apptainer, once cosign has checked who signed the image. The
worker follows each job in `squeue`, cancels it with `scancel`, and reads
how it ended and what it used from `sacct`. Restarting the worker leaves
its jobs running, and it picks them up again when it starts.
[Running Iki's jobs on a Slurm cluster](../docs/slurm.md) is the
administrators' runbook.

## Running it on a deployment

The operator makes the registration token for a backend, container or VM
pool inside the cluster; it prints only the token. Only the operator makes
these, since their workers take every project's runs on their tier
([ADR 0404](../docs/adr/0404-org-roles-reach-project-data-only-with-a-second-person.md)).
Compute admins see them under Compute → Workers, and can revoke them there:

```sh
kubectl exec -n iki deploy/iki-web -- iki-server create_registration_token --operator "$USER" \
  --tier backend --label "Backend pool"
```

`--auto-approve` approves the pool's workers as they register, for pools that
replace their machines unattended. `--slurm-cluster` names the cluster a
container-tier login node submits to.

Then:

```sh
IKI_URL=https://iki.example.com \
IKI_REGISTRATION_TOKEN=iki_wreg_… \
IKI_PLUGINS_DIR=/opt/iki/plugins \
iki-worker start
```

| Variable                                   | What it's for                                                                                                                         |
| ------------------------------------------ | ------------------------------------------------------------------------------------------------------------------------------------- |
| `IKI_URL`                                  | The server. `https://` only; `http://` is accepted for localhost. After `register`, the one it registered with.                       |
| `IKI_REGISTRATION_TOKEN`                   | Registers the worker. Not needed again once `IKI_WORKER_STATE` holds a token.                                                         |
| `IKI_WORKER_STATE`                         | A file to keep the worker's own token in (mode 0600), so restarts reuse it. After `register`, `~/.config/iki/worker.json` unless set. |
| `IKI_PLUGINS_DIR`                          | Each plugin's code, a directory each (its `plugin.yaml` names it). All the worker runs. Unless set, it fetches the server's.          |
| `IKI_WORKER_CACHE`                         | Where it keeps the plugins it fetched and the environments it built. `~/.cache/iki/worker` unless set.                                |
| `IKI_WORK_DIR`                             | Where jobs run, a private directory each. A temporary directory unless set.                                                           |
| `IKI_WORKER_NAME`                          | How people tell it apart under Compute → Workers. The host name unless set.                                                           |
| `IKI_WORKER_CPU`, `IKI_WORKER_MEMORY`      | What one job may use, such as `4` and `16Gi`. Detected on Linux (cgroup-aware).                                                       |
| `IKI_WORKER_GPUS`, `IKI_WORKER_GPU_MEMORY` | GPUs one job may use.                                                                                                                 |
| `IKI_WORKER_SCRATCH_DISK`                  | Local disk one job may use.                                                                                                           |
| `HTTPS_PROXY`, `NO_PROXY`                  | A proxy to reach the server through.                                                                                                  |
| `SSL_CERT_FILE`                            | CA certificates, if the operating system's don't cover the server or the proxy.                                                       |
| `IKI_KEEP_JOB_DIRS`                        | `1` keeps each job's directory after it ends, to debug a command.                                                                     |
| `IKI_ALLOW_HTTP`                           | `1` allows a plain `http://` `IKI_URL` to any host. Development clusters only.                                                        |

The worker leases only runs launched with the plugin code it has
([ADR 0047](../docs/adr/0047-workers-run-only-the-code-a-run-was-launched-with.md)).
Its plugins come from `iki deploy build --workers`, which writes each
plugin's code at its commit, a `plugins.json` saying what it has, and a
script that builds its environments into the image. Without
`plugins.json`, each directory holding a `plugin.yaml` counts as a local
plugin: it runs what a development server launches, with the host's own
software.

### In a container

`ghcr.io/<owner>/iki-worker` ([`Dockerfile`](Dockerfile)) is the worker
with micromamba and no plugins, running as uid 10001. A deployment builds
its own image on top of it from the `--workers` output
([`deploy/worker.Dockerfile`](../deploy/worker.Dockerfile)), so its
plugins' code and environments are baked in, read-only, and a worker
installs nothing when it starts:

```sh
iki deploy build deployments/prod --output build/plugins --workers build/worker
docker build -f deploy/worker.Dockerfile \
  --build-arg IKI_WORKER_IMAGE=ghcr.io/<owner>/iki-worker@sha256:… build/worker
```

`scripts/ci/worker-image.sh` builds both from the test plugins and checks
the result.

On Kubernetes, the Iki chart runs a pool of them (`backendWorkers` in
[its values](../deploy/helm/iki/values.yaml)): non-root, with a read-only
root filesystem, no Kubernetes or cloud credentials, a scratch volume for
jobs, and egress only to the server and object storage.

### In a plugin's image (the container tier)

For container-tier runs, the chart's provisioner starts a pod with the
environment's own image ([ADR 0061](../docs/adr/0061-container-tier-runs-get-pods-of-their-own.md)).
An init container copies the worker in with `iki-worker install /iki/bin`.
The binary is static, so it runs in any Linux image. The pod then runs
`iki-worker start --once` with:

- `IKI_WORKER_ENVIRONMENT`: the environment it runs (`plugin.environment`, such as
  `iki/protein.structure-tools`).
  It fetches only that plugin's code and builds nothing, since the image is
  the environment.
- `IKI_WORKER_IMAGE`: the image, pinned by its digest. Each attempt records
  that digest.
- `IKI_REGISTRATION_TOKEN`: a token made for that pod alone (`iki_wlch_…`).
  It works once, for that environment's runs only.
- `IKI_WORKER_IDLE_EXIT`: how many seconds it waits for a job before it
  stops. That covers runs another pod took first, and runs that were
  cancelled.

A persistent template's pods (`k8s_deployment`) run `iki-worker start`
instead, one job after another, until the provisioner stops them
([ADR 0062](../docs/adr/0062-warm-pods-run-one-job-after-another-and-start-each-clean.md)).

### Between jobs

Runs from different projects can follow one another on a worker that runs
many: backend workers, and persistent container-tier pods. So that nothing
one leaves reaches the next:

- On Linux, the worker makes its memory unreadable to other processes,
  which run as the same user. Its token is in there.
- When the worker is its container's first process, every other process is
  a job's. After each job it stops any still running and reaps them, and
  empties `/dev/shm`.
- `IKI_WORKER_CLEAN_DIR`, a directory that holds only what jobs leave (the
  pod's scratch volume), is emptied after each job, whatever permissions a
  job gave what it left. A worker whose plugin code is in there fetches it
  again, checked against its SHA-256. The chart sets it for backend workers
  and the provisioner for persistent pods.

If it can't make the machine clean, the worker stops rather than take
another job. If that's because its plugin's code changed since it started
(an upgrade, or a local directory edited), it says so, deregisters and
exits cleanly, so a machine with the new code takes its place.

A local directory's code, on a development server, has no commit: a worker
that fetched it tells the server the SHA-256 of the bundle it got, and the
server leases it none of that plugin's jobs once another bundle is
installed. So a warm pod started before the directory was edited never runs
the old code; idle, it notices the change and stops the same way.

### Stopping

`iki-worker start --once` runs one job and exits. SIGTERM or SIGINT stops
the current job's command (SIGTERM, then SIGKILL after 10 seconds), reports
it `interrupted` so it can be retried elsewhere, and exits. Give pods a
termination grace period of at least a minute.

How a command is run, and what it can see, is in
[ADR 0046](../docs/adr/0046-how-iki-worker-runs-a-command.md); what it reads
and writes is in [`spec/`](../spec/README.md#what-a-command-reads).

## Running an action locally

`iki-worker run --local input.json` runs one action's command on this
machine with no server, through the same code as a leased job: the same
private directory, environment, process group, timeout and checks.
Plugin authors use it to try an action, and `iki plugin test` uses it for
fixtures. The binary comes with each Iki release. To build it from a checkout of
Iki's repository, see [From a source checkout](../cli/README.md#from-a-source-checkout).

```sh
cd my-plugin
iki-worker run --local tests/relax/input.json > output.json
```

The input is a run input ([`run-input/v1`](../spec/README.md#what-a-command-reads))
that may leave out `job`. Each of its `files` gives a `path` relative to
input.json. The worker fills in missing `name`, `media_type`, `size` and
`sha256` values and checks that the size and SHA-256 match the fixture.
It infers a missing media type from the filename using core's format
declarations. Standalone offline runs can specify a plugin-specific media
type in the fixture or result. On a deployment, Iki recognizes uploaded
results and artifacts using the installed format declarations.

What the command prints goes to stderr as it prints it. If it succeeds,
its output goes to stdout, and each `{"$file": …}` is checked as an
upload would be and described with its size, SHA-256 and path. The worker
removes the job directory when the run ends, including on failure or Ctrl-C.
Use `--keep` to inspect the result files afterward.

| Option              | What it's for                                                   |
| ------------------- | --------------------------------------------------------------- |
| `--plugin DIR`      | The plugin's directory. The current directory unless set.       |
| `--timeout SECONDS` | Stop it after this long. The input's `job.timeout`, or an hour. |
| `--keep`            | Keep the job directory and print its path to stderr.            |

It exits 0 if the command succeeded, 1 if it failed, 2 if the input can't
be run at all, and 130 if it was interrupted.

## Developing

`make check-rust` runs rustfmt, Clippy and the unit tests. The end-to-end
tests in `server/tests/test_worker_e2e.py` build the binary and run it
against the real server; `server/tests/test_worker_local.py` runs it with
`run --local`.

Worker, collector, and personal installer HTTPS uses rustls with AWS-LC.
It offers the hybrid `X25519MLKEM768` key exchange in TLS 1.3 and still
verifies certificates against the operating system's trust store. The
non-FIPS build uses the system C compiler on Linux and macOS and MSVC on
Windows. On x86-64 Windows, rustls enables AWS-LC's prebuilt assembly
objects as a fallback when NASM is unavailable. The same provider supports
a separate FIPS build with additional toolchain requirements.

## Collecting instrument files

Build `iki-collector` with `cargo build --locked --release -p iki-collector`
from this directory. It runs on Linux, Windows, and macOS. On Windows use a
dedicated service account that can read the instrument output or UNC share and
owns the collector's state directory. Native filesystem events prompt a scan.
Periodic scans also detect changes on shares that miss or delay those events.

Under **Compute → Workers**, a Compute Admin makes a self-hosted registration
token with **Instrument collection only** selected, and another Compute Admin
approves each collector that registers with it. The corresponding API
field is `collection_only` in `POST /api/v1/compute/registration-tokens`. Scope it
to the instrument's projects and give it the labels its rules select. The
collector reads the registration token from a file or the environment.

```text
iki-collector register https://iki.example.com "Plate reader 12" --token-file /etc/iki/worker-registration
iki-collector start
```

The default state file is `%APPDATA%\iki\collector.json` on Windows or
`~/.config/iki/collector.json` on Unix. `IKI_WORKER_STATE` can point to another
private state file. The adjacent journal directory holds cached assignments,
observations, and resumable upload copies. Keep it on a durable local disk
separate from instrument output. Registration, HTTP authentication, and token
storage share the compute worker's client. A collection credential can only
report and transfer files under its assigned rules. Revoke it under Compute →
Workers or revoke the registration and its workers.

A project Admin edits rules through `/api/v1/projects/{project_id}/collection-rules`,
the Python SDK's `client.files`, or MCP. The Compute Admin approves each new
source configuration through the rule's `control` endpoint. The collector
pulls approved rules. Approval requests a dry run while the rule is stopped.
A project Admin can refresh the dry run, start collection, or stop it. Use a
worker ID for a folder on one PC and a label for workers that can all see the
same share. The source is read-only to the collector. Changing a date alone
keeps the current source approval and activation.

Set the effective date to a UTC instant or `all`. The default is the moment
the rule starts. **The instrument PC's own filesystem clock determines the
file's modification time.** A file qualifies when that reported time is at or
after the effective instant. Moving the date earlier backfills files. Moving it
later preserves all collected evidence. The dry run reports candidates before
and on or after the date, with their proposed acquisition groups and links.
The default cutoff shown during a stopped rule's dry run uses the dry-run
time. The actual cutoff is set on activation.

Include and exclude globs match slash-separated paths relative to the source.
Use `**/*.csv` to include CSV files at any depth. Completion uses a stable size
and modification time over the configured interval, or a regular marker file
whose timestamp is at least as recent as its source. For a marker suffix of
`.done`, an export named `plate.csv` is complete when `plate.csv.done` arrives.

Upload mode retains the exact source bytes in Iki with SHA-256 verification.
In-place mode maps the watched directory to an approved, versioned object
prefix. The server pins the object's version and verifies it against the
worker's checksum. Ordinary writable SMB shares use upload mode. An immutable
bucket version is needed for registration. The collector records modification
and POSIX change time (Windows creation time), plus first-seen time, as the
worker reports them. It keeps the raw source in place in either mode.

Use a folder or shared filename prefix to group files from one acquisition.
A link rule can take a sample ID, plate ID, or run name stated in a CSV export
header or unambiguous column, and can fall back to a folder or filename
pattern with one `{id}` capture. The match must identify one record or run in
the destination project. Entries without a unique match remain in the
unmatched queue. Readers and opted-in format triggers run on the server
through the same pipeline as ordinary files.

### Collection rules in a project's Files tab

A project's Admins find **Collection rules** under its **Files** tab. The list
shows each rule's instrument and folder, its collector or label, its edition,
which files it takes, its status (Starting, Online, Unresponsive, Folder not
found or Stopped, with a two-minute heartbeat grace), its last heartbeat and
collection, the files waiting, and the collector's latest error.

**New rule** and **Edit** open the rule's editor, which saves a new edition
from the one it opened. A collector is chosen from those approved for the
project, or a label is given. The effective date is **When turned on**, **All
files**, or a date and time in the browser's time zone, with the help text
above. The editor says when a change alters the source, which a Compute admin
approves again.

A rule's page shows its approval, **Start**, **Stop** and **Dry run**, and its
editions. The dry run shows the totals before and on or after the effective
date, each candidate path, whether it's finished, its acquisition and the
record or run it would link to. Collected files link to the file, filter by
acquisition, link a later version to the original, and filter to
**Unmatched only**. **Link** on an unlinked file picks a record or run in the
same project. Changes at the source show both checksums and when they were
seen.

Compute admins approve new sources under **Compute → Workers**, in
**Collection rules to approve**, after reading the project, folder,
collector, file patterns and storage.

## Enrolling workers with a machine key

Make a registration token (a self-hosted one under **Compute → Workers**, or
the operator's for a pool) and put it in a file readable by the service account. Run the registration as that account.

```sh
iki-worker register --url https://iki.example.com --token-file /etc/iki/worker-registration
iki-worker status
```

Compare the printed public fingerprint with the worker's entry in Iki.
A Compute Admin approves the worker before it leases jobs or collects files.
Use `IKI_REGISTRATION_TOKEN_FILE` or `IKI_REGISTRATION_TOKEN` for an
unattended bootstrap. Remove the bootstrap file after enrollment when the
worker retains its registration state. Install a new version and enroll
again when upgrading a machine that used an `iki_wkr_` bearer token.

Linux software keys are in the account's 0600 state file. For TPM2 storage,
install `tpm2-tools` and give the worker account access to `/dev/tpmrm0`.
On macOS use the dedicated account's accessible Keychain. On Windows the
worker first tries the Platform Crypto Provider and otherwise uses DPAPI
under the same account that runs the service. The worker replaces its key
after 90 days. The server expires access tokens after five minutes and
checks the registration on each use.

The Organization Admin sets `max_self_hosted` at
`/api/v1/compute/worker-fleet`. A null limit lifts the cap. Compute Admins
can see the cap and count. Changing the cap applies to future admissions.
Set `IKI_WORKER_QUARANTINE_DAYS` on the server to change the default of
30 days of silence. Set it to zero to turn silent-worker quarantine off.

### Platform workload identity

Create a trust at `POST /api/v1/compute/worker-federations` as an
Organization Admin. Supply a registration ID, exact issuer, trusted JWKS
URL, audience, and subject. The registration supplies the worker's tier,
project reach, labels, capability, and approval policy. Configure the
cluster or cloud identity to issue a token for that audience.

- Kubernetes workers read a projected service account token via
  `IKI_WORKER_IDENTITY_TOKEN_FILE`. AWS EKS and Azure workload identity can
  use the provider's projected token file.
- On Google Cloud set `IKI_WORKER_IDENTITY_PROVIDER=gcp` and
  `IKI_WORKER_IDENTITY_AUDIENCE` for an attached service account.
- On Azure set `IKI_WORKER_IDENTITY_PROVIDER=azure` and
  `IKI_WORKER_IDENTITY_AUDIENCE` for the managed identity's resource.
  Set `AZURE_CLIENT_ID` for a user-assigned identity.

Set `IKI_WORKER_FEDERATION_ID` to the trust's UUID and `IKI_URL` to the
deployment. The worker can enroll and refresh with platform-issued tokens
and an in-memory proof key. A pool that creates short-lived machines can
wait for approval like any other: a trust an Organization Admin adds never
approves its workers itself, and neither its maker nor the registration
token's maker approves them. A manually operated machine waits for
fingerprint comparison the same way. Revoking a federation ends its
workers' access.

### Device certificates

Set `IKI_WORKER_REQUIRE_CLIENT_CERT=1` on Iki, and require and verify a
client certificate against your CA at the ingress. Strip both incoming
`X-Iki-Worker-Certificate` and `X-Iki-Worker-Cert-Proxy` headers, then
set them from the verified client certificate and the secret configured
as `IKI_WORKER_CERT_PROXY_SECRET` on the server. Protect ingress-to-server
traffic and restrict direct access to the server. Forward the verified
PEM certificate URL-encoded.

Give a worker its PEM chain and key paths in `IKI_WORKER_TLS_CERT` and
`IKI_WORKER_TLS_KEY`. Iki binds the certificate fingerprint on enrollment.
For a replacement certificate, enroll the machine again through the
same approval process.

### Service installation

On Linux create a system account and group named `iki-worker`, place a
verified binary at `/usr/local/bin/iki-worker`, and install
`install/linux/iki-worker.service`. Set `IKI_URL` in `/etc/iki/worker.env`
and stage `/etc/iki/worker-registration` readable by that account. Enable
and start the service with `systemctl enable --now iki-worker`. The
[Ansible playbook](install/ansible/worker.yml) uses a verified binary and an
Ansible Vault registration token.

On macOS create a dedicated `ikiworker` account and its protected home at
`/var/db/iki-worker`, and grant that account access to its Keychain. Edit
the server URL and paths in `install/macos/org.ikisci.worker.plist`, install
it under `/Library/LaunchDaemons` as root, and load it with
`launchctl bootstrap system`. Stage the token in a file readable only by
the service account.

On Windows, the MSI installs the instrument collector as the `IkiWorker`
service under `NT SERVICE\IkiWorker`. Use the release MSI and its
verification bundle. Deploy it through Intune as a Win32 app, SCCM as a
machine-wide application, or Group Policy as an assigned software
package. Use `msiexec /i <package.msi> /qn`. Stage the following file as
an administrator at `C:\ProgramData\Iki\Worker\settings.json`.

```json
{
  "server": "https://iki.example.com",
  "name": "Plate reader 12",
  "token_file": "C:\\ProgramData\\Iki\\Worker\\registration.txt",
  "state_file": "C:\\ProgramData\\Iki\\Worker\\state\\collector.json"
}
```

Stage the registration token at the configured path. The MSI gives
the virtual account read access to the configuration and modify access
to its private state directory. Give the service account access to the
instrument output. The service starts during installation and waits for
the configuration and token files. To see the fingerprint after
enrollment, set `IKI_WORKER_STATE` to the configured state file in an
administrator's PowerShell session and run `iki-collector status` from
the installation directory. Once the state file exists, remove the
staged bootstrap file. The build is at `install/windows/build.ps1`.

### Approving workers in Compute → Workers

A new machine shows as **Pending approval**, with its host name, operating
system, source address, registration token and labels. **Approve** shows the
public fingerprint Iki holds, in groups of four, and takes the fingerprint
the machine printed: Iki refuses an approval whose pasted fingerprint
differs. Each approval, rejection, release from quarantine and revocation
takes a reason, which the audit log keeps. Whoever made a worker's
registration token, or the workload identity trust it registered through,
doesn't approve it, release it, or give it more projects' runs: another
Compute admin does, and the page offers it only to them. A registration token with
machines waiting offers to approve those listed at once; the batch fits the
cap or all stay pending, and a machine that registered meanwhile waits for
its own approval. A quarantined worker has **Release** instead. Each row
shows how the worker proves who it is (a machine key, a workload identity or
a device certificate), its key's age, and a flag when its key was seen on
two hosts. Auditors open a worker's audit entries from its row.
