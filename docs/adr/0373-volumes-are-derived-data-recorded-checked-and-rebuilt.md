# 0373. Volumes are derived data: recorded manifests, checked restores and rebuilds

- Status: Accepted (amended 2026-12-07: Compute Engine versions are read back by a small
  machine; EBS versions still fail the check)
- Date: 2026-12-06
- Refines: [0075](0075-environment-setup-builds-and-managed-volumes.md) and
  [0099](0099-restores-are-checked-and-tested-automatically.md); builds on
  [0349](0349-recovery-copies-have-independent-administrators.md)

## Context

A setup build fills an environment's volumes, and Iki keeps each version as a snapshot, a
machine image or a directory on a shared file system or in a bucket (ADRs 0075–0078).
Runs pin a version, and each attempt records the one it read. Nothing recorded what a
version held, though. Two questions had no answer:

- **After a restore, are the versions runs will read still there, and the same?**
  `check_restore` checked the database, keys and files, but not volumes. A version whose
  snapshot was deleted, or whose directory was changed by hand, would be found only when
  a run failed or, worse, read something else.
- **After losing the account, what happens to them?** The locked recovery copies of ADR
  0349 hold the database, the files and the keys. They don't hold volumes: snapshots and
  images stay in the source account or project, under its keys.

Copying volumes into the recovery copies would answer the second question by keeping the
exact bytes. They are mostly public reference data that can be fetched again:
AlphaFold's databases are about 3 TB, a BLAST database or genome index hundreds of
gigabytes. Keeping a locked, separately administered copy of each version would multiply
that storage for every version a lab keeps for its rollback window, and copying
terabytes of snapshots or images across accounts takes hours each time a version is
built. Upstream releases are versioned (PDB's weekly release, UniProt 2026_04, a genome
build), and the setup script records which one it fetched as the build's `data_version`.
What a lab needs to know after a loss is whether the data its runs read is the same as
before, and if not, what differs.

## Decision

**Volumes are derived data.** The database, files and keys are kept across losing the
account, as ADR 0349 says. A volume version is not: it is rebuilt from its pinned setup,
and proved the same by its manifest.

**Each version records what it held.** When a setup script succeeds, the build's worker
reads each volume it filled, where the script wrote it, and reports a manifest with the
build's outcome: `files`, `bytes` and `sha256`. A success without one for every volume the
setup fills is refused (`volume_manifests_missing`). Iki keeps it with the build
(`manifests`), so it is in the database and in its recovery copies. Compute admins see it
with each version in the API.

The manifest is content only, and defined once (`iki_server.runs.volume_manifests`, which
the worker's `manifest` module follows; both are tested against the same example):

- The tree is walked from the volume's top. `lost+found` at the top is skipped: a disk's
  file system makes it, not the script. Directories are not entries: a bucket can't hold
  an empty one, so a version's contents are its files and links.
- A regular file is `{"path", "sha256", "size", "type": "file"}`; a symbolic link is
  `{"path", "target", "type": "symlink"}`, never followed. Paths are relative and use
  `/`. A device, FIFO or socket, or a name that isn't UTF-8, fails the build, saying
  which: the version couldn't be compared later.
- The entries are sorted by their path's UTF-8 bytes, each written as compact JSON with
  sorted keys, UTF-8 rather than `\u` escapes, and a newline. `sha256` is the SHA-256 of
  that listing; `files` counts files and links, and `bytes` adds up the files' sizes.
- No times, owners or modes are in it, so two builds that fetched the same release record
  the same manifest.

Reading the volume again costs the build time in proportion to its size, on the disk the
script just wrote. That is once per version, and far less than the download that filled it.

**`check_restore` checks volume versions.** Its "Volume versions" check covers every
ready version: its build must have succeeded and recorded a manifest. With `--volumes`
(and `--volume-timeout`, an hour unless set), it also reads each one back where runs'
pods mount it. A Job of Iki's worker image mounts the version read-only: a disk made from
its snapshot, or its own directory on the shared file system or in the bucket. It runs
`iki-worker manifest`, which leaves the manifest as the container's termination message.
The check compares that with the recorded one, then deletes the Job, however it ended.
A mismatch, a Job that can't start or read, a snapshot that isn't ready, or a version
that isn't read in time is a problem named by the build, environment, volume, version
and place. The Jobs carry the build's label, so the provisioner's tidying removes any
left behind. They need the provisioner's Kubernetes identity, its Role in the namespaces
runs go to. The runbook runs `check_restore --volumes` as a Job from the provisioner's
Deployment. Run without a service account, it fails and says so: an unread version never
passes.

**A lost version counts as recovered only when a rebuild matches it.** A version whose
snapshot or directory is gone is lost. A Compute admin builds the environment again
under Compute → Volumes, by the normal flow, with its approval. The check then looks for
a later successful build of the same environment in the same place, with the same plugin
code (`plugin_sha`), image, setup script, network and volumes. The lost version passes
only if that build recorded exactly the same manifest, and the rebuild's own version reads
back as it recorded. Otherwise the check names the version as lost and not built again,
or as built again with other contents, giving both manifests. New runs pin the newest
ready build, as before. A run pinned to the lost version that hadn't finished is held by
recovery reconciliation (ADR 0347); run again, it pins the newest ready build.

**The release exercise checks the original snapshots directly.** An upgrade that is
rolled back (ADR 0344) stays in the same account. There `check_restore --volumes` reads
the versions the restored database names from their original snapshots and directories.

**The VM tier is not read yet** (amended 2026-12-07: Compute Engine's now is, see below).
Versions on EBS snapshots or Compute Engine images
(ADRs 0076 and 0107) record manifests like any other, so a rebuild after losing the
account is compared the same way. Reading the original back needs a machine of the
template's image with a disk made from the snapshot. With `--volumes`, such a version is a
problem saying so: the check fails closed. The live recovery slice adds that read, as
ADR 0077's removal machine does its work: a small on-demand instance that mounts the disk,
runs `iki-worker manifest` and reports on its console.

## Consequences

- After a restore, a version that runs would read and that has gone or changed is found
  before anyone launches a run.
- Losing the account loses volumes' exact bytes. Rebuilding them takes as long as the
  original build. A rebuild whose upstream release changed, or whose script isn't
  deterministic, records other contents, and the check says so rather than passing.
  Writing the release into the data (`data_version`) and fetching pinned releases makes a
  rebuild match.
- A lab whose reference data can't be fetched again, such as its own curated database,
  would need image or snapshot copies added to the recovery copies of ADR 0349. That is a
  larger change, not built.
- Reading every version back takes as long as reading its bytes. A deployment with
  terabytes of volumes gives `--volume-timeout` the hours that takes.
- Each manifest adds a few hundred bytes per volume to the build record.

## Amendment of 2026-12-07 — Compute Engine versions are read back by a small machine

The live recovery slice reads a Compute Engine version back the way this ADR planned.
For each ready version whose template's provisioner is `gcp_gce`, the check lists the
deployment's images. An image that's gone makes the version lost, and the rebuild rules
above apply. So does an image in a project other than the deployment's, without asking
Compute Engine: a deployment restored into a new project has a database naming the old
project's images, lost with it. An image that isn't `READY` is a problem naming it. Otherwise the check
starts a reader:

- **A standard `e2-small` from the deployment's instance template**, named
  `<owner>-check-…` and labelled with the deployment, its build, volume and check, so the
  provisioner's IAM condition on its own machines allows it, and nothing else is needed.
  It has a Shielded VM, no public address (a template that would give one is refused),
  no GPUs, and the locked-down metadata of every run machine.
- **One more disk, a copy made from the version's image**, deleted with the machine.
  It's attached read-write, as run machines' disks are: Compute Engine deletes only such
  a disk with its machine, and refuses that on a `READ_ONLY` one. The image is never
  written. Both disks are encrypted with the deployment's key.
- **Its boot script** mounts the disk read-only (`ro,noload`), pulls Iki's worker image
  by its digest, and runs `iki-worker manifest` in it with `--network none` and the
  version mounted read-only. It writes one line to its serial console, carrying the
  check's own value: the manifest, that nothing was there, or why it couldn't read.
  It unmounts the version first, then says it again every 10 seconds until it's deleted.

The check reads each reader's console until that line appears whole or
`--volume-timeout` is up. Only finished lines count, since the console can be read while
a line is still being written. A manifest that doesn't parse is waited past, because a
kernel message written to the console can land inside a line, and the next copy is whole.
In a live run, the kernel's message for the reader's own unmount did, so the reader
unmounts before it says anything. Each failed reader's console is logged
(`volume_reader_console`) before the reader is deleted. Two that don't
parse, and none that does, fail the version: the reader said something else. The check
deletes every reader it started, however the read ended. A reader whose check
was itself stopped is deleted by Compute Engine: its `maxRunDuration` is the timeout and
ten minutes more. A reader that can't start, or says nothing Iki can read in time, makes
the version a problem. The check still fails closed.

The check runs where the provisioner does, from its Deployment's template, as the
runbook shows: that pod has the VM tier's settings and, by Workload Identity, the
provisioner's Google account. Without them, each Compute Engine version is a problem
saying so.

EBS versions on AWS's VM tier still fail the check, saying so. The AWS slice reads them
the same way, with an EC2 instance and a volume made from the snapshot.
