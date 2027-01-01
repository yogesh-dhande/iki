/**
 * A notebook entry's own part of its page (ADR 0335): its document, written here by those
 * who can edit it and read by everyone else, then where it is in the notebook: its
 * project's notebook, the entry it's part of, its child entries, and the revision it was started from. An
 * experiment is a notebook entry, so its page has the same.
 */

import { ifMatch, unwrap, type Schemas } from "@ikisci/sdk";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { Link, useNavigate } from "@tanstack/react-router";
import {
  lazy,
  Suspense,
  useCallback,
  useId,
  useLayoutEffect,
  useMemo,
  useRef,
  useState,
} from "react";
import { Button as AriaButton, Menu, MenuItem, MenuTrigger, Popover } from "react-aria-components";

import { fieldErrors, iki, meQuery, membersQuery, problemOf, useApiMutation } from "../api";
import {
  changeReason,
  lapseText,
  MISSING_REASON,
  pendingSignatures,
  REASON_HELP,
} from "../change-reasons";
import {
  apiRef,
  ENTITIES,
  entityQuery,
  personName,
  stateFields,
  type Entity,
  type EntityType,
} from "../entities";
import { useReasonFocus } from "../forms";
import {
  childrenQuery,
  draftQuery,
  entryPickerQuery,
  entryTypes,
  protocolRunQuery,
  recentRevisionsQuery,
  stepOutcomes,
  templateEditionQuery,
  type Block,
  type NotebookChild,
  type ProtocolRun,
  type PickedEntry,
  type ServerBlock,
} from "../notebook";
import { useDraft } from "../notebook-draft";
import { retiredWhen } from "../notebook-library";
import { SearchPicker } from "../search-picker";
import {
  Badge,
  ConfirmDialog,
  Loading,
  ProblemAlert,
  SelectField,
  TextField,
  useMessages,
} from "../ui";
import { signaturesQuery } from "./entity-signatures";
import { EntryContext } from "./notebook-context";
import { NotebookDocument } from "./notebook-document";
import { NotebookEditor } from "./notebook-editor";
import { WithReferences } from "./notebook-mention";
import { useAmendable } from "./notebook-amendments";
import { StepWorkProvider } from "./notebook-bench";
import { MethodCard, outcomesOf, ProtocolRunPanel, StepActions } from "./notebook-run";
import { StartFromDialog } from "./notebook-start";

/** Starting an addendum (ADR 0361): loaded when someone starts one. */
const StartAddendumDialog = lazy(() => import("./notebook-addendum"));

/** Whether this person writes in the entry now: they edit it, and nothing stops it. */
export function writable(entity: Entity): boolean {
  return entity.can.edit && !entity.locked && !entity.archived && entity.owner_project !== null;
}

export default function NotebookEntryPanel({
  entity,
  type,
  types,
}: {
  entity: Entity;
  type: EntityType | undefined;
  types: EntityType[];
}) {
  const [starting, setStarting] = useState(false);
  const [amending, setAmending] = useState(false);
  // Where it is in the notebook shows once the document above it has, so its buttons
  // don't move down as someone presses them.
  const [shownFor, setShownFor] = useState<string | null>(null);
  const onShown = useCallback(() => {
    setShownFor(entity.id);
  }, [entity.id]);
  const actions = (
    <EntryActions
      entity={entity}
      onStart={() => {
        setStarting(true);
      }}
      onAmend={() => {
        setAmending(true);
      }}
    />
  );
  return (
    <>
      {writable(entity) ? (
        <WritableEntry
          key={entity.id}
          entity={entity}
          actions={actions}
          types={types}
          onShown={onShown}
        />
      ) : (
        <ReadOnlyEntry
          entity={entity}
          type={type}
          types={types}
          actions={actions}
          onShown={onShown}
          onAmend={() => {
            setAmending(true);
          }}
        />
      )}
      {shownFor === entity.id ? <InTheNotebook entity={entity} types={types} /> : null}
      {starting ? (
        <StartFromDialog
          source={{
            id: entity.id,
            hrid: entity.hrid,
            title: entity.title,
            revision: entity.revision,
            type: entity.type,
          }}
          project={entity.owner_project}
          types={types}
          onClose={() => {
            setStarting(false);
          }}
        />
      ) : null}
      {amending ? (
        <Suspense fallback={null}>
          <StartAddendumDialog
            entity={entity}
            onClose={() => {
              setAmending(false);
            }}
          />
        </Suspense>
      ) : null}
    </>
  );
}

function EntryActions({
  entity,
  onStart,
  onAmend,
}: {
  entity: Entity;
  onStart: () => void;
  onAmend: () => void;
}) {
  const navigate = useNavigate();
  const amend = useAmendable(entity) === true;
  return (
    <MenuTrigger>
      <AriaButton className="button button-icon" aria-label={`More for ${entity.hrid}’s entry`}>
        <svg viewBox="0 0 24 24" aria-hidden="true" focusable="false">
          <circle cx="5" cy="12" r="1.6" />
          <circle cx="12" cy="12" r="1.6" />
          <circle cx="19" cy="12" r="1.6" />
        </svg>
      </AriaButton>
      <Popover className="menu-popover" placement="bottom end">
        <Menu
          className="menu"
          aria-label={`More for ${entity.hrid}’s entry`}
          onAction={(key) => {
            if (key === "history")
              void navigate({ to: "/entities/$ref/history/", params: { ref: entity.hrid } });
            if (key === "start") onStart();
            if (key === "amend") onAmend();
          }}
        >
          <MenuItem id="history" className="menu-item">
            History and differences
          </MenuItem>
          {entity.owner_project ? (
            <MenuItem id="start" className="menu-item">
              Copy into a new entry…
            </MenuItem>
          ) : null}
          {amend ? (
            <MenuItem id="amend" className="menu-item">
              Amend with a signed addendum…
            </MenuItem>
          ) : null}
        </Menu>
      </Popover>
    </MenuTrigger>
  );
}

/** The protocol run an entry pins, if it was started from one, with the names of those
 * who recorded its outcomes and the outcomes by the step's block ID in the entry. Who is
 * found among the project's members and those who made its recent revisions, as recording
 * an outcome makes one.
 *
 * `known` once Iki has said whether there's a run (or couldn't): the entry is shown from
 * then on, so the run's card above its steps and the steps' outcomes come with them. Drawn
 * after, they'd move the steps down under a pointer about to press one, and a step's menu
 * open then would jump away from it. */
function useRun(
  entity: Entity,
  body: readonly (Block | ServerBlock)[] | undefined,
): { pinned: Pinned | undefined; known: boolean } {
  const fromProtocol = Array.isArray(entity.values["protocol_version"])
    ? (entity.values["protocol_version"] as unknown[]).length > 0
    : false;
  // The record's own steps start the read before the document being shown is in.
  const record = entity.values["body"] as ServerBlock[] | undefined;
  const steps = fromProtocol || [...(body ?? []), ...(record ?? [])].some((b) => b.kind === "step");
  const project = entity.owner_project?.id ?? "";
  const read = useQuery({ ...protocolRunQuery(entity.id), enabled: steps });
  const run = read.data;
  const revisions = useQuery({ ...recentRevisionsQuery(entity.id), enabled: steps }).data;
  const members = useQuery({ ...membersQuery(project), enabled: steps && Boolean(project) }).data;
  const me = useQuery(meQuery).data;
  // Drawn once known, it stays: a first step written later reads the run as it's shown.
  const known = useOnce(body !== undefined && (!steps || !read.isPending));
  if (!steps || !run || !body) return { pinned: undefined, known };
  const names = new Map<string, string>();
  for (const member of members ?? []) {
    if (member.user) names.set(member.user.id, personName(member.user));
  }
  for (const r of revisions?.items ?? []) if (r.user) names.set(r.user.id, personName(r.user));
  if (me) names.set(me.id, "you");
  // Paired by the step's block in the entry, as Iki links them.
  const paired = stepOutcomes(body, run.steps);
  const outcomes = outcomesOf({ ...run, steps: [...paired.values()] }, names);
  return { pinned: { run, names, outcomes }, known };
}

interface Pinned {
  run: ProtocolRun;
  names: Map<string, string>;
  outcomes: ReturnType<typeof outcomesOf>;
}

/** True from the first render `now` is, on. */
function useOnce(now: boolean): boolean {
  const [once, setOnce] = useState(now);
  if (now && !once) setOnce(true);
  return once || now;
}

/** Whether the entry says which method it followed: an experiment always does, and any
 * entry that says already. */
function showsMethod(entity: Entity): boolean {
  const values = entity.values as Record<string, unknown>;
  return (
    values["entry_kind"] === "experiment" ||
    Boolean(values["protocol_id"]) ||
    Boolean(values["no_established_method_reason"])
  );
}

function WritableEntry({
  entity,
  actions,
  types,
  onShown,
}: {
  entity: Entity;
  actions: React.ReactNode;
  types: EntityType[];
  /** Once its document, or why it can't be read, is shown. */
  onShown: () => void;
}) {
  const me = useQuery(meQuery).data;
  const client = useQueryClient();
  const { draft, controller } = useDraft(entity.id, me?.id ?? "", () => {
    // A new revision, or autosaves now waiting for one: what can be signed changed.
    void client.invalidateQueries({ queryKey: entityQuery(entity.hrid).queryKey });
    void client.invalidateQueries({
      queryKey: signaturesQuery(apiRef(entity), false).queryKey.slice(0, -1),
    });
  });
  const { pinned, known } = useRun(entity, draft.loaded ? draft.blocks : undefined);
  const fileContext = useMemo(
    () => ({ entry: entity.id, draft: true, project: entity.owner_project ?? undefined }),
    [entity.id, entity.owner_project],
  );
  const pending = useMemo(() => pendingSignatures(entity), [entity]);
  const shown = (draft.loaded && known) || Boolean(draft.loadProblem);
  useLayoutEffect(() => {
    if (shown) onShown();
  }, [shown, onShown]);
  if (draft.loadProblem) return <ProblemAlert problem={draft.loadProblem} />;
  if (!shown) return <Loading label="Loading the entry…" />;
  const writing = { draft, controller };
  const instruction = new Map(
    draft.blocks.flatMap((b) =>
      b.kind === "step" && b.block_id ? [[b.block_id, b.instruction] as const] : [],
    ),
  );
  const steps = new Map(
    (pinned?.run.steps ?? []).flatMap((s) =>
      s.entry_block_id && s.required ? [[s.entry_block_id, s] as const] : [],
    ),
  );
  return (
    <>
      {pinned?.run.protocol ? (
        <ProtocolRunPanel
          entity={entity}
          run={pinned.run}
          names={pinned.names}
          writing={writing}
          pending={pending}
        />
      ) : showsMethod(entity) ? (
        <MethodCard entity={entity} writing={writing} pending={pending} />
      ) : null}
      <StepWorkProvider
        entity={entity}
        types={types}
        steps={draft.blocks.some((b) => b.kind === "step")}
        controller={controller}
      >
        <NotebookEditor
          draft={draft}
          controller={controller}
          projectId={entity.owner_project?.id ?? ""}
          fileContext={fileContext}
          title={entity.title}
          actions={actions}
          types={types}
          pending={pending}
          {...(pinned ? { outcomes: pinned.outcomes } : {})}
          stepActions={(blockId) => {
            const step = steps.get(blockId);
            return step ? (
              <StepActions
                entryId={entity.id}
                step={step}
                instruction={instruction.get(blockId) ?? ""}
                draft={draft}
                controller={controller}
                pending={pending}
              />
            ) : null;
          }}
        />
      </StepWorkProvider>
    </>
  );
}

/** Whether its review released it: a state locking it is set by an approval, as QA's
 * release is, rather than by a witness or its author signing. */
function released(entity: Entity, type: EntityType | undefined): boolean {
  return stateFields(type).some(
    (f) =>
      entity.locked_by.includes(f.name) &&
      f.states.some(
        (s) =>
          s.name === entity.values[f.name] &&
          s.signatures.some((signature) => signature.meaning === "approval"),
      ),
  );
}

function ReadOnlyEntry({
  entity,
  type,
  types,
  actions,
  onShown,
  onAmend,
}: {
  entity: Entity;
  type: EntityType | undefined;
  types: EntityType[];
  actions: React.ReactNode;
  /** Once its document, or why it can't be read, is shown. */
  onShown: () => void;
  /** Starts an addendum, for a released entry this person can amend (ADR 0361). */
  onAmend: () => void;
}) {
  const id = useId();
  // Whether it can be amended is said with why it can't change, so it's worked out first.
  const amendable = useAmendable(entity);
  const amend = amendable === true;
  // Readers of its project read its latest draft; others see the revision they can open.
  const readsDraft = entity.owner_project !== null;
  const draft = useQuery({ ...draftQuery(entity.id), enabled: readsDraft, staleTime: 0 });
  const body = readsDraft ? draft.data?.body : (entity.values["body"] as ServerBlock[] | undefined);
  const { pinned, known } = useRun(entity, readsDraft && !draft.data ? undefined : (body ?? []));
  // One value while the page's reads refetch: what reads it draws again only when it changes.
  const context = useMemo(() => ({ entryId: entity.id, types }), [entity.id, types]);
  const shown =
    amendable !== undefined &&
    (Boolean(draft.error) || ((!readsDraft || draft.data !== undefined) && known));
  useLayoutEffect(() => {
    if (shown) onShown();
  }, [shown, onShown]);
  if (readsDraft && draft.error) return <ProblemAlert problem={problemOf(draft.error)} />;
  if (!shown) return <Loading label="Loading the entry…" />;
  const why = entity.archived
    ? "It’s archived, so it can’t change."
    : amend
      ? `It’s signed${released(entity, type) ? " and released" : ""}, so it can’t change. A correction is a signed addendum that amends it.`
      : entity.locked
        ? "It’s locked by its review state, so it can’t change."
        : entity.can.edit
          ? ""
          : "You can read it. Editors of its project write in it.";
  return (
    <EntryContext.Provider value={context}>
      {pinned?.run.protocol ? (
        <ProtocolRunPanel entity={entity} run={pinned.run} names={pinned.names} />
      ) : showsMethod(entity) ? (
        <MethodCard entity={entity} />
      ) : null}
      <section className="card notebook" aria-labelledby={`${id}-title`}>
        <div className="nb-bar">
          <h2 className="section-title" id={`${id}-title`}>
            <span className="visually-hidden">{entity.title}:</span> Entry
          </h2>
          <p className="nb-status">
            Revision {entity.revision}
            {draft.data?.pending
              ? ", with autosaved changes not in a revision yet: search finds them once they’re checkpointed"
              : ""}
          </p>
          <div className="nb-bar-actions">{actions}</div>
        </div>
        {why ? (
          <p className="nb-pending muted">
            {why}
            {amend ? (
              <>
                {" "}
                <button type="button" className="button button-quiet" onClick={onAmend}>
                  Amend with a signed addendum
                </button>
              </>
            ) : null}
          </p>
        ) : null}
        <WithReferences
          entryId={entity.id}
          document={readsDraft ? { draft: draft.data?.edit ?? 0 } : { revision: entity.revision }}
          body={body ?? []}
        >
          <StepWorkProvider
            entity={entity}
            types={types}
            steps={(body ?? []).some((b) => b.kind === "step")}
          >
            <NotebookDocument
              body={body ?? []}
              fileContext={{
                entry: entity.id,
                draft: readsDraft && !entity.locked,
                revision: entity.revision,
                project: entity.owner_project ?? undefined,
              }}
              {...(pinned ? { outcomes: pinned.outcomes } : {})}
              empty={
                type?.name === "iki/core.NotebookEntry"
                  ? "Nothing written yet."
                  : "Nothing written in it yet."
              }
            />
          </StepWorkProvider>
        </WithReferences>
      </section>
    </EntryContext.Provider>
  );
}

// --- Where it is in the notebook ---------------------------------------------------------

function InTheNotebook({ entity, types }: { entity: Entity; types: EntityType[] }) {
  const id = useId();
  const project = entity.owner_project;
  const parent = typeof entity.values["part_of"] === "string" ? entity.values["part_of"] : null;
  const origin = (
    entity.values["started_from"] as { entity_id: string; entity_revision: number }[] | undefined
  )?.[0];
  const refs = entity.refs as Record<string, { hrid: string; title: string } | undefined>;
  const parentRef = parent ? refs[parent] : undefined;
  const originRef = origin ? refs[origin.entity_id] : undefined;
  const template = (
    entity.values["started_from_template"] as Schemas["NotebookOriginPin"][] | undefined
  )?.[0];
  const templateRef = template ? refs[template.entity_id] : undefined;
  return (
    <section className="card nb-place" aria-labelledby={`${id}-title`}>
      <h2 className="section-title" id={`${id}-title`}>
        In the notebook
      </h2>
      <dl className="rail-facts">
        {/* Its folders are under its title, as any record's are (ADR 0337). */}
        <dt>Notebook</dt>
        <dd>
          {project ? (
            <Link to="/projects/$slug/notebook/" params={{ slug: project.slug }}>
              {project.name}’s notebook
            </Link>
          ) : (
            <span className="muted">In a project you can’t see</span>
          )}
        </dd>
        {parent ? (
          <>
            <dt>Part of</dt>
            <dd>
              <Link to="/entities/$ref/" params={{ ref: parentRef?.hrid ?? parent }}>
                {parentRef ? `${parentRef.hrid} · ${parentRef.title}` : "An entry you can’t open"}
              </Link>
            </dd>
          </>
        ) : null}
        {origin ? (
          <>
            <dt>Started from</dt>
            <dd>
              <Link
                to="/entities/$ref/revisions/$number/"
                params={{
                  ref: originRef?.hrid ?? origin.entity_id,
                  number: String(origin.entity_revision),
                }}
              >
                {originRef ? `${originRef.hrid} · ${originRef.title}` : "An entry"}, revision{" "}
                {origin.entity_revision}
              </Link>
            </dd>
          </>
        ) : null}
        {template ? (
          <>
            <dt>From the template</dt>
            <dd>
              {project ? (
                <TemplateOrigin edition={template} project={project} named={templateRef} />
              ) : (
                <>Notebook template, revision {template.entity_revision}</>
              )}
            </dd>
          </>
        ) : null}
      </dl>
      <ChildEntries entity={entity} types={types} />
    </section>
  );
}

/**
 * The template edition an entry started from, as its project's readers may read it: which
 * edition, at the revision approved. It keeps that edition (ADR 0335): a newer one being in
 * use only means new entries start from that one.
 */
function TemplateOrigin({
  edition,
  project,
  named,
}: {
  edition: Schemas["NotebookOriginPin"];
  project: { id: string; slug: string };
  /** The edition's record, when the reader can open it. */
  named: { hrid: string; title: string } | undefined;
}) {
  const exact = useQuery(templateEditionQuery(project.id, edition)).data;
  const title = exact?.title ?? named?.title ?? "Notebook template";
  const label = `${exact ? `edition ${String(exact.edition)}, ` : ""}revision ${String(edition.entity_revision)}`;
  const current = exact?.current;
  return (
    <>
      {named ? (
        <Link
          to="/entities/$ref/revisions/$number/"
          params={{ ref: named.hrid, number: String(edition.entity_revision) }}
        >
          {named.hrid} · {title}, {label}
        </Link>
      ) : (
        <>
          {title}, {label}
        </>
      )}
      {exact && current && current.id !== exact.id ? (
        <span className="cell-meta">
          Edition {current.edition} is in use now: new entries start from{" "}
          <Link
            to="/projects/$slug/notebook/templates/$ref/"
            params={{ slug: project.slug, ref: current.hrid }}
          >
            {current.hrid}
          </Link>
          . This entry keeps the edition it started from.
        </span>
      ) : exact?.retired_edition ? (
        <span className="cell-meta">
          No edition of it is in use now: edition {exact.retired_edition.edition} was retired.{" "}
          {retiredWhen(exact.retired_edition)} Reason: {exact.retired_edition.reason}
        </span>
      ) : exact && !current ? (
        <span className="cell-meta">No edition of it is in use now.</span>
      ) : null}
    </>
  );
}

/** The latest signature over its children: the revision of each it signed. */
function signedChildren(
  signatures: {
    status: string;
    signed_at: string;
    evidence: { name: string; entities: { hrid: string; revision: number }[] }[];
  }[],
) {
  const over = signatures
    .filter((s) => s.status === "carried" && s.evidence.some((e) => e.name === "notebook_children"))
    .sort((a, b) => b.signed_at.localeCompare(a.signed_at))[0];
  if (!over) return null;
  const records = over.evidence.find((e) => e.name === "notebook_children")?.entities ?? [];
  return { at: over.signed_at, revisions: new Map(records.map((r) => [r.hrid, r.revision])) };
}

function ChildEntries({ entity, types }: { entity: Entity; types: EntityType[] }) {
  const id = useId();
  const children = useQuery(childrenQuery(entity.id));
  const signatures = useQuery(signaturesQuery(apiRef(entity), false)).data?.signatures ?? [];
  const signed = signedChildren(signatures);
  const [adding, setAdding] = useState<"new" | "link" | null>(null);
  const project = entity.owner_project;
  // A child is in the parent's project: whoever writes there can add one.
  const canAdd = Boolean(project) && entity.can.edit && !entity.archived;
  const rows = children.data ?? [];
  const done = rows.filter((c) => c.signed).length;
  return (
    <div className="nb-children" aria-labelledby={`${id}-title`} role="group">
      <div className="section-head">
        <h3 className="section-title" id={`${id}-title`}>
          Child entries
        </h3>
        {rows.length ? (
          <p className="muted">
            {done} of {rows.length} signed. Each is signed on its own
            {signed ? "; the parent’s signature covers the revisions below" : ""}.
          </p>
        ) : null}
      </div>
      {children.error ? <ProblemAlert problem={problemOf(children.error)} /> : null}
      {children.isLoading ? <Loading label="Loading child entries…" /> : null}
      {rows.length ? (
        <ul className="rows" aria-label="Child entries">
          {rows.map((child) => (
            <ChildRow key={child.id} child={child} signedAt={signed?.revisions.get(child.hrid)} />
          ))}
        </ul>
      ) : children.data ? (
        <p className="muted">
          None. A piece of work with its own owner or sign-off is a child entry; anything else is a
          section of this one.
        </p>
      ) : null}
      {/* Its buttons wait for the list above them, so they don't move down as someone presses them. */}
      {canAdd && !children.isLoading ? (
        <div className="actions">
          <button
            type="button"
            className="button"
            onClick={() => {
              setAdding("new");
            }}
          >
            New child entry
          </button>
          <button
            type="button"
            className="button button-quiet"
            onClick={() => {
              setAdding("link");
            }}
          >
            Link an existing entry
          </button>
        </div>
      ) : null}
      {adding === "new" ? (
        <NewChildDialog
          parent={entity}
          types={types}
          onClose={() => {
            setAdding(null);
          }}
        />
      ) : null}
      {adding === "link" ? (
        <LinkChildDialog
          parent={entity}
          existing={new Set(rows.map((r) => r.id))}
          onClose={() => {
            setAdding(null);
          }}
        />
      ) : null}
    </div>
  );
}

function ChildRow({ child, signedAt }: { child: NotebookChild; signedAt: number | undefined }) {
  return (
    <li className="row">
      <div className="row-main">
        <span className="row-title">
          <Link to="/entities/$ref/" params={{ ref: child.hrid }}>
            {child.title}
          </Link>{" "}
          <code className="id-chip">{child.hrid}</code>
          {child.review_label ? (
            <>
              {" "}
              <Badge muted={!child.signed}>{child.review_label}</Badge>
            </>
          ) : null}
          {child.archived ? (
            <>
              {" "}
              <Badge muted>Archived</Badge>
            </>
          ) : null}
        </span>
        <span className="row-meta">
          {signedAt === undefined ? (
            `Revision ${String(child.revision)}`
          ) : signedAt === child.revision ? (
            <>
              Signed with the parent at{" "}
              <Link
                to="/entities/$ref/revisions/$number/"
                params={{ ref: child.hrid, number: String(signedAt) }}
              >
                revision {signedAt}
              </Link>
              , as it is now.
            </>
          ) : (
            <>
              Signed with the parent at{" "}
              <Link
                to="/entities/$ref/revisions/$number/"
                params={{ ref: child.hrid, number: String(signedAt) }}
              >
                revision {signedAt}
              </Link>
              ; it’s at revision {child.revision} now.{" "}
              <Link
                to="/entities/$ref/history/"
                params={{ ref: child.hrid }}
                search={{ from: signedAt, to: child.revision }}
              >
                What changed
              </Link>
            </>
          )}
        </span>
      </div>
    </li>
  );
}

function NewChildDialog({
  parent,
  types,
  onClose,
}: {
  parent: Entity;
  types: EntityType[];
  onClose: () => void;
}) {
  const [title, setTitle] = useState("");
  const kinds = entryTypes(types);
  const [kind, setKind] = useState(kinds[0]?.name ?? "iki/core.NotebookEntry");
  const navigate = useNavigate();
  const { say } = useMessages();
  const create = useApiMutation(async () =>
    unwrap(
      await iki.POST("/api/v1/entities", {
        body: {
          project: parent.owner_project?.id ?? "",
          type: kind,
          values: {
            title: title.trim(),
            part_of: parent.id,
          },
          reason: "",
        },
      }),
    ),
  );
  const problem = create.error ? problemOf(create.error) : undefined;
  return (
    <ConfirmDialog
      isOpen
      title={`New child entry of ${parent.hrid}`}
      confirmLabel="Create child entry"
      confirmVariant="primary"
      confirmDisabled={!title.trim()}
      busy={create.isPending}
      problem={problem}
      onCancel={onClose}
      onConfirm={() => {
        create.mutate(undefined, {
          onSuccess: (made) => {
            onClose();
            say(`Created ${made.hrid}, part of ${parent.hrid}.`);
            void navigate({ to: "/entities/$ref/", params: { ref: made.hrid } });
          },
        });
      }}
    >
      <p>
        It has its own owner, review and signatures, and is listed under {parent.hrid}. Signing{" "}
        {parent.hrid} covers the revision each child is at then.
      </p>
      <TextField label="Title" value={title} onChange={setTitle} maxLength={200} />
      {kinds.length > 1 ? (
        <SelectField
          label="Kind of entry"
          value={kind}
          onChange={setKind}
          options={kinds.map((t) => ({ value: t.name, label: t.label }))}
        />
      ) : null}
    </ConfirmDialog>
  );
}

/**
 * Making an entry already written part of this one, a change to that entry: it asks for a
 * reason when that entry needs one (ADR 0392), as to move a regulated entry from the entry
 * it's part of, or to lapse a signature given on its revision. What was chosen and typed
 * stays when Iki refuses it, and the entry is read again to say what it needs now.
 */
function LinkChildDialog({
  parent,
  existing,
  onClose,
}: {
  parent: Entity;
  existing: ReadonlySet<string>;
  onClose: () => void;
}) {
  const [chosen, setChosen] = useState<PickedEntry | null>(null);
  const [reason, setReason] = useState("");
  const [missing, setMissing] = useState(false);
  const child = useQuery({ ...entityQuery(chosen?.id ?? ""), enabled: Boolean(chosen) });
  const { say } = useMessages();
  const client = useQueryClient();
  const projectId = parent.owner_project?.id ?? "";
  const link = useApiMutation(async ({ entry, asks }: { entry: Entity; asks: boolean }) =>
    unwrap(
      await iki.PATCH("/api/v1/entities/{ref}", {
        params: { path: { ref: entry.id }, header: ifMatch(entry.revision) },
        body: { values: { part_of: parent.id }, reason: asks ? reason.trim() : "" },
      }),
    ),
  );
  const failed = link.error ?? child.error;
  const problem = failed ? problemOf(failed) : undefined;
  const refused = fieldErrors(link.error ? problem : undefined)["reason"];
  const entry = chosen ? child.data : undefined;
  const why = entry ? (changeReason(entry, ["part_of"]) ?? (refused ? "unknown" : null)) : null;
  const field = useRef<HTMLDivElement>(null);
  const ask = useReasonFocus(field, refused);
  return (
    <ConfirmDialog
      isOpen
      title={`Link an entry as part of ${parent.hrid}`}
      confirmLabel="Link as child entry"
      confirmVariant="primary"
      confirmDisabled={!entry}
      busy={link.isPending}
      problem={refused ? undefined : problem}
      onCancel={onClose}
      onConfirm={() => {
        if (!entry) return;
        if (why && !reason.trim()) {
          setMissing(true);
          ask();
          return;
        }
        link.mutate(
          { entry, asks: why !== null },
          {
            onSuccess: (saved) => {
              void client.invalidateQueries({ queryKey: ENTITIES });
              onClose();
              say(`${saved.hrid} is part of ${parent.hrid} now.`);
            },
            // Someone signed or changed it meanwhile: what it needs now, for the next try.
            onError: () => {
              void child.refetch();
            },
          },
        );
      }}
    >
      <p>
        The entry you choose keeps its own owner, review and signatures. It’s changed to say it’s
        part of {parent.hrid}, a revision of its own.
      </p>
      <SearchPicker
        label="Entry"
        help={`An entry in ${parent.owner_project?.name ?? "this project"}, by its ID or title.`}
        required
        value={chosen}
        onChange={(picked) => {
          setChosen(picked);
          setMissing(false);
          link.reset();
        }}
        find={{
          query: (typed) =>
            entryPickerQuery(
              projectId,
              typed,
              (r) =>
                r.id !== parent.id && !existing.has(r.id) && !r.locked && r.part_of !== parent.id,
            ),
        }}
        textOf={(p) => `${p.row.hrid} · ${p.row.title}`}
        render={renderPick}
        emptyText={(typed) => (typed ? `No entry matches “${typed}”.` : "No other entries yet.")}
      />
      {entry && why === "lapse" ? (
        <p>{lapseText(pendingSignatures(entry), `Linking ${entry.hrid}`)}</p>
      ) : null}
      {why ? (
        <div ref={field}>
          <TextField
            label="Reason"
            value={reason}
            onChange={(value) => {
              setReason(value);
              setMissing(false);
            }}
            error={missing ? MISSING_REASON[why] : refused}
            help={REASON_HELP[why]}
            maxLength={2000}
            multiline
          />
        </div>
      ) : null}
    </ConfirmDialog>
  );
}

function renderPick(p: PickedEntry) {
  return (
    <span>
      {p.row.title} <span className="muted">{p.row.hrid}</span>
      {p.row.part_of ? <span className="muted"> · part of another entry</span> : null}
      <span className="muted"> · {personName(p.row.created_by)}</span>
    </span>
  );
}
