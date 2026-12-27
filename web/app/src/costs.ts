/**
 * What runs cost (ADR 0070): money and machine time as people read them, and the
 * organization's and a project's cost reports.
 */

import { unwrap, type Schemas } from "@ikisci/sdk";
import { queryOptions } from "@tanstack/react-query";

import { everyPage, iki } from "./api";

export type CostSummary = Schemas["CostSummaryOut"];
export type OrgCostsBy = "project" | "team" | "template" | "action" | "tier";

/** An amount in its currency: to the cent, and "less than $0.01" for less but not none. */
export function money(valueInCurrency: number | string, currency: string): string {
  const amount = Number(valueInCurrency);
  const format = (value: number) =>
    new Intl.NumberFormat("en-GB", {
      style: "currency",
      currency,
      currencyDisplay: "narrowSymbol",
      minimumFractionDigits: 2,
      maximumFractionDigits: 2,
    }).format(value);
  if (amount > 0 && amount < 0.005) return `less than ${format(0.01)}`;
  return format(amount);
}

/** Machine time: "45 s", "12 min", "3 h 5 min". */
export function machineTime(seconds: number): string {
  const whole = Math.max(0, Math.round(seconds));
  if (whole < 60) return `${String(whole)} s`;
  const minutes = Math.round(whole / 60);
  if (minutes < 60) return `${String(minutes)} min`;
  const hours = Math.floor(minutes / 60);
  return minutes % 60 ? `${String(hours)} h ${String(minutes % 60)} min` : `${String(hours)} h`;
}

/** A report's period includes both UTC dates. */
export interface Period {
  from: string;
  to: string;
}

export function orgCostsQuery(by: OrgCostsBy, period: Period) {
  return queryOptions({
    queryKey: ["costs", "org", by, period.from, period.to],
    queryFn: async ({ signal }) =>
      unwrap(
        await iki.GET("/api/v1/compute/costs", { params: { query: { by, ...period } }, signal }),
      ),
  });
}

/** The address of the CSV of every cost record in the period. */
export function recordsUrl(period: Period): string {
  const query = new URLSearchParams({ from: period.from, to: period.to });
  return `/api/v1/compute/costs/records.csv?${query.toString()}`;
}

/** The first and last days of this month, in UTC, as the API's default period. */
export function thisMonth(now: Date = new Date()): { from: string; to: string } {
  const from = new Date(Date.UTC(now.getUTCFullYear(), now.getUTCMonth(), 1));
  const to = new Date(Date.UTC(now.getUTCFullYear(), now.getUTCMonth() + 1, 0));
  return { from: from.toISOString().slice(0, 10), to: to.toISOString().slice(0, 10) };
}

/** A month back from `from`, or forward: for stepping through months. */
export function shiftMonth(from: string, by: number): { from: string; to: string } {
  const [year, month] = from.split("-").map(Number) as [number, number];
  return thisMonth(new Date(Date.UTC(year, month - 1 + by, 1)));
}

/** "November 2026", for a month's period. */
export function monthName(from: string): string {
  return new Intl.DateTimeFormat("en-GB", {
    month: "long",
    year: "numeric",
    timeZone: "UTC",
  }).format(new Date(`${from}T00:00:00Z`));
}

export type Budget = Schemas["BudgetOut"];
export type BudgetStatus = Schemas["BudgetStatusOut"];

export const budgetsQuery = queryOptions({
  queryKey: ["costs", "budgets"],
  queryFn: ({ signal }) =>
    everyPage(async (page) =>
      unwrap(await iki.GET("/api/v1/compute/budgets", { params: { query: page }, signal })),
    ),
});

/** "50, 80 and 100%" for a budget's warning levels. */
export function warnAtText(levels: number[]): string {
  if (!levels.length) return "never";
  const shown = levels.map(String);
  const last = shown.pop() ?? "";
  return `${shown.length ? `${shown.join(", ")} and ` : ""}${last}%`;
}

/** Warning levels as people type them, "50, 80, 100"; undefined if they don't read. */
export function parseWarnAt(text: string): number[] | undefined {
  const parts = text
    .split(/[\s,%]+/)
    .map((part) => part.trim())
    .filter(Boolean);
  const levels = parts.map(Number);
  if (levels.some((n) => !Number.isInteger(n) || n < 1 || n > 100) || levels.length > 10) {
    return undefined;
  }
  return [...new Set(levels)].sort((a, b) => a - b);
}
