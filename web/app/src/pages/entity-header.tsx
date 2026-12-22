/**
 * A record's header (ADR 0176), on every tab of its page: where it is (Entities, its
 * type, its ID), what it's called and the state it's in, what can be done with it, and
 * its tabs. Actions people use often are buttons (Watch, Run action, Edit); the rest,
 * such as exporting and archiving, are in its ⋯ menu.
 */

import { unwrap, isStale, type Schemas } from "@ikisci/sdk";
import { useQueryClient, useSuspenseQuery } from "@tanstack/react-query";
import { Link, useParams, useSearch } from "@tanstack/react-router";
import { useEffect, useRef, useState } from "react";
import {
  Button as AriaButton,
  Menu,
  MenuItem,
  MenuTrigger,
  Popover,
  Separator,
} from "react-aria-components";

import { fieldErrors, iki, problemOf, useApiMutation } from "../api";
import { lapseText, pendingSignatures } from "../change-reasons";
import {
  ENTITIES,
  entityQuery,
  recordPageQuery,
  recordSearch,
  typesQuery,
  type Entity,
  type EntityType,
} from "../entities";
import { type LineageEntity } from "../lineage";
import { isNotebookType } from "../notebook";
import { PhoneActions, TopBar, usePhone } from "../page-top";
import { changedProblem, useRevisioned, type IfMatch } from "../revisioned";
import { TabStrip } from "../tab-strip";
import { ExportDialog, exportFormats } from "./entity-export";
import { HoldBadge, HoldDialog } from "./entity-hold";
import { InspectionDialog } from "./inspection-dialog";
import { StateBadges } from "./entity-state";
import { EntityWatch } from "./entity-watch";
import { RecordFilingDialog, RecordFolders } from "./record-folders";
import {
  Badge,
  buttonClass,
  ConfirmDialog,
  PageTitle,
  RelativeTime,
  TextField,
  useMessages,
} from "../ui";

/** Its tabs keep the record's address, including any explicit project choice. */
export function useRecordAddress() {
  const { ref } = useParams({ from: "/entities/$ref" });
  const { project } = useSearch({ from: "/entities/$ref" });
  return { params: { ref }, search: project ? { project } : {} };
}

export function useRecordPage() {
  const { params, search } = useRecordAddress();
  return useSuspenseQuery(recordPageQuery(params.ref, search.project)).data;
}

export function useEntity() {
  const page = useRecordPage();
  const types = useSuspenseQuery(typesQuery).data;
  return { entity: page.record, type: page.type ?? undefined, types, page };
}

/** A record it's directly linked to, as its rail lists it and its Lineage tab counts it. */
export interface Neighbour {
  node: LineageEntity;
  /** The reference fields that link the two, by label: "Sequence". */
  via: string[];
}

/**
 * The records it's directly linked to, each once. A registry entry and a project's record
 * of it are one thing (ADR 0115), and the graph has both, under one HRID: they're one
 * here, as the record of its own project where it has one. Each says which of the
 * reference fields between the two link them.
 */
export function neighboursOf(
  graph: Schemas["RecordLineageOut"],
  entity: Pick<Entity, "type" | "owner_project">,
  types: EntityType[],
): Neighbour[] {
  const fieldLabel = (type: string, path: string) => viaLabel(types, type, path);
  const byId = new Map(graph.entities.map((e) => [e.id, e]));
  const groups = new Map<string, LineageEntity[]>();
  for (const e of graph.entities) {
    if (e.at === 0) continue;
    // Upstream and downstream are told apart: a record can be both.
    const key = `${e.hrid}|${String(Math.sign(e.at))}`;
    groups.set(key, [...(groups.get(key) ?? []), e]);
  }
  const slug = entity.owner_project?.slug;
  return [...groups.values()].map((group) => {
    const rank = (e: LineageEntity) =>
      (e.entry ? 2 : 0) + (slug && e.project?.slug === slug ? 0 : 1);
    const node = group.reduce((best, e) => (rank(e) < rank(best) ? e : best));
    const ids = new Set(group.map((e) => e.id));
    const via = new Set<string>();
    for (const edge of graph.edges) {
      const from = byId.get(edge.node);
      if (edge.node === graph.root && ids.has(edge.on))
        via.add(fieldLabel(entity.type, edge.field));
      else if (from && ids.has(edge.node) && edge.on === graph.root) {
        via.add(fieldLabel(from.type, edge.field));
      }
    }
    return { node, via: [...via] };
  });
}

/**
 * The field a reference is made through, as the record's type labels it: "Started from
 * template" for `started_from_template.record_id`, a reference in a list's rows being the
 * list's. A field its type no longer has reads in words, never as its path.
 */
export function viaLabel(types: readonly EntityType[], type: string, path: string): string {
  const name = path.split(/[.[]/, 1)[0] ?? path;
  const found = types.find((t) => t.name === type)?.fields.find((f) => f.name === name);
  if (found) return found.label;
  const words = name.replace(/_/g, " ").trim();
  return words.charAt(0).toUpperCase() + words.slice(1);
}

/** The address of its audit trail as CSV, for inspection. */
export function trailCsvUrl(entity: Entity): string {
  return `/api/v1/entities/${encodeURIComponent(entity.id)}/revisions.csv`;
}

export function EntityTabs({ page }: { page: Schemas["RecordPageOut"] }) {
  const { record: entity, linked_count: related, audit_count: trail, apps, components } = page;
  const type = page.type ?? undefined;
  const tab = { "aria-current": "page" } as const;
  const { params, search } = useRecordAddress();
  const phone = usePhone();
  const actions = <RecordActions page={page} />;
  return (
    <>
      {/* Where it is, in the lists of everything the reader can read, across projects, and
          what can be done with it: in the bar across the top of the page (ADR 0176). On a
          phone its title comes first, then its actions, under it. */}
      <TopBar
        crumbs={[
          <Link to="/entities/">Entities</Link>,
          <Link to="/entities/types/$/" params={{ _splat: entity.type }} search={{}}>
            {type?.label_plural ?? type?.label ?? entity.type}
          </Link>,
          entity.hrid,
        ]}
        actions={phone ? undefined : actions}
      />
      <div className="record-heading">
        <div className="record-title">
          <PageTitle>{entity.title}</PageTitle>
          {entity.title !== entity.hrid ? <code className="id-chip">{entity.hrid}</code> : null}
          <StatusPills
            entity={entity}
            type={type}
            signatures={page.signatures.signatures}
            drawn={page.review_flow}
          />
        </div>
        <p className="record-meta">
          {type ? (
            <Link to="/types/$/" params={{ _splat: type.name }}>
              {type.label}
            </Link>
          ) : (
            <code>{entity.type}</code>
          )}
          {entity.owner_project ? (
            <>
              {" · "}
              <Link to="/projects/$slug/" params={{ slug: entity.owner_project.slug }}>
                {entity.owner_project.name}
              </Link>
            </>
          ) : null}
          {" · changed "}
          <RelativeTime value={entity.updated_at} />
        </p>
        <RecordFolders entity={entity} filing={page.filing} />
      </div>
      {phone ? <PhoneActions>{actions}</PhoneActions> : null}
      <TabStrip
        label="Record"
        className="record-tabs"
        settled
        sure={["Overview", "Lineage", "Audit trail"]}
        widths={`${String(related)} ${String(trail)}`}
      >
        <Link
          to="/entities/$ref/"
          params={params}
          search={search}
          activeOptions={{ exact: true, includeSearch: false }}
          activeProps={tab}
        >
          Overview
        </Link>
        {/* A notebook entry's saves, checkpoints and differences (ADR 0335). */}
        {isNotebookType(type) ? (
          <Link
            to="/entities/$ref/history/"
            params={{ ref: entity.hrid }}
            search={search}
            activeOptions={{ includeSearch: false }}
            activeProps={tab}
          >
            History
          </Link>
        ) : null}
        {(type?.viewers ?? []).map((v) => (
          <Link
            key={v.viewer}
            to="/entities/$ref/viewers/$viewer/"
            params={{ ...params, viewer: v.viewer }}
            search={search}
            activeOptions={{ includeSearch: false }}
            activeProps={tab}
          >
            {v.label}
          </Link>
        ))}
        <Link
          to="/entities/$ref/lineage/"
          params={params}
          search={search}
          activeOptions={{ includeSearch: false }}
          activeProps={tab}
        >
          Lineage
          {related === null ? null : <TabCount n={related} what="linked records" />}
        </Link>
        <Link
          to="/entities/$ref/audit/"
          params={params}
          search={search}
          activeOptions={{ includeSearch: false }}
          activeProps={tab}
        >
          Audit trail
          <TabCount
            n={trail}
            what={
              entity.entry
                ? `revisions: ${String(entity.revision)} of this record, ${String(entity.entry.revision)} of its entry`
                : "revisions"
            }
          />
        </Link>
        {components.map(({ name, label }) => (
          <Link
            key={name}
            to="/entities/$ref/components/$/"
            params={{ ...params, _splat: name }}
            search={search}
            activeOptions={{ includeSearch: false }}
            activeProps={tab}
          >
            {label}
          </Link>
        ))}
        {apps.map((app) => (
          <Link
            key={app.hrid}
            to="/entities/$ref/apps/$app/"
            params={{ ...params, app: app.hrid }}
            search={search}
            activeOptions={{ includeSearch: false }}
            activeProps={tab}
          >
            {/* Two apps of one name are told apart by their IDs. */}
            {apps.filter((a) => a.name === app.name).length > 1
              ? `${app.name} (${app.hrid})`
              : app.name}
          </Link>
        ))}
      </TabStrip>
    </>
  );
}

/** A tab's count, said in words to screen readers, and on hovering it: “Audit trail, 5
 * revisions: 3 of this record, 2 of its entry”. */
function TabCount({ n, what }: { n: number; what: string }) {
  return (
    <span className="tab-count" title={`${n.toLocaleString()} ${what}`}>
      <span className="visually-hidden">, </span>
      {n.toLocaleString()}
      <span className="visually-hidden"> {what}</span>
    </span>
  );
}

/** What state it's in: its states, locked, signed, archived, superseded. */
function StatusPills({
  entity,
  type,
  signatures,
  drawn,
}: {
  entity: Entity;
  type: EntityType | undefined;
  signatures: Schemas["SignatureOut"][];
  drawn: Schemas["TypeFlowOut"] | null;
}) {
  const signed = signatures.some(
    (s) =>
      s.status === "carried" &&
      s.carried_by === entity.revision &&
      s.entry_revision === (entity.entry?.revision ?? null),
  );
  return (
    <span className="record-pills">
      <StateBadges entity={entity} type={type} drawn={drawn} />
      <HoldBadge entity={entity} />
      {signed ? <Badge>Signed</Badge> : null}
      {entity.archived ? <Badge muted>Archived</Badge> : null}
      {entity.entry?.superseded ? <Badge muted>Superseded</Badge> : null}
      {type?.detached ? <Badge muted>Detached plugin</Badge> : null}
    </span>
  );
}

/** Watch, Run action and Edit, then the ⋯ menu: export, its audit trail, and archive or
 * restore for Editors in its owner project. */
function RecordActions({ page }: { page: Schemas["RecordPageOut"] }) {
  const { record: entity, filing: folders, watch: watching } = page;
  const type = page.type ?? undefined;
  const [archiving, setArchiving] = useState(false);
  const [exporting, setExporting] = useState(false);
  const [holding, setHolding] = useState(false);
  const [inspecting, setInspecting] = useState(false);
  const [filing, setFiling] = useState<"add" | "move" | null>(null);
  const { search } = useRecordAddress();
  // Exported from the project it's read in (ADR 0343): the one chosen, else its own.
  const inspectFrom = search.project ?? entity.owner_project?.slug;
  // Filed in a project's folders by its Editors (ADR 0337), signed and locked ones too.
  const files = folders.projects.length > 0;
  const filed = folders.placements.some((p) => folders.projects.some((q) => q.id === p.project.id));
  const editable = entity.can.edit && type !== undefined;
  // Put on hold (ADR 0321) by those its type lets; its banner lifts it.
  const holdable = !entity.archived && !entity.hold && entity.can.hold?.set === true;
  // Anyone who reads it may download it (ADR 0171).
  const exports = exportFormats(type, entity.values).length > 0;
  return (
    <div className="actions record-actions">
      <EntityWatch entity={entity} watching={watching} />
      {!entity.archived && entity.owner_project ? (
        <Link
          to="/projects/$slug/runs/new/"
          params={{ slug: entity.owner_project.slug }}
          search={{ entities: entity.hrid }}
          className={buttonClass()}
        >
          Run action
        </Link>
      ) : null}
      {(editable || (type && entity.can.correct)) && !entity.archived ? (
        <Link
          to="/entities/$ref/edit/"
          params={{ ref: entity.hrid }}
          search={recordSearch(entity)}
          className={buttonClass("primary")}
        >
          Edit
        </Link>
      ) : null}
      <MenuTrigger>
        <AriaButton className="button button-icon" aria-label={`More actions for ${entity.hrid}`}>
          <svg viewBox="0 0 24 24" aria-hidden="true" focusable="false">
            <circle cx="5" cy="12" r="1.6" />
            <circle cx="12" cy="12" r="1.6" />
            <circle cx="19" cy="12" r="1.6" />
          </svg>
        </AriaButton>
        <Popover className="menu-popover" placement="bottom end">
          <Menu
            className="menu"
            aria-label={`More actions for ${entity.hrid}`}
            onAction={(key) => {
              if (key === "export") setExporting(true);
              if (key === "inspect") setInspecting(true);
              if (key === "archive") setArchiving(true);
              if (key === "hold") setHolding(true);
              if (key === "file-add") setFiling("add");
              if (key === "file-move") setFiling("move");
            }}
          >
            {exports ? (
              <MenuItem id="export" className="menu-item">
                Export…
              </MenuItem>
            ) : null}
            {inspectFrom ? (
              <MenuItem id="inspect" className="menu-item">
                Export for inspection…
              </MenuItem>
            ) : null}
            <MenuItem id="trail" className="menu-item" href={trailCsvUrl(entity)} download>
              Download audit trail (CSV)
            </MenuItem>
            {files ? (
              <>
                <Separator className="menu-separator" />
                <MenuItem id="file-add" className="menu-item">
                  Add to folder…
                </MenuItem>
                {filed ? (
                  <MenuItem id="file-move" className="menu-item">
                    Move to folder…
                  </MenuItem>
                ) : null}
              </>
            ) : null}
            {holdable ? (
              <>
                <Separator className="menu-separator" />
                <MenuItem id="hold" className="menu-item">
                  Put on hold…
                </MenuItem>
              </>
            ) : null}
            {editable ? (
              <>
                <Separator className="menu-separator" />
                <MenuItem
                  id="archive"
                  className={entity.archived ? "menu-item" : "menu-item menu-item-danger"}
                >
                  {entity.archived ? "Restore…" : "Archive…"}
                </MenuItem>
              </>
            ) : null}
          </Menu>
        </Popover>
      </MenuTrigger>
      {exports ? (
        <ExportDialog
          entity={entity}
          type={type}
          isOpen={exporting}
          onClose={() => {
            setExporting(false);
          }}
        />
      ) : null}
      {inspectFrom && inspecting ? (
        <InspectionDialog
          entity={entity}
          project={inspectFrom}
          signatures={page.signatures.signatures}
          isOpen
          onClose={() => {
            setInspecting(false);
          }}
        />
      ) : null}
      {filing ? (
        <RecordFilingDialog
          entity={entity}
          filing={folders}
          mode={filing}
          onClose={() => {
            setFiling(null);
          }}
        />
      ) : null}
      {holding ? (
        <HoldDialog
          entity={entity}
          onClose={() => {
            setHolding(false);
          }}
        />
      ) : null}
      {editable ? (
        <ArchiveDialog
          entity={entity}
          isOpen={archiving}
          onClose={() => {
            setArchiving(false);
          }}
        />
      ) : null}
    </div>
  );
}

/** Archiving it, or restoring it, with a reason for its history: one it must give for a
 * regulated record, or one whose pending signatures this lapses (ADR 0392). */
function ArchiveDialog({
  entity,
  isOpen,
  onClose,
}: {
  entity: Entity;
  isOpen: boolean;
  onClose: () => void;
}) {
  const [reason, setReason] = useState("");
  const [missing, setMissing] = useState(false);
  const { say } = useMessages();
  const client = useQueryClient();
  const change = useApiMutation(
    async ({ header, archived }: { header: IfMatch; archived: boolean }) =>
      unwrap(
        await iki.PATCH("/api/v1/entities/{ref}", {
          params: { path: { ref: entity.id }, header },
          body: { archived, reason: reason.trim() },
        }),
      ),
  );
  const close = () => {
    onClose();
    setReason("");
    setMissing(false);
    change.reset();
  };
  // From the revision it was opened at, which the person reviewed.
  const rev = useRevisioned(entity, { open: isOpen, error: change.error, refresh: ENTITIES });
  const archiving = !rev.read.archived;
  const problem = change.error && !isStale(change.error) ? problemOf(change.error) : undefined;
  const refused = fieldErrors(problem)["reason"];
  const pending = pendingSignatures(rev.read);
  const required = rev.read.can.archive_reason_required === true || refused !== undefined;
  const doing = archiving ? "archiving" : "restoring";
  const reasonError =
    refused ??
    (missing
      ? `Give a reason for ${doing} it.${pending.length ? " A pending signature will lapse." : ""}`
      : undefined);
  // Focus goes to the reason it needs, as a form's first problem takes it.
  const field = useRef<HTMLDivElement>(null);
  const [asked, setAsked] = useState(0);
  useEffect(() => {
    if (asked) field.current?.querySelector<HTMLElement>("textarea")?.focus();
  }, [asked]);
  useEffect(() => {
    if (refused) field.current?.querySelector<HTMLElement>("textarea")?.focus();
  }, [refused, problem]);
  return (
    <ConfirmDialog
      isOpen={isOpen}
      title={`${archiving ? "Archive" : "Restore"} ${entity.hrid}?`}
      confirmLabel={archiving ? "Archive" : "Restore"}
      confirmVariant={archiving ? "danger" : "primary"}
      busy={change.isPending || rev.rereading}
      problem={
        rev.changed
          ? changedProblem(
              "Someone changed it while this was open. The page now shows their change: check it, then try again.",
            )
          : problem && !refused
            ? problem
            : undefined
      }
      onCancel={close}
      onConfirm={() => {
        if (required && !reason.trim()) {
          setMissing(true);
          setAsked((n) => n + 1);
          return;
        }
        rev.submit((header) => {
          change.mutate(
            { header, archived: archiving },
            {
              onSuccess: (saved) => {
                client.setQueryData(entityQuery(saved.hrid).queryKey, saved);
                close();
                say(archiving ? `Archived ${saved.hrid}.` : `Restored ${saved.hrid}.`);
              },
            },
          );
        });
      }}
    >
      <p>
        {archiving
          ? "It stays in every project it’s in, with its values and history, but it can’t change and lists hide it. You can restore it later."
          : "It can change again, and lists show it again."}
      </p>
      {pending.length ? (
        <p>{lapseText(pending, archiving ? "Archiving it" : "Restoring it")}</p>
      ) : null}
      <div ref={field}>
        <TextField
          label="Reason"
          value={reason}
          onChange={(value) => {
            setReason(value);
            setMissing(false);
          }}
          error={reasonError}
          maxLength={2000}
          optional={!required}
          multiline
          help={
            rev.read.can.archive_reason_required && !pending.length
              ? `${archiving ? "Archiving" : "Restoring"} a regulated record needs a reason. It’s kept in its history.`
              : "Why, for the record. It’s kept in its history."
          }
        />
      </div>
    </ConfirmDialog>
  );
}
