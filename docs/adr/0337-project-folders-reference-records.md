# 0337. Project folders reference records

- Status: Accepted
- Date: 2026-12-01

## Context

The first implementation of ADR 0335 gave a notebook folder an HRID and revisions,
and put a single folder reference in each notebook entry's content. Filing an entry
then changed the content a person signed. Scientists also need to file sequences,
results and other records alongside entries, sometimes in several places.

## Decision

A project owns a tree of folder rows with names, optional parents and positions.
A placement pairs a folder with the record's existing membership in that project.
A record may have several placements in one project and independent placements in
each project it is linked into. Unlinking it from a project drops that project's
placements. Files, revisions, review pins and signatures remain on the one record.
Folder rows have their own UUIDs and stay outside the entity registry and search.

The project top level shows its root folders and unfiled records. A record qualifies
as unfiled when it has no placement in this project, even if another project has
filed it. The record page can list its breadcrumb for every readable placement.
Folders use the project's permissions. Editors can organize the project, including
the placement of signed and locked records. A folder lists only records its reader
can open. Filing a linked record grants no additional access.

A bulk edit commits all its changes together. Filing records in one folder only takes each
out of every other folder in the project and adds it there, recorded as a move from each
folder it leaves: what moving records picked in a list does, where their folders differ. Adding a placement leaves all other
placements in place. A move removes the source placement and adds the destination
in one operation, reusing the destination placement if one is already there. Removing
a placement keeps the record. Deleting an empty folder is the default. An explicit
choice can move the immediate contents to its parent, or remove its entire subtree
and those placements. Moving contents up from a root folder removes its direct
placements. A record appears at the top level once its last placement here is gone.

Folder creation, renaming, movement and deletion go into the audit log. The record
audit trail and its inspection CSV expose placements added, removed and moved, and
changes to a path that holds the record. Events include who acted, when, and the
paths as they were at the time. The trail discloses events only to readers of the
project where they occurred. Folder organization creates no content revisions.

The web app gives each project a Folders tab: the tree beside the folder's contents, its
folders first, then its records of every type with their status and when they last
changed, filtered by type and sorted by name, last change or creation. Records and
folders move by dragging them onto a folder in the table, the tree or the path, by
keyboard from Move to…, and in bulk. The picker finds folders by name with their paths.
A record's page lists every folder it's in, each removable, and its audit trail lists
folder changes after its revisions and apart from them.

## Consequences

The database enforces same-project parents and placements. A transaction lock on
the project serializes folder writes and project unlinking so simultaneous moves
cannot create a cycle. `part_of` remains the notebook entry's content relationship.
Pre-M1 databases that already applied the original notebook folder migration need
to be rebuilt with the regenerated migration.
