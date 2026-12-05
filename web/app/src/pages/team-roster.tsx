/**
 * A team's roster (ADR 0341): its members, its Team Admins marked, and the changes the
 * reader may make, each previewed before it's confirmed. As GitHub's team maintainers keep
 * a team's members and Slack's workspace admins change roles: an Org Admin appoints Team
 * Admins and removes them; a Team Admin adds and removes the team's ordinary members.
 * Nothing changes without its person being told and the change recorded.
 */

import { ApiError } from "@ikisci/sdk";
import {
  useInfiniteQuery,
  useQuery,
  useQueryClient,
  useSuspenseQuery,
} from "@tanstack/react-query";
import { Link } from "@tanstack/react-router";
import { useState, type SubmitEvent } from "react";

import {
  findPerson,
  labRolesQuery,
  meQuery,
  problemOf,
  rolesQuery,
  useApiMutation,
  type Me,
} from "../api";
import { required, useForm } from "../forms";
import { onceTheyHaveAnAccount, provisionedOverScim } from "../layout";
import {
  addedWords,
  assignmentHref,
  assignmentWords,
  auditHref,
  changeRoster,
  labRoleWords,
  personName,
  planChanged,
  roleWords,
  rosterActions,
  rosterPreviewQuery,
  setTeamRole,
  teamMembersQuery,
  whoKeepsRoster,
  whyNotAdd,
  type Person,
  type RosterOperation,
  type TeamDetail,
  type TeamMember,
  type TeamRole,
} from "../teams";
import {
  Badge,
  Button,
  ConfirmDialog,
  Loading,
  ProblemAlert,
  RadioField,
  TextField,
  useMessages,
} from "../ui";

const EMAIL = /^[^\s@]+@[^\s@]+$/;

/** The roster section of a team's page: who's in it, and what the reader may change. */
export function Roster({ team }: { team: TeamDetail }) {
  const me = useSuspenseQuery(meQuery).data;
  const members = useSuspenseQuery(teamMembersQuery(team.id)).data;
  const linked = team.linked_groups.length > 0;
  const keeper = team.my_role === "admin" && !team.can.manage_admins;
  return (
    <section aria-labelledby="members-heading">
      <div className="section-header roster-header">
        <h2 id="members-heading">Members</h2>
        {me.can.read_audit ? (
          <a href={auditHref(team.id)}>Roster changes in the audit log</a>
        ) : null}
      </div>
      {linked ? (
        <LinkedNote team={team} me={me} />
      ) : keeper ? (
        <p className="muted">
          You’re a Team Admin: you add and remove {team.name}’s members, and see first what each
          change gives or takes away. Only an Org Admin appoints or removes Team Admins, you
          included.
        </p>
      ) : team.can.manage_admins ? (
        <p className="muted">
          Team Admins add and remove {team.name}’s members. As an Org Admin, you choose them.
        </p>
      ) : (
        <p className="muted">{whoKeepsRoster(team)}</p>
      )}
      <ul className="rows" aria-label="Members">
        {members.map((member) => (
          <MemberRow
            key={member.user.id}
            team={team}
            member={member}
            isMe={member.user.id === me.id}
            canReadAudit={me.can.read_audit}
          />
        ))}
        {members.length === 0 ? (
          <li className="row">
            <span className="muted">No members yet.</span>
          </li>
        ) : null}
      </ul>
      {team.can.manage_roster ? <AddMember team={team} members={members} me={me} /> : null}
    </section>
  );
}

/** A linked team's roster is the identity provider's: where it's changed, and, for an Org
 * Admin, where the link is. */
function LinkedNote({ team, me }: { team: TeamDetail; me: Me }) {
  const groups = team.linked_groups;
  const many = groups.length > 1;
  return (
    <div className="alert" role="note">
      <p>
        Members come from the identity provider group{many ? "s" : ""}{" "}
        {groups.map((g, i) => (
          <span key={g}>
            {i > 0 ? ", " : ""}
            <strong>{g}</strong>
          </span>
        ))}
        . Change who is in {many ? "them" : "it"} at your identity provider: nobody adds or removes
        members in Iki, and the team has no Team Admins while it’s linked.
      </p>
      {me.can.manage_org ? (
        <p>
          To keep the roster in Iki instead, unlink the group in{" "}
          <a href="/admin/sign-in/">Sign-in and provisioning</a>. The team keeps its members.
        </p>
      ) : null}
    </div>
  );
}

function MemberRow({
  team,
  member,
  isMe,
  canReadAudit,
}: {
  team: TeamDetail;
  member: TeamMember;
  isMe: boolean;
  canReadAudit: boolean;
}) {
  const [doing, setDoing] = useState<"role" | "remove" | null>(null);
  const actions = rosterActions(team, member);
  const name = personName(member.user);
  const user = member.user;
  return (
    <li className="row">
      <div className="row-main">
        <span className="row-title">
          {name}
          {isMe ? <span className="muted"> (you)</span> : null}
          {member.role === "admin" ? (
            <>
              {" "}
              <Badge>Team Admin</Badge>
            </>
          ) : null}
          {user.active ? null : (
            <>
              {" "}
              <Badge muted>Deactivated</Badge>
            </>
          )}
        </span>
        <span className="row-meta">
          {user.email} · {addedWords(member, team)}
        </span>
      </div>
      {actions.changeRole || actions.remove || canReadAudit ? (
        <div className="row-actions">
          {canReadAudit ? (
            <a
              className="button button-quiet"
              href={auditHref(team.id, user.id)}
              aria-label={`History of ${name} in ${team.name}, in the audit log`}
            >
              History
            </a>
          ) : null}
          {actions.changeRole ? (
            <Button
              variant="quiet"
              label={`Change role of ${name}`}
              onClick={() => {
                setDoing("role");
              }}
            >
              Change role
            </Button>
          ) : null}
          {actions.remove ? (
            <Button
              variant="danger"
              label={`Remove ${name} from ${team.name}`}
              onClick={() => {
                setDoing("remove");
              }}
            >
              Remove
            </Button>
          ) : null}
        </div>
      ) : null}
      {doing === "role" ? (
        <RoleDialog
          team={team}
          member={member}
          onClose={() => {
            setDoing(null);
          }}
        />
      ) : null}
      {doing === "remove" ? (
        <RosterChangeDialog
          team={team}
          person={user}
          operation="remove"
          wasAdmin={member.role === "admin"}
          isMe={isMe}
          onClose={() => {
            setDoing(null);
          }}
        />
      ) : null}
    </li>
  );
}

/** What each team role lets its holder do, for the Org Admin choosing one. */
const ROLE_OPTIONS: readonly { value: TeamRole; label: string; description: string }[] = [
  {
    value: "member",
    label: "Member",
    description: "has the access the team’s projects give it.",
  },
  {
    value: "admin",
    label: "Team Admin",
    description:
      "also adds and removes the team’s other members, seeing first what each change gives or takes away. Can’t add themselves, appoint Team Admins or change which projects the team is granted.",
  },
];

/** An Org Admin appoints a Team Admin, or makes one an ordinary member again. */
function RoleDialog({
  team,
  member,
  onClose,
}: {
  team: TeamDetail;
  member: TeamMember;
  onClose: () => void;
}) {
  const { say } = useMessages();
  const [role, setRole] = useState<TeamRole>(member.role);
  const name = personName(member.user);
  const appointable = member.user.active && member.user.kind === "person";
  const change = useApiMutation(() => setTeamRole(team.id, member.user.id, role));
  return (
    <ConfirmDialog
      isOpen
      title={`Change ${name}’s role in ${team.name}`}
      confirmLabel="Change role"
      confirmVariant="primary"
      confirmDisabled={role === member.role}
      busy={change.isPending}
      problem={change.error ? problemOf(change.error) : undefined}
      onCancel={onClose}
      onConfirm={() => {
        change.mutate(undefined, {
          onSuccess: () => {
            onClose();
            say(
              role === "admin"
                ? `${name} is a Team Admin of ${team.name} now.`
                : `${name} is an ordinary member of ${team.name} now.`,
            );
          },
        });
      }}
    >
      <RadioField
        label="Role"
        value={role}
        onChange={setRole}
        options={ROLE_OPTIONS.map((option) => ({
          ...option,
          disabled: option.value === "admin" && !appointable && member.role !== "admin",
        }))}
      />
      <p className="muted">
        Their access to the team’s projects stays the same. {name} is told, and the change is
        recorded in the audit log.
      </p>
    </ConfirmDialog>
  );
}

/** Adding someone: their address first, then what adding them would change. */
function AddMember({ team, members, me }: { team: TeamDetail; members: TeamMember[]; me: Me }) {
  const [email, setEmail] = useState("");
  const [person, setPerson] = useState<Person | null>(null);
  const find = useApiMutation(async () => {
    const found = await findPerson(email);
    if (!found) {
      throw lookupFailed(
        provisionedOverScim()
          ? "No one with that email address has an Iki account. Your identity provider provisions them: assign Iki to them there, then add them once it has."
          : "No one with that email address has signed in to Iki yet. Ask them to sign in once, then add them.",
      );
    }
    const why = whyNotAdd(team, found, members, me.id);
    if (why) throw lookupFailed(why);
    return found;
  });
  const form = useForm(find.error, find.isPending);

  function submit(event: SubmitEvent<HTMLFormElement>) {
    event.preventDefault();
    const trimmed = email.trim();
    if (
      !form.validate({
        email:
          required(trimmed, "Enter their email address.") ||
          (!EMAIL.test(trimmed) && "Enter an email address like name@example.com."),
      })
    ) {
      return;
    }
    find.mutate(undefined, { onSuccess: setPerson });
  }

  return (
    <section className="card form-card" aria-labelledby="add-member-heading">
      <h2 className="section-title" id="add-member-heading">
        Add a member
      </h2>
      {form.alert}
      <form {...form.props} onSubmit={submit}>
        <TextField
          type="email"
          label="Email address"
          value={email}
          onChange={setEmail}
          error={form.errors["email"]}
          help={`People can be added ${onceTheyHaveAnAccount()}. You’ll see what adding them changes before it’s done.`}
          maxLength={254}
        />
        <Button type="submit" variant="primary" busy={find.isPending} busyText="Looking them up…">
          Add member
        </Button>
      </form>
      {person ? (
        <RosterChangeDialog
          team={team}
          person={person}
          operation="add"
          wasAdmin={false}
          isMe={person.id === me.id}
          onClose={(done) => {
            setPerson(null);
            if (done) setEmail("");
          }}
        />
      ) : null}
    </section>
  );
}

function lookupFailed(detail: string): ApiError {
  return new ApiError({
    type: "about:blank",
    title: "Unprocessable Content",
    status: 422,
    code: "validation_failed",
    detail,
    errors: [{ pointer: "#/email", detail }],
  });
}

/**
 * Adding or removing someone, as GitHub shows what a new team member gains before they're
 * added: their role and lab roles in each project, before and after, and their named work
 * and reviews that would change, a page at a time. It's made only as shown: if what it does
 * changed since, nothing changes, and the new preview is shown to confirm again.
 */
export function RosterChangeDialog({
  team,
  person,
  operation,
  wasAdmin,
  isMe,
  onClose,
}: {
  team: TeamDetail;
  person: Person;
  operation: RosterOperation;
  wasAdmin: boolean;
  isMe: boolean;
  onClose: (done: boolean) => void;
}) {
  const { say } = useMessages();
  const queryClient = useQueryClient();
  const roles = useQuery(rolesQuery).data ?? [];
  const labRoles = useQuery(labRolesQuery).data ?? [];
  const previewKey = rosterPreviewQuery(team.id, person.id, operation);
  const preview = useInfiniteQuery(previewKey);
  const first = preview.data?.pages[0];
  const assignments = preview.data?.pages.flatMap((p) => p.assignments) ?? [];
  const name = personName(person);
  const adding = operation === "add";
  const change = useApiMutation((plan: string) =>
    changeRoster(team.id, person.id, operation, plan),
  );
  const moved = change.error && planChanged(change.error);

  function confirm() {
    if (!first) return;
    change.mutate(first.plan, {
      onSuccess: () => {
        onClose(true);
        say(adding ? `Added ${name} to ${team.name}.` : `Removed ${name} from ${team.name}.`);
      },
      onError: (error) => {
        // What it does changed: show what it does now, to confirm again.
        if (planChanged(error)) void queryClient.resetQueries({ queryKey: previewKey.queryKey });
      },
    });
  }

  return (
    <ConfirmDialog
      isOpen
      title={adding ? `Add ${name} to ${team.name}?` : `Remove ${name} from ${team.name}?`}
      confirmLabel={adding ? "Add to team" : "Remove from team"}
      confirmVariant={adding ? "primary" : "danger"}
      confirmDisabled={!first || preview.isFetching}
      busy={change.isPending}
      problem={
        moved
          ? {
              ...problemOf(change.error),
              detail:
                "What this change does changed while you were looking, so nothing changed. This is what it does now: check it, then confirm again.",
            }
          : change.error
            ? problemOf(change.error)
            : undefined
      }
      onCancel={() => {
        onClose(false);
      }}
      onConfirm={confirm}
    >
      {preview.isPending ? (
        <Loading label="Working out what changes…" />
      ) : preview.isError ? (
        <ProblemAlert problem={problemOf(preview.error)} />
      ) : first && !first.changes_membership ? (
        <p>
          {adding
            ? `${name} is in ${team.name} already: nothing would change.`
            : `${name} isn’t in ${team.name} any more: nothing would change.`}
        </p>
      ) : (
        <div className="roster-preview" aria-busy={preview.isFetching && !moved ? true : undefined}>
          <p>
            {adding
              ? `${isMe ? "You" : name} would get the access ${team.name}’s projects give it.`
              : `${isMe ? "You" : name} would lose the access ${team.name}’s projects give it, unless ${isMe ? "you have" : "they have"} it another way.`}
            {wasAdmin ? ` ${isMe ? "Your" : "Their"} Team Admin role goes with it.` : ""}
          </p>
          <h3 className="roster-preview-title">In each project</h3>
          {first?.projects.length ? (
            <ul className="plain-list roster-projects" aria-label="In each project">
              {first.projects.map((impact) => (
                <li key={impact.project.id}>
                  <Link to="/projects/$slug/" params={{ slug: impact.project.slug }}>
                    {impact.project.name}
                  </Link>
                  <span className="roster-change">
                    Role: {roleWords(impact.role_before, roles)} →{" "}
                    <strong>{roleWords(impact.role_after, roles)}</strong>
                  </span>
                  <span className="roster-change">Lab roles: {labRoleWords(impact, labRoles)}</span>
                </li>
              ))}
            </ul>
          ) : (
            <p className="muted">
              Nothing changes in any project: {team.name} isn’t granted any, or{" "}
              {isMe ? "you have" : `${name} has`} the same roles there another way.
            </p>
          )}
          {adding && assignments.length === 0 ? null : (
            <>
              <h3 className="roster-preview-title">
                {adding ? "Work they could do again" : "Work that would need someone else"}
              </h3>
              {assignments.length ? (
                <>
                  <ul
                    className="plain-list roster-work"
                    aria-label={
                      adding ? "Work they could do again" : "Work that would need someone else"
                    }
                  >
                    {assignments.map((a) => (
                      <li key={a.review_assignment_id ?? `${a.id}:${a.field}`}>
                        <a href={assignmentHref(a)}>{a.hrid}</a>{" "}
                        <span>{assignmentWords(a, labRoles)}</span>
                      </li>
                    ))}
                  </ul>
                  {preview.hasNextPage ? (
                    <Button
                      variant="quiet"
                      busy={preview.isFetchingNextPage}
                      busyText="Loading…"
                      onClick={() => void preview.fetchNextPage()}
                    >
                      Show more
                    </Button>
                  ) : null}
                  {adding ? null : (
                    <p className="muted">
                      Each stays as it is until someone else is named. The project’s Admins are told
                      about reviews that need someone else.
                    </p>
                  )}
                </>
              ) : (
                <p className="muted">
                  None of {isMe ? "your" : "their"} named work or reviews would need someone else,
                  among the records you can read.
                </p>
              )}
            </>
          )}
          <p className="muted">
            {isMe ? "You’re" : `${name} is`} told, and the change is recorded in the audit log.
          </p>
        </div>
      )}
    </ConfirmDialog>
  );
}
