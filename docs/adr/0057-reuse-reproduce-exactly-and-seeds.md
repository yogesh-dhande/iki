# 0057. Identical deterministic runs reuse results; any run can be reproduced exactly

- Status: Accepted
- Date: 2026-11-12
- Amended: 2026-11-30 — when a record was fetched isn't compared (see Amendment)
- Refines: [0042](0042-action-runs-and-jobs.md),
  [0047](0047-workers-run-only-the-code-a-run-was-launched-with.md)

## Context

A structure prediction can take hours on a GPU. People launch the same one
twice often: a colleague in another project, a batch launched again after a
few runs failed, or an agent that doesn't know it ran yesterday. An action
that declares `deterministic: true` says its results depend only on what it
was given, so a second run makes nothing new.

Regulated labs ask a different question of a run that already happened: does
it reproduce? An auditor wants to see the record's computation done again,
with the same software and inputs, giving the same answer. That's only
possible if a run records everything its results depend on, including its
random numbers.

## Decision

**Every run gets a seed.** At launch, Iki draws 31 random bits (so any
tool's seed fits) and records them on the run. The command gets the seed as
`IKI_SEED`, and as `run.seed` in `input.json`. A command that uses random
numbers should seed them from it. A packed job's runs all record the seed
the command was given, which is the first run's.

**A deterministic run has a reuse key.** It's a SHA-256 of everything its
results depend on:

- the action and its plugin's commit;
- its params, with a file param counted by its content, so the same file
  uploaded twice is the same;
- its plugin's settings;
- each input's entity, at the revision it reads, with its type's schema
  version;
- for each output type that takes its review choice from the project at
  creation, the effective procedure version and flow at launch
  ([ADR 0302](0302-a-project-chooses-each-types-review-procedure-and-the-server-pins-it.md)).
  Changing either starts a fresh run with the usual budget and approval
  checks. Role bindings stay out of the key because Iki resolves them
  when someone acts ([ADR 0304](0304-lab-roles-are-shared-and-a-procedures-slots-are-bound-at-setup.md));
- each managed volume's name and the ID of the setup build that filled it
  ([ADR 0075](0075-environment-setup-builds-and-managed-volumes.md)). Build
  IDs distinguish snapshots even when two builds report the same data
  version or have the same version number in different places.

Runs of local code (no commit) get no key, since that code may have changed
in between. The seed isn't in the key, because a deterministic command
doesn't depend on it.

**A run pins its reference data at launch.** Iki picks the newest ready,
unretired build at the first eligible place in the binding. All attempts
of that run must use those volumes, including retries and attempts packed
with other runs. If no build is ready, the run queues without looking for
results to reuse. The provisioner pins a build and completes the key when
it can place the job. Once that run succeeds, a launch with the same
inputs and build can reuse it.

**A launch reuses an identical run's results.** The earlier run must:

- have the same key;
- have succeeded;
- have run, rather than reused another run;
- be one the launcher can read;
- have made at most 10,000 entities, none of them archived,
- have the procedure version and flow this project would give each
  project-pinned result today. Iki checks the records themselves because
  the choice can change while a run is in progress and a result can be a
  subtype with its own choice.

If one does, the new run doesn't queue. It ends at once as succeeded, with
`reused_from` naming that run, and no attempts. The entities that run made
are linked into the new run's project (each link is audited) and listed as
the new run's effects, as `reused`. It shows that run's metrics and
messages. This is like Nextflow's `-resume` and Bazel's action cache, so
it's on by default, and nothing needs approving or counts against quotas.
`reuse: false` on a launch runs it anyway. The run page's **Run again** sends
it, and so does the run form when **Run even if an identical run succeeded**
is checked. That box is off by default and shows only for deterministic
actions.

Only runs the launcher can read count. Someone in another project gets a
run of their own, so no reuse tells them that an identical run happened
somewhere they can't see. A run whose updates changed its inputs never
matches a later one, because the later one reads a newer revision. Runs that
made more than 10,000 entities (bulk imports) are run again rather than
linked within one request. Their duplicates are reused anyway (ADR 0056).

**Reproduce exactly runs a run again, and writes nothing.**
`POST /runs/{ref}/reproduce` (the run page's **Reproduce exactly**) queues a
run with the original's commit, its action as launched, params, plugin
settings, seed and pinned volume builds. It reads the inputs at the
revisions the original read, even if they've changed since. Workers lease only runs of the
commit they have (ADR 0047). Iki refuses the request (409) when the
deployment runs other code for the plugin, its pinned reference data has
been retired or is unavailable here, or the original has no output to
compare with. A run that reused or reproduced another one is
reproduced as that one.

The reproduction asks for approval and counts against quotas like a launch.
It's in the original's project and takes the role that runs its tier there.

When it ends, it doesn't write its results. Writing them would update
entities from old revisions, or make a second copy of every structure.
Instead, it compares its output with the original's: creates, updates,
creates file and metrics, but not messages. Files are compared by content,
not by ID. It records `reproduction`, which says:

- `matches`;
- the first 20 differences, each as a JSON pointer with both values, and how
  many more there are;
- both environment builds, which must be the same for a match.

The run page shows **Reproduced**, or **Didn't reproduce** with the
differences.

## Consequences

- Launching an identical deterministic run is instant and free, and says
  which run's results it reused. Batches reuse run by run, so approval
  covers only the runs that will run.
- A GxP reviewer can reproduce a run while its plugin commit and reference
  data are still available, and gets a recorded yes or no with the
  differences. Reproductions are themselves runs, with their own audit
  trail, attempts and logs.
- An action that wrongly declares `deterministic` (a fetch from a source
  that changes) would have its results reused when they shouldn't be. The
  manifest linter already warns on `deterministic` with `network`, and
  Reproduce exactly shows the difference.
- Floating-point results that vary across GPUs show up as differences. That's
  the truth about the run, and why its environment build is recorded too.

## Amendment. When a record was fetched isn't compared

A run that fetches a record from a public database says when it fetched it, in each
create's `origin.retrieved_at`. Its reproduction fetches the record again, at another
time, so two fetches of the same versioned record, NCBI Nucleotide's L09137.2 say, were
marked **Didn't reproduce** for that alone.

When it was fetched is provenance, not a result. A reproduction compares what was fetched
(the record's version, its SHA-256, and the values made from it) and not when.
`reproduction` now also says:

- `compared`: the parts of the outputs compared (`creates`, `creates_file`, `updates`,
  `metrics`);
- `not_compared`: what isn't, as JSON pointers with `*` for any key:
  `#/creates/*/origin/retrieved_at` and `#/messages`;
- `fetched_again`: the first 20 records both runs created at the same place in their
  outputs and fetched at different times, each with its source, its version (or ID) and
  both times, and how many more there are.

The run page says what was compared and what wasn't, and lists each record fetched again
with both times, whether the results match or not. Another version of the record is
another result: a source that revised it since shows as a difference in
`origin.version`, whenever it was fetched. A comparison recorded before this says it
compared everything but messages, as it did.
