/**
 * The notifications plugins add to other plugins' types (ADR 0387), on the project's
 * settings page: each stays off until the project's Admins turn it on. As GitHub's
 * repository features, each checkbox saves as it changes. Only Admins see it.
 */

import { unwrap, type Schemas } from "@ikisci/sdk";
import { useQuery, useQueryClient } from "@tanstack/react-query";

import { everyPage, iki, problemOf, useApiMutation, type Project } from "../api";
import { inSentence, typesQuery, type EntityType } from "../entities";
import { listed } from "../requests";
import { Badge, CheckboxField, ProblemAlert, useMessages } from "../ui";

type Rule = Schemas["ProjectNotificationRuleOut"];

const PATH = "/api/v1/projects/{project_id}/notification-policy";

const policyKey = (project: Project) => ["project-notification-policy", project.id];

/** When it's sent, whom it tells, and which plugin adds it to which type, in words. */
function about(rule: Rule, types: EntityType[] | undefined): string {
  const type = types?.find((t) => t.name === rule.declared_by);
  const tells = rule.tells.map((who) => who.charAt(0).toLowerCase() + who.slice(1));
  return [
    rule.description,
    `${rule.when}${rule.only_some ? ", for those its conditions find" : ""}. Tells ${listed(tells)}.`,
    `The ${rule.extension_plugin} plugin adds it to ${type ? inSentence(type.label_plural) : rule.declared_by}.`,
    rule.required ? "Its plugin requires it, so once it’s on, it’s always shown in Iki." : null,
  ]
    .filter(Boolean)
    .join(" ");
}

/** Nothing when no installed plugin adds a notification to another plugin's type. */
export function NotificationPolicy({ project }: { project: Project }) {
  const policy = useQuery({
    queryKey: policyKey(project),
    queryFn: async ({ signal }) =>
      everyPage(async (query) =>
        unwrap(
          await iki.GET(PATH, { params: { path: { project_id: project.id }, query }, signal }),
        ),
      ),
  });
  const types = useQuery(typesQuery).data;
  if (!policy.isError && !policy.data?.length) return null;
  return (
    <section className="card" aria-labelledby="plugin-notifications">
      <h2 className="section-title" id="plugin-notifications">
        Notifications from plugins
      </h2>
      <p className="muted">
        Some plugins add notifications to other plugins’ types. {project.name} sends one only after
        you turn it on here. Each person still chooses how they’re told.
      </p>
      {policy.isError ? (
        <ProblemAlert problem={problemOf(policy.error)} />
      ) : project.archived ? (
        <>
          <ul className="rows" aria-label="Notifications from plugins">
            {policy.data.map((rule) => (
              <li className="row" key={rule.kind}>
                <div className="row-main">
                  <span className="row-title">{rule.label}</span>
                  <span className="row-meta">{about(rule, types)}</span>
                </div>
                <div className="row-tags">
                  {rule.enabled ? <Badge>On</Badge> : <Badge muted>Off</Badge>}
                </div>
              </li>
            ))}
          </ul>
          <p className="muted">Restore the project to change them.</p>
        </>
      ) : (
        policy.data.map((rule) => (
          <RuleSwitch key={rule.kind} project={project} rule={rule} types={types} />
        ))
      )}
    </section>
  );
}

/** One notification's checkbox. It shows the choice while it saves, and keeps focus. */
function RuleSwitch({
  project,
  rule,
  types,
}: {
  project: Project;
  rule: Rule;
  types: EntityType[] | undefined;
}) {
  const client = useQueryClient();
  const { say } = useMessages();
  const save = useApiMutation(async (enabled: boolean) =>
    unwrap(
      await iki.PATCH(PATH, {
        params: { path: { project_id: project.id } },
        body: { kind: rule.kind, enabled },
      }),
    ),
  );
  return (
    <CheckboxField
      label={rule.label}
      checked={save.isPending ? save.variables : rule.enabled}
      onChange={(enabled) => {
        if (save.isPending) return;
        save.mutate(enabled, {
          onSuccess: (saved) => {
            client.setQueryData<Rule[]>(policyKey(project), (rules) =>
              rules?.map((r) => (r.kind === saved.kind ? { ...r, enabled: saved.enabled } : r)),
            );
            say(`Turned ${saved.enabled ? "on" : "off"} “${rule.label}” in ${project.name}.`);
          },
        });
      }}
      help={about(rule, types)}
      error={save.error ? problemOf(save.error).detail : undefined}
      announce
    />
  );
}
