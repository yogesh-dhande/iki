/**
 * Teams (ADR 0364): the list, a team's page with its projects and roster, and its settings.
 * An Org Admin sees every team and who keeps each roster at a glance; anyone else, the
 * teams they're in.
 */

import { unwrap } from "@ikisci/sdk";
import { useSuspenseQuery } from "@tanstack/react-query";
import { Link, useNavigate, useParams } from "@tanstack/react-router";
import { useState, type SubmitEvent } from "react";

import { iki, meQuery, problemOf, useApiMutation } from "../api";
import { required, useForm } from "../forms";
import { usePageTitle } from "../layout";
import {
  adminsAtAGlance,
  teamProjectsQuery,
  teamQuery,
  teamsQuery,
  type Team,
  type TeamDetail,
} from "../teams";
import {
  Badge,
  Button,
  buttonClass,
  ConfirmDialog,
  PageHeader,
  ProblemAlert,
  TextField,
  useMessages,
} from "../ui";
import { ProjectRows } from "./project-rows";
import { Roster } from "./team-roster";

function truncate(text: string, length: number): string {
  return text.length > length ? `${text.slice(0, length - 1)}…` : text;
}

// --- The list --------------------------------------------------------------------

export function TeamList() {
  usePageTitle("Teams");
  const me = useSuspenseQuery(meQuery).data;
  const teams = useSuspenseQuery(teamsQuery).data;
  const canCreate = me.can.manage_org;
  return (
    <>
      <PageHeader title="Teams" />
      {teams.length ? (
        <ul className="rows" aria-label="Teams">
          {teams.map((team) => (
            <TeamRow key={team.id} team={team} />
          ))}
        </ul>
      ) : (
        <section className="card empty">
          <p>
            {canCreate
              ? "No teams yet. Create the first one below."
              : "You’re not in a team yet. Ask an Org Admin to add you to one."}
          </p>
        </section>
      )}
      {canCreate ? <CreateTeam /> : null}
    </>
  );
}

function TeamRow({ team }: { team: Team }) {
  const members = `${String(team.member_count)} member${team.member_count === 1 ? "" : "s"}`;
  const keepers = adminsAtAGlance(team);
  return (
    <li className="row">
      <div className="row-main">
        <Link className="row-title" to="/teams/$slug/" params={{ slug: team.slug }}>
          {team.name}
        </Link>
        <span className="row-meta">
          {members} ·{" "}
          <span className={team.admins.length || team.linked_groups.length ? "" : "muted"}>
            {keepers}
          </span>
          {team.description ? ` · ${truncate(team.description, 90)}` : ""}
        </span>
      </div>
      {team.archived || team.my_role ? (
        <div className="row-tags">
          {team.archived ? <Badge muted>Archived</Badge> : null}
          {team.my_role === "admin" ? (
            <Badge>You’re a Team Admin</Badge>
          ) : team.my_role ? (
            <Badge muted>You’re a member</Badge>
          ) : null}
        </div>
      ) : null}
    </li>
  );
}

function CreateTeam() {
  const navigate = useNavigate();
  const { say } = useMessages();
  const [name, setName] = useState("");
  const [description, setDescription] = useState("");
  const create = useApiMutation(async () =>
    unwrap(await iki.POST("/api/v1/teams", { body: { name: name.trim(), description } })),
  );
  const form = useForm(create.error, create.isPending);

  function submit(event: SubmitEvent<HTMLFormElement>) {
    event.preventDefault();
    if (!form.validate({ name: required(name, "Enter a name for the team.") })) return;
    create.mutate(undefined, {
      onSuccess: (team) => {
        void navigate({ to: "/teams/$slug/", params: { slug: team.slug } }).then(() => {
          say(`Created ${team.name}. Add its members next, and choose its Team Admins.`);
        });
      },
    });
  }

  return (
    <section className="card form-card" aria-labelledby="create-team-heading">
      <h2 className="section-title" id="create-team-heading">
        Create a team
      </h2>
      <p className="muted">
        Projects belong to teams. Team members can create projects, and a project can grant a role
        to a whole team.
      </p>
      {form.alert}
      <form {...form.props} onSubmit={submit}>
        <TextField
          label="Team name"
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
          help="What the team works on."
          maxLength={1000}
          optional
          multiline
        />
        <Button type="submit" variant="primary" busy={create.isPending} busyText="Creating…">
          Create team
        </Button>
      </form>
    </section>
  );
}

// --- A team ------------------------------------------------------------------------

function useTeam(): TeamDetail {
  const { slug } = useParams({ from: "/teams/$slug" });
  return useSuspenseQuery(teamQuery(slug)).data;
}

export function TeamPage() {
  const team = useTeam();
  usePageTitle(team.name);
  const projects = useSuspenseQuery(teamProjectsQuery(team.id)).data;
  return (
    <>
      <PageHeader
        title={team.name}
        crumbs={[<Link to="/teams/">Teams</Link>, team.name]}
        badge={team.archived ? <Badge muted>Archived</Badge> : undefined}
        description={team.description || undefined}
        actions={
          team.can.manage || team.can.create_projects ? (
            <>
              {team.can.manage ? (
                <Link
                  to="/teams/$slug/settings/"
                  params={{ slug: team.slug }}
                  className={buttonClass("quiet")}
                >
                  Settings
                </Link>
              ) : null}
              {team.can.create_projects ? (
                <Link
                  to="/projects/new/"
                  search={{ team: team.slug }}
                  className={buttonClass("primary")}
                >
                  New project
                </Link>
              ) : null}
            </>
          ) : undefined
        }
      />
      {team.archived ? (
        <div className="alert alert-warning" role="note">
          <p>
            This team is archived, so it can’t get new projects. Its existing projects and members
            are unchanged.
          </p>
        </div>
      ) : null}
      <section aria-labelledby="projects-heading">
        <h2 id="projects-heading">Projects</h2>
        {projects.length ? (
          <ProjectRows projects={projects} />
        ) : (
          <p className="muted">No projects you can see.</p>
        )}
      </section>
      <Roster team={team} />
    </>
  );
}

// --- Its settings ------------------------------------------------------------------

function usePatchTeam(team: TeamDetail) {
  return useApiMutation(
    async (patch: { name?: string; description?: string; archived?: boolean }) =>
      unwrap(
        await iki.PATCH("/api/v1/teams/{team_id}", {
          params: { path: { team_id: team.id } },
          body: patch,
        }),
      ),
  );
}

export function TeamSettings() {
  const team = useTeam();
  usePageTitle(`Settings · ${team.name}`);
  return (
    <>
      <PageHeader
        title="Team settings"
        crumbs={[
          <Link to="/teams/">Teams</Link>,
          <Link to="/teams/$slug/" params={{ slug: team.slug }}>
            {team.name}
          </Link>,
          "Settings",
        ]}
      />
      {team.can.manage ? (
        <div className="columns">
          <Details team={team} />
          {team.archived ? <Restore team={team} /> : <Archive team={team} />}
        </div>
      ) : (
        <section className="card">
          <p>Only Org Admins can change a team’s settings.</p>
        </section>
      )}
    </>
  );
}

function Details({ team }: { team: TeamDetail }) {
  const navigate = useNavigate();
  const { say } = useMessages();
  const [name, setName] = useState(team.name);
  const [description, setDescription] = useState(team.description);
  const save = usePatchTeam(team);
  const form = useForm(save.error, save.isPending);

  function submit(event: SubmitEvent<HTMLFormElement>) {
    event.preventDefault();
    if (!form.validate({ name: required(name, "Enter a name for the team.") })) return;
    save.mutate(
      { name: name.trim(), description },
      {
        onSuccess: () => {
          void navigate({ to: "/teams/$slug/", params: { slug: team.slug } }).then(() => {
            say("Saved.");
          });
        },
      },
    );
  }

  return (
    <section className="card" aria-labelledby="details-heading">
      <h2 className="section-title" id="details-heading">
        Details
      </h2>
      {form.alert}
      <form {...form.props} onSubmit={submit}>
        <TextField
          label="Team name"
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
          help="What the team works on."
          maxLength={1000}
          optional
          multiline
        />
        <Button type="submit" variant="primary" busy={save.isPending} busyText="Saving…">
          Save
        </Button>
      </form>
    </section>
  );
}

function Archive({ team }: { team: TeamDetail }) {
  const navigate = useNavigate();
  const { say } = useMessages();
  const [confirming, setConfirming] = useState(false);
  const archive = usePatchTeam(team);
  return (
    <section className="card" aria-labelledby="archive-heading">
      <h2 className="section-title" id="archive-heading">
        Archive
      </h2>
      <p>
        An archived team can’t get new projects. Its projects and members stay as they are, and you
        can restore it at any time.
      </p>
      <Button
        variant="danger"
        onClick={() => {
          archive.reset();
          setConfirming(true);
        }}
      >
        Archive team
      </Button>
      <ConfirmDialog
        isOpen={confirming}
        title={`Archive ${team.name}?`}
        confirmLabel="Archive team"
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
                void navigate({ to: "/teams/$slug/", params: { slug: team.slug } }).then(() => {
                  say(`Archived ${team.name}.`);
                });
              },
            },
          );
        }}
      >
        <p>No one can create projects in it until it’s restored.</p>
      </ConfirmDialog>
    </section>
  );
}

function Restore({ team }: { team: TeamDetail }) {
  const navigate = useNavigate();
  const { say } = useMessages();
  const restore = usePatchTeam(team);
  return (
    <section className="card" aria-labelledby="restore-heading">
      <h2 className="section-title" id="restore-heading">
        Restore
      </h2>
      <p>Restoring lets the team’s members create projects in it again.</p>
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
                void navigate({ to: "/teams/$slug/", params: { slug: team.slug } }).then(() => {
                  say(`Restored ${team.name}.`);
                });
              },
            },
          );
        }}
      >
        Restore team
      </Button>
    </section>
  );
}
