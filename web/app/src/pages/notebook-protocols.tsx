/**
 * The project's protocols (ADR 0335, 62u): methods kept as versions, each written, signed
 * and published before entries run it. In a research project its author signs and
 * publishes it alone; under Regulated QC an independent approver signs it first, and a
 * Protocol publisher publishes it. A published version takes effect on its date, and
 * entries started from the protocol run the version in effect then. A protocol can be
 * shared with chosen projects or every project, which run it as published.
 */

import { ifMatch, unwrap } from "@ikisci/sdk";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { Link, useNavigate, useParams } from "@tanstack/react-router";
import { useId, useState } from "react";

import { fieldErrors, iki, problemOf, projectsQuery, useApiMutation, type Project } from "../api";
import { formatDate } from "../entities";
import { useDialogReason } from "../forms";
import { usePageTitle } from "../layout";
import { NOTEBOOK, today } from "../notebook";
import {
  inEffect,
  PRIVATE,
  PROTOCOL_VERSION,
  protocolQuery,
  protocolsQuery,
  protocolVersionQuery,
  protocolVersionsQuery,
  sharingText,
  versionStatus,
  type Protocol,
  type ProtocolVersion,
  type ProtocolVersionRow,
  type Sharing,
} from "../notebook-library";
import { useProject } from "../project";
import { reviewChoiceQuery } from "../starters";
import {
  Badge,
  Button,
  CheckboxField,
  ConfirmDialog,
  Loading,
  ProblemAlert,
  TextField,
  useMessages,
} from "../ui";
import { NotebookDocument } from "./notebook-document";
import { SharingField } from "./notebook-method";
import { NotebookNav } from "./notebook-nav";
import { ProtocolStartDialog } from "./notebook-start";

type ProtocolBody = ProtocolVersion["body"];

/** A protocol version's review state, as its procedure names it. */
const REVIEW_LABEL: Record<string, string> = {
  recorded: "Draft",
  signed: "Signed by author",
  submitted: "Submitted for approval",
  approved: "Approved",
};

export function reviewLabel(review: string): string {
  return REVIEW_LABEL[review] ?? review.replaceAll("_", " ");
}

function useProjectNames(): Map<string, string> {
  const projects = useQuery(projectsQuery).data ?? [];
  return new Map(projects.map((p) => [p.id, p.name]));
}

// --- The library ------------------------------------------------------------------------------

export function ProtocolLibrary() {
  const project = useProject();
  usePageTitle(`Protocols · ${project.name}`);
  const id = useId();
  const writes = project.can.edit && !project.archived;
  const protocols = useQuery(protocolsQuery(project.id));
  const names = useProjectNames();
  const chosen = useApprovalChosen(project, writes);
  // The list waits for whether protocols can be written here, so its note doesn't move it.
  const reading = protocols.isPending || (writes && chosen === undefined);
  const [creating, setCreating] = useState(false);
  const rows = reading ? [] : (protocols.data ?? []).filter((p) => !p.archived_at);
  const own = rows.filter((p) => p.owner_project === project.id);
  const shared = rows.filter((p) => p.owner_project !== project.id);
  return (
    <div className="nb-page">
      <NotebookNav slug={project.slug} current="protocols" />
      <section className="nb-list" aria-labelledby={`${id}-title`}>
        <div className="nb-list-head">
          <div>
            <h2 className="nb-list-title" id={`${id}-title`}>
              Protocols
            </h2>
            <p className="muted">
              Methods entries run step by step, each version signed and published before it’s used.
            </p>
          </div>
          {writes ? (
            <div className="actions nb-list-actions">
              <Button
                variant="primary"
                disabled={chosen === false}
                onClick={() => {
                  setCreating(true);
                }}
              >
                New protocol
              </Button>
            </div>
          ) : null}
        </div>
        {protocols.error ? <ProblemAlert problem={problemOf(protocols.error)} /> : null}
        {reading && !protocols.error ? <Loading label="Loading protocols…" /> : null}
        {!reading && chosen === false ? <ApprovalNotChosen project={project} /> : null}
        {!reading && protocols.isSuccess && !rows.length ? (
          <div className="nb-empty-list">
            <p>No protocols yet.</p>
            {writes && chosen ? (
              <p className="muted">
                Write one here, or ask a project that keeps one to share it with {project.name}.
              </p>
            ) : null}
          </div>
        ) : null}
        {own.length ? (
          <ProtocolTable
            caption={`${project.name}’s protocols`}
            rows={own}
            slug={project.slug}
            from={() => "This project"}
          />
        ) : null}
        {shared.length ? (
          <ProtocolTable
            caption="Shared with this project"
            rows={shared}
            slug={project.slug}
            from={(p) => names.get(p.owner_project) ?? "Another project"}
          />
        ) : null}
      </section>
      {creating ? (
        <NewProtocolDialog
          project={project}
          onClose={() => {
            setCreating(false);
          }}
        />
      ) : null}
    </div>
  );
}

function ProtocolTable({
  caption,
  rows,
  slug,
  from,
}: {
  caption: string;
  rows: readonly Protocol[];
  slug: string;
  from: (p: Protocol) => string;
}) {
  return (
    <div className="list-table-box">
      <table className="list-table nb-table">
        <caption className="nb-table-caption">{caption}</caption>
        <thead>
          <tr>
            <th scope="col" className="list-fill">
              Protocol
            </th>
            <th scope="col">Kept by</th>
          </tr>
        </thead>
        <tbody>
          {rows.map((row) => (
            <tr key={row.id}>
              <td className="list-fill">
                <Link
                  to="/projects/$slug/notebook/protocols/$ref/"
                  params={{ slug, ref: row.hrid }}
                  className="nb-row-title"
                >
                  {row.title}
                </Link>
                <span className="cell-meta">
                  <span className="grid-id">{row.hrid}</span>
                </span>
              </td>
              <td data-label="Kept by">{from(row)}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

/** The fields the new protocol dialog shows its errors beside, as the API points at them. */
const FIRST_VERSION_FIELDS = new Set([
  "title",
  "values/title",
  "first_version/version",
  "values/version",
]);

/**
 * Before anyone writes a protocol: whether the project has chosen how its versions are
 * approved (ADR 0302). Without a choice, or the deployment's default, Iki refuses a new
 * version, so the page says so first, with where its Admins choose, as a service's intake
 * does for what it can't take yet (ADR 0305).
 */
function ApprovalNotChosen({ project }: { project: Project }) {
  return (
    <div className="alert alert-warning" role="note">
      <p>
        No one has chosen how {project.name}’s protocols are approved, so a protocol can’t be
        written here yet.{" "}
        {project.can.manage && !project.archived ? (
          <Link to="/projects/$slug/settings/starters/" params={{ slug: project.slug }}>
            Choose how protocols are approved
          </Link>
        ) : (
          "A project Admin chooses it in Project settings → Starters, under Notebook protocol approval."
        )}
      </p>
    </div>
  );
}

/** Whether the project can make protocol versions, for someone who could: undefined while
 * it's being read, or not asked. If it can't be read, Iki says why when they try. */
function useApprovalChosen(project: Project, enabled: boolean): boolean | undefined {
  const choice = useQuery({ ...reviewChoiceQuery(PROTOCOL_VERSION, project.id), enabled });
  if (!enabled || choice.isPending) return undefined;
  return choice.data !== null;
}

function NewProtocolDialog({ project, onClose }: { project: Project; onClose: () => void }) {
  const navigate = useNavigate();
  const { say } = useMessages();
  const client = useQueryClient();
  const [title, setTitle] = useState("");
  const [version, setVersion] = useState("1");
  const [effective, setEffective] = useState(today());
  const id = useId();
  // The protocol and its first version are made together: if either is refused, neither is.
  const create = useApiMutation(async () =>
    unwrap(
      await iki.POST("/api/v1/notebook-protocols", {
        body: {
          project: project.id,
          title: title.trim(),
          sharing: PRIVATE,
          first_version: { version: version.trim(), effective_from: effective, body: [] },
        },
      }),
    ),
  );
  const problem = create.error ? problemOf(create.error) : undefined;
  const errors = fieldErrors(problem);
  const titleError = errors["title"] ?? errors["values/title"];
  const versionError = errors["first_version/version"] ?? errors["values/version"];
  // Anything the fields don't say, the dialog does.
  const unsaid = Object.keys(errors).some((key) => !FIRST_VERSION_FIELDS.has(key));
  return (
    <ConfirmDialog
      isOpen
      title="New protocol"
      confirmLabel="Create and write the method"
      confirmVariant="primary"
      confirmDisabled={!title.trim() || !version.trim() || !effective}
      busy={create.isPending}
      problem={problem && (unsaid || (!titleError && !versionError)) ? problem : undefined}
      onCancel={onClose}
      onConfirm={() => {
        create.mutate(undefined, {
          onSuccess: ({ protocol, first_version: first }) => {
            onClose();
            void client.invalidateQueries({ queryKey: [...NOTEBOOK, "library"] });
            say(`Created ${protocol.hrid}. Write version ${first.version}’s method, then sign it.`);
            void navigate({ to: "/entities/$ref/", params: { ref: first.hrid } });
          },
        });
      }}
    >
      <p>
        You write its first version’s method next. It’s used once it’s signed and published, from
        the date it takes effect.
      </p>
      <TextField
        label="Title"
        value={title}
        onChange={setTitle}
        maxLength={200}
        error={titleError}
        help="What the method does, such as “HEK293 transient transfection”."
      />
      <TextField
        label="Version"
        value={version}
        onChange={setVersion}
        maxLength={100}
        error={versionError}
        help="How your lab names versions, such as 1, 1.0 or A."
      />
      <div className="field">
        <label htmlFor={`${id}-effective`}>Takes effect on</label>
        <input
          id={`${id}-effective`}
          type="date"
          value={effective}
          required
          onChange={(event) => {
            setEffective(event.target.value);
          }}
        />
      </div>
    </ConfirmDialog>
  );
}

// --- One protocol -------------------------------------------------------------------------------

export function ProtocolPage() {
  const project = useProject();
  const { ref } = useParams({ from: "/projects/$slug/notebook/protocols/$ref" });
  const read = useQuery(protocolQuery(ref, project.id));
  usePageTitle(read.data ? `${read.data.title} · Protocols` : "Protocol");
  return (
    <div className="nb-page">
      <NotebookNav slug={project.slug} current="protocols" />
      {read.error ? <ProblemAlert problem={problemOf(read.error)} /> : null}
      {read.data ? <ProtocolDetail project={project} protocol={read.data} /> : null}
      {read.isPending ? <Loading label="Loading the protocol…" /> : null}
    </div>
  );
}

function ProtocolDetail({ project, protocol }: { project: Project; protocol: Protocol }) {
  const id = useId();
  const own = protocol.owner_project === project.id;
  const writes = project.can.edit && !project.archived;
  const keeps = own && writes;
  const names = useProjectNames();
  const versions = useQuery(protocolVersionsQuery(protocol.id, project.id));
  const chosen = useApprovalChosen(project, keeps);
  // The versions wait for whether new ones can be made, so its note doesn't move them.
  const listed = keeps && chosen === undefined ? undefined : versions.data;
  const current = listed ? inEffect(listed) : undefined;
  const [dialog, setDialog] = useState<"rename" | "share" | "version" | "run" | null>(null);
  const close = () => {
    setDialog(null);
  };
  const todayIs = today();
  return (
    <section className="card nb-library-item" aria-labelledby={`${id}-title`}>
      <div className="section-head">
        <div>
          <h2 className="nb-list-title" id={`${id}-title`}>
            {protocol.title}
          </h2>
          <p className="muted">
            <span className="grid-id">{protocol.hrid}</span> ·{" "}
            {own
              ? sharingText(protocol.sharing, names)
              : `Shared by ${names.get(protocol.owner_project) ?? "another project"}`}
          </p>
        </div>
        <div className="actions">
          {writes && current ? (
            <Button
              variant="primary"
              onClick={() => {
                setDialog("run");
              }}
            >
              Run this protocol
            </Button>
          ) : null}
          {keeps ? (
            <>
              <Button
                disabled={chosen === false}
                onClick={() => {
                  setDialog("version");
                }}
              >
                New version
              </Button>
              <Button
                variant="quiet"
                onClick={() => {
                  setDialog("share");
                }}
              >
                Sharing
              </Button>
              <Button
                variant="quiet"
                onClick={() => {
                  setDialog("rename");
                }}
              >
                Rename
              </Button>
            </>
          ) : null}
        </div>
      </div>
      {listed && keeps && chosen === false ? <ApprovalNotChosen project={project} /> : null}
      {listed && !current ? (
        <p className="alert alert-info" role="note">
          No version is in effect today, so entries can’t run it yet. A version is in effect once
          it’s signed, published and its date has come.
        </p>
      ) : null}
      <h3 className="section-title">{own ? "Versions" : "Version in effect"}</h3>
      {versions.error ? <ProblemAlert problem={problemOf(versions.error)} /> : null}
      {!listed && !versions.error ? <Loading label="Loading versions…" /> : null}
      {listed?.length ? (
        <div className="list-table-box">
          <table className="list-table nb-table" aria-label={`Versions of ${protocol.title}`}>
            <thead>
              <tr>
                <th scope="col" className="list-fill">
                  Version
                </th>
                <th scope="col">Takes effect</th>
                <th scope="col">Review</th>
                <th scope="col">Status</th>
              </tr>
            </thead>
            <tbody>
              {listed.map((v) => (
                <tr key={v.id}>
                  <td className="list-fill">
                    {own ? (
                      <Link to="/entities/$ref/" params={{ ref: v.hrid }} className="nb-row-title">
                        Version {v.version}
                      </Link>
                    ) : (
                      <span className="nb-row-title">Version {v.version}</span>
                    )}
                    <span className="cell-meta">
                      <span className="grid-id">{v.hrid}</span>
                    </span>
                  </td>
                  <td data-label="Takes effect">{formatDate(v.effective_from)}</td>
                  <td data-label="Review">{reviewLabel(v.review)}</td>
                  <td data-label="Status">
                    <Badge muted={!v.startable}>{versionStatus(v, todayIs)}</Badge>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      ) : listed ? (
        <p className="muted">No versions yet.</p>
      ) : null}
      {current && !own ? <SharedMethod projectId={project.id} version={current} /> : null}
      {dialog === "run" ? (
        <ProtocolStartDialog project={project} protocol={protocol} onClose={close} />
      ) : null}
      {dialog === "rename" ? <RenameDialog protocol={protocol} onClose={close} /> : null}
      {dialog === "share" ? (
        <ShareDialog
          protocol={protocol}
          projectId={project.id}
          allowed={project.allow_sharing}
          onClose={close}
        />
      ) : null}
      {dialog === "version" ? (
        <NewVersionDialog protocol={protocol} versions={versions.data ?? []} onClose={close} />
      ) : null}
    </section>
  );
}

function SharedMethod({ projectId, version }: { projectId: string; version: ProtocolVersionRow }) {
  const method = useQuery(protocolVersionQuery(version.id, projectId));
  return (
    <div className="nb-library-method">
      <h3 className="section-title">Method</h3>
      {method.data ? (
        <NotebookDocument body={method.data.body} />
      ) : method.error ? (
        <ProblemAlert problem={problemOf(method.error)} />
      ) : (
        <Loading label="Reading the method…" />
      )}
    </div>
  );
}

function usePatchProtocol(protocol: Protocol) {
  const client = useQueryClient();
  return useApiMutation(async (body: { title?: string; sharing?: Sharing; reason?: string }) => {
    const saved = unwrap(
      await iki.PATCH("/api/v1/notebook-protocols/{ref}", {
        params: { path: { ref: protocol.id }, header: ifMatch(protocol.revision) },
        body,
      }),
    );
    await client.invalidateQueries({ queryKey: [...NOTEBOOK, "library"] });
    return saved;
  });
}

function RenameDialog({ protocol, onClose }: { protocol: Protocol; onClose: () => void }) {
  const [title, setTitle] = useState(protocol.title);
  const save = usePatchProtocol(protocol);
  const { say } = useMessages();
  // In a regulated project, renaming it corrects its saved title (ADR 0392).
  const corrects = protocol.correction_reason_required;
  const reason = useDialogReason(save.error, corrects, corrects);
  return (
    <ConfirmDialog
      isOpen
      title="Rename the protocol"
      confirmLabel="Save"
      confirmVariant="primary"
      confirmDisabled={!title.trim() || title.trim() === protocol.title}
      busy={save.isPending}
      problem={reason.problem}
      onCancel={onClose}
      onConfirm={() => {
        if (!reason.ready()) return;
        save.mutate(
          { title: title.trim(), ...reason.body },
          {
            onSuccess: () => {
              onClose();
              say("Renamed the protocol.");
            },
          },
        );
      }}
    >
      <TextField label="Title" value={title} onChange={setTitle} maxLength={200} />
      {reason.field}
    </ConfirmDialog>
  );
}

function ShareDialog({
  protocol,
  projectId,
  allowed,
  onClose,
}: {
  protocol: Protocol;
  projectId: string;
  allowed: boolean;
  onClose: () => void;
}) {
  const [sharing, setSharing] = useState<Sharing>(protocol.sharing ?? PRIVATE);
  const save = usePatchProtocol(protocol);
  const { say } = useMessages();
  const corrects = protocol.correction_reason_required;
  const reason = useDialogReason(save.error, corrects, corrects);
  return (
    <ConfirmDialog
      isOpen
      title={`Share “${protocol.title}”`}
      confirmLabel="Save sharing"
      confirmVariant="primary"
      confirmDisabled={!allowed || (sharing.scope === "projects" && !sharing.projects?.length)}
      busy={save.isPending}
      problem={reason.problem}
      onCancel={onClose}
      onConfirm={() => {
        if (!reason.ready()) return;
        save.mutate(
          { sharing, ...reason.body },
          {
            onSuccess: () => {
              onClose();
              say("Saved who can use the protocol.");
            },
          },
        );
      }}
    >
      <p>
        Projects it’s shared with run its version in effect, as published. Only this project writes
        and publishes its versions.
      </p>
      <SharingField
        value={sharing}
        onChange={setSharing}
        projectId={projectId}
        allowed={allowed}
        what="protocol"
      />
      {reason.field}
    </ConfirmDialog>
  );
}

function NewVersionDialog({
  protocol,
  versions,
  onClose,
}: {
  protocol: Protocol;
  versions: readonly ProtocolVersionRow[];
  onClose: () => void;
}) {
  const id = useId();
  const navigate = useNavigate();
  const { say } = useMessages();
  const client = useQueryClient();
  const latest = versions[0];
  const [version, setVersion] = useState(nextLabel(latest?.version));
  const [effective, setEffective] = useState(today());
  const [copy, setCopy] = useState(Boolean(latest));
  const create = useApiMutation(async () => {
    let body: ProtocolBody = [];
    if (copy && latest) {
      const from = unwrap(
        await iki.GET("/api/v1/notebook-protocol-versions/{ref}", {
          params: { path: { ref: latest.id } },
        }),
      );
      // Fresh blocks: a new version's steps are its own.
      body = from.body.map((b) => ({ ...b, block_id: null }));
    }
    return unwrap(
      await iki.POST("/api/v1/notebook-protocols/{ref}/versions", {
        params: { path: { ref: protocol.id } },
        body: { version: version.trim(), effective_from: effective, body },
      }),
    );
  });
  const problem = create.error ? problemOf(create.error) : undefined;
  const errors = fieldErrors(problem);
  return (
    <ConfirmDialog
      isOpen
      title={`New version of “${protocol.title}”`}
      confirmLabel="Create and write the method"
      confirmVariant="primary"
      confirmDisabled={!version.trim() || !effective}
      busy={create.isPending}
      problem={problem && !Object.keys(errors).length ? problem : undefined}
      onCancel={onClose}
      onConfirm={() => {
        create.mutate(undefined, {
          onSuccess: (made) => {
            onClose();
            void client.invalidateQueries({ queryKey: [...NOTEBOOK, "library"] });
            say(`Created version ${version.trim()}.`);
            void navigate({ to: "/entities/$ref/", params: { ref: made.hrid } });
          },
        });
      }}
    >
      <p>
        Entries keep the version they started from. This one is used from its date, once it’s signed
        and published, and must take effect after the versions before it.
      </p>
      <TextField
        label="Version"
        value={version}
        onChange={setVersion}
        maxLength={100}
        error={errors["version"]}
      />
      <div className="field">
        <label htmlFor={`${id}-effective`}>Takes effect on</label>
        <input
          id={`${id}-effective`}
          type="date"
          value={effective}
          required
          onChange={(event) => {
            setEffective(event.target.value);
          }}
        />
      </div>
      {latest ? (
        <CheckboxField
          label={`Start from version ${latest.version}’s method`}
          checked={copy}
          onChange={setCopy}
        />
      ) : null}
    </ConfirmDialog>
  );
}

/** "2" after "1", "1.1" after "1.0": a guess at the next label, for the person to change. */
export function nextLabel(previous: string | undefined): string {
  if (!previous) return "1";
  const match = /^(.*?)(\d+)$/.exec(previous);
  if (!match) return "";
  return `${match[1] ?? ""}${String(Number(match[2]) + 1)}`;
}
