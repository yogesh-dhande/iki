/**
 * An import's page (ADR 0096): what Iki found when it checked the bundle, and the plan for
 * each entity and person, before anything changes; then applying it, or discarding it.
 */

import { unwrap, type Schemas } from "@ikisci/sdk";
import { useInfiniteQuery, useQuery } from "@tanstack/react-query";
import { Link, useParams } from "@tanstack/react-router";
import { useId, useState, type SubmitEvent } from "react";

import { iki, problemOf, queryClient, useApiMutation, type Project } from "../api";
import { useRefreshWhenDone } from "../refreshed-when";
import { formatDateTime, formatSize } from "../entities";
import { required, useForm } from "../forms";
import { usePageTitle } from "../layout";
import {
  Badge,
  Button,
  ConfirmDialog,
  Loading,
  ProblemAlert,
  RelativeTime,
  SelectField,
  TextField,
  useMessages,
} from "../ui";
import { useProject } from "../project";
import {
  importQuery,
  peopleQuery,
  PlanReplaced,
  planResponse,
  plannedQuery,
  PlanWarnings,
  type Action,
  type Import,
} from "./project-imports";

type Person = Schemas["ImportPersonOut"];
import { BUNDLE_IMPORT_STATE } from "../status-words";

const ACTIONS: Record<Action, string> = {
  new: "New",
  update: "Newer revisions",
  skip: "Here already",
  conflict: "Conflict",
};

const WHY_OUTSIDE: Record<Schemas["OutsideRef"]["why"], string> = {
  "another-project": "in another project there",
  history: "named only by earlier revisions",
  ledger:
    "in another project there, named only by a ledger: its rows are completed when that project is imported here",
  purged: "its plugin was purged there",
  run: "only a run read it: the run’s record keeps it",
  unfinished: "a run that hadn’t finished there, so it stays there",
  unreadable: "the exporter couldn’t read it",
};

/** What a line of the plan's outside list calls what it names. */
function OutsideName({ item }: { item: Schemas["OutsideRef"] }) {
  const shown = item.kind === "file" ? item.name : item.hrid;
  const named = shown ?? <code>{item.id}</code>;
  if (item.kind === "file") return <>File {named}</>;
  if (item.kind === "run") return <>Run {named}</>;
  return (
    <>
      {named}
      {item.type ? (
        <>
          {" "}
          <code>{item.type}</code>
        </>
      ) : null}
      {item.revision ? `, revision ${String(item.revision)}` : ""}
    </>
  );
}

function plural(count: number, one: string, many: string): string {
  return `${count.toLocaleString()} ${count === 1 ? one : many}`;
}

export function ImportPage() {
  const project = useProject();
  const { importId } = useParams({ from: "/projects/$slug/imports/$importId" });
  const found = useQuery(importQuery(importId));
  // Once it's applied, the project's counts and lists show what it brought.
  useRefreshWhenDone(found.data ? found.data.state === "applied" : undefined, "import applied");
  usePageTitle(found.data ? `Import of ${found.data.name} · ${project.name}` : project.name);
  const back = (
    <p className="eyebrow">
      <Link to="/projects/$slug/settings/" params={{ slug: project.slug }}>
        Settings
      </Link>
    </p>
  );
  if (!project.can.import_bundles) {
    return (
      <section className="card">
        <p>Only an Org Admin who is also the project’s Admin can import into it.</p>
      </section>
    );
  }
  if (found.isPending) return <Loading label="Loading the import…" />;
  if (found.isError) {
    return (
      <>
        {back}
        <ProblemAlert problem={problemOf(found.error)} />
      </>
    );
  }
  const made = found.data;
  // Planning again, it still carries the plan it had: that plan is out of date, so neither it
  // nor its pages show until the new one is planned.
  const planning = made.state === "uploading" || made.state === "planning";
  return (
    <>
      {back}
      <h2>
        Import of {made.name}{" "}
        <Badge muted={made.state !== "planned"}>{BUNDLE_IMPORT_STATE[made.state]}</Badge>
      </h2>
      {made.state === "scanning" ? <Loading label="Scanning the bundle…" /> : null}
      {planning ? <Loading label="Iki is checking the bundle and planning the import…" /> : null}
      {made.state === "applying" ? (
        <Loading label="Iki is importing it: everything at once, or nothing…" />
      ) : null}
      {made.error ? (
        <div className="alert alert-error" role="alert">
          <p>{made.error}</p>
        </div>
      ) : null}
      {made.state === "applied" ? <Applied made={made} /> : null}
      <Source made={made} />
      {made.plan && !planning ? <Plan made={made} plan={made.plan} /> : null}
      {made.planned_at &&
      made.plan?.applicable &&
      (made.state === "planned" || made.state === "failed") ? (
        <Apply
          key={`${made.id}/${made.planned_at}`}
          made={made}
          plannedAt={made.planned_at}
          plan={made.plan}
          project={project}
        />
      ) : null}
      <Discard made={made} project={project} />
    </>
  );
}

function Source({ made }: { made: Import }) {
  const source = made.source;
  return (
    <section className="card">
      <h3 className="section-title">The bundle</h3>
      <dl className="summary import-source">
        <dt>Uploaded</dt>
        <dd>
          By {made.requested_by.name} <RelativeTime value={made.created_at} />
        </dd>
        <dt>Archive</dt>
        <dd>
          {formatSize(made.size)}, SHA-256 <code>{made.sha256}</code>
        </dd>
        {source ? (
          <>
            <dt>From</dt>
            <dd>
              {made.trusted_as ? `${made.trusted_as}, a trusted deployment` : source.deployment}
              {source.url ? (
                <>
                  {" "}
                  (<span className="muted">{source.url}</span>)
                </>
              ) : null}
              , on Iki {source.iki}
            </dd>
            <dt>Exported</dt>
            <dd>
              By {source.exported_by["name"]} ({source.exported_by["email"]}){" "}
              <RelativeTime value={source.exported_at} />, from {source.project["team"]} /{" "}
              {source.project["name"]}
            </dd>
            <dt>What</dt>
            <dd>{source.selection}</dd>
            <dt>Why</dt>
            <dd className="preserve-lines">{source.reason}</dd>
          </>
        ) : null}
      </dl>
    </section>
  );
}

function Plan({ made, plan }: { made: Import; plan: Schemas["ImportPlan"] }) {
  const c = plan.counts;
  // Once applied, the plan is what it did: the same counts, said in the past.
  const done = made.state === "applied";
  // What to check first, said apart from what keeps it from being applied: never a blocker.
  const warnings = plan.warnings ?? [];
  const get = (n: number) =>
    done ? `${n.toLocaleString()} of them got` : plural(n, "of them gets", "of them get");
  return (
    <>
      <section className="card">
        <h3 className="section-title">{done ? "What it imported" : "The plan"}</h3>
        {done ? null : plan.problems.length ? (
          <div className="alert alert-warning" role="status">
            <p>It can’t be imported as it is:</p>
            <ul>
              {plan.problems.map((p) => (
                <li key={p}>{p}</li>
              ))}
            </ul>
          </div>
        ) : (
          <div className="alert alert-success" role="status">
            <p>Nothing in it conflicts with what’s here: it can be imported as planned.</p>
          </div>
        )}
        {!done && warnings.length ? (
          <PlanWarnings
            heading="h4"
            lead="These don’t keep it from being imported:"
            items={warnings.map((w) => ({ key: w, text: w }))}
          />
        ) : null}
        <ul className="plain-list">
          <li>
            {plural(c.new, "new entity", "new entities")}
            {c.renumbered ? `, ${get(c.renumbered)} a new HRID` : ""}
          </li>
          <li>
            {done
              ? plural(c.update, "entity got", "entities got")
              : plural(c.update, "entity gets", "entities get")}{" "}
            newer revisions
          </li>
          <li>
            {done
              ? plural(c.skip, "entity was", "entities were")
              : plural(c.skip, "entity is", "entities are")}{" "}
            here already
          </li>
          {done ? null : <li>{plural(c.conflict, "conflict", "conflicts")}</li>}
          <li>
            {plural(c.revisions, "revision", "revisions")} added, with{" "}
            {plural(c.files, "file", "files")}
          </li>
          {c.runs || c.runs_here ? (
            <li>
              {plural(c.runs, "run", "runs")} that made or changed them, with their logs
              {c.runs_renumbered ? `, ${get(c.runs_renumbered)} a new HRID` : ""}
              {c.runs_here
                ? `; ${done ? plural(c.runs_here, "was", "were") : plural(c.runs_here, "is", "are")} here already`
                : ""}
            </li>
          ) : null}
          <li>
            {plural(c.people, "person", "people")} named
            {c.placeholders
              ? `: ${plural(c.placeholders, "new placeholder, for someone", "new placeholders, for people")} ${done ? "who had" : "with"} no confirmed account here`
              : c.people === 1
                ? ", who has an account or an earlier placeholder here"
                : ": each has an account or an earlier placeholder here"}
            {c.mapped ? `; ${plural(c.mapped, "is", "are")} named by the mapping` : ""}
            {!done && c.suggested
              ? `; ${plural(c.suggested, "has", "have")} an address someone here has, unverified: name them in the mapping if it’s them`
              : ""}
          </li>
        </ul>
      </section>
      {made.state !== "discarded" ? (
        <>
          <Entities made={made} />
          <People made={made} />
        </>
      ) : null}
      <Types plan={plan} />
      {plan.outside.count ? <Outside plan={plan} /> : null}
      {plan.waiting?.count ? <Waiting waiting={plan.waiting} done={done} /> : null}
      {plan.completes?.count || plan.completes?.conflicts ? (
        <Completes completes={plan.completes} done={done} />
      ) : null}
      {Object.keys(plan.not_carried ?? {}).length ? (
        <NotCarried notCarried={plan.not_carried ?? {}} />
      ) : null}
      {plan.signing_keys.length ? <SigningKeys made={made} plan={plan} /> : null}
    </>
  );
}

function Entities({ made }: { made: Import }) {
  const [action, setAction] = useState<Action | "">("");
  const list = useInfiniteQuery(plannedQuery(made, action || undefined));
  const rows = list.data?.pages.flatMap((p) => p.items) ?? [];
  return (
    <section className="card">
      <h3 className="section-title">Entities</h3>
      <SelectField
        label="Show"
        value={action}
        onChange={setAction}
        options={[
          { value: "", label: "All of them" },
          ...(Object.entries(ACTIONS) as [Action, string][]).map(([value, label]) => ({
            value,
            label,
          })),
        ]}
      />
      <PageState list={list} pending="Loading the plan…" />
      {rows.length ? (
        <table className="table import-table">
          <thead>
            <tr>
              <th scope="col">Entity</th>
              <th scope="col">Here as</th>
              <th scope="col">{made.state === "applied" ? "What happened" : "What happens"}</th>
            </tr>
          </thead>
          <tbody>
            {rows.map((row) => (
              <tr key={row.id}>
                <td>
                  {row.hrid}
                  {row.title !== row.hrid ? <span className="muted"> {row.title}</span> : null}
                  <br />
                  <span className="muted">
                    <code>{row.type}</code>, {plural(row.revisions, "revision", "revisions")}
                  </span>
                </td>
                <td>
                  {made.state === "applied" &&
                  row.hrid_here &&
                  (row.action === "new" || row.action === "update") ? (
                    <Link to="/entities/$ref/" params={{ ref: row.hrid_here }}>
                      {row.hrid_here}
                    </Link>
                  ) : (
                    row.hrid_here || <span className="muted">A new HRID</span>
                  )}
                </td>
                <td>
                  <Badge muted={row.action !== "conflict"}>{ACTIONS[row.action]}</Badge>
                  {row.action === "update"
                    ? ` ${plural(row.adds, "revision", "revisions")} added`
                    : ""}
                  {row.why ? <p className="muted">{row.why}</p> : null}
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      ) : list.isSuccess ? (
        <p className="muted">None.</p>
      ) : null}
      {list.hasNextPage ? (
        <div className="actions">
          <Button
            busy={list.isFetchingNextPage}
            busyText="Loading…"
            onClick={() => void list.fetchNextPage()}
          >
            Show more
          </Button>
        </div>
      ) : null}
    </section>
  );
}

const MATCHED_BY: Record<NonNullable<Person["matched_by"]>, string> = {
  here: "The same account",
  imported: "From an earlier import",
  external_id: "Their ID at their identity provider",
  user_name: "Their sign-in name",
  email: "A verified email address",
  address: "The same service account",
  mapping: "Confirmed by the mapping",
};

/** The rule that says who they are here. A mapping confirms an account whose address
 * matches, and only then names no claim address. For anyone else it names who their
 * placeholder is reserved for (ADR 0382), and the import's page says so once it's claimed. */
function matchedBy(person: Person): string | null {
  if (!person.matched_by) return null;
  if (person.matched_by === "mapping" && person.claimable_by) {
    return person.placeholder ? "Named in the mapping" : "Named in the mapping, claimed since";
  }
  return MATCHED_BY[person.matched_by];
}

/** Whether someone has claimed the placeholder the plan had for them, so its reason is what
 * was so then: only a placeholder has a claim address, or no rule that says who it is. */
function claimed(person: Person): boolean {
  return (
    person.user !== null &&
    !person.placeholder &&
    (person.claimable_by !== "" || person.matched_by === null)
  );
}

function People({ made }: { made: Import }) {
  const list = useInfiniteQuery(peopleQuery(made));
  const rows = list.data?.pages.flatMap((p) => p.items) ?? [];
  const done = made.state === "applied";
  return (
    <section className="card">
      <h3 className="section-title">People</h3>
      <p className="muted">
        Their records keep who made each change, as it was recorded. Someone here is them when their
        identity provider gave them the same ID, or verified the same email address there and here;
        anyone else becomes a placeholder who can’t sign in, until the person it stands for does.
        The mapping can confirm a matching address, or say which address can claim a placeholder.
      </p>
      <PageState list={list} />
      {rows.length ? (
        <table className="table import-table">
          <thead>
            <tr>
              <th scope="col">Name</th>
              <th scope="col">Email address</th>
              <th scope="col">Here</th>
            </tr>
          </thead>
          <tbody>
            {rows.map((p) => (
              <tr key={p.id}>
                <td>
                  {p.name}
                  {p.kind === "service" ? <span className="muted"> (service account)</span> : null}
                </td>
                <td>
                  {p.email}
                  {p.kind === "person" ? (
                    <>
                      <br />
                      <span className="muted">
                        {p.email_verified
                          ? "Verified where it’s from"
                          : p.email_typed
                            ? "Typed on a personal install, not verified"
                            : "Not verified where it’s from"}
                      </span>
                    </>
                  ) : null}
                </td>
                <td>
                  {p.user && !p.placeholder ? (
                    p.user.name
                  ) : (
                    <span className="muted">{done ? "Their placeholder" : "A placeholder"}</span>
                  )}{" "}
                  {p.matched_by ? <Badge muted>{matchedBy(p)}</Badge> : null}
                  {p.placeholder && p.claimable_by ? (
                    <p className="muted">Reserved for {p.claimable_by}</p>
                  ) : null}
                  {p.why ? (
                    <p className="muted">
                      {claimed(p) ? "When planned: " : ""}
                      {p.why}
                    </p>
                  ) : null}
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      ) : null}
      {list.hasNextPage ? (
        <div className="actions">
          <Button
            busy={list.isFetchingNextPage}
            busyText="Loading…"
            onClick={() => void list.fetchNextPage()}
          >
            Show more
          </Button>
        </div>
      ) : null}
      <PeopleMapping made={made} />
    </section>
  );
}

/** The reviewed email mapping (ADR 0382): it confirms a matching address no identity
 * provider vouched for, such as a personal install's owner's, or names the address that can
 * claim a placeholder. Changing it plans the import again. */
function PeopleMapping({ made }: { made: Import }) {
  const id = useId();
  const { say } = useMessages();
  const [error, setError] = useState("");
  const mapping = made.people_mapping;
  // A move's projects share the move's mapping (ADR 0380): it's changed on the move.
  const editable = !made.move && (made.state === "planned" || made.state === "failed");
  const send = useApiMutation(async (file: File | null) => {
    const planning = file
      ? unwrap(
          await iki.PUT("/api/v1/imports/{import_id}/people-mapping", {
            params: { path: { import_id: made.id } },
            body: { csv: await file.text(), name: file.name },
          }),
        )
      : unwrap(
          await iki.DELETE("/api/v1/imports/{import_id}/people-mapping", {
            params: { path: { import_id: made.id } },
          }),
        );
    // Planning again: the old plan's pages go, and the new plan's are read once it's planned.
    queryClient.setQueryData(importQuery(made.id).queryKey, planning);
    return planning;
  });
  function change(file: File | null) {
    setError("");
    send.mutate(file, {
      onSuccess: () => {
        say(
          file
            ? `Planning the import again with ${file.name}.`
            : "Planning the import again without a mapping.",
        );
      },
      onError: (failed) => {
        const problem = problemOf(failed);
        const details = (problem.errors ?? []).map((e) => e.detail).join(" ");
        setError(details ? details : problem.detail);
      },
    });
  }
  if (!mapping && !editable && !made.move) return null;
  return (
    <div className="stack">
      <h4>Email mapping</h4>
      {mapping ? (
        <p>
          {mapping.name || "A mapping"}: {plural(mapping.entries.length, "line", "lines")}, given{" "}
          <RelativeTime value={mapping.at} />.
        </p>
      ) : null}
      {made.move ? (
        <p className="muted">
          It’s the mapping of the{" "}
          <Link to="/admin/moves/$moveId/" params={{ moveId: made.move }}>
            move
          </Link>{" "}
          this import is part of, for all its projects: change it there.
        </p>
      ) : null}
      {editable ? (
        <>
          <div className={error ? "field field-invalid" : "field"}>
            <label htmlFor={`${id}-mapping`}>
              {mapping ? "Replace the mapping" : "Upload a mapping"}
            </label>
            <input
              id={`${id}-mapping`}
              type="file"
              accept=".csv,text/csv"
              disabled={send.isPending}
              aria-invalid={error ? "true" : undefined}
              aria-describedby={error ? `${id}-error` : `${id}-help`}
              onChange={(event) => {
                const chosen = event.target.files?.[0];
                event.target.value = "";
                if (chosen) change(chosen);
              }}
            />
            {error ? (
              <p className="field-error" id={`${id}-error`}>
                {error}
              </p>
            ) : (
              <p className="field-help" id={`${id}-help`}>
                A CSV file whose first line is <code>source,target</code>: each source is an email
                address or person ID from the bundle, and each target their email address here. If
                the two addresses match and that address has an account here, the mapping confirms
                that the account is theirs. Otherwise their records stay under a placeholder, and
                the target is the address that can claim it. Iki plans the import again with it.
              </p>
            )}
          </div>
          {mapping ? (
            <div className="actions">
              <Button
                busy={send.isPending}
                busyText="Removing…"
                onClick={() => {
                  change(null);
                }}
              >
                Remove the mapping
              </Button>
            </div>
          ) : null}
        </>
      ) : null}
    </div>
  );
}

/** A plan list's loading and errors. A page of a plan that has been replaced isn't an
 * error: the page goes on to show the current plan. */
function PageState({
  list,
  pending,
}: {
  list: { isPending: boolean; error: Error | null };
  pending?: string;
}) {
  if (list.error instanceof PlanReplaced) return <Loading label="Loading the current plan…" />;
  if (list.error) return <ProblemAlert problem={problemOf(list.error)} />;
  return pending && list.isPending ? <Loading label={pending} /> : null;
}

function Types({ plan }: { plan: Schemas["ImportPlan"] }) {
  return (
    <section className="card">
      <h3 className="section-title">Types</h3>
      <table className="table import-table">
        <thead>
          <tr>
            <th scope="col">Type</th>
            <th scope="col">Plugin</th>
            <th scope="col">Schema version</th>
          </tr>
        </thead>
        <tbody>
          {plan.types.map((t) => (
            <tr key={t.type}>
              <td>
                <code>{t.type}</code>
              </td>
              <td>{t.plugin}</td>
              <td>
                {t.schema_version} in the bundle,{" "}
                {t.here === null ? "not here" : `${String(t.here)} here`}
              </td>
            </tr>
          ))}
        </tbody>
      </table>
    </section>
  );
}

function Outside({ plan }: { plan: Schemas["ImportPlan"] }) {
  const o = plan.outside;
  return (
    <section className="card">
      <h3 className="section-title">What it refers to, outside it</h3>
      <p className="muted">
        It refers to {plural(o.count, "record, file or run", "records, files and runs")} it doesn’t
        carry: records its values name, and records, files and runs its notebooks name.{" "}
        {plural(o.here, "is", "are")} here; references to the others point to nothing here until
        they’re imported too. A file or run only a notebook names doesn’t hold the import up: the
        notebook shows it once it’s here.
      </p>
      <ul className="plain-list">
        {o.first.map((item) => (
          <li key={item.id}>
            <OutsideName item={item} />: {WHY_OUTSIDE[item.why]}
            {item.here ? ", and here" : ", not here"}
          </li>
        ))}
      </ul>
      {o.count > o.first.length ? (
        <p className="muted">And {(o.count - o.first.length).toLocaleString()} more.</p>
      ) : null}
    </section>
  );
}

/** What joins its records to another project's (ADR 0378), such as a request sent to a
 * core, that waits for that project: written once it's imported here too, whatever order the
 * projects come in. Once applied, each row says whether that has happened. */
function Waiting({ waiting: w, done }: { waiting: Schemas["ImportWaiting"]; done: boolean }) {
  const completed = w.completed;
  return (
    <section className="card">
      <h3 className="section-title">Waiting for other projects</h3>
      <p className="muted">
        {plural(w.count, "row joins", "rows join")} its records to another project’s.{" "}
        {done
          ? completed === w.count
            ? "Each was added once the project it waited for was imported here too."
            : `${completed ? `${plural(completed, "was", "were")} added since, once the project it waited for was imported here too; the rest are` : "They weren’t added yet: each is"} added when the project it waits for is imported here, in any order.`
          : "They aren’t added yet: each is added when the project it waits for is imported here too, in any order."}{" "}
        Nothing is lost meanwhile, and {done ? "it didn’t" : "it doesn’t"} stop the import.
      </p>
      <ul className="plain-list">
        {w.first.map((row) => (
          <li key={`${row.member}:${row.label}`}>
            {row.label}:{" "}
            {row.state === "completed" ? (
              <>added{row.ended_at ? ` ${formatDateTime(row.ended_at)}` : ""}</>
            ) : row.state === "abandoned" ? (
              "a later import of it waits instead"
            ) : (
              <>
                waits for{" "}
                {row.project ? (
                  <>
                    {row.project.name} (<code>{row.project.slug}</code>)
                  </>
                ) : (
                  row.entities.join(", ")
                )}
                {row.why ? <span className="muted">. {row.why}</span> : null}
              </>
            )}
          </li>
        ))}
      </ul>
      {w.count > w.first.length ? (
        <p className="muted">And {(w.count - w.first.length).toLocaleString()} more.</p>
      ) : null}
    </section>
  );
}

/** What earlier imports left waiting for this one's project or records (ADR 0378), which
 * importing it adds, and any that would still wait because what's here differs. */
function Completes({
  completes: c,
  done,
}: {
  completes: Schemas["ImportCompletes"];
  done: boolean;
}) {
  return (
    <section className="card">
      <h3 className="section-title">What earlier imports left waiting</h3>
      <p className="muted">
        {c.count
          ? `${done ? "Importing it added" : "Importing it adds"} ${plural(c.count, "row", "rows")} earlier imports left waiting for what it brings.`
          : null}{" "}
        {c.conflicts
          ? `${plural(c.conflicts, "row", "rows")} ${done ? "still waits" : "would still wait"}: what’s here differs from ${c.conflicts === 1 ? "it" : "them"}, and Iki doesn’t merge. That doesn’t stop the import.`
          : null}
      </p>
      <ul className="plain-list">
        {c.first.map((row) => (
          <li key={`${row.import_id}:${row.member}:${row.label}`}>
            {row.label}
            {row.completes ? null : <span className="muted">: still waits. {row.why}</span>}
          </li>
        ))}
      </ul>
      {c.count + c.conflicts > c.first.length ? (
        <p className="muted">
          And {(c.count + c.conflicts - c.first.length).toLocaleString()} more.
        </p>
      ) : null}
    </section>
  );
}

/** What the project had where it's from that its bundle doesn't carry, so nobody takes the
 * move for more than it was (ADR 0378): rows its own imports there left waiting for other
 * projects, and any table no bundle carries yet. */
function NotCarried({ notCarried }: { notCarried: Record<string, number> }) {
  return (
    <section className="card">
      <h3 className="section-title">What stays where it’s from</h3>
      <p className="muted">The project had these there, and its bundle doesn’t carry them.</p>
      <ul className="plain-list">
        {Object.entries(notCarried).map(([table, count]) => (
          <li key={table}>
            {table === "iki_bundles.WaitingRow" ? (
              <>
                {plural(count, "row", "rows")} its imports there left waiting for other projects,
                not completed there yet
              </>
            ) : (
              <>
                {count.toLocaleString()} of <code>{table}</code>
              </>
            )}
          </li>
        ))}
      </ul>
    </section>
  );
}

/** The signing keys it brings that aren't trusted here yet: who each signs for, and
 * whether the deployment it's from vouches for another's. */
function SigningKeys({ made, plan }: { made: Import; plan: Schemas["ImportPlan"] }) {
  const from = made.trusted_as || "the deployment it’s from";
  return (
    <section className="card">
      <h3 className="section-title">Signing keys it brings</h3>
      <p className="muted">
        {made.state === "applied"
          ? "Its electronic signatures were checked with these keys, which this deployment now trusts for them. Each is in the audit log."
          : "Its electronic signatures are checked with these keys, which this deployment doesn’t trust yet. Importing trusts each for the signatures it brings, and records that in the audit log."}
      </p>
      <ul className="plain-list">
        {plan.signing_keys.map((k) => (
          <li key={k.key}>
            <code>{k.key}</code>:{" "}
            {k.source ? `${k.deployment}’s own` : `${k.deployment}’s, vouched for by ${from}`}
          </li>
        ))}
      </ul>
    </section>
  );
}

function Applied({ made }: { made: Import }) {
  return (
    <section className="card">
      <h3 className="section-title">Imported</h3>
      <dl className="summary">
        <dt>By</dt>
        <dd>
          {made.applied_by?.name ?? "Someone"}{" "}
          {made.applied_at ? <RelativeTime value={made.applied_at} /> : null}
        </dd>
        <dt>Why</dt>
        <dd>{made.reason}</dd>
      </dl>
      <p className="muted">
        Each entity it made, or added revisions to, says on its page where it’s from.
      </p>
    </section>
  );
}

function Apply({
  made,
  plannedAt,
  plan,
  project,
}: {
  made: Import;
  plannedAt: string;
  plan: NonNullable<Import["plan"]>;
  project: Project;
}) {
  const { say } = useMessages();
  const [reason, setReason] = useState("");
  const [asking, setAsking] = useState(false);
  const apply = useApiMutation(async (why: string) =>
    planResponse(
      made.id,
      await iki.POST("/api/v1/imports/{import_id}/apply", {
        params: { path: { import_id: made.id } },
        body: { reason: why, planned_at: plannedAt },
      }),
    ),
  );
  // While asking, the dialog shows what went wrong.
  const form = useForm(asking ? null : apply.error, apply.isPending);
  const c = plan.counts;

  function submit(event: SubmitEvent<HTMLFormElement>) {
    event.preventDefault();
    if (!form.validate({ reason: required(reason, "Say why you’re importing it.") })) return;
    setAsking(true);
  }

  return (
    <section className="card">
      <h3 className="section-title">Import</h3>
      <p>
        Iki imports it whole, or nothing of it, and checks the plan again first: if anything here
        changed since, it shows you the new plan instead.
      </p>
      {form.alert}
      <form {...form.props} onSubmit={submit}>
        <TextField
          label="Why"
          value={reason}
          onChange={setReason}
          error={form.errors["reason"]}
          maxLength={2000}
          help="Such as “Moving the kinase work to production”. The import and the audit log keep it."
        />
        <Button type="submit" variant="primary">
          Import
        </Button>
      </form>
      <ConfirmDialog
        isOpen={asking}
        title={`Import into ${project.name}?`}
        confirmLabel="Import"
        confirmVariant="primary"
        busy={apply.isPending}
        problem={apply.error ? problemOf(apply.error) : undefined}
        onCancel={() => {
          setAsking(false);
        }}
        onConfirm={() => {
          apply.mutate(reason.trim(), {
            onSuccess: () => {
              setAsking(false);
              setReason("");
              say(`Importing ${made.name} into ${project.name}.`);
            },
            onError: (error) => {
              if (error.code === "stale_plan") {
                setAsking(false);
                say(error.problem.detail);
              }
            },
          });
        }}
      >
        <p>
          {plural(c.new, "new entity", "new entities")} and {plural(c.update, "entity", "entities")}{" "}
          with newer revisions, from {made.trusted_as || "another deployment"}.
          {c.placeholders
            ? ` ${plural(c.placeholders, "placeholder is", "placeholders are")} added for people with no confirmed account here.`
            : ""}
        </p>
        <p>What it imports stays, with its history: it can’t be undone.</p>
      </ConfirmDialog>
    </section>
  );
}

function Discard({ made, project }: { made: Import; project: Project }) {
  const { say } = useMessages();
  const [asking, setAsking] = useState(false);
  const discard = useApiMutation(async () => {
    unwrap(
      await iki.DELETE("/api/v1/imports/{import_id}", {
        params: { path: { import_id: made.id } },
      }),
    );
  });
  if (made.state === "applying" || made.state === "applied" || made.state === "discarded") {
    return null;
  }
  return (
    <section className="card">
      <h3 className="section-title">Discard</h3>
      <p>
        Discards the plan and imports nothing. The uploaded bundle is removed under this project’s
        retention rules. The record of this import stays.
      </p>
      <Button
        variant="danger"
        onClick={() => {
          setAsking(true);
        }}
      >
        Discard import
      </Button>
      <ConfirmDialog
        isOpen={asking}
        title={`Discard ${made.name}?`}
        confirmLabel="Discard import"
        busy={discard.isPending}
        problem={discard.error ? problemOf(discard.error) : undefined}
        onCancel={() => {
          setAsking(false);
        }}
        onConfirm={() => {
          discard.mutate(undefined, {
            onSuccess: () => {
              setAsking(false);
              say(`Discarded the import of ${made.name} into ${project.name}.`);
            },
          });
        }}
      >
        <p>Nothing from it is imported. To import it later, upload it again.</p>
      </ConfirmDialog>
    </section>
  );
}
