import { unwrap } from "@ikisci/sdk";
import { useQuery, useQueryClient } from "@tanstack/react-query";

import { everyPage, iki, problemOf, useApiMutation, type Project } from "../api";
import { CheckboxField, Loading, ProblemAlert, useMessages } from "../ui";

export function NotificationPolicy({ project }: { project: Project }) {
  const client = useQueryClient();
  const { say } = useMessages();
  const path = "/api/v1/projects/{project_id}/notification-policy";
  const params = { path: { project_id: project.id } };
  const queryKey = ["project-notification-policy", project.id];
  const policy = useQuery({
    queryKey,
    queryFn: async ({ signal }) =>
      everyPage(async (query) =>
        unwrap(await iki.GET(path, { params: { ...params, query }, signal })),
      ),
  });
  const save = useApiMutation(async (body: { kind: string; enabled: boolean }) =>
    unwrap(await iki.PATCH(path, { params, body })),
  );
  if (policy.data?.length === 0) return null;

  return (
    <section className="card" aria-labelledby="project-notification-policy">
      <h2 className="section-title" id="project-notification-policy">
        Notification policy
      </h2>
      {policy.isError ? (
        <ProblemAlert problem={problemOf(policy.error)} />
      ) : policy.data ? (
        <>
          <p className="muted">
            Notifications that plugins add to other plugins’ types are off until this project
            enables them.
          </p>
          {project.archived ? (
            <p className="muted">Restore the project to change its notification policy.</p>
          ) : null}
          <ProblemAlert problem={save.error ? problemOf(save.error) : undefined} />
          <ul className="rows" aria-label="Extension notifications">
            {policy.data.map((rule) => (
              <li className="row" key={rule.kind}>
                <div className="row-main">
                  <span className="row-title">{rule.label}</span>
                  <span className="row-meta">
                    Added by {rule.extension_plugin} to {rule.declared_by}
                  </span>
                  {rule.description ? <span className="row-meta">{rule.description}</span> : null}
                  <span className="row-meta">
                    {rule.when}
                    {rule.only_some ? ", for records matching its conditions" : ""}. Recipients
                    include{" "}
                    {rule.tells.map((who) => who.charAt(0).toLowerCase() + who.slice(1)).join(", ")}
                    .
                  </span>
                  {rule.required ? (
                    <span className="row-meta">
                      Eligible recipients always get it in Iki while enabled.
                    </span>
                  ) : null}
                </div>
                <CheckboxField
                  label={`Enable ${rule.label} from ${rule.extension_plugin} on ${rule.declared_by}`}
                  checked={rule.enabled}
                  disabled={project.archived || save.isPending}
                  onChange={(enabled) => {
                    save.mutate(
                      { kind: rule.kind, enabled },
                      {
                        onSuccess: (updated) => {
                          client.setQueryData<typeof policy.data>(queryKey, (rules) =>
                            rules?.map((r) =>
                              r.kind === updated.kind ? { ...r, enabled: updated.enabled } : r,
                            ),
                          );
                          say(
                            `${rule.label} is ${enabled ? "enabled" : "disabled"} in ${project.name}.`,
                          );
                        },
                      },
                    );
                  }}
                />
              </li>
            ))}
          </ul>
        </>
      ) : (
        <Loading label="Loading the project’s notification policy…" />
      )}
    </section>
  );
}
