# 0406. A workbook's span and a bundle's headers are bounded before they're read

- Status: Accepted (sheet and value limits amended by [0434](0434-workbook-reads-fit-the-task-container.md))
- Date: 2026-12-25
- Amends: [0178](0178-spreadsheets-are-imported-by-mapping-previewing-then-one-run.md)
  (a sheet spans at most 10 million cells) and
  [0397](0397-a-bundles-parts-stay-bounded-however-large-its-project.md)
  (a member's extended header is at most 64 KiB)

## Context

Iki reads workbooks and bundles that anyone with the right role can give
it, in the tasks process, beside other people's tasks. What it holds while
reading one must follow from what the file holds, never from what it
claims.

calamine, which reads a workbook's cells
([ADR 0178](0178-spreadsheets-are-imported-by-mapping-previewing-then-one-run.md)),
builds a sheet as one grid from A1 to its last cell, at 32 bytes a cell,
empty ones included. A sheet of two cells, at A1 and at Excel's last cell,
is 17 billion cells. The limits of a million rows and 1,000 columns are
checked once the grid is built, and allow a billion.

A bundle's reader holds a fixed amount
([ADR 0397](0397-a-bundles-parts-stay-bounded-however-large-its-project.md)),
but Python's tar reader reads a member's GNU long name or pax records whole,
before Iki sees the member's name.

## Decision

**A sheet spans at most 10 million cells.** As the workbook's zip is read
through, each part decompressed with a running count, each part's XML is
parsed for where calamine places its cells: a row at its `r`, or one past
the row before, and a cell at its `r`, or one column past the cell before
it in its row. A workbook with a sheet spanning more, from A1 to its last
cell, is refused before calamine reads it, with what to do: split it into
smaller sheets. Every part is measured, whatever its name, since a workbook
can keep a sheet anywhere. calamine reads XML leniently, so a part that
isn't well-formed is measured by the most its cells could reach: past the
furthest `r` in it, by as many rows and columns as it has tags for them.
That's few for an image or other binary part, which reads as before.

A sheet's span is still what it holds, not what its `<dimension>` claims:
calamine builds the grid from the cells, so a `<dimension>` alone costs
nothing.

**A member's extended header is at most 64 KiB.** Every pass over a bundle
reads it with one tar reader, which refuses a GNU long name or pax records
over 64 KiB before reading them: far more than the names Iki writes need. It
also refuses global pax headers and sparse members, which no bundle has.

## Consequences

- Positive: a small file can't make the tasks process hold more than its
  limits allow, so other people's tasks beside it keep running.
- Negative: a sheet of a million rows can have at most 10 columns, and one
  of 1,000 columns at most 10,000 rows. Larger tables are split into sheets,
  or imported as CSV, whose rows are read one at a time.
- Negative: parsing each part's XML adds about a second for every 30 MB of
  sheet XML to reading a workbook.

## Alternatives considered

- **Trusting `<dimension>`.** calamine doesn't use it, and writers
  overstate it; refusing on it alone would refuse sheets calamine reads in
  a few kilobytes.
- **Scanning the sheet's XML with patterns.** An attribute's value may hold
  the tag's end, so only a parser places every cell where calamine does.
