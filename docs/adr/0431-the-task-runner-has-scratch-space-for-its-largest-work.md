# 0431. The task runner has scratch space for its largest work

- Status: Accepted
- Date: 2026-12-28
- Builds on [0096](0096-bundles-carry-entities-between-deployments-with-their-history.md),
  [0380](0380-a-deployments-work-moves-project-by-project-under-one-signed-move.md) and
  [0401](0401-writing-checking-and-planning-a-bundle-hold-a-bounded-amount.md)

## Context

Background work writes temporary files in the task runner's pod. Writing a
bundle spools its members, then its archive. Checking and planning an
import downloads the archive and keeps the verifier's and planner's working
copies beside it. Applying one downloads it again, and each of its files in
turn on its way to the file store. A spreadsheet import downloads the
workbook and writes its rows. A record export and an inspection copy spool
their file before it's uploaded. Each holds a bounded amount
([ADR 0401](0401-writing-checking-and-planning-a-bundle-hold-a-bounded-amount.md)),
but those bounds are the largest bundle a deployment takes and the largest
workbook, export and inspection copy, so the pod's disk has to hold them.
When a pod writes more than its volume's size, Kubernetes evicts it, and
every task it was running stops with it.

## Decision

**The task runner's `/tmp` is a scratch volume sized for what all its
threads may write at once.** It's an `emptyDir` on the node's disk, sized by
`tasks.scratch.sizeLimit`, and `TMPDIR` names it, so Python's, SQLite's and
every other library's temporary files go there. The runner requests the
same size as `ephemeral-storage`, so the scheduler places it on a node with
room. Other pods keep a 64 MiB `/tmp`: they write no bundles.

**The chart ties the volume to the limits, and refuses one that's too
small.** Each of `tasks.concurrency`'s threads may write 1 GiB: a workbook
of up to 100 MiB with its rows, or a record export's or inspection copy's
512 MiB file. Each thread that takes long tasks, half of them and at least
one, may also write twice `bundles.maxBytes`: a bundle's archive, beside its
members as they're written, or beside one of its files or its checks'
working copies as it's imported. So the volume holds
`concurrency × 1Gi + long threads × 2 × bundles.maxBytes`, and the chart
fails to render with a smaller one, naming the size it needs. The chart sets
`IKI_BUNDLE_MAX_BYTES` from `bundles.maxBytes` on every pod, so web pods
refuse an upload over it at once, before any bytes are sent.

**Work over the limits is refused before it can fill the volume.** A bundle
upload over the limit is refused when it starts. An export counts its
members against the limit as it writes them, and stops at it, before it
writes the archive; the archive is refused if its total would pass it.
Projects that refer to each other are applied together, with all their
archives downloaded at once: their archives together may come to the limit,
and a group over it is refused before any is downloaded. Workbooks, record
exports and inspection copies keep their own limits.

**The same everywhere.** The chart's defaults hold four threads with 4 GiB
bundles in 20 GiB, which a node of either cloud's system pool has room for.
The one-machine installer sets 2 GiB bundles in 12 GiB, for the smallest
disk its preflight accepts, which also holds the database and the files.
The dev cluster sets 512 MiB bundles in 6 GiB. Raising the bundle limit
means raising the volume with it, and the chart says by how much.

## Consequences

- No bundle, workbook or export within the deployment's limits can evict the
  task runner, at any size of deployment. `make dev-ci` exports a project
  whose files come to 72 MiB, imports its bundle again and applies it, all on
  the runner's scratch volume.
- The default bundle limit is what the default volume holds, 4 GiB, rather
  than the server's own default of 100 GiB, which applies only outside the
  chart. A deployment that moves larger projects raises both, and gives its
  nodes the disk: 100 GiB bundles at the default concurrency take 404 GiB.
- The volume's size is a worst case, every thread at its largest at once,
  reserved whether or not it's used. A deployment that wants larger bundles
  without the disk can lower `tasks.concurrency`, which shrinks it.
- Projects that refer to each other move together only if their bundles
  together fit the limit.
