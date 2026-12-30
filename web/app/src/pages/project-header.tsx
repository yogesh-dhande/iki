/** A project's heading and tabs, above each of its pages. */

import { useQuery } from "@tanstack/react-query";
import { Link, useNavigate, useRouterState } from "@tanstack/react-router";
import { Button as AriaButton, Menu, MenuItem, MenuTrigger, Popover } from "react-aria-components";

import type { Project } from "../api";
import { typesQuery } from "../entities";
import { countOf, countsQuery } from "../lists";
import { TopBar } from "../page-top";
import { useProjectPage } from "../project";
import { swatchColor } from "../project-color";
import { TabStrip } from "../tab-strip";
import { Badge, PageTitle } from "../ui";
import { ProjectNotifications } from "./project-notifications";

const tab = { "aria-current": "page" } as const;

/** "an Editor", "a Viewer": a role's label in a sentence. */
function withArticle(label: string): string {
  return `${/^[AEIOU]/i.test(label) ? "an" : "a"} ${label}`;
}

/** How many there are, after a tab's name; nothing until it's known. */
function TabCount({ count }: { count: number | undefined }) {
  // The space keeps it apart from the name, for screen readers: "Entities 10".
  return count === undefined ? null : (
    <>
      {" "}
      <span className="tab-count">{count}</span>
    </>
  );
}

/** The project's heading and tabs, shared by its pages: where it is, what it's called, who's
 * in it, and its tabs. Automation's three are a row of their own under it, as Files' two
 * are for its Admins. */
export function ProjectTabs() {
  const page = useProjectPage();
  const { project, role, member_count: members } = page;
  // The tabs are drawn with the header, and their counts come when counted: a count that
  // would be slow is left out (ADR 0176), as one that hasn't come yet is.
  const counts = useQuery({ ...countsQuery(project.id), enabled: project.can.read }).data;
  const requestsTab = page.receives_requests || page.sends_requests;
  const types = useQuery({ ...typesQuery, enabled: requestsTab }).data;
  const requests = types
    ? countOf(counts, new Set(types.filter((t) => t.request).map((t) => t.name)))
    : null;
  const path = useRouterState({ select: (state) => state.location.pathname });
  const section = path.slice(`/projects/${project.slug}/`.length).split("/")[0] ?? "";
  const inAutomation = section === "automation";
  // Its collection rules are its Admins' (row 62ak): only they see Files' own tabs.
  const inFiles = section === "files" && project.can.manage;
  const widths = `${String(counts?.total)} ${String(requests)} ${String(members)}`;
  const summary = [
    project.description.split("\n")[0]?.trim(),
    `${String(members)} ${members === 1 ? "member" : "members"}`,
    role ? `you’re ${withArticle(role.label)}` : "you’re not a member",
  ].filter(Boolean);
  return (
    <>
      {/* Where it is, and what can be done from anywhere in it: in the bar across the top of
          the page (ADR 0176). Its name is the current page on its Overview. */}
      <TopBar
        crumbs={[
          <Link to="/projects/">Projects</Link>,
          <Link
            to="/projects/$slug/"
            params={{ slug: project.slug }}
            activeOptions={{ exact: true }}
          >
            {project.name}
          </Link>,
        ]}
        actions={
          <>
            {page.can_choose_notifications ? <ProjectNotifications project={project} /> : null}
            <NewMenu project={project} />
          </>
        }
      />
      <div className="project-heading">
        <div className="project-name">
          <span
            className="swatch swatch-large"
            style={{ background: swatchColor(project.id) }}
            aria-hidden="true"
          />
          <PageTitle>
            {project.name}
            {project.archived ? (
              <>
                {" "}
                <Badge muted>Archived</Badge>
              </>
            ) : null}
            {project.allow_sharing ? null : (
              <>
                {" "}
                <Badge muted>Not shared outside this project</Badge>
              </>
            )}
          </PageTitle>
        </div>
        <p className="project-summary">
          {summary.join(" · ")}
          {" · "}
          <Link to="/teams/$slug/" params={{ slug: project.team.slug }}>
            {project.team.name}
          </Link>
        </p>
      </div>
      <TabStrip
        label="Project"
        className="project-tabs"
        settled
        sure={[
          "Overview",
          ...(project.can.read
            ? ["Entities", "Notebook", "Folders", "Runs", "Files", "Inspection"]
            : []),
          ...(project.can.read || project.can.manage_webhooks ? ["Automation"] : []),
          "Members",
        ]}
        widths={widths}
      >
        <Link
          to="/projects/$slug/"
          params={{ slug: project.slug }}
          activeOptions={{ exact: true }}
          activeProps={tab}
        >
          Overview
        </Link>
        {project.can.read ? (
          <Link to="/projects/$slug/entities/" params={{ slug: project.slug }} activeProps={tab}>
            Entities
            <TabCount count={counts?.total ?? undefined} />
          </Link>
        ) : null}
        {project.can.read ? (
          <Link to="/projects/$slug/notebook/" params={{ slug: project.slug }} activeProps={tab}>
            Notebook
          </Link>
        ) : null}
        {project.can.read ? (
          <Link to="/projects/$slug/folders/" params={{ slug: project.slug }} activeProps={tab}>
            Folders
          </Link>
        ) : null}
        {project.can.read && page.has_stock ? (
          <Link to="/projects/$slug/stock/" params={{ slug: project.slug }} activeProps={tab}>
            Stock
          </Link>
        ) : null}
        {/* For a service, or a project that asks one (ADR 0132). */}
        {requestsTab ? (
          <Link to="/projects/$slug/requests/" params={{ slug: project.slug }} activeProps={tab}>
            Requests
            <TabCount count={requests ?? undefined} />
          </Link>
        ) : null}
        {project.can.read ? (
          <Link to="/projects/$slug/runs/" params={{ slug: project.slug }} activeProps={tab}>
            Runs
          </Link>
        ) : null}
        {project.can.read ? (
          <Link to="/projects/$slug/files/" params={{ slug: project.slug }} activeProps={tab}>
            Files
          </Link>
        ) : null}
        {/* Readable copies and inspection packs (ADR 0343). */}
        {project.can.read ? (
          <Link to="/projects/$slug/inspection/" params={{ slug: project.slug }} activeProps={tab}>
            Inspection
          </Link>
        ) : null}
        {/* It opens the first of its three the reader may see, and is current on any. */}
        {project.can.read || project.can.manage_webhooks ? (
          <Link to="/projects/$slug/automation/" params={{ slug: project.slug }} activeProps={tab}>
            Automation
          </Link>
        ) : null}
        <Link to="/projects/$slug/members/" params={{ slug: project.slug }} activeProps={tab}>
          Members
          <TabCount count={members} />
        </Link>
        {/* Org Admins choose a new project's registry, without a role in it (ADR 0115). */}
        {project.can.manage || project.can.change_registry ? (
          <Link to="/projects/$slug/settings/" params={{ slug: project.slug }} activeProps={tab}>
            Settings
          </Link>
        ) : null}
      </TabStrip>
      {inFiles ? (
        <nav className="subtabs" aria-label="Files">
          <Link
            to="/projects/$slug/files/"
            params={{ slug: project.slug }}
            activeOptions={{ exact: true }}
            activeProps={tab}
          >
            Files
          </Link>
          <Link
            to="/projects/$slug/files/collection/"
            params={{ slug: project.slug }}
            activeProps={tab}
          >
            Collection rules
          </Link>
        </nav>
      ) : null}
      {inAutomation ? (
        <nav className="subtabs" aria-label="Automation">
          {project.can.read ? (
            <Link
              to="/projects/$slug/automation/workflows/"
              params={{ slug: project.slug }}
              activeProps={tab}
            >
              Workflows
            </Link>
          ) : null}
          {project.can.read ? (
            <Link
              to="/projects/$slug/automation/triggers/"
              params={{ slug: project.slug }}
              activeProps={tab}
            >
              Triggers
            </Link>
          ) : null}
          {project.can.manage_webhooks ? (
            <Link
              to="/projects/$slug/automation/webhooks/"
              params={{ slug: project.slug }}
              activeProps={tab}
            >
              Webhooks
            </Link>
          ) : null}
        </nav>
      ) : null}
    </>
  );
}

/** What can be made in the project from its page: a record, a run, a workflow's run. */
function NewMenu({ project }: { project: Project }) {
  const navigate = useNavigate();
  const params = { slug: project.slug };
  const items = [
    ...(project.can.edit && !project.archived
      ? [
          { id: "entity", label: "Entity", to: "/projects/$slug/entities/new/" } as const,
          { id: "notebook", label: "Notebook entry", to: "/projects/$slug/notebook/" } as const,
        ]
      : []),
    ...(project.can.run.length
      ? [
          { id: "run", label: "Run", to: "/projects/$slug/runs/new/" } as const,
          {
            id: "workflow",
            label: "Workflow run",
            to: "/projects/$slug/automation/workflows/new/",
          } as const,
        ]
      : []),
  ];
  if (!items.length) return null;
  return (
    <MenuTrigger>
      <AriaButton className="button button-primary" aria-label={`New in ${project.name}`}>
        <svg className="icon" viewBox="0 0 24 24" aria-hidden="true" focusable="false">
          <path d="M12 5v14M5 12h14" />
        </svg>
        New
        <svg className="icon" viewBox="0 0 24 24" aria-hidden="true" focusable="false">
          <path d="m6 9 6 6 6-6" />
        </svg>
      </AriaButton>
      <Popover className="menu-popover" placement="bottom end">
        <Menu
          className="menu"
          aria-label={`New in ${project.name}`}
          onAction={(key) => {
            const chosen = items.find((i) => i.id === key);
            if (chosen?.id === "notebook")
              void navigate({ to: chosen.to, params, search: { new: "entry" } });
            else if (chosen) void navigate({ to: chosen.to, params });
          }}
        >
          {items.map((item) => (
            <MenuItem key={item.id} id={item.id} className="menu-item">
              {item.label}
            </MenuItem>
          ))}
        </Menu>
      </Popover>
    </MenuTrigger>
  );
}
