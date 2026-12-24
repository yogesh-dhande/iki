/**
 * The QA configuration report (ADR 0392), as Admin → QA configuration shows it to Org Admins
 * and Auditors: the deployment's configuration for a qualification packet. The page reads the
 * report once and keeps the response's own text, so what it shows and what it saves as JSON
 * are the same document, byte for byte.
 */

import { unwrap, type Schemas } from "@ikisci/sdk";
import { queryOptions } from "@tanstack/react-query";

import { iki } from "./api";

export type QaConfiguration = Schemas["QaConfigurationOut"];
export type QaProject = Schemas["QaProject"];
export type QaReviewType = Schemas["QaReviewType"];
export type QaChoice = Schemas["QaChoice"];
export type QaFlow = Schemas["QaFlow"];
export type QaFreshSignInObservation = Schemas["QaFreshSignInObservation"];

/** The report as the server sent it, and as the page reads it. */
export interface QaReport {
  text: string;
  report: QaConfiguration;
}

/**
 * Read once each time the page opens, and never again behind the reader's back: a report is
 * dated, and the copy on screen is the one saved. Opening the page again reads a new one.
 */
export const qaConfigurationQuery = queryOptions({
  queryKey: ["qa-configuration"],
  queryFn: async ({ signal }): Promise<QaReport> => {
    const text = unwrap<string>(
      await iki.GET("/api/v1/qa-configuration", { signal, parseAs: "text" }),
    );
    return { text, report: JSON.parse(text) as QaConfiguration };
  },
  staleTime: Infinity,
  gcTime: 0,
  refetchOnWindowFocus: false,
  refetchOnReconnect: false,
});

/** "iki-qa-configuration-1.4.0-2026-12-24.json": the release, and the date it was made. */
export function downloadName(report: QaConfiguration): string {
  const release = report.release.replace(/[^A-Za-z0-9._-]+/g, "-");
  return `iki-qa-configuration-${release}-${report.generated_at.slice(0, 10)}.json`;
}

/** "1 day", "48 hours": a count of something. */
export function plural(count: number, unit: string): string {
  return `${count.toLocaleString("en-GB")} ${unit}${count === 1 ? "" : "s"}`;
}

/** "90 days", "1 day and 6 hours", "11 minutes and 40 seconds": a span, exactly. */
export function span(seconds: number): string {
  const parts: string[] = [];
  let left = Math.max(0, Math.round(seconds));
  for (const [unit, size] of [
    ["day", 86400],
    ["hour", 3600],
    ["minute", 60],
    ["second", 1],
  ] as const) {
    if (left >= size) {
      parts.push(plural(Math.floor(left / size), unit));
      left %= size;
    }
  }
  if (!parts.length) return "0 seconds";
  return parts.length < 2
    ? parts.join("")
    : `${parts.slice(0, -1).join(", ")} and ${parts.at(-1) ?? ""}`;
}

/** One row of the review flows table: a record type, the projects it's for, and its choice. */
export interface FlowRow {
  type: QaReviewType;
  /** The projects the row is for: null for those without a choice of their own. */
  project: QaProject | null;
  /** The choice's id as the report gives it, and the choice it names, if listed. */
  choiceId: string | null;
  choice: QaChoice | null;
  flow: QaFlow | null;
}

const byName = (a: QaProject, b: QaProject) => a.name.localeCompare(b.name);

/**
 * For each reviewed type, the choice new records follow: a project's own, if it has one for
 * the type or an ancestor, otherwise the deployment's default. A type whose records follow
 * another record has one row and no choice.
 */
export function flowRows(report: QaConfiguration): FlowRow[] {
  const choices = new Map(report.choices.map((c) => [c.id, c]));
  const flows = new Map(report.review_flows.map((f) => [f.id, f]));
  const projects = [...report.projects].sort(byName);
  const row = (type: QaReviewType, project: QaProject | null, id: string | null): FlowRow => {
    const choice = id ? (choices.get(id) ?? null) : null;
    return {
      type,
      project,
      choiceId: id,
      choice,
      flow: choice ? (flows.get(choice.flow_id) ?? null) : null,
    };
  };
  return report.review_types.flatMap((type) => {
    if (type.pinned_at === "reference") return [row(type, null, null)];
    const own = projects.flatMap((p) => {
      const id = p.choice_overrides[type.entity_type];
      return id ? [row(type, p, id)] : [];
    });
    return [row(type, null, type.default_choice_id), ...own];
  });
}

/** The types each project has a choice of its own for, by label. */
export function ownChoices(report: QaConfiguration, project: QaProject): string[] {
  return report.review_types
    .filter((t) => project.choice_overrides[t.entity_type])
    .map((t) => typeLabel(report, t.entity_type));
}

/** A type's label, as the report gives it, or its qualified name where it gives none. */
export function typeLabel(report: QaConfiguration, name: string): string {
  return (
    report.type_labels?.[name] ??
    report.review_types.find((t) => t.entity_type === name)?.label ??
    name
  );
}

/**
 * The lab role labels that name more than one role in the report: beside those, the role's
 * name tells them apart. The report already disambiguates labels two roles share, so this is
 * a guard for older documents.
 */
export function sharedRoleLabels(report: QaConfiguration): Set<string> {
  const named = new Map<string, Set<string>>();
  for (const choice of report.choices) {
    for (const [slot, role] of Object.entries(choice.slots)) {
      const label = choice.role_labels?.[slot];
      if (!label) continue;
      named.set(label, (named.get(label) ?? new Set()).add(role));
    }
  }
  return new Set([...named].filter(([, roles]) => roles.size > 1).map(([label]) => label));
}

/**
 * Who changed a project's regulation, and which way: "Turned on by Dorothy Hodgkin", "Turned
 * off by unknown"; "Changed by …" where the report doesn't say which way; null for no
 * recorded change.
 */
export function regulationChange(project: QaProject): string | null {
  const name = project.regulated_changed_by?.name ?? "unknown";
  if (project.regulated_changed_to === true) return `Turned on by ${name}`;
  if (project.regulated_changed_to === false) return `Turned off by ${name}`;
  if (project.regulated_changed_by || project.regulated_changed_at) return `Changed by ${name}`;
  return null;
}

/** A flow's label with its procedure's: "Result review: Regulated QC", or its id if unlisted. */
export function flowLabel(report: QaConfiguration, id: string): string {
  const flow = report.review_flows.find((f) => f.id === id);
  return flow ? `${flow.procedure_label}: ${flow.label}` : id;
}
