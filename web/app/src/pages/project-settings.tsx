import { unwrap, type Schemas } from "@ikisci/sdk";
import { useQuery, useSuspenseQuery } from "@tanstack/react-query";
import { Link, useNavigate } from "@tanstack/react-router";
import { useEffect, useRef, useState, type SubmitEvent } from "react";

import { fieldErrors, iki, meQuery, problemOf, useApiMutation, type Project } from "../api";
import { APP_TYPE, dashboardChoicesQuery, dashboardQuery } from "../apps";
import { TimeZonePicker, zoneLabel } from "../calendar";
import { formatDateTime } from "../entities";
import { required, useForm } from "../forms";
import { usePageTitle } from "../layout";
import { registriesQuery, REGISTRY_SETTINGS } from "../registries";
import { startersQuery } from "../starters";
import {
  Badge,
  Button,
  CheckboxField,
  ConfirmDialog,
  Loading,
  ProblemAlert,
  SelectField,
  TextField,
  useMessages,
} from "../ui";
import { Exports } from "./project-exports";
import { Imports } from "./project-imports";
import { Intake } from "./project-intake";
import { NotificationPolicy } from "./project-notification-policy";
import { useProject } from "../project";

function usePatchProject(project: Project) {
  return useApiMutation(
    async (
      patch:
        | {
            name?: string;
            description?: string;
            archived?: boolean;
            allow_sharing?: boolean;
            registry?: string;
            time_zone?: string;
          }
        // Switching regulated corrections is sent on its own, with its reason.
        | { regulated: boolean; reason: string },
    ) =>
      unwrap(
        await iki.PATCH("/api/v1/projects/{project_id}", {
          params: { path: { project_id: project.id } },
          // Only a regulated switch sends a reason: Iki reads which fields a patch names, and
          // an Org Admin's registry choice names only its registry. The schema types the
          // reason as always sent, since it has a default.
          body: patch as Schemas["ProjectPatch"],
        }),
      ),
  );
}

export function ProjectSettings() {
  const project = useProject();
  usePageTitle(`Settings · ${project.name}`);
  if (!project.can.manage) {
    return (
      <div className="columns">
        <section className="card">
          <p>
            Only the project’s Admins can change its{" "}
            {project.can.change_registry || project.can.change_regulated ? "other " : ""}
            settings.
          </p>
        </section>
        {project.can.change_registry ? <RegistrySetting project={project} /> : null}
        <TimeZone project={project} />
        <Regulated project={project} />
        {project.can.read ? <Intake project={project} /> : null}
        {project.can.read ? <Starters project={project} /> : null}
      </div>
    );
  }
  return (
    <div className="columns">
      <Details project={project} />
      <RegistrySetting project={project} />
      <TimeZone project={project} />
      <Regulated project={project} />
      <Dashboard project={project} />
      <Sharing project={project} />
      <NotificationPolicy project={project} />
      <Intake project={project} />
      <Starters project={project} />
      {project.can.export ? <Exports project={project} /> : null}
      {project.can.import_bundles && !project.archived ? <Imports project={project} /> : null}
      {project.archived ? <Restore project={project} /> : <Archive project={project} />}
    </div>
  );
}

function Details({ project }: { project: Project }) {
  const navigate = useNavigate();
  const { say } = useMessages();
  const [name, setName] = useState(project.name);
  const [description, setDescription] = useState(project.description);
  const save = usePatchProject(project);
  const form = useForm(save.error, save.isPending);

  function submit(event: SubmitEvent<HTMLFormElement>) {
    event.preventDefault();
    if (!form.validate({ name: required(name, "Enter a name for the project.") })) return;
    save.mutate(
      { name: name.trim(), description },
      {
        onSuccess: () => {
          void navigate({ to: "/projects/$slug/", params: { slug: project.slug } }).then(() => {
            say("Saved.");
          });
        },
      },
    );
  }

  return (
    <section className="card">
      <h2 className="section-title">Details</h2>
      {project.archived ? (
        <p className="muted">Restore the project to change its details.</p>
      ) : (
        <>
          {form.alert}
          <form {...form.props} onSubmit={submit}>
            <TextField
              label="Project name"
              value={name}
              onChange={setName}
              error={form.errors["name"]}
              maxLength={100}
            />
            <TextField
              label="Description"
              value={description}
              onChange={setDescription}
              error={form.errors["description"]}
              maxLength={2000}
              optional
              multiline
            />
            <Button type="submit" variant="primary" busy={save.isPending} busyText="Saving…">
              Save
            </Button>
          </form>
        </>
      )}
    </section>
  );
}

const TIME_ZONE_USE =
  "Iki uses this time zone for expiry, retest, and other date checks in this project.";

/** The project's time zone (DA-S-5): a date such as a lot's expiry turns at midnight there.
 * Its Admins change it; everyone else sees it. */
function TimeZone({ project }: { project: Project }) {
  const { say } = useMessages();
  const [picked, setPicked] = useState<string | null | undefined>(undefined);
  const zone = picked === undefined ? project.time_zone : picked;
  const save = usePatchProject(project);
  const form = useForm(save.error, save.isPending);
  if (!project.can.manage || project.archived) {
    return (
      <section className="card">
        <h2 className="section-title">Time zone</h2>
        <p>
          {project.name} is in <strong>{zoneLabel(project.time_zone)}</strong>. {TIME_ZONE_USE}
        </p>
        <p className="muted">
          {project.archived
            ? "Restore the project to change its time zone."
            : "Only the project’s Admins can change it."}
        </p>
      </section>
    );
  }

  function submit(event: SubmitEvent<HTMLFormElement>) {
    event.preventDefault();
    if (!form.validate({ time_zone: zone ? undefined : "Choose a time zone." }) || !zone) return;
    save.mutate(
      { time_zone: zone },
      {
        onSuccess: (changed) => {
          setPicked(undefined);
          say(`${changed.name} judges dates in ${zoneLabel(changed.time_zone)} now.`);
        },
      },
    );
  }

  return (
    <section className="card">
      <h2 className="section-title">Time zone</h2>
      {form.alert}
      <form {...form.props} onSubmit={submit}>
        <TimeZonePicker
          label="Project time zone"
          help={`${TIME_ZONE_USE} A change applies to checks from now on; past decisions keep the date they used.`}
          value={zone}
          onChange={setPicked}
          error={form.errors["time_zone"]}
        />
        <Button
          type="submit"
          variant="primary"
          busy={save.isPending}
          busyText="Saving…"
          disabled={zone === project.time_zone}
        >
          Save
        </Button>
      </form>
    </section>
  );
}

/** What a regulated project asks of every correction (ADR 0392). */
const REGULATED_USE = "Every correction needs a reason.";

/**
 * Whether the project is regulated (ADR 0392): then every correction to any of its records
 * needs a reason, whatever the record's type or review flow. Its Admins turn it on, and only
 * an Org Admin turns it off, each with a reason. A starter's Research flow leaves it as it
 * is, and nothing already recorded changes either way.
 */
function Regulated({ project }: { project: Project }) {
  const { say } = useMessages();
  const [confirming, setConfirming] = useState(false);
  const [reason, setReason] = useState("");
  const [missing, setMissing] = useState(false);
  const save = usePatchProject(project);
  const on = project.regulated;
  const problem = save.error ? problemOf(save.error) : undefined;
  const refused = fieldErrors(problem)["reason"];
  // Focus goes to the reason it needs, as a form's first problem takes it.
  const field = useRef<HTMLDivElement>(null);
  const [asked, setAsked] = useState(0);
  useEffect(() => {
    if (asked || refused) field.current?.querySelector<HTMLElement>("textarea")?.focus();
  }, [asked, refused, problem]);
  const close = () => {
    setConfirming(false);
    setReason("");
    setMissing(false);
    save.reset();
  };
  const who = project.regulated_changed_by;
  const when = project.regulated_changed_at;
  const changed = who ? (
    <p className="muted">
      {on ? "Turned on" : "Turned off"} by {who.name}
      {when ? (
        <>
          , <time dateTime={when}>{formatDateTime(when)}</time>
        </>
      ) : null}
      .
    </p>
  ) : null;
  let change: React.ReactNode;
  if (project.archived) {
    change = <p className="muted">Restore the project to change it.</p>;
  } else if (!project.can.change_regulated) {
    change = (
      <p className="muted">
        {on
          ? "Only an Org Admin can turn it off."
          : "The project’s Admins can turn it on. Only an Org Admin can turn it off again."}
      </p>
    );
  } else {
    change = (
      <Button
        variant={on ? "danger" : "primary"}
        onClick={() => {
          save.reset();
          setConfirming(true);
        }}
      >
        {on ? "Turn off regulated corrections" : "Turn on regulated corrections"}
      </Button>
    );
  }
  return (
    <section className="card">
      <h2 className="section-title">Regulated corrections</h2>
      {on ? (
        <p>
          {project.name} is <strong>regulated</strong>. {REGULATED_USE} That’s changing or clearing
          a saved value on any of its records, whatever their review flow, and archiving or
          restoring one. Filling in an empty field doesn’t need one.
        </p>
      ) : (
        <p>
          {project.name} isn’t regulated. A correction needs a reason only where the record’s review
          flow asks for one, such as Regulated QC.
        </p>
      )}
      {on ? (
        <p className="muted">Choosing a Research flow in a starter doesn’t turn this off.</p>
      ) : null}
      {changed}
      {change}
      <ConfirmDialog
        isOpen={confirming}
        title={
          on
            ? `Turn off regulated corrections in ${project.name}?`
            : `Make ${project.name} regulated?`
        }
        confirmLabel={on ? "Turn it off" : "Make it regulated"}
        confirmVariant={on ? "danger" : "primary"}
        busy={save.isPending}
        problem={problem && !refused ? problem : undefined}
        onCancel={close}
        onConfirm={() => {
          if (!reason.trim()) {
            setMissing(true);
            setAsked((n) => n + 1);
            return;
          }
          save.mutate(
            { regulated: !on, reason: reason.trim() },
            {
              onSuccess: (saved) => {
                close();
                say(
                  saved.regulated
                    ? `${saved.name} is regulated now. ${REGULATED_USE}`
                    : `${saved.name} isn’t regulated now.`,
                );
              },
            },
          );
        }}
      >
        {on ? (
          <>
            <p>
              Corrections from now on won’t need a reason unless the record’s review flow asks for
              one.
            </p>
            <p>
              It doesn’t change its history: every revision and reason already recorded stays as it
              is.
            </p>
          </>
        ) : (
          <>
            <p>
              From now on, every correction to its records needs a reason: changing or clearing a
              saved value, whatever the record’s review flow, and archiving or restoring one.
              Nothing already recorded changes.
            </p>
            <p>Only an Org Admin can turn it off again.</p>
          </>
        )}
        <div ref={field}>
          <TextField
            label="Reason"
            value={reason}
            onChange={(value) => {
              setReason(value);
              setMissing(false);
            }}
            error={
              refused ??
              (missing ? `Give a reason for turning it ${on ? "off" : "on"}.` : undefined)
            }
            maxLength={2000}
            multiline
            help="It’s kept in the project’s history, with your name."
          />
        </div>
      </ConfirmDialog>
    </section>
  );
}

/** The starters its plugins declare to choose its review procedures (ADR 0303), and what's
 * applied. */
function Starters({ project }: { project: Project }) {
  const starters = useQuery(startersQuery(project.id)).data;
  if (!starters?.length) return null;
  return (
    <section className="card">
      <h2 className="section-title">Starters</h2>
      <ul className="rows" aria-label="Starters">
        {starters.map((s) => {
          const flow = s.flows.find((f) => f.id === s.applied?.flow);
          return (
            <li className="row" key={s.id}>
              <div className="row-main">
                <span className="row-title">{s.label}</span>
                <span className="row-meta">{s.description}</span>
              </div>
              <div className="row-tags">
                {s.applied ? (
                  <Badge>Applied: {flow?.label ?? s.applied.flow}</Badge>
                ) : (
                  <Badge muted>Not applied</Badge>
                )}
              </div>
            </li>
          );
        })}
      </ul>
      <p>
        <Link to="/projects/$slug/settings/starters/" params={{ slug: project.slug }}>
          {project.can.manage && !project.archived
            ? "Set it up from a starter"
            : "See its starters and their review flows"}
        </Link>
      </p>
    </section>
  );
}

/** The app the project's page opens with (ADR 0090), for everyone who can read it: one
 * of its apps that isn't about an entity. */
function Dashboard({ project }: { project: Project }) {
  const { say } = useMessages();
  const current = useQuery(dashboardQuery(project.id));
  const choices = useQuery(dashboardChoicesQuery(project.id));
  const [picked, setPicked] = useState<string>();
  const save = useApiMutation(async (hrid: string) => {
    if (hrid) {
      unwrap(
        await iki.PUT("/api/v1/projects/{project_id}/dashboard", {
          params: { path: { project_id: project.id } },
          body: { app: hrid },
        }),
      );
    } else {
      unwrap(
        await iki.DELETE("/api/v1/projects/{project_id}/dashboard", {
          params: { path: { project_id: project.id } },
        }),
      );
    }
  });
  const shown = current.data?.app?.hrid ?? "";
  const value = picked ?? shown;
  let body: React.ReactNode;
  if (current.isError || choices.isError) {
    body = <ProblemAlert problem={problemOf(current.error ?? choices.error)} />;
  } else if (!current.data || !choices.data) {
    body = <Loading label="Finding its apps…" />;
  } else if (project.archived) {
    body = (
      <p className="muted">
        {current.data.app ? `It opens with ${current.data.app.name}. ` : null}Restore the project to
        change it.
      </p>
    );
  } else {
    const hidden = current.data.set_by && !current.data.app;
    body = (
      <>
        {hidden ? (
          <p className="muted">
            The app chosen for it was archived or taken out of the project, so the page shows none.
          </p>
        ) : null}
        {choices.data.length === 0 && !shown ? (
          <p className="muted">
            The project has no apps to show yet. An app lays out grids, viewers and text;{" "}
            <Link
              to="/projects/$slug/entities/new/"
              params={{ slug: project.slug }}
              search={{ type: APP_TYPE }}
            >
              make one
            </Link>
            .
          </p>
        ) : (
          <>
            <ProblemAlert problem={save.error ? problemOf(save.error) : undefined} />
            <form
              onSubmit={(event: SubmitEvent<HTMLFormElement>) => {
                event.preventDefault();
                save.mutate(value, {
                  onSuccess: () => {
                    setPicked(undefined);
                    const app = choices.data.find((a) => a.hrid === value);
                    say(
                      app
                        ? `${project.name}’s page opens with ${app.name} now.`
                        : `${project.name}’s page opens without an app now.`,
                    );
                  },
                });
              }}
            >
              <SelectField
                label="Open the project’s page with"
                value={value}
                onChange={setPicked}
                options={[
                  { value: "", label: "No app" },
                  ...choices.data.map((a) => ({ value: a.hrid, label: `${a.name} (${a.hrid})` })),
                ]}
                help="Everyone who can read the project sees it above its summary. Apps about one entity are tabs on their pages instead."
              />
              <Button
                type="submit"
                variant="primary"
                busy={save.isPending}
                busyText="Saving…"
                disabled={value === shown && !hidden}
              >
                Save
              </Button>
            </form>
          </>
        )}
      </>
    );
  }
  return (
    <section className="card">
      <h2 className="section-title">Dashboard</h2>
      {body}
    </section>
  );
}

/** Whether the project's entities may be shared with other projects (ADR 0067). Turning
 * sharing on lets its data leave the project, so it's confirmed; turning it off isn't. */
function Sharing({ project }: { project: Project }) {
  const { say } = useMessages();
  const [allowed, setAllowed] = useState(project.allow_sharing);
  const [confirming, setConfirming] = useState(false);
  const save = usePatchProject(project);

  function apply() {
    save.mutate(
      { allow_sharing: allowed },
      {
        onSuccess: () => {
          setConfirming(false);
          say(
            allowed
              ? `${project.name}’s entities can be shared with other projects.`
              : `${project.name}’s entities can’t be shared outside it now.`,
          );
        },
      },
    );
  }

  return (
    <section className="card">
      <h2 className="section-title">Sharing</h2>
      {confirming ? null : (
        <ProblemAlert problem={save.error ? problemOf(save.error) : undefined} />
      )}
      <form
        onSubmit={(event: SubmitEvent<HTMLFormElement>) => {
          event.preventDefault();
          if (allowed && !project.allow_sharing) {
            save.reset();
            setConfirming(true);
          } else {
            apply();
          }
        }}
      >
        <CheckboxField
          label="Allow sharing this project’s entities with other projects"
          checked={allowed}
          onChange={setAllowed}
          help="When off, no one can add this project’s entities to another project, or use them in runs there. Use this for partner or CRO data and blinded studies. Entities already shared stay shared until you remove them."
        />
        <Button
          type="submit"
          variant="primary"
          busy={save.isPending && !confirming}
          busyText="Saving…"
          disabled={allowed === project.allow_sharing}
        >
          Save
        </Button>
      </form>
      <ConfirmDialog
        isOpen={confirming}
        title={`Allow sharing ${project.name}’s entities?`}
        confirmLabel="Allow sharing"
        busy={save.isPending}
        problem={save.error ? problemOf(save.error) : undefined}
        onCancel={() => {
          setConfirming(false);
        }}
        onConfirm={apply}
      >
        <p>
          Anyone who can read them will be able to add them to other projects they edit, and use
          them in runs there. Those projects’ members will then be able to read them.
        </p>
      </ConfirmDialog>
    </section>
  );
}

/**
 * The project's registry (ADR 0115): where what it registers gets its IDs. Org Admins
 * choose it while the project has no entities; after that it's fixed.
 */
function RegistrySetting({ project }: { project: Project }) {
  const me = useSuspenseQuery(meQuery).data;
  const { say } = useMessages();
  const can = project.can.change_registry;
  const choices = useQuery({ ...registriesQuery(project.team.id), enabled: can });
  const [picked, setPicked] = useState<string>();
  const save = usePatchProject(project);
  const value = picked ?? project.registry.id;
  const manage = me.can.manage_org ? (
    <p>
      <a href={REGISTRY_SETTINGS}>Manage registries</a>
    </p>
  ) : null;
  const about = (
    <p>
      {project.name} is in the <strong>{project.registry.name}</strong> registry. What it registers,
      such as a compound or a sequence, has one ID there, shared with the registry’s other projects;
      each keeps its own record of it.
    </p>
  );
  if (!can) {
    return (
      <section className="card">
        <h2 className="section-title">Registry</h2>
        {about}
        <p className="muted">
          {me.can.manage_org
            ? "It’s fixed now: a project’s registry can’t change once it has entities."
            : "Org Admins choose a project’s registry, until it has entities. After that, it’s fixed."}
        </p>
        {manage}
      </section>
    );
  }
  let body: React.ReactNode;
  if (choices.isError) {
    body = <ProblemAlert problem={problemOf(choices.error)} />;
  } else if (!choices.data) {
    body = <Loading label="Finding the registries it may use…" />;
  } else if (choices.data.length < 2) {
    body = (
      <p className="muted">
        {project.team.name}’s projects may use no other registry. Org Admins choose which teams use
        each.
      </p>
    );
  } else {
    body = (
      <>
        <ProblemAlert problem={save.error ? problemOf(save.error) : undefined} />
        <form
          onSubmit={(event: SubmitEvent<HTMLFormElement>) => {
            event.preventDefault();
            save.mutate(
              { registry: value },
              {
                onSuccess: (changed) => {
                  setPicked(undefined);
                  say(`${changed.name} is in the ${changed.registry.name} registry now.`);
                },
              },
            );
          }}
        >
          <SelectField
            label="Registry"
            value={value}
            onChange={setPicked}
            options={choices.data.map((r) => ({
              value: r.id,
              label: r.default ? `${r.name} (the default)` : r.name,
            }))}
            help="It can change only while the project has no entities: after its first, it’s fixed."
          />
          <Button
            type="submit"
            variant="primary"
            busy={save.isPending}
            busyText="Saving…"
            disabled={value === project.registry.id}
          >
            Save
          </Button>
        </form>
      </>
    );
  }
  return (
    <section className="card">
      <h2 className="section-title">Registry</h2>
      {about}
      {body}
      {manage}
    </section>
  );
}

function Archive({ project }: { project: Project }) {
  const navigate = useNavigate();
  const { say } = useMessages();
  const [confirming, setConfirming] = useState(false);
  const archive = usePatchProject(project);
  return (
    <section className="card">
      <h2 className="section-title">Archive</h2>
      <p>
        Archiving makes the project read-only and hides it from home pages. Nothing is deleted, and
        you can restore it at any time.
      </p>
      <Button
        variant="danger"
        onClick={() => {
          archive.reset();
          setConfirming(true);
        }}
      >
        Archive project
      </Button>
      <ConfirmDialog
        isOpen={confirming}
        title={`Archive ${project.name}?`}
        confirmLabel="Archive project"
        busy={archive.isPending}
        problem={archive.error ? problemOf(archive.error) : undefined}
        onCancel={() => {
          setConfirming(false);
        }}
        onConfirm={() => {
          archive.mutate(
            { archived: true },
            {
              onSuccess: () => {
                setConfirming(false);
                void navigate({ to: "/projects/$slug/", params: { slug: project.slug } }).then(
                  () => {
                    say(`Archived ${project.name}.`);
                  },
                );
              },
            },
          );
        }}
      >
        <p>Its members can still see it, but no one can change it until it’s restored.</p>
      </ConfirmDialog>
    </section>
  );
}

function Restore({ project }: { project: Project }) {
  const navigate = useNavigate();
  const { say } = useMessages();
  const restore = usePatchProject(project);
  return (
    <section className="card">
      <h2 className="section-title">Restore</h2>
      <p>Restoring makes the project editable again for its members.</p>
      <ProblemAlert problem={restore.error ? problemOf(restore.error) : undefined} />
      <Button
        variant="primary"
        busy={restore.isPending}
        busyText="Restoring…"
        onClick={() => {
          restore.mutate(
            { archived: false },
            {
              onSuccess: () => {
                void navigate({ to: "/projects/$slug/", params: { slug: project.slug } }).then(
                  () => {
                    say(`Restored ${project.name}.`);
                  },
                );
              },
            },
          );
        }}
      >
        Restore project
      </Button>
    </section>
  );
}
