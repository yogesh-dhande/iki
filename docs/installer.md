# Install Iki on one server

The Iki installer runs Iki on one Linux server or VM, for a lab, a department
or a pilot, or on your own Linux machine for yourself
([Try Iki on your own machine](#try-iki-on-your-own-machine)), or on your
Mac or Windows laptop
([Try Iki on your Mac or Windows laptop](#try-iki-on-your-mac-or-windows-laptop)). It installs a single-node Kubernetes (k3s) and the same Helm chart
as larger deployments, with PostgreSQL and object storage on the machine or
your institution's own. It sets up TLS, stages the first administrator and
checks that Iki is ready. The design is in
[ADR 0360](adr/0360-a-signed-installer-runs-iki-on-one-machine.md). A coding
agent can do all of this for you:
[Install Iki with a coding agent](guides/install-iki-with-a-coding-agent.md).

Use a fresh Ubuntu Server 24.04 machine with systemd on amd64 or arm64. The
installation needs four usable CPUs, 10.5 GiB of RAM with ten GiB of it
available, and forty GiB of available data space. Its kernel keeps some of
the memory a machine is sold with, so use 11 GiB or more. The installer
refuses a machine that already runs k3s or another installation.

The bundled PostgreSQL gets the RAM that Ubuntu, k3s, Iki's own pods, the
restore test and the worker that runs actions leave: 8.5 GiB stays for them,
and the database gets the rest, 2 GiB at the least. Its settings follow from
its share: shared_buffers is a quarter of it, up to 8 GiB. Preflight says
what this machine's database gets, for example "PostgreSQL gets 7.50 GiB of
memory, with shared_buffers 1920 MiB" on a 16 GiB server. Each upgrade sizes it again, so a machine
given more memory gives the database more at its next upgrade.

On a busy machine, preflight warns when the available RAM falls below the
bundled database's memory request plus the 8.5 GiB reserve. Free memory
before installing so the other services and the restore test have room to run.

[Deployment cost floors](deployment-costs.md) gives examples of monthly
charges for a cloud VM and managed Kubernetes deployments.

## Verify the archive

The installer comes with each Iki release, as a signed archive. Until the
first release is published, try Iki from a source checkout on the
[local dev cluster](../deploy/dev/README.md).

On a machine with an authenticated GitHub CLI, download the versioned asset
from the Iki release. Verify the attestation before extracting or running
any of its contents. Use a private directory for the download and extraction.

```bash
set -euo pipefail
OWNER=yogesh-dhande
REPO="$OWNER/iki"
TAG=v0.1.0 # Replace with the Iki release you want to install.
REF="refs/tags/$TAG"
NAME="iki-installer-${TAG#v}"
ARCHIVE="$NAME.tar.gz"
WORK=$(mktemp -d)
cd "$WORK"
gh release download "$TAG" --repo "$REPO" \
  --pattern "$ARCHIVE" --pattern "$ARCHIVE.sha256"
gh attestation verify "$ARCHIVE" --repo "$REPO" \
  --cert-identity "https://github.com/$REPO/.github/workflows/release.yml@$REF" \
  --cert-oidc-issuer https://token.actions.githubusercontent.com --source-ref "$REF" \
  --predicate-type https://slsa.dev/provenance/v1 --deny-self-hosted-runners
# Check the copied archive on the Ubuntu machine if you downloaded it elsewhere.
sha256sum --strict --check "$ARCHIVE.sha256"
tar -xzf "$ARCHIVE"
cd "$NAME"
```

When copying the archive to the target machine, carry the checksum alongside
it over a trusted channel. Use the attestation to establish who built the
archive. Use the checksum to verify the copy against the verified download.
The archive includes the exact Iki chart, the release manifest with the server
image digest and migration anchor, the Sigstore bundle that signs the
manifest, and the k3s version and binary hashes.
See the [release evidence](supply-chain.md).

## Choose file scanning for your data

Iki's bundled ClamAV scanner checks every file for malware, up to 100 MiB a
file by default. Iki refuses a new upload or registration above that
ceiling. Compare the ceiling with your lab's FASTQ, BAM and imaging files
now, and give preflight and install the same options. Both report the
ceiling and what happens above it.

- Set `--scan-max-bytes` to a ceiling in bytes below 2 GiB that your machine
  can scan. For example, `--scan-max-bytes 536870912` sets a 512 MiB ceiling.
- Set `--scan-oversize-policy allow` if your lab permits larger files to be
  used without a malware scan. Iki verifies the bytes and audits the exception.
- Use the Helm deployment for an adapter that can scan larger objects.
  [Helm file scanning setup](../deploy/config-template/README.md#setting-it-up)

`install.py change-settings` takes the same two options later
([Change your services' settings](#change-your-services-settings)). Other
incomplete scans, including encrypted archives and archives that exceed
ClamAV's inspection limits, remain held.

## Check the machine and see the plan

Synchronize every server, worker and database host to trusted time using
NTP or the platform's time service. Monitor synchronization and check the
identity provider's time service too. For managed services, confirm the
provider handles time synchronization. Preflight's `clock` check warns when
systemd says this machine's clock isn't synchronized. It never stops the
install, because a machine may keep time through a service systemd doesn't
see.

If `/healthz/ready` reports `"clock": "warn"`, check the server log and
compare the host clocks. Iki warns when it cannot read the database clock
or when two samples differ from application time by more than one second
even allowing for the round trip. The warning keeps healthy pods in service.
Check the time source and restore synchronization before relying on times
across hosts. Matching clocks alone cannot establish accurate UTC.

Use your own HTTPS names and the address that clients should resolve. Repeat
`--address` for each expected IPv4 and IPv6 address. For bundled object storage,
give it a separate hostname with the same addresses as Iki. This example uses
an institution-supplied certificate with both names in its subject alternative
names. Include `--ca-file` if a private CA issued the certificate. Only
root reads the key, so this preflight runs with `sudo`. When this user can't
read a file it's given, preflight says so.

```bash
sudo python3 -IB preflight.py preflight \
  --hostname iki.lab.example.org --address 192.0.2.10 \
  --data-dir /var/lib/iki --access organization \
  --database bundled --object-store bundled \
  --object-hostname files.lab.example.org \
  --tls provided --certificate /path/to/fullchain.pem --private-key /path/to/key.pem \
  --ca-file /path/to/institution-ca.pem
```

Use `--access organization` when people sign in through your OIDC or SAML
identity provider, as this example and [Install](#install) do, or
`--access personal` for
[one owner who signs in with a passkey](#one-owner-with-a-passkey). Use
`--tls acme` and omit the certificate arguments for Let’s Encrypt. Before
installing, confirm public DNS and inbound ports 80 and 443 from outside
your network. The preflight checks local resolution and listeners. The install
tests actual certificate issuance and application reachability.

Use `--database external`, `--object-store external`, or both to use facilities
you already maintain. With an external bucket, omit `--object-hostname`.
The plan reports those choices. The install checks the actual connections
with credentials supplied privately. The preflight takes no service
credentials. A private key is read from its file for local matching.

The command prints the Iki release and proposed components, storage, TLS and
listeners, followed by the host checks. It reads host state and makes DNS
queries. The data directory may be absent. Run it again after addressing any
failures. Exit status 0 means all performed checks passed, 1 means a check
failed, and 2 means the invocation or package could not be read. Add `--json`
to get the plan and check results as `schema_version` 1 JSON.

### Automatic updates

Ubuntu 24.04 with systemd on amd64 or arm64 is the supported Linux
platform. This includes Ubuntu workstations and the Ubuntu guests on
Windows and macOS. Leave automatic updates on. Preflight checks how the
installed apt daily script takes its lock. Before changing services, Iki
checks again and waits up to 15 minutes for the daily job. If the wait
expires, let the job finish and rerun the same command. Keep the lock file
in place. Schedule manual package changes separately.

The install and upgrade receipts record coordination and the wait in
seconds for each group of service changes. If the apt daily script is
missing or its locking protocol differs, preflight and the record say
“not coordinated”. In that case, run the installer between updates.
If a new laptop guest needs packages before it can run the installer,
`iki-personal` requires a verified daily lock and waits up to 15 minutes
for dpkg. If verification fails, check the guest’s apt installation
before trying again.

If systemd loses a reply, Iki checks for a fresh, successful transition
for up to 90 seconds. If it cannot confirm the result, check the named
unit with `systemctl status` and `journalctl -u` before retrying.

## Install

Prepare the first administrator's settings in a private file, as for any
[operator bootstrap](operator-bootstrap.md). With organization access, the
file names your identity provider and the administrator's subject there.
In this example, Priya Raman runs Iki for the kinase screening lab, which
signs in through the institute's OpenID Connect provider. Iki's client there
is `iki`, and its callback is
`https://iki.lab.example.org/accounts/oidc/lab-sso/login/callback/`. Register
the callback before you install. Take the client secret from your secret
store, and Priya's `sub` claim for this client from the provider.

```bash
sudo install -d -m 700 /root/iki-setup
sudo sh -c 'umask 077; cat > /root/iki-setup/bootstrap.json' <<'JSON'
{"protocol": "oidc", "organization_name": "Kinase screening lab",
 "time_zone": "America/Los_Angeles", "display_name": "Institute sign-in",
 "issuer": "https://login.lab.example.org/realms/lab", "provider_id": "lab-sso",
 "client_id": "iki", "client_secret": "<from your secret store>",
 "admin_subject": "<Priya Raman's sub claim for this client>"}
JSON
```

By default, Iki contacts the identity provider at public addresses over
HTTPS on port 443. For a provider on the lab network, add
`--identity-provider-network 10.0.2.2/32` to the install command below,
using the provider's address range. Repeat the option for each network
that serves discovery, tokens, signing keys or user information. These
ranges replace the public default. Iki uses the port in the issuer URL.
For a different port, give the network even for a public provider.

If the institute signs the provider's certificate, add
`--identity-provider-ca-file /root/iki-setup/provider-ca.pem`. Include
the roots for all those endpoints in this PEM file. The installer checks
DNS, the network rules and the TLS connection before it sets up the
machine. The same options apply to a SAML metadata URL.

For SAML, Google Workspace or a campus federation, change the file as
[Organization sign-in](operator-bootstrap.md#organization-sign-in)
describes. New projects start in the file's `time_zone`. When the file
leaves it out, the installer uses this machine's zone. Preflight's plan shows
this machine's zone, and the install names the zone it used and where it
came from.

Run the install as root with the same choices you gave preflight. It runs
the preflight first and stops if a check fails.

```bash
sudo python3 -IB install.py install \
  --hostname iki.lab.example.org --address 192.0.2.10 \
  --data-dir /var/lib/iki --access organization \
  --database bundled --object-store bundled \
  --object-hostname files.lab.example.org \
  --tls provided --certificate /path/to/fullchain.pem --private-key /path/to/key.pem \
  --ca-file /path/to/institution-ca.pem \
  --bootstrap-config /root/iki-setup/bootstrap.json
```

The installer reports each step as it goes. It refuses private files that
other users can read, such as the bootstrap settings, a private key or
service credentials. Only Kubernetes Secrets and their encrypted datastore
hold their contents afterwards. At the end it prints the address, the
install receipt and what to do next. Priya then signs in at
`https://iki.lab.example.org` through the identity provider within 30
minutes. Iki checks her subject against the file, makes her Org Admin and
finishes setup. Delete the bootstrap file afterwards. If she misses the 30
minutes, [stage a new invitation](#stage-a-new-invitation).

### Set up a team and its project

If Iki refuses Priya's sign-in, see
[If setup refuses the administrator's sign-in](operator-bootstrap.md#if-setup-refuses-the-administrators-sign-in).

Every project belongs to a team, and a new Iki has none, so even the Org
Admin can't create a project yet. Home says **Start by creating a team**.

1. Choose **Go to teams**, then create a team, such as _Kinase screening_.
2. On the team's page, under **Add a member**, enter your own email address
   and confirm with **Add to team**. Add colleagues the same way once they
   have an account ([Who gets an account](#who-gets-an-account)), and choose
   the team's Team Admins.
3. Choose **New project**, such as _EGFR inhibitor screen_, for the team.
4. Open the project's **Members**. Under **Add a team**, choose
   _Kinase screening_ and a role, such as **Editor**, then **Add team**.
   Everyone in the team gets that role, including people who join it later.
   A team owns its projects, but only a project's members can open it.
5. Choose how the project's notebook entries are signed. A new Iki has no
   default for every project (Admin → Review procedures), so until you
   choose, Iki refuses new notebook entries in the project, experiments
   included. In **Project settings → Starters**, find
   **Notebook entry review** and choose a review flow:
   - **Author sign-off**: the author signs and closes the entry.
   - **Research**: a witness who didn't create or edit the entry signs it.
   - **Regulated QC**: an independent reviewer reviews the entry, and QA
     releases it.

   Under **Who does what**, choose who writes entries and who signs them.
   Each of them needs a membership of their own, because a team's role gives
   no one a lab role. Add each under **Members → Add a person** first. Then
   choose **Preview**, read what applying does, and choose **Apply**.

The other starters on that page set up reviews for other records, such as
notebook templates and protocols. Apply each one when the lab starts using
those records.

If the lab records samples, give the people who receive them the
**Coordinator** or **Analyst** lab role, and the people who test them
**Analyst**. On the project's **Members**, choose **Lab roles** beside each of
them.

#### Who gets an account

With organization access, Iki makes a person's account when they first sign
in. Your identity provider decides who can: Iki admits each person the
provider signs in to Iki's client there. Assign the client only to the
people who should use Iki. Iki adds the rules you set for some providers:
the Workspace domains for [Google Workspace](guides/google-workspace-sign-in.md),
and the institutions for [CILogon](guides/cilogon-sign-in.md). With SCIM
provisioning, only the people your provider provisions can sign in, and
their accounts are there before they do. Once a colleague has an account,
add them to the team. The team's role on the project then lets them open it.

With personal access, the owner has the only account. To bring the lab in,
see [Bring your lab in](#bring-your-lab-in).

### One owner with a passkey

For a single owner who signs in with a passkey instead, use
`--access personal` for both preflight and install. The bootstrap file
names the owner:

```bash
sudo install -d -m 700 /root/iki-setup
sudo sh -c 'umask 077; cat > /root/iki-setup/bootstrap.json' <<'JSON'
{"profile": "personal", "organization_name": "Raman lab notebook",
 "time_zone": "America/Los_Angeles",
 "admin_name": "Priya Raman", "admin_email": "priya.raman@lab.example.org"}
JSON
sudo python3 -IB install.py install \
  --hostname iki.lab.example.org --address 192.0.2.10 \
  --data-dir /var/lib/iki --access personal \
  --database bundled --object-store bundled \
  --object-hostname files.lab.example.org \
  --tls provided --certificate /path/to/fullchain.pem --private-key /path/to/key.pem \
  --ca-file /path/to/institution-ca.pem \
  --bootstrap-config /root/iki-setup/bootstrap.json \
  --invitation-out /root/iki-setup/enrolment.link
```

The installer ends with the owner's one-time enrolment link. It prints the
link only to a terminal. When you're setting Iki up for someone else, or the
output goes to a log, name a new private file for it with
`--invitation-out`, as here. Give the link to the owner privately, then
delete its file. The owner opens it and creates a passkey. It works once,
within 30 minutes of the install staging it. Its code travels in the part of
the link after `#`, which browsers never send to a server, and the page
removes it from the address bar at once. Delete the bootstrap file
afterwards. Once signed in, the owner
[sets up a team and its project](#set-up-a-team-and-its-project) the same way, and
can later [bring the lab in](#bring-your-lab-in) through your identity
provider.

### Stage a new invitation

The first administrator's invitation lasts 30 minutes. If Priya misses it,
stage a new one before anyone has signed in. Run the command as root, with
the bootstrap file you installed with. Name the person responsible with
`--operator`: under `sudo`, the user is root. The file must name
`time_zone`. If it leaves the zone out, add the one the install named, such
as `"time_zone": "America/Los_Angeles"`.

```bash
sudo sh -c 'k3s kubectl -n iki exec -i deploy/iki-web -c web -- iki-server operator_bootstrap --operator "Priya Raman" --config - < /root/iki-setup/bootstrap.json'
```

The new invitation replaces the old one and lasts another 30 minutes. With
personal access, `sudo python3 -IB install.py owner-reset` gives the owner a
new link instead ([Lost your passkey](#lost-your-passkey)).

### Use services you already run

For external PostgreSQL 17 or 18, provide three `postgres://` URIs in
private files: the schema owner's, the restricted app role's, and a role that
reads every table and writes none, which upgrades check the database with.
All three name the same database on one server, each with a role of its own.
Also provide the CA that signs the database's certificate and the networks
where the database is reached. Iki connects with full certificate
verification. Your database's administrator can prepare the roles and the
database like this, with passwords of their own:

```sql
CREATE ROLE iki_owner LOGIN PASSWORD '...';
CREATE ROLE iki_runtime LOGIN PASSWORD '...';
CREATE ROLE iki_check LOGIN PASSWORD '...' IN ROLE pg_read_all_data;
ALTER ROLE iki_check SET default_transaction_read_only = on;
CREATE DATABASE iki_kinase_lab OWNER iki_owner;
```

```bash
  --database external \
  --database-migrator-uri-file /root/iki-setup/migrator.uri \
  --database-app-uri-file /root/iki-setup/app.uri \
  --database-preflight-uri-file /root/iki-setup/preflight.uri \
  --database-ca-file /path/to/database-ca.pem --database-network 10.20.4.0/24
```

Iki's migrations give the app role what it needs. The installer creates no
roles or databases on your server. Role and database names use lowercase
letters, digits and underscores.

To keep record values out of your server's log, as Iki's own databases do
([ADR 0395](adr/0395-postgresqls-server-log-keeps-record-values-out.md)), set
`log_error_verbosity = terse`, `log_min_error_statement = panic`,
`log_min_duration_statement = -1`, `log_parameter_max_length = 0` and
`log_parameter_max_length_on_error = 0`. Keep `log_statement` at `none` or
`ddl`, and leave `auto_explain` unloaded. If `log_destination` includes
`csvlog` or `jsonlog`, which keep an error's `DETAIL` and `CONTEXT` whatever
the verbosity, also set `log_min_messages = log`. Iki doesn't read the server
log, so it needs nothing these settings leave out.

Before it changes the database, the installer connects to it as the app role
from inside the cluster, with the network rules and certificate checks Iki
itself will use. If that fails, the install stops and says what to fix.

For an external S3 bucket, versioning must already be on. Provide its
endpoint, region and an access key scoped to the bucket in a private JSON
file with `access_key_id` and `secret_access_key`. Add `--object-ca-file`
when an internal CA signs the endpoint's certificate, and
`--object-network` for each network a private endpoint is reached at. If the
endpoint names a port, such as `https://s3.lab.example.org:9000`, Iki's pods
reach the store on that port alone.

```bash
  --object-store external --bucket lab-iki-files \
  --object-endpoint https://s3.lab.example.org --object-region us-east-1 \
  --object-credentials-file /root/iki-setup/s3.json
```

#### Email

Iki sends email notifications through your mail server. Without one,
notifications stay in Iki. Put its URL in a file that only root reads:
`smtp+tls://user:password@smtp.lab.example.org:587` for STARTTLS,
`smtp+ssl://` for TLS from the start. A relay that trusts Iki's address
needs no login: `smtp+tls://relay.lab.example.org`. Give the sender, an
address the installer sends a test message to, and the networks the server
is in. Add `--email-ca-file` when an internal CA signs its certificate.

```bash
  --email-url-file /root/iki-setup/email.url   --email-from "Iki <iki@lab.example.org>"   --email-test-to priya.raman@lab.example.org --email-network 10.20.6.0/28
```

The install stops before Iki starts if the test message isn't accepted, and
says why. For an internal relay that takes mail without encryption, use an
`smtp://` URL without a login, with `--email-allow-plaintext` and
`--email-network`. Mail then goes unencrypted inside that network.

With `--tls acme`, add `--acme-email` for the Let's Encrypt account if you
want its notices. Where machines pull images through your institution's
registry mirror, add `--registry-mirror ghcr.io=https://mirror.lab.example.org`
for each registry and `--registry-ca` for the mirror's CA. Every image is
pinned by digest, so a mirror cannot substitute other content.

#### PostgreSQL in Docker on the same machine

Iki can't use a PostgreSQL container on its own machine through a port that
Docker publishes (`-p 5432:5432`). Docker redirects the connection to the
container's own address, which Iki's network rules don't allow. Use the
bundled PostgreSQL, or run yours on another machine. PostgreSQL that listens
on the machine directly also works, whether installed as a package or in a
container started with `--network host`.

### What the install sets up

- k3s from the pinned binary and system images, checked against their
  SHA-256, with a systemd unit and configuration from the verified package.
  Its data and Iki's volumes live in the data directory. Kubernetes Secrets
  are encrypted at rest.
- A host firewall rule set that keeps the cluster's API server, kubelet,
  network overlay and node ports off the network. It also drops packets that
  other machines route to the cluster's pod and service addresses through
  this one. Ports 80 and 443 and your existing administration access are
  unchanged.
- Bundled PostgreSQL through CloudNativePG, with data checksums, a restricted
  app role and certificate-verified TLS, on a retained local volume.
- Bundled storage through a versioned SeaweedFS S3 gateway on its own HTTPS
  hostname and a retained local volume. Its keys only reach Iki's bucket.
- The production Iki chart with its network policies, TLS from your
  certificate or Let's Encrypt, and the release's first-party server image
  by digest: `iki-server-first-party`, which carries every Iki plugin in
  `plugins/`, so plasmids, oligos, samples, assays and inventory are there
  from the start. The install plan says how many plugins it carries.
  [ADR 0400](adr/0400-a-one-machine-installation-runs-every-first-party-plugin.md)
  explains the choice.
- One backend worker, from the release's first-party worker image:
  `iki-worker-first-party`, with every plugin's environments built. It runs
  the plugins' backend actions, such as a DNA sequence's GC content or a
  plasmid's map, one at a time, with up to 1 CPU, 2 GiB of memory and 10 GiB
  of scratch space. The installer makes its registration token, already
  approved, once Iki's database is ready, and keeps it in a Kubernetes
  Secret. Compute → Workers lists the worker and its token, "This machine's
  backend worker". The worker reaches Iki at its own
  address through the machine's ingress, trusting the CA you gave for Iki's
  certificate. Actions on the container tier, such as the protein plugin's
  structure and alignment tools and antibody numbering, run in images of
  their own on a deployment with a container tier: on one machine, they say
  so where you'd run them.
  [ADR 0402](adr/0402-a-one-machine-installation-runs-backend-actions-on-its-own-worker.md)
  explains the choice.

Before reporting readiness, the installer checks Iki's readiness endpoint
over HTTPS, verifying the certificate chain and hostname through the
machine's own ingress. It stores a file twice through signed upload URLs and
reads back the earlier version, then runs Iki's deployment checks. If the store
fails a request (HTTP 5xx) or doesn't answer, the installer asks twice more, a
few seconds apart. It doesn't ask again when the store refuses (HTTP 4xx) or
keeps no version, as the store's settings decide those. The message gives the
store's HTTP status and S3 error code, and says what to check.

### Resume, status and the receipt

Each completed step is recorded in `/var/lib/iki-installer/state.json`,
readable only by root. If an install is interrupted, or a step fails, correct
the cause and run exactly the same command again. It resumes the same
installation and skips completed steps. If Helm was interrupted after Iki's
first migration finished, the installer completes the release without
migrating again. A rerun with different choices or another release is
refused. To change how Iki reaches your services, see
[Change your services' settings](#change-your-services-settings). To move to
a later release, see [Upgrade Iki](#upgrade-iki). Only one installer command
runs at a time. Running the command after a completed install changes
nothing.

```bash
sudo python3 -IB install.py status
```

The status reports each completed step. A completed install writes a
read-only receipt under `/var/lib/iki-installer/receipts/`. It records the
operator, the times, the release and server image digest, the hashes of the
installer's files and every pinned dependency, the choices, the preflight
results, each step's evidence and the files the installer wrote. Keep it with
your installation records. The installer refuses to replace a file it wrote
that has since been changed by someone else.

To move to a later release, see [Upgrade Iki](#upgrade-iki). Managed laptop
guests and moving work follow the design in
[ADR 0360](adr/0360-a-signed-installer-runs-iki-on-one-machine.md).

### Prove which release it runs

The archive carries the signed release manifest and the Sigstore bundle the
release signed it with. The manifest names the release's commit and the
digests of the images the installer runs. The install and every upgrade
refuse a package whose bundle doesn't sign its manifest. The installation
keeps both files, exactly as published, for every release it has run or
tried to upgrade to, in `/var/lib/iki-installer/releases/<tag>/`.
`install.py status` names the folder for the release it runs, and every
recovery point holds the pair for the release that took it.

Checking the signature needs no network and nothing from Iki's servers, so
it still works years later on a machine that's offline. You need
[cosign](https://github.com/sigstore/cosign) 3.1 or later and Sigstore's
trusted root, `trusted_root.json`. Sigstore keeps every root it has used.
`cosign initialize`, run once on a computer with a network, saves the
current root as
`~/.sigstore/root/tuf-repo-cdn.sigstore.dev/targets/trusted_root.json`.
Keep a copy with your release records.

```bash
OWNER=yogesh-dhande
TAG=v0.1.0 # The release the installation ran.
KEPT=/var/lib/iki-installer/releases/$TAG
cosign verify-blob "$KEPT/iki-release-manifest.json" \
  --bundle "$KEPT/iki-release-manifest.json.sigstore.json" \
  --trusted-root trusted_root.json \
  --certificate-identity "https://github.com/$OWNER/iki/.github/workflows/release.yml@refs/tags/$TAG" \
  --certificate-oidc-issuer https://token.actions.githubusercontent.com
```

`Verified OK` means Iki's release workflow signed this manifest at that tag.
The transparency log entry inside the bundle shows when. The `iki-worker`
binary of any release makes the same check offline, with the Sigstore root
it was built with:
`iki-worker verify "$KEPT/iki-release-manifest.json" "$KEPT/iki-release-manifest.json.sigstore.json" --version "${TAG#v}"`.

## Try Iki on your own machine

On your own Ubuntu 24.04 workstation or laptop, Iki can run for you alone. It
listens only on this machine, at `http://localhost:8460`. You need no
hostname, certificate or identity provider. You sign in with a passkey: your
laptop's fingerprint reader or face unlock, your phone or a security key.
Nobody else can reach it. On a Mac or a Windows laptop, iki-personal runs
the same install in a Linux guest of its own
([Try Iki on your Mac or Windows laptop](#try-iki-on-your-mac-or-windows-laptop)).

Check the machine first. The plan shows that Iki listens on this machine
only, on ports 8460 and 8461 (for files). Use `--port` to choose another pair.

```bash
python3 -IB preflight.py preflight --loopback \
  --data-dir /var/lib/iki --access personal \
  --database bundled --object-store bundled
```

Name yourself as the owner in a private file, then install. You can also
start with some sample data. When you leave out `--samples` or
`--no-samples`, the installer asks, and the answer defaults to no.

```bash
sudo install -d -m 700 /root/iki-setup
sudo sh -c 'umask 077; cat > /root/iki-setup/bootstrap.json' <<'JSON'
{"profile": "personal", "organization_name": "Raman lab notebook",
 "time_zone": "America/Los_Angeles",
 "admin_name": "Priya Raman", "admin_email": "priya.raman@example.org"}
JSON
sudo python3 -IB install.py install --loopback \
  --data-dir /var/lib/iki --access personal \
  --database bundled --object-store bundled \
  --bootstrap-config /root/iki-setup/bootstrap.json --samples
```

When it's ready, the installer prints your one-time link:

```text
Open this one-time link to create your passkey. It works once, on this Iki only,
until 2026-12-07T01:42:10Z. Don't share it:

    http://localhost:8460/accounts/passkey/setup/#code=...
```

Open it in a browser on this machine and choose **Create a passkey**. Then
sign in with it. The link works once, within 30 minutes. Iki records your
setup in its audit log. Admin → Sign-in and provisioning shows that this Iki
is personal: one owner, signing in with a passkey. There's no password to
set or lose.

### Use it from another computer

If Iki runs on a workstation you reach over SSH, bring it to your own
computer through an SSH tunnel. The installer prints the command for this
machine:

```bash
ssh -N -L 8460:localhost:8460 -L 8461:localhost:8461 priya@lab-workstation.example.org
```

While the tunnel is open, `http://localhost:8460` on your computer is Iki.
Open the enrolment link there. Your passkey belongs to `localhost`, so it
keeps working through the tunnel. The same address on this machine works as
well. `sudo python3 -IB install.py status` shows the command again.

### Sample data

The sample is a published Tox21 screen: apigenin and daidzein inhibiting
firefly luciferase, from
[PubChem BioAssay 1224835](https://pubchem.ncbi.nlm.nih.gov/bioassay/1224835).
These are U.S. government data in the public domain. They load into a project
of their own, named _Tox21 luciferase inhibition (sample)_: the deposited
data files, the organism and a notebook entry for the experiment. The
entries are written when you first sign in, because choosing how a
project's entries are reviewed is a person's act. The project's registry
has the same name.
Iki offers that registry to no team, so nothing you register in your own
projects mixes with the sample. When you're done with the sample, archive the
project: Project settings → Archive project.

To load the sample later, or to check it's there:

```bash
sudo python3 -IB install.py samples load
```

Loading it again changes nothing. An archived sample project stays archived.

### Lost your passkey

If your passkey is gone, a new one needs root on this machine. Iki has no
password reset for anyone to abuse.

```bash
sudo python3 -IB install.py owner-reset
```

It prints a new one-time link, or writes it to a new private file with
`--invitation-out`. The link works once, within 30 minutes. Before setup is
finished, the new link replaces the earlier one. After setup, it lets you
create a new passkey. Your old passkey stops working, and every session
signed in with it ends. Iki's audit log records the link and the
replacement. The installer's record notes who asked for the link, never the
link itself.

### Bring your lab in

On a server with its own hostname (personal access on the network, as in
[One owner with a passkey](#one-owner-with-a-passkey)), you can move sign-in
to your lab's identity provider.
Your records, roles, signatures and audit history stay as they are:

```bash
sudo python3 -IB install.py switch-to-sso --bootstrap-config /root/iki-setup/sso.json
```

The file names the provider and your subject there, as for an
[operator bootstrap](operator-bootstrap.md). Your passkey keeps working until
you first sign in through the provider, within 30 minutes. That sign-in links
the provider identity to your account and retires the passkey. An Iki on
`localhost` can't switch, because nobody else could reach it. Install Iki for
your lab on a server and move your work there. Moving work between
installations comes in a later release.

## Try Iki on your Mac or Windows laptop

`iki-personal` runs Iki for you on an Apple-silicon Mac or an x86-64 Windows
laptop. It makes a Linux guest of Iki's own and installs Iki in it with the
same installer. Iki listens only on this computer, at
`http://localhost:8460`. Nothing on your network can reach it. You sign in
with a passkey, as on Linux. The design is in
[ADR 0376](adr/0376-laptops-run-personal-iki-in-a-managed-linux-guest.md).

| Laptop                                    | Guest                                                  | Needs                                           |
| ----------------------------------------- | ------------------------------------------------------ | ----------------------------------------------- |
| Mac with Apple silicon, macOS 15 or later | A Lima VM, with Apple's Virtualization framework       | 16 GiB of memory, 64 GiB free                   |
| Windows 11 24H2 or later, x86-64          | An Ubuntu WSL 2 distribution named `Iki`, with systemd | WSL 3.0.1 or later, 11 GiB for WSL, 64 GiB free |

Iki is tested on Apple silicon. Intel Macs can run it, but it isn't tested on
them, and macOS 26 is their last release. On Windows, Iki is tested with
WSL's default NAT networking; mirrored networking is allowed on Windows 11
but not yet tested end to end. Windows on Arm isn't supported yet.

### Download and verify iki-personal

iki-personal isn't notarized by Apple or signed for Windows' SmartScreen yet.
Instead, every release signs it with Sigstore and records where it was built.
Verify that before you run it. On a computer with an authenticated
[GitHub CLI](https://cli.github.com):

```bash
REPO=yogesh-dhande/iki
TAG=v0.1.0 # The Iki release you want.
NAME="iki-personal-${TAG#v}-aarch64-apple-darwin" # x86_64-pc-windows-msvc on Windows
gh release download "$TAG" --repo "$REPO" --pattern "$NAME.*"
gh attestation verify "$NAME.tar.gz" --repo "$REPO" \
  --cert-identity "https://github.com/$REPO/.github/workflows/release.yml@refs/tags/$TAG" \
  --cert-oidc-issuer https://token.actions.githubusercontent.com \
  --predicate-type https://slsa.dev/provenance/v1
tar -xzf "$NAME.tar.gz" # On Windows, the .zip: Expand-Archive
```

A file downloaded with `gh` runs as it is. A file downloaded in a browser is
marked as from the internet. macOS then refuses to open it ("Apple could not
verify..."), and Windows SmartScreen warns. That warning is about the
missing Apple or Microsoft signature, not about the file. Once
`gh attestation verify` passes, you know the file is Iki's release build.
On a Mac, remove the mark with
`xattr -d com.apple.quarantine iki-personal`. On Windows, choose **More info
→ Run anyway**, or **Unblock** in the file's Properties. Never do this for a
file that didn't verify.

iki-personal checks the installer archive it downloads in the same way,
against Sigstore, before it uses anything in it.

### Install

Check the laptop first. Nothing is changed or downloaded:

```bash
./iki-personal preflight
```

It checks the OS version, the CPU and its virtualization, memory, CPUs,
disk, ports 8460 and 8461, and WSL's version and settings. Each failed check
says what to do. On a 16 GiB Windows laptop, the default WSL limit is
8 GiB. If preflight asks for more, open `%UserProfile%\.wslconfig` in a text
editor and set the memory line in its existing `[wsl2]` section. Create the
file or section if needed.

```ini
[wsl2]
memory=11GB
```

Save your work in WSL, then run `wsl --shutdown` so WSL uses the new limit
the next time it starts. Run `iki-personal preflight` again before installing.
[Microsoft's WSL configuration guide](https://learn.microsoft.com/en-us/windows/wsl/wsl-config)

Then install:

```bash
./iki-personal install --name "Priya Raman" --email priya.raman@example.org --samples
```

It downloads the release's installer, Lima (on a Mac) and the pinned Ubuntu
image, each checked by its signature or its SHA-256. It makes the guest and
installs Iki in it, which takes 10 to 30 minutes. If it stops, run the same
command again to resume it. At the end it prints your one-time link. Open
it in a browser on this computer within 30 minutes and create your passkey.
When the output doesn't go to a terminal, name a new private file for the
link with `--invitation-out`.

On a Mac, the guest gets 4 CPUs, 11 GiB of memory and a disk that grows to
64 GiB. Change them with `--cpus`, `--memory-gib` and `--disk-gib`. On
Windows, WSL's own settings size the guest.

### What the guest can see

Nothing of your laptop. No folder or drive is shared with the guest, and
under WSL it can't run Windows programs. Iki's ports reach your laptop on
its loopback only. Programs that Iki runs inside the guest (plugins, actions)
can't reach anything on your laptop's own loopback either: a dev server, a
password manager's agent or a local database stays private. The guest gets
one folder of yours only if you give it one for backups.

### Every day

```bash
./iki-personal status
./iki-personal stop      # waits for a backup that's running, then powers the guest off
./iki-personal start
./iki-personal restart
```

Iki stops when you stop it or restart the laptop. Run `start` to bring it
back. Starting at login isn't automatic yet.

### Back up

Back up before you rely on it. Give the guest one folder of this computer,
or an external drive, a share or a bucket:

```bash
./iki-personal backup configure --backup-folder "/Volumes/Lab backup/Iki" \
  --recovery-kit-out ~/iki-recovery-kit.txt
./iki-personal backup status
./iki-personal restore-test
```

The folder is the one thing of yours the guest sees, at `/mnt/backups`.
Backups are encrypted. Move the recovery kit to your password manager,
because nobody can read the backups without it. `--backup-target` takes a
share or a bucket instead, as in [Choose where backups go](#choose-where-backups-go).
Backups on the laptop's own disk don't survive losing the laptop: use an
external drive, a share or a bucket for that.

### Upgrade, reset your passkey, sample data

```bash
./iki-personal upgrade            # to this iki-personal's release, from a verified backup
./iki-personal owner-reset        # a new one-time link, if your passkey is gone
./iki-personal samples load
```

`upgrade` works as on Linux ([Upgrade Iki](#upgrade-iki)): it needs a
backup, and rolls back if the new release fails. Download the newer
iki-personal and run its `upgrade`. `owner-reset` needs only your account on
this laptop, because the guest is yours.

### Uninstall

```bash
./iki-personal uninstall
```

It asks you to run it again with the installation's ID, then deletes the
guest and everything in it. Backups stay where they are.

## Back up and restore test

Until backups are configured, the only copy of your records is on this
machine, and Admin → Backup health says so to Org Admins. Configure them
before anyone relies on Iki. A backup is a recovery point: the database, every
version of the files the database names, and the keys that read them back,
taken together and encrypted before they leave the machine. The restore test
proves a point can be restored: it restores the latest one into a separate,
isolated copy on this machine, checks it with Iki's own restore checks, and
records the result where Admin → Backup health shows it.

### Choose where backups go

Use a share or a bucket elsewhere, so that losing this machine doesn't lose
its backups. A directory on this machine, such as a second disk, protects
against mistakes and a damaged database, but not against losing the machine:
Backup health shows that as a warning.

| Target                  | `--backup-target`                                  | Credentials                                              |
| ----------------------- | -------------------------------------------------- | -------------------------------------------------------- |
| A directory             | `/srv/iki-backup`                                  | None                                                     |
| An NFS share            | `nfs://nas.lab.example.org/volume1/iki`            | None: export it to this machine, writable by root        |
| An SMB share            | `smb://files.lab.example.org/Backups/iki`          | JSON with `username`, `password` and optionally `domain` |
| An S3-compatible bucket | `s3://s3.eu-central-1.example.org/lab-backups/iki` | JSON with `access_key_id` and `secret_access_key`        |

The directory, share or prefix must be empty, and only this installation
writes to it. Shares need Ubuntu's mount helper: `sudo apt install
nfs-common` or `sudo apt install cifs-utils`. Iki mounts an SMB share with
SMB 3 encryption, and any share without devices or programs. Give a bucket
an access key scoped to that bucket and prefix, and add `--backup-region`
for its region and `--backup-ca-file` when an internal CA signs its
endpoint. Turn on the bucket's versioning or object lock if it offers them,
so that someone with the key can't remove the backups for good.

Keep credentials in a private file (`chmod 600`), never in the target: Iki
refuses one with credentials in it. The installer keeps a copy in
`/etc/iki/backup`, readable only by root, and never prints it.

### Configure backups

Configure backups once Iki is installed. Add the same options to the
`install` command to configure them as its last step.

```bash
sudo sh -c 'umask 077; cat > /root/iki-setup/backup-bucket.json' <<'JSON'
{"access_key_id": "…", "secret_access_key": "…"}
JSON
sudo python3 -IB install.py backup configure \
  --backup-target s3://s3.eu-central-1.example.org/lab-backups/iki \
  --backup-region eu-central-1 \
  --backup-credentials-file /root/iki-setup/backup-bucket.json \
  --recovery-kit-out /root/iki-setup/recovery-kit.txt
```

The installer checks that it can write to the target and, for a directory or
share, that there is room for the first recovery point, and says so in plain
words. It then takes the first point and runs the first restore test. It
stops with the reason if either fails. Delete the credentials file after a
successful run.

| Option                 | Default  |                                                                                  |
| ---------------------- | -------- | -------------------------------------------------------------------------------- |
| `--backup-every`       | `1h`     | How often a point is taken: `15m`, `30m`, `1h`, `2h`, `4h`, `6h`, `12h` or `24h` |
| `--keep-hourly`        | `48`     | Hourly points kept                                                               |
| `--keep-daily`         | `35`     | Daily points kept                                                                |
| `--keep-weekly`        | `26`     | Weekly points kept                                                               |
| `--keep-monthly`       | `24`     | Monthly points kept                                                              |
| `--restore-test-every` | `weekly` | `daily`, `weekly` (Sundays) or `monthly` (the 1st), at 03:30 machine time        |

The database is copied whole at each point, so at most one interval of work
is lost: an hour by default. The files are copied once per version: each
point adds only the versions written since the last. Retention keeps the
newest point always, the points the last three upgrades started from, and
the database copies and file versions that any kept point needs. A machine that was off takes its missed point when it
starts, and every machine takes one ten minutes after it starts, in case a
shutdown cut the last one off.

A backup that fails after one that worked runs again five minutes later, for
a moment when Iki or the target was briefly unavailable. Each failed attempt
still counts in Backup health. If Iki itself couldn't take a run's report, the
next run delivers it.

### Restart Iki without cutting off a backup

Restart k3s and Iki through the installer, for example after maintenance:

```bash
sudo python3 -IB install.py restart
```

A backup or restore test that is running finishes first, and none starts
until Iki is running again. The installer waits up to an hour, and says so.
Installs, upgrades and `backup configure` wait in the same way. Restarting
k3s with `systemctl` instead cuts off a running backup, which then counts as
a failed one.

### Keep the recovery kit

The backups are encrypted with a key that only this machine and the recovery
kit hold. Without it, nobody can read them, including you. The installer
writes the kit once, to the new private file you name. Move it to your
organization's password manager or safe, then delete the file. The kit
doesn't hold the share's or bucket's credentials: keep them where your
institution keeps such credentials.

Running `backup configure` again with the same target keeps the backups and
their key. It writes a new kit only if you name a file that doesn't exist.

### Run the restore test

The restore test runs on its schedule, and whenever you want one:

```bash
sudo python3 -IB install.py restore-test
```

It restores the latest point into the `iki-restore-test` namespace, with its
own PostgreSQL and object store on throwaway volumes, and the keys from the
point. Network policies keep the copy from reaching this installation and
the rest of the cluster. Iki's own build then checks the copy: the
database's schema, that the keys read its encrypted values, and the bytes of
every file version the records name. It records the time taken and how far
the restored data reaches, keeps the signed result with the backups, and
removes the copy. The machine needs free space in the data directory for one
more copy of the database and files while it runs.

Backup health shows the latest restore test. A failed test is an alert to
Org Admins until a later one passes, with what the test was doing when it
failed. So is a late recovery point, a failed backup, or a point that doesn't
hold the keys Iki uses.

```bash
sudo python3 -IB install.py backup status
```

The status shows where backups go, the schedule, and the latest backup and
restore test. `backup run` takes a point now. The systemd timers
`iki-backup.timer`, `iki-backup-after-boot.timer` and
`iki-restore-test.timer` run them, and
`journalctl -u iki-backup.service` shows their output.

### Change where backups go

Run `backup configure` with the new target and a new kit path. The new
target gets a new repository and key, and the installer takes a point and
tests it there. If anything fails, the earlier configuration keeps running
unchanged. Earlier backups stay where they were, readable with the earlier
kit, until you delete them.

### Read the backups on another machine

The backups are a [restic](https://restic.net) repository. With restic
0.20 or later, the repository's location and the kit's key, list the points:

```bash
read -rs RESTIC_PASSWORD && export RESTIC_PASSWORD
export RESTIC_REPOSITORY=s3:https://s3.eu-central-1.example.org/lab-backups/iki
restic snapshots --tag iki-part=point
restic dump <point snapshot> /run/iki-backup/point/point.json
```

Retention can remove a point between two restic commands. Before a long
restore, use `restic copy` to copy the point and the snapshots it names to a
repository of your own. The copies get new snapshot IDs, but the point still
names the old ones. To match them, run `restic snapshots --json` on your
repository: `original` is the old ID and `id` is the new one.

Each point names its database dump (a PostgreSQL custom-format dump, which
`pg_restore` reads) and the file archives that hold its files' versions. The
point also holds the signed manifest and Sigstore bundle of the release that
took it, as `iki-release-manifest.json` and
`iki-release-manifest.json.sigstore.json`, which check as in
[Prove which release it runs](#prove-which-release-it-runs).
Restoring an installation on another machine from them comes with moving
work, in a later release of the installer.

With an external PostgreSQL, the installer backs it up too, as Iki's schema
owner. A client pod of the server's PostgreSQL major takes the dump over a
verified connection, and the restore test restores it into an isolated
PostgreSQL of the same major, with the same role names, as the schema owner.
Your database's own backups carry on as before. An external bucket is read
through its S3 API.

## Change your services' settings

`install.py change-settings` changes how Iki reaches the services you run
yourself: an external PostgreSQL, an external S3 store, the mail server, and
Iki's own HTTPS certificate. It also changes how ClamAV scans Iki's files.
Give the install's options for what changes, in one command, and leave out
the rest. Run it from the package of the release that's installed.

| What changes                        | Options                                                                                       |
| ----------------------------------- | --------------------------------------------------------------------------------------------- |
| Database address, name or passwords | `--database-app-uri-file`, `--database-migrator-uri-file` and `--database-preflight-uri-file` |
| The CA that signs its certificate   | `--database-ca-file`                                                                          |
| Networks it's reached at            | `--database-network`, once for each: the ones given replace the old ones                      |
| S3 endpoint or region               | `--object-endpoint`, `--object-region`                                                        |
| S3 access key                       | `--object-credentials-file`                                                                   |
| S3 store's CA and networks          | `--object-ca-file`, `--object-network`                                                        |
| Iki's HTTPS certificate             | `--certificate` and `--private-key`, and `--ca-file` if another CA signed it                  |
| Mail server, its login or sender    | `--email-url-file`, `--email-from`, with `--email-test-to`                                    |
| Mail server's CA and networks       | `--email-ca-file`, `--email-network`                                                          |
| Turn email off                      | `--no-email`                                                                                  |
| The scan ceiling, and larger files  | `--scan-max-bytes`, `--scan-oversize-policy`                                                  |

```bash
sudo python3 -IB install.py change-settings --check \
  --object-credentials-file /root/iki-setup/s3-new.json
sudo python3 -IB install.py change-settings \
  --object-credentials-file /root/iki-setup/s3-new.json
```

`--check` tests the settings and leaves Iki as it is. Without other options
it tests the ones Iki uses now. Use it whenever the new settings already work
beside the old ones, so that you find a mistake before you make the change.

The command:

1. Tests the new settings from inside the cluster, under the network rules
   they need: the connection, the certificate, each login, what each role may
   do, and that it's the same database and the same files. If anything fails,
   Iki isn't touched.
2. Switches the web service, the task runner and the network rules together,
   and checks that Iki works.
3. Records the change in Iki's audit log and a receipt, takes a recovery
   point if backups are set up, and removes the old passwords and keys.

Backups, restore tests and upgrades use the new settings from then on.

New pods start before the old ones stop, so Iki stays available when both
settings work during the switch. If the old ones have already stopped
working, Iki is usually back within a minute. The last lines say what
changed, and for how long Iki didn't answer. Exit status 0 means that Iki
uses the new settings, 1 that it has its old ones, and 3 that something is
left to finish: run the command again.

Role names and the bucket stay as they were installed. To go back to a
certificate or a store that public CAs signed, give the system's own bundle,
`/etc/ssl/certs/ca-certificates.crt`, as the CA.

### Rotate the database passwords

PostgreSQL keeps one password for each role, so the old one stops working the
moment the new one is set. Connections that Iki already has open carry on
until they close. To keep the gap short:

1. Write the three URI files with the new passwords first.
2. Have the database's administrator set the passwords.
3. Run `change-settings` with the three files right away.

If a pooler signs in to PostgreSQL with these passwords, give it the new ones
before step 3.

The command works when the old passwords are already dead. It recognizes the
database by Iki's latest recovery point then, so keep hourly backups on.
Without a recovery point, it accepts new passwords at the same address only.

### Replace a CA or the database's certificate

If the server's new certificate comes from another CA, put both CAs in one
file and change `--database-ca-file` to it first. Install the certificate on
the server, then change to the new CA alone. Iki stays available throughout.
The same works for an S3 store's CA.

### Rotate the S3 access key

Create the second key before you remove the first. Run `change-settings`
with it, and delete the first key from the store once the command has
finished.

### Renew Iki's HTTPS certificate

Give the new certificate with its intermediates, and its key. The installer
checks the key, the chain, the names and the dates first, and warns when the
certificate ends within 30 days. Let's Encrypt certificates renew by
themselves.

### Change the mail server or its password

Write the new URL to a file that only root reads, and give an address for
the test message:

```bash
sudo python3 -IB install.py change-settings \
  --email-url-file /root/iki-setup/email-new.url \
  --email-test-to priya.raman@lab.example.org
```

Iki changes only once the mail server has accepted the test message. To test
the settings Iki uses now, run `change-settings --check --email-test-to` with
an address. A login is recorded only as set, replaced or removed, never
what it is.

To send through an internal relay without encryption, give an `smtp://` URL
without a login, `--email-allow-plaintext` and the relay's networks with
`--email-network`. The receipt says that mail goes unencrypted inside those
networks.

`--no-email` turns email off. Notifications stay in Iki, and the receipt and
audit log say that email was turned off.

### Move the database to another server

The command accepts a new address only for the database that Iki uses now. A
copy is refused while the old server still answers, because Iki would lose
whatever people write to the old one. A new name for the same server, a
promoted replica or a pooler in front of it needs no stop. To move the data
to another server:

1. Take a recovery point, and stop the backups until you're done:

   ```bash
   sudo systemctl start iki-backup.service
   sudo systemctl stop iki-backup.timer iki-restore-test.timer
   ```

2. Stop Iki. People see an error page until step 5 has finished:

   ```bash
   sudo k3s kubectl -n iki scale deployment/iki-web deployment/iki-tasks --replicas=0
   ```

3. Copy the database with the same role names, their rights and the
   extensions, for example with `pg_dump` and `pg_restore` as the
   administrator.
4. Shut the old server down, or stop it from accepting connections to that
   database.
5. Run `change-settings` with the new address. It starts Iki again.
6. Start the backups:

   ```bash
   sudo systemctl start iki-backup.timer iki-restore-test.timer
   ```

If you change your mind before step 5, start the old server and set
`--replicas=1` for both.

### Connection poolers

Iki needs a server session of its own for each connection. PgBouncer works in
session mode, with `ignore_startup_parameters = options` in its
configuration. Transaction and statement modes are refused. Iki opens about
20 connections on one server, and twice that while new pods replace old ones.
With PgBouncer, a `default_pool_size` of 60 is enough.

### If a change fails

The old settings come back, and the message says why the change failed. If
the machine stopped during a change, run the command again: with new
settings, or alone to undo or finish the earlier change. It also works when
the old settings have stopped working in the meantime. `install.py status`
shows recent changes, and one that didn't finish. An upgrade waits until it
has.

The log is in `/var/lib/iki-installer/changes`. Neither the log, the receipt
nor the audit log has a password or key in it. Delete the files you gave them
in when the command has finished.

To change the backup target, see
[Change where backups go](#change-where-backups-go).

### Recover sign-in

Changing the sign-in goes through Iki's setup wizard, from a one-time recovery
link: a new identity provider, new SAML metadata, other email domains or
institutions, or a new client secret. Run this as root, naming the person
responsible:

```bash
sudo k3s kubectl -n iki exec deploy/iki-web -c web -- iki-server setup_link --recover --operator "Priya Raman"
```

It prints a link that works once, for 60 minutes. Open it yourself, and don't
share it. The wizard takes the new provider's settings, then a sign-in
through it, which makes the person who signs in an Org Admin.

## Upgrade Iki

An upgrade moves the installation to the next release with one command, from a
recovery point it has just proved restores. If the upgrade fails, the
installer rolls Iki back to the release it ran, from that point. Configure
backups first: the installer refuses to upgrade without them.

Download and verify the next release's archive exactly as for an install
([Verify the archive](#verify-the-archive)), with `TAG` set to that release.
Then run the upgrade from its extracted directory:

```bash
sudo python3 -IB install.py upgrade
```

Run it in `tmux` or `screen` if your SSH connection might drop. If the
terminal closes anyway, the upgrade carries on, and its log is in
`/var/lib/iki-installer/upgrades/<upgrade>/upgrade.log`. People can sign in,
read, search and export through most of the upgrade. Changes are paused until
it ends, and Iki is briefly unavailable while the new release starts, and
while k3s restarts if the release upgrades it. Choose a quiet time.

### What the upgrade does

Before anything changes, the installer checks the package: its chart and
release manifest match its release, the manifest lists Iki's LTS lines, the
first-party server and worker images and their plugin lock are the ones the
signed manifest names, the package's Sigstore bundle signs that manifest,
the image comes from the same publisher as the installed one, and the
release is later than the installed one. Then each step says what it's
doing, how long it usually takes, and how long it took:

1. **Check that Iki can move to the release in one step** (about 2 minutes).
   The new release's own build inspects the live database through a
   read-only connection and plans the migration. One step reaches the next
   minor release. From a release of an LTS line, one step also reaches the
   next LTS line. The upgrade refuses a longer jump, naming the release to
   install first: for example, "Upgrade to Iki 0.4.0 or a later 0.4
   release first, with that release's installer, then to v0.5.0." It also
   refuses a package whose build lists different LTS lines from its release
   manifest. Nothing has changed yet.
2. **Pause changes** (under a minute). Iki enters
   [read-only mode](read-only-mode.md), with the upgrade as its reason, and
   its scheduled maintenance waits. Read-only mode you turned on before the
   upgrade stays on after it.
3. **Take a recovery point** (a few minutes, longer with many new files).
4. **Prove the recovery point restores** (5 to 15 minutes, longer with a
   large database or many files). This is the [restore test](#run-the-restore-test):
   the point is restored into an isolated copy and checked by Iki's own build.
   Its signed result is what allows the migration to start. There is no way
   to upgrade without it.
5. **Upgrade k3s and the bundled components** (about 5 minutes), only those
   the new release pins at a new version: k3s, Helm, cert-manager,
   CloudNativePG and PostgreSQL's minor version, SeaweedFS or restic. k3s
   moves at most one minor version per release. A PostgreSQL major version is
   never upgraded this way. If the machine's memory changed, or the new
   release sets PostgreSQL's parameters differently, this step also applies
   the database's new settings, as "PostgreSQL settings 9.50 GiB,
   shared_buffers 2432 MiB, 10 of 11 settings → 9.50 GiB, shared_buffers
   2432 MiB, all 11 settings". The database restarts once if a setting needs
   it, while changes are paused. On a machine with less memory than Iki
   needs, the upgrade is refused before anything changes.
6. **Upgrade Iki** (5 to 20 minutes: the database migration, then Iki's
   restart). The migration checks the step-1 approval and the step-4
   evidence again before it changes anything.
7. **Check that the new release is healthy** (a few minutes): every service
   is ready, Iki answers over HTTPS with its certificate, and a file can be
   uploaded and read back.
8. **Update the backup and restore-test timers' installer, record the
   upgrade and reopen Iki for changes** (under a minute). Iki checks the
   files, replaces the package in one step and saves the file hashes before
   recording success.

Afterwards the installer takes the first recovery point of the new release.
The point from before the upgrade stays in the backups past the retention
schedule until three later upgrades have each kept their own. This gives
you a way back to each recent release.

Iki's audit log records the upgrade (`deployment.upgraded`): who ran it, from
which release to which, the recovery point it started from, the components
it changed and how long each step took. The migration itself is recorded as
well (`deployment.migration_started` and `deployment.migration_finished`).
The installer writes a read-only receipt under
`/var/lib/iki-installer/receipts/upgrade-<upgrade>.json`, and
`install.py status` lists recent upgrades. Keep the receipt with your change
records.

### If the upgrade fails

If a step fails before step 6, nothing in Iki has changed: the installer puts
back any component it upgraded, reopens Iki for changes, records the stop in
the audit log (`deployment.upgrade_stopped`) and says why it stopped.

If the upgrade fails at step 6 or 7, the installer rolls back:

1. It stops Iki's services and keeps the audit events the failed attempt
   wrote.
2. If the migration began, it restores the database from the recovery point,
   into a new database that replaces the failed one only once the restore
   has finished.
3. It starts the previous release, checks that it answers and that its data
   is whole, and records the rollback (`deployment.upgrade_rolled_back`) with
   the failed attempt's audit events, then reopens Iki for changes.

The recovery point holds all changes accepted before the upgrade. If the
installer restores the database, it expires the leases of running jobs and
setup builds before restarting Iki. The old workers can no longer report
results. Iki handles those attempts as it would a lost worker, so jobs can
run again according to their retry policy. If the installer keeps the
database in place, workers keep their leases through the pause.

k3s and the other components stay on the versions the
upgrade installed, which the previous release runs on as well.

The message names the step that failed and why. Correct the cause, or send
the receipt to whoever supports the installation, then run the upgrade again:
it takes a new recovery point.

If the machine loses power or the installer is stopped midway, Iki stays
paused. Run `sudo python3 -IB install.py upgrade` again from the same
directory: it finishes the upgrade if Iki was already healthy on the new
release, and rolls it back otherwise. If the rollback itself stops, the
command exits with status 3 and Iki stays paused until a rerun finishes it.
The recovery point is in the backups throughout, and
`/var/lib/iki-installer/upgrades/<upgrade>/` holds the upgrade's log, the
preflight report and the migration's log for support.

Running `sudo python3 -IB install.py upgrade` from the release already
installed also checks the timers' files against the saved hashes. It repairs
the package if needed and leaves the running release in place.

To go back to an earlier release after an upgrade succeeded, restore a
recovery point taken before it. The installer never installs an earlier
release over a later one.

### The certificate it checks

The upgrade checks Iki's HTTPS certificate against the CA you gave the install
with `--ca-file`, which the installer keeps in `/etc/iki/ca.pem`. If that file
isn't there, pass the CA again with `--ca-file`.

### An external PostgreSQL

With an external PostgreSQL, the upgrade starts from a recovery point too,
which the installer takes and proves with the restore test. Two things come
from the database's administrator, and the upgrade is refused without them:

- An empty database on the same server, owned by Iki's schema owner, for
  the rollback: `CREATE DATABASE iki_rollback OWNER iki_owner;`. The
  installer checks that it's empty and owned by the schema owner, and lets
  the app role connect to it.
- The server's free space, in GiB. The upgrade check needs room for the
  migration, and the installer can't measure another machine's disks.

```bash
sudo python3 -IB install.py upgrade --rollback-database iki_rollback \
  --database-free-gib 200 > "$HOME/iki-upgrade.log" 2>&1
```

The upgrade check connects with the read-only role you gave the install.

If an upgrade fails after its migration began, the rollback restores the
recovery point into the rollback database in one transaction. Then it moves
Iki's connections to that database and starts the previous release. The
installer never renames or drops a database on your server. The failed
attempt's database stays as the attempt left it. The message names both
databases. The installer then takes a first recovery point of the database
Iki moved to, and the next scheduled restore test proves it. Until then,
Admin → Backup health shows the restore test from before the upgrade. Keep
the failed database as long as your records need it, then
have it dropped. The next upgrade needs an empty database for its rollback
again. Your administrator can recreate the failed one empty under the same
name.

## Verify a maintainer's dry run

The Release workflow's `installer_dry_run` option builds an archive as a
workflow artifact. Run it on a branch. After the run succeeds, set `RUN` to the
GitHub Actions run ID shown in the run URL.

```bash
set -euo pipefail
REPO=yogesh-dhande/iki
RUN=123456789 # Replace with the workflow run ID.
REF="refs/heads/$(gh run view "$RUN" --repo "$REPO" --json headBranch --jq .headBranch)"
COMMIT="$(gh run view "$RUN" --repo "$REPO" --json headSha --jq .headSha)"
WORK=$(mktemp -d)
cd "$WORK"
gh run download "$RUN" --repo "$REPO" --name installer-dry-run
archives=(iki-installer-*.tar.gz)
test "${#archives[@]}" -eq 1
ARCHIVE="${archives[0]}"
gh attestation verify "$ARCHIVE" --repo "$REPO" \
  --cert-identity "https://github.com/$REPO/.github/workflows/release.yml@$REF" \
  --cert-oidc-issuer https://token.actions.githubusercontent.com --source-ref "$REF" \
  --source-digest "$COMMIT" --predicate-type https://slsa.dev/provenance/v1 \
  --deny-self-hosted-runners
sha256sum --strict --check "$ARCHIVE.sha256"
```
