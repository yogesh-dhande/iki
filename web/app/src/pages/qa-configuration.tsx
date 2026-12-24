/**
 * Admin → QA configuration (ADR 0392): for Org Admins and Auditors, how this deployment is
 * configured, for a lab's qualification packet. Which projects are regulated, which review
 * flow new records of each type follow there and where that choice came from, signing,
 * retention, recovery, file scanning, notebook and session settings, and the presets the
 * installed starters offer. It holds configuration, and dated readings marked as such: no
 * record data, reasons or credentials. "Download as JSON" saves the very response the page
 * shows, read once, so what's viewed and what's kept always agree.
 */

import { ApiError } from "@ikisci/sdk";
import { useQuery, useSuspenseQuery } from "@tanstack/react-query";
import type { ReactNode } from "react";

import { meQuery } from "../api";
import { every, kept } from "../backup-health";
import { saveFile } from "../download";
import { formatDateTime, formatSize } from "../entities";
import { usePageTitle } from "../layout";
import {
  downloadName,
  flowLabel,
  flowRows,
  ownChoices,
  plural,
  regulationChange,
  sharedRoleLabels,
  qaConfigurationQuery,
  span,
  typeLabel,
  type FlowRow,
  type QaConfiguration,
  type QaFlow,
  type QaFreshSignInObservation,
  type QaReport,
} from "../qa-configuration";
import { ASSURANCE_LABEL } from "../signature-authentication";
import { Badge, Button, Loading, PageHeader } from "../ui";

const TITLE = "QA configuration";
const WHO = "Only Org Admins and Auditors can see this deployment’s QA configuration.";

function When({ value }: { value: string }) {
  return <time dateTime={value}>{formatDateTime(value)}</time>;
}

function yes(value: boolean): string {
  return value ? "Yes" : "No";
}

/** A section of the report, titled, with its own id for its heading. */
function Section({ id, title, children }: { id: string; title: string; children: ReactNode }) {
  return (
    <section className="card card-wide" aria-labelledby={`qa-${id}`}>
      <h2 className="section-title" id={`qa-${id}`}>
        {title}
      </h2>
      {children}
    </section>
  );
}

function About({ report }: { report: QaConfiguration }) {
  return (
    <Section id="about" title="This report">
      <p>
        How this deployment is configured, for your qualification packet: which projects are
        regulated, which review flow each type of record follows, and the signing, retention,
        recovery, file scanning, notebook and session settings. It holds configuration, and dated
        readings marked as such, with no record data, reasons or credentials.
      </p>
      <p className="muted">
        Download as JSON saves exactly what this page shows, as it was when it was generated. Open
        the page again for a new copy, to compare after a change.
      </p>
      <dl className="summary">
        <dt>Generated</dt>
        <dd>
          <When value={report.generated_at} />
        </dd>
        <dt>Release</dt>
        <dd>{report.release}</dd>
        <dt>Build</dt>
        <dd>
          <code>{report.build_revision}</code>
        </dd>
        <dt>Plugin lock (SHA-256)</dt>
        <dd>
          <code>{report.plugin_lock_digest}</code>
        </dd>
        <dt>Report format</dt>
        <dd>Version {report.schema_version}</dd>
      </dl>
    </Section>
  );
}

function Projects({ report }: { report: QaConfiguration }) {
  const projects = [...report.projects].sort((a, b) => a.name.localeCompare(b.name));
  return (
    <Section id="projects" title="Projects">
      <p>
        In a regulated project every correction needs a reason, whatever the record’s review flow.
        Whether a project is regulated is set apart from its review flows.
      </p>
      {projects.length ? (
        <div className="table-scroll">
          <table className="table" aria-labelledby="qa-projects">
            <thead>
              <tr>
                <th scope="col">Project</th>
                <th scope="col">Regulated</th>
                <th scope="col">Last changed</th>
                <th scope="col">Archived</th>
                <th scope="col">Review flows</th>
              </tr>
            </thead>
            <tbody>
              {projects.map((p) => {
                const own = ownChoices(report, p);
                const changed = regulationChange(p);
                return (
                  <tr key={p.id}>
                    <th scope="row">{p.name}</th>
                    <td>{p.regulated ? <Badge>Regulated</Badge> : "Not regulated"}</td>
                    <td>
                      {changed ? (
                        <>
                          {changed}
                          <span className="cell-meta">
                            {p.regulated_changed_at ? (
                              <When value={p.regulated_changed_at} />
                            ) : (
                              "unknown"
                            )}
                          </span>
                        </>
                      ) : (
                        <span className="muted">No change recorded</span>
                      )}
                    </td>
                    <td>{p.archived ? <Badge muted>Archived</Badge> : "No"}</td>
                    <td>
                      {own.length
                        ? `Its own choice for ${own.join(", ")}; the deployment’s defaults for the rest`
                        : "The deployment’s defaults"}
                    </td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        </div>
      ) : (
        <p className="empty">There are no projects yet.</p>
      )}
    </Section>
  );
}

/** How a type's new records are pinned, under its name. */
function Pinned({ row }: { row: FlowRow }) {
  if (row.type.pinned_at === "reference") {
    return (
      <span className="cell-meta">
        Follows the record in its <code>{row.type.follows_field}</code> field
      </span>
    );
  }
  if (row.type.pinned_at === "send") {
    return (
      <span className="cell-meta">
        Pinned when a request is sent, from the choice of the project it’s sent to
      </span>
    );
  }
  return <span className="cell-meta">Pinned when a record is made</span>;
}

function FlowRowCells({
  report,
  row,
  others,
  shared,
}: {
  report: QaConfiguration;
  row: FlowRow;
  others: boolean;
  shared: Set<string>;
}) {
  const type = (
    <th scope="row">
      {typeLabel(report, row.type.entity_type)}
      <span className="cell-meta">
        <code>{row.type.entity_type}</code>
      </span>
      <Pinned row={row} />
    </th>
  );
  if (row.type.pinned_at === "reference") {
    return (
      <tr>
        {type}
        <td>Every project</td>
        <td colSpan={4}>
          The review flow of the record it follows, in its <code>{row.type.follows_field}</code>{" "}
          field
        </td>
      </tr>
    );
  }
  const scope = row.project ? (
    <>
      {row.project.name}
      {row.project.archived ? <span className="cell-meta">Archived</span> : null}
    </>
  ) : others ? (
    "Every project without its own choice"
  ) : (
    "Every project"
  );
  if (!row.choiceId) {
    return (
      <tr>
        {type}
        <td>{scope}</td>
        <td colSpan={4}>
          {row.type.pinned_at === "send"
            ? "None chosen. A project can’t take these requests until its Admin chooses, or an Org Admin sets a default."
            : "None chosen. New records can’t be made until a project’s Admin chooses, or an Org Admin sets a default."}
        </td>
      </tr>
    );
  }
  const choice = row.choice;
  if (!choice) {
    return (
      <tr>
        {type}
        <td>{scope}</td>
        <td colSpan={4}>
          unknown: the report doesn’t list the choice <code>{row.choiceId}</code>
        </td>
      </tr>
    );
  }
  const inherited = choice.entity_type !== row.type.entity_type;
  const slots = Object.entries(choice.slots);
  return (
    <tr>
      {type}
      <td>{scope}</td>
      <td>
        {row.flow ? row.flow.label : flowLabel(report, choice.flow_id)}
        <span className="cell-meta">
          <code>{choice.flow_id}</code>
        </span>
      </td>
      <td>
        <span className="tags">
          {choice.source === "project" ? (
            <Badge>The project’s own choice</Badge>
          ) : (
            <Badge muted>Deployment default</Badge>
          )}
          {inherited ? <Badge muted>Inherited</Badge> : null}
        </span>
        {inherited ? (
          <span className="cell-meta">
            Inherited from the choice for {typeLabel(report, choice.entity_type)}
          </span>
        ) : null}
        <span className="cell-meta">
          {choice.starter ? (
            <>
              From the starter <code>{choice.starter}</code>
            </>
          ) : (
            "Not from a starter"
          )}
        </span>
      </td>
      <td>
        {slots.length ? (
          <ul className="plain-list">
            {slots.map(([slot, role]) => {
              const label = choice.role_labels?.[slot];
              return (
                <li key={slot}>
                  <code>{slot}</code>: {label ?? <code>{role}</code>}
                  {label && shared.has(label) ? (
                    <span className="cell-meta">
                      <code>{role}</code>
                    </span>
                  ) : null}
                </li>
              );
            })}
          </ul>
        ) : (
          "None"
        )}
      </td>
      <td>
        <When value={choice.chosen_at} />
      </td>
    </tr>
  );
}

function Stages({ flow }: { flow: QaFlow }) {
  const id = `qa-flow-${flow.id.replace(/[^A-Za-z0-9_-]+/g, "-")}`;
  return (
    <section aria-labelledby={id}>
      <h3 id={id}>
        {flow.procedure_label}: {flow.label}
      </h3>
      <dl className="summary">
        <dt>Flow</dt>
        <dd>
          <code>{flow.id}</code>
        </dd>
        <dt>Second factor to sign</dt>
        <dd>{flow.requires_second_factor ? "Required" : "Not required"}</dd>
      </dl>
      <div className="table-scroll">
        <table className="table" aria-labelledby={id}>
          <thead>
            <tr>
              <th scope="col">Stage</th>
              <th scope="col">Locks the record</th>
              <th scope="col">Moved here by</th>
              <th scope="col">Signatures</th>
              <th scope="col">Maker or independence rule</th>
            </tr>
          </thead>
          <tbody>
            {flow.stages.map((stage) => (
              <tr key={stage.id}>
                <th scope="row">
                  {stage.label}
                  <span className="cell-meta">
                    <code>{stage.id}</code>
                  </span>
                </th>
                <td>{yes(stage.locks)}</td>
                <td>
                  {stage.slots.length
                    ? stage.slots.map((slot, i) => (
                        <span key={slot}>
                          {i ? ", " : ""}
                          <code>{slot}</code>
                        </span>
                      ))
                    : "None"}
                </td>
                <td>
                  {stage.signatures.length ? stage.signatures.join(", ") : "None"}
                  {stage.signatures.length > 1 ? (
                    <span className="cell-meta">Each by a different person</span>
                  ) : null}
                </td>
                <td>{stage.signer ?? "None"}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </section>
  );
}

function ReviewFlows({ report }: { report: QaConfiguration }) {
  const rows = flowRows(report);
  const overridden = new Set(rows.filter((r) => r.project).map((r) => r.type.entity_type));
  const shared = sharedRoleLabels(report);
  return (
    <Section id="review-flows" title="Review flows">
      <p>
        The review flow new records of each type follow, and where that choice came from. A
        project’s own choice applies in that project, and every other project follows the
        deployment’s default. A choice made for a type also covers the types that inherit from it.
      </p>
      <p className="muted">
        These are the settings for new records. A record already made keeps the flow it was pinned
        to when it was made: its history shows which.
      </p>
      {rows.length ? (
        <div className="table-scroll">
          <table className="table" aria-labelledby="qa-review-flows">
            <thead>
              <tr>
                <th scope="col">Record type</th>
                <th scope="col">Projects</th>
                <th scope="col">Review flow</th>
                <th scope="col">Where it came from</th>
                <th scope="col">Lab roles in its slots</th>
                <th scope="col">Chosen</th>
              </tr>
            </thead>
            <tbody>
              {rows.map((row) => (
                <FlowRowCells
                  key={`${row.type.entity_type} ${row.project?.id ?? ""}`}
                  report={report}
                  row={row}
                  others={overridden.has(row.type.entity_type)}
                  shared={shared}
                />
              ))}
            </tbody>
          </table>
        </div>
      ) : (
        <p className="empty">No installed type of record is reviewed.</p>
      )}
      {report.review_flows.length ? (
        <>
          <h3>Stages of each flow</h3>
          {report.review_flows.map((flow) => (
            <Stages key={flow.id} flow={flow} />
          ))}
        </>
      ) : null}
    </Section>
  );
}

const PROVIDER = {
  oidc: "OpenID Connect identity provider",
  saml: "SAML identity provider",
  personal_passkey: "Personal passkey",
  none: "None",
} as const;

const SIGNING_CHECK: Record<QaConfiguration["signatures"]["assurance"], string> = {
  ...ASSURANCE_LABEL,
  passkey: "Passkey, verified on the signer’s device",
  unavailable: "Unavailable: nobody can sign with this setup",
};

function Signatures({ report }: { report: QaConfiguration }) {
  const s = report.signatures;
  return (
    <Section id="signatures" title="Signatures">
      <dl className="summary">
        <dt>Signing in to sign</dt>
        <dd>{PROVIDER[s.provider]}</dd>
        <dt>What Iki checks</dt>
        <dd>{SIGNING_CHECK[s.assurance]}</dd>
        <dt>Second factor required</dt>
        <dd>{yes(s.requires_second_factor)}</dd>
        <dt>Certification to the FDA recorded</dt>
        <dd>{yes(s.certification_recorded)}</dd>
      </dl>
    </Section>
  );
}

function Retention({ report }: { report: QaConfiguration }) {
  const r = report.retention;
  const actions = Object.entries(r.action_overrides_seconds).sort(([a], [b]) => a.localeCompare(b));
  return (
    <Section id="retention" title="Retention">
      <p>
        A run’s artifacts are kept for as long as its action says, or the default where it says
        nothing, and never for less than the minimum.
      </p>
      <dl className="summary">
        <dt>Default</dt>
        <dd>{span(r.default_seconds)}</dd>
        <dt>Minimum</dt>
        <dd>{span(r.minimum_seconds)}</dd>
      </dl>
      {actions.length ? (
        <div className="table-scroll">
          <table className="table" aria-label="Actions’ own retention">
            <thead>
              <tr>
                <th scope="col">Action</th>
                <th scope="col">Its action says</th>
                <th scope="col">Kept for</th>
              </tr>
            </thead>
            <tbody>
              {actions.map(([name, seconds]) => (
                <tr key={name}>
                  <th scope="row">
                    <code>{name}</code>
                  </th>
                  <td>{span(seconds)}</td>
                  <td>{span(Math.max(seconds, r.minimum_seconds))}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      ) : (
        <p className="muted">No installed action sets its own retention.</p>
      )}
    </Section>
  );
}

const OBSERVED_FROM = {
  aws: "AWS",
  gcp: "Google Cloud",
  installer: "The single-machine installer",
  disabled: "None: declared to have no point-in-time recovery",
  unknown: "unknown",
} as const;

const FRESHNESS = {
  current: "Current",
  stale: "Stale: not read since then",
  never: "Never read",
  not_collected: "Not collected",
} as const;

const PITR = { enabled: "On", disabled: "Off", unknown: "unknown" } as const;

function Recovery({ report }: { report: QaConfiguration }) {
  const r = report.recovery;
  const seen = r.observation;
  const schedule = r.installer_schedule;
  return (
    <Section id="recovery" title="Recovery">
      <h3>Configured</h3>
      <dl className="summary">
        <dt>Files registered in place must be locked for</dt>
        <dd>
          {r.registration_window_days
            ? plural(r.registration_window_days, "day")
            : "No window set: registrations aren’t checked for a lock"}
        </dd>
        <dt>Locked backups expected to reach back</dt>
        <dd>
          {r.expected_locked_days === null ? "Not set" : plural(r.expected_locked_days, "day")}
        </dd>
      </dl>
      <h3>Observed</h3>
      <p className="muted">
        As last read from where the backups are. A value that couldn’t be read, or whose reading is
        out of date, is unknown.
      </p>
      <dl className="summary">
        <dt>Read from</dt>
        <dd>{OBSERVED_FROM[seen.source]}</dd>
        <dt>Read at</dt>
        <dd>{seen.observed_at ? <When value={seen.observed_at} /> : "unknown"}</dd>
        <dt>Reading</dt>
        <dd>{FRESHNESS[seen.freshness]}</dd>
        <dt>Locked backups reach back</dt>
        <dd>{seen.locked_days === "unknown" ? "unknown" : plural(seen.locked_days, "day")}</dd>
        <dt>Point-in-time recovery</dt>
        <dd>{PITR[seen.point_in_time_recovery]}</dd>
      </dl>
      {schedule ? (
        <>
          <h3>Installer’s backups</h3>
          <dl className="summary">
            <dt>Reported by</dt>
            <dd>The single-machine installer</dd>
            <dt>Reported at</dt>
            <dd>
              <When value={schedule.observed_at} />
            </dd>
            <dt>Schedule</dt>
            <dd>A recovery point {every(schedule.every_minutes)}</dd>
            <dt>Keeps</dt>
            <dd>{kept(schedule.retention)}</dd>
            <dt>Restore test</dt>
            <dd>
              {schedule.restore_test_every_days
                ? `Every ${plural(schedule.restore_test_every_days, "day")}`
                : "Only when run on the server"}
            </dd>
          </dl>
        </>
      ) : null}
    </Section>
  );
}

const SCANNER = { clamd: "ClamAV (clamd)", custom: "A custom scanner" } as const;
const OVERSIZE = { refuse: "Refused", allow: "Accepted without a scan" } as const;
const REGISTRATION = {
  warn: "Registered, and flagged when its lock can’t be verified",
  refuse: "Refused when its lock can’t be verified, so a copy is uploaded instead",
  copy: "Copied into Iki’s own storage",
} as const;

function Scanning({ report }: { report: QaConfiguration }) {
  const s = report.scanning;
  return (
    <Section id="scanning" title="File scanning">
      <dl className="summary">
        <dt>Scanner</dt>
        <dd>{SCANNER[s.scanner]}</dd>
        <dt>Largest file scanned</dt>
        <dd>
          {formatSize(s.max_bytes)} ({plural(s.max_bytes, "byte")})
        </dd>
        <dt>A larger file</dt>
        <dd>{OVERSIZE[s.oversize_policy]}</dd>
        <dt>A file registered in place</dt>
        <dd>{REGISTRATION[s.registration_policy]}</dd>
      </dl>
    </Section>
  );
}

function Notebook({ report }: { report: QaConfiguration }) {
  return (
    <Section id="notebook" title="Notebook">
      <dl className="summary">
        <dt>Draft window</dt>
        <dd>{span(report.notebook.draft_window_seconds)}, set by Iki</dd>
      </dl>
      <p className="muted">
        In a regulated project, a writer may revise their own draft value without a reason until it
        has stood unchanged this long.
      </p>
    </Section>
  );
}

const PROTOCOL = { oidc: "OpenID Connect", saml: "SAML" } as const;

const FRESH_SIGN_IN = {
  confirmed: "Confirmed: the provider reported a fresh sign-in",
  not_confirmed: "Not confirmed: the provider reported an earlier sign-in",
  not_stated: "Not stated: the provider didn’t say when the person signed in",
  unknown: "unknown",
} as const;

/** What each identity provider last said about a fresh sign-in after an idle sign-out: a
 * reading, dated, beside the setting. A report from before these readings has none. */
function FreshSignIns({ seen }: { seen: QaFreshSignInObservation[] }) {
  const providers = [...seen].sort((a, b) => a.provider_name.localeCompare(b.provider_name));
  return (
    <>
      <h3 id="qa-fresh-sign-ins">Fresh sign-ins seen</h3>
      <p className="muted">
        The latest result for each identity provider, from its most recent sign-in after an idle
        sign-out. A reading, not a setting.
      </p>
      {providers.length ? (
        <div className="table-scroll">
          <table className="table" aria-labelledby="qa-fresh-sign-ins">
            <thead>
              <tr>
                <th scope="col">Identity provider</th>
                <th scope="col">Protocol</th>
                <th scope="col">Last result</th>
                <th scope="col">Seen at</th>
              </tr>
            </thead>
            <tbody>
              {providers.map((o) => (
                <tr key={o.provider_id}>
                  <th scope="row">
                    {o.provider_name}
                    {o.enabled ? null : (
                      <>
                        {" "}
                        <Badge muted>Disabled</Badge>
                      </>
                    )}
                  </th>
                  <td>{PROTOCOL[o.protocol]}</td>
                  <td>{FRESH_SIGN_IN[o.result]}</td>
                  <td>
                    {o.result !== "unknown" && o.observed_at ? (
                      <When value={o.observed_at} />
                    ) : (
                      "unknown"
                    )}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      ) : (
        <p className="empty">No sign-in after an idle sign-out has been recorded yet.</p>
      )}
    </>
  );
}

function Sessions({ report }: { report: QaConfiguration }) {
  const s = report.sessions;
  return (
    <Section id="sessions" title="Sessions">
      <dl className="summary">
        <dt>Signed out after no activity for</dt>
        <dd>{plural(s.idle_minutes, "minute")}</dd>
        <dt>Signed out, however active, after</dt>
        <dd>{plural(s.absolute_hours, "hour")}</dd>
        <dt>Background refreshes count as activity</dt>
        <dd>{yes(s.background_refresh_counts_as_activity)}</dd>
        <dt>Waiting for an upload counts as activity</dt>
        <dd>{yes(s.waiting_for_upload_counts_as_activity)}</dd>
        <dt>Fresh sign-in at the identity provider after an idle sign-out</dt>
        <dd>{s.fresh_idp_login_requested_after_idle ? "Requested" : "Not requested"}</dd>
      </dl>
      {s.fresh_idp_login_requested_after_idle ? (
        <p className="muted">
          Iki asks the identity provider to sign the person in again. It records whether the
          provider confirms it did, and never refuses a sign-in when it doesn’t.
        </p>
      ) : null}
      {s.fresh_sign_in_observations ? <FreshSignIns seen={s.fresh_sign_in_observations} /> : null}
    </Section>
  );
}

function Presets({ report }: { report: QaConfiguration }) {
  return (
    <Section id="presets" title="Presets">
      <p>The review flows each installed starter offers.</p>
      {report.presets.length ? (
        <div className="table-scroll">
          <table className="table" aria-labelledby="qa-presets">
            <thead>
              <tr>
                <th scope="col">Starter</th>
                <th scope="col">Record type</th>
                <th scope="col">Review flows</th>
                <th scope="col">Suggested</th>
              </tr>
            </thead>
            <tbody>
              {report.presets.map((p) => (
                <tr key={p.starter}>
                  <th scope="row">
                    {p.label}
                    <span className="cell-meta">
                      <code>{p.starter}</code>
                    </span>
                  </th>
                  <td>
                    {typeLabel(report, p.entity_type)}
                    <span className="cell-meta">
                      <code>{p.entity_type}</code>
                    </span>
                  </td>
                  <td>
                    <ul className="plain-list">
                      {p.flow_ids.map((id) => (
                        <li key={id}>{flowLabel(report, id)}</li>
                      ))}
                    </ul>
                  </td>
                  <td>{p.suggested_flow_id ? flowLabel(report, p.suggested_flow_id) : "None"}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      ) : (
        <p className="empty">No installed plugin offers a starter.</p>
      )}
    </Section>
  );
}

function Report({ read }: { read: QaReport }) {
  const { report, text } = read;
  const download = () => {
    saveFile(new Blob([text], { type: "application/json" }), downloadName(report));
  };
  return (
    <>
      <PageHeader
        title={TITLE}
        description="How this deployment is configured, for qualification."
        actions={
          <Button variant="primary" onClick={download}>
            Download as JSON
          </Button>
        }
      />
      <About report={report} />
      <Projects report={report} />
      <ReviewFlows report={report} />
      <Signatures report={report} />
      <Retention report={report} />
      <Recovery report={report} />
      <Scanning report={report} />
      <Notebook report={report} />
      <Sessions report={report} />
      <Presets report={report} />
    </>
  );
}

function Refused() {
  return (
    <>
      <PageHeader title="Not allowed" />
      <section className="card">
        <p>{WHO}</p>
      </section>
    </>
  );
}

function Failed({ error, retry }: { error: unknown; retry: () => void }) {
  const requestId = error instanceof ApiError ? error.problem.request_id : undefined;
  return (
    <>
      <PageHeader title={TITLE} />
      <section className="card" role="alert">
        <p>
          Iki couldn’t read the QA configuration.{" "}
          {error instanceof ApiError
            ? error.problem.detail
            : "Check your connection and try again."}
        </p>
        {requestId ? (
          <p className="muted">
            If it keeps happening, give your administrator this reference: <code>{requestId}</code>
          </p>
        ) : null}
        <p>
          <Button variant="primary" onClick={retry}>
            Try again
          </Button>
        </p>
      </section>
    </>
  );
}

function Reading() {
  const read = useQuery(qaConfigurationQuery);
  const refused = read.error instanceof ApiError && read.error.status === 403;
  usePageTitle(refused ? "Not allowed" : TITLE);
  if (read.isPending) {
    return (
      <>
        <PageHeader title={TITLE} />
        <Loading label="Reading the configuration…" />
      </>
    );
  }
  if (read.isError) {
    if (refused) return <Refused />;
    return (
      <Failed
        error={read.error}
        retry={() => {
          void read.refetch();
        }}
      />
    );
  }
  return <Report read={read.data} />;
}

export function QaConfigurationPage() {
  const me = useSuspenseQuery(meQuery).data;
  const allowed = me.can.manage_org || me.can.read_audit;
  usePageTitle(allowed ? undefined : "Not allowed");
  // Asked only of those it's for: anyone else is told who it's for, without a request.
  if (!allowed) return <Refused />;
  return <Reading />;
}
