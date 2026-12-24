/**
 * A project's instrument collection rules (row 62ak), under its Files tab, for its Admins:
 * each rule collects the files an instrument writes to a folder on its PC. The list says
 * whether each one's collector reports in; a rule's page has its approval, Dry run, Start
 * and Stop, what its dry run found, what it collected (with the files no record or run
 * matched, to link by hand), what changed at the source after it was collected, and its
 * editions. Its editor is collection-rule-form.tsx.
 */

import { unwrap } from "@ikisci/sdk";
import { useInfiniteQuery, useQuery, type QueryClient } from "@tanstack/react-query";
import { Link, useNavigate, useParams, useSearch } from "@tanstack/react-router";
import { useId, useState, type ReactNode } from "react";

import { iki, problemOf, useApiMutation } from "../api";
import { formatSize, typeLabel, typesQuery } from "../entities";
import {
  approvalText,
  cannot,
  collectedQuery,
  dryRunning,
  dryRunQuery,
  editionsQuery,
  effectiveText,
  flagsQuery,
  linkChoicesQuery,
  ruleQuery,
  rulesQuery,
  shortSum,
  sourceText,
  STATUS_DETAIL,
  whenText,
  type CollectedFile,
  type CollectionRule,
  type RuleChange,
  type RuleConfig,
  type RuleStatus,
} from "../instrument-collection";
import { useDialogReason } from "../forms";
import { usePageTitle } from "../layout";
import { searchable, mentionSearchQuery, type Choice } from "../notebook-references";
import { projectPageQuery, useProject } from "../project";
import { SearchPicker } from "../search-picker";
import { COLLECTION_RULE_STATUS } from "../status-words";
import {
  Button,
  CheckboxField,
  ConfirmDialog,
  Loading,
  ProblemAlert,
  RelativeTime,
  useMessages,
} from "../ui";
import { ChoiceText } from "./notebook-mention";

import { OnlyAdmins } from "./collection-rule-form";

export { EditCollectionRule, NewCollectionRule } from "./collection-rule-form";

const TONE: Record<RuleStatus, string> = {
  starting: "badge badge-busy",
  online: "badge badge-good",
  unresponsive: "badge badge-bad",
  folder_not_found: "badge badge-bad",
  stopped: "badge badge-muted",
  paused: "badge badge-bad",
};

export function RuleStatusBadge({ status }: { status: RuleStatus }) {
  return <span className={TONE[status]}>{COLLECTION_RULE_STATUS[status]}</span>;
}

/** The project its Admin opened, or none for anyone else: the page says it isn't found. */
async function managed(queryClient: QueryClient, slug: string): Promise<string | undefined> {
  const page = await queryClient.query(projectPageQuery(slug));
  return page.project.can.manage ? page.project.id : undefined;
}

/** Read before the list is shown, so nothing moves once it's drawn. */
export async function loadRules(queryClient: QueryClient, slug: string): Promise<void> {
  const projectId = await managed(queryClient, slug);
  if (projectId) await queryClient.query(rulesQuery(projectId)).catch(() => undefined);
}

/** Read before a rule's page is shown: the rule and each section's first page. */
export async function loadRule(
  queryClient: QueryClient,
  slug: string,
  ruleId: string,
  search: { show?: "unmatched"; acquisition?: string },
): Promise<void> {
  const projectId = await managed(queryClient, slug);
  if (!projectId) return;
  const filter = { unmatched: search.show === "unmatched", acquisition: search.acquisition };
  const rule = await queryClient.query(ruleQuery(projectId, ruleId)).catch(() => undefined);
  if (!rule) return;
  await Promise.all([
    queryClient.infiniteQuery(dryRunQuery(projectId, ruleId, dryRunning(rule))),
    queryClient.infiniteQuery(collectedQuery(projectId, ruleId, filter)),
    queryClient.infiniteQuery(flagsQuery(projectId, ruleId)),
    queryClient.infiniteQuery(editionsQuery(projectId, ruleId)),
  ]).catch(() => undefined);
}

// --- The list -----------------------------------------------------------------------

export function CollectionRules() {
  const project = useProject();
  usePageTitle(`Collection rules · ${project.name}`);
  if (!project.can.manage) return <OnlyAdmins />;
  return <RulesList projectId={project.id} slug={project.slug} archived={project.archived} />;
}

function RulesList({
  projectId,
  slug,
  archived,
}: {
  projectId: string;
  slug: string;
  archived: boolean;
}) {
  const rules = useQuery(rulesQuery(projectId));
  return (
    <section className="card card-wide" aria-labelledby="collection-rules">
      <div className="section-header">
        <h2 className="section-title" id="collection-rules">
          Collection rules
        </h2>
        {archived ? null : (
          <Link
            to="/projects/$slug/files/collection/new/"
            params={{ slug }}
            className="button button-primary"
          >
            New rule
          </Link>
        )}
      </div>
      <p className="muted">
        Each rule collects the files an instrument writes to a folder on its PC, as they’re
        finished, with the time the PC gave them and their checksum. A Compute admin approves each
        new source before it collects. The files stay where the instrument wrote them.
      </p>
      {rules.isPending ? (
        <Loading label="Loading collection rules…" />
      ) : rules.isError ? (
        <ProblemAlert problem={problemOf(rules.error)} />
      ) : rules.data.length ? (
        <div className="table-scroll">
          <table className="table">
            <thead>
              <tr>
                <th scope="col">Instrument</th>
                <th scope="col">Collector</th>
                <th scope="col">Edition</th>
                <th scope="col">Collects files</th>
                <th scope="col">Status</th>
                <th scope="col">Last heartbeat</th>
                <th scope="col">Last collected</th>
                <th scope="col">Waiting</th>
                <th scope="col">Latest error</th>
              </tr>
            </thead>
            <tbody>
              {rules.data.map((rule) => (
                <tr key={rule.id}>
                  <th scope="row">
                    <Link
                      to="/projects/$slug/files/collection/$ruleId/"
                      params={{ slug, ruleId: rule.id }}
                    >
                      {rule.config.instrument}
                    </Link>
                    <span className="cell-meta">
                      <code>{rule.config.folder}</code>
                    </span>
                  </th>
                  <td>{sourceText(rule)}</td>
                  <td>
                    {rule.version}
                    {rule.approved_at ? null : (
                      <span className="cell-meta">Waiting for approval</span>
                    )}
                  </td>
                  <td>{effectiveText(rule)}</td>
                  <td>
                    <RuleStatusBadge status={rule.status} />
                  </td>
                  <td>
                    {rule.heartbeat_at ? <RelativeTime value={rule.heartbeat_at} /> : "Never"}
                  </td>
                  <td>
                    {rule.last_collection_at ? (
                      <RelativeTime value={rule.last_collection_at} />
                    ) : (
                      "Never"
                    )}
                  </td>
                  <td>{rule.started_at ? filesText(rule.backlog) : "—"}</td>
                  <td>{rule.error || "None"}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      ) : (
        <p className="muted">
          No rules yet. Make one for each instrument whose files this project keeps.
        </p>
      )}
    </section>
  );
}

function filesText(count: number): string {
  return count === 1 ? "1 file" : `${count.toLocaleString()} files`;
}

// --- One rule -----------------------------------------------------------------------

export function CollectionRulePage() {
  const project = useProject();
  const { ruleId } = useParams({ from: "/projects/$slug/files/collection/$ruleId" });
  const rule = useQuery(ruleQuery(project.id, ruleId));
  usePageTitle(
    rule.data
      ? `${rule.data.config.instrument} · Collection rules · ${project.name}`
      : `Collection rule · ${project.name}`,
  );
  if (!project.can.manage) return <OnlyAdmins />;
  if (rule.isPending) return <Loading label="Loading the rule…" />;
  if (rule.isError) {
    return <ProblemAlert problem={problemOf(rule.error)} />;
  }
  return <RulePage rule={rule.data} projectId={project.id} slug={project.slug} />;
}

function RulePage({
  rule,
  projectId,
  slug,
}: {
  rule: CollectionRule;
  projectId: string;
  slug: string;
}) {
  return (
    <div className="stack">
      <p>
        <Link to="/projects/$slug/files/collection/" params={{ slug }}>
          All collection rules
        </Link>
      </p>
      <RuleSummary rule={rule} projectId={projectId} slug={slug} />
      <DryRunCard rule={rule} projectId={projectId} />
      <CollectedCard rule={rule} projectId={projectId} slug={slug} />
      <FlagsCard rule={rule} projectId={projectId} />
      <EditionsCard rule={rule} projectId={projectId} />
    </div>
  );
}

const CONTROLS: Record<
  Exclude<RuleChange, "approve">,
  { label: string; busy: string; done: (instrument: string) => string }
> = {
  preview: {
    label: "Dry run",
    busy: "Asking…",
    done: (name) =>
      `Asked the collector for ${name} for a dry run. What it finds shows here in a moment.`,
  },
  start: {
    label: "Start",
    busy: "Starting…",
    done: (name) => `Started collecting for ${name}.`,
  },
  stop: {
    label: "Stop",
    busy: "Stopping…",
    done: (name) => `Stopped collecting for ${name}. What it collected stays.`,
  },
};

function RuleSummary({
  rule,
  projectId,
  slug,
}: {
  rule: CollectionRule;
  projectId: string;
  slug: string;
}) {
  const { say } = useMessages();
  const noteId = useId();
  const [stopping, setStopping] = useState(false);
  const control = useApiMutation(async (change: Exclude<RuleChange, "approve">) =>
    unwrap(
      await iki.POST("/api/v1/projects/{project_id}/collection-rules/{rule_id}/control", {
        params: { path: { project_id: projectId, rule_id: rule.id } },
        body: { version: rule.version, change },
      }),
    ),
  );
  const press = (change: Exclude<RuleChange, "approve">) => {
    control.mutate(change, {
      onSuccess: () => {
        setStopping(false);
        say(CONTROLS[change].done(rule.config.instrument));
      },
    });
  };
  const button = (change: Exclude<RuleChange, "approve">, primary = false) => {
    const why = cannot(rule, change);
    return (
      <Button
        {...(primary ? { variant: "primary" as const } : {})}
        disabled={why !== null}
        describedBy={why ? noteId : undefined}
        busy={control.isPending && control.variables === change}
        busyText={CONTROLS[change].busy}
        onClick={() => {
          if (change === "stop") setStopping(true);
          else press(change);
        }}
      >
        {CONTROLS[change].label}
      </Button>
    );
  };
  const why = rule.started_at ? null : (cannot(rule, "start") ?? cannot(rule, "preview"));
  return (
    <section className="card card-wide" aria-labelledby="rule-title">
      <div className="section-header">
        <h2 className="section-title" id="rule-title">
          {rule.config.instrument}
        </h2>
        <RuleStatusBadge status={rule.status} />
        <div className="actions">
          {rule.started_at ? button("stop") : button("start", true)}
          {rule.started_at ? null : button("preview")}
          <Link
            to="/projects/$slug/files/collection/$ruleId/edit/"
            params={{ slug, ruleId: rule.id }}
            className="button button-quiet"
          >
            Edit
          </Link>
        </div>
      </div>
      <p className="muted">{STATUS_DETAIL[rule.status]}</p>
      {why ? (
        <p className="field-help" id={noteId}>
          {why}
        </p>
      ) : null}
      {control.error && !stopping ? <ProblemAlert problem={problemOf(control.error)} /> : null}
      {rule.error ? (
        <div className="alert alert-error" role="status">
          <p>The collector reported: {rule.error}</p>
        </div>
      ) : null}
      <dl className="summary">
        <dt>Approval</dt>
        <dd>{approvalText(rule)}</dd>
        <dt>Folder</dt>
        <dd>
          <code>{rule.config.folder}</code>
        </dd>
        <dt>Collector</dt>
        <dd>
          {sourceText(rule)}
          {rule.worker_name && rule.worker_name !== rule.chosen_worker?.name ? (
            <span className="cell-meta">{rule.worker_name} collects for it now</span>
          ) : null}
        </dd>
        <dt>Collects files</dt>
        <dd>{effectiveText(rule)}</dd>
        <dt>Edition</dt>
        <dd>
          {rule.version}, saved by {rule.configured_by.name}{" "}
          <RelativeTime value={rule.configured_at} />
        </dd>
        <dt>Last heartbeat</dt>
        <dd>{rule.heartbeat_at ? <RelativeTime value={rule.heartbeat_at} /> : "Never"}</dd>
        <dt>Last collected</dt>
        <dd>
          {rule.last_collection_at ? <RelativeTime value={rule.last_collection_at} /> : "Never"}
        </dd>
        <dt>Waiting to be collected</dt>
        <dd>{rule.started_at ? filesText(rule.backlog) : "—"}</dd>
        <ConfigFacts config={rule.config} />
      </dl>
      <ConfirmDialog
        isOpen={stopping}
        title={`Stop collecting for ${rule.config.instrument}?`}
        confirmLabel="Stop"
        busy={control.isPending}
        problem={control.error ? problemOf(control.error) : undefined}
        onCancel={() => {
          setStopping(false);
        }}
        onConfirm={() => {
          press("stop");
        }}
      >
        <p>
          Its collector stops collecting from <code>{rule.config.folder}</code> until it’s started
          again. What it collected stays.
        </p>
      </ConfirmDialog>
    </section>
  );
}

const CONTENT_FIELD: Record<string, string> = {
  sample_id: "its sample ID",
  plate_id: "its plate ID",
  run_name: "its run name",
};

/** The settings that decide which files it takes and what it does with them. */
function ConfigFacts({ config }: { config: RuleConfig }) {
  const types = useQuery(typesQuery).data;
  const linking = config.linking;
  const from = [
    linking?.content_field ? `${CONTENT_FIELD[linking.content_field] ?? ""} in the file` : "",
    linking?.from_path && linking.pattern
      ? `its ${linking.from_path === "name" ? "name" : "folder"}, as ${linking.pattern}`
      : "",
  ]
    .filter(Boolean)
    .join(", or ");
  return (
    <>
      <dt>Files</dt>
      <dd>
        <Globs patterns={config.include ?? ["**"]} />
        {config.exclude?.length ? (
          <span className="cell-meta">
            Not <Globs patterns={config.exclude} />
          </span>
        ) : null}
      </dd>
      <dt>Finished when</dt>
      <dd>
        {config.marker_suffix ? (
          <>
            A file named as it, with <code>{config.marker_suffix}</code> after, arrives
          </>
        ) : (
          `Its size and time haven’t changed for ${String(config.stable_seconds)} seconds`
        )}
      </dd>
      <dt>Acquisitions</dt>
      <dd>
        {!config.grouping
          ? "Each file is its own"
          : config.grouping.by === "folder"
            ? "Files in the same folder"
            : `Files whose names start the same, up to “${config.grouping.separator ?? ""}”`}
      </dd>
      <dt>Links each file to</dt>
      <dd>
        {!linking
          ? "Nothing: you link them by hand"
          : `${linking.entity_type ? `The ${typeLabel(types, linking.entity_type)}` : "The run"} whose ${linking.field ?? "ID"} is ${from}`}
      </dd>
      <dt>Kept</dt>
      <dd>
        {config.mode === "in_place" ? (
          <>
            In place, at <code>{config.object_prefix}</code>
          </>
        ) : (
          "Uploaded to Iki"
        )}
      </dd>
    </>
  );
}

function Globs({ patterns }: { patterns: readonly string[] }) {
  return (
    <>
      {patterns.map((p, i) => (
        <span key={p}>
          {i ? ", " : ""}
          <code>{p}</code>
        </span>
      ))}
    </>
  );
}

// --- Its dry run --------------------------------------------------------------------

function DryRunCard({ rule, projectId }: { rule: CollectionRule; projectId: string }) {
  const running = dryRunning(rule);
  const found = useInfiniteQuery(dryRunQuery(projectId, rule.id, running));
  const first = found.data?.pages[0];
  const entries = found.data?.pages.flatMap((p) => p.items) ?? [];
  return (
    <section className="card card-wide" aria-labelledby="dry-run">
      <h2 className="section-title" id="dry-run">
        Dry run
      </h2>
      <p className="muted">
        What the collector finds in the folder, and what it would do with each file, without
        collecting any.
      </p>
      {!rule.approved_at ? (
        <p>A dry run starts once a Compute admin approves the source.</p>
      ) : found.isPending ? (
        <Loading label="Loading the dry run…" />
      ) : found.isError ? (
        <ProblemAlert problem={problemOf(found.error)} />
      ) : (
        <>
          <p role="status">
            {first?.completed_at ? (
              <>
                Finished <RelativeTime value={first.completed_at} />.{" "}
              </>
            ) : running ? (
              "The collector is still listing the folder. "
            ) : rule.started_at && !entries.length ? (
              "None while it’s collecting. Stop it to run one. "
            ) : (
              ""
            )}
            {first && (first.before || first.on_or_after)
              ? `${filesText(first.on_or_after)} on or after ${first.effective_from ? whenText(first.effective_from) : "its effective date"} would be collected; ${filesText(first.before)} before it wouldn’t.`
              : first?.completed_at
                ? "It found no files that match."
                : ""}
          </p>
          {entries.length ? (
            <>
              <div className="table-scroll">
                <table className="table">
                  <caption className="visually-hidden">Files the dry run found</caption>
                  <thead>
                    <tr>
                      <th scope="col">Path</th>
                      <th scope="col">Modified on the PC</th>
                      <th scope="col">Size</th>
                      <th scope="col">Finished</th>
                      <th scope="col">Acquisition</th>
                      <th scope="col">Would link to</th>
                    </tr>
                  </thead>
                  <tbody>
                    {entries.map((entry) => (
                      <tr key={entry.id}>
                        <th scope="row">
                          <code>{entry.relative_path}</code>
                        </th>
                        <td>{whenText(entry.modified_at)}</td>
                        <td>{formatSize(entry.size)}</td>
                        <td>{entry.complete ? "Yes" : "Not yet"}</td>
                        <td>{entry.acquisition ? <code>{entry.acquisition}</code> : "Its own"}</td>
                        <td>
                          <LinkedTo record={entry.record} run={entry.run} none="No match" />
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
              <MoreButton query={found} />
            </>
          ) : null}
        </>
      )}
    </section>
  );
}

function LinkedTo({
  record,
  run,
  none,
}: {
  record?: CollectedLinkRecord | null | undefined;
  run?: CollectedLinkRun | null | undefined;
  none: ReactNode;
}) {
  if (record) {
    return (
      <Link to="/entities/$ref/" params={{ ref: record.hrid }}>
        {record.hrid}
      </Link>
    );
  }
  if (run) {
    return (
      <Link to="/runs/$ref/" params={{ ref: run.hrid }}>
        {run.hrid}
        <span className="cell-meta">{run.label}</span>
      </Link>
    );
  }
  return <>{none}</>;
}

type CollectedLinkRecord = NonNullable<NonNullable<CollectedFile["link"]>["record"]>;
type CollectedLinkRun = NonNullable<NonNullable<CollectedFile["link"]>["run"]>;

function MoreButton({
  query,
}: {
  query: { hasNextPage: boolean; isFetchingNextPage: boolean; fetchNextPage: () => unknown };
}) {
  return query.hasNextPage ? (
    <Button
      variant="quiet"
      busy={query.isFetchingNextPage}
      busyText="Loading…"
      onClick={() => void query.fetchNextPage()}
    >
      Show more
    </Button>
  ) : null;
}

// --- What it collected --------------------------------------------------------------

function CollectedCard({
  rule,
  projectId,
  slug,
}: {
  rule: CollectionRule;
  projectId: string;
  slug: string;
}) {
  const search = useSearch({ from: "/projects/$slug/files/collection/$ruleId" });
  const navigate = useNavigate({ from: "/projects/$slug/files/collection/$ruleId" });
  const unmatched = search.show === "unmatched";
  const filter = { unmatched, acquisition: search.acquisition };
  const found = useInfiniteQuery(collectedQuery(projectId, rule.id, filter));
  const [linking, setLinking] = useState<CollectedFile | undefined>();
  const items = found.data?.pages.flatMap((p) => p.items) ?? [];
  const acquisition = search.acquisition
    ? items.find((i) => i.acquisition_id === search.acquisition)?.acquisition_key
    : undefined;
  return (
    <section className="card card-wide" aria-labelledby="collected">
      <h2 className="section-title" id="collected">
        Collected files
      </h2>
      <p className="muted">
        Each with the times the PC gave it, when the collector first saw it, and its SHA-256. A file
        that changes at the source is collected again as a later version; the first stays.
      </p>
      <div className="toolbar">
        <CheckboxField
          label="Unmatched only"
          help="Files no record or run is linked to yet."
          checked={unmatched}
          onChange={(on) => {
            void navigate({
              search: {
                ...(on ? { show: "unmatched" as const } : {}),
                ...(search.acquisition ? { acquisition: search.acquisition } : {}),
              },
              replace: true,
            });
          }}
        />
        {search.acquisition ? (
          <p>
            Acquisition {acquisition ? <code>{acquisition}</code> : null} only.{" "}
            <Link
              to="/projects/$slug/files/collection/$ruleId/"
              params={{ slug, ruleId: rule.id }}
              search={search.show ? { show: search.show } : {}}
              replace
            >
              Show every acquisition
            </Link>
          </p>
        ) : null}
      </div>
      {found.isPending ? (
        <Loading label="Loading collected files…" />
      ) : found.isError ? (
        <ProblemAlert problem={problemOf(found.error)} />
      ) : items.length ? (
        <>
          <div className="table-scroll">
            <table className="table">
              <caption className="visually-hidden">
                {unmatched ? "Collected files not linked to a record or run" : "Collected files"}
              </caption>
              <thead>
                <tr>
                  <th scope="col">File</th>
                  <th scope="col">Acquisition</th>
                  <th scope="col">Version</th>
                  <th scope="col">Modified on the PC</th>
                  <th scope="col">Collected</th>
                  <th scope="col">SHA-256</th>
                  <th scope="col">Linked to</th>
                </tr>
              </thead>
              <tbody>
                {items.map((item) => (
                  <tr key={item.id}>
                    <th scope="row">
                      <Link to="/files/$id/" params={{ id: item.file_id }}>
                        {item.file_name}
                      </Link>
                      <span className="cell-meta">
                        <code>{item.relative_path}</code>
                      </span>
                    </th>
                    <td>
                      {item.acquisition_id ? (
                        <Link
                          to="/projects/$slug/files/collection/$ruleId/"
                          params={{ slug, ruleId: rule.id }}
                          search={{ ...search, acquisition: item.acquisition_id }}
                          aria-label={`Only acquisition ${item.acquisition_key ?? ""}`}
                        >
                          <code>{item.acquisition_key}</code>
                        </Link>
                      ) : (
                        "Its own"
                      )}
                    </td>
                    <td>
                      {item.original_file_id ? (
                        <>
                          Later version
                          <span className="cell-meta">
                            <Link to="/files/$id/" params={{ id: item.original_file_id }}>
                              Original
                            </Link>
                          </span>
                        </>
                      ) : (
                        "Original"
                      )}
                    </td>
                    <td>{whenText(item.source_modified_at)}</td>
                    <td>
                      <RelativeTime value={item.collected_at} />
                      {item.first_seen_at ? (
                        <span className="cell-meta">First seen {whenText(item.first_seen_at)}</span>
                      ) : null}
                    </td>
                    <td>
                      <code title={item.sha256}>{shortSum(item.sha256)}</code>
                    </td>
                    <td>
                      {item.link ? (
                        <LinkedTo record={item.link.record} run={item.link.run} none="—" />
                      ) : (
                        <Button
                          variant="quiet"
                          label={`Link ${item.file_name}`}
                          onClick={() => {
                            setLinking(item);
                          }}
                        >
                          Link
                        </Button>
                      )}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
          <MoreButton query={found} />
        </>
      ) : (
        <p className="muted">
          {unmatched
            ? "Every file it collected is linked to a record or run."
            : rule.started_at
              ? "Nothing yet. Files show here as they’re collected."
              : "Nothing yet. Start the rule to collect."}
        </p>
      )}
      {linking ? (
        <LinkDialog
          item={linking}
          projectId={projectId}
          onClose={() => {
            setLinking(undefined);
          }}
        />
      ) : null}
    </section>
  );
}

/** Links a collected file to a record or run in the project, by hand. */
function LinkDialog({
  item,
  projectId,
  onClose,
}: {
  item: CollectedFile;
  projectId: string;
  onClose: () => void;
}) {
  const { say } = useMessages();
  const project = useProject();
  const [chosen, setChosen] = useState<Choice | null>(null);
  const recent = useQuery(mentionSearchQuery("")).data;
  // In a regulated project, a link made by hand says why (ADR 0392).
  const link = useApiMutation(
    async ({ choice, why }: { choice: Choice; why: { reason?: string } }) =>
      unwrap(
        await iki.POST("/api/v1/projects/{project_id}/collected-files/{item_id}/link", {
          params: { path: { project_id: projectId, item_id: item.id } },
          body: {
            ...(choice.kind === "run" ? { run_id: choice.id } : { entity_id: choice.id }),
            ...why,
          },
        }),
      ),
  );
  const reason = useDialogReason(
    link.error,
    project.regulated,
    project.regulated,
    `${project.name} is regulated, so a link made by hand needs a reason. It’s kept with the link in the audit log.`,
  );
  return (
    <ConfirmDialog
      isOpen
      title={`Link ${item.file_name}`}
      confirmLabel="Link"
      confirmVariant="primary"
      confirmDisabled={!chosen}
      busy={link.isPending}
      problem={reason.problem}
      onCancel={onClose}
      onConfirm={() => {
        if (!chosen || !reason.ready()) return;
        link.mutate(
          { choice: chosen, why: reason.body },
          {
            onSuccess: () => {
              say(`Linked ${item.file_name} to ${chosen.hrid ?? chosen.title}.`);
              onClose();
            },
          },
        );
      }}
    >
      <p>
        No record or run matched it. Choose the one in this project it belongs to. A link is kept
        for good, with who made it, in the audit log.
      </p>
      <SearchPicker
        label="Record or run"
        required
        help="By its name or ID, such as PLT-12 or RUN-40."
        value={chosen}
        onChange={setChosen}
        find={{ query: (typed) => linkChoicesQuery(typed, recent, projectId) }}
        textOf={(choice) => (choice.hrid ? `${choice.title} (${choice.hrid})` : choice.title)}
        render={(choice) => (
          <span className="nb-choice">
            <ChoiceText choice={choice} />
          </span>
        )}
        emptyText={(typed) =>
          !typed.trim()
            ? "Type a name or an ID to search this project’s records and runs."
            : searchable(typed)
              ? `No record or run in this project matches “${typed.trim()}”.`
              : "Type 3 letters, or the start of an ID such as PLT-, to search."
        }
      />
      {reason.field}
    </ConfirmDialog>
  );
}

// --- What changed at the source -----------------------------------------------------

function FlagsCard({ rule, projectId }: { rule: CollectionRule; projectId: string }) {
  const found = useInfiniteQuery(flagsQuery(projectId, rule.id));
  const flags = found.data?.pages.flatMap((p) => p.items) ?? [];
  return (
    <section className="card card-wide" aria-labelledby="source-flags">
      <h2 className="section-title" id="source-flags">
        Changes at the source
      </h2>
      <p className="muted">
        A file that changed or went missing on the PC after it was collected. What was collected
        stays as it was.
      </p>
      {found.isPending ? (
        <Loading label="Loading changes at the source…" />
      ) : found.isError ? (
        <ProblemAlert problem={problemOf(found.error)} />
      ) : flags.length ? (
        <>
          <div className="table-scroll">
            <table className="table">
              <caption className="visually-hidden">Changes at the source</caption>
              <thead>
                <tr>
                  <th scope="col">Path</th>
                  <th scope="col">What happened</th>
                  <th scope="col">SHA-256 collected</th>
                  <th scope="col">SHA-256 seen</th>
                  <th scope="col">Seen</th>
                </tr>
              </thead>
              <tbody>
                {flags.map((flag) => (
                  <tr key={flag.id}>
                    <th scope="row">
                      <code>{flag.relative_path}</code>
                    </th>
                    <td>
                      <span className="badge badge-bad">
                        {flag.kind === "changed" ? "Changed" : "Missing"}
                      </span>
                    </td>
                    <td>
                      <code className="checksum">{flag.previous_sha256}</code>
                    </td>
                    <td>
                      {flag.observed_sha256 ? (
                        <code className="checksum">{flag.observed_sha256}</code>
                      ) : (
                        "None: it was gone"
                      )}
                    </td>
                    <td>{whenText(flag.observed_at)}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
          <MoreButton query={found} />
        </>
      ) : (
        <p className="muted">None. Every collected file is as it was at the source.</p>
      )}
    </section>
  );
}

// --- Its editions -------------------------------------------------------------------

function EditionsCard({ rule, projectId }: { rule: CollectionRule; projectId: string }) {
  const found = useInfiniteQuery(editionsQuery(projectId, rule.id));
  const editions = found.data?.pages.flatMap((p) => p.items) ?? [];
  return (
    <section className="card card-wide" aria-labelledby="editions">
      <h2 className="section-title" id="editions">
        Editions
      </h2>
      <p className="muted">
        Each save is a new edition; the ones before stay as they were, and each collected file names
        the edition that collected it.
      </p>
      {found.isPending ? (
        <Loading label="Loading editions…" />
      ) : found.isError ? (
        <ProblemAlert problem={problemOf(found.error)} />
      ) : (
        <>
          <div className="table-scroll">
            <table className="table">
              <caption className="visually-hidden">Editions</caption>
              <thead>
                <tr>
                  <th scope="col">Edition</th>
                  <th scope="col">Saved by</th>
                  <th scope="col">Saved</th>
                  <th scope="col">Folder</th>
                  <th scope="col">Collects files</th>
                </tr>
              </thead>
              <tbody>
                {editions.map((edition) => (
                  <tr key={edition.version}>
                    <th scope="row">
                      {edition.version}
                      {edition.version === rule.version ? (
                        <span className="cell-meta">Current</span>
                      ) : null}
                    </th>
                    <td>{edition.configured_by.name}</td>
                    <td>{whenText(edition.created_at)}</td>
                    <td>
                      <code>{edition.config.folder}</code>
                    </td>
                    <td>
                      {effectiveText({
                        config: edition.config,
                        effective_from: null,
                      })}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
          <MoreButton query={found} />
        </>
      )}
    </section>
  );
}
