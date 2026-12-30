/**
 * The app's pages, at the same addresses the server-rendered pages had, so
 * links and bookmarks keep working. The server answers every one of these
 * paths with the app's page; anything else is a server-rendered page.
 */

import {
  createRootRouteWithContext,
  createRoute,
  createRouter,
  lazyRouteComponent,
  Outlet,
  Navigate,
  redirect,
  type RouterHistory,
} from "@tanstack/react-router";
import type { QueryClient } from "@tanstack/react-query";

import { meQuery, projectQuery, projectsQuery, queryClient, rolesQuery } from "./api";
import { Frame } from "./admin";
import { ChooseProject, choicesIn, EntityError, ErrorPage, NotFound } from "./pages/errors";
import { Home } from "./pages/home";
import { componentsQuery } from "./components";
import {
  recordPageQuery,
  typesQuery,
  validateEntityPageSearch,
  validateEntitySearch,
  validateNewEntitySearch,
  validateNewRecordSearch,
} from "./entities";
import { validateAuditSearch } from "./audit-trail";
import {
  validateHistorySearch,
  validateNotebookSearch,
  validateTemplateCompareSearch,
  validateTemplateLibrarySearch,
  validateTemplateSearch,
} from "./notebook-search";
import { validateLineageSearch } from "./lineage-search";
import { validateListSearch } from "./lists";
import { validateEntrySearch, validateTypePageSearch } from "./lab-lists";
import { validateRequestsSearch } from "./requests-search";
import { validateWorkSearch } from "./people";
import { entryQuery } from "./registries";

import { validateCostsSearch } from "./costs-search";
import type { WorkerFilter } from "./compute";
import { validateWorkersSearch } from "./compute-search";
import { validateQuarantineSearch } from "./quarantine";
import { validateFileSearch } from "./files-search";
import { validateFolderSearch } from "./folders";
import { validateContainerSearch } from "./storage-search";
import { ProjectTabs } from "./pages/project-header";
import { validateNewRunSearch } from "./pages/new-run-search";
import {
  actionsQuery,
  batchQuery,
  validateRunsSearch,
  workflowRunQuery,
  type RunStatus,
} from "./runs";
import { projectPageQuery, projectRecordsQuery } from "./project";

import { RUN_STATUS } from "./status-words";

// Pages fetched when they're first opened (or a link to one is pointed at), so the first page
// loads quickly. Only the frame and Home load with the app: `make web` checks what that weighs.
const Work = lazyRouteComponent(() => import("./pages/work"), "Work");
const reviewPages = () => import("./pages/review-inbox");
const ReviewInbox = lazyRouteComponent(reviewPages, "ReviewInbox");
const ReviewSubstitutes = lazyRouteComponent(reviewPages, "ReviewSubstitutes");
const ProjectList = lazyRouteComponent(() => import("./pages/project-list"), "ProjectList");
const teamPages = () => import("./pages/teams");
const TeamList = lazyRouteComponent(teamPages, "TeamList");
const TeamPage = lazyRouteComponent(teamPages, "TeamPage");
const TeamSettings = lazyRouteComponent(teamPages, "TeamSettings");
const projectNewPage = () => import("./pages/project-new");
const ProjectNew = lazyRouteComponent(projectNewPage, "ProjectNew");
const ProjectOverview = lazyRouteComponent(
  () => import("./pages/project-overview"),
  "ProjectOverview",
);
const ProjectSettings = lazyRouteComponent(
  () => import("./pages/project-settings"),
  "ProjectSettings",
);
const AppDraft = lazyRouteComponent(() => import("./pages/app-draft"), "AppDraft");
const filePages = () => import("./pages/files");
const ProjectFiles = lazyRouteComponent(filePages, "ProjectFiles");
const collectionPages = () => import("./pages/collection-rules");
const AllFiles = lazyRouteComponent(filePages, "AllFiles");
const FilePage = lazyRouteComponent(filePages, "FilePage");
const storagePages = () => import("./pages/storage");
const StoragePage = lazyRouteComponent(storagePages, "StoragePage");
const ContainerPage = lazyRouteComponent(storagePages, "ContainerPage");
const ReceivePage = lazyRouteComponent(() => import("./pages/storage-receive"), "ReceivePage");
const ReconcilePage = lazyRouteComponent(
  () => import("./pages/storage-reconcile"),
  "ReconcilePage",
);
const entityPages = () => import("./pages/entity");
const typePages = () => import("./pages/types");
const webhookPages = () => import("./pages/webhooks");
const outsideApiPages = () => import("./pages/outside-apis");
const reviewDefaultPages = () => import("./pages/review-defaults");
const OrgCosts = lazyRouteComponent(() => import("./pages/costs"), "OrgCosts");
const ComputeVolumes = lazyRouteComponent(() => import("./pages/volumes"), "ComputeVolumes");
const ComputeImages = lazyRouteComponent(() => import("./pages/compute-images"), "ComputeImages");
const workersPages = () => import("./pages/compute-workers");
const ComputeWorkersPage = lazyRouteComponent(workersPages, "ComputeWorkersPage");
const ComputeQuotasPage = lazyRouteComponent(
  () => import("./pages/compute-quotas"),
  "ComputeQuotasPage",
);
const ComputeSlurmPage = lazyRouteComponent(
  () => import("./pages/compute-slurm"),
  "ComputeSlurmPage",
);
const ComputeOverviewPage = lazyRouteComponent(
  () => import("./pages/compute"),
  "ComputeOverviewPage",
);
const Notifications = lazyRouteComponent(() => import("./pages/notifications"), "Notifications");
const ProjectMembers = lazyRouteComponent(
  () => import("./pages/project-members"),
  "ProjectMembers",
);
const projectEntitiesPage = () => import("./pages/project-entities");
const ProjectEntities = lazyRouteComponent(projectEntitiesPage, "ProjectEntities");
const ProjectRequestsPage = lazyRouteComponent(
  () => import("./pages/project-requests"),
  "ProjectRequestsPage",
);
const ProjectStock = lazyRouteComponent(() => import("./pages/project-stock"), "ProjectStock");
const entityFormPages = () => import("./pages/entity-form");
const runPages = () => import("./pages/runs");
const ProjectRuns = lazyRouteComponent(runPages, "ProjectRuns");
const AllRuns = lazyRouteComponent(runPages, "AllRuns");
const listPages = () => import("./pages/lists");
const AllEntities = lazyRouteComponent(listPages, "AllEntities");
const TypeTable = lazyRouteComponent(listPages, "TypeTable");
const AllRequests = lazyRouteComponent(listPages, "AllRequests");
const RunPage = lazyRouteComponent(runPages, "RunPage");
const NewRun = lazyRouteComponent(() => import("./pages/new-run"), "NewRun");
const BatchPage = lazyRouteComponent(() => import("./pages/batches"), "BatchPage");
const WorkflowRunPage = lazyRouteComponent(
  () => import("./pages/workflow-runs"),
  "WorkflowRunPage",
);
const workflowPages = () => import("./pages/workflows");
const ProjectWorkflows = lazyRouteComponent(workflowPages, "ProjectWorkflows");
const NewWorkflowRun = lazyRouteComponent(workflowPages, "NewWorkflowRun");
const ProjectTriggers = lazyRouteComponent(() => import("./pages/triggers"), "ProjectTriggers");
const EntityOverview = lazyRouteComponent(entityPages, "EntityOverview");
const RecordPages = lazyRouteComponent(entityPages, "RecordPages");
const NewEntity = lazyRouteComponent(entityFormPages, "NewEntity");
const EditEntity = lazyRouteComponent(entityFormPages, "EditEntity");
const EntityAudit = lazyRouteComponent(() => import("./pages/entity-audit"), "EntityAudit");
const NotebookHistory = lazyRouteComponent(
  () => import("./pages/notebook-history"),
  "NotebookHistory",
);
const ProjectNotebook = lazyRouteComponent(() => import("./pages/notebook"), "ProjectNotebook");
const protocolPages = () => import("./pages/notebook-protocols");
const ProtocolLibrary = lazyRouteComponent(protocolPages, "ProtocolLibrary");
const ProtocolPage = lazyRouteComponent(protocolPages, "ProtocolPage");
const templatePages = () => import("./pages/notebook-templates");
const TemplateLibrary = lazyRouteComponent(templatePages, "TemplateLibrary");
const TemplatePage = lazyRouteComponent(templatePages, "TemplatePage");
const TemplateCompare = lazyRouteComponent(templatePages, "TemplateCompare");
const EntityLineage = lazyRouteComponent(() => import("./pages/lineage"), "EntityLineage");
const EntityViewer = lazyRouteComponent(() => import("./pages/entity-viewer"), "EntityViewer");
const EntityComponent = lazyRouteComponent(
  () => import("./pages/entity-component"),
  "EntityComponent",
);
const EntityApp = lazyRouteComponent(() => import("./pages/entity-app"), "EntityApp");
const revisionPages = () => import("./pages/record-revision");
const RecordRevision = lazyRouteComponent(revisionPages, "RecordRevision");
const EntryRevision = lazyRouteComponent(revisionPages, "EntryRevision");
const SignaturePage = lazyRouteComponent(() => import("./pages/signature"), "SignaturePage");
const registryPages = () => import("./pages/registries");
const RegistryEntries = lazyRouteComponent(registryPages, "RegistryEntries");
const EntryPage = lazyRouteComponent(registryPages, "EntryPage");
const savedSearchPages = () => import("./pages/saved-search");
const SavedSearchPage = lazyRouteComponent(savedSearchPages, "SavedSearchPage");
const TypeList = lazyRouteComponent(typePages, "TypeList");
const TypeDetail = lazyRouteComponent(typePages, "TypeDetail");
const OrgWebhooks = lazyRouteComponent(webhookPages, "OrgWebhooks");
const OutsideApisSettings = lazyRouteComponent(outsideApiPages, "OutsideApisSettings");
const ReviewDefaults = lazyRouteComponent(reviewDefaultPages, "ReviewDefaults");
const OrgWebhook = lazyRouteComponent(webhookPages, "OrgWebhook");
const quarantinePages = () => import("./pages/quarantine");
const QuarantinePage = lazyRouteComponent(quarantinePages, "QuarantinePage");
const QuarantinedPage = lazyRouteComponent(quarantinePages, "QuarantinedPage");
const DeploymentCalendarPage = lazyRouteComponent(
  () => import("./pages/deployment-calendar"),
  "DeploymentCalendarPage",
);
const BackupHealthPage = lazyRouteComponent(
  () => import("./pages/backup-health"),
  "BackupHealthPage",
);
const QaConfigurationPage = lazyRouteComponent(
  () => import("./pages/qa-configuration"),
  "QaConfigurationPage",
);
const ProjectWebhooks = lazyRouteComponent(webhookPages, "ProjectWebhooks");
const ProjectWebhook = lazyRouteComponent(webhookPages, "ProjectWebhook");

const rootRoute = createRootRouteWithContext<{ queryClient: QueryClient }>()({
  loader: ({ context }) => context.queryClient.query(meQuery),
  component: Frame,
  notFoundComponent: NotFound,
  errorComponent: ErrorPage,
});

const homeRoute = createRoute({
  getParentRoute: () => rootRoute,
  path: "/",
  loader: ({ context }) => context.queryClient.query(rolesQuery),
  component: Home,
});

const notificationsRoute = createRoute({
  getParentRoute: () => rootRoute,
  path: "notifications",
  // ?show=unread: only unread ones.
  validateSearch: (search: Record<string, unknown>): { show?: "unread" } =>
    search["show"] === "unread" ? { show: "unread" } : {},
  component: Notifications,
});

const workRoute = createRoute({
  getParentRoute: () => rootRoute,
  path: "work",
  // ?open=true: work open to your lab roles; ?project=, ?type=, ?state=, ?sort=-updated_at.
  validateSearch: validateWorkSearch,
  component: Work,
});

// The reviews you're named for (ADR 0340), and for a project's Admins, those that need
// someone else: ?project=.
const workReviewsRoute = createRoute({
  getParentRoute: () => rootRoute,
  path: "work/reviews",
  validateSearch: (search: Record<string, unknown>): { project?: string | undefined } => {
    const { project } = validateWorkSearch(search);
    return project ? { project } : {};
  },
  component: ReviewInbox,
});

const workSubstitutesRoute = createRoute({
  getParentRoute: () => rootRoute,
  path: "work/substitutes",
  validateSearch: (search: Record<string, unknown>): { project?: string | undefined } => {
    const { project } = validateWorkSearch(search);
    return project ? { project } : {};
  },
  component: ReviewSubstitutes,
});

// A saved search, by its own address: the sidebar's saved views (ADR 0176) link here.
const savedSearchRoute = createRoute({
  getParentRoute: () => rootRoute,
  path: "saved-searches/$savedId",
  loader: async ({ context, params }) => {
    const { openSavedSearch } = await savedSearchPages();
    await openSavedSearch(context.queryClient, params.savedId);
  },
  component: SavedSearchPage,
});

// The admin area (ADR 0176): its pages are in its frame, not the main layout.
const adminRoute = createRoute({
  getParentRoute: () => rootRoute,
  path: "admin",
  staticData: { admin: true },
});

const costsRoute = createRoute({
  getParentRoute: () => adminRoute,
  path: "costs",
  // ?month=2026-11&by=team: another month, grouped another way.
  validateSearch: validateCostsSearch,
  component: OrgCosts,
});

const computeRoute = createRoute({ getParentRoute: () => adminRoute, path: "compute" });

const computeOverviewRoute = createRoute({
  getParentRoute: () => computeRoute,
  path: "/",
  component: ComputeOverviewPage,
});

const computeWorkersRoute = createRoute({
  getParentRoute: () => computeRoute,
  path: "workers",
  // ?tier=backend: only that tier's workers; ?state=pending: those waiting for approval.
  validateSearch: validateWorkersSearch,
  loaderDeps: ({ search }): Omit<WorkerFilter, "revoked"> => ({
    tier: search.tier ?? "all",
    state: search.state ?? "all",
  }),
  // A Compute admin's reads only, each asked once; each section says in place what it
  // couldn't read.
  loader: async ({ context, deps }) => {
    const [me, { loadWorkers }] = await Promise.all([
      context.queryClient.query(meQuery),
      workersPages(),
    ]);
    if (me.can.manage_compute) await loadWorkers(context.queryClient, deps);
  },
  component: ComputeWorkersPage,
});

const computeQuotasRoute = createRoute({
  getParentRoute: () => computeRoute,
  path: "quotas",
  component: ComputeQuotasPage,
});

const computeSlurmRoute = createRoute({
  getParentRoute: () => computeRoute,
  path: "slurm",
  component: ComputeSlurmPage,
});

const computeVolumesRoute = createRoute({
  getParentRoute: () => computeRoute,
  path: "volumes",
  component: ComputeVolumes,
});

const computeImagesRoute = createRoute({
  getParentRoute: () => computeRoute,
  path: "images",
  component: ComputeImages,
});

// Teams (ADR 0364): the list, a team's page with its roster, and its settings.
const teamsRoute = createRoute({ getParentRoute: () => rootRoute, path: "teams" });

const teamListRoute = createRoute({
  getParentRoute: () => teamsRoute,
  path: "/",
  // The team pages' reads come with their code, not the app's start.
  loader: async ({ context }) => {
    const { teamsQuery } = await import("./teams");
    return context.queryClient.query(teamsQuery);
  },
  component: TeamList,
});

const teamRoute = createRoute({
  getParentRoute: () => teamsRoute,
  path: "$slug",
  loader: async ({ context, params }) => {
    const { teamQuery } = await import("./teams");
    return context.queryClient.query(teamQuery(params.slug));
  },
});

const teamPageRoute = createRoute({
  getParentRoute: () => teamRoute,
  path: "/",
  // Its projects and roster, read before it's shown, so nothing read late moves it.
  loader: async ({ context, params }) => {
    const { teamMembersQuery, teamProjectsQuery, teamQuery } = await import("./teams");
    const team = await context.queryClient.query(teamQuery(params.slug));
    await Promise.all([
      context.queryClient.query(teamMembersQuery(team.id)),
      context.queryClient.query(teamProjectsQuery(team.id)),
    ]);
  },
  component: TeamPage,
});

const teamSettingsRoute = createRoute({
  getParentRoute: () => teamRoute,
  path: "settings",
  component: TeamSettings,
});

const projectsRoute = createRoute({ getParentRoute: () => rootRoute, path: "projects" });

const projectListRoute = createRoute({
  getParentRoute: () => projectsRoute,
  path: "/",
  component: ProjectList,
});

const projectNewRoute = createRoute({
  getParentRoute: () => projectsRoute,
  path: "new",
  staticData: { narrow: true },
  // ?team=<slug> preselects the team, for "New project" on a team's page.
  validateSearch: (search: Record<string, unknown>): { team?: string } =>
    typeof search["team"] === "string" ? { team: search["team"] } : {},
  loaderDeps: ({ search }) => ({ team: search.team }),
  // Its fields' answers, before it's drawn: arriving later, they'd move Create project.
  loader: async ({ context, deps }) => {
    await (await projectNewPage()).loadProjectNew(context.queryClient, deps.team);
  },
  component: ProjectNew,
});

const projectRoute = createRoute({
  getParentRoute: () => projectsRoute,
  path: "$slug",
  loader: ({ context, params }) => context.queryClient.query(projectPageQuery(params.slug)),
  component: () => (
    <>
      <ProjectTabs />
      <Outlet />
    </>
  ),
});

const projectOverviewRoute = createRoute({
  getParentRoute: () => projectRoute,
  path: "/",
  component: ProjectOverview,
});

const projectMembersRoute = createRoute({
  getParentRoute: () => projectRoute,
  path: "members",
  component: ProjectMembers,
});

const projectEntitiesRoute = createRoute({
  getParentRoute: () => projectRoute,
  path: "entities",
  // ?type=iki/dna.DNASequence: one type and its subtypes; ?show=archived|all.
  validateSearch: validateEntitySearch,
  // Keep the grid's toolbar stable as the first page opens. Nothing waits on more than it
  // needs: the installed types and the project start at once, and once the project is
  // found, its tab's read and the grid's first page start beside its header's.
  loader: ({ context, location, params }) => {
    const types = context.queryClient.query(typesQuery);
    const project = context.queryClient.query(projectQuery(params.slug));
    void Promise.all([projectEntitiesPage(), project, types]).then(
      ([page, found, installed]) => {
        page.loadFirstPage(
          context.queryClient,
          found,
          installed,
          validateEntitySearch(location.search),
        );
      },
      // The grid reads its own, and says what went wrong.
      () => undefined,
    );
    return Promise.all([
      types,
      project.then((found) =>
        found.can.read ? context.queryClient.query(projectRecordsQuery(found.id)) : null,
      ),
    ]);
  },
  component: ProjectEntities,
});

// Its notebook (ADR 0335): ?q=, ?show=archived, ?new=entry.
const projectNotebookRoute = createRoute({
  getParentRoute: () => projectRoute,
  path: "notebook",
  validateSearch: validateNotebookSearch,
  loader: ({ context }) => context.queryClient.query(typesQuery),
  component: ProjectNotebook,
});

// Its notebook library (ADR 0335): protocols, and entry templates.
const projectProtocolsRoute = createRoute({
  getParentRoute: () => projectRoute,
  path: "notebook/protocols",
  component: ProtocolLibrary,
});

const projectProtocolRoute = createRoute({
  getParentRoute: () => projectRoute,
  path: "notebook/protocols/$ref",
  component: ProtocolPage,
});

// ?q=, ?show=retired|archived.
const projectTemplatesRoute = createRoute({
  getParentRoute: () => projectRoute,
  path: "notebook/templates",
  validateSearch: validateTemplateLibrarySearch,
  component: TemplateLibrary,
});

// ?edit=true: open to be written, as a new template is.
const projectTemplateRoute = createRoute({
  getParentRoute: () => projectRoute,
  path: "notebook/templates/$ref",
  validateSearch: validateTemplateSearch,
  loader: ({ context }) => context.queryClient.query(typesQuery),
  component: TemplatePage,
});

// ?from=<HRID>: the earlier edition, compared with $ref; the one before it without.
const projectTemplateCompareRoute = createRoute({
  getParentRoute: () => projectRoute,
  path: "notebook/templates/$ref/compare",
  validateSearch: validateTemplateCompareSearch,
  component: TemplateCompare,
});

const projectFoldersRoute = createRoute({
  getParentRoute: () => projectRoute,
  path: "folders",
  // ?folder=<id>: the folder you're in, the top level without; ?type=, ?sort=-updated_at|-created_at.
  validateSearch: validateFolderSearch,
  component: lazyRouteComponent(() => import("./pages/project-folders"), "ProjectFolders"),
});

const projectRequestsRoute = createRoute({
  getParentRoute: () => projectRoute,
  path: "requests",
  // ?side=received|sent: the requests sent to it as a service, or those it sent (ADR 0132);
  // the rest as the entities grid's.
  validateSearch: validateRequestsSearch,
  // Its grid's toolbar draws once, as the entities grid's does: with the plugins' other
  // views of the results, if they can be listed.
  loader: ({ context }) =>
    Promise.all([
      context.queryClient.query(typesQuery),
      context.queryClient.query(componentsQuery).catch(() => undefined),
    ]),
  component: ProjectRequestsPage,
});

const projectStockRoute = createRoute({
  getParentRoute: () => projectRoute,
  path: "stock",
  component: ProjectStock,
});

const projectEntityNewRoute = createRoute({
  getParentRoute: () => projectRoute,
  path: "entities/new",
  // ?type=iki/dna.DNASequence: its form; without one, a choice of types first. With
  // ?entry=…&step=…&stepKey=…, a request sent from that notebook step (ADR 0335).
  validateSearch: validateNewRecordSearch,
  // With what its file fields say they take, so their help lines are whole when drawn.
  loader: async ({ context }) => {
    await Promise.all([
      context.queryClient.query(typesQuery),
      import("./entity-inputs").then(({ loadFileRules }) => loadFileRules(context.queryClient)),
    ]);
  },
  component: NewEntity,
});

const projectRunsRoute = createRoute({
  getParentRoute: () => projectRoute,
  path: "runs",
  // ?status=failed: only runs with that status.
  validateSearch: (search: Record<string, unknown>): { status?: RunStatus } =>
    typeof search["status"] === "string" && search["status"] in RUN_STATUS
      ? { status: search["status"] as RunStatus }
      : {},
  component: ProjectRuns,
});

const projectFilesRoute = createRoute({
  getParentRoute: () => projectRoute,
  path: "files",
  // ?q=, ?format=, ?from=, ?to=, ?sample=, ?run=, ?sort= (ADR 0177).
  validateSearch: validateFileSearch,
  component: ProjectFiles,
});

// Its instrument collection rules (row 62ak), under Files, for its Admins. Each page reads
// what it shows before it's shown.
const collectionRulesRoute = createRoute({
  getParentRoute: () => projectRoute,
  path: "files/collection",
  loader: ({ context, params }) =>
    collectionPages().then((m) => m.loadRules(context.queryClient, params.slug)),
  component: lazyRouteComponent(collectionPages, "CollectionRules"),
});

const collectionRuleNewRoute = createRoute({
  getParentRoute: () => projectRoute,
  path: "files/collection/new",
  component: lazyRouteComponent(collectionPages, "NewCollectionRule"),
});

const collectionRuleRoute = createRoute({
  getParentRoute: () => projectRoute,
  path: "files/collection/$ruleId",
  // ?show=unmatched: only the files nothing is linked to; ?acquisition=: one acquisition's.
  validateSearch: ({ show, acquisition }: Record<string, unknown>) => ({
    ...(show === "unmatched" ? { show: "unmatched" as const } : {}),
    ...(typeof acquisition === "string" && acquisition ? { acquisition } : {}),
  }),
  loaderDeps: ({ search }) => search,
  loader: ({ context, params, deps }) =>
    collectionPages().then((m) =>
      m.loadRule(context.queryClient, params.slug, params.ruleId, deps),
    ),
  component: lazyRouteComponent(collectionPages, "CollectionRulePage"),
});

const collectionRuleEditRoute = createRoute({
  getParentRoute: () => projectRoute,
  path: "files/collection/$ruleId/edit",
  component: lazyRouteComponent(collectionPages, "EditCollectionRule"),
});

const projectRunNewRoute = createRoute({
  getParentRoute: () => projectRoute,
  path: "runs/new",
  // ?entities=PRT-000001,PRT-000002: what it runs on; ?action=iki/protein.compute_properties.
  validateSearch: validateNewRunSearch,
  loader: ({ context }) => context.queryClient.query(typesQuery),
  component: NewRun,
});

const WORKFLOW_STATUSES = ["running", "succeeded", "failed", "cancelled"] as const;

const projectWorkflowsRoute = createRoute({
  getParentRoute: () => projectAutomationRoute,
  path: "workflows",
  // ?status=failed: only workflow runs with that status.
  validateSearch: (
    search: Record<string, unknown>,
  ): { status?: (typeof WORKFLOW_STATUSES)[number] } => {
    const status = WORKFLOW_STATUSES.find((s) => s === search["status"]);
    return status ? { status } : {};
  },
  component: ProjectWorkflows,
});

const projectWorkflowNewRoute = createRoute({
  getParentRoute: () => projectAutomationRoute,
  path: "workflows/new",
  // ?workflow=acme/protein_translation.translate_and_characterize: its form.
  validateSearch: (search: Record<string, unknown>): { workflow?: string | undefined } =>
    typeof search["workflow"] === "string" && search["workflow"]
      ? { workflow: search["workflow"] }
      : {},
  loader: ({ context }) => context.queryClient.query(typesQuery),
  component: NewWorkflowRun,
});

const projectTriggersRoute = createRoute({
  getParentRoute: () => projectAutomationRoute,
  path: "triggers",
  // ?trigger=iki/inventory.hold_derived_tubes: only what that trigger fired.
  validateSearch: (search: Record<string, unknown>): { trigger?: string | undefined } =>
    typeof search["trigger"] === "string" && search["trigger"]
      ? { trigger: search["trigger"] }
      : {},
  component: ProjectTriggers,
});

// A project's Automation tab (ADR 0176): its workflows, triggers and webhooks, each a tab
// of its own under it. Its own address opens the first of them the reader may see.
const projectAutomationRoute = createRoute({
  getParentRoute: () => projectRoute,
  path: "automation",
});

const projectAutomationIndexRoute = createRoute({
  getParentRoute: () => projectAutomationRoute,
  path: "/",
  beforeLoad: async ({ context, params }) => {
    const { project } = await context.queryClient.query(projectPageQuery(params.slug));
    redirect({
      throw: true,
      to:
        !project.can.read && project.can.manage_webhooks
          ? "/projects/$slug/automation/webhooks/"
          : "/projects/$slug/automation/workflows/",
      params,
      replace: true,
    });
  },
});

// Importing a spreadsheet (ADR 0178): ?type=acme/lab.Sample, its rows' type; then its steps.
const sheetPages = () => import("./pages/spreadsheet-import");
const projectSheetImportRoute = createRoute({
  getParentRoute: () => projectRoute,
  path: "entities/import",
  validateSearch: validateNewEntitySearch,
  loader: ({ context }) => context.queryClient.query(typesQuery),
  component: lazyRouteComponent(sheetPages, "SpreadsheetImportStart"),
});

const projectSheetImportPageRoute = createRoute({
  getParentRoute: () => projectRoute,
  path: "entities/import/$importId",
  loader: ({ context }) => context.queryClient.query(typesQuery),
  component: lazyRouteComponent(sheetPages, "SpreadsheetImportPage"),
});

const projectSettingsRoute = createRoute({
  getParentRoute: () => projectRoute,
  path: "settings",
  component: ProjectSettings,
});

// The starters a project's Admins set it up from (ADR 0198): Settings' tab stays current.
const projectStartersRoute = createRoute({
  getParentRoute: () => projectRoute,
  path: "settings/starters",
  component: lazyRouteComponent(() => import("./pages/project-starters"), "ProjectStarters"),
});

// A type's review stages there (ADR 0370): its Admins compose them, as a new version.
const reviewStagesPages = () => import("./pages/review-stages");
const projectReviewStagesRoute = createRoute({
  getParentRoute: () => projectRoute,
  path: "settings/review-stages/$",
  component: lazyRouteComponent(reviewStagesPages, "ProjectReviewStages"),
});

const projectImportRoute = createRoute({
  getParentRoute: () => projectRoute,
  path: "imports/$importId",
  component: lazyRouteComponent(() => import("./pages/project-import"), "ImportPage"),
});

// Its inspection exports (ADR 0343): yours, a pack of chosen records, and each one's page.
const inspectionPages = () => import("./pages/project-inspection");
const projectInspectionRoute = createRoute({
  getParentRoute: () => projectRoute,
  path: "inspection",
  component: lazyRouteComponent(inspectionPages, "ProjectInspection"),
});

const projectInspectionExportRoute = createRoute({
  getParentRoute: () => projectRoute,
  path: "inspection/$exportId",
  component: lazyRouteComponent(inspectionPages, "InspectionPage"),
});

const projectAppDraftRoute = createRoute({
  getParentRoute: () => projectRoute,
  path: "apps/drafts/$draft",
  component: AppDraft,
});

const projectWebhooksRoute = createRoute({
  getParentRoute: () => projectAutomationRoute,
  path: "webhooks",
});

const projectWebhookListRoute = createRoute({
  getParentRoute: () => projectWebhooksRoute,
  path: "/",
  component: ProjectWebhooks,
});

const projectWebhookRoute = createRoute({
  getParentRoute: () => projectWebhooksRoute,
  path: "$webhookId",
  component: ProjectWebhook,
});

const typesRoute = createRoute({ getParentRoute: () => rootRoute, path: "types" });

const typeListRoute = createRoute({
  getParentRoute: () => typesRoute,
  path: "/",
  loader: ({ context }) => context.queryClient.query(typesQuery),
  component: TypeList,
});

// A type's name is `namespace/plugin.Type`: the rest of the path, `/` and all (ADR 0113).
const typeRoute = createRoute({
  getParentRoute: () => typesRoute,
  path: "$",
  // A lab list's options are a registry's (ADR 0270): ?project=atlas or ?registry= says whose.
  validateSearch: validateTypePageSearch,
  loader: ({ context }) => context.queryClient.query(typesQuery),
  component: TypeDetail,
});

// Every record its reader can read, across projects (ADR 0176); a type's table; a record.
const entitiesRoute = createRoute({ getParentRoute: () => rootRoute, path: "entities" });

/** What the lists across projects read before they draw: the types, and the projects their
 * Project filter offers, so nothing in the toolbar arrives late. */
const listLoader = ({ context }: { context: { queryClient: QueryClient } }) =>
  Promise.all([
    context.queryClient.query(typesQuery),
    context.queryClient.query(projectsQuery),
    context.queryClient.query(componentsQuery).catch(() => undefined),
  ]);

const allEntitiesRoute = createRoute({
  getParentRoute: () => entitiesRoute,
  path: "/",
  // ?type=, ?project=atlas, ?q=, ?filters=, ?sort=: as a project's Entities tab, across them.
  validateSearch: validateListSearch,
  loader: listLoader,
  component: AllEntities,
});

const typeTablesRoute = createRoute({ getParentRoute: () => entitiesRoute, path: "types" });

const typeTablesIndexRoute = createRoute({
  getParentRoute: () => typeTablesRoute,
  path: "/",
  component: () => <Navigate to="/entities/" replace />,
});

// A type's name is `namespace/plugin.Type`: the rest of the path, `/` and all (ADR 0113).
const typeTableRoute = createRoute({
  getParentRoute: () => typeTablesRoute,
  path: "$",
  validateSearch: validateListSearch,
  loader: listLoader,
  component: TypeTable,
});

const requestsRoute = createRoute({
  getParentRoute: () => rootRoute,
  path: "requests",
  validateSearch: validateListSearch,
  loader: listLoader,
  component: AllRequests,
});

const runsRoute = createRoute({
  getParentRoute: () => rootRoute,
  path: "runs",
  // ?status=failed, ?project=atlas.
  validateSearch: validateRunsSearch,
  loader: ({ context }) =>
    Promise.all([
      context.queryClient.query(projectsQuery),
      context.queryClient.query(actionsQuery),
    ]),
  component: AllRuns,
});

const entityRoute = createRoute({
  getParentRoute: () => entitiesRoute,
  path: "$ref",
  // ?project=atlas: that project's record, when the HRID is a registry entry's (ADR 0115).
  validateSearch: validateEntityPageSearch,
  loaderDeps: ({ search }) => ({ project: search.project }),
  loader: async ({ context, params, deps }) => {
    const [choices] = await Promise.all([
      // An HRID that several of the reader's projects have a record of: the page asks
      // which, as an answer rather than an error.
      context.queryClient.query(recordPageQuery(params.ref, deps.project)).then(
        // The parts its Overview draws for its type, loaded with it (ADR 0381).
        async (page) => {
          await (await entityPages()).loadParts(page.type);
          return null;
        },
        (error: unknown) => {
          const records = choicesIn(error);
          if (records) return records;
          throw error;
        },
      ),
      context.queryClient.query(typesQuery),
      // The router loads its routes' own components before drawing them, but RecordPages
      // is drawn by EntityOrChoice. Unloaded, it would suspend as the page is first drawn,
      // and React reveals what a fallback stood for no sooner than 300 ms after it.
      RecordPages.preload?.(),
    ]);
    return { choices };
  },
  component: EntityOrChoice,
  errorComponent: EntityError,
});

function EntityOrChoice() {
  const { choices } = entityRoute.useLoaderData();
  return choices ? <ChooseProject records={choices} /> : <RecordPages />;
}

const entityOverviewRoute = createRoute({
  getParentRoute: () => entityRoute,
  path: "/",
  loaderDeps: ({ search }) => ({ project: search.project }),
  // The record its parent reads (one read, shared), and what its Overview reads first, started
  // as soon as that comes: a sent request's samples. The parent says what a refused read means.
  loader: async ({ context, params, deps }) => {
    const [page, parts] = await Promise.all([
      context.queryClient.query(recordPageQuery(params.ref, deps.project)).catch((): null => null),
      entityPages(),
    ]);
    if (page) parts.readOverview(context.queryClient, page);
  },
  component: EntityOverview,
});

const entityEditRoute = createRoute({
  getParentRoute: () => entityRoute,
  path: "edit",
  // What its file fields say they take, so their help lines are whole when drawn.
  loader: async ({ context }) => {
    const { loadFileRules } = await import("./entity-inputs");
    await loadFileRules(context.queryClient);
  },
  component: EditEntity,
});

// Its audit trail (ADR 0176): ?view=fields, and narrowed by ?person= and ?field=.
const entityAuditRoute = createRoute({
  getParentRoute: () => entityRoute,
  path: "audit",
  validateSearch: validateAuditSearch,
  component: EntityAudit,
});

// A notebook entry's history (ADR 0335): ?from= and ?to= the revisions compared.
const entityHistoryRoute = createRoute({
  getParentRoute: () => entityRoute,
  path: "history",
  validateSearch: validateHistorySearch,
  component: NotebookHistory,
});

const entityLineageRoute = createRoute({
  getParentRoute: () => entityRoute,
  path: "lineage",
  validateSearch: validateLineageSearch,
  component: EntityLineage,
});

const entityViewerRoute = createRoute({
  getParentRoute: () => entityRoute,
  path: "viewers/$viewer",
  component: EntityViewer,
});

// A component's name is `namespace/plugin.component`, `/` and all.
const entityComponentRoute = createRoute({
  getParentRoute: () => entityRoute,
  path: "components/$",
  loader: ({ context }) => context.queryClient.query(componentsQuery),
  component: EntityComponent,
});

const entityAppRoute = createRoute({
  getParentRoute: () => entityRoute,
  path: "apps/$app",
  component: EntityApp,
});

// The record as it was at one of its revisions, read only (ADR 0189): what a witness opens
// from the evidence they sign, and its audit trail's rows open.
const entityRevisionRoute = createRoute({
  getParentRoute: () => entityRoute,
  path: "revisions/$number",
  component: RecordRevision,
});

// One of its electronic signatures, read only (ADR 0126): how its signer was authenticated,
// what it signed, and its check, for whoever reviews it.
const entitySignatureRoute = createRoute({
  getParentRoute: () => entityRoute,
  path: "signatures/$signatureId",
  component: SignaturePage,
});

// A registry's entries, for its registrars (ADR 0115).
const registryEntriesRoute = createRoute({
  getParentRoute: () => rootRoute,
  path: "registries/$registryId/entries",
  loader: ({ context }) => context.queryClient.query(typesQuery),
  component: RegistryEntries,
});

// A registry entry, by its ID or HRID: for those with a record of it, and its registrars.
const entryRoute = createRoute({
  getParentRoute: () => rootRoute,
  path: "entries/$ref",
  // ?project=atlas: a superseded lab list option's, whose records the project moves.
  validateSearch: validateEntrySearch,
  loader: ({ context, params }) =>
    Promise.all([
      context.queryClient.query(entryQuery(params.ref)),
      context.queryClient.query(typesQuery),
    ]),
  component: EntryPage,
});

// A registry entry as it was at one of its revisions, read only, as its list tells it.
const entryRevisionRoute = createRoute({
  getParentRoute: () => rootRoute,
  path: "entries/$ref/revisions/$number",
  loader: ({ context, params }) =>
    Promise.all([
      context.queryClient.query(entryQuery(params.ref)),
      context.queryClient.query(typesQuery),
    ]),
  component: EntryRevision,
});

const filesRoute = createRoute({
  getParentRoute: () => rootRoute,
  path: "files",
  // As a project's Files, and ?project=atlas.
  validateSearch: validateFileSearch,
  loader: ({ context }) => context.queryClient.query(projectsQuery),
  component: AllFiles,
});

const fileRoute = createRoute({
  getParentRoute: () => rootRoute,
  path: "files/$id",
  // The page says why if it can't be read. Its reads come with its code, not the app's start.
  loader: async ({ context, params }) => {
    const { fileQuery } = await import("./files");
    return context.queryClient.query(fileQuery(params.id)).catch(() => undefined);
  },
  component: FilePage,
});

const storageRoute = createRoute({
  getParentRoute: () => rootRoute,
  path: "storage",
  // The storage pages' reads come with their code, not the app's start.
  loader: async ({ context }) => {
    const { placesQuery } = await import("./storage");
    return context.queryClient.query(placesQuery).catch(() => undefined);
  },
  component: StoragePage,
});

const containerRoute = createRoute({
  getParentRoute: () => rootRoute,
  path: "storage/$ref",
  // A position to mark: where a scanned tube is.
  validateSearch: validateContainerSearch,
  // The page says why if it can't be read.
  loader: async ({ context, params }) => {
    const { containerQuery } = await import("./storage");
    return context.queryClient.query(containerQuery(params.ref)).catch(() => undefined);
  },
  component: ContainerPage,
});

const receiveRoute = createRoute({
  getParentRoute: () => rootRoute,
  path: "storage/receive/$ref",
  loader: async ({ context, params }) => {
    const { receiptsQuery } = await import("./storage");
    return context.queryClient.query(receiptsQuery(params.ref)).catch(() => undefined);
  },
  component: ReceivePage,
});

const reconcileRoute = createRoute({
  getParentRoute: () => rootRoute,
  path: "storage/reconciliations/$id",
  loader: async ({ context, params }) => {
    const { reconciliationQuery } = await import("./storage");
    return context.queryClient.query(reconciliationQuery(params.id)).catch(() => undefined);
  },
  component: ReconcilePage,
});

const runRoute = createRoute({
  getParentRoute: () => rootRoute,
  path: "runs/$ref",
  component: RunPage,
});

const batchRoute = createRoute({
  getParentRoute: () => rootRoute,
  path: "batches/$ref",
  // ?status=failed: only its runs with that status.
  validateSearch: (search: Record<string, unknown>): { status?: RunStatus } =>
    typeof search["status"] === "string" && search["status"] in RUN_STATUS
      ? { status: search["status"] as RunStatus }
      : {},
  loader: ({ context, params }) =>
    Promise.all([
      context.queryClient.query(batchQuery(params.ref)),
      context.queryClient.query(actionsQuery),
    ]),
  component: BatchPage,
});

const workflowRunRoute = createRoute({
  getParentRoute: () => rootRoute,
  path: "workflow-runs/$ref",
  loader: ({ context, params }) => context.queryClient.query(workflowRunQuery(params.ref)),
  component: WorkflowRunPage,
});

const orgWebhooksRoute = createRoute({ getParentRoute: () => adminRoute, path: "webhooks" });

const orgWebhookListRoute = createRoute({
  getParentRoute: () => orgWebhooksRoute,
  path: "/",
  component: OrgWebhooks,
});

const orgWebhookRoute = createRoute({
  getParentRoute: () => orgWebhooksRoute,
  path: "$webhookId",
  component: OrgWebhook,
});

const outsideApisRoute = createRoute({
  getParentRoute: () => adminRoute,
  path: "outside-apis",
  // Loaded with its page, so the app doesn't start with it.
  loader: async ({ context }) => {
    const { outsideApisQuery } = await import("./outside-apis");
    return context.queryClient.query(outsideApisQuery);
  },
  component: OutsideApisSettings,
});

// Admin → Review procedures (ADR 0302): the deployment's default review for each type.
const reviewDefaultsRoute = createRoute({
  getParentRoute: () => adminRoute,
  path: "review-procedures",
  // Loaded with its page, so the app doesn't start with it.
  loader: async ({ context }) => {
    const { deploymentStartersQuery } = await import("./starters");
    return context.queryClient.query(deploymentStartersQuery);
  },
  component: ReviewDefaults,
});

// Admin → Review procedures → a type’s default review stages, composed by an Org Admin.
const reviewDefaultStagesRoute = createRoute({
  getParentRoute: () => adminRoute,
  path: "review-procedures/stages/$",
  component: lazyRouteComponent(reviewStagesPages, "DeploymentReviewStages"),
});

// Admin → Backup health (ADR 0366): the deployment's backups against their targets.
const backupHealthRoute = createRoute({
  getParentRoute: () => adminRoute,
  path: "backup-health",
  // Loaded with its page, so the app doesn't start with it.
  loader: async ({ context }) => {
    const { backupHealthQuery } = await import("./backup-health");
    return context.queryClient.query(backupHealthQuery);
  },
  component: BackupHealthPage,
});

// Admin → QA configuration (ADR 0392): the deployment's configuration, for Org Admins and
// Auditors to keep with a qualification packet. The page reads it itself, once, so that
// someone it isn't for is told so without a request, and what it saves is what it shows.
const qaConfigurationRoute = createRoute({
  getParentRoute: () => adminRoute,
  path: "qa-configuration",
  component: QaConfigurationPage,
});

// Admin → Moves (ADR 0380): work moving here from another deployment, and out.
const movePages = () => import("./pages/moves");
const movesRoute = createRoute({
  getParentRoute: () => adminRoute,
  path: "moves",
  loader: async ({ context }) => {
    const { incomingMovesQuery, outgoingMovesQuery } = await import("./moves");
    await Promise.all([
      context.queryClient.query(incomingMovesQuery),
      context.queryClient.query(outgoingMovesQuery),
    ]);
  },
  component: lazyRouteComponent(movePages, "MovesPage"),
});
const moveRoute = createRoute({
  getParentRoute: () => adminRoute,
  path: "moves/$moveId",
  loader: async ({ context, params }) => {
    const { incomingMoveQuery } = await import("./moves");
    return context.queryClient.query(incomingMoveQuery(params.moveId));
  },
  component: lazyRouteComponent(movePages, "MovePage"),
});

// Admin → Time zone (DA-S-5): the zone new projects start in, for Org Admins.
const deploymentCalendarRoute = createRoute({
  getParentRoute: () => adminRoute,
  path: "time-zone",
  // Loaded with its page, so the app doesn't start with it.
  loader: async ({ context }) => {
    const { deploymentCalendarQuery } = await import("./calendar");
    return context.queryClient.query(deploymentCalendarQuery);
  },
  component: DeploymentCalendarPage,
});

// Admin → Quarantine (ADR 0217): the files the malware scan holds, and one's finding.
const quarantineRoute = createRoute({ getParentRoute: () => adminRoute, path: "quarantine" });

const quarantineListRoute = createRoute({
  getParentRoute: () => quarantineRoute,
  path: "/",
  // ?status=released&state=infected&q=plate: released ones, malware findings, by name.
  validateSearch: validateQuarantineSearch,
  component: QuarantinePage,
});

const quarantinedRoute = createRoute({
  getParentRoute: () => quarantineRoute,
  path: "$decisionId",
  component: QuarantinedPage,
});

const routeTree = rootRoute.addChildren([
  savedSearchRoute,
  homeRoute,
  notificationsRoute,
  workRoute,
  workReviewsRoute,
  workSubstitutesRoute,
  projectsRoute.addChildren([
    projectListRoute,
    projectNewRoute,
    projectRoute.addChildren([
      projectOverviewRoute,
      projectMembersRoute,
      projectEntitiesRoute,
      projectNotebookRoute,
      projectProtocolsRoute,
      projectProtocolRoute,
      projectTemplatesRoute,
      projectTemplateRoute,
      projectTemplateCompareRoute,
      projectFoldersRoute,
      projectRequestsRoute,
      projectStockRoute,
      projectEntityNewRoute,
      projectSheetImportRoute,
      projectSheetImportPageRoute,
      projectRunsRoute,
      projectRunNewRoute,
      projectFilesRoute,
      collectionRulesRoute,
      collectionRuleNewRoute,
      collectionRuleRoute,
      collectionRuleEditRoute,
      projectAutomationRoute.addChildren([
        projectAutomationIndexRoute,
        projectWorkflowsRoute,
        projectWorkflowNewRoute,
        projectTriggersRoute,
        projectWebhooksRoute.addChildren([projectWebhookListRoute, projectWebhookRoute]),
      ]),
      projectSettingsRoute,
      projectStartersRoute,
      projectReviewStagesRoute,
      projectImportRoute,
      projectInspectionRoute,
      projectInspectionExportRoute,
      projectAppDraftRoute,
    ]),
  ]),
  teamsRoute.addChildren([
    teamListRoute,
    teamRoute.addChildren([teamPageRoute, teamSettingsRoute]),
  ]),
  typesRoute.addChildren([typeListRoute, typeRoute]),
  entitiesRoute.addChildren([
    allEntitiesRoute,
    typeTablesRoute.addChildren([typeTablesIndexRoute, typeTableRoute]),
    entityRoute.addChildren([
      entityOverviewRoute,
      entityEditRoute,
      entityAuditRoute,
      entityHistoryRoute,
      entityLineageRoute,
      entityViewerRoute,
      entityComponentRoute,
      entityAppRoute,
      entityRevisionRoute,
      entitySignatureRoute,
    ]),
  ]),
  requestsRoute,
  runsRoute,
  filesRoute,
  fileRoute,
  storageRoute,
  receiveRoute,
  reconcileRoute,
  containerRoute,
  registryEntriesRoute,
  entryRoute,
  entryRevisionRoute,
  runRoute,
  batchRoute,

  workflowRunRoute,
  adminRoute.addChildren([
    costsRoute,
    computeRoute.addChildren([
      computeOverviewRoute,
      computeWorkersRoute,
      computeQuotasRoute,
      computeSlurmRoute,
      computeVolumesRoute,
      computeImagesRoute,
    ]),
    orgWebhooksRoute.addChildren([orgWebhookListRoute, orgWebhookRoute]),
    outsideApisRoute,
    reviewDefaultsRoute,
    reviewDefaultStagesRoute,
    quarantineRoute.addChildren([quarantineListRoute, quarantinedRoute]),
    backupHealthRoute,
    qaConfigurationRoute,
    movesRoute,
    moveRoute,
    deploymentCalendarRoute,
  ]),
]);

/** The app's router; tests pass a memory history. */
export function createAppRouter(history?: RouterHistory) {
  return createRouter({
    routeTree,
    context: { queryClient },
    trailingSlash: "always",
    defaultPreload: "intent",
    // Loaders read through TanStack Query, which does the caching.
    defaultPreloadStaleTime: 0,
    scrollRestoration: true,
    ...(history ? { history } : {}),
  });
}

export const router = createAppRouter();

declare module "@tanstack/react-router" {
  interface Register {
    router: typeof router;
  }
}
