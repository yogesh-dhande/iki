# 0068. Runs keep artifacts for a while

- Status: Accepted
- Date: 2026-11-12
- Refines: [0036](0036-files-content-addressed-uploads.md),
  [0044](0044-run-results-are-written-all-or-nothing.md)

## Context

A run's command often writes files besides its results: an alignment, MSAs,
a ranking table, a debugging log. People need them to check a result or see
why a run failed, but they aren't values of any entity. Actions could already
declare them (`artifacts: { keep: [...], retention: 365d }`), but nothing
kept them.

Files in Iki are content-addressed and never deleted (ADR 0036). A blob may
back several files, and a file backs every revision that ever referred to
it. Artifacts are the opposite: many, often large, and needed for a while.
Keeping every MSA a structure predictor writes would cost more than the
predictions.

## Decision

**A run keeps the files its action's `artifacts.keep` patterns match.**

- Once the command ends, whether it succeeded, failed or ran out of time,
  the worker uploads each file in `$IKI_OUT_DIR` that a pattern matches.
  Not when the run was cancelled or the worker is stopping.
- Patterns match a path one segment at a time: `*` and `?` within a
  segment, `[...]` a set, and a `**` segment any number of segments. Iki
  (`iki_spec.globs`) and the worker match them the same way, and Iki checks
  each path again.
- Symbolic links aren't followed or kept. Paths are relative, with no `.`
  or `..` parts.
- An attempt keeps at most 1,000. A file that can't be kept is said in the
  attempt's log, and doesn't fail the run.
- Batchable actions can't keep artifacts: a packed job's files wouldn't
  belong to any one run.

**Artifacts aren't files.** Each is an upload of its own kind, checked
against its SHA-256 like any other, then kept under a key of its own
(`artifacts/<id>`), not by its content. Deleting it deletes nothing else. It
belongs to the run and its attempt, so anyone who can read the run can
download it, from the run's page, the API, or the SDK
(`runs.download_artifact`). It isn't in the project's files, and entities
can't refer to it. A result an entity needs is a file field, as before.

**Each is kept for its retention, then deleted for good.**

- At the start of the upload Iki stores an expiry using the action's
  `retention` or, if omitted, the deployment's `files.artifactRetention`.
  Its initial value of 90 days is an operational default. Changing the
  default affects future uploads only. The expiry includes any longer
  minimum in force at upload. Creation and expiry use the same database
  timestamp.
- `files.artifactMinRetention` is a live lower bound for every artifact
  still present. The run page and API show the later of the stored expiry
  and the start of the upload plus the current minimum. Raising the minimum
  can extend an existing deadline, even if the stored expiry has passed.
  Lowering it can remove that extension but never shortens the stored
  expiry. A legal hold keeps the bytes beyond either deadline (ADR 0092).
- Maintenance selects by indexed stored expiry and also checks the age
  against the minimum before taking its limit. It checks both again when
  it locks the artifacts for deletion.
- `iki-server maintain` deletes artifacts whose retention is over, every
  version of each object, so a versioned bucket keeps none of them. The
  pods' role needs `s3:DeleteObjectVersion` and `s3:ListBucketVersions`.
- Each batch covers one project and up to 20 artifacts. It records
  `run.artifacts_deleted` once per run in the batch, with the number of
  artifacts, their size in bytes, their paths, each artifact's stored
  expiry by ID and the minimum in seconds used at deletion. Each batch
  commits independently. If storage fails, maintenance retries each artifact
  in its own transaction. An object the store refuses stays due for
  retry while the rest go ahead. After three consecutive connection
  failures, timeouts, rate limits or server errors on individual items,
  maintenance leaves the remaining artifacts for the next pass. It
  continues with the other steps and reports how many items failed
  and how many it skipped.
- The artifact's record stays: its path, size, SHA-256, and when it was
  deleted. Downloading it then answers 410.

## Consequences

- People see why a run failed from what it wrote, not only its log.
- Storage for artifacts is bounded by retention, and a regulated deployment
  can keep them as long as its records must be kept.
- An artifact is evidence only while it's kept. Anything a decision rests on
  belongs in an entity's values, where it's kept for good.
- Agents see a run's artifacts in `get_run`, but don't download them: what a
  command wrote is untrusted content.
- Checkpoints (`checkpointable`) are kept only while a run might resume, so
  they have their own lifetime ([ADR 0069](0069-checkpointable-runs-resume.md)).
