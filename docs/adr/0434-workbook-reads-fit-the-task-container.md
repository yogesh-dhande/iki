# 0434. Workbook reads fit the task container

- Status: Accepted
- Date: 2026-12-28
- Amends: [0406](0406-a-workbooks-span-and-a-bundles-headers-are-bounded-before-theyre-read.md)
  (sheet size)
- Builds on: [0402](0402-a-one-machine-installation-runs-backend-actions-on-its-own-worker.md)
  and [0430](0430-background-work-always-has-an-owner.md)

## Context

Calamine builds a grid for the whole sheet. Empty cells take space in that
grid. A string stored once in the workbook can fill thousands of cells,
each with its own copy. The task runner shares one memory limit across all
its threads.

## Decision

Reading a workbook and preparing a preview both take a long task slot.
The default runner has four threads. Two can take long tasks, leaving two
for work such as checking a small upload.

Before opening an XLSX or XLSM workbook, Iki checks each sheet as it reads
the zip. A sheet can span 1,000,000 cells from A1 and hold up to 1,000,000
cell entries. The shared string table can hold 1,000,000 entries. The
limit for values is 32 MiB per sheet and 32 MiB for the table, measured
in UTF-8. Iki reads the table first and keeps the length of each string
so every reference counts its full value. The combined JSON samples
can take up to 32 MiB. CSV rows stream as Iki reads them.

A person can choose any row as the header, across the full width of
the sheet. During the same pass over CSV or Excel rows, the read task
writes each row's header text (up to 200 characters per cell) followed
by a directory of byte offsets for each sheet. The index takes at most
512 MiB of scratch alongside the 100 MiB upload. It lives in private
object storage as round zero of the draft. Commit and discard retire
it through the same cleanup queue as preview rows.

After checking access, the revision and the file's scan status, the web
request reads two adjacent offsets and just the chosen row. At 1,000
columns even the longest JSON escapes fit in 1.2 MiB. The task pod
handles all workbook downloads.

The one-machine installer sizes PostgreSQL from total RAM. On first
install it warns when available RAM falls below the bundled database's
request plus the 8.5 GiB reserve. That leaves the sizing stable across
resumes and upgrades.

## Consequences

A workbook over the limit ends its read in one attempt. The person
importing it sees which limit applies and how to split the workbook.

The Scale import tests run two concurrent reads of a 10,000 by 100 sheet
in the default 1 GiB task container with swap off. A small upload finishes
while both reads are running. The numeric file exceeds the web pod's
64 MiB scratch space, and the test selects a header near its end.
Including index creation and header selection, the cgroup
peaked at 545.1 MiB for numbers and 666.0 MiB for distinct shared strings
filling the 32 MiB allowance in each workbook. That leaves 358.0 MiB
at the higher peak for other work and variation between runs.
