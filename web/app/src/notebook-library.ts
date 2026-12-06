/**
 * A project's notebook library (ADR 0335): its protocols, each a method with versions
 * signed before they're published, and its entry templates, reusable blank forms with approved editions.
 * Either can be shared with chosen projects or the whole deployment; a project reads what's
 * shared with it through its own ID, and runs or starts from it there.
 */

import { unwrap, type Schemas } from "@ikisci/sdk";
import { queryOptions } from "@tanstack/react-query";

import { everyPage, iki } from "./api";
import { formatDateTime, NOTEBOOK } from "./entities";
import { PROTOCOL_PUBLICATION } from "./status-words";

export type Protocol = Schemas["NotebookProtocolOut"];
export type ProtocolVersion = Schemas["ProtocolVersionOut"];
export type ProtocolVersionRow = Schemas["ProtocolVersionSummary"];
export type Template = Schemas["NotebookTemplateOut"];
export type TemplateRow = Schemas["NotebookTemplateSummary"];
export type TemplateEditionRow = Schemas["NotebookTemplateEditionRow"];
export type Sharing = Schemas["NotebookSharing"];
export type EntryKind = Schemas["NotebookStartFromIn"]["entry_kind"] & string;
export type CopyPreview = Schemas["NotebookCopyPreview"];
export type ResultColumns = Schemas["NotebookResultColumnsOut"];

export const PROTOCOL = "iki/core.NotebookProtocol";
export const PROTOCOL_VERSION = "iki/core.NotebookProtocolVersion";
export const TEMPLATE = "iki/core.NotebookTemplate";
export const TEMPLATE_MANAGER = "iki/core.template_manager";
export const PRIVATE: Sharing = { scope: "project", projects: [] };

/** A library record's fields its page shows its own way: its method, and who can use it. */
export const LIBRARY_FIELDS = new Set(["body", "sharing"]);

/** Whether the type is one of the notebook library's: a protocol, its version, a template. */
export function libraryType(type: { name: string } | undefined): boolean {
  return Boolean(type && [PROTOCOL, PROTOCOL_VERSION, TEMPLATE].includes(type.name));
}

const LIBRARY = [...NOTEBOOK, "library"] as const;

/** How a kind of entry reads in a sentence and a list. */
export const KIND_LABEL: Record<EntryKind, string> = { note: "Note", experiment: "Experiment" };

/** Whether this person keeps the project's templates: they edit the project, and hold its
 * Template manager role. */
export function managesTemplates(project: {
  can: { edit: boolean };
  archived: boolean;
  my_lab_roles: readonly string[];
}): boolean {
  return project.can.edit && !project.archived && project.my_lab_roles.includes(TEMPLATE_MANAGER);
}

/** Who can start from it, in a sentence. */
export function sharingText(
  sharing: Sharing | null | undefined,
  names: ReadonlyMap<string, string>,
) {
  if (!sharing || sharing.scope === "project") return "Only this project";
  if (sharing.scope === "deployment") return "Every project";
  const listed = (sharing.projects ?? []).map((id) => names.get(id) ?? "a project you can’t see");
  return listed.length === 1
    ? `This project and ${listed[0] ?? ""}`
    : `This project and ${String(listed.length)} others`;
}

// --- Protocols ---------------------------------------------------------------------------

/** The project's protocols and those shared with it. */
export function protocolsQuery(projectId: string) {
  return queryOptions({
    queryKey: [...LIBRARY, "protocols", projectId],
    queryFn: ({ signal }) =>
      everyPage(async (page) =>
        unwrap(
          await iki.GET("/api/v1/notebook-protocols", {
            params: { query: { project_id: projectId, ...page } },
            signal,
          }),
        ),
      ),
  });
}

/** One protocol, read as the project sees it: its own, or shared with it. */
export function protocolQuery(ref: string, projectId: string) {
  return queryOptions({
    queryKey: [...LIBRARY, "protocol", ref, projectId],
    queryFn: async ({ signal }) =>
      unwrap(
        await iki.GET("/api/v1/notebook-protocols/{ref}", {
          params: { path: { ref }, query: { project_id: projectId } },
          signal,
        }),
      ),
  });
}

/** Its versions, newest first: all of them for its own project, the one in effect for a
 * project it's shared with. */
export function protocolVersionsQuery(ref: string, projectId: string) {
  return queryOptions({
    queryKey: [...LIBRARY, "protocol", ref, projectId, "versions"],
    queryFn: ({ signal }) =>
      everyPage(async (page) =>
        unwrap(
          await iki.GET("/api/v1/notebook-protocols/{ref}/versions", {
            params: { path: { ref }, query: { project_id: projectId, ...page } },
            signal,
          }),
        ),
      ),
  });
}

/** One version and its method, as `projectId` reads it (none: its own project). */
export function protocolVersionQuery(ref: string, projectId?: string) {
  return queryOptions({
    queryKey: [...LIBRARY, "version", ref, projectId ?? ""],
    queryFn: async ({ signal }) =>
      unwrap(
        await iki.GET("/api/v1/notebook-protocol-versions/{ref}", {
          params: { path: { ref }, query: projectId ? { project_id: projectId } : {} },
          signal,
        }),
      ),
  });
}

/** The version that's in effect today, if one is: what entries start from. */
export function inEffect(versions: readonly ProtocolVersionRow[]): ProtocolVersionRow | undefined {
  return versions.find((v) => v.startable);
}

/** Where a version is in its life, in words: "In effect", "Published from 3 Dec 2026". */
export function versionStatus(version: ProtocolVersionRow, today: string): string {
  if (version.archived_at) return "Archived";
  if (version.startable) return "In effect";
  if (version.publication === "published") {
    return version.effective_from > today ? "Published, not yet in effect" : "Superseded";
  }
  return PROTOCOL_PUBLICATION[version.publication];
}

// --- Templates ---------------------------------------------------------------------------

/** Which of the library's templates to list: those in use with the drafts, the retired ones,
 * or the archived drafts. */
export type TemplateShow = "in_use" | "retired" | "archived";

export interface TemplateFilter {
  q: string;
  show: TemplateShow;
}

/** The project's templates and those shared with it: by default each in use, as its current
 * edition, and the drafts; a search of those finds retired ones too. */
export function templatesQuery(
  projectId: string,
  filter: TemplateFilter = { q: "", show: "in_use" },
) {
  return queryOptions({
    queryKey: [...LIBRARY, "templates", projectId, filter],
    queryFn: ({ signal }) =>
      everyPage(async (page) =>
        unwrap(
          await iki.GET("/api/v1/notebook-templates", {
            params: {
              query: {
                project_id: projectId,
                ...(filter.q.trim() ? { q: filter.q.trim() } : {}),
                ...(filter.show !== "in_use" ? { show: filter.show } : {}),
                ...page,
              },
            },
            signal,
          }),
        ),
      ),
  });
}

export function templateQuery(ref: string, projectId: string) {
  return queryOptions({
    queryKey: [...LIBRARY, "template", ref, projectId],
    queryFn: async ({ signal }) =>
      unwrap(
        await iki.GET("/api/v1/notebook-templates/{ref}", {
          params: { path: { ref }, query: { project_id: projectId } },
          signal,
        }),
      ),
  });
}

/** Every edition of a template its owning project's reader may see, newest first. */
export function templateEditionsQuery(ref: string) {
  return queryOptions({
    queryKey: [...LIBRARY, "template-editions", ref],
    queryFn: ({ signal }) =>
      everyPage(async (page) =>
        unwrap(
          await iki.GET("/api/v1/notebook-templates/{ref}/editions", {
            params: { path: { ref }, query: page },
            signal,
          }),
        ),
      ),
  });
}

/** A template edition's status, in a word or two, as the library and its page say it. */
export function templateStatus(
  template: TemplateRow,
  /** Whether it's the edition entries start from now, when the editions list says. */
  current?: boolean,
): string {
  if (template.archived_at) return "Archived";
  if (template.availability === "retired") return "Retired";
  const inUse = current ?? template.can_start;
  if (inUse) return "Current";
  // Published, but not the edition in use: a later one is, or none here.
  if (template.approved_revision !== null) {
    return current === undefined ? "Unavailable" : "Superseded";
  }
  if (template.review === "submitted") return "In review";
  if (template.review === "legacy") return "Needs approval";
  if (template.edit_reason_required) return "Returned";
  return "Draft";
}

export type TemplateRetired = NonNullable<TemplateRow["retired"]>;

/** When a template edition was retired and by whom, in a sentence: "Retired on 6 Dec 2026,
 * 10:46 PST by Alice Scientist." Who isn't said where it's read from a project it's shared
 * with. */
export function retiredWhen(retired: TemplateRetired): string {
  const who = retired.by ? ` by ${retired.by.name}` : "";
  const via = retired.agent ? ` through ${retired.agent}` : "";
  return `Retired on ${formatDateTime(retired.at)}${who}${via}.`;
}

/**
 * What publishing a template edition takes, as far as it's got: in a research project its
 * author signs and publishes it alone; under Regulated QC its author signs and submits it,
 * and an approver who didn't write it signs its approval, which publishes it, or returns it.
 */
export function templatePublishing(
  template: TemplateRow,
  current?: TemplateEditionRow,
  /** A later edition that was retired, superseding this one with it. */
  retiredLater?: TemplateEditionRow,
): string {
  const research = template.review_flow === "research";
  if (template.archived_at) return "Archived: it isn’t used, and can be restored.";
  if (template.availability === "retired") {
    return "No new entries start from it until a new edition is published. Entries started from it keep it.";
  }
  if (template.approved_revision !== null) {
    if (current && current.id !== template.id) {
      return `Superseded by edition ${String(current.edition)}: new entries start from that. Entries started from this one keep it.`;
    }
    if (retiredLater && retiredLater.edition > template.edition) {
      return `Superseded: edition ${String(retiredLater.edition)} was retired, so no edition is in use until a new one is published. Entries started from this one keep it.`;
    }
    return research
      ? "Published by its author: entries start from this edition."
      : "Approved and published: entries start from this edition.";
  }
  if (template.review === "legacy") {
    return "Written before templates were approved. Draft a new edition from it to approve it under the project’s template approval.";
  }
  if (template.review === "submitted") {
    return "Submitted. An approver who didn’t write it signs its approval, which publishes it, or returns it for correction with a reason.";
  }
  if (template.edit_reason_required) {
    return "Returned for correction. Each change needs a reason; then its author signs and submits it again.";
  }
  return research
    ? "Draft. When it’s ready, its author signs it, which publishes it. In a research project no one else needs to approve it."
    : "Draft. When it’s ready, its author signs and submits it; an approver who didn’t write it signs its approval, which publishes it.";
}

// --- Starting entries ----------------------------------------------------------------------

/** What copying an entry's revision into `projectId` carries over and leaves behind, as
 * Iki will make it: dated `date`. */
export function copyPreviewQuery(ref: string, number: number, projectId: string, date: string) {
  return queryOptions({
    queryKey: [...NOTEBOOK, "copy-preview", ref, number, projectId, date],
    queryFn: async ({ signal }) =>
      unwrap(
        await iki.GET("/api/v1/notebook-entries/{ref}/revisions/{number}/copy-preview", {
          params: { path: { ref, number }, query: { project_id: projectId, section_date: date } },
          signal,
        }),
      ),
  });
}

/** The fields a result table of `type` can take, with their units: asked of the entry it's
 * in, which checks the person can record results of that type there, or of the project
 * for a template's table. */
export function resultColumnsQuery(on: { entry: string } | { project: string }, type: string) {
  return queryOptions({
    queryKey: [...NOTEBOOK, "result-columns", "entry" in on ? on.entry : on.project, type],
    queryFn: async ({ signal }) =>
      "entry" in on
        ? unwrap(
            await iki.GET("/api/v1/notebook-entries/{ref}/result-tables/columns", {
              params: { path: { ref: on.entry }, query: { type } },
              signal,
            }),
          )
        : unwrap(
            await iki.GET("/api/v1/projects/{project_id}/notebook/result-columns", {
              params: { path: { project_id: on.project }, query: { type } },
              signal,
            }),
          ),
    staleTime: 5 * 60_000,
  });
}
