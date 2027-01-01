---
name: iki-install
description: Check a Linux server, VM or laptop for Iki, install Iki with its signed installer, and verify the installation (health, sign-in, a first project, backups with the restore test), then upgrade it. Says what to do when a step fails.
---

# Install and verify Iki on a machine

You're setting up Iki for a person: on a Linux server or VM for their lab, on their own Linux machine, or on their Mac or Windows laptop. The installer does the work. Your job is to choose its options with the person, run it, check what it reports, and verify the result. This guide matches the installer of the same Iki release, so read it from that release's tag. [The installer guide](https://github.com/yogesh-dhande/iki/blob/main/docs/installer.md) explains every option in more depth.

## Ground rules

- **Never handle secrets.** Identity provider client secrets, database URIs, bucket and share credentials, the owner's one-time enrolment link and the backup recovery kit go in private files that the person writes and reads in their own terminal. You pass the file's path. Don't print, `cat`, copy or ask for their contents, and don't put them in a command line.
- **Ask, one question at a time,** before anything you'd otherwise guess: where Iki runs, who signs in, its hostname, and where backups go. Offer your recommendation first.
- **Root.** The Linux commands run as root. Check with `sudo -n true`. If sudo asks for a password, give each root command to the person to run in their terminal, and ask them for its output.
- **Long commands.** An install takes 10 to 30 minutes and an upgrade up to an hour. Run them as a background command if your tool has one, or in `tmux`, with the output in a log you can read. While one runs, `install.py status` reports its progress. Never start a second installer command meanwhile: the installer allows one at a time.
- **No workarounds.** The installer refuses unsafe states with a message that says what to correct. Follow it. Don't edit its state, its Kubernetes objects or its files, and don't use Helm or kubectl to push past a refusal. When you can't correct the cause, stop and tell the person what the installer said.
- **On a shared server,** ask before you stop a service, free a port or change DNS or the firewall.

## 1. Decide with the person

1. **Where Iki runs.** A Mac with Apple silicon or a Windows 11 laptop: follow [Laptops](#laptops-mac-and-windows). Linux: the machine must be Ubuntu Server 24.04 with systemd, on amd64 or arm64, with 4 CPUs, 10.5 GiB of memory (10 GiB of it available) and 40 GiB free for data. Use a fresh machine: the installer refuses one that already runs k3s.
2. **Who signs in.** `--access personal` is one owner who signs in with a passkey, for trying Iki. `--access organization` is a lab or company signing in through its OpenID Connect or SAML identity provider.
3. **How it's reached.** Personal on the person's own Linux machine: `--loopback`, at `http://localhost:8460` on that machine only, with no hostname or certificate. Otherwise Iki needs a DNS name and the addresses it resolves to (`--hostname`, `--address`), a second name for its files with the bundled object store (`--object-hostname`), and TLS: `--tls acme` for Let's Encrypt (public DNS, inbound ports 80 and 443) or `--tls provided` with the institution's certificate.
4. **Database and files.** `--database bundled --object-store bundled` keeps both on the machine; recommend it unless the institution runs PostgreSQL or S3 for Iki already. An institution's PostgreSQL 17 or 18 needs three roles from its administrator: Iki's schema owner, its app role and a read-only role for upgrade checks. Each role's URI goes in a private file the person writes ([Use services you already run](https://github.com/yogesh-dhande/iki/blob/main/docs/installer.md#use-services-you-already-run)).
5. **Email,** optional: without a mail server, notifications stay in Iki. With one, its URL goes in a private file the person writes, with `--email-from`, `--email-test-to` (an address for the installer's test message) and `--email-network` ([Email](https://github.com/yogesh-dhande/iki/blob/main/docs/installer.md#email)).
6. **Sample data,** for personal access: `--samples` or `--no-samples`. Always pass one, because without a terminal the installer doesn't ask.
7. **The largest file.** Ask for the largest file the lab uploads routinely, such as a BAM file or an imaging stack. ClamAV scans files up to 100 MiB by default, and Iki refuses larger ones. For larger files, give preflight and install the same `--scan-max-bytes`, below 2 GiB: `--scan-max-bytes 536870912` is 512 MiB. If the lab lets larger files in without a malware scan, add `--scan-oversize-policy allow`. `install.py change-settings` takes the same options later ([File scanning](https://github.com/yogesh-dhande/iki/blob/main/docs/installer.md#choose-file-scanning-for-your-data)).
8. **Where backups go.** A share or a bucket off the machine, or a directory on another disk. Plan them now: an upgrade needs them.

## 2. Download and verify the installer

The person needs the [GitHub CLI](https://cli.github.com) signed in (`gh auth status`). Verify the attestation before extracting anything. Set `TAG` to the release to install; `gh release view --repo yogesh-dhande/iki --json tagName --jq .tagName` names the latest.

```bash
set -euo pipefail
REPO=yogesh-dhande/iki
TAG=v0.1.0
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
sha256sum --strict --check "$ARCHIVE.sha256"
tar -xzf "$ARCHIVE"
cd "$NAME"
pwd
```

If the attestation doesn't verify, stop: don't run anything from the archive. Every command below runs in the extracted directory that `pwd` printed. If your shell doesn't keep its directory between commands, start each with `cd` to it.

## 3. Check the machine

Preflight reads the machine and changes nothing. Give it the options you chose. For personal access on this machine:

```bash
python3 -IB preflight.py preflight --loopback \
  --data-dir /var/lib/iki --access personal \
  --database bundled --object-store bundled --json
```

For a lab's server with Let's Encrypt:

```bash
python3 -IB preflight.py preflight \
  --hostname iki.lab.example.org --address 192.0.2.10 \
  --data-dir /var/lib/iki --access organization \
  --database bundled --object-store bundled \
  --object-hostname files.lab.example.org --tls acme --json
```

With `--tls provided`, preflight reads the certificate and its key. When only root can read the key, run preflight with `sudo`.

Read `passed` and each entry of `checks`: its `id`, `passed` and `detail`. Exit status 0 means every check passed, 1 that one failed, and 2 that the options or the package couldn't be read. A check whose `detail` starts with `Warning:` passed, but tell the person what it says. Show the person the plan before installing: `plan` has the release, components, origin, ports, data directory, `file_scanning` and `time_zone`, the zone new projects start in. Preflight doesn't read the bootstrap file, so `time_zone` is this machine's. Correct each failed check with [Preflight checks](#preflight-checks), then run preflight again.

## 4. Install

### The first person's settings

Ask the person to write the bootstrap file in their terminal, with their own values. Ask them to set `time_zone` to the lab's IANA zone: new projects start in it. Without it, the installer uses this machine's zone and says so, and a new invitation later needs the file to name one. For personal access:

```bash
sudo install -d -m 700 /root/iki-setup
sudo sh -c 'umask 077; cat > /root/iki-setup/bootstrap.json' <<'JSON'
{"profile": "personal", "organization_name": "Raman lab notebook",
 "time_zone": "America/Los_Angeles",
 "admin_name": "Priya Raman", "admin_email": "priya.raman@example.org"}
JSON
```

For organization access, the file names the identity provider, Iki's client there and the first administrator's subject. The client secret comes from the institution's secret store, so the person writes this file, not you. The callback to register with the provider for OpenID Connect is `https://<hostname>/accounts/oidc/<provider_id>/login/callback/`. [Operator bootstrap](https://github.com/yogesh-dhande/iki/blob/main/docs/operator-bootstrap.md) has SAML and the other fields.

```text
{"protocol": "oidc", "organization_name": "Kinase screening lab",
 "time_zone": "America/Los_Angeles", "display_name": "Institute sign-in",
 "issuer": "https://login.lab.example.org/realms/lab", "provider_id": "lab-sso",
 "client_id": "iki", "client_secret": "<from your secret store>",
 "admin_subject": "<the administrator's sub claim for this client>"}
```

### Run the install

Run it with exactly the options preflight passed with, plus the bootstrap file. It runs preflight again first. With personal access, name a new file for the owner's enrolment link with `--invitation-out`: the installer prints the link only to a terminal, and it must not reach your transcript.

```bash
sudo python3 -IB install.py install --loopback \
  --data-dir /var/lib/iki --access personal \
  --database bundled --object-store bundled \
  --bootstrap-config /root/iki-setup/bootstrap.json \
  --invitation-out /root/iki-setup/enrolment.link --no-samples \
  > "$HOME/iki-install.log" 2>&1
```

For the lab's server:

```bash
sudo python3 -IB install.py install \
  --hostname iki.lab.example.org --address 192.0.2.10 \
  --data-dir /var/lib/iki --access organization \
  --database bundled --object-store bundled \
  --object-hostname files.lab.example.org --tls acme \
  --bootstrap-config /root/iki-setup/bootstrap.json \
  > "$HOME/iki-install.log" 2>&1
```

On the institute's PostgreSQL instead, replace `--database bundled` with its connection, from files the person wrote:

```bash
sudo python3 -IB install.py install \
  --hostname iki.lab.example.org --address 192.0.2.10 \
  --data-dir /var/lib/iki --access organization \
  --database external \
  --database-migrator-uri-file /root/iki-setup/migrator.uri \
  --database-app-uri-file /root/iki-setup/app.uri \
  --database-preflight-uri-file /root/iki-setup/preflight.uri \
  --database-ca-file /root/iki-setup/database-ca.pem \
  --database-network 10.20.4.0/24 \
  --object-store bundled --object-hostname files.lab.example.org --tls acme \
  --bootstrap-config /root/iki-setup/bootstrap.json \
  > "$HOME/iki-install.log" 2>&1
```

While it runs, and after, the installation's record shows each completed step:

```bash
sudo python3 -IB install.py status
```

If the install stops, its last lines in the log say why. Correct the cause and run exactly the same command again: it resumes and skips the steps already done. A command with other options is refused. To change an external database's, S3 store's, mail server's or certificate's settings later, use `install.py change-settings` (docs/installer.md, “Change your services' settings”). Exit status 0 means Iki is installed, 1 that a step failed, and 2 that the options or a file couldn't be read.

## 5. Verify the installation

1. **The record.** `sudo python3 -IB install.py status --json` shows `completed_at` and `receipt`: `receipt.path` is the read-only install receipt, and `receipt.sha256` its SHA-256. Check that `sudo sha256sum` of `receipt.path` prints `receipt.sha256`. Tell the person to keep the receipt with their installation records. The install's last lines also name the time zone new projects start in, and where it came from.
2. **Health.** Iki's readiness check answers HTTP 200 when it's serving. On this machine only, `curl -fsS http://localhost:8460/healthz/ready`. On a server, `curl -fsS https://iki.lab.example.org/healthz/ready`, which also checks the certificate. With a certificate from the institution's private CA, add `--cacert /etc/iki/ca.pem`, the CA the installer kept.
3. **Sign-in.** The person signs in; you can't do it for them. With personal access, they run `sudo cat /root/iki-setup/enrolment.link` in their own terminal, open the link in a browser on the machine, and create a passkey. On a server reached over SSH, `install.py status` prints the SSH tunnel command that brings Iki to their computer at the same address. With organization access, the first administrator opens `https://iki.lab.example.org` and signs in through the identity provider. Either way, within 30 minutes of the install finishing. Then the setup files can go: `sudo rm -f /root/iki-setup/bootstrap.json /root/iki-setup/enrolment.link`.
4. **A team and its project.** Iki starts with no teams, and every project belongs to one. Walk the person through [Set up a team and its project](https://github.com/yogesh-dhande/iki/blob/main/docs/installer.md#set-up-a-team-and-its-project): on Home, **Go to teams**, create a team (for example _Kinase screening_), add themselves under **Add a member**, then **New project** for the team (for example _EGFR inhibitor screen_). On the project's **Members**, they add the team under **Add a team** with a role such as **Editor**: a team owns its projects, but only a project's members can open it. Then, in **Project settings → Starters**, they choose a review flow for **Notebook entry review**, the people who write and sign entries (each with a membership of their own, from **Members → Add a person**), **Preview** and **Apply**. Until then Iki refuses new notebook entries in the project. If the lab records samples, they give the people who receive them the **Coordinator** or **Analyst** lab role and the people who test them **Analyst**, with **Lab roles** beside each of them on **Members**. Ask them to confirm the project opens and takes a notebook entry. Colleagues get an account when they first sign in through the identity provider, which decides who can ([Who gets an account](https://github.com/yogesh-dhande/iki/blob/main/docs/installer.md#who-gets-an-account)); then they're added to the team.

If the first administrator's sign-in is refused with "Initial setup requires a current invitation for your identity", the sign-in didn't match the invitation, and Iki doesn't say which identity arrived. Go through [If setup refuses the administrator's sign-in](https://github.com/yogesh-dhande/iki/blob/main/docs/operator-bootstrap.md#if-setup-refuses-the-administrators-sign-in) with the person: they check each point with their identity provider's administrator, correct the bootstrap file, and stage a new invitation ([Install](#install) under failures).

Report what passed. If the person missed the 30 minutes, see [Install](#install) under failures.

## 6. Back up, and run the restore test

Configure backups before anyone relies on Iki: until then the only copy is on the machine, and the installer refuses to upgrade. A share or bucket needs a credentials file that the person writes, as for the bootstrap file: `{"access_key_id": ..., "secret_access_key": ...}` for a bucket, or `{"username": ..., "password": ...}` for an SMB share. An NFS share needs none.

```bash
sudo python3 -IB install.py backup configure \
  --backup-target s3://s3.eu-central-1.example.org/lab-backups/iki \
  --backup-region eu-central-1 \
  --backup-credentials-file /root/iki-setup/backup-bucket.json \
  --recovery-kit-out /root/iki-setup/recovery-kit.txt \
  > "$HOME/iki-backup.log" 2>&1
```

It takes the first recovery point and runs the first restore test, which restores that point into an isolated copy on the machine and checks it with Iki's own build. The recovery kit holds the key that reads the backups. Don't read it. Tell the person to move it into their organization's password manager or safe, then delete the file and the credentials file. Without the kit nobody can read the backups.

Run a restore test whenever you want one, and read the result:

```bash
sudo python3 -IB install.py restore-test
sudo python3 -IB install.py backup status --json
```

Check that the newest entry in `runs` has `"result": "ok"` and the newest in `restore_tests` has `"result": "passed"`. A failed test names the stage that failed and why, and is also an alert to Org Admins in Admin → Backup health until a later test passes.

## 7. Upgrade

Download and verify the next release exactly as in [step 2](#2-download-and-verify-the-installer), into a new directory, with `TAG` set to that release. Then run the upgrade from that release's extracted directory:

```bash
sudo python3 -IB install.py upgrade > "$HOME/iki-upgrade.log" 2>&1
```

With an external PostgreSQL, ask the person for two things from its administrator first: an empty database on the same server, owned by Iki's schema owner, for the rollback (`CREATE DATABASE iki_rollback OWNER iki_owner;`), and the server's free space in GiB. Then:

```bash
sudo python3 -IB install.py upgrade --rollback-database iki_rollback \
  --database-free-gib 200 > "$HOME/iki-upgrade.log" 2>&1
```

The upgrade checks that Iki can move to the release in one step, pauses changes, takes a recovery point and proves it restores, then upgrades. If the new release fails, it rolls Iki back from that point. Its own log is in `/var/lib/iki-installer/upgrades/<upgrade>/upgrade.log`, and the upgrade carries on if your session ends. Exit status 0 means Iki runs the new release (or already did), 1 that the upgrade was refused, stopped before changing anything, or rolled back, as the message says, and 3 that a rollback didn't finish: run the same command again. Afterwards repeat the health check in [step 5](#5-verify-the-installation), and `sudo python3 -IB install.py status` lists the upgrade and its receipt.

## Laptops: Mac and Windows

On an Apple-silicon Mac (macOS 15 or later) or an x86-64 Windows 11 laptop (24H2 or later), `iki-personal` makes a Linux guest of Iki's own and runs the same installer in it, for one owner with a passkey. Download and verify it as [Download and verify iki-personal](https://github.com/yogesh-dhande/iki/blob/main/docs/installer.md#download-and-verify-iki-personal) shows, then:

```bash
./iki-personal preflight --json
./iki-personal install --name "Priya Raman" --email priya.raman@example.org \
  --no-samples --invitation-out "$HOME/iki-enrolment.link"
./iki-personal status --json
curl -fsS http://localhost:8460/healthz/ready
```

Each failed preflight check's detail says what to do. The person opens the enrolment link file themselves, in a browser on the laptop, within 30 minutes, then deletes it. Back up to a folder on an external drive, or a share or bucket, and test the restore:

```bash
./iki-personal backup configure --backup-folder "/Volumes/Lab backup/Iki" \
  --recovery-kit-out "$HOME/iki-recovery-kit.txt"
./iki-personal restore-test
./iki-personal backup status --json
```

To upgrade, download and verify the newer iki-personal, then run its `./iki-personal upgrade`. A lost passkey needs `./iki-personal owner-reset --invitation-out "$HOME/iki-enrolment-2.link"`.

## When something fails

Quote the installer's message to the person, with what you'll do about it. The messages below are the installer's own words, shortened.

### Preflight checks

| Check               | What to do                                                                                                                                                                                                                                                                 |
| ------------------- | -------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `k3s_support`       | The installer release is too old to install. Download a current release.                                                                                                                                                                                                   |
| `platform`          | Use Ubuntu Server 24.04 with systemd on amd64 or arm64. Preflight checks nothing else until this passes. On a Mac or Windows laptop, use `iki-personal` instead.                                                                                                           |
| `automatic_updates` | Leave Ubuntu's timers on. If updates are not coordinated, install between updates. If Iki times out after 15 minutes, let the daily job finish and rerun the same command.                                                                                                 |
| `clock`             | Only ever a warning. Tell the person: Iki's records take their times from this clock. Ask before turning on NTP with `sudo timedatectl set-ntp true`. A server may keep time through a service systemd doesn't see.                                                        |
| `cpu`               | Give the machine or VM 4 CPUs that Iki can use.                                                                                                                                                                                                                            |
| `memory`            | Free memory, or give the machine more: it needs 10.5 GiB in all, and 10 GiB must be available beyond what Ubuntu and its other services use. The detail says what PostgreSQL gets.                                                                                         |
| `disk`              | Point `--data-dir` at a volume with 40 GiB free, or grow the volume.                                                                                                                                                                                                       |
| `ports`             | The detail names the busy ports. `sudo ss -ltnup` shows what holds them. Ask before stopping it. With `--loopback`, `--port` chooses another pair.                                                                                                                         |
| `dns`               | Each name must resolve to exactly the `--address` values. Correct the DNS records, or add each address with another `--address`.                                                                                                                                           |
| `tls`               | With `--tls acme`, the addresses must be public, and ports 80 and 443 open from the internet. With `--tls provided`, the certificate must cover every name and match the key. Add `--ca-file` for a private CA. If this user can't read a file, run preflight with `sudo`. |
| `backup`            | The detail says why: a directory that isn't empty, a share without its mount helper (`sudo apt install nfs-common` or `cifs-utils`), or a host that doesn't resolve.                                                                                                       |

On a laptop, `iki-personal preflight` checks `os`, `architecture`, `virtualization`, `cpu`, `memory`, `wsl`, `networking`, `disk`, `ports` and `guest`. Each detail names the fix, such as `wsl --update` or a setting in `%UserProfile%\.wslconfig`.

### Install

| The installer says                                                            | What to do                                                                                                                                    |
| ----------------------------------------------------------------------------- | --------------------------------------------------------------------------------------------------------------------------------------------- |
| `Preflight failed. Resolve the failed checks and run it again.`               | Run preflight with the same options and correct each failed check.                                                                            |
| `Run the install as root, for example with sudo.`                             | Run it with `sudo`, or give it to the person to run.                                                                                          |
| `This machine already has k3s or an Iki firewall that this installer did not` | Use a fresh machine. Don't remove someone else's k3s.                                                                                         |
| `already holds data from something else. Choose an empty directory.`          | Choose another `--data-dir`.                                                                                                                  |
| `started with other settings or another release.`                             | Run exactly the command that started the installation. To change it, upgrade instead.                                                         |
| `file to its owner (chmod 600).`                                              | Ask the person to run `sudo chmod 600` on the file it names.                                                                                  |
| `The owner's enrolment link is printed only to a terminal.`                   | Add `--invitation-out` with a new file in `/root/iki-setup`.                                                                                  |
| `Choose a new path for the enrolment link's file.`                            | Name a file that doesn't exist yet.                                                                                                           |
| `Another installer command is running on this machine.`                       | Wait for it: a backup, restore test, install or upgrade holds the installer. `install.py status` shows which.                                 |
| `Timed out waiting for`                                                       | Usually Let's Encrypt couldn't reach the machine: check public DNS and inbound ports 80 and 443, then run the same command again. It resumes. |
| `does not match its pinned SHA-256. Nothing was installed.`                   | A download was changed on its way, often by a proxy or mirror. Correct that, then run the same command again.                                 |
| `The first migration failed.`                                                 | With an external PostgreSQL, ask its operator to empty Iki's database, then run the same command again.                                       |

The first person's invitation lasts 30 minutes. For personal access, a new link is `sudo python3 -IB install.py owner-reset --invitation-out /root/iki-setup/enrolment-2.link`. For organization access before anyone has signed in, the person stages a new one with the same bootstrap file. The file must name `time_zone`: if it doesn't, ask them to add the zone the install named. `--operator` names the person responsible, because under `sudo` the user is root:

```bash
sudo sh -c 'k3s kubectl -n iki exec -i deploy/iki-web -c web -- iki-server operator_bootstrap --operator "Priya Raman" --config - < /root/iki-setup/bootstrap.json'
```

[Stage a new invitation](https://github.com/yogesh-dhande/iki/blob/main/docs/installer.md#stage-a-new-invitation) explains it. To change the identity provider or its client secret after setup, follow [Recover sign-in](https://github.com/yogesh-dhande/iki/blob/main/docs/installer.md#recover-sign-in).

### Backups

| The installer says                                    | What to do                                                                                                                                        |
| ----------------------------------------------------- | ------------------------------------------------------------------------------------------------------------------------------------------------- |
| `This backup target needs --backup-credentials-file.` | A bucket or SMB share needs its credentials in a private file the person writes.                                                                  |
| `holds other files: choose an empty directory.`       | Each installation needs an empty directory, share or prefix of its own.                                                                           |
| `Backups need --recovery-kit-out`                     | Name a new file for the recovery kit, with an absolute path.                                                                                      |
| `The first restore test failed`                       | The lines before it name the stage. The machine needs free space in the data directory for one more copy of the database and files while it runs. |

### Upgrade

| The installer says                                                | What to do                                                                                                                                                                     |
| ----------------------------------------------------------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------ |
| `Backups aren't configured, so the upgrade has no recovery point` | Configure backups (step 6), then run the upgrade again.                                                                                                                        |
| `in one step. Upgrade to Iki`                                     | Install the release it names, or a later point release of its minor release, with that release's installer, then this one.                                                     |
| `release manifest doesn't list Iki's LTS lines`                   | The package isn't the release it says it is. Download and verify the installer again (step 2).                                                                                 |
| `list different LTS lines`                                        | The package isn't the release it says it is. Download and verify the installer again (step 2).                                                                                 |
| `Iki never moves back to an earlier release`                      | This package is older than the installed release. To return to an earlier release, the person restores a recovery point taken before the upgrade.                              |
| `This installation uses an external PostgreSQL.`                  | Ask the person for an empty rollback database from the database's administrator, and the server's free space, then add `--rollback-database` and `--database-free-gib`.        |
| `must be empty and owned by`                                      | The rollback database holds something, or another role owns it. The administrator recreates it empty, owned by Iki's schema owner.                                             |
| `Iki now uses the database`                                       | A rollback moved Iki to the rollback database. The person keeps the failed one as their records need, and the next upgrade needs another empty database.                       |
| `Iki's Helm release was changed outside the installer.`           | Someone changed Iki with Helm. Stop and ask the person: don't change it back yourself.                                                                                         |
| `failed and was rolled back.`                                     | Iki runs the earlier release, open for changes, with nothing lost. The message says why the new release failed. Correct that, then run the upgrade again.                      |
| `The rollback stopped`                                            | Exit status 3. Iki stays paused for changes. Run the same upgrade command again to finish the rollback. If it stops again, give the person the directory it names for support. |
